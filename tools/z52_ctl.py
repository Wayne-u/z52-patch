#!/usr/bin/env python3
"""Inspect or control the running Z5 II custom firmware in QEMU over QMP/GDB.

Addresses are sourced directly from firmware/z52_c120/symbols.py and build manifest.json.

Usage:
  python3 tools/z52_ctl.py status
  python3 tools/z52_ctl.py arm | disarm
  python3 tools/z52_ctl.py persist-status
  python3 tools/z52_ctl.py menu-status
  python3 tools/z52_ctl.py log-status
  python3 tools/z52_ctl.py log-mode <nlog|slog3|log3g10>
  python3 tools/z52_ctl.py log-tables
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from firmware.z52_c120.symbols import CORE_RAM_SIZE, FW_DATA, STATE_RAM_VA  # noqa: E402

# Fixed core RAM offsets (verified by _Static_assert in runtime/z52_ram.h)
GATE_STATE_VA = STATE_RAM_VA + 0x00
PERSIST_STATE_VA = STATE_RAM_VA + 0x40
MENU_STATE_VA = STATE_RAM_VA + 0x60

SOCK_DEFAULT = Path(os.environ.get("Z52_RUN_DIR", str(Path.home() / "z52-qemu-build" / "run_z52"))) / "qmp.sock"
MANIFEST_DEFAULT = ROOT / "build" / "default" / "manifest.json"

STATE_NAMES = {0: "INERT", 1: "ARMED", 2: "DISARMED"}
SRC_NAMES = {0: "NONE", 1: "SD_FILE", 2: "CMD", 3: "MENU"}
LOG_NAMES = {0: "N-Log", 1: "S-Log3", 2: "Log3G10"}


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


def gdb_write_u32(host: str, port: int, addr: int, val: int) -> None:
    """Write a little-endian uint32 to guest virtual memory via QEMU GDB RSP (-s)."""
    s = socket.create_connection((host, port), timeout=5.0)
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
        hex_le = val.to_bytes(4, "little").hex()
        reply = send_pkt(f"M{addr:x},4:{hex_le}")
        if reply != "OK":
            raise RuntimeError(f"GDB memory write failed at {addr:#x}: {reply!r}")
        send_pkt("D")
    finally:
        s.close()


def resolve_feature_ram_va(manifest_path: Path, feature_name: str) -> int:
    if manifest_path.exists():
        m = json.loads(manifest_path.read_text(encoding="utf-8"))
        slots = m.get("ram_slots", {})
        if feature_name in slots:
            return int(slots[feature_name]["va"])
    return STATE_RAM_VA + CORE_RAM_SIZE


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect/control Z5 II custom firmware in QEMU.")
    ap.add_argument("--manifest", type=Path, default=MANIFEST_DEFAULT, help="Path to build manifest.json")
    ap.add_argument("action", nargs="?", default="status")
    ap.add_argument("arg", nargs="?", default=None)
    args = ap.parse_args()

    sock = Path(os.environ.get("Z52_QMP_SOCK", str(SOCK_DEFAULT)))
    gdb_port = int(os.environ.get("Z52_GDB_PORT", "1234"))
    log_va = resolve_feature_ram_va(args.manifest, "log")

    if args.action == "status":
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
    elif args.action in ("arm", "disarm"):
        cmd_val = 1 if args.action == "arm" else 2
        gdb_write_u32("127.0.0.1", gdb_port, GATE_STATE_VA + 0x0C, cmd_val)
        print(f"[+] Sent Z52_CMD_{args.action.upper()} ({cmd_val}) to {GATE_STATE_VA + 0x0C:#x} via GDB :{gdb_port}")
    elif args.action == "persist-status":
        qmp = QmpClient(sock)
        valid, payload, saves = read_words(qmp, PERSIST_STATE_VA, 3)
        pw = read_words(qmp, FW_DATA.PERSIST_WORD_VA, 1)[0]
        print(json.dumps({
            "valid": bool(valid),
            "last_payload": hex(payload),
            "save_count": saves,
            "snor_word": hex(pw),
        }, indent=2))
    elif args.action == "menu-status":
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
    elif args.action == "log-status":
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
    elif args.action == "log-mode":
        mode_map = {"nlog": 0, "slog3": 1, "log3g10": 2}
        mode_str = (args.arg or "").lower()
        if mode_str not in mode_map:
            print("Usage: z52_ctl.py log-mode <nlog|slog3|log3g10>", file=sys.stderr)
            sys.exit(2)
        gdb_write_u32("127.0.0.1", gdb_port, log_va + 0x08, mode_map[mode_str])
        print(f"[+] Set requested_mode={mode_str} ({mode_map[mode_str]}) at {log_va + 0x08:#x}")
    elif args.action == "log-tables":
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
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    main()
