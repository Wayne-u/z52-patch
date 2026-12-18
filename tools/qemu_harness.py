#!/usr/bin/env python3
"""Minimal reusable headless QEMU QMP + GDB test harness for Nikon Z5 II C1.20.

See docs/TESTING.md for usage. Import from the repository root.
"""
from __future__ import annotations

import json, re, socket, struct, sys, time, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from firmware.z52_c120.symbols import STATE_RAM_VA
from tools.z52_ctl import (
    LOADER_STATE_VA, QEMU_EXT_PAYLOAD_VA, QEMU_STAGING_VA,
    gdb_write_bytes, gdb_write_u32,
)

RUN_DIR = Path.home() / "z52-qemu-build" / "run_z52"
QEMU_BIN = Path.home() / "z52-qemu-build" / "qemu-z63" / "build" / "qemu-system-aarch64"
MENU_VA = STATE_RAM_VA + 0x60  # 0x0A165F0060
LOADER_ST = {
    0x00: "IDLE", 0x01: "OK", 0x02: "NO_FILE", 0x03: "READ_ERR",
    0x04: "BAD_HDR", 0x05: "BAD_ABI", 0x06: "BAD_ID", 0x07: "BAD_CRC",
    0x0E: "INIT_FAIL", 0x0F: "SKIPPED",
}


def ppm_to_png(ppm: Path, png: Path) -> None:
    with open(ppm, "rb") as f:
        f.readline()
        line = f.readline()
        while line.startswith(b"#"):
            line = f.readline()
        w, h = map(int, line.split())
        f.readline()
        rgb = f.read()
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + rgb[y * w * 3 : (y + 1) * w * 3] for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


class Z52Qmp:
    def __init__(self, sock_path: Path) -> None:
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(10.0)
        self.s.connect(str(sock_path))
        self._buf = b""
        self._recv()
        self.cmd("qmp_capabilities")

    def _recv(self) -> dict:
        while b"\n" not in self._buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("QMP closed")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return json.loads(line.decode())

    def cmd(self, execute: str, arguments: dict | None = None) -> dict:
        msg: dict = {"execute": execute}
        if arguments is not None:
            msg["arguments"] = arguments
        self.s.sendall((json.dumps(msg) + "\n").encode())
        while True:
            r = self._recv()
            if "event" not in r:  # skip async STOP/RESUME/SHUTDOWN events
                return r

    def read_words(self, va: int, count: int) -> list[int]:
        out = self.cmd("human-monitor-command", {"command-line": f"xp /{count}wx {va:#x}"}).get("return", "")
        words = [int(t, 16) for ln in out.splitlines() if ":" in ln for t in re.findall(r"0x[0-9a-fA-F]+", ln.split(":", 1)[1])]
        return words[:count]

    def key(self, name: str, count: int = 1, hold: float = 0.36, delay: float = 0.25) -> None:
        for _ in range(count):
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": name})
            time.sleep(hold)
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": ""})
            time.sleep(delay)

    def snap(self, out_png: Path, wait: float = 0.45) -> None:
        time.sleep(wait)
        ppm = RUN_DIR / "live_snap.ppm"
        ppm.unlink(missing_ok=True)
        self.cmd("screendump", {"filename": str(ppm)})
        if ppm.exists():
            ppm_to_png(ppm, out_png)

    def ok_and_wait_parent(self, timeout: float = 6.0) -> bool:
        before = self.read_words(MENU_VA, 1)[0]
        self.key("ok", 1, hold=0.38, delay=0.30)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.read_words(MENU_VA, 1)[0] > before:
                time.sleep(0.40)
                return True
            time.sleep(0.15)
        return False

    def wait_loader(self, expect: str, timeout: float = 20.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self.cmd("query-status").get("return", {}).get("running", True):
                self.cmd("cont")  # resume if GDB stub left vCPUs paused
            w = self.read_words(LOADER_STATE_VA, 14)
            st = {"loaded": bool(w[2]), "tick_cnt": w[7], "hook_cnt": w[8], "status": LOADER_ST.get(w[11], hex(w[11]))}
            if st["status"] == expect:
                return st
            time.sleep(0.4)
        raise TimeoutError(f"Loader did not reach {expect}: {st}")


def inject_mailbox(rel_path: bytes, payload: bytes, gdb_port: int = 1234) -> None:
    payload_va = 0 if len(payload) <= 0xFFC0 else QEMU_EXT_PAYLOAD_VA
    dst_va = (QEMU_STAGING_VA + 64) if payload_va == 0 else payload_va
    if payload:
        gdb_write_bytes("127.0.0.1", gdb_port, dst_va, payload)
    rel = rel_path + bytes(32 - len(rel_path))
    hdr = struct.pack("<IIIIQQ32s", 0x51534431, 1, len(payload), 0, payload_va, 0, rel)
    gdb_write_bytes("127.0.0.1", gdb_port, QEMU_STAGING_VA, hdr)
    gdb_write_u32("127.0.0.1", gdb_port, LOADER_STATE_VA + 0x34, 0)  # re-arm probe (done=0)
    # Caller MUST invoke q.cmd("cont") right after!
