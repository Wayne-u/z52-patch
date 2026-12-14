"""Checked binary image editor for Nikon Z5 II C1.20 MAIN (eg2270_0120i0.bi)."""
from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILE_PATH = ROOT / "firmware" / "z52_c120" / "package.json"

_PROFILE = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
_LAYOUT = _PROFILE["main_layout"]

BASE = int(_LAYOUT["base_va"], 16)                # 0x40160000
DATA_OFFSET = int(_LAYOUT["data_offset"], 16)     # 0x482b000
DATA_VA = int(_LAYOUT["data_va"], 16)             # 0xa02808000
DATA_BYTES = int(_LAYOUT["data_bytes"], 16)       # 0x40b975
MAIN_BYTES = int(_LAYOUT["main_payload_bytes"])   # 79915381 (without trailing 2B CRC16)
MAIN_SHA256 = _LAYOUT["main_payload_sha256"]


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def va_to_offset(va: int) -> int:
    if BASE <= va < BASE + DATA_OFFSET:
        return va - BASE
    if DATA_VA <= va < DATA_VA + DATA_BYTES:
        return va - DATA_VA + DATA_OFFSET
    raise ValueError(f"Unmapped Z5 II virtual address: {va:#x}")


def extent(va: int, length: int) -> int:
    require(isinstance(length, int) and length > 0, "Invalid mapped extent length")
    at = va_to_offset(va)
    require(va_to_offset(va + length - 1) == at + length - 1, "Mapped extent crosses address domain")
    return at


def branch(address: int, target: int, link: bool = False) -> bytes:
    delta = target - address
    require(delta % 4 == 0 and -(1 << 27) <= delta < (1 << 27), f"Branch out of range: {address:#x} -> {target:#x}")
    opcode = 0x94000000 if link else 0x14000000
    return struct.pack("<I", opcode | ((delta // 4) & 0x3FFFFFF))


def movz(rd: int, imm: int, w: bool = False, shift: int = 0) -> bytes:
    require(0 <= rd < 32 and 0 <= imm < 65536 and shift in (0, 16, 32, 48), "Invalid MOVZ operand")
    opcode = 0x52800000 if w else 0xD2800000
    return struct.pack("<I", opcode | ((shift // 16) << 21) | (imm << 5) | rd)


def movk(rd: int, imm: int, shift: int, w: bool = False) -> bytes:
    require(0 <= rd < 32 and 0 <= imm < 65536 and shift in (0, 16, 32, 48), "Invalid MOVK operand")
    opcode = 0x72800000 if w else 0xF2800000
    return struct.pack("<I", opcode | ((shift // 16) << 21) | (imm << 5) | rd)


class Image:
    """Checked, non-overlapping patch editor over the stock Z5 II C1.20 MAIN payload."""

    def __init__(self, original: bytes) -> None:
        require(
            len(original) == MAIN_BYTES and sha(original) == MAIN_SHA256,
            "Input MAIN payload does not match stock Z5 II C1.20 SHA-256",
        )
        self.original = original
        self.data = bytearray(original)
        self.edits: list[dict] = []

    def read(self, va: int, length: int) -> bytes:
        at = extent(va, length)
        return self.original[at:at + length]

    def u32(self, va: int) -> int:
        return struct.unpack("<I", self.read(va, 4))[0]

    def u64(self, va: int) -> int:
        return struct.unpack("<Q", self.read(va, 8))[0]

    def put(
        self,
        va: int,
        data: bytes,
        purpose: str,
        *,
        expected: bytes | None = None,
        zero: bool = False,
    ) -> None:
        at = extent(va, len(data))
        require(0 < len(data) <= len(self.original) - at, f"Edit out of bounds: {purpose}")
        before = self.original[at:at + len(data)]
        require(expected is None or before == expected, f"Original bytes mismatch at {va:#x}: {purpose}")
        require(not zero or not any(before), f"Injection region not zero at {va:#x}: {purpose}")
        for e in self.edits:
            if at < e["offset"] + e["bytes"] and e["offset"] < at + len(data):
                raise ValueError(f"Overlapping edit at {va:#x}: {purpose} overlaps {e['purpose']}")
        self.data[at:at + len(data)] = data
        self.edits.append(
            {
                "offset": at,
                "address": hex(va),
                "bytes": len(data),
                "purpose": purpose,
                "before_sha256": sha(before),
                "after_sha256": sha(data),
            }
        )

    def finalize(self) -> bytes:
        """Return patched MAIN payload and verify all unedited bytes are untouched."""
        out = bytes(self.data)
        cursor = 0
        for e in sorted(self.edits, key=lambda x: x["offset"]):
            require(out[cursor:e["offset"]] == self.original[cursor:e["offset"]], "Unrecorded byte change detected")
            cursor = e["offset"] + e["bytes"]
        require(out[cursor:] == self.original[cursor:], "Unrecorded trailing byte change detected")
        return out
