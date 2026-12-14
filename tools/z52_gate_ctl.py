#!/usr/bin/env python3
"""Inspect or control the running z52_gate state in QEMU over QMP.

Usage:
  python3 tools/z52_gate_ctl.py status
  python3 tools/z52_gate_ctl.py arm
  python3 tools/z52_gate_ctl.py disarm
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
from pathlib import Path

STATE_RAM_VA = 0x0A165F0000
LOG_STATE_VA = STATE_RAM_VA + 0x100
MENU_STATE_VA = STATE_RAM_VA + 0x1E0
SOCK_DEFAULT = Path(os.environ.get("Z52_RUN_DIR", str(Path.home() / "z52-qemu-build" / "run_z52"))) / "qmp.sock"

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
        vals.extend(int(tok) for tok in re.findall(r"-?\d+", rhs))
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


def read_gate_words(qmp: QmpClient) -> list[int]:
    return read_words(qmp, STATE_RAM_VA, 9)


def gdb_write_u32(host: str, port: int, addr: int, val: int) -> None:
    """Write a little-endian uint32 to guest virtual memory via QEMU GDB RSP (-s)."""
    s = socket.create_connection((host, port), timeout=5.0)
    try:
        def send_pkt(payload: str) -> str:
            csum = sum(payload.encode()) & 0xFF
            pkt = f"${payload}#{csum:02x}".encode()
            s.sendall(pkt)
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
        send_pkt("D")  # Detach cleanly so QEMU keeps running
    finally:
        s.close()


def format_status(w: list[int]) -> dict:
    magic, ver, state, cmd, fmask, src, ever, polls, rc = w
    return {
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
    }


def format_log_status(w: list[int], persist_word: int) -> dict:
    magic, ver, req, applied, va_mode, bk, applies, restores, pload, psaves, ntag, nname = w
    return {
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
        "persist_word": hex(persist_word),
        "nctg_tag_count": ntag,
        "nctg_name_count": nname,
    }


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    sock = Path(os.environ.get("Z52_QMP_SOCK", str(SOCK_DEFAULT)))
    gdb_port = int(os.environ.get("Z52_GDB_PORT", "1234"))

    if action == "status":
        qmp = QmpClient(sock)
        print(json.dumps(format_status(read_gate_words(qmp)), indent=2))
    elif action in ("arm", "disarm"):
        cmd_val = 1 if action == "arm" else 2
        gdb_write_u32("127.0.0.1", gdb_port, STATE_RAM_VA + 0x0C, cmd_val)
        print(f"[+] Sent Z52_CMD_{action.upper()} ({cmd_val}) to {STATE_RAM_VA + 0x0C:#x} via GDB :{gdb_port}")
    elif action == "log-status":
        qmp = QmpClient(sock)
        pw = read_words(qmp, 0x0A03EA2374, 1)[0]
        print(json.dumps(format_log_status(read_words(qmp, LOG_STATE_VA, 12), pw), indent=2))
    elif action == "log-mode":
        mode_str = (sys.argv[2] if len(sys.argv) > 2 else "").lower()
        mode_map = {"nlog": 0, "slog3": 1, "log3g10": 2}
        if mode_str not in mode_map:
            print("Usage: z52_gate_ctl.py log-mode <nlog|slog3|log3g10>", file=sys.stderr)
            sys.exit(2)
        gdb_write_u32("127.0.0.1", gdb_port, LOG_STATE_VA + 0x08, mode_map[mode_str])
        print(f"[+] Set requested_mode={mode_str} ({mode_map[mode_str]}) at {LOG_STATE_VA + 0x08:#x}")
    elif action == "log-tables":
        qmp = QmpClient(sock)
        snap = {
            "m1_nlog": read_i16s(qmp, 0x0A029C68E2, 9),
            "rgb15_r_first4": read_u16s(qmp, 0x0A029C6E84, 4),
            "rgb15_g_first4": read_u16s(qmp, 0x0A029C704E, 4),
            "rgb15_b_first4": read_u16s(qmp, 0x0A029C7218, 4),
            "rgb15_r_peak": read_u16s(qmp, 0x0A029C6E84 + 228 * 2, 1)[0],
            "nlg12_first4": read_u16s(qmp, 0x0A029C82C0, 4),
            "nlg12_peak": read_u16s(qmp, 0x0A029C82C0 + 228 * 2, 1)[0],
            "m2_nlog": read_i16s(qmp, 0x0A029CB52E, 9),
            "cpxs_node0": read_i16s(qmp, 0x0A029CBF20, 6),
            "va_mat_lcd": read_i16s(qmp, 0x0A02810BA0 + 2, 9),
            "va_mat_evf": read_i16s(qmp, 0x0A02810BB8 + 2, 9),
            "va_curb_lcd_mid": read_u16s(qmp, 0x0A02811938 + 20 * 2, 4),
            "va_cb_word": hex(read_words(qmp, 0x0A02F8DFA0, 1)[0]),
        }
        print(json.dumps(snap, indent=2))
    elif action == "menu-status":
        qmp = QmpClient(sock)
        ve, vr, ol, se, pl, last = read_words(qmp, MENU_STATE_VA, 6)
        print(json.dumps({
            "video_entry_cnt": ve,
            "video_refresh_cnt": vr,
            "open_log_cnt": ol,
            "sub_entry_cnt": se,
            "pick_log_cnt": pl,
            "last_picked_row": LOG_NAMES.get(last, f"UNKNOWN({last})"),
        }, indent=2))
    else:
        print("Usage: z52_gate_ctl.py [status|arm|disarm|log-status|log-mode <nlog|slog3|log3g10>|log-tables|menu-status]", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
