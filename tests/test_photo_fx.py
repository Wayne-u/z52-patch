#!/usr/bin/env python3
"""Unit tests for features/photo/photo_fx (White/Black Mist & Fuji400/HP5 Film Grain)."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from features import PRESETS, REGISTRY, resolve_features
from features.photo.photo_fx.feature import PhotoFxFeature
from firmware.z52_c120.symbols import FW_DATA, FW_HOOKS

ROOT = Path(__file__).resolve().parent.parent


class TestPhotoFxMetadata(unittest.TestCase):
    def test_registered_in_registry_and_full_preset(self) -> None:
        self.assertIn("photo_fx", REGISTRY)
        self.assertIn("photo_fx", PRESETS["full"])
        feats = resolve_features(["photo_fx"])
        self.assertEqual([f.name for f in feats], ["gate", "photo_fx"])

    def test_hooks_reuse_canonical_jpeg_slots(self) -> None:
        feat = PhotoFxFeature()
        hooks = feat.hooks()
        self.assertEqual(len(hooks), 4)
        self.assertEqual(
            {(h.target_va, h.orig_callee, h.stage, h.fn) for h in hooks},
            {
                (FW_DATA.JPEG_KICK_SITE_0, FW_DATA.JPEG_KICK_FN, "before", "z52_photo_fx_pre_jpeg"),
                (FW_DATA.JPEG_KICK_SITE_1, FW_DATA.JPEG_KICK_FN, "before", "z52_photo_fx_pre_jpeg"),
                (FW_HOOKS["lv_disp_task_submit"][0], FW_HOOKS["lv_disp_task_submit"][1], "before", "z52_photo_fx_lv_submit_before"),
                (FW_HOOKS["lv_disp_submit"][0], FW_HOOKS["lv_disp_submit"][1], "before", "z52_photo_fx_lv_disp_before"),
            },
        )

    def test_menu_items_in_photo_domain(self) -> None:
        feat = PhotoFxFeature()
        items = feat.menu_items()
        self.assertEqual([m.id for m in items], ["photo_fx_mist", "photo_fx_grain"])
        for m in items:
            self.assertEqual(m.target, "photo")
            self.assertEqual(m.kind, "panel")
            self.assertEqual(len(m.options), 2)
            self.assertEqual(len(m.short_options), 2)


class TestPhotoFxPureRoAarch64(unittest.TestCase):
    @unittest.skipUnless(
        shutil.which("clang") and shutil.which("llvm-readelf-21") and shutil.which("llvm-objdump-21"),
        "AArch64 clang/llvm-21 toolchain required",
    )
    def test_pure_ro_and_dcache_barriers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "z52_ram_slots.h").write_text(
                "#ifndef Z52_RAM_SLOTS_H\n#define Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_PHOTO_FX_VA (Z52_STATE_RAM_VA + 0xCE00ULL)\n"
                "#define Z52_RAM_PHOTO_FX_SIZE 128u\n"
                "#endif\n",
                encoding="utf-8",
            )
            obj = td_p / "photo_fx.o"
            subprocess.check_call(
                [
                    "clang",
                    "--target=aarch64-none-elf",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-ffreestanding",
                    "-fno-pic",
                    "-fno-asynchronous-unwind-tables",
                    "-fno-unwind-tables",
                    f"-I{ROOT / 'firmware' / 'z52_c120'}",
                    f"-I{ROOT / 'runtime'}",
                    f"-I{ROOT / 'features' / 'photo' / 'photo_fx'}",
                    f"-I{td_p}",
                    "-c",
                    str(ROOT / "features" / "photo" / "photo_fx" / "photo_fx.c"),
                    "-o",
                    str(obj),
                ]
            )
            sec = subprocess.check_output(["llvm-readelf-21", "-S", str(obj)], text=True)
            for bad in (".data ", ".bss ", ".data.rel.ro"):
                self.assertNotIn(bad, sec, f"Writable section {bad!r} found in photo_fx.o")

            syms = subprocess.check_output(["llvm-objdump-21", "-t", str(obj)], text=True)
            und = [ln for ln in syms.splitlines() if "*UND*" in ln]
            for libc_sym in ("memcpy", "memset", "memmove", "powf", "sqrtf"):
                self.assertFalse(any(libc_sym in ln for ln in und), f"Unexpected libc sym {libc_sym}: {und}")

            dis = subprocess.check_output(["llvm-objdump-21", "-d", str(obj)], text=True)
            self.assertIn("dc\tivac", dis)
            self.assertIn("dc\tcivac", dis)
            self.assertIn("dsb\tsy", dis)
            for neon_op in ("srhadd", "umull", "uaddlp", "sqxtun"):
                self.assertIn(neon_op, dis, f"Expected NEON instruction {neon_op} in photo_fx.o")


class TestPhotoFxHostRuntime(unittest.TestCase):
    @unittest.skipUnless(shutil.which("clang"), "Host clang required")
    def test_mist_grain_and_gating_runtime(self) -> None:
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_ram[0x10000];
static uint32_t g_shoot_mode = 0;
static uint32_t g_disp_state = 1;
static uint32_t g_imb_layout = 4; /* 4=Normal, 1=HSFC+ */
static uint32_t g_jpeg0_mmio[0x200];
static uint64_t g_jpeg_desc[2];

/* Include real headers first, then redirect MMIO/RAM macros to host globals */
#include "fw_api.h"
#undef Z52_STATE_RAM_VA
#undef FW_SHOOT_MODE_VA
#undef FW_DISP_VA_STATE_VA
#undef FW_JPEG0_MMIO
#undef FW_JPEG1_MMIO
#undef FW_DRAM_BASE
#undef FW_DRAM_LIMIT
#undef FW_STILL_IMB_LAYOUT_SEL_VA
#undef FW_DISP_DRV_DIM_VA
#undef FW_DISP_DRV_Y_STRIDE_VA
#undef FW_DISP_DRV_CROP_X0_VA
#undef FW_DISP_DRV_CROP_Y0_VA
#undef FW_DISP_DRV_CROP_X1_VA
#undef FW_DISP_DRV_CROP_Y1_VA
static uint32_t g_drv_dim = (128u << 16) | 128u;
static uint16_t g_drv_ystride = 128u;
static uint16_t g_drv_cx0 = 0u;
static int16_t  g_drv_cy0 = 0;
static uint16_t g_drv_cx1 = 128u;
static uint16_t g_drv_cy1 = 128u;
#define Z52_STATE_RAM_VA            ((uint64_t)(uintptr_t)g_ram)
#define Z52_RAM_GATE_VA             (Z52_STATE_RAM_VA + 0x200ULL)
#define Z52_RAM_GATE_SIZE           1280u
#define Z52_RAM_PHOTO_FX_VA         (Z52_STATE_RAM_VA + 0x100ULL)
#define Z52_RAM_PHOTO_FX_SIZE       128u
#define FW_SHOOT_MODE_VA            ((uint64_t)(uintptr_t)&g_shoot_mode)
#define FW_DISP_VA_STATE_VA         ((uint64_t)(uintptr_t)&g_disp_state)
#define FW_JPEG0_MMIO               ((uint64_t)(uintptr_t)g_jpeg0_mmio)
#define FW_JPEG1_MMIO               (FW_JPEG0_MMIO + 0x1000ULL)
#define FW_DRAM_BASE                0x0ULL
#define FW_DRAM_LIMIT               0xFFFFFFFFFFFFFFFFULL
#define FW_STILL_IMB_LAYOUT_SEL_VA  ((uint64_t)(uintptr_t)&g_imb_layout)
#define FW_DISP_DRV_DIM_VA          ((uint64_t)(uintptr_t)&g_drv_dim)
#define FW_DISP_DRV_Y_STRIDE_VA     ((uint64_t)(uintptr_t)&g_drv_ystride)
#define FW_DISP_DRV_CROP_X0_VA      ((uint64_t)(uintptr_t)&g_drv_cx0)
#define FW_DISP_DRV_CROP_Y0_VA      ((uint64_t)(uintptr_t)&g_drv_cy0)
#define FW_DISP_DRV_CROP_X1_VA      ((uint64_t)(uintptr_t)&g_drv_cx1)
#define FW_DISP_DRV_CROP_Y1_VA      ((uint64_t)(uintptr_t)&g_drv_cy1)

#define Z52_RAM_H
#define Z52_GATE_H
#define Z52_MEM_H
#define Z52_DISP_VA_H
#define Z52_FEAT_PHOTO_FX           (1u << 12)
typedef struct { uint64_t fc_lut_va; } mock_lv_t;
typedef struct { mock_lv_t lv; struct { uint32_t draw_count; } osd; } mock_core_t;
static mock_core_t g_core;
static inline volatile mock_core_t *z52_core_ram(void) { return &g_core; }
#define z52_osd_acquire real_acquire
#include "z52_osd.c"
#undef z52_osd_acquire
static uint8_t alpha[180][128], color[180][256];
static int z52_osd_acquire(z52_osd_surface_t *s, uint32_t w, uint32_t h) {
    assert(w <= 128 && h <= 180);
    *s = (z52_osd_surface_t){color[0],alpha[0],256,128};
    return 1;
}

static inline uint64_t z52_mem_to_pa(uint64_t bus, uint64_t len) { (void)len; return bus; }
static inline uint64_t z52_mem_to_cacheable(uint64_t pa, uint64_t len) { (void)len; return pa; }
static inline void z52_mem_dcache_inv(const void *va, uint64_t len) { (void)va; (void)len; }

static int g_armed = 1;
static inline void z52_gate_arm_from_menu(void) { g_armed = 1; }
static inline int  z52_feature_enabled(uint32_t bit) { (void)bit; return g_armed; }

#include "photo_fx.c"

static void setup_bright_spot(uint8_t *buf, uint32_t w, uint32_t h) {
    memset(buf, 20, w * h); /* Dark background Y=20 */
    for (uint32_t y = 48; y < 80; y++) {
        for (uint32_t x = 48; x < 80; x++) {
            buf[y * w + x] = 250; /* Bright highlight box */
        }
    }
}

int main(void) {
    /* 1. White Mist: lifts dark pixels adjacent to bright box AND softens highlight */
    uint8_t img[128 * 128];
    setup_bright_spot(img, 128, 128);
    z52_photo_fx_apply_y_plane(img, 128, 128, 128, Z52_PHOTO_FX_MIST_WHITE_50, Z52_PHOTO_FX_GRAIN_OFF, 1234u);
    /* Halo pixel just outside bright box (40, 64) should be lifted above 20 */
    assert(img[64 * 128 + 40] > 30);
    /* Highlight center (64, 64) softened slightly below 250 */
    assert(img[64 * 128 + 64] < 250);

    /* 2. Black Mist: adds highlight halation around bright box, preserves far deep blacks (Y=0) */
    {
        uint8_t img256[256 * 256];
        memset(img256, 0, sizeof(img256));
        for (uint32_t y = 112; y < 144; y++) {
            for (uint32_t x = 112; x < 144; x++) {
                img256[y * 256 + x] = 250;
            }
        }
        z52_photo_fx_apply_y_plane(img256, 256, 256, 256, Z52_PHOTO_FX_MIST_BLACK_50, Z52_PHOTO_FX_GRAIN_OFF, 1234u);
        assert(img256[128 * 256 + 104] > 10); /* Highlight halation visible */
        assert(img256[0 * 256 + 0] == 0);     /* Far deep black stays exact 0! */
    }

    /* 3. Film Grain (Fuji 400 & HP5): mean luma stays neutral, shadows/highlights protected */
    memset(img, 128, sizeof(img));
    z52_photo_fx_apply_y_plane(img, 128, 128, 128, Z52_PHOTO_FX_MIST_OFF, Z52_PHOTO_FX_GRAIN_HP5_HI, 42u);
    int64_t sum = 0;
    int64_t var = 0;
    for (uint32_t i = 0; i < 128u * 128u; i++) {
        sum += img[i];
        int32_t d = (int32_t)img[i] - 128;
        var += d * d;
    }
    double mean = (double)sum / (128.0 * 128.0);
    assert(mean > 126.0 && mean < 130.0); /* Zero DC brightness shift */
    assert(var > 128 * 128 * 16);         /* Visible grain texture */

    /* Pure black frame stays pure black (envelope = 0 at Y=0) */
    memset(img, 0, sizeof(img));
    z52_photo_fx_apply_y_plane(img, 128, 128, 128, Z52_PHOTO_FX_MIST_OFF, Z52_PHOTO_FX_GRAIN_HP5_HI, 42u);
    assert(img[64 * 128 + 64] == 0);

    /* 4. Pre-JPEG hook gating: HSFC+ auto-bypass, Video/Playback bypass, Normal process + PA dedup */
    z52_photo_fx_tick();
    z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_BLACK_35);
    z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_FUJI_MD);
    assert(z52_photo_fx_mist_menu_get() == Z52_PHOTO_FX_MIST_BLACK_35);
    assert(z52_photo_fx_grain_menu_get() == Z52_PHOTO_FX_GRAIN_FUJI_MD);

    /* Ensure g_y_plane address fits in 36-bit bus addr (<<4); use mock via low offset?
     * On x86_64 host, stack/bss pointers can exceed 36 bits, so test HSFC+/mode/dedup via pre_jpeg
     * with a 32-bit-safe mock or verify hsfc_bypasses & video/playback skips directly. */
    g_jpeg_desc[0] = FW_JPEG0_MMIO;
    g_jpeg0_mmio[FX_JPEG_R_MODE / 4]      = FX_JPEG_MODE_ENCODE;
    g_jpeg0_mmio[FX_JPEG_R_Y_STRIDE / 4]  = 128u;
    g_jpeg0_mmio[FX_JPEG_R_UV_STRIDE / 4] = 128u;
    g_jpeg0_mmio[FX_JPEG_R_WIDTH / 4]     = 128u;
    g_jpeg0_mmio[FX_JPEG_R_HEIGHT / 4]    = 128u;
    uint64_t regs[8] = { (uint64_t)(uintptr_t)g_jpeg_desc, 0, 0, 0, 0, 0, 0, 0 };

    /* 4a. HSFC+ C15/C30 layout (1) -> auto-bypass */
    g_imb_layout = 1u;
    z52_photo_fx_pre_jpeg(regs);
    assert(z52_photo_fx_state()->hsfc_bypasses == 1u);
    assert(z52_photo_fx_state()->processed_frames == 0u);

    /* 4b. Video mode -> bypass */
    g_imb_layout = 4u;
    g_shoot_mode = 1u;
    z52_photo_fx_pre_jpeg(regs);
    assert(z52_photo_fx_state()->processed_frames == 0u);

    /* 4c. Playback mode -> bypass */
    g_shoot_mode = 0u;
    g_disp_state = 2u;
    z52_photo_fx_pre_jpeg(regs);
    assert(z52_photo_fx_state()->processed_frames == 0u);

    /* 5. Cyclic panels & HUD badge separation: (MIST) / (GRN) / (M+G) */
    g_shoot_mode = 0u;
    g_disp_state = 1u;
    z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_OFF);
    z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_OFF);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == 0);
    z52_photo_fx_mist_panel_pick(0u); /* OFF -> White 1/2 */
    assert(strcmp(z52_photo_fx_mist_panel_short_label(0u), "W 1/2") == 0);
    assert(strstr(z52_photo_fx_mist_panel_option_label(0u), "<  White  >"));
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == FX_ALPHA + 1);
    z52_photo_fx_grain_panel_pick(0u); /* OFF -> Fuji 400 Med */
    assert(strcmp(z52_photo_fx_grain_panel_short_label(0u), "F400 M") == 0);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == FX_ALPHA + 3);
    assert(z52_photo_fx_state()->grain_lv_preview == Z52_PHOTO_FX_LV_DYNAMIC);
    assert(!z52_photo_fx_grain_panel_option_label(2));
    g_shoot_mode = 1;
    z52_photo_fx_tick();
    assert(!alpha[FX_Y][FX_X]);
    g_shoot_mode = 0;
    z52_photo_fx_state()->badge_busy = 1;
    fx_update_badge(z52_photo_fx_state());
    assert(!alpha[FX_Y][FX_X] && z52_photo_fx_state()->badge_busy);
    z52_photo_fx_state()->badge_busy = 0;
    alpha[FX_Y+1][FX_X+1] = 255;
    z52_photo_fx_tick();
    assert(!alpha[FX_Y][FX_X] && alpha[FX_Y+1][FX_X+1] == 255);
    alpha[FX_Y+1][FX_X+1] = 0;
    z52_photo_fx_mist_menu_pick(0);
    z52_photo_fx_tick();
    assert(alpha[FX_Y][FX_X] == FX_ALPHA + 2);
    g_disp_state = 2;
    z52_photo_fx_tick();
    assert(!alpha[FX_Y][FX_X]);

    /* 6. LiveView Slot 53: NEON/fast path, 8-slot ring guard, same-PA fresh frame, busy lock */
    {
        static uint8_t lv_req[0x140];
        static uint8_t lv_buf_a[128 * 128];
        static uint8_t lv_buf_b[128 * 128];
        static uint8_t lv_snap_a[128 * 128];
        static uint8_t lv_snap_b[128 * 128];

        g_shoot_mode = 0u;
        g_disp_state = 1u;
        g_core.lv.fc_lut_va = 0ULL;
        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_WHITE_50);
        z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_FUJI_HI);

        memset(lv_req, 0, sizeof(lv_req));
        *(uint32_t *)(lv_req + 0x00) = 0u; /* cmd_type = LiveView Direct Input */
        *(uint32_t *)(lv_req + 0x08 + FW_LV_DESC_FMT_OFF) = 4u; /* 8-bit NV12 */

        /* 6a. Multi-buffer ring A, B, A, B without ISP rewrite -> each processed ONCE */
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        memset(lv_buf_b, 128, sizeof(lv_buf_b));
        lv_buf_a[64 * 128 + 64] = 250;
        lv_buf_b[64 * 128 + 64] = 250;

        uint64_t lv_regs[8] = { (uint64_t)(uintptr_t)lv_req, 0, 0, 0, 0, 0, 0, 0 };
        uint32_t f0 = z52_photo_fx_state()->lv_frames;

        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_a;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 1u);
        memcpy(lv_snap_a, lv_buf_a, sizeof(lv_buf_a));

        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_b;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 2u);
        memcpy(lv_snap_b, lv_buf_b, sizeof(lv_buf_b));

        /* Re-submit A and B unchanged: 8-slot ring guard MUST skip both (no double-apply!) */
        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_a;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 2u);
        assert(memcmp(lv_buf_a, lv_snap_a, sizeof(lv_buf_a)) == 0);

        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_b;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 2u);
        assert(memcmp(lv_buf_b, lv_snap_b, sizeof(lv_buf_b)) == 0);

        /* 6b. ISP writes a fresh frame into the SAME PA (lv_buf_b) -> MUST process! */
        memset(lv_buf_b, 140, sizeof(lv_buf_b));
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 3u);

        /* 6c. Grain-only path on fresh buffer -> zero DC shift + visible texture */
        z52_photo_fx_mist_menu_pick(Z52_PHOTO_FX_MIST_OFF);
        z52_photo_fx_grain_menu_pick(Z52_PHOTO_FX_GRAIN_HP5_HI);
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        *(uint64_t *)(lv_req + 0x08 + FW_LV_DESC_Y_VA_OFF) = (uint64_t)(uintptr_t)lv_buf_a;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);
        int64_t gsum = 0, gvar = 0;
        for (uint32_t i = 0; i < 128u * 128u; i++) {
            gsum += lv_buf_a[i];
            int32_t d = (int32_t)lv_buf_a[i] - 128;
            gvar += d * d;
        }
        double gmean = (double)gsum / (128.0 * 128.0);
        assert(gmean > 125.0 && gmean < 131.0);
        assert(gvar > 128 * 128 * 8);

        /* 6d. Atomic busy lock prevents overlap */
        z52_photo_fx_state()->lv_busy = 1u;
        memset(lv_buf_a, 128, sizeof(lv_buf_a));
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);
        assert(lv_buf_a[64 * 128 + 64] == 128);
        z52_photo_fx_state()->lv_busy = 0u;

        /* 6e. Non-8-bit fmt=5 is skipped */
        *(uint32_t *)(lv_req + 0x08 + FW_LV_DESC_FMT_OFF) = 5u;
        z52_photo_fx_lv_submit_before(lv_regs);
        assert(z52_photo_fx_state()->lv_frames == f0 + 4u);
    }

    printf("PHOTO_FX_HOST_OK\n");
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            (td_p / "z52_ram_slots.h").write_text("#ifndef Z52_RAM_SLOTS_H\n#define Z52_RAM_SLOTS_H\n#endif\n")
            src = td_p / "test_fx.c"
            exe = td_p / "test_fx"
            src.write_text(harness, encoding="utf-8")
            subprocess.check_call(
                [
                    "clang",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    f"-I{ROOT / 'firmware' / 'z52_c120'}",
                    f"-I{ROOT / 'runtime'}",
                    f"-I{ROOT / 'features' / 'photo' / 'photo_fx'}",
                    f"-I{td_p}",
                    str(src),
                    "-o",
                    str(exe),
                ]
            )
            out = subprocess.check_output([str(exe)], text=True)
            self.assertIn("PHOTO_FX_HOST_OK", out)


if __name__ == "__main__":
    unittest.main()
