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
  python3 tools/z52_ctl.py lut-status | lut-set <off|1..8|slot1..slot8|rescan> [...]
  python3 tools/z52_ctl.py log-lut-status | log-lut-set <off|rec709|1..8|slot1..slot8|force=0|1|rescan> [...]
  python3 tools/z52_ctl.py nraw-status | nraw-set <normal|basic|low|fine|4k16x9|4k3x2|6k16x9|6k3x2|force=0|1> ...
  python3 tools/z52_ctl.py loader-status | loader-inject <path-to-WL.PATCH>
  python3 tools/z52_ctl.py vfs-status | vfs-stage [--dir <sd_root>] [--clear] [<rel_path>=<local_file> ...]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from firmware.z52_c120.symbols import CORE_RAM_SIZE, FW_DATA, STATE_RAM_VA  # noqa: E402

# Fixed core RAM offsets (verified by _Static_assert in runtime/z52_ram.h)
GATE_STATE_VA = STATE_RAM_VA + 0x00
PERSIST_STATE_VA = STATE_RAM_VA + 0x40
MENU_STATE_VA = STATE_RAM_VA + 0x60
LOADER_STATE_VA = 0x0A165FF000
LOADER_ABI_VERSION = 2
LOADER_MANIFEST_SCHEMA_VERSION = 2

# QEMU SD mailboxes ("QSD1" single-file & "QSD2" multi-file VFS)
QEMU_STAGING_VA = 0x0A165E0000
QEMU_EXT_PAYLOAD_VA = 0x0A18000000

QEMU_VFS_VA = 0x0A165EF000
QEMU_VFS_MAGIC = 0x51534432  # "QSD2"
QEMU_VFS_MAX_FILES = 32
QEMU_VFS_HDR_SIZE = 64
QEMU_VFS_ENTRY_SIZE = 64
QEMU_VFS_DIR_SIZE = QEMU_VFS_HDR_SIZE + QEMU_VFS_MAX_FILES * QEMU_VFS_ENTRY_SIZE  # 2,112 B
QEMU_VFS_PAYLOAD_BASE = 0x0A18200000
QEMU_VFS_ALIGN = 64
QEMU_VFS_FLAG_READY = 1

# SNOR Persistence Word 2 (item 0x0F20: 4-bit photo_lut + 4-bit log_lut)
PERSIST_WORD2_VA = getattr(FW_DATA, "PERSIST_WORD2_VA", 0x0A03EA23C8)
PERSIST_WORD3_VA = getattr(FW_DATA, "PERSIST_WORD3_VA", 0x0A03EA23F8)
PERSIST_MAGIC_MASK = 0xE000
PERSIST_MAGIC_VAL = 0xA000

# Fixed DRAM LUT pool (256 KB, 0x0A165A0000..0x0A165DFFFF)
LUT_POOL_PHOTO_VA = 0x0A165A0000
LUT_POOL_VIDEO_VA = 0x0A165C0000
LUT_POOL_SLOT_STRIDE = 0x4000

SOCK_DEFAULT = Path(os.environ.get("Z52_RUN_DIR", str(Path.home() / "z52-qemu-build" / "run_z52"))) / "qmp.sock"
MANIFEST_DEFAULT = ROOT / "build" / "default" / "manifest.json"
MANIFEST_FULL = ROOT / "build" / "full" / "manifest.json"

PHOTO_LUT_HEADER = ROOT / "features" / "photo" / "photo_lut" / "photo_lut.h"
LOG_LUT_HEADER = ROOT / "features" / "video" / "log_lut" / "z52_log_lut.h"
LUT_IO_HEADER = ROOT / "runtime" / "z52_lut_io.h"

STATE_NAMES = {0: "INERT", 1: "ARMED", 2: "DISARMED"}
SRC_NAMES = {0: "NONE", 1: "SD_FILE", 2: "CMD", 3: "MENU"}
LOG_NAMES = {0: "N-Log", 1: "S-Log3", 2: "Log3G10"}
LOG_LUT_NAMES = {
    0: "OFF",
    1: "1: Rec.709",
    2: "2: (Empty)",
    3: "3: (Empty)",
    4: "4: (Empty)",
    5: "5: (Empty)",
    6: "6: (Empty)",
    7: "7: (Empty)",
    8: "8: (Empty)",
}
FC_NAMES = {0: "OFF", 1: "ARRI IRE", 2: "SmallHD"}
SHUTTER_NAMES = {0: "Stock", 1: "Leica M", 2: "Mech DSLR", 3: "Film Click"}
LUT_NAMES = {
    0: "OFF",
    1: "1: Slide 50",
    2: "2: Neg 400",
    3: "3: (Empty)",
    4: "4: (Empty)",
    5: "5: (Empty)",
    6: "6: (Empty)",
    7: "7: (Empty)",
    8: "8: (Empty)",
}
NRAW_QUAL_NAMES = {0: "Normal 1.5", 1: "Basic 1.0", 2: "Low 0.8", 3: "Fine 2.0"}
NRAW_FMT_NAMES = {0: "4K 16:9", 1: "4K 3:2 OG", 2: "6K 16:9", 3: "6K 3:2 OG"}
LOADER_SRC_NAMES = {0: "NONE", 1: "SD_A", 2: "SD_B", 3: "QEMU_MAILBOX", 4: "SKIPPED"}
LOADER_ST_NAMES = {
    0x00: "IDLE", 0x01: "OK", 0x02: "NO_FILE", 0x03: "READ_ERR",
    0x04: "BAD_HDR", 0x05: "BAD_ABI", 0x06: "BAD_ID", 0x07: "BAD_CRC",
    0x0E: "INIT_FAIL", 0x0F: "SKIPPED",
}

# Canonical default v2 (512 B) field layouts: name -> (offset, elem_size, total_size)
PHOTO_LUT_V2_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "loaded_mask": (0x44, 4, 4),
    "imported_mask": (0x48, 4, 4),
    "scan_done": (0x4C, 4, 4),
    "rescan_req": (0x50, 4, 4),
    "last_vfs_gen": (0x54, 4, 4),
    "load_errors": (0x58, 4, 4),
    "slot_crc": (0x5C, 4, 32),
    "slot_src": (0x7C, 1, 8),
    "slot_names": (0x84, 32, 256),
    "slot_shorts": (0x184, 8, 64),
}

LOG_LUT_V2_DEFAULTS: dict[str, tuple[int, int, int]] = {
    "persist_loaded": (0x38, 4, 4),
    "persist_saves": (0x3C, 4, 4),
    "loaded_mask": (0x40, 4, 4),
    "imported_mask": (0x44, 4, 4),
    "scan_done": (0x48, 4, 4),
    "rescan_req": (0x4C, 4, 4),
    "last_vfs_gen": (0x50, 4, 4),
    "load_errors": (0x54, 4, 4),
    "slot_crc": (0x58, 4, 32),
    "slot_src": (0x78, 1, 8),
    "slot_names": (0x80, 32, 256),
    "slot_shorts": (0x180, 8, 64),
}


class QmpClient:
    def __init__(self, sock_path: Path, timeout: float = 5.0) -> None:
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        self.s.connect(str(sock_path))
        self._buf = b""
        self._recv()
        self.cmd("qmp_capabilities")

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass

    def _recv(self) -> dict[str, Any]:
        while b"\n" not in self._buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("QMP connection closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line.decode())

    def cmd(self, execute: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        req: dict[str, Any] = {"execute": execute}
        if arguments is not None:
            req["arguments"] = arguments
        self.s.sendall((json.dumps(req) + "\n").encode())
        # Discard asynchronous QMP event packets (STOP/RESUME/etc.)
        while True:
            resp = self._recv()
            if "event" not in resp:
                return resp

    def hmp(self, line: str) -> str:
        return self.cmd("human-monitor-command", {"command-line": line}).get("return", "")


def qmp_try_cont(sock_path: Path, timeout: float = 0.8) -> bool:
    """Best-effort QMP `cont` after a standalone GDB write so QEMU never stays paused."""
    if not sock_path.exists():
        return False
    qmp: QmpClient | None = None
    try:
        qmp = QmpClient(sock_path, timeout=timeout)
        st = qmp.cmd("query-status").get("return", {})
        if not st.get("running", True):
            qmp.cmd("cont")
        return True
    except (OSError, TimeoutError, EOFError, json.JSONDecodeError, ValueError):
        return False
    finally:
        if qmp is not None:
            qmp.close()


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


def read_bytes(qmp: QmpClient, addr: int, length: int) -> bytes:
    """Read arbitrary bytes from guest RAM via QMP HMP `xp /Nwx`."""
    if length <= 0:
        return b""
    aligned = addr & ~3
    lead = addr - aligned
    nwords = (lead + length + 3) // 4
    words = read_words(qmp, aligned, nwords)
    raw = b"".join(w.to_bytes(4, "little") for w in words)
    return raw[lead : lead + length]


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


class _GdbSession:
    """Minimal QEMU GDB RSP (-s) memory read/write session."""

    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.s.sendall(b"+")

    def __enter__(self) -> _GdbSession:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            self.send_pkt("D")
        except OSError:
            pass
        finally:
            try:
                self.s.close()
            except OSError:
                pass

    def send_pkt(self, payload: str) -> str:
        csum = sum(payload.encode()) & 0xFF
        self.s.sendall(f"${payload}#{csum:02x}".encode())
        buf = b""
        while True:
            chunk = self.s.recv(4096)
            if not chunk:
                break
            buf += chunk
            if b"#" in buf and len(buf.split(b"#", 1)[1]) >= 2:
                break
        self.s.sendall(b"+")
        if b"$" in buf:
            return buf.split(b"$", 1)[1].split(b"#", 1)[0].decode(errors="replace")
        return ""

    def read_bytes(self, addr: int, length: int, chunk_size: int = 1024) -> bytes:
        out = bytearray()
        for off in range(0, length, chunk_size):
            n = min(chunk_size, length - off)
            reply = self.send_pkt(f"m{addr + off:x},{n:x}")
            if not reply or (len(reply) == 3 and reply.startswith("E")):
                raise RuntimeError(f"GDB memory read failed at {addr + off:#x}: {reply!r}")
            piece = bytes.fromhex(reply)
            if len(piece) != n:
                raise RuntimeError(
                    f"GDB short read at {addr + off:#x}: expected {n} B, got {len(piece)} B"
                )
            out.extend(piece)
        return bytes(out)

    def write_bytes(self, addr: int, data: bytes, chunk_size: int = 1024) -> None:
        for off in range(0, len(data), chunk_size):
            piece = data[off : off + chunk_size]
            reply = self.send_pkt(f"M{addr + off:x},{len(piece):x}:{piece.hex()}")
            if reply != "OK":
                raise RuntimeError(f"GDB memory write failed at {addr + off:#x}: {reply!r}")


def gdb_read_bytes(host: str, port: int, addr: int, length: int, chunk_size: int = 1024) -> bytes:
    """Read arbitrary bytes from guest virtual memory via QEMU GDB RSP (-s)."""
    with _GdbSession(host, port) as gdb:
        return gdb.read_bytes(addr, length, chunk_size=chunk_size)


def gdb_write_bytes(host: str, port: int, addr: int, data: bytes, chunk_size: int = 1024) -> None:
    """Write arbitrary bytes to guest virtual memory via QEMU GDB RSP (-s)."""
    with _GdbSession(host, port) as gdb:
        gdb.write_bytes(addr, data, chunk_size=chunk_size)


def gdb_write_u32(host: str, port: int, addr: int, val: int) -> None:
    """Write a little-endian uint32 to guest virtual memory via QEMU GDB RSP (-s)."""
    gdb_write_bytes(host, port, addr, val.to_bytes(4, "little"))


# ---- SNOR persistence word CRC-8 decoder (mirrors runtime/z52_persist.c) ----


def _crc8_16(payload: int) -> int:
    crc = 0
    for i in range(2):
        crc ^= (payload >> (i * 8)) & 0xFF
        for _ in range(8):
            crc = ((crc << 1) ^ (0x07 if (crc & 0x80) else 0)) & 0xFF
    return crc


def decode_persist_word(word: int) -> dict[str, Any]:
    """Decode a 32-bit Nikon SNOR persistence word (0x0F0B or 0x0F20)."""
    stock_byte = word & 0xFF
    if (word >> 8) == 0:
        return {
            "valid": False,
            "factory_empty": True,
            "stock_byte": hex(stock_byte),
            "payload": "0x0",
            "payload_int": 0,
            "crc8": "0x00",
        }
    payload = (word >> 8) & 0xFFFF
    chk = (word >> 24) & 0xFF
    magic_ok = (payload & PERSIST_MAGIC_MASK) == PERSIST_MAGIC_VAL
    crc_ok = _crc8_16(payload) == chk
    valid = magic_ok and crc_ok
    return {
        "valid": valid,
        "factory_empty": False,
        "stock_byte": hex(stock_byte),
        "payload": hex(payload),
        "payload_int": payload,
        "crc8": f"{chk:#04x}",
        "magic_ok": magic_ok,
        "crc_ok": crc_ok,
    }


# ---- C struct offset parser (auto-syncs with photo_lut.h / z52_log_lut.h) ----

_BASE_C_TYPES: dict[str, tuple[int, int]] = {
    "char": (1, 1),
    "int8_t": (1, 1),
    "uint8_t": (1, 1),
    "int16_t": (2, 2),
    "uint16_t": (2, 2),
    "int": (4, 4),
    "int32_t": (4, 4),
    "uint32_t": (4, 4),
    "int64_t": (8, 8),
    "uint64_t": (8, 8),
    "uintptr_t": (8, 8),
    "size_t": (8, 8),
}


def _strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def _eval_c_dim(expr: str, macros: dict[str, int]) -> int:
    tok = expr.strip()
    if tok in macros:
        return macros[tok]
    m = re.fullmatch(r"(0x[0-9a-fA-F]+|\d+)[uUlL]*", tok)
    if m:
        return int(m.group(1), 0)
    # Substitute known macros and evaluate simple arithmetic like (8 + 1)
    replaced = re.sub(r"\b([A-Za-z_]\w*)\b", lambda mo: str(macros.get(mo.group(1), mo.group(1))), tok)
    replaced = re.sub(r"(0x[0-9a-fA-F]+|\d+)[uUlL]+", r"\1", replaced)
    if re.fullmatch(r"[0-9a-fA-FxX+\-*/()\s]+", replaced):
        return int(eval(replaced, {"__builtins__": {}}, {}))  # noqa: S307
    raise ValueError(f"Unsupported C array dim: {expr!r}")


def _parse_c_macros(text: str) -> dict[str, int]:
    macros: dict[str, int] = {}
    for m in re.finditer(r"^\s*#define\s+([A-Za-z_]\w*)\s+\(?((?:0x[0-9a-fA-F]+|\d+))[uUlL]*\)?\s*$", text, re.M):
        macros[m.group(1)] = int(m.group(2), 0)
    return macros


def _parse_c_struct_layout(
    header_paths: list[Path],
    target_typedef: str,
    defaults: dict[str, tuple[int, int, int]],
) -> dict[str, tuple[int, int, int]]:
    """Compute field -> (offset, elem_size, total_size) from C headers, falling back to defaults."""
    macros: dict[str, int] = {}
    combined_structs: list[tuple[str, str]] = []
    static_asserts: dict[str, int] = {}

    for hp in header_paths:
        if not hp.exists():
            continue
        clean = _strip_c_comments(hp.read_text(encoding="utf-8", errors="replace"))
        macros.update(_parse_c_macros(clean))
        for sm in re.finditer(r"typedef\s+struct(?:\s+\w+)?\s*\{([^}]*)\}\s*(\w+)\s*;", clean, re.S):
            combined_structs.append((sm.group(2), sm.group(1)))
        for am in re.finditer(
            rf"_Static_assert\s*\(\s*offsetof\s*\(\s*{re.escape(target_typedef)}\s*,\s*(\w+)\s*\)\s*==\s*(0x[0-9a-fA-F]+|\d+)[uUlL]*",
            clean,
        ):
            static_asserts[am.group(1)] = int(am.group(2), 0)

    # First compute size/align/fields for each typedef struct in order
    struct_info: dict[str, tuple[int, int, dict[str, tuple[int, int, int]]]] = {}
    for sname, body in combined_structs:
        off = 0
        max_align = 1
        fields: dict[str, tuple[int, int, int]] = {}
        ok = True
        for stmt in body.split(";"):
            stmt = stmt.strip()
            if not stmt or stmt.startswith("#"):
                continue
            fm = re.match(
                r"^(?:const\s+|volatile\s+)?([A-Za-z_]\w*)\s+([A-Za-z_]\w*)((?:\s*\[[^\]]+\])*)$",
                stmt,
            )
            if not fm:
                ok = False
                break
            ctype, fname, arr_part = fm.group(1), fm.group(2), fm.group(3)
            if ctype in _BASE_C_TYPES:
                base_sz, align = _BASE_C_TYPES[ctype]
                sub_fields = None
            elif ctype in struct_info:
                base_sz, align, sub_fields = struct_info[ctype]
            else:
                ok = False
                break
            dims: list[int] = []
            if arr_part:
                try:
                    for dm in re.finditer(r"\[([^\]]+)\]", arr_part):
                        dims.append(_eval_c_dim(dm.group(1), macros))
                except ValueError:
                    ok = False
                    break
            off = (off + align - 1) & ~(align - 1)
            max_align = max(max_align, align)
            if not dims:
                total = base_sz
                elem = base_sz
            elif len(dims) == 1:
                total = base_sz * dims[0]
                elem = base_sz
            else:
                # e.g. char slot_names[8][32] -> elem_size = 32, total = 256
                inner = 1
                for d in dims[1:]:
                    inner *= d
                elem = base_sz * inner
                total = elem * dims[0]
            fields[fname] = (off, elem, total)
            if sub_fields and not dims:
                for sf_name, (sf_off, sf_elem, sf_tot) in sub_fields.items():
                    fields.setdefault(sf_name, (off + sf_off, sf_elem, sf_tot))
            off += total
        if ok:
            total_sz = (off + max_align - 1) & ~(max_align - 1)
            struct_info[sname] = (total_sz, max_align, fields)

    result = dict(defaults)
    if target_typedef in struct_info:
        _, _, parsed = struct_info[target_typedef]
        for k, v in parsed.items():
            result[k] = v
    for k, forced_off in static_asserts.items():
        if k in result:
            _, elem, tot = result[k]
            result[k] = (forced_off, elem, tot)
    return result


# ---- "QSD2" multi-file QEMU VFS staging helpers ----


def normalize_vfs_rel_path(rel_path: str) -> str:
    """Normalize a relative SD path to backslash-separated ASCII (<= 47 chars)."""
    norm = rel_path.replace("/", "\\").strip()
    while norm.startswith("\\"):
        norm = norm[1:]
    while "\\\\" in norm:
        norm = norm.replace("\\\\", "\\")
    if not norm:
        raise ValueError("Empty VFS relative path")
    encoded = norm.encode("ascii")
    if len(encoded) > 47:
        raise ValueError(f"VFS relative path too long (>47 bytes): {norm!r}")
    return norm


def collect_vfs_dir_files(sd_root: Path) -> list[tuple[str, Path]]:
    """Discover photo v4 and video v3 LUTs, including FAT short names."""
    root = Path(sd_root)
    if not root.is_dir():
        raise FileNotFoundError(f"SD root directory not found: {root}")

    found: list[tuple[str, Path]] = []
    seen: set[str] = set()

    for subdir in ("PHOTO", "VIDEO"):
        # Match case-insensitively across Z52/LUTS/{PHOTO,VIDEO}
        cand_dir = root / "Z52" / "LUTS" / subdir
        if not cand_dir.is_dir():
            # Fallback case-insensitive search
            for p in root.rglob("*"):
                if p.is_dir() and p.relative_to(root).as_posix().upper() == f"Z52/LUTS/{subdir}":
                    cand_dir = p
                    break
        if cand_dir.is_dir():
            suffixes = (".ZLUT", ".ZLT", ".ZLU") if subdir == "VIDEO" else (
                ".ZPLUT", ".ZPL", ".ZPLU", ".ZLUT", ".ZLT")
            for f in sorted(cand_dir.iterdir(), key=lambda x: x.name.upper()):
                if f.is_file() and f.suffix.upper() in suffixes:
                    rel = f"Z52\\LUTS\\{subdir}\\{f.name.upper()}"
                    if rel.upper() not in seen:
                        seen.add(rel.upper())
                        found.append((rel, f))

    return found


def build_qsd2_image(
    files: list[tuple[str, bytes]],
    generation: int,
    payload_base: int = QEMU_VFS_PAYLOAD_BASE,
) -> tuple[bytes, bytes, list[dict[str, Any]]]:
    """Build the 2,112-byte QSD2 directory blob and 64B-aligned packed payload blob."""
    if len(files) > QEMU_VFS_MAX_FILES:
        raise ValueError(f"Too many VFS files ({len(files)} > {QEMU_VFS_MAX_FILES})")
    if payload_base % QEMU_VFS_ALIGN != 0:
        raise ValueError(f"payload_base must be {QEMU_VFS_ALIGN}B-aligned: {payload_base:#x}")

    payload_buf = bytearray()
    entries_buf = bytearray()
    manifest: list[dict[str, Any]] = []

    for rel_raw, data in files:
        norm = normalize_vfs_rel_path(rel_raw)
        rel_bytes = norm.encode("ascii")
        rel_padded = rel_bytes + bytes(48 - len(rel_bytes))

        # Align offset within payload_buf to 64 bytes
        pad = (-len(payload_buf)) & (QEMU_VFS_ALIGN - 1)
        if pad:
            payload_buf.extend(bytes(pad))
        p_va = payload_base + len(payload_buf)
        payload_buf.extend(data)

        entries_buf.extend(struct.pack("<QII48s", p_va, len(data), QEMU_VFS_FLAG_READY, rel_padded))
        manifest.append(
            {
                "rel_path": norm,
                "payload_va": hex(p_va),
                "size": len(data),
                "crc32": f"{(zlib.crc32(data) & 0xFFFFFFFF):#010x}",
            }
        )

    # Zero-fill remaining directory slots up to 32 entries
    remaining = QEMU_VFS_MAX_FILES - len(files)
    entries_buf.extend(bytes(remaining * QEMU_VFS_ENTRY_SIZE))

    hdr = struct.pack(
        "<16I",
        QEMU_VFS_MAGIC,
        len(files),
        generation & 0xFFFFFFFF,
        *([0] * 13),
    )
    dir_blob = hdr + bytes(entries_buf)
    assert len(dir_blob) == QEMU_VFS_DIR_SIZE
    return (dir_blob, bytes(payload_buf), manifest)


def vfs_stage_files(
    host: str,
    port: int,
    file_specs: list[tuple[str, Path | bytes]],
    generation: int | None = None,
    payload_base: int = QEMU_VFS_PAYLOAD_BASE,
) -> dict[str, Any]:
    """Stage multiple files into QEMU 'QSD2' VFS at 0x0A165EF000 with atomic generation bump."""
    loaded: list[tuple[str, bytes]] = []
    for rel_path, src in file_specs:
        data = src if isinstance(src, (bytes, bytearray)) else Path(src).read_bytes()
        loaded.append((rel_path, bytes(data)))

    with _GdbSession(host, port) as gdb:
        if generation is None:
            cur_hdr = gdb.read_bytes(QEMU_VFS_VA, 12)
            cur_magic, _cur_cnt, cur_gen = struct.unpack("<III", cur_hdr)
            if cur_magic == QEMU_VFS_MAGIC:
                generation = (cur_gen + 1) & 0xFFFFFFFF
                if generation == 0:
                    generation = 1
            else:
                generation = 1

        dir_blob, payload_blob, manifest = build_qsd2_image(
            loaded, generation=generation, payload_base=payload_base
        )

        # Write payloads first, then entry table, then header (generation bump last)
        if payload_blob:
            gdb.write_bytes(payload_base, payload_blob)
        gdb.write_bytes(QEMU_VFS_VA + QEMU_VFS_HDR_SIZE, dir_blob[QEMU_VFS_HDR_SIZE:])
        gdb.write_bytes(QEMU_VFS_VA, dir_blob[:QEMU_VFS_HDR_SIZE])

    return {
        "vfs_va": hex(QEMU_VFS_VA),
        "payload_base": hex(payload_base),
        "generation": generation,
        "count": len(loaded),
        "total_payload_bytes": len(payload_blob),
        "files": manifest,
    }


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


def _read_loader_manifest_meta(path: Path | None) -> tuple[dict[str, Any], int, int] | None:
    if path is None:
        return None
    if not path.exists():
        raise ValueError(f"Loader manifest not found: {path}")
    mdoc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(mdoc, dict):
        raise ValueError(f"Loader manifest must be a JSON object: {path}")
    abi = mdoc.get("abi_version")
    if isinstance(abi, bool) or not isinstance(abi, int) or abi != LOADER_ABI_VERSION:
        raise ValueError(
            f"Unsupported loader manifest abi_version={abi!r} in {path} "
            f"(only Loader v{LOADER_ABI_VERSION} is supported)"
        )
    schema = mdoc.get("schema_version")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != LOADER_MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"Unsupported loader manifest schema_version={schema!r} in {path} "
            f"(expected {LOADER_MANIFEST_SCHEMA_VERSION})"
        )
    raw_slots = mdoc.get("slots")
    if not isinstance(raw_slots, list) or not raw_slots or not all(isinstance(s, dict) for s in raw_slots):
        raise ValueError(f"Loader v2 manifest {path} missing required structured 'slots' list")
    lid_raw = mdoc.get("loader_id")
    if isinstance(lid_raw, bool) or lid_raw is None:
        raise ValueError(f"Loader v2 manifest {path} missing valid non-zero 'loader_id'")
    try:
        lid = int(lid_raw, 0) if isinstance(lid_raw, str) else int(lid_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Loader v2 manifest {path} has invalid 'loader_id': {lid_raw!r}") from exc
    if lid <= 0 or lid > 0xFFFFFFFF:
        raise ValueError(f"Loader v2 manifest {path} requires non-zero uint32 'loader_id', got {lid_raw!r}")
    return mdoc, abi, lid


def _decode_cstr(buf: bytes) -> str:
    return buf.split(b"\x00", 1)[0].decode("ascii", errors="replace")


def _extract_slot_bank_fields(
    raw: bytes,
    layout: dict[str, tuple[int, int, int]],
    *,
    include_persist: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {}

    def _u32(name: str) -> int:
        off, _, _ = layout[name]
        return struct.unpack_from("<I", raw, off)[0] if off + 4 <= len(raw) else 0

    if include_persist:
        out["persist_loaded"] = bool(_u32("persist_loaded"))
        out["persist_saves"] = _u32("persist_saves")

    out["loaded_mask"] = hex(_u32("loaded_mask"))
    out["imported_mask"] = hex(_u32("imported_mask"))
    out["scan_done"] = bool(_u32("scan_done"))
    out["rescan_req"] = bool(_u32("rescan_req"))
    out["last_vfs_gen"] = _u32("last_vfs_gen")
    out["load_errors"] = _u32("load_errors")

    crc_off, _, crc_tot = layout["slot_crc"]
    if crc_off + crc_tot <= len(raw):
        crcs = struct.unpack_from("<8I", raw, crc_off)
        out["slot_crcs"] = [f"{c:#010x}" for c in crcs]
    else:
        out["slot_crcs"] = []

    src_off, src_elem, src_tot = layout["slot_src"]
    srcs: list[Any] = []
    if src_off + src_tot <= len(raw):
        fmt = "<8I" if src_elem == 4 else "<8B"
        for val in struct.unpack_from(fmt, raw, src_off):
            if 0x41 <= val <= 0x5A or 0x61 <= val <= 0x7A:
                srcs.append(chr(val))
            else:
                srcs.append(val)
    out["slot_srcs"] = srcs

    names_off, name_stride, names_tot = layout["slot_names"]
    slot_names: list[str] = []
    if names_off + names_tot <= len(raw):
        for i in range(8):
            chunk = raw[names_off + i * name_stride : names_off + (i + 1) * name_stride]
            slot_names.append(_decode_cstr(chunk))
    out["slot_names"] = slot_names

    shorts_off, short_stride, shorts_tot = layout["slot_shorts"]
    slot_shorts: list[str] = []
    if shorts_off + shorts_tot <= len(raw):
        for i in range(8):
            chunk = raw[shorts_off + i * short_stride : shorts_off + (i + 1) * short_stride]
            slot_shorts.append(_decode_cstr(chunk))
    out["slot_shorts"] = slot_shorts

    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Inspect/control Z5 II custom firmware in QEMU.")
    ap.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to build manifest.json (auto-detects build/full or build/default if omitted)",
    )
    ap.add_argument(
        "--no-cont",
        action="store_true",
        help="Do not send best-effort QMP `cont` after GDB memory writes",
    )
    ap.add_argument("action", nargs="?", default="status")
    ap.add_argument("args", nargs=argparse.REMAINDER)
    ns = ap.parse_args(argv)

    sock = Path(os.environ.get("Z52_QMP_SOCK", str(SOCK_DEFAULT)))
    gdb_port = int(os.environ.get("Z52_GDB_PORT", "1234"))
    arg0 = ns.args[0] if ns.args else None

    def maybe_cont() -> None:
        if not ns.no_cont:
            qmp_try_cont(sock)

    if ns.action == "status":
        qmp = QmpClient(sock)
        try:
            magic, ver, state, cmd, fmask, src, ever, polls, rc = read_words(qmp, GATE_STATE_VA, 9)
        finally:
            qmp.close()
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
        maybe_cont()
        print(f"[+] Sent Z52_CMD_{ns.action.upper()} ({cmd_val}) to {GATE_STATE_VA + 0x0C:#x} via GDB :{gdb_port}")
    elif ns.action == "persist-status":
        qmp = QmpClient(sock)
        try:
            valid, payload, saves = read_words(qmp, PERSIST_STATE_VA, 3)
            pw = read_words(qmp, FW_DATA.PERSIST_WORD_VA, 1)[0]
            pw2 = read_words(qmp, PERSIST_WORD2_VA, 1)[0]
            pw3 = read_words(qmp, PERSIST_WORD3_VA, 1)[0]
        finally:
            qmp.close()
        d1 = decode_persist_word(pw)
        p1 = d1["payload_int"]
        d2 = decode_persist_word(pw2)
        p2 = d2["payload_int"]
        d3 = decode_persist_word(pw3)
        p3 = d3["payload_int"]
        w1_fields = {
            "valid": d1["valid"],
            "stock_byte": d1["stock_byte"],
            "payload": d1["payload"],
            "fc": (p1 >> 0) & 0x3 if d1["valid"] else 0,
            "shutter": (p1 >> 2) & 0x3 if d1["valid"] else 0,
            "nraw_tier": (p1 >> 6) & 0x3 if d1["valid"] else 0,
            "log": (p1 >> 8) & 0x3 if d1["valid"] else 0,
            "opengate": (p1 >> 10) & 0x3 if d1["valid"] else 0,
        }
        photo_lut_v2 = (p2 >> 0) & 0xF if d2["valid"] else 0
        log_lut_v2 = (p2 >> 4) & 0xF if d2["valid"] else 0
        w2_fields = {
            "valid": d2["valid"],
            "stock_byte": d2["stock_byte"],
            "payload": d2["payload"],
            "photo_lut": photo_lut_v2,
            "log_lut": log_lut_v2,
        }
        mist_v3 = (p3 >> 0) & 0x7 if d3["valid"] else 0
        grain_v3 = (p3 >> 3) & 0x7 if d3["valid"] else 0
        lut_str_enc = (p3 >> 6) & 0x3 if d3["valid"] else 0
        lut_str_v3 = (lut_str_enc + 3) & 0x3
        w3_fields = {
            "valid": d3["valid"],
            "stock_byte": d3["stock_byte"],
            "payload": d3["payload"],
            "mist": mist_v3,
            "grain": grain_v3,
            "photo_lut_strength": lut_str_v3,
        }
        print(json.dumps({
            "valid": bool(valid),
            "last_payload": hex(payload),
            "save_count": saves,
            "snor_word": hex(pw),
            "snor_word_decoded": w1_fields,
            "snor_word2_va": hex(PERSIST_WORD2_VA),
            "snor_word2": hex(pw2),
            "snor_word2_valid": d2["valid"],
            "snor_word2_photo_lut": photo_lut_v2,
            "snor_word2_log_lut": log_lut_v2,
            "snor_word2_decoded": w2_fields,
            "snor_word3_va": hex(PERSIST_WORD3_VA),
            "snor_word3": hex(pw3),
            "snor_word3_valid": d3["valid"],
            "snor_word3_decoded": w3_fields,
        }, indent=2))
    elif ns.action == "menu-status":
        qmp = QmpClient(sock)
        try:
            ve, vr, oc, se, pk, active, last_item, last_row = read_words(qmp, MENU_STATE_VA, 8)
        finally:
            qmp.close()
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
        try:
            pw = read_words(qmp, FW_DATA.PERSIST_WORD_VA, 1)[0]
            magic, ver, req, applied, va_mode, bk, applies, restores, pload, psaves, ntag, nname = read_words(qmp, log_va, 12)
        finally:
            qmp.close()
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
        maybe_cont()
        print(f"[+] Set requested_mode={mode_str} ({mode_map[mode_str]}) at {log_va + 0x08:#x}")
    elif ns.action == "log-tables":
        qmp = QmpClient(sock)
        try:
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
        finally:
            qmp.close()
        print(json.dumps(snap, indent=2))
    elif ns.action == "fc-status":
        fc_va = resolve_feature_ram_va(ns.manifest, "false_color")
        qmp = QmpClient(sock)
        try:
            (
                magic, ver, mode, frames, last_w, last_h, menu_paused,
                pload, psaves, ticks, dirty, active_disp, menu_hits, clears,
            ) = read_words(qmp, fc_va, 14)
        finally:
            qmp.close()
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
        maybe_cont()
        print(f"[+] Set false_color.mode={mode_str} ({mode_map[mode_str]}) at {fc_va + 0x08:#x}")
    elif ns.action == "shutter-status":
        sh_va = resolve_feature_ram_va(ns.manifest, "shutter_sound")
        qmp = QmpClient(sock)
        try:
            (
                magic, ver, mode, applied, applies, restores, crc32,
                pload, psaves, backed_up, redirected,
            ) = read_words(qmp, sh_va, 11)
        finally:
            qmp.close()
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
        maybe_cont()
        print(f"[+] Set shutter_sound.mode={mode_str} ({mode_map[mode_str]}) at {sh_va + 0x08:#x}")
    elif ns.action == "lut-status":
        lut_va = resolve_feature_ram_va(ns.manifest, "photo_lut")
        layout = _parse_c_struct_layout(
            [LUT_IO_HEADER, PHOTO_LUT_HEADER], "z52_photo_lut_state_t", PHOTO_LUT_V2_DEFAULTS
        )
        qmp = QmpClient(sock)
        try:
            raw = read_bytes(qmp, lut_va, 512)
        finally:
            qmp.close()
        (
            magic, ver, mode, lv_frames, jpeg_bakes, last_w, last_h, menu_paused,
            pload, psaves, osd_painted, tick_div, y_lo, y_hi, uv_lo, uv_hi, jpeg_skips,
        ) = struct.unpack_from("<17I", raw, 0)
        info: dict[str, Any] = {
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
        }
        if ver >= 2:
            bank = _extract_slot_bank_fields(raw, layout, include_persist=False)
            info.update(bank)
            if 1 <= mode <= 8 and bank["slot_names"] and bank["slot_names"][mode - 1]:
                info["mode"] = bank["slot_names"][mode - 1]
        print(json.dumps(info, indent=2))
    elif ns.action == "lut-set":
        lut_va = resolve_feature_ram_va(ns.manifest, "photo_lut")
        layout = _parse_c_struct_layout(
            [LUT_IO_HEADER, PHOTO_LUT_HEADER], "z52_photo_lut_state_t", PHOTO_LUT_V2_DEFAULTS
        )
        mode_map: dict[str, int] = {
            "off": 0, "0": 0,
            "slide": 1, "slide50": 1,
            "neg": 2, "neg400": 2,
        }
        for i in range(1, 9):
            mode_map[str(i)] = i
            mode_map[f"slot{i}"] = i
            mode_map[f"s{i}"] = i
        if not ns.args:
            print(
                "Usage: z52_ctl.py lut-set <off|1..8|slot1..slot8|slide|neg|rescan> [...]",
                file=sys.stderr,
            )
            sys.exit(2)
        for tok in ns.args:
            t = tok.lower()
            if t == "rescan":
                rescan_off = layout["rescan_req"][0]
                gdb_write_u32("127.0.0.1", gdb_port, lut_va + rescan_off, 1)
                print(f"[+] Requested photo_lut rescan at {lut_va + rescan_off:#x}")
            elif t in mode_map:
                gdb_write_u32("127.0.0.1", gdb_port, lut_va + 0x08, mode_map[t])
                print(f"[+] Set photo_lut.mode={t} ({mode_map[t]}) at {lut_va + 0x08:#x}")
            else:
                print(f"Unknown lut-set token: {tok!r}", file=sys.stderr)
                sys.exit(2)
        maybe_cont()
    elif ns.action == "nraw-status":
        nr_va = resolve_feature_ram_va(ns.manifest, "nraw_opengate")
        qmp = QmpClient(sock)
        try:
            words = read_words(qmp, nr_va, 20)
            pending, persist_failures = read_words(qmp, nr_va + 0x2F0, 2)
            checked, requests_restore, result, shadows = read_words(qmp, nr_va + 0x300, 4)
            mark, requests, applies_lv, fallbacks = read_bytes(qmp, nr_va + 0x2FC, 4)
            plan_fixes, foreign = read_words(qmp, nr_va + 0x168, 2)
            window_fixes = read_u16s(qmp, nr_va + 0x14A, 1)[0]
            window_og = read_bytes(qmp, nr_va + 0x109, 1)[0]
            proxy_fixes = read_u16s(qmp, nr_va + 0x10A, 1)[0]
            budget_caps, hdr_fixes = read_words(qmp, nr_va + 0x150, 2)
            tenc0_idx7 = read_words(qmp, FW_DATA.TENC_FACTOR_TBL0_VA + 7 * 4, 1)[0]
            tenc1_idx7 = read_words(qmp, FW_DATA.TENC_FACTOR_TBL1_VA + 7 * 4, 1)[0]
            fx4k_hw = read_u16s(qmp, 0x0A02996190 + 4, 2)
        finally:
            qmp.close()
        (
            magic, ver, qmode, fmode, applied_tenc, applied_fmt,
            active_w, active_h, est_mbps, est_mb_s, v60_safe, force_apply,
            bk_ready, applies, restores, pload, hook_hits,
        ) = words[:17]
        nctg_swapped = words[19]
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
            "pending_format": NRAW_FMT_NAMES.get(pending - 1),
            "persist_failures": persist_failures,
            "replan_pending": NRAW_FMT_NAMES.get(mark - 1),
            "replan_requests": requests,
            "lv_applies": applies_lv,
            "plan_fallbacks": fallbacks,
            "plan_type_fixes": plan_fixes,
            "foreign_table": bool(foreign),
            "window_fixes": window_fixes,
            "window_og": bool(window_og),
            "proxy_fixes": proxy_fixes,
            "restore_checked": checked, "restore_requests": requests_restore,
            "restore_result": result, "shadow_saves": shadows,
            "budget_caps": budget_caps,
            "hdr_fixes": hdr_fixes,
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
        maybe_cont()
    elif ns.action == "log-lut-status":
        ll_va = resolve_feature_ram_va(ns.manifest, "log_lut")
        layout = _parse_c_struct_layout(
            [LUT_IO_HEADER, LOG_LUT_HEADER], "z52_log_lut_state_t", LOG_LUT_V2_DEFAULTS
        )
        qmp = QmpClient(sock)
        try:
            raw = read_bytes(qmp, ll_va, 512)
        finally:
            qmp.close()
        (
            magic, ver, mode, lv_frames, sd_loaded, last_w, last_h,
            menu_paused, force_prev, osd_painted, tick_div, sd_probe_done,
            sd_lo, sd_hi,
        ) = struct.unpack_from("<14I", raw, 0)
        info = {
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
        }
        if ver >= 2:
            bank = _extract_slot_bank_fields(raw, layout, include_persist=True)
            info.update(bank)
            if 1 <= mode <= 8 and bank["slot_names"] and bank["slot_names"][mode - 1]:
                info["mode"] = bank["slot_names"][mode - 1]
        print(json.dumps(info, indent=2))
    elif ns.action == "log-lut-set":
        ll_va = resolve_feature_ram_va(ns.manifest, "log_lut")
        layout = _parse_c_struct_layout(
            [LUT_IO_HEADER, LOG_LUT_HEADER], "z52_log_lut_state_t", LOG_LUT_V2_DEFAULTS
        )
        mode_map = {
            "off": 0, "0": 0,
            "rec709": 1, "1": 1, "slot1": 1, "s1": 1,
            "film": 2, "hicon": 3, "custom": 4,
        }
        for i in range(2, 9):
            mode_map[str(i)] = i
            mode_map[f"slot{i}"] = i
            mode_map[f"s{i}"] = i
        if not ns.args:
            print(
                "Usage: z52_ctl.py log-lut-set <off|rec709|1..8|slot1..slot8|force=0|1|rescan> [...]",
                file=sys.stderr,
            )
            sys.exit(2)
        for tok in ns.args:
            t = tok.lower()
            if t == "rescan":
                rescan_off = layout["rescan_req"][0]
                gdb_write_u32("127.0.0.1", gdb_port, ll_va + rescan_off, 1)
                print(f"[+] Requested log_lut rescan at {ll_va + rescan_off:#x}")
            elif t in mode_map:
                gdb_write_u32("127.0.0.1", gdb_port, ll_va + 0x08, mode_map[t])
                print(f"[+] Set log_lut.mode={t} ({mode_map[t]}) at {ll_va + 0x08:#x}")
            elif t in ("force=0", "force=1"):
                v = int(t.split("=")[1])
                gdb_write_u32("127.0.0.1", gdb_port, ll_va + 0x20, v)
                print(f"[+] Set log_lut.force_preview={v} at {ll_va + 0x20:#x}")
            else:
                print(f"Unknown log-lut-set token: {tok!r}", file=sys.stderr)
                sys.exit(2)
        maybe_cont()
    elif ns.action == "loader-status":
        qmp = QmpClient(sock)
        try:
            words = read_words(qmp, LOADER_STATE_VA, 16)
            api_words = read_words(qmp, LOADER_STATE_VA + 0xD40, 8)
        finally:
            qmp.close()
        (
            magic, abi_ver, loaded, source, patch_crc32, patch_size,
            feature_mask, tick_cnt, hook_cnt, menu_cnt, load_errs,
            last_status, probe_ticks, done, loader_id_word, active_slots_word,
        ) = words
        if magic == 0x5A353244 and abi_ver != LOADER_ABI_VERSION:
            print(
                f"ERROR: Unsupported live loader ABI v{abi_ver} "
                f"(only Loader v{LOADER_ABI_VERSION} is supported; reflash eg2270_loader.bi).",
                file=sys.stderr,
            )
            sys.exit(2)
        info: dict[str, Any] = {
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
        }
        if magic == 0x5A353244:
            info["loader_id"] = f"{loader_id_word:#010x}"
            info["active_slots"] = active_slots_word
            api_abi, api_sz, api_lid, api_slots, vm_lo, vm_hi, bom_lo, bom_hi = api_words
            info["api_abi_version"] = api_abi
            info["api_size"] = api_sz
            info["api_loader_id"] = f"{api_lid:#010x}"
            info["api_hook_slot_count"] = api_slots
            info["slot_valid_mask"] = f"{((vm_hi << 32) | vm_lo):#018x}"
            info["before_only_mask"] = f"{((bom_hi << 32) | bom_lo):#018x}"
        try:
            meta = _read_loader_manifest_meta(ns.manifest)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)
        if meta is not None:
            mdoc, m_abi, m_lid = meta
            mismatches: list[str] = []
            if m_abi != abi_ver:
                mismatches.append(f"abi_version live=v{abi_ver} != manifest=v{m_abi}")
            if m_lid != loader_id_word:
                mismatches.append(f"loader_id live={loader_id_word:#010x} != manifest={m_lid:#010x}")
            if "slot_count" in mdoc and int(mdoc["slot_count"]) != active_slots_word:
                mismatches.append(f"slot_count live={active_slots_word} != manifest={mdoc['slot_count']}")
            info["manifest_schema_version"] = mdoc["schema_version"]
            info["manifest_match"] = len(mismatches) == 0
            if mismatches:
                info["manifest_mismatch_reasons"] = mismatches
        print(json.dumps(info, indent=2))
    elif ns.action == "loader-inject":
        if not arg0:
            print("Usage: z52_ctl.py loader-inject <path-to-WL.PATCH>", file=sys.stderr)
            sys.exit(2)
        patch_path = Path(arg0)
        raw = patch_path.read_bytes()
        hdr_summary = ""
        if len(raw) >= 64:
            p_magic, p_abi, p_lid, _p_flags, _p_lva, _p_eva, _p_dva, p_csz, p_dsz, _p_bsz, p_crc, _p_fm, _p_tag = (
                struct.unpack_from("<4sIIIIIQIIIII12s", raw, 0)
            )
            if p_magic == b"WL52":
                hdr_summary = f" [WL52 abi=v{p_abi} loader_id={p_lid:#010x} code={p_csz}B data={p_dsz}B crc={p_crc:#010x}]"
                try:
                    meta = _read_loader_manifest_meta(ns.manifest)
                except ValueError as exc:
                    print(f"ERROR: {exc}", file=sys.stderr)
                    sys.exit(2)
                if meta is not None:
                    _mdoc, m_abi, m_lid = meta
                    if p_abi != LOADER_ABI_VERSION or p_lid == 0 or m_abi != p_abi or p_lid != m_lid:
                        print(
                            f"ERROR: WL.PATCH header (abi=v{p_abi}, loader_id={p_lid:#010x}) does not match "
                            f"manifest {ns.manifest} (abi=v{m_abi}, loader_id={m_lid:#010x}). "
                            "Omit --manifest to force-inject for negative testing.",
                            file=sys.stderr,
                        )
                        sys.exit(2)
        inline_max = 0xFFC0
        if len(raw) <= inline_max:
            payload_va = 0
            dst_va = QEMU_STAGING_VA + 64
        else:
            payload_va = QEMU_EXT_PAYLOAD_VA
            dst_va = payload_va
        rel_path = b"Z52\\WL.PATCH" + bytes(32 - len(b"Z52\\WL.PATCH"))
        hdr = struct.pack("<IIIIQQ32s", 0x51534431, 1, len(raw), 0, payload_va, 0, rel_path)
        with _GdbSession("127.0.0.1", gdb_port) as gdb:
            gdb.write_bytes(dst_va, raw)
            gdb.write_bytes(QEMU_STAGING_VA, hdr)
            # Re-arm probe in case loader already timed out waiting for SD
            gdb.write_bytes(LOADER_STATE_VA + 0x34, (0).to_bytes(4, "little"))
        maybe_cont()
        print(
            f"[+] Injected {patch_path} ({len(raw)} B){hdr_summary} into QEMU SD mailbox {QEMU_STAGING_VA:#x} "
            f"(payload @ {dst_va:#x}) via GDB :{gdb_port}"
        )
    elif ns.action == "vfs-status":
        qmp = QmpClient(sock)
        try:
            raw = read_bytes(qmp, QEMU_VFS_VA, QEMU_VFS_DIR_SIZE)
        finally:
            qmp.close()
        magic, count, gen = struct.unpack_from("<III", raw, 0)
        entries: list[dict[str, Any]] = []
        valid_count = min(count, QEMU_VFS_MAX_FILES) if magic == QEMU_VFS_MAGIC else 0
        for i in range(valid_count):
            p_va, p_sz, flg, rel_raw = struct.unpack_from(
                "<QII48s", raw, QEMU_VFS_HDR_SIZE + i * QEMU_VFS_ENTRY_SIZE
            )
            entries.append(
                {
                    "index": i,
                    "rel_path": _decode_cstr(rel_raw),
                    "payload_va": hex(p_va),
                    "payload_size": p_sz,
                    "flags": hex(flg),
                }
            )
        print(json.dumps({
            "vfs_va": hex(QEMU_VFS_VA),
            "magic": hex(magic),
            "magic_ok": magic == QEMU_VFS_MAGIC,
            "count": count,
            "generation": gen,
            "entries": entries,
        }, indent=2))
    elif ns.action == "vfs-stage":
        vp = argparse.ArgumentParser(prog="z52_ctl.py vfs-stage", add_help=True)
        vp.add_argument(
            "--dir",
            dest="sd_dir",
            type=Path,
            default=None,
            help="Stage all Z52/LUTS/{PHOTO,VIDEO}/*.ZLUT files from an SD card root directory",
        )
        vp.add_argument(
            "--generation",
            type=int,
            default=None,
            help="Explicit QSD2 generation counter (default: read current + 1)",
        )
        vp.add_argument(
            "--clear",
            action="store_true",
            help="Stage an empty QSD2 directory (0 files) with bumped generation",
        )
        vp.add_argument(
            "pairs",
            nargs="*",
            help="Explicit <rel_path>=<local_file> pairs (e.g. Z52/LUTS/PHOTO/LUT01.ZLUT=/tmp/a.zlut)",
        )
        vns = vp.parse_args(ns.args)

        staged_map: dict[str, tuple[str, Path]] = {}
        if vns.sd_dir is not None:
            for rel, fpath in collect_vfs_dir_files(vns.sd_dir):
                staged_map[rel.upper()] = (rel, fpath)

        for pair in vns.pairs:
            if "=" not in pair:
                vp.error(f"Expected <rel_path>=<local_file>, got {pair!r}")
            rel_raw, local_raw = pair.split("=", 1)
            norm = normalize_vfs_rel_path(rel_raw)
            local_path = Path(local_raw)
            if not local_path.is_file():
                vp.error(f"Local file not found: {local_path}")
            staged_map[norm.upper()] = (norm, local_path)

        if not staged_map and not vns.clear:
            vp.error("Provide --dir <sd_root>, one or more <rel_path>=<local_file> pairs, or --clear")

        file_specs: list[tuple[str, Path | bytes]] = [(rel, fp) for rel, fp in staged_map.values()]
        summary = vfs_stage_files(
            "127.0.0.1",
            gdb_port,
            file_specs,
            generation=vns.generation,
        )
        maybe_cont()
        print(json.dumps(summary, indent=2))
    else:
        ap.print_help()
        sys.exit(2)


if __name__ == "__main__":
    main()
