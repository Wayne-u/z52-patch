#!/usr/bin/env python3
"""Minimal reusable headless QEMU QMP + GDB test harness for Nikon Z5 II C1.20.

See docs/TESTING.md for usage. Import from the repository root.
"""
from __future__ import annotations

import json, re, socket, struct, sys, time, zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from firmware.z52_c120.symbols import FW_DATA, STATE_RAM_VA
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


Region = tuple[int, int, int, int]  # x, y, width, height


def _ptr(words: list[int]) -> int:
    return words[0] | (words[1] << 32)


@dataclass(frozen=True)
class MenuState:
    page: int
    row: int
    count: int
    items_va: int  # shared leaf pages may have different row tables
    events_va: int = 0


@dataclass(frozen=True)
class Frame:
    width: int
    height: int
    rgb: bytes = field(repr=False)

    @classmethod
    def read(cls, ppm: Path) -> Frame:
        with ppm.open("rb") as f:
            if f.readline().strip() != b"P6":
                raise ValueError("Expected P6 screendump")
            line = f.readline()
            while line.startswith(b"#"):
                line = f.readline()
            w, h = map(int, line.split())
            if w <= 0 or h <= 0 or f.readline().strip() != b"255":
                raise ValueError("Invalid PPM dimensions or depth")
            rgb = f.read()
            if len(rgb) != w * h * 3:
                raise ValueError("Incomplete PPM frame")
            return cls(w, h, rgb)

    def pixels(self, region: Region | None = None) -> bytes:
        if region is None:
            return self.rgb
        x, y, w, h = region
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > self.width or y + h > self.height:
            raise ValueError(f"Invalid region {region} for {self.width}x{self.height}")
        stride = self.width * 3
        return b"".join(self.rgb[i*stride+x*3:i*stride+(x+w)*3] for i in range(y, y+h))

    def save(self, png: Path) -> None:
        def chunk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

        stride = self.width * 3
        raw = b"".join(b"\x00" + self.rgb[i:i+stride] for i in range(0, len(self.rgb), stride))
        ihdr = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                        + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def ppm_to_png(ppm: Path, png: Path) -> None:
    Frame.read(ppm).save(png)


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
                if "error" in r:
                    raise RuntimeError(f"{execute}: {r['error']}")
                return r

    def read_words(self, va: int, count: int) -> list[int]:
        out = self.cmd("human-monitor-command", {"command-line": f"xp /{count}wx {va:#x}"}).get("return", "")
        words = [int(t, 16) for ln in out.splitlines() if ":" in ln for t in re.findall(r"0x[0-9a-fA-F]+", ln.split(":", 1)[1])]
        if len(words) < count:
            raise RuntimeError(f"Short QMP read at {va:#x}: {out!r}")
        return words[:count]

    def key(self, name: str, count: int = 1, hold: float = 0.36, delay: float = 0.25) -> None:
        for _ in range(count):
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": name})
            try:
                time.sleep(hold)
            finally:
                self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": ""})
            time.sleep(delay)

    def _capture(self) -> Frame:
        ppm = RUN_DIR / "live_snap.ppm"
        ppm.unlink(missing_ok=True)
        self.cmd("screendump", {"filename": str(ppm)})
        return Frame.read(ppm)

    def snap(self, out_png: Path, wait: float = 0.45) -> None:
        time.sleep(wait)
        self._capture().save(out_png)

    def menu_state(self) -> MenuState | None:
        """Read the top window, not a cached parent or the last custom selection."""
        def ram(va: int, count: int) -> list[int] | None:
            if va % 4 or not FW_DATA.SYS_PA_BASE <= va <= FW_DATA.SYS_PA_LIMIT - count * 4:
                return None
            return self.read_words(va, count)

        if self.read_words(FW_DATA.DISP_VA_STATE_VA, 1)[0] != 2:
            return None
        stack = _ptr(self.read_words(FW_DATA.UI_STACK_PTR_VA, 2))
        header = ram(stack, 6)
        if not header:
            return None
        stride, capacity, depth = header[:3]
        if stride != 8 or not 0 < depth <= capacity <= 256:
            return None
        top = ram(_ptr(header[4:]) + stride * (depth - 1), 2)
        window = ram(_ptr(top), 23) if top else None
        if not window:
            return None
        desc = ram(_ptr(window[20:]), 9)
        if not desc:
            return None
        # win + 0x32 (scroll offset), +0x58 (visible row), +0x50 (PageDesc).
        row = (window[12] >> 16) + (window[22] & 0xffff)
        count = desc[8] & 0xffff
        if row >= count:
            return None
        return MenuState(window[0] >> 16, row, count, _ptr(desc[4:]), _ptr(desc[6:]))

    def _wait_menu(self, page: int, row: int | None, timeout: float) -> MenuState:
        deadline = time.monotonic() + timeout
        previous = None
        while True:
            state = self.menu_state()
            if state and state.page == page and (row is None or state.row == row) and state == previous:
                return state
            previous = state
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Expected page={page:#x} row={row}, last={state}")
            time.sleep(0.12)

    def wait_menu_page(self, page: int, timeout: float = 12) -> MenuState:
        return self._wait_menu(page, None, timeout)

    def wait_cursor(self, page: int, row: int, timeout: float = 12) -> MenuState:
        return self._wait_menu(page, row, timeout)

    def wait_screen_stable(
        self, out_png: Path | None = None, *, region: Region | None = None,
        before: Frame | None = None, verify: Callable[[], bool] | None = None,
        timeout: float = 12, samples: int = 3, interval: float = 0.25,
    ) -> Frame:
        """Require consecutive equal RGB samples after a verified change. Save that exact frame."""
        if samples < 2 or interval <= 0 or timeout <= 0:
            raise ValueError("Need >=2 samples, positive interval and timeout")
        baseline = before.pixels(region) if before else None
        deadline = time.monotonic() + timeout
        last = None
        streak = 0
        while True:
            frame = self._capture()
            pixels = frame.pixels(region)
            ready = verify is None or verify()
            if ready and pixels != baseline:
                streak = streak + 1 if pixels == last else 1
                if streak >= samples:
                    if out_png:
                        frame.save(out_png)
                    return frame
            else:
                streak = 0
            last = pixels
            if time.monotonic() >= deadline:
                diagnostic = (out_png.with_suffix(".timeout.png") if out_png
                              else RUN_DIR / "last_timeout.png")
                frame.save(diagnostic)
                raise TimeoutError(f"ready={ready}, changed={pixels != baseline}, stable={streak}/{samples}, "
                                   f"menu={self.menu_state()}, last frame={diagnostic}")
            time.sleep(interval)

    def press_and_verify(
        self, key: str, verify: Callable[[], bool], *, out_png: Path | None = None,
        region: Region | None = None, timeout: float = 12, hold: float = 0.38,
    ) -> Frame:
        """Press once. A delayed OK, toggle or save must never be replayed automatically."""
        if verify():
            raise ValueError(f"{key}: postcondition already true before keypress")
        if timeout <= 0 or hold <= 0:
            raise ValueError("Timeout and hold must be positive")
        before = self._capture()
        before.pixels(region)  # reject invalid crops before any side effects
        self.key(key, hold=hold, delay=0.32)
        try:
            return self.wait_screen_stable(out_png, before=before, verify=verify,
                                           region=region, timeout=timeout)
        except TimeoutError as exc:
            raise TimeoutError(f"{key} sent once: {exc}") from exc

    def _check_right(self, state: MenuState, expected: int) -> None:
        # Some rows toggle a setting on Right. Check the actual transition before sending it.
        table = _ptr(self.read_words(state.events_va + state.row * 8, 2)) if state.events_va else 0
        if table:
            for i in range(32):
                event = self.read_words(table + i * 32, 8)
                if event[0] == 0x3f7:
                    break
                if event[0] == 0x2b2:
                    target = _ptr(event[6:])
                    if target == expected and target not in (0x6e2, 0x6e3):
                        return
                    raise ValueError(f"Right at {state} leads to {target:#x}, expected {expected:#x}")
        raise ValueError(f"No verified Right transition at {state}")

    def navigate_menu(
        self, path: Sequence[tuple[int, int | None]], *, out_png: Path | None = None,
        timeout: float = 12, max_steps: int = 100,
    ) -> MenuState:
        """Starting on the first page, move to each absolute row. Right enters the next page only."""
        if not path or any(row is None for _, row in path[:-1]):
            raise ValueError("Supply (page, row) steps. Only the final row may be None")
        state = self.wait_menu_page(path[0][0], timeout)
        steps = 0

        def move(key: str, page: int, row: int | None) -> MenuState:
            nonlocal steps
            if steps >= max_steps or self.menu_state() != state:
                raise RuntimeError(f"Navigation interrupted before {key}, expected {state}, steps={steps}")
            steps += 1

            def reached() -> bool:
                current = self.menu_state()
                if not current or current.page != page:
                    return False
                if row is None:
                    return True
                # A single press can skip hidden rows. Accept progress only toward
                # the target within the same list, never wrap around or overshoot.
                if current.items_va != state.items_va:
                    return False
                if key == "down":
                    return state.row < current.row <= row
                return row <= current.row < state.row

            self.press_and_verify(key, reached, timeout=timeout)
            return self.wait_menu_page(page, timeout)

        for index, (page, target) in enumerate(path):
            if index:
                self._check_right(state, page)
                state = move("right", page, None)
            if target is None:
                break
            if not 0 <= target < state.count:
                raise ValueError(f"Row {target} outside {state}")
            while state.row != target:
                state = move("down" if state.row < target else "up", page, target)
        self.wait_screen_stable(out_png, verify=lambda: self.menu_state() == state, timeout=timeout)
        return state

    def wait_liveview(self, mode: int | None = None, *, timeout: float = 15,
                      counter_va: int | None = None) -> int:
        """Observe two frame changes in the requested mode, even on a static test chart."""
        if mode not in (None, 0, 1):
            raise ValueError("mode must be 0 (photo), 1 (video) or None")
        deadline = time.monotonic() + timeout
        previous = None
        changes = 0
        while True:
            shoot = self.read_words(FW_DATA.SHOOT_MODE_VA, 1)[0]
            display = self.read_words(FW_DATA.DISP_VA_STATE_VA, 1)[0]
            sample = None
            if display <= 1 and shoot in (0, 1) and mode in (None, shoot):
                if counter_va is not None:
                    sample = (shoot, counter_va, self.read_words(counter_va, 1)[0])
                else:
                    for base in (FW_DATA.DISP1_BASE, FW_DATA.DISP0_BASE):
                        if self.read_words(base + FW_DATA.DISP_DIRECT_CTRL, 1)[0] & 3 == 3:
                            y = _ptr(self.read_words(base + FW_DATA.DISP_DIRECT_Y, 2))
                            if y:
                                sample = (shoot, base, y)
                                break
            if not sample or not previous or sample[:2] != previous[:2]:
                changes = 0
            elif sample != previous:
                changes += 1
                if changes >= 2:
                    return shoot
            previous = sample
            if time.monotonic() >= deadline:
                raise TimeoutError(f"LiveView expected={mode}, mode={shoot}, display={display}, "
                                   f"sample={sample}, changes={changes}")
            time.sleep(0.10)

    def ok_and_wait_parent(self, timeout: float = 6.0) -> bool:
        before = self.read_words(MENU_VA, 1)[0]
        self.key("ok", 1, hold=0.38, delay=0.30)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.read_words(MENU_VA, 1)[0] > before:
                time.sleep(0.40)
                return True
            time.sleep(0.15)
        return False

    def wait_loader(self, expect: str, timeout: float = 20.0) -> dict:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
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
