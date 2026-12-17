"""Zero-recompression HSFC+ C15/C30 HE RAW Pre-Release Capture feature.

Native Nikon UI linkage (zero new menus, zero new SNOR bits):
- Reads stock normal image quality preference (0x06000502: RAW / RAW+JPEG / JPEG).
- Keeps backend pipeline at M+0x294 == 3 (zero secondary TENC, all 4 previews intact).
- Uses all 7 verified Loader v2 still logical slots (IDs 30..36, 10 physical ROM sites).
- All concrete C1.20 addresses come strictly from Layer 1 (firmware/z52_c120/symbols.py).
"""
from __future__ import annotations

from pathlib import Path

from firmware.z52_c120.symbols import FW_HOOKS
from z52patch.builder import Feature
from z52patch.hooks import HookSpec
from z52patch.image import ROOT

FEAT_DIR = Path(__file__).resolve().parent


def _bl_pair(hook_key: str) -> tuple[int, int]:
    entry = FW_HOOKS[hook_key]
    return int(entry[0]), int(entry[1])


def _cond_skip_tuple(hook_key: str) -> tuple[int, int, int, int]:
    entry = FW_HOOKS[hook_key]
    assert len(entry) == 5 and entry[2] == "b_cond_skip"
    return int(entry[0]), int(entry[1]), int(entry[3]), int(entry[4])


class RawPrecaptureFeature(Feature):
    name = "raw_precapture"
    domain = "photo"
    description = "Zero-recompression HSFC+ C15/C30 HE RAW Pre-Release Capture (native quality linkage)"
    requires = ("gate",)
    c_sources = (
        ROOT / "runtime" / "z52_still.c",
        FEAT_DIR / "raw_precapture.c",
    )
    include_dirs = (FEAT_DIR,)
    tick_fn = "z52_raw_precap_tick"
    ram_bytes = 5888
    ram_align = 64

    def hooks(self) -> list[HookSpec]:
        p1_va, p1_ft, p1_skip, p1_insn = _cond_skip_tuple("tdec_e_rel")
        p5_va, p5_ft, p5_skip, p5_insn = _cond_skip_tuple("frame_dtor_e")
        p2_va, p2_fn = _bl_pair("still_reserve")
        p3a_va, p3a_fn = _bl_pair("file_prep_0")
        p3b_va, p3b_fn = _bl_pair("file_prep_1")
        p4a_va, p4a_fn = _bl_pair("file_write_0")
        p4b_va, p4b_fn = _bl_pair("file_write_1")
        p6a_va, p6a_fn = _bl_pair("fe_be_handoff")
        p6b0_va, p6b0_fn = _bl_pair("precap_submit_0")
        p6b1_va, p6b1_fn = _bl_pair("precap_submit_1")

        return [
            # Slot 30 (P1): TDEC early E release conditional skip
            HookSpec(
                target_va=p1_va,
                orig_callee=p1_ft,
                fn="z52_raw_precap_tdec_e_rel_before",
                stage="before",
                priority=50,
                purpose="TDEC early E release ownership transfer",
                kind="b_cond_skip",
                skip_va=p1_skip,
                orig_insn=p1_insn,
            ),
            # Slot 31 (P5): Frame destructor E release conditional skip
            HookSpec(
                target_va=p5_va,
                orig_callee=p5_ft,
                fn="z52_raw_precap_frame_dtor_e_before",
                stage="before",
                priority=50,
                purpose="Frame destructor E UAF / double-free guard",
                kind="b_cond_skip",
                skip_va=p5_skip,
                orig_insn=p5_insn,
            ),
            # Slot 32 (P2): Still file ID reservation
            HookSpec(
                target_va=p2_va,
                orig_callee=p2_fn,
                fn="z52_raw_precap_reserve_before",
                stage="before",
                priority=50,
                purpose="Backpressure check & local Q mode override for RAW/RAW+JPEG",
            ),
            HookSpec(
                target_va=p2_va,
                orig_callee=p2_fn,
                fn="z52_raw_precap_reserve_after",
                stage="after",
                priority=50,
                purpose="Restore Q & commit actual reserved G1 file IDs",
            ),
            # Slot 33 (P3a/P3b shared): File service entry prepare
            HookSpec(
                target_va=p3a_va,
                orig_callee=p3a_fn,
                fn="z52_raw_precap_file_prep_before",
                stage="before",
                priority=50,
                purpose="G1 NEF entry[0..6] descriptor redirection",
            ),
            HookSpec(
                target_va=p3b_va,
                orig_callee=p3b_fn,
                fn="z52_raw_precap_file_prep_before",
                stage="before",
                priority=50,
                purpose="G2 NEF entry[0..6] descriptor redirection",
            ),
            HookSpec(
                target_va=p3a_va,
                orig_callee=p3a_fn,
                fn="z52_raw_precap_file_prep_after",
                stage="after",
                priority=50,
                purpose="Capture discarded G1 file_prep return code",
            ),
            HookSpec(
                target_va=p3b_va,
                orig_callee=p3b_fn,
                fn="z52_raw_precap_file_prep_after",
                stage="after",
                priority=50,
                purpose="Capture discarded G2 file_prep return code",
            ),
            # Slot 34 (P4a/P4b shared): File service write & retry tracking
            HookSpec(
                target_va=p4a_va,
                orig_callee=p4a_fn,
                fn="z52_raw_precap_file_write_before",
                stage="before",
                priority=50,
                purpose="Track G1 file write start",
            ),
            HookSpec(
                target_va=p4b_va,
                orig_callee=p4b_fn,
                fn="z52_raw_precap_file_write_before",
                stage="before",
                priority=50,
                purpose="Track G2 file write start",
            ),
            HookSpec(
                target_va=p4a_va,
                orig_callee=p4a_fn,
                fn="z52_raw_precap_file_write_after",
                stage="after",
                priority=50,
                purpose="Track G1 write completion & single-owner E release",
            ),
            HookSpec(
                target_va=p4b_va,
                orig_callee=p4b_fn,
                fn="z52_raw_precap_file_write_after",
                stage="after",
                priority=50,
                purpose="Track G2 write completion, rc=2 retry & deferred E release",
            ),
            # Slot 35 (P6a): FE->BE metadata handoff
            HookSpec(
                target_va=p6a_va,
                orig_callee=p6a_fn,
                fn="z52_raw_precap_handoff_before",
                stage="before",
                priority=50,
                purpose="Capture FE->BE handoff A/M pointers",
            ),
            HookSpec(
                target_va=p6a_va,
                orig_callee=p6a_fn,
                fn="z52_raw_precap_handoff_after",
                stage="after",
                priority=50,
                purpose="Evaluate R1 admission matrix & fix cat=3 metadata",
            ),
            # Slot 36 (P6b_1/P6b_2 shared): Precap full-press ring/live submit
            HookSpec(
                target_va=p6b0_va,
                orig_callee=p6b0_fn,
                fn="z52_raw_precap_submit_before",
                stage="before",
                priority=50,
                purpose="Validate HE strip & bind ring precap frame to batch",
            ),
            HookSpec(
                target_va=p6b1_va,
                orig_callee=p6b1_fn,
                fn="z52_raw_precap_submit_before",
                stage="before",
                priority=50,
                purpose="Validate HE strip & bind live/post frame to batch",
            ),
        ]
