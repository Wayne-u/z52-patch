#include "z52_log_lut.h"
#include "z52_log_lut_tables.h"
#include "z52_gate.h"
#include "z52_osd.h"

/* Display Unit direct-input NV12 MMIO register offsets */
#define DISP_IN_CTRL       0x0100u
#define DISP_IN_FMT        0x0200u
#define DISP_IN_DIM        0x0208u
#define DISP_IN_Y_LO       0x0210u
#define DISP_IN_Y_HI       0x0214u
#define DISP_IN_UV_LO      0x0230u
#define DISP_IN_UV_HI      0x0234u
#define DISP_IN_Y_STRIDE   0x0250u
#define DISP_IN_UV_STRIDE  0x0254u

static inline uint32_t mmio_rd32(uint64_t base, uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

static uint64_t bus_to_dram_any(uint64_t bus, uint64_t len) {
    if (len == 0ULL) {
        return 0ULL;
    }
    if ((bus >> 34) == 3ULL) {
        bus -= 0x400000000ULL;
    }
    if (bus + len < bus) {
        return 0ULL;
    }
    if (bus >= Z52_LOG_IMG_DRAM_BASE && bus + len <= Z52_LOG_IMG_DRAM_LIMIT) {
        return bus;
    }
    if (bus >= FW_DRAM_BASE && bus + len <= FW_DRAM_LIMIT) {
        return bus;
    }
    return 0ULL;
}

/* Fixed-point 17^3 trilinear YCbCr->YCbCr 3D LUT evaluation (zero float, zero division) */
static inline void log_lut_eval(
    const uint8_t *lut,
    uint8_t y, uint8_t cb, uint8_t cr,
    uint8_t *oy, uint8_t *ocb, uint8_t *ocr) {
    uint32_t yi  = (uint32_t)y >> 4;
    uint32_t yf  = (uint32_t)y & 15u;
    uint32_t cbi = (uint32_t)cb >> 4;
    uint32_t cbf = (uint32_t)cb & 15u;
    uint32_t cri = (uint32_t)cr >> 4;
    uint32_t crf = (uint32_t)cr & 15u;

    uint32_t y0w  = 16u - yf;
    uint32_t cb0w = 16u - cbf;
    uint32_t cr0w = 16u - crf;

    uint32_t w000 = y0w * cb0w * cr0w;
    uint32_t w001 = y0w * cb0w * crf;
    uint32_t w010 = y0w * cbf  * cr0w;
    uint32_t w011 = y0w * cbf  * crf;
    uint32_t w100 = yf  * cb0w * cr0w;
    uint32_t w101 = yf  * cb0w * crf;
    uint32_t w110 = yf  * cbf  * cr0w;
    uint32_t w111 = yf  * cbf  * crf;

    const uint32_t s_cr = 3u;
    const uint32_t s_cb = 17u * 3u;
    const uint32_t s_y  = 17u * 17u * 3u;
    const uint8_t *p = lut + ((yi * 17u + cbi) * 17u + cri) * 3u;

    uint32_t ry = (
        (uint32_t)p[0]                    * w000 +
        (uint32_t)p[s_cr]                 * w001 +
        (uint32_t)p[s_cb]                 * w010 +
        (uint32_t)p[s_cb + s_cr]          * w011 +
        (uint32_t)p[s_y]                  * w100 +
        (uint32_t)p[s_y + s_cr]           * w101 +
        (uint32_t)p[s_y + s_cb]           * w110 +
        (uint32_t)p[s_y + s_cb + s_cr]    * w111 + 2048u) >> 12;

    uint32_t rcb = (
        (uint32_t)p[1]                      * w000 +
        (uint32_t)p[1u + s_cr]              * w001 +
        (uint32_t)p[1u + s_cb]              * w010 +
        (uint32_t)p[1u + s_cb + s_cr]       * w011 +
        (uint32_t)p[1u + s_y]               * w100 +
        (uint32_t)p[1u + s_y + s_cr]        * w101 +
        (uint32_t)p[1u + s_y + s_cb]        * w110 +
        (uint32_t)p[1u + s_y + s_cb + s_cr] * w111 + 2048u) >> 12;

    uint32_t rcr = (
        (uint32_t)p[2]                      * w000 +
        (uint32_t)p[2u + s_cr]              * w001 +
        (uint32_t)p[2u + s_cb]              * w010 +
        (uint32_t)p[2u + s_cb + s_cr]       * w011 +
        (uint32_t)p[2u + s_y]               * w100 +
        (uint32_t)p[2u + s_y + s_cr]        * w101 +
        (uint32_t)p[2u + s_y + s_cb]        * w110 +
        (uint32_t)p[2u + s_y + s_cb + s_cr] * w111 + 2048u) >> 12;

    *oy  = (uint8_t)(ry  > 255u ? 255u : ry);
    *ocb = (uint8_t)(rcb > 255u ? 255u : rcb);
    *ocr = (uint8_t)(rcr > 255u ? 255u : rcr);
}

static void log_lut_init_if_needed(volatile z52_log_lut_state_t *st) {
    if (st->magic == Z52_LOG_LUT_MAGIC) {
        return;
    }
    st->version        = Z52_LOG_LUT_VERSION;
    st->mode           = Z52_LOG_LUT_MODE_OFF;
    st->lv_frames      = 0u;
    st->sd_slot_loaded = 0u;
    st->last_w         = 0u;
    st->last_h         = 0u;
    st->menu_paused    = 0u;
    st->force_preview  = 0u;
    st->osd_painted    = 0u;
    st->tick_div       = 0u;
    st->sd_probe_done  = 0u;
    st->sd_lut_va      = 0ULL;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_LOG_LUT_MAGIC;
}

/* Attempt to load Slot 4 Custom 17^3 .ZLUT from SD card (A:\ then B:\) */
static int log_lut_try_load_sd(volatile z52_log_lut_state_t *st) {
    if (st->sd_slot_loaded && st->sd_lut_va != 0ULL) {
        return 1;
    }
    if (st->sd_probe_done) {
        return 0;
    }
    st->sd_probe_done = 1u;

    uint8_t mounted = 0u;
    if (fw_sd_is_mounted(1u, &mounted) != FW_SD_STATUS_OK || !mounted) {
        return 0;
    }

    static const char *const k_paths[2] = {
        "A:\\Z52\\LUTS\\LOG_LUT.ZLUT",
        "B:\\Z52\\LUTS\\LOG_LUT.ZLUT",
    };

    int32_t fd = -1;
    for (uint32_t i = 0u; i < 2u; i++) {
        fd = fw_fs_open(k_paths[i], FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
        if (fd >= 0) {
            break;
        }
    }
    if (fd < 0) {
        return 0;
    }

    uint32_t total_sz = Z52_LOG_LUT_ZLUT_HDR_SZ + Z52_LOG_LUT_TABLE_BYTES;
    uint8_t *buf = (uint8_t *)fw_heap_alloc(total_sz + 64u, 0u);
    if (!buf) {
        fw_fs_close(fd);
        return 0;
    }

    fw_dcache_inv(buf, total_sz + 64u);
    uint32_t nread = 0u;
    int32_t rc = fw_fs_read(fd, buf, total_sz, &nread);
    fw_fs_close(fd);
    if (rc != 0 || nread != total_sz) {
        fw_heap_free(buf);
        return 0;
    }
    fw_dcache_clean(buf, total_sz);

    /* Validate 16-byte ZLUT header: magic="ZLUT", ver=1, grid=17, cs=1 */
    uint32_t magic = (uint32_t)buf[0] | ((uint32_t)buf[1] << 8) |
                     ((uint32_t)buf[2] << 16) | ((uint32_t)buf[3] << 24);
    uint16_t ver  = (uint16_t)buf[4] | ((uint16_t)buf[5] << 8);
    uint16_t grid = (uint16_t)buf[6] | ((uint16_t)buf[7] << 8);
    if (magic != Z52_LOG_LUT_ZLUT_MAGIC || ver != 1u || grid != Z52_LOG_LUT_GRID_SIZE) {
        fw_heap_free(buf);
        return 0;
    }

    st->sd_lut_va      = (uint64_t)(uintptr_t)(buf + Z52_LOG_LUT_ZLUT_HDR_SZ);
    st->sd_slot_loaded = 1u;
    __asm__ volatile("dmb ishst" ::: "memory");
    return 1;
}

/* Clear ONLY pixels owned by Video Log LUT (sentinel alpha 0xD2); never touches HUD (0xFF) */
static void log_lut_clear_osd(const z52_osd_surface_t *osd, uint32_t w, uint32_t h) {
    for (uint32_t y = 0u; y < h; y++) {
        volatile uint8_t *arow = osd->alpha + (uint64_t)y * osd->astride;
        for (uint32_t x = 0u; x < w; x++) {
            if (arow[x] == Z52_LOG_LUT_ALPHA) {
                arow[x] = 0u;
            }
        }
    }
}

/* 4x4 center alpha coverage heuristic: >= 6 opaque (>= 0xF0) hits means Nikon menu is open */
static int log_lut_menu_is_open(const z52_osd_surface_t *osd, uint32_t w, uint32_t h) {
    uint32_t hits = 0u;
    for (uint32_t r = 0u; r < 4u; r++) {
        uint32_t sy = (h * (2u + r)) >> 3;
        if (sy >= h) continue;
        const volatile uint8_t *arow = osd->alpha + (uint64_t)sy * osd->astride;
        for (uint32_t c = 0u; c < 4u; c++) {
            uint32_t sx = (w * (2u + c)) >> 3;
            if (sx >= w) continue;
            if (arow[sx] >= 0xF0u) {
                hits++;
            }
        }
    }
    return (hits >= 6u);
}

typedef struct lv_source {
    const volatile uint8_t *y_plane;
    const volatile uint8_t *uv_plane;
    uint32_t                w;
    uint32_t                h;
    uint32_t                ystride;
    uint32_t                uvstride;
} lv_source_t;

static int probe_disp_nv12(uint64_t base, lv_source_t *out) {
    if ((mmio_rd32(base, DISP_IN_CTRL) & 3u) != 3u) {
        return 0;
    }
    if ((mmio_rd32(base, DISP_IN_FMT) & 31u) != 4u) {
        return 0;
    }
    uint32_t dim = mmio_rd32(base, DISP_IN_DIM);
    uint32_t vw  = dim & 0xFFFFu;
    uint32_t vh  = (dim >> 16) & 0x3FFFu;
    if (vw < 16u || vw > 1920u || (vw & 1u) != 0u) return 0;
    if (vh < 16u || vh > 1080u || (vh & 1u) != 0u) return 0;

    uint32_t ystride  = mmio_rd32(base, DISP_IN_Y_STRIDE) & 0xFFFFu;
    uint32_t uvstride = mmio_rd32(base, DISP_IN_UV_STRIDE) & 0xFFFFu;
    if (ystride < vw || ystride > 4096u || uvstride < vw || uvstride > 4096u) {
        return 0;
    }

    uint64_t ybus = (uint64_t)mmio_rd32(base, DISP_IN_Y_LO) |
                    ((uint64_t)(mmio_rd32(base, DISP_IN_Y_HI) & 0xFu) << 32);
    uint64_t uvbus = (uint64_t)mmio_rd32(base, DISP_IN_UV_LO) |
                     ((uint64_t)(mmio_rd32(base, DISP_IN_UV_HI) & 0xFu) << 32);

    uint64_t ypa  = bus_to_dram_any(ybus,  (uint64_t)ystride  * (uint64_t)vh);
    uint64_t uvpa = bus_to_dram_any(uvbus, (uint64_t)uvstride * (uint64_t)(vh >> 1));
    if (!ypa || !uvpa) {
        return 0;
    }

    out->y_plane  = (const volatile uint8_t *)(uintptr_t)ypa;
    out->uv_plane = (const volatile uint8_t *)(uintptr_t)uvpa;
    out->w        = vw;
    out->h        = vh;
    out->ystride  = ystride;
    out->uvstride = uvstride;
    return 1;
}

static int is_video_monitor_active(volatile z52_log_lut_state_t *st) {
    if (st->force_preview) {
        return 1;
    }
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    uint32_t va_mode    = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_MODE_VA;
    return (disp_state != 0u || va_mode != 0u);
}

void z52_log_lut_tick(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);

    uint32_t mode = st->mode;
    int active = z52_is_armed() &&
                 (mode >= 1u && mode <= Z52_LOG_LUT_MODE_MAX) &&
                 is_video_monitor_active(st);

    if (!active) {
        st->menu_paused = 0u;
        if (st->osd_painted) {
            z52_osd_surface_t osd;
            uint32_t cw = (st->last_w >= 16u && st->last_w <= 1024u) ? st->last_w : 1024u;
            uint32_t ch = (st->last_h >= 16u && st->last_h <= 682u)  ? st->last_h : 682u;
            if (z52_osd_acquire(&osd, cw, ch)) {
                log_lut_clear_osd(&osd, cw, ch);
                st->osd_painted = 0u;
            }
        }
        return;
    }

    if ((st->tick_div++ & 1u) != 0u) {
        return;
    }

    lv_source_t src;
    if (!probe_disp_nv12(FW_DISP1_BASE, &src) && !probe_disp_nv12(FW_DISP0_BASE, &src)) {
        if (st->osd_painted) {
            z52_osd_surface_t osd;
            uint32_t cw = (st->last_w >= 16u && st->last_w <= 1024u) ? st->last_w : 1024u;
            uint32_t ch = (st->last_h >= 16u && st->last_h <= 682u)  ? st->last_h : 682u;
            if (z52_osd_acquire(&osd, cw, ch)) {
                log_lut_clear_osd(&osd, cw, ch);
                st->osd_painted = 0u;
            }
        }
        return;
    }

    uint32_t rw = (src.w <= 1024u) ? (src.w & ~1u) : 1024u;
    uint32_t rh = (src.h <= 682u)  ? (src.h & ~1u) : 682u;
    z52_osd_surface_t osd;
    if (!z52_osd_acquire(&osd, rw, rh)) {
        return;
    }

    if (log_lut_menu_is_open(&osd, rw, rh)) {
        st->menu_paused = 1u;
        if (st->osd_painted) {
            log_lut_clear_osd(&osd, rw, rh);
            st->osd_painted = 0u;
        }
        return;
    }
    st->menu_paused = 0u;

    const uint8_t *lut = k_z52_log_luts[0];
    if (mode >= 1u && mode <= Z52_LOG_LUT_BUILTIN_CNT) {
        lut = k_z52_log_luts[mode - 1u];
    } else if (mode == Z52_LOG_LUT_MODE_CUSTOM) {
        if (log_lut_try_load_sd(st) && st->sd_lut_va != 0ULL) {
            lut = (const uint8_t *)(uintptr_t)st->sd_lut_va;
        } else {
            lut = k_z52_log_luts[0]; /* Graceful fallback to Slot 1 Rec709 */
        }
    }

    /* 2x2 downsampled trilinear 17^3 YCbCr->YCbCr preview onto YUVA422 OSD */
    for (uint32_t y = 0u; y + 1u < rh; y += 2u) {
        const volatile uint8_t *yrow  = src.y_plane  + (uint64_t)y * src.ystride;
        const volatile uint8_t *uvrow = src.uv_plane + (uint64_t)(y >> 1) * src.uvstride;
        volatile uint8_t *crow0 = osd.color + (uint64_t)y * osd.stride;
        volatile uint8_t *crow1 = osd.color + (uint64_t)(y + 1u) * osd.stride;
        volatile uint8_t *arow0 = osd.alpha + (uint64_t)y * osd.astride;
        volatile uint8_t *arow1 = osd.alpha + (uint64_t)(y + 1u) * osd.astride;

        for (uint32_t x = 0u; x + 1u < rw; x += 2u) {
            uint8_t a00 = arow0[x];
            uint8_t a01 = arow0[x + 1u];
            uint8_t a10 = arow1[x];
            uint8_t a11 = arow1[x + 1u];

            int ok0 = (a00 == 0u || a00 == Z52_LOG_LUT_ALPHA) &&
                      (a01 == 0u || a01 == Z52_LOG_LUT_ALPHA);
            int ok1 = (a10 == 0u || a10 == Z52_LOG_LUT_ALPHA) &&
                      (a11 == 0u || a11 == Z52_LOG_LUT_ALPHA);
            if (!ok0 && !ok1) {
                continue;
            }

            uint8_t oy, ocb, ocr;
            log_lut_eval(lut, yrow[x], uvrow[x], uvrow[x + 1u], &oy, &ocb, &ocr);

            uint32_t coff = x * 2u;
            if (ok0) {
                crow0[coff]      = oy;
                crow0[coff + 1u] = oy;
                crow0[coff + 2u] = ocb;
                crow0[coff + 3u] = ocr;
                arow0[x]         = Z52_LOG_LUT_ALPHA;
                arow0[x + 1u]    = Z52_LOG_LUT_ALPHA;
            }
            if (ok1) {
                crow1[coff]      = oy;
                crow1[coff + 1u] = oy;
                crow1[coff + 2u] = ocb;
                crow1[coff + 3u] = ocr;
                arow1[x]         = Z52_LOG_LUT_ALPHA;
                arow1[x + 1u]    = Z52_LOG_LUT_ALPHA;
            }
        }
    }

    st->last_w      = rw;
    st->last_h      = rh;
    st->osd_painted = 1u;
    st->lv_frames++;
}

uint32_t z52_log_lut_menu_get(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    uint32_t m = st->mode;
    return (m <= Z52_LOG_LUT_MODE_MAX) ? m : Z52_LOG_LUT_MODE_OFF;
}

void z52_log_lut_menu_pick(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (idx > Z52_LOG_LUT_MODE_MAX) {
        idx = Z52_LOG_LUT_MODE_OFF;
    }
    st->mode = idx;
    if (idx == Z52_LOG_LUT_MODE_CUSTOM) {
        st->sd_probe_done = 0u; /* Allow fresh SD probe when user picks Slot 4 */
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    if (idx != Z52_LOG_LUT_MODE_OFF) {
        z52_gate_arm_from_menu();
    }
}
