"""Host end-to-end unit tests for z52_ui_kit, z52_wav_io, and z52_cube_fit (OKLab 2A & VA)."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / "runtime"
FW_DIR = ROOT / "firmware" / "z52_c120"


@unittest.skipUnless(shutil.which("clang"), "clang is required for C host tests")
class TestInCameraImportRuntime(unittest.TestCase):
    def test_ui_kit_name_ellipsis_pager_and_asset_mgr_and_cube_fit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            mock = td_p / "mock"
            mock.mkdir()

            (mock / "fw_api.h").write_text(
                r"""
#ifndef Z52_FW_API_H
#define Z52_FW_API_H
#include <stdint.h>
#include <stddef.h>
extern uint8_t g_ui_ram[0x2000];
extern uint8_t g_state_ram[0x100];
extern uint8_t g_lut_scratch[0x4000];
extern uint8_t g_photo_pool[21][4096];
extern uint8_t g_video_pool[15][512];
#define Z52_STATE_RAM_VA       ((uint64_t)(uintptr_t)&g_state_ram[0])
#define Z52_STATE_RAM_SIZE     0x100u
#define Z52_UI_SHARED_RAM_VA   ((uint64_t)(uintptr_t)&g_ui_ram[0])
#define Z52_UI_SHARED_RAM_SIZE 0x2000u
#define Z52_LUT_SCRATCH_VA     ((uint64_t)(uintptr_t)&g_lut_scratch[0])
#define Z52_LUT_SCRATCH_LOCK_VA (Z52_STATE_RAM_VA + 0x98ULL)
#define Z52_LUT_PHOTO_POOL_VA  ((uint64_t)(uintptr_t)&g_photo_pool[0][0])
#define Z52_LUT_VIDEO_POOL_VA  ((uint64_t)(uintptr_t)&g_video_pool[0][0])
#define FW_FS_O_REPLACE 0x301u
#define FW_FS_O_RDONLY 0u
#define FW_FS_ATTR_ARCHIVE 0x20u
#define FW_FS_ATTR_NONE 0u
int32_t fw_fs_open(const char *, uint32_t, uint32_t);
int32_t fw_fs_read(int32_t, void *, uint32_t, uint32_t *);
int32_t fw_fs_write(int32_t, const void *, uint32_t, uint32_t *);
int32_t fw_fs_close(int32_t);
#endif
""",
                encoding="utf-8",
            )
            (mock / "z52_ram.h").write_text('#include "fw_api.h"\n', encoding="utf-8")
            (mock / "z52_disp_va_addrs.h").write_text('#include "fw_api.h"\n', encoding="utf-8")
            (mock / "z52_isp_mipu_addrs.h").write_text((FW_DIR / "z52_isp_mipu_addrs.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock / "z52_fs.h").write_text((RUNTIME_DIR / "z52_fs.h").read_text(encoding="utf-8").replace("0x0A165EF000ULL", "((uintptr_t)g_vfs)").replace("#define Z52_QEMU_VFS_VA", "extern unsigned char g_vfs[2112];\n#define Z52_QEMU_VFS_VA"), encoding="utf-8")
            (mock / "z52_lut_io.h").write_text(
                r"""
#ifndef Z52_LUT_IO_H
#define Z52_LUT_IO_H
#include <stdint.h>
#include "fw_api.h"
#include "z52_fs.h"
#define Z52_LUT_SLOT_STRIDE 0x4000u
#define Z52_ZLUT_BASE_NEUTRAL 1u
extern unsigned char g_v3d_stage[24576];
#define Z52_LUT_VIDEO_3D_STAGE_VA ((uintptr_t)g_v3d_stage)
static inline uint8_t *z52_lut_slot_ptr(uint32_t k, uint32_t s) { (void)k; (void)s; return NULL; }
#endif
""",
                encoding="utf-8",
            )
            (mock / "z52_disp_va.h").write_text(
                r"""
#ifndef Z52_DISP_VA_H
#define Z52_DISP_VA_H
#include <stdint.h>
#define Z52_VA_SLOT_CACHE_MAGIC 0x56414654u
typedef struct z52_va_bundle {
    uint32_t magic, crc32, cra_profile, rmse_q8;
    uint8_t cra[128], mat_lcd[24], mat_evf[24], curb_lcd[128], curb_evf[128];
} z52_va_bundle_t;
#endif
""",
                encoding="utf-8",
            )
            (mock / "z52_isp_mipu.h").write_text((RUNTIME_DIR / "z52_isp_mipu.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock / "z52_ui_kit.h").write_text((RUNTIME_DIR / "z52_ui_kit.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock / "z52_cube_fit.h").write_text((RUNTIME_DIR / "z52_cube_fit.h").read_text(encoding="utf-8"), encoding="utf-8")
            (mock / "z52_cube_fit_internal.h").write_text((RUNTIME_DIR / "z52_cube_fit_internal.h").read_text(encoding="utf-8"), encoding="utf-8")

            # Copy sources so #include "..." resolves cleanly
            for name in (
                "z52_ui_kit.c",
                "z52_cube_fit.c",
                "z52_cube_fit_video.c",
                "z52_cube_fit_photo.c",
                "z52_fs_replace.c",
            ):
                (td_p / name).write_text((RUNTIME_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")

            test_c = td_p / "test_main.c"
            test_c.write_text(
                r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "z52_ui_kit.h"
#include "z52_cube_fit.h"

uint8_t g_ui_ram[0x2000];
uint8_t g_state_ram[0x100];
uint8_t g_lut_scratch[0x4000];
uint8_t g_photo_pool[21][4096];
uint8_t g_video_pool[15][512];

/* Stubs for FS */
void z52_fs_dcache_clean(const void *b, uint32_t l) { (void)b; (void)l; }
void z52_fs_dcache_inv(void *b, uint32_t l) { (void)b; (void)l; }
int z52_fs_is_mounted(void) { return 1; }
static int g_mkdir_cnt;
int32_t z52_fs_mkdir_p(const char *p, char d) { (void)p; (void)d; g_mkdir_cnt++; return 0; }
unsigned char g_vfs[2112];
unsigned char g_v3d_stage[24576];
static const char cube[] = "LUT_3D_SIZE 2\n0 0 0\n1 0 0\n0 1 0\n1 1 0\n0 0 1\n1 0 1\n0 1 1\n1 1 1\n";
static unsigned char disk[24576];
static uint32_t size, pos;
static int corrupt;
int z52_fs_exists(const char *p) { return size && p[0]=='A'; }
int32_t z52_fs_stat_size(const char *p, uint32_t *o) {
    assert(p[0]=='A'); *o = size; return 0;
}
int32_t fw_fs_open(const char *p, uint32_t flags, uint32_t attr) {
    (void)attr;
    pos = 0;
    if (strstr(p, "IMPORT")) { assert(!flags); return 1; }
    assert(p[0]=='A' && (!flags || flags == 0x301));
    return 2;
}
int32_t fw_fs_close(int32_t fd) { (void)fd; return 0; }
int32_t fw_fs_write(int32_t fd, const void *b, uint32_t n, uint32_t *got) {
    assert(fd==2 && n<=sizeof(disk));
    memcpy(disk,b,n);
    *got = size = n;
    if (corrupt) disk[n-1] ^= 1;
    return 0;
}
int32_t fw_fs_read(int32_t fd, void *b, uint32_t n, uint32_t *got) {
    uint32_t left = (fd==1 ? sizeof(cube)-1 : size) - pos;
    if (n>left) n=left;
    memcpy(b,(fd==1 ? (const unsigned char *)cube : disk)+pos,n);
    *got=n; pos+=n; return 0;
}
int32_t z52_fs_read_file(const char *p, void *d, uint32_t m, uint32_t *o, char *dr) {
    (void)p; (void)dr; assert(size<=m); memcpy(d,disk,size); *o=size; return 0;
}
int32_t z52_fs_unlink(const char *p, char d) { (void)p; (void)d; return 0; }
int32_t z52_fs_list_dir(const char *d, const char *e, z52_fs_dir_item_t *o, uint32_t m, uint32_t *c, char *dr) {
    (void)d; (void)e;
    if (m >= 2u) {
        strcpy(o[0].name, "Kodak_2383_D65_Warm_Cine_v2.cube");
        o[0].short_name[0] = '\0'; o[0].size = 1000u; o[0].flags = 1u;
        strcpy(o[1].name, "Fuji400.cube");
        o[1].short_name[0] = '\0'; o[1].size = 1000u; o[1].flags = 1u;
        *c = 2u;
    }
    if (dr) *dr = 'A';
    return 0;
}

static uint32_t g_active = 0u;
static uint32_t p_get(void) { return g_active; }
static void p_sel(uint32_t idx) { g_active = idx; }
static void p_fmt(uint32_t idx, char *out, uint32_t cap) {
    if (idx == 3u) { out[0] = 0; return; }
    if (idx == 0u) z52_ui_strlcpy(out, "OFF", cap);
    else { char n[8]; z52_ui_fmt_u32(n, sizeof(n), idx, 2u); z52_ui_strlcpy(out, n, cap); }
}
static const z52_ui_pager_desc_t k_pager = { 17u, p_get, p_sel, p_fmt };

static int g_occ[17], g_last_slot;
static uint32_t g_input;
static int g_src_untouched = 1;
static int am_info(uint32_t s, char *o, uint32_t c) {
    if (!g_occ[s]) return 0;
    z52_ui_strlcpy(o, "TestLUT", c);
    return 1;
}
static int32_t am_imp(const z52_fs_dir_item_t *it, char d, uint32_t s, uint32_t opt) {
    g_input = opt;
    (void)it; (void)d; g_last_slot = s; g_occ[s] = 1; return 0;
}
static int32_t am_del(uint32_t s) { g_occ[s] = 0; return 0; }
static const z52_asset_mgr_desc_t k_mgr = { "IMPORT\\PHOTO", ".cube", 1u, 16u, am_info, am_imp, am_del, NULL, NULL, 0 };

int main(void) {
    /* 1. Name middle-ellipsis & short badge */
    char disp[32], shrt[8];
    z52_ui_format_name("Kodak_2383_D65_Warm_Cine_v2.cube", disp, sizeof(disp), 20u, 1);
    assert(strlen(disp) == 20u);
    assert(strstr(disp, "...") != NULL);
    assert(strncmp(disp, "Kodak_2383", 10u) == 0);
    z52_ui_make_short_name(disp, shrt, sizeof(shrt));
    assert(strcmp(shrt, "Kodak2") == 0);

    z52_ui_pager_open(&k_pager);
    assert(z52_ui_ram()->count == 16);
    assert(strcmp(z52_ui_pager_row_label(&k_pager, 3), "04") == 0);
    z52_ui_pager_pick(&k_pager, 15);
    z52_ui_pager_open(&k_pager);
    assert(g_active == 16 && z52_ui_ram()->cursor == 15);
    z52_ui_pager_pick(&k_pager, 16);
    assert(g_active == 16);

    z52_asset_mgr_open(&k_mgr);
    assert(z52_ui_ram()->count == 1);
    z52_asset_mgr_pick(&k_mgr, 0);
    z52_asset_mgr_pick(&k_mgr, 1);
    assert(z52_ui_ram()->count == 1);
    z52_asset_mgr_back(0);
    assert(z52_ui_ram()->cursor == 1);
    z52_asset_mgr_pick(&k_mgr, 1);
    z52_asset_mgr_pick(&k_mgr, 0);
    assert(g_occ[1] && z52_ui_ram()->count == 2);
    g_occ[16] = 1;
    z52_asset_mgr_pick(&k_mgr, 0);
    z52_asset_mgr_pick(&k_mgr, 0);
    assert(z52_ui_ram()->count == 3 && z52_ui_ram()->slots[2] == 16);
    z52_asset_mgr_pick(&k_mgr, 2);
    assert(strstr(z52_asset_mgr_row_label(&k_mgr, 2), "replace S16"));
    z52_asset_mgr_pick(&k_mgr, 2);
    assert(g_last_slot == 16 && g_occ[1]);
    z52_asset_mgr_pick(&k_mgr, 1);
    assert(z52_ui_ram()->count == 2);
    z52_asset_mgr_pick(&k_mgr, 1);
    assert(strstr(z52_asset_mgr_row_label(&k_mgr, 1), "Confirm"));
    z52_asset_mgr_back(1);
    assert(!z52_ui_ram()->am_confirm_slot && g_occ[16]);
    z52_asset_mgr_pick(&k_mgr, 1);
    z52_asset_mgr_pick(&k_mgr, 1);
    assert(!g_occ[16] && g_occ[1] && g_src_untouched);
    assert(z52_ui_ram()->cursor == 1);

    const z52_import_option_t curves[] = {
        {"N-Log", Z52_INPUT_NLOG}, {"S-Log3", Z52_INPUT_SLOG3}, {"Linear", Z52_INPUT_LINEAR}
    };
    z52_asset_mgr_desc_t video = k_mgr;
    video.options = curves;
    video.option_count = 3;
    video.option_title = "LUT input curve";
    video.slot_min = 2;
    z52_asset_mgr_open(&video);
    z52_asset_mgr_pick(&video, 0);
    assert(strlen(z52_asset_mgr_row_label(&video, 0)) > 20);
    z52_asset_mgr_pick(&video, 1);
    assert(z52_ui_ram()->am_view == Z52_AM_VIEW_IMPORT_OPTIONS);
    assert(!strcmp(z52_asset_mgr_context(), "Fuji400"));
    z52_asset_mgr_pick(&video, 1);
    z52_asset_mgr_back(0);
    assert(z52_ui_ram()->cursor == 1);
    z52_asset_mgr_back(1);
    assert(z52_ui_ram()->cursor == 1 && z52_ui_ram()->count == 2);
    z52_asset_mgr_pick(&video, 1);
    z52_asset_mgr_pick(&video, 0);
    z52_asset_mgr_pick(&video, 0);
    assert(g_input == Z52_INPUT_NLOG && g_last_slot == 2);

    /* Reimport the same file into a slot on A, sourcing from B (fixed Log chroma window). */
    z52_fs_dir_item_t it = { .name = "Vision_SLog3.cube" };
    static z52_video_3dlut_t v, reload;
    z52_zvl_header_t vh;
    assert(z52_zvl_import_cube(&it, 'A', 1u, &vh, &v) == Z52_CUBE_ERR_ARG);
    assert(!z52_zvl_import_cube(&it, 'A', 16, &vh, &v));
    assert(v.c_lo == 64u && v.c_hi == 192u);
    assert(!z52_zvl_import_cube(&it, 'B', 16, &vh, &v));
    assert(v.c_lo == 64u && v.c_hi == 192u);
    /* 2^3 identity must fill every node, including the old sparse-map holes. */
    for (unsigned j = 0; j < 4913; ++j) {
        assert(g_lut_scratch[3*j] == ((j/289)*255+8)/16);
        assert(g_lut_scratch[3*j+1] == ((j/17%17)*255+8)/16);
        assert(g_lut_scratch[3*j+2] == ((j%17)*255+8)/16);
    }
    assert(!z52_zvl_load_slot(16, &vh, &reload) && !memcmp(&reload, &v, sizeof(v)));
    corrupt = 1;
    assert(z52_zvl_import_cube(&it, 'A', 16, &vh, &v) == Z52_CUBE_ERR_WRITE);
    assert(!memcmp(&reload, &v, sizeof(v)));
    z52_mipu_grade_t live[4] = {0};
    assert(z52_zpl_import_cube(&it, 'A', 1, NULL, live) == Z52_CUBE_ERR_WRITE);
    assert(!live[0].flags);
    corrupt = 0;
    assert(!z52_zpl_import_cube(&it, 'A', 1, NULL, live));
    assert(live[0].flags & Z52_MIPU_GRADE_VALID);

    /* 4. Identity 17^3 -> OKLab VA bundle + MIPU 2A 4-strength grades */
    uint8_t rgb17[Z52_CUBE_RGB17_BYTES];
    for (uint32_t r = 0u; r < 17u; r++)
        for (uint32_t g = 0u; g < 17u; g++)
            for (uint32_t b = 0u; b < 17u; b++) {
                uint8_t *p = rgb17 + (((r * 17u + g) * 17u + b) * 3u);
                p[0] = (uint8_t)((r * 255u + 8u) / 16u);
                p[1] = (uint8_t)((g * 255u + 8u) / 16u);
                p[2] = (uint8_t)((b * 255u + 8u) / 16u);
            }
    static z52_video_3dlut_t v3d;
    z52_cube_bake_video_3dlut(rgb17, 2u, &v3d);
    assert(v3d.magic == Z52_V3D_MAGIC);
    assert(v3d.grid == 17u);
    assert(v3d.c_lo == 64u && v3d.c_hi == 192u);
    assert(v3d.y1d[0] == 0u && v3d.y1d[128] == 128u && v3d.y1d[255] == 255u);
    /* Neutral center node (8, 8, 8) of identity LUT must have dy==0 (stored as 128), cb==128, cr==128 */
    uint32_t mid = (8u * 17u + 8u) * 17u + 8u;
    assert(v3d.table[mid][0] == 128u);
    assert(v3d.table[mid][1] == 128u && v3d.table[mid][2] == 128u);

    z52_mipu_grade_t grades[4];
    z52_cube_fit_mipu_grades(rgb17, grades);
    for (int i = 0; i < 4; i++) {
        assert((grades[i].flags & Z52_MIPU_GRADE_VALID) != 0u);
        assert((grades[i].flags & Z52_MIPU_GRADE_MONO) == 0u);
        assert(grades[i].cmat[0] + grades[i].cmat[1] + grades[i].cmat[2] == 1024);
        assert(grades[i].cmat[3] + grades[i].cmat[4] + grades[i].cmat[5] == 1024);
        assert(grades[i].cmat[6] + grades[i].cmat[7] + grades[i].cmat[8] == 1024);
    }

    /* 5. Monochrome 17^3 with red-heavy channel mix optimizes M1 away from BT.601 */
    for (uint32_t r = 0u; r < 17u; r++)
        for (uint32_t g = 0u; g < 17u; g++)
            for (uint32_t b = 0u; b < 17u; b++) {
                uint8_t *p = rgb17 + (((r * 17u + g) * 17u + b) * 3u);
                uint32_t y = (uint32_t)((r * 70u + g * 20u + b * 10u) * 255u / 1600u);
                p[0] = p[1] = p[2] = (uint8_t)y;
            }
    z52_cube_fit_mipu_grades(rgb17, grades);
    assert((grades[3].flags & Z52_MIPU_GRADE_MONO) != 0u);
    assert(grades[3].cmat[0] > 500 && grades[3].cmat[0] + grades[3].cmat[1] + grades[3].cmat[2] == 1024);
    assert(grades[3].cmat[0] == grades[3].cmat[3] && grades[3].cmat[1] == grades[3].cmat[4] && grades[3].cmat[2] == grades[3].cmat[5]);

    /* 6. Auto-create asset dirs once per boot */
    g_mkdir_cnt = 0;
    z52_ui_ensure_asset_dirs(1u << 0, "IMPORT\\VIDEO", "Z52\\LIB\\VIDEO");
    z52_ui_ensure_asset_dirs(1u << 0, "IMPORT\\VIDEO", "Z52\\LIB\\VIDEO");
    assert(g_mkdir_cnt == 2);

    printf("IN_CAMERA_IMPORT_ALL_OK\n");
    return 0;
}
""",
                encoding="utf-8",
            )
            bin_p = td_p / "test_import"
            res = subprocess.run(
                [
                    "clang", "-O2", "-Wall", "-Wextra", "-Werror",
                    f"-I{mock}",
                    str(td_p / "z52_ui_kit.c"),
                    str(td_p / "z52_cube_fit.c"),
                    str(td_p / "z52_cube_fit_video.c"),
                    str(td_p / "z52_cube_fit_photo.c"),
                    str(td_p / "z52_fs_replace.c"),
                    str(test_c),
                    "-o", str(bin_p),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(bin_p)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"Run failed:\n{run.stdout}\n{run.stderr}")
            self.assertIn("IN_CAMERA_IMPORT_ALL_OK", run.stdout)

    def test_cube_fit_stack_usage_under_4kb(self) -> None:
        """Every function in z52_cube_fit{,_video,_photo}.c must stay within 4 KiB stack on AArch64."""
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for name in ("z52_cube_fit.c", "z52_cube_fit_video.c", "z52_cube_fit_photo.c"):
                stem = Path(name).stem
                obj = td_p / f"{stem}.o"
                res = subprocess.run(
                    [
                        "clang", "--target=aarch64-none-elf", "-O2", "-Wall", "-Wextra",
                        "-ffreestanding", "-fno-pic", "-fno-asynchronous-unwind-tables",
                        "-fno-unwind-tables", "-fstack-usage",
                        f"-I{FW_DIR}", f"-I{RUNTIME_DIR}",
                        "-c", str(RUNTIME_DIR / name),
                        "-o", str(obj),
                    ],
                    capture_output=True, text=True,
                )
                self.assertEqual(res.returncode, 0, f"AArch64 compile failed for {name}:\n{res.stderr}")
                su_file = td_p / f"{stem}.su"
                self.assertTrue(su_file.exists(), f".su file not emitted for {name}")
                worst_fn, worst_bytes = "", 0
                for line in su_file.read_text(encoding="utf-8").splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        sz = int(parts[1])
                        if sz > worst_bytes:
                            worst_fn, worst_bytes = parts[0], sz
                        self.assertLessEqual(
                            sz, 4096,
                            f"{parts[0]} uses {sz} B stack (limit 4096 B)",
                        )
                self.assertGreater(worst_bytes, 0, f"empty stack usage output for {name} ({worst_fn})")


if __name__ == "__main__":
    unittest.main()
