#!/usr/bin/env python3
"""Inspect or control the running Z5 II custom firmware in QEMU over QMP/GDB.

Addresses are sourced directly from firmware/z52_c120/symbols.py and build manifest.json.

Usage:
  python3 tools/z52_ctl.py status
  python3 tools/z52_ctl.py arm | disarm
  python3 tools/z52_ctl.py persist-status
  python3 tools/z52_ctl.py menu-status
  python3 tools/z52_ctl.py log-status | log-mode <nlog|slog3|log3g10> | log-tables
  python3 tools/z52_ctl.py fc-status | fc-set <off|arri|smallhd>
  python3 tools/z52_ctl.py shutter-status | shutter-set <stock|leica|dslr|film>
  python3 tools/z52_ctl.py lut-status | lut-set <off|cine_teal|kodak_warm|bw_high>
  python3 tools/z52_ctl.py log-lut-status | log-lut-set <off|rec709|film|hicon|custom|force=0|1>
  python3 tools/z52_ctl.py nraw-status | nraw-set <normal|basic|low|fine|4k16x9|4k3x2|6k16x9|6k3x2|force=0|1> ...
  python3 tools/z52_ctl.py loader-status | loader-inject <path-to-WL.PATCH>
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from firmware.z52_c120.symbols import CORE_RAM_SIZE, FW_DATA, STATE_RAM_VA  # noqa: E402

# Fixed core RAM offsets (verified by _Static_assert in runtime/z52_ram.h)
GATE_STATE_VA = STATE_RAM_VA + 0x00
PERSIST_STATE_VA = STATE_RAM_VA + 0x40
MENU_STATE_VA = STATE_RAM_VA + 0x60
LOADER_STATE_VA = 0x0A165FF000
QEMU_STAGING_VA = 0x0A165E0000
QEMU_EXT_PAYLOAD_VA = 0x0A18000000

SOCK_DEFAULT = Path(os.environ.get("Z52_RUN_DIR", str(Path.home() / "z52-qemu-build" / "run_z52"))) / "qmp.sock"
MANIFEST_DEFAULT = ROOT / "build" / "default" / "manifest.json"
MANIFEST_FULL = ROOT / "build" / "full" / "manifest.json"

STATE_NAMES = {0: "INERT", 1: "ARMED", 2: "DISARMED"}
SRC_NAMES = {0: "NONE", 1: "SD_FILE", 2: "CMD", 3: "MENU"}
LOG_NAMES = {0: "N-Log", 1: "S-Log3", 2: "Log3G10"}
LOG_LUT_NAMES = {0: "OFF", 1: "Slot1 Rec709", 2: "Slot2 Film", 3: "Slot3 HiCon", 4: "Slot4 Custom"}
FC_NAMES = {0: "OFF", 1: "ARRI IRE", 2: "SmallHD"}
SHUTTER_NAMES = {0: "Stock", 1: "Leica M", 2: "Mech DSLR", 3: "Film Click"}
LUT_NAMES = {0: "OFF", 1: "Cine Teal", 2: "Kodak Warm", 3: "B&W High"}
NRAW_QUAL_NAMES = {0: "Normal 1.5", 1: "Basic 1.0", 2: "Low 0.8", 3: "Fine 2.0"}
NRAW_FMT_NAMES = {0: "4K 16:9", 1: "4K 3:2 OG", 2: "6K 16:9", 3: "6K 3:2 OG"}
LOADER_SRC_NAMES = {0: "NONE", 1: "SD_A", 2: "SD_B", 3: "QEMU_MAILBOX", 4: "SKIPPED"}
LOADER_ST_NAMES = {
    0x00: "IDLE", 0x01: "OK", 0x02: "NO_FILE", 0x03: "READ_ERR",
    0x04: "BAD_HDR", 0x05: "BAD_ABI", 0x06: "BAD_ID", 0x07: "BAD_CRC",
    0x0E: "INIT_FAIL", 0x0F: "SKIPPED",
}


class QmpClient:
    def __init__(self, sock_path: Path) -> None:
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(5.0)
        self.s.connect(str(sock_path))
        self._recv()
        self.cmd("qmp_capabilities")

    def _recv(self) -> dict:
        buf = b""
        while b"\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("QMP connection closed")
            buf += chunk
        return json.loads(buf.decode())

    def cmd(self, execute: str, arguments: dict | None = None) -> dict:
        req: dict = {"execute": execute}
        if arguments is not None:
            req["arguments"] = arguments
        self.s.sendall((json.dumps(req) + "\n").encode())
        return self._recv()

    def hmp(self, line: str) -> str:
        return self.cmd("human-monitor-command", {"command-line": line}).get("return", "")


def read_words(qmp: QmpClient, addr: int, count: int) -> list[int]:
    out = qmp.hmp(f"xp /{count}wx {addr:#x}")
    words: list[int] = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        rhs = line.split(":", 1)[1]
        words.extend(int(tok, 16) for tok in re.findall(r"0x[0-9a-fA-F]+", rhs))
    if len(words) < count:
        raise RuntimeError(f"Failed to parse {count} words at {addr:#x}:\n{out}")
    return words[:count]


def read_i16s(qmp: QmpClient, addr: int, count: int) -> list[int]:
    out = qmp.hmp(f"xp /{count}hd {addr:#x}")
    vals: list[int] = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        rhs = line.split(":", 1)[1]
        for tok in re.findall(r"-?\d+", rhs):
            v = int(tok)
            vals.append(v - 65536 if v >= 32768 else v)
    return vals[:count]


def read_u16s(qmp: QmpClient, addr: int, count: int) -> list[int]:
    out = qmp.hmp(f"xp /{count}hu {addr:#x}")
    vals: list[int] = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        rhs = line.split(":", 1)[1]
        vals.extend(int(tok) for tok in re.findall(r"\d+", rhs))
    return vals[:count]


def gdb_write_bytes(host: str, port: int, addr: int, data: bytes, chunk_size: int = 1024) -> None:
    """Write arbitrary bytes to guest virtual memory via QEMU GDB RSP (-s)."""
    s = socket.create_connection((host, port), timeout=10.0)
    try:
        def send_pkt(payload: str) -> str:
            csum = sum(payload.encode()) & 0xFF
            s.sendall(f"${payload}#{csum:02x}".encode())
            buf = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if b"#" in buf and len(buf.split(b"#", 1)[1]) >= 2:
                    break
            s.sendall(b"+")
            if b"$" in buf:
                return buf.split(b"$", 1)[1].split(b"#", 1)[0].decode(errors="replace")
            return ""

        s.sendall(b"+")
        for off in range(0, len(data), chunk_size):
            piece = data[off : off + chunk_size]
            reply = send_pkt(f"M{addr + off:x},{len(piece):x}:{piece.hex()}")
            if reply != "OK":
                raise RuntimeError(f"GDB memory write failed at {addr + off:#x}: {reply!r}")
        send_pkt("D")
    finally:
        s.close()


def gdb_write_u32(host: str, port: int, addr: int, val: int) -> None:
    """Write a little-endian uint32 to guest virtual memory via QEMU GDB RSP (-s)."""
    gdb_write_bytes(host, port, addr, val.to_bytes(4, "little"))


def resolve_feature_ram_va(manifest_path: Path | None, feature_name: str) -> int:
    candidates: list[Path] = []
    if manifest_path is not None:
        candidates.append(manifest_path)
    else:
        candidates.extend([MANIFEST_FULL, MANIFEST_DEFAULT])
    for path in candidates:
        if path.exists():
            m = json.loads(path.read_text(encoding="utf-8"))
            slots = m.get("ram_slots", {})
            if feature_name in slots:
                return int(slots[feature_name]["va"])
    if feature_name == "log":
        return STATE_RAM_VA + CORE_RAM_SIZE
    raise RuntimeError(
        f"Feature '{feature_name}' RAM slot not found in {[str(p) for p in candidates]}. "
        "Pass --manifest build/<name>/manifest.json."
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect/control Z5 II custom firmware in QEMU.")
    ap.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to build manifest.json (auto-detects build/full or build/default if omitted)",
    )
    ap.add_argument("action", nargs="?", default="status")
    ap.add_argument("args", nargs="*")
    ns = ap.parse_args()

    sock = Path(os.environ.get("Z52_QMP_SOCK", str(SOCK_DEFAULT)))
    gdb_port = int(os.environ.get("Z52_GDB_PORT", "1234"))
    arg0 = ns.args[0] if ns.args else None

    if ns.action == "status":
        qmp = QmpClient(sock)
        magic, ver, state, cmd, fmask, src, ever, polls, rc = read_words(qmp, GATE_STATE_VA, 9)
        print(json.dumps({
            "magic": hex(magic),
            "magic_ok": magic == 0x5A353247,
            "version": ver,
            "state": STATE_NAMES.get(state, f"UNKNOWN({state})"),
            "cmd": cmd,
            "feature_mask": hex(fmask),
            "arm_source": SRC_NAMES.get(src, f"UNKNOWN({src})"),
            "ever_armed": bool(ever),
            "poll_count": polls,
            "last_probe_rc": rc,
        }, indent=2))
    elif ns.action in ("arm", "disarm"):
        cmd_val = 1 if ns.action == "arm" else 2
        gdb_write_u32("127.0.0.1", gdb_port, GATE_STATE_VA + 0x0C, cmd_val)
        print(f"[+] Sent Z52_CMD_{ns.action.upper()} ({cmd_val}) to {GATE_STATE_VA + 0x0C:#x} via GDB :{gdb_port}")
    elif ns.action == "persist-status":
        qmp = QmpClient(sock)
        valid, payload, saves = read_words(qmp, PERSIST_STATE_VA, 3)
        pw = read_words(qmp, FW_DATA.PERSIST_WORD_VA, 1)[0]
        print(json.dumps({
            "valid": bool(valid),
            "last_payload": hex(payload),
            "save_count": saves,
            "snor_word": hex(pw),
        }, indent=2))
    elif ns.action == "menu-status":
        qmp = QmpClient(sock)
        ve, vr, oc, se, pk, active, last_item, last_row = read_words(qmp, MENU_STATE_VA, 8)
        print(json.dumps({
            "video_entry_cnt": ve,
            "video_refresh_cnt": vr,
            "open_custom_cnt": oc,
            "sub_entry_cnt": se,
            "pick_cnt": pk,
            "active_custom_idx": None if active == 0xFFFFFFFF else active,
            "last_picked_item": last_item,
            "last_picked_row": last_row,
        }, indent=2))
    elif ns.action == "log-status":
        log_va = resolve_feature_ram_va(ns.manifest, "log")
        qmp = QmpClient(sock)
        pw = read_words(qmp, FW_DATA.PERSIST_WORD_VA, 1)[0]
        magic, ver, req, applied, va_mode, bk, applies, restores, pload, psaves, ntag, nname = read_words(qmp, log_va, 12)
        print(json.dumps({
            "ram_va": hex(log_va),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A35324C,
            "version": ver,
            "requested_mode": LOG_NAMES.get(req, f"UNKNOWN({req})"),
            "applied_mode": LOG_NAMES.get(applied, f"UNKNOWN({applied})"),
            "view_assist_mode": LOG_NAMES.get(va_mode, f"UNKNOWN({va_mode})"),
            "backup_ready": bool(bk),
            "apply_count": applies,
            "restore_count": restores,
            "persist_loaded": bool(pload),
            "persist_saves": psaves,
            "persist_word": hex(pw),
            "nctg_tag_count": ntag,
            "nctg_name_count": nname,
        }, indent=2))
    elif ns.action == "log-mode":
        log_va = resolve_feature_ram_va(ns.manifest, "log")
        mode_map = {"nlog": 0, "slog3": 1, "log3g10": 2, "0": 0, "1": 1, "2": 2}
        mode_str = (arg0 or "").lower()
        if mode_str not in mode_map:
            print("Usage: z52_ctl.py log-mode <nlog|slog3|log3g10>", file=sys.stderr)
            sys.exit(2)
        gdb_write_u32("127.0.0.1", gdb_port, log_va + 0x08, mode_map[mode_str])
        print(f"[+] Set requested_mode={mode_str} ({mode_map[mode_str]}) at {log_va + 0x08:#x}")
    elif ns.action == "log-tables":
        qmp = QmpClient(sock)
        snap = {
            "m1_nlog": read_i16s(qmp, FW_DATA.DATA_M1_NLOG_VA, 9),
            "rgb15_r_first4": read_u16s(qmp, FW_DATA.DATA_RGB15_NLOG_VA, 4),
            "rgb15_g_first4": read_u16s(qmp, FW_DATA.DATA_RGB15_NLOG_VA + 0x1CA, 4),
            "rgb15_b_first4": read_u16s(qmp, FW_DATA.DATA_RGB15_NLOG_VA + 2 * 0x1CA, 4),
            "rgb15_r_peak": read_u16s(qmp, FW_DATA.DATA_RGB15_NLOG_VA + 228 * 2, 1)[0],
            "nlg12_first4": read_u16s(qmp, FW_DATA.DATA_NLG12_NLOG_VA, 4),
            "nlg12_peak": read_u16s(qmp, FW_DATA.DATA_NLG12_NLOG_VA + 228 * 2, 1)[0],
            "m2_nlog": read_i16s(qmp, FW_DATA.DATA_M2_NLOG_VA, 9),
            "cpxs_node0": read_i16s(qmp, FW_DATA.DATA_CPXS_VA, 6),
            "va_mat_lcd": read_i16s(qmp, FW_DATA.DATA_VA_MAT_LCD_VA + 2, 9),
            "va_mat_evf": read_i16s(qmp, FW_DATA.DATA_VA_MAT_EVF_VA + 2, 9),
            "va_curb_lcd_mid": read_u16s(qmp, FW_DATA.DATA_VA_CURB_LCD_VA + 20 * 2, 4),
            "va_cb_word": hex(read_words(qmp, FW_DATA.VA_CB_WORD_VA, 1)[0]),
        }
        print(json.dumps(snap, indent=2))
    elif ns.action == "fc-status":
        fc_va = resolve_feature_ram_va(ns.manifest, "false_color")
        qmp = QmpClient(sock)
        (
            magic, ver, mode, frames, last_w, last_h, menu_paused,
            pload, psaves, ticks, dirty, active_disp, menu_hits, clears,
        ) = read_words(qmp, fc_va, 14)
        print(json.dumps({
            "ram_va": hex(fc_va),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A353246,
            "version": ver,
            "mode": FC_NAMES.get(mode, f"UNKNOWN({mode})"),
            "mode_id": mode,
            "active_frames": frames,
            "last_w": last_w,
            "last_h": last_h,
            "menu_paused": bool(menu_paused),
            "persist_loaded": bool(pload),
            "persist_saves": psaves,
            "tick_counter": ticks,
            "overlay_dirty": bool(dirty),
            "active_disp": None if active_disp == 0xFFFFFFFF else active_disp,
            "menu_hits": menu_hits,
            "clear_count": clears,
        }, indent=2))
    elif ns.action == "fc-set":
        fc_va = resolve_feature_ram_va(ns.manifest, "false_color")
        mode_map = {"off": 0, "arri": 1, "smallhd": 2, "0": 0, "1": 1, "2": 2}
        mode_str = (arg0 or "").lower()
        if mode_str not in mode_map:
            print("Usage: z52_ctl.py fc-set <off|arri|smallhd>", file=sys.stderr)
            sys.exit(2)
        gdb_write_u32("127.0.0.1", gdb_port, fc_va + 0x08, mode_map[mode_str])
        print(f"[+] Set false_color.mode={mode_str} ({mode_map[mode_str]}) at {fc_va + 0x08:#x}")
    elif ns.action == "shutter-status":
        sh_va = resolve_feature_ram_va(ns.manifest, "shutter_sound")
        qmp = QmpClient(sock)
        (
            magic, ver, mode, applied, applies, restores, crc32,
            pload, psaves, backed_up, redirected,
        ) = read_words(qmp, sh_va, 11)
        print(json.dumps({
            "ram_va": hex(sh_va),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A353253,
            "version": ver,
            "mode": SHUTTER_NAMES.get(mode, f"UNKNOWN({mode})"),
            "mode_id": mode,
            "applied_mode": SHUTTER_NAMES.get(applied, f"UNKNOWN({applied})"),
            "apply_count": applies,
            "restore_count": restores,
            "active_pcm_crc32": f"{crc32:#010x}",
            "persist_loaded": bool(pload),
            "persist_saves": psaves,
            "slots_backed_up": bool(backed_up),
            "slots_redirected_mask": hex(redirected),
        }, indent=2))
    elif ns.action == "shutter-set":
        sh_va = resolve_feature_ram_va(ns.manifest, "shutter_sound")
        mode_map = {"stock": 0, "leica": 1, "dslr": 2, "film": 3, "0": 0, "1": 1, "2": 2, "3": 3}
        mode_str = (arg0 or "").lower()
        if mode_str not in mode_map:
            print("Usage: z52_ctl.py shutter-set <stock|leica|dslr|film>", file=sys.stderr)
            sys.exit(2)
        gdb_write_u32("127.0.0.1", gdb_port, sh_va + 0x08, mode_map[mode_str])
        print(f"[+] Set shutter_sound.mode={mode_str} ({mode_map[mode_str]}) at {sh_va + 0x08:#x}")
    elif ns.action == "lut-status":
        lut_va = resolve_feature_ram_va(ns.manifest, "photo_lut")
        qmp = QmpClient(sock)
        (
            magic, ver, mode, lv_frames, jpeg_bakes, last_w, last_h, menu_paused,
            pload, psaves, osd_painted, tick_div, y_lo, y_hi, uv_lo, uv_hi, jpeg_skips,
        ) = read_words(qmp, lut_va, 17)
        print(json.dumps({
            "ram_va": hex(lut_va),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A353250,
            "version": ver,
            "mode": LUT_NAMES.get(mode, f"UNKNOWN({mode})"),
            "mode_id": mode,
            "lv_frames": lv_frames,
            "jpeg_bakes": jpeg_bakes,
            "last_w": last_w,
            "last_h": last_h,
            "menu_paused": bool(menu_paused),
            "persist_loaded": bool(pload),
            "persist_saves": psaves,
            "osd_painted": bool(osd_painted),
            "tick_div": tick_div,
            "last_graded_y": hex((y_hi << 32) | y_lo),
            "last_graded_uv": hex((uv_hi << 32) | uv_lo),
            "jpeg_skips": jpeg_skips,
        }, indent=2))
    elif ns.action == "lut-set":
        lut_va = resolve_feature_ram_va(ns.manifest, "photo_lut")
        mode_map = {
            "off": 0, "cine_teal": 1, "teal": 1, "kodak_warm": 2, "kodak": 2,
            "bw_high": 3, "bw": 3, "0": 0, "1": 1, "2": 2, "3": 3,
        }
        mode_str = (arg0 or "").lower()
        if mode_str not in mode_map:
            print("Usage: z52_ctl.py lut-set <off|cine_teal|kodak_warm|bw_high>", file=sys.stderr)
            sys.exit(2)
        gdb_write_u32("127.0.0.1", gdb_port, lut_va + 0x08, mode_map[mode_str])
        print(f"[+] Set photo_lut.mode={mode_str} ({mode_map[mode_str]}) at {lut_va + 0x08:#x}")
    elif ns.action == "nraw-status":
        nr_va = resolve_feature_ram_va(ns.manifest, "nraw_opengate")
        qmp = QmpClient(sock)
        words = read_words(qmp, nr_va, 20)
        (
            magic, ver, qmode, fmode, applied_tenc, applied_fmt,
            active_w, active_h, est_mbps, est_mb_s, v60_safe, force_apply,
            bk_ready, applies, restores, pload, hook_hits,
        ) = words[:17]
        nctg_swapped = words[19]
        tenc0_idx7 = read_words(qmp, FW_DATA.TENC_FACTOR_TBL0_VA + 7 * 4, 1)[0]
        tenc1_idx7 = read_words(qmp, FW_DATA.TENC_FACTOR_TBL1_VA + 7 * 4, 1)[0]
        fx4k_hw = read_u16s(qmp, 0x0A02996190 + 4, 2)
        fx4k_wh = [fx4k_hw[1], fx4k_hw[0]]
        print(json.dumps({
            "ram_va": hex(nr_va),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A35324E,
            "version": ver,
            "quality_mode": NRAW_QUAL_NAMES.get(qmode, f"UNKNOWN({qmode})"),
            "format_mode": NRAW_FMT_NAMES.get(fmode, f"UNKNOWN({fmode})"),
            "applied_tenc_factor": applied_tenc,
            "applied_format": NRAW_FMT_NAMES.get(applied_fmt, f"UNKNOWN({applied_fmt})"),
            "active_w": active_w,
            "active_h": active_h,
            "est_mbps": est_mbps,
            "est_mb_per_s": est_mb_s,
            "v60_safe": bool(v60_safe),
            "force_apply": bool(force_apply),
            "backup_ready": bool(bk_ready),
            "apply_count": applies,
            "restore_count": restores,
            "persist_loaded": bool(pload),
            "hook_hits": hook_hits,
            "nctg_swapped": bool(nctg_swapped),
            "live_tenc0_idx7": tenc0_idx7,
            "live_tenc1_idx7": tenc1_idx7,
            "live_fx4k_dims": fx4k_wh,
        }, indent=2))
    elif ns.action == "nraw-set":
        nr_va = resolve_feature_ram_va(ns.manifest, "nraw_opengate")
        qual_map = {"normal": 0, "basic": 1, "low": 2, "fine": 3}
        fmt_map = {"4k16x9": 0, "4k3x2": 1, "4kog": 1, "6k16x9": 2, "6k3x2": 3, "6kog": 3}
        if not ns.args:
            print(
                "Usage: z52_ctl.py nraw-set <normal|basic|low|fine> [4k16x9|4k3x2|6k16x9|6k3x2] [force=0|1]",
                file=sys.stderr,
            )
            sys.exit(2)
        for tok in ns.args:
            t = tok.lower()
            if t in qual_map:
                gdb_write_u32("127.0.0.1", gdb_port, nr_va + 0x08, qual_map[t])
                print(f"[+] Set nraw_opengate.quality_mode={t} ({qual_map[t]}) at {nr_va + 0x08:#x}")
            elif t in fmt_map:
                gdb_write_u32("127.0.0.1", gdb_port, nr_va + 0x0C, fmt_map[t])
                print(f"[+] Set nraw_opengate.format_mode={t} ({fmt_map[t]}) at {nr_va + 0x0C:#x}")
            elif t in ("force=0", "force=1"):
                v = int(t.split("=")[1])
                gdb_write_u32("127.0.0.1", gdb_port, nr_va + 0x2C, v)
                print(f"[+] Set nraw_opengate.force_apply={v} at {nr_va + 0x2C:#x}")
            else:
                print(f"Unknown nraw-set token: {tok!r}", file=sys.stderr)
                sys.exit(2)
    elif ns.action == "log-lut-status":
        ll_va = resolve_feature_ram_va(ns.manifest, "log_lut")
        qmp = QmpClient(sock)
        words = read_words(qmp, ll_va, 14)
        (
            magic, ver, mode, lv_frames, sd_loaded, last_w, last_h,
            menu_paused, force_prev, osd_painted, tick_div, sd_probe_done,
            sd_lo, sd_hi,
        ) = words
        print(json.dumps({
            "ram_va": hex(ll_va),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A353256,
            "version": ver,
            "mode": LOG_LUT_NAMES.get(mode, f"UNKNOWN({mode})"),
            "mode_id": mode,
            "lv_frames": lv_frames,
            "sd_slot_loaded": bool(sd_loaded),
            "last_w": last_w,
            "last_h": last_h,
            "menu_paused": bool(menu_paused),
            "force_preview": bool(force_prev),
            "osd_painted": bool(osd_painted),
            "tick_div": tick_div,
            "sd_probe_done": bool(sd_probe_done),
            "sd_lut_va": hex((sd_hi << 32) | sd_lo),
        }, indent=2))
    elif ns.action == "log-lut-set":
        ll_va = resolve_feature_ram_va(ns.manifest, "log_lut")
        mode_map = {
            "off": 0, "rec709": 1, "slot1": 1, "film": 2, "slot2": 2,
            "hicon": 3, "slot3": 3, "custom": 4, "slot4": 4,
            "0": 0, "1": 1, "2": 2, "3": 3, "4": 4,
        }
        if not ns.args:
            print("Usage: z52_ctl.py log-lut-set <off|rec709|film|hicon|custom> [force=0|1]", file=sys.stderr)
            sys.exit(2)
        for tok in ns.args:
            t = tok.lower()
            if t in mode_map:
                gdb_write_u32("127.0.0.1", gdb_port, ll_va + 0x08, mode_map[t])
                print(f"[+] Set log_lut.mode={t} ({mode_map[t]}) at {ll_va + 0x08:#x}")
            elif t in ("force=0", "force=1"):
                v = int(t.split("=")[1])
                gdb_write_u32("127.0.0.1", gdb_port, ll_va + 0x20, v)
                print(f"[+] Set log_lut.force_preview={v} at {ll_va + 0x20:#x}")
            else:
                print(f"Unknown log-lut-set token: {tok!r}", file=sys.stderr)
                sys.exit(2)
    elif ns.action == "loader-status":
        qmp = QmpClient(sock)
        words = read_words(qmp, LOADER_STATE_VA, 14)
        (
            magic, abi_ver, loaded, source, patch_crc32, patch_size,
            feature_mask, tick_cnt, hook_cnt, menu_cnt, load_errs,
            last_status, probe_ticks, done,
        ) = words
        print(json.dumps({
            "ram_va": hex(LOADER_STATE_VA),
            "magic": hex(magic),
            "magic_ok": magic == 0x5A353244,
            "abi_version": abi_ver,
            "loaded": bool(loaded),
            "source": LOADER_SRC_NAMES.get(source, f"UNKNOWN({source})"),
            "patch_crc32": f"{patch_crc32:#010x}",
            "patch_size": patch_size,
            "feature_mask": hex(feature_mask),
            "tick_count": tick_cnt,
            "hook_count": hook_cnt,
            "menu_count": menu_cnt,
            "load_errors": load_errs,
            "last_status": LOADER_ST_NAMES.get(last_status, f"UNKNOWN({last_status:#x})"),
            "probe_ticks": probe_ticks,
            "done": bool(done),
        }, indent=2))
    elif ns.action == "loader-inject":
        if not arg0:
            print("Usage: z52_ctl.py loader-inject <path-to-WL.PATCH>", file=sys.stderr)
            sys.exit(2)
        patch_path = Path(arg0)
        raw = patch_path.read_bytes()
        inline_max = 0xFFC0
        if len(raw) <= inline_max:
            payload_va = 0
            dst_va = QEMU_STAGING_VA + 64
        else:
            payload_va = QEMU_EXT_PAYLOAD_VA
            dst_va = payload_va
        gdb_write_bytes("127.0.0.1", gdb_port, dst_va, raw)
        rel_path = b"Z52\\WL.PATCH" + bytes(32 - len(b"Z52\\WL.PATCH"))
        hdr = struct.pack("<IIIIQQ32s", 0x51534431, 1, len(raw), 0, payload_va, 0, rel_path)
        gdb_write_bytes("127.0.0.1", gdb_port, QEMU_STAGING_VA, hdr)
        # Re-arm probe in case loader already timed out waiting for SD
        gdb_write_u32("127.0.0.1", gdb_port, LOADER_STATE_VA + 0x34, 0)
        print(
            f"[+] Injected {patch_path} ({len(raw)} B) into QEMU SD mailbox {QEMU_STAGING_VA:#x} "
            f"(payload @ {dst_va:#x}) via GDB :{gdb_port}"
        )
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    main()
