"""Nikon Z5 II (C1.20) firmware patch builder and verification framework."""
from .builder import (
    CAVE_CODE_LIMIT,
    CAVE_CODE_START,
    STATE_RAM_CODE_VA,
    STATE_RAM_SIZE,
    STATE_RAM_VA,
    BuildContext,
    CaveAllocator,
    Feature,
    PatchBuilder,
    RamAllocator,
)
from .crypto import aes_ctr_crypt, crc16_xmodem, crc16_xmodem_fast
from .hooks import HookSpec, generate_hooks_source
from .image import BASE, DATA_BYTES, DATA_OFFSET, DATA_VA, Image, branch, movk, movz, require, sha
from .linker import compile_and_link, link_elf, link_elfs
from .menu_gen import MenuItemSpec, allocate_menu_items, generate_menu_tables_header
from .package import Z52Package, load_profile

__all__ = [
    "CAVE_CODE_START",
    "CAVE_CODE_LIMIT",
    "STATE_RAM_CODE_VA",
    "STATE_RAM_VA",
    "STATE_RAM_SIZE",
    "BuildContext",
    "CaveAllocator",
    "RamAllocator",
    "Feature",
    "HookSpec",
    "generate_hooks_source",
    "MenuItemSpec",
    "allocate_menu_items",
    "generate_menu_tables_header",
    "PatchBuilder",
    "Image",
    "BASE",
    "DATA_OFFSET",
    "DATA_VA",
    "DATA_BYTES",
    "branch",
    "movz",
    "movk",
    "require",
    "sha",
    "aes_ctr_crypt",
    "crc16_xmodem",
    "crc16_xmodem_fast",
    "compile_and_link",
    "link_elf",
    "link_elfs",
    "Z52Package",
    "load_profile",
]
