"""Layer 1: Disassembly-verified Nikon Z5 II (C1.20) OpenGate 6K/4K 3:2 hook sites & symbols.

Every address below is verified against stock eg2270_0120i0.bi
(SHA-256 d6280b2678ec68883189520ebfb24e03f1371a5b44303c015d9ae5a5d556c44c).

Kept in this dedicated Layer-1 module to avoid merge collisions on
firmware/z52_c120/symbols.py; symbols.py can import/merge OG_FW_FUNCS and
OG_FW_HOOKS in a single pass.
"""
from __future__ import annotations

# Newly verified Z5 II C1.20 stock firmware callees / branch targets for OpenGate 6K/4K 3:2
OG_FW_FUNCS: dict[str, int] = {
    "fw_og_plan_type_mov":    0x4103E540,  # Movie plan-type chooser (enables 6K N-RAW size==6 -> type 6)
    "fw_og_dims":             0x4103B37C,  # Sensor dims query (5 BL callers)
    "fw_memcpy":              0x4124E400,  # Firmware memcpy (sensor setup copy at 0x4108ADC0)
    "fw_og_size_6k_target":   0x4103DB28,  # 6K size-function tail target (B from 0x4103D638)
    "fw_og_size_4k_target":   0x4103E070,  # 4K size-function tail target (B from 0x4103D6C8)
    "fw_og_classify":         0x41143EEC,  # Sensor-mode classifier (17 BL callers; type 5 FX: 9 -> 8)
    "fw_og_nraw_budget":      0x40E550DC,  # N-RAW TENC frame budget (2 BL callers; 7,763,456 B cap)
    "fw_og_nraw_header":      0x4107C468,  # NRAW container header builder (2 BL callers; w0 == 4)
}

# Newly verified Z5 II C1.20 hook sites: name -> (call_va, orig_callee_va, kind)
# kind is one of:
#   "bl"          - stock BL call site -> BL trampoline (saves x0..x7, calls before/orig/after, ret)
#   "b_call"      - stock tail-call B site -> B trampoline (same trampoline body, returns to caller's LR)
#   "b_tail_regs" - stock intra-function tail B -> B register-preserving trampoline (saves x0..x28 + q0..q8, b orig)
OG_FW_HOOKS: dict[str, tuple[int, int, str]] = {
    # Second caller of og_plan (tail B inside 0x4103AE7C, called by sensor setup 0x4108AD8C)
    "og_plan_1":        (0x4103AEB4, 0x4103D000, "b_call"),

    # Sole caller of movie plan-type chooser (tail B inside 0x4103BAE0; unlocks native 6K N-RAW size==6)
    "og_plan_type_mov": (0x4103BB48, 0x4103E540, "b_call"),

    # All 5 callers of dims query 0x4103B37C (multi-core race fix for REC6 rows)
    "og_dims_0":        (0x4103B314, 0x4103B37C, "bl"),
    "og_dims_1":        (0x4103B414, 0x4103B37C, "bl"),
    "og_dims_2":        (0x4103B49C, 0x4103B37C, "bl"),
    "og_dims_3":        (0x4103B524, 0x4103B37C, "bl"),
    "og_dims_4":        (0x4103B5AC, 0x4103B37C, "bl"),

    # Sensor setup's second memcpy (0x4108ADC0: 0x78 B from rec+0x19C -> 0x0A04A1B04C; fixes COPY1 & COPY2)
    "og_sens_copy":     (0x4108ADC0, 0x4124E400, "bl"),

    # Size function (~0x4103D4F4) 6K & 4K straight-line block tail B sites (register-preserving B->B)
    "og_size_6k":       (0x4103D638, 0x4103DB28, "b_tail_regs"),
    "og_size_4k":       (0x4103D6C8, 0x4103E070, "b_tail_regs"),

    # All 17 BL callers of sensor-mode classifier 0x41143EEC (type 5 FX movie 9 -> 8)
    "og_cls_0":         (0x41131808, 0x41143EEC, "bl"),
    "og_cls_1":         (0x41131C14, 0x41143EEC, "bl"),
    "og_cls_2":         (0x411370DC, 0x41143EEC, "bl"),
    "og_cls_3":         (0x4113A6D0, 0x41143EEC, "bl"),
    "og_cls_4":         (0x4113A7C4, 0x41143EEC, "bl"),
    "og_cls_5":         (0x4113A8D0, 0x41143EEC, "bl"),
    "og_cls_6":         (0x4113AD1C, 0x41143EEC, "bl"),
    "og_cls_7":         (0x41143DFC, 0x41143EEC, "bl"),
    "og_cls_8":         (0x4114417C, 0x41143EEC, "bl"),
    "og_cls_9":         (0x411443C4, 0x41143EEC, "bl"),
    "og_cls_10":        (0x411468D0, 0x41143EEC, "bl"),
    "og_cls_11":        (0x41146F0C, 0x41143EEC, "bl"),
    "og_cls_12":        (0x411470D4, 0x41143EEC, "bl"),
    "og_cls_13":        (0x411472C0, 0x41143EEC, "bl"),
    "og_cls_14":        (0x411476F0, 0x41143EEC, "bl"),
    "og_cls_15":        (0x41147918, 0x41143EEC, "bl"),
    "og_cls_16":        (0x41147D20, 0x41143EEC, "bl"),

    # Both BL callers of nraw_budget 0x40E550DC (7,763,456 B ring-slot cap)
    "og_budget_0":      (0x40E54C74, 0x40E550DC, "bl"),
    "og_budget_1":      (0x40E54DE8, 0x40E550DC, "bl"),

    # Both BL callers of NRAW header builder 0x4107C468 (NRMT 0x01100101 / 0x0190000B / IFD 0x45)
    "og_nraw_hdr_0":    (0x40E66FD8, 0x4107C468, "bl"),
    "og_nraw_hdr_1":    (0x40E67040, 0x4107C468, "bl"),
}

# Grouped site tuples for feature declarations (zero hardcoded addresses in features/*)
OG_PLAN_EXTRA_SITES: tuple[tuple[int, str], ...] = (
    (0x4103AEB4, "b_call"),
)
OG_PLAN_TYPE_MOV_CALLEE = OG_FW_FUNCS["fw_og_plan_type_mov"]
OG_PLAN_TYPE_MOV_SITE = 0x4103BB48
OG_DIMS_CALLEE = OG_FW_FUNCS["fw_og_dims"]
OG_DIMS_SITES: tuple[int, ...] = (
    0x4103B314,
    0x4103B414,
    0x4103B49C,
    0x4103B524,
    0x4103B5AC,
)
OG_SENS_MEMCPY_CALLEE = OG_FW_FUNCS["fw_memcpy"]
OG_SENS_COPY_SITE = 0x4108ADC0
OG_SIZE_6K_SITE = 0x4103D638
OG_SIZE_6K_TARGET = OG_FW_FUNCS["fw_og_size_6k_target"]
OG_SIZE_4K_SITE = 0x4103D6C8
OG_SIZE_4K_TARGET = OG_FW_FUNCS["fw_og_size_4k_target"]
OG_CLASSIFY_CALLEE = OG_FW_FUNCS["fw_og_classify"]
OG_CLASSIFY_SITES: tuple[int, ...] = tuple(
    OG_FW_HOOKS[f"og_cls_{i}"][0] for i in range(17)
)
OG_NRAW_BUDGET_CALLEE = OG_FW_FUNCS["fw_og_nraw_budget"]
OG_NRAW_BUDGET_SITES: tuple[int, ...] = (0x40E54C74, 0x40E54DE8)
OG_NRAW_HEADER_CALLEE = OG_FW_FUNCS["fw_og_nraw_header"]
OG_NRAW_HEADER_SITES: tuple[int, ...] = (0x40E66FD8, 0x40E67040)
