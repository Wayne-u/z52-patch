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
SOCK_DEFAULT = Path(os.environ.get("Z52_RUN_DIR", str(Path.home() / "z52-qemu-build" / "run_z52"))) / "qmp.sock"

STATE_NAMES = {0: "INERT", 1: "ARMED", 2: "DISARMED"}
SRC_NAMES = {0: "NONE", 1: "SD_FILE", 2: "CMD"}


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


def read_gate_words(qmp: QmpClient) -> list[int]:
    out = qmp.hmp(f"xp /9wx {STATE_RAM_VA:#x}")
    words: list[int] = []
    for line in out.splitlines():
        if ":" not in line:
            continue
        rhs = line.split(":", 1)[1]
        words.extend(int(tok, 16) for tok in re.findall(r"0x[0-9a-fA-F]+", rhs))
    if len(words) < 9:
        raise RuntimeError(f"Failed to parse gate state from HMP output:\n{out}")
    return words[:9]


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


def main() -> None:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    sock = Path(sys.argv[2]) if len(sys.argv) > 2 else SOCK_DEFAULT
    gdb_port = int(os.environ.get("Z52_GDB_PORT", "1234"))

    if action == "status":
        qmp = QmpClient(sock)
        print(json.dumps(format_status(read_gate_words(qmp)), indent=2))
    elif action in ("arm", "disarm"):
        cmd_val = 1 if action == "arm" else 2
        gdb_write_u32("127.0.0.1", gdb_port, STATE_RAM_VA + 0x0C, cmd_val)
        print(f"[+] Sent Z52_CMD_{action.upper()} ({cmd_val}) to {STATE_RAM_VA + 0x0C:#x} via GDB :{gdb_port}")
    else:
        print("Usage: z52_gate_ctl.py [status|arm|disarm] [qmp.sock]", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
