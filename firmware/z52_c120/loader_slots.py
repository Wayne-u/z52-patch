"""Layer 1: Canonical Loader v2 sparse logical slot & physical call-site table for Z5 II (C1.20).

Maps 82 disassembly-verified physical ROM call sites (63 existing + 10 verified
still/precapture sites + 9 verified UI/HUD sites) onto 44 stable sparse logical
slot IDs in 0..63 (leaving 20 free slots; slot 19 = og_plan_type_mov,
slot 62 = settings_save, slot 63 = unassigned hole).

Rules:
  - Explicit stable sparse IDs sorted in ascending order (never renumbered by list index).
  - Existing single slots preserve their exact v1 IDs (including 19 and 62).
  - Existing shared slots take the minimum v1 ID of their merged call-site group.
  - Still/precapture logical slots occupy unused sparse IDs 30..36.
  - Pure target metadata only; validation and code generation live in Layer 2 (z52patch/wl_patch.py).
"""
from __future__ import annotations

# Each entry:
#   {
#       "id": int (0..63),
#       "name": str (logical slot name; trampoline symbol = f"z52_tramp_{name}"),
#       "mode": "single" | "shared",
#       "tramp_kind": "call" | "tail_regs" | "cond_skip",
#       "orig_sym": str (key in FW_FUNCS; fallthrough target symbol for cond_skip),
#       "hooks": tuple[str, ...] (keys in FW_HOOKS),
#       "skip_sym": str (optional; required only for tramp_kind == "cond_skip"),
#   }
LOADER_SLOT_DEFS: tuple[dict[str, object], ...] = (
    # ---- Existing JPEG / N-RAW / LiveView / OpenGate / MIPU / Settings (31 logical slots, 63 sites) ----
    {
        "id": 0,
        "name": "jpeg_kick_0",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_jpeg_kick",
        "hooks": ("jpeg_kick_0",),
    },
    {
        "id": 1,
        "name": "jpeg_kick_1",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_jpeg_kick",
        "hooks": ("jpeg_kick_1",),
    },
    {
        "id": 2,
        "name": "nraw_rate",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_nraw_rate_row",
        "hooks": ("nraw_rate_0", "nraw_rate_1", "nraw_rate_2"),
    },
    # Sparse holes: 3, 4 (merged into slot 2 nraw_rate)
    {
        "id": 5,
        "name": "lv_window_0",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_lv_window",
        "hooks": ("lv_window_0",),
    },
    {
        "id": 6,
        "name": "og_active",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_active_geom",
        "hooks": ("og_active_0", "og_active_1", "og_active_2"),
    },
    # Sparse hole: 7 (merged into slot 6 og_active)
    {
        "id": 8,
        "name": "og_coded",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_coded_geom",
        "hooks": ("og_coded_0", "og_coded_1"),
    },
    # Sparse holes: 9 (merged into slot 8 og_coded), 10 (merged into slot 6 og_active)
    {
        "id": 11,
        "name": "og_reduced",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_reduced_geom",
        "hooks": ("og_reduced_0", "og_reduced_1", "og_reduced_2", "og_reduced_3", "og_reduced_4"),
    },
    # Sparse holes: 12..15 (merged into slot 11 og_reduced)
    {
        "id": 16,
        "name": "og_plan",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_plan",
        "hooks": ("og_plan_0", "og_plan_1"),  # mixed bl + b_call
    },
    {
        "id": 17,
        "name": "lv_disp_submit",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_disp_lv_submit",
        "hooks": ("lv_disp_submit",),
    },
    # Sparse hole: 18 (merged into slot 16 og_plan)
    {
        "id": 19,
        "name": "og_plan_type_mov",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_og_plan_type_mov",
        "hooks": ("og_plan_type_mov",),
    },
    {
        "id": 20,
        "name": "og_dims",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_dims",
        "hooks": ("og_dims_0", "og_dims_1", "og_dims_2", "og_dims_3", "og_dims_4"),
    },
    # Sparse holes: 21..24 (merged into slot 20 og_dims)
    {
        "id": 25,
        "name": "og_sens_copy",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_memcpy",
        "hooks": ("og_sens_copy",),
    },
    {
        "id": 26,
        "name": "og_size_6k",
        "mode": "single",
        "tramp_kind": "tail_regs",
        "orig_sym": "fw_og_size_6k_target",
        "hooks": ("og_size_6k",),
    },
    {
        "id": 27,
        "name": "og_size_4k",
        "mode": "single",
        "tramp_kind": "tail_regs",
        "orig_sym": "fw_og_size_4k_target",
        "hooks": ("og_size_4k",),
    },
    {
        "id": 28,
        "name": "og_cls",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_classify",
        "hooks": (
            "og_cls_0",
            "og_cls_1",
            "og_cls_2",
            "og_cls_3",
            "og_cls_4",
            "og_cls_5",
            "og_cls_6",
            "og_cls_7",
            "og_cls_8",
            "og_cls_9",
            "og_cls_10",
            "og_cls_11",
            "og_cls_12",
            "og_cls_13",
            "og_cls_14",
            "og_cls_15",
            "og_cls_16",
        ),
    },
    # Sparse hole: 29 (merged into slot 28 og_cls)

    # ---- Verified Still / Pre-Release Capture Logical Slots (7 logical slots, 10 sites: IDs 30..36) ----
    {
        "id": 30,
        "name": "tdec_e_rel",
        "mode": "single",
        "tramp_kind": "cond_skip",
        "orig_sym": "fw_tdec_e_rel_fallthrough",
        "skip_sym": "fw_tdec_e_rel_skip",
        "hooks": ("tdec_e_rel",),
    },
    {
        "id": 31,
        "name": "frame_dtor_e",
        "mode": "single",
        "tramp_kind": "cond_skip",
        "orig_sym": "fw_frame_dtor_e_fallthrough",
        "skip_sym": "fw_frame_dtor_e_skip",
        "hooks": ("frame_dtor_e",),
    },
    {
        "id": 32,
        "name": "still_reserve",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_still_reserve",
        "hooks": ("still_reserve",),
    },
    {
        "id": 33,
        "name": "file_prep",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_file_prep",
        "hooks": ("file_prep_0", "file_prep_1"),
    },
    {
        "id": 34,
        "name": "file_write",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_file_write",
        "hooks": ("file_write_0", "file_write_1"),
    },
    {
        "id": 35,
        "name": "fe_be_handoff",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_fe_be_handoff",
        "hooks": ("fe_be_handoff",),
    },
    {
        "id": 36,
        "name": "precap_submit",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_precap_submit",
        "hooks": ("precap_submit_0", "precap_submit_1"),
    },

    # ---- Verified UI Restriction / Quality Hiding / LiveView HUD Slots (6 logical slots, 9 sites: IDs 37..42) ----
    {
        "id": 37,
        "name": "flag_pred_eval",
        "mode": "single",
        "tramp_kind": "cond_skip",
        "orig_sym": "fw_flag_pred_fallthrough",
        "skip_sym": "fw_flag_pred_skip",
        "hooks": ("flag_pred_eval",),
    },
    {
        "id": 38,
        "name": "qual_menu_hide",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_hide_row",
        "hooks": ("qual_menu_hide",),
    },
    {
        "id": 39,
        "name": "imenu_qual_lcd",
        "mode": "single",
        "tramp_kind": "cond_skip",
        "orig_sym": "fw_imenu_qual_lcd_fallthrough",
        "skip_sym": "fw_imenu_qual_lcd_skip",
        "hooks": ("imenu_qual_lcd",),
    },
    {
        "id": 40,
        "name": "imenu_qual_evf",
        "mode": "single",
        "tramp_kind": "cond_skip",
        "orig_sym": "fw_imenu_qual_evf_fallthrough",
        "skip_sym": "fw_imenu_qual_evf_skip",
        "hooks": ("imenu_qual_evf",),
    },
    {
        "id": 41,
        "name": "lv_hud_qual",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_prop_get",
        "hooks": ("lv_hud_qual_0", "lv_hud_qual_1", "lv_hud_qual_2"),
    },
    {
        "id": 42,
        "name": "qual_pref_idx",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_qual_pref_idx",
        "hooks": ("qual_pref_idx_0", "qual_pref_idx_1"),
    },
    # Sparse holes: 43..44 (unassigned)

    # ---- Remaining Existing Slots (45..62; 63 unassigned hole) ----
    {
        "id": 45,
        "name": "og_budget",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_nraw_budget",
        "hooks": ("og_budget_0", "og_budget_1"),
    },
    # Sparse hole: 46 (merged into slot 45 og_budget)
    {
        "id": 47,
        "name": "og_nraw_hdr",
        "mode": "shared",
        "tramp_kind": "call",
        "orig_sym": "fw_og_nraw_header",
        "hooks": ("og_nraw_hdr_0", "og_nraw_hdr_1"),
    },
    # Sparse hole: 48 (merged into slot 47 og_nraw_hdr)
    {
        "id": 49,
        "name": "mipu_lv_s1_single",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_mipu_lv_s1_single",
        "hooks": ("mipu_lv_s1_single",),
    },
    {
        "id": 50,
        "name": "mipu_lv_s1_dual",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_mipu_lv_s1_dual",
        "hooks": ("mipu_lv_s1_dual",),
    },
    {
        "id": 51,
        "name": "mipu_lv_s2_single",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_mipu_lv_s2_single",
        "hooks": ("mipu_lv_s2_single",),
    },
    {
        "id": 52,
        "name": "mipu_lv_s2_dual",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_mipu_lv_s2_dual",
        "hooks": ("mipu_lv_s2_dual",),
    },
    {
        "id": 53,
        "name": "lv_disp_task_submit",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_disp_lv_task_submit",
        "hooks": ("lv_disp_task_submit",),
    },
    {
        "id": 54,
        "name": "lv_compare",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_lv_compare",
        "hooks": ("lv_compare",),
    },
    {
        "id": 55,
        "name": "lv_apply",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_lv_apply",
        "hooks": ("lv_apply",),
    },
    {
        "id": 56,
        "name": "lv_window_1",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_lv_window",
        "hooks": ("lv_window_1",),
    },
    {
        "id": 57,
        "name": "lv_window_2",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_lv_window",
        "hooks": ("lv_window_2",),
    },
    {
        "id": 58,
        "name": "lv_window_3",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_lv_window",
        "hooks": ("lv_window_3",),
    },
    {
        "id": 59,
        "name": "lv_mask_0",
        "mode": "single",
        "tramp_kind": "tail_regs",
        "orig_sym": "fw_lv_mask_join",
        "hooks": ("lv_mask_0",),
    },
    {
        "id": 60,
        "name": "lv_mask_1",
        "mode": "single",
        "tramp_kind": "tail_regs",
        "orig_sym": "fw_lv_mask_join",
        "hooks": ("lv_mask_1",),
    },
    {
        "id": 61,
        "name": "avcc_sps",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_avcc_copy",
        "hooks": ("avcc_sps",),
    },
    {
        "id": 62,
        "name": "settings_save",
        "mode": "single",
        "tramp_kind": "call",
        "orig_sym": "fw_settings_save",
        "hooks": ("settings_save",),
    },
    # Sparse hole: 63 (unassigned; 64 is OOB)
)
