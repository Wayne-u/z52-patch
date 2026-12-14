#include "photo_lut.h"
#include "photo_lut_tables.h"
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

/* Hardware JPEG encoder (engine15e2) MMIO register offsets */
#define JPEG_R_MODE        0x0000u
#define JPEG_R_Y_STRIDE    0x0410u
#define JPEG_R_UV_STRIDE   0x0414u
#define JPEG_R_WIDTH       0x0418u
#define JPEG_R_HEIGHT      0x041Cu
#define JPEG_R_Y_ADDR      0x0430u
#define JPEG_R_UV_ADDR     0x0434u

#define JPEG_MODE_ENCODE   0x31u
#define JPEG_MAX_W         8192u
#define JPEG_MAX_H         6144u
#define JPEG_MAX_STRIDE    16384u
#define JPEG_MAX_PLANE     (64ULL * 1024ULL * 1024ULL)

static inline uint32_t mmio_rd32(uint64_t base, uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

/* Translate DMA bus address to linear DRAM VA (accepts Image Bank 0x8..0x9 and OS DRAM 0xA..0xA8) */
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
    if (bus >= Z52_IMG_DRAM_BASE && bus + len <= Z52_IMG_DRAM_LIMIT) {
        return bus;
    }
    if (bus >= FW_DRAM_BASE && bus + len <= FW_DRAM_LIMIT) {
        return bus;
    }
    return 0ULL;
}

/* Fixed-point 17^3 trilinear YCbCr->YCbCr 3D LUT evaluation (zero float, zero division) */
static inline void photo_lut_eval(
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
        (uint32_t)p[0]                   * w000 +
        (uint32_t)p[s_cr]                * w001 +
        (uint32_t)p[s_cb]                * w010 +
        (uint32_t)p[s_cb + s_cr]         * w011 +
        (uint32_t)p[s_y]                 * w100 +
        (uint32_t)p[s_y + s_cr]          * w101 +
        (uint32_t)p[s_y + s_cb]          * w110 +
        (uint32_t)p[s_y + s_cb + s_cr]   * w111 + 2048u) >> 12;

    uint32_t rcb = (
        (uint32_t)p[1]                     * w000 +
        (uint32_t)p[1u + s_cr]             * w001 +
        (uint32_t)p[1u + s_cb]             * w010 +
        (uint32_t)p[1u + s_cb + s_cr]      * w011 +
        (uint32_t)p[1u + s_y]              * w100 +
        (uint32_t)p[1u + s_y + s_cr]       * w101 +
        (uint32_t)p[1u + s_y + s_cb]       * w110 +
        (uint32_t)p[1u + s_y + s_cb + s_cr]* w111 + 2048u) >> 12;

    uint32_t rcr = (
        (uint32_t)p[2]                     * w000 +
        (uint32_t)p[2u + s_cr]             * w001 +
        (uint32_t)p[2u + s_cb]             * w010 +
        (uint32_t)p[2u + s_cb + s_cr]      * w011 +
        (uint32_t)p[2u + s_y]              * w100 +
        (uint32_t)p[2u + s_y + s_cr]       * w101 +
        (uint32_t)p[2u + s_y + s_cb]       * w110 +
        (uint32_t)p[2u + s_y + s_cb + s_cr]* w111 + 2048u) >> 12;

    *oy  = (uint8_t)(ry  > 255u ? 255u : ry);
    *ocb = (uint8_t)(rcb > 255u ? 255u : rcb);
    *ocr = (uint8_t)(rcr > 255u ? 255u : rcr);
}

static void photo_lut_init_if_needed(volatile z52_photo_lut_state_t *st) {
    if (st->magic == Z52_PHOTO_LUT_MAGIC) {
        return;
    }
    st->version        = Z52_PHOTO_LUT_VERSION;
    st->mode           = Z52_PHOTO_LUT_MODE_OFF;
    st->lv_frames      = 0u;
    st->jpeg_bakes     = 0u;
    st->last_w         = 0u;
    st->last_h         = 0u;
    st->menu_paused    = 0u;
    st->persist_loaded = 0u;
    st->persist_saves  = 0u;
    st->osd_painted    = 0u;
    st->tick_div       = 0u;
    st->last_graded_y  = 0ULL;
    st->last_graded_uv = 0ULL;
    st->jpeg_skips     = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_PHOTO_LUT_MAGIC;
}

static void photo_lut_sync_from_persist(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist_read_raw(&raw)) {
        uint32_t m = ((uint32_t)raw >> Z52_PERSIST_LUT_SHIFT) & Z52_PERSIST_LUT_MASK;
        if (m <= Z52_PHOTO_LUT_MODE_MAX) {
            st->persist_loaded = 1u;
            st->mode = m;
            __asm__ volatile("dmb ishst" ::: "memory");
            if (m != Z52_PHOTO_LUT_MODE_OFF) {
                z52_gate_arm_from_menu();
            }
        }
    }
}

/* Clear ONLY pixels owned by Photo LUT (sentinel alpha 0xD1); never touches Nikon HUD (0xFF) */
static void photo_lut_clear_osd(const z52_osd_surface_t *osd, uint32_t w, uint32_t h) {
    for (uint32_t y = 0u; y < h; y++) {
        volatile uint8_t *arow = osd->alpha + (uint64_t)y * osd->astride;
        for (uint32_t x = 0u; x < w; x++) {
            if (arow[x] == Z52_PHOTO_LUT_ALPHA) {
                arow[x] = 0u;
            }
        }
    }
}

/* 4x4 center alpha coverage heuristic: >= 6 opaque (>= 0xF0) hits means Nikon menu is open */
static int photo_lut_menu_is_open(const z52_osd_surface_t *osd, uint32_t w, uint32_t h) {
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

/* ---- Path A: LiveView True 3D LUT Preview (~10 Hz periodic tick) ---- */

void z52_photo_lut_tick(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();

    uint32_t mode = st->mode;
    int active = z52_is_armed() && (mode >= 1u && mode <= Z52_PHOTO_LUT_COUNT);

    if (!active) {
        st->menu_paused = 0u;
        if (st->osd_painted) {
            z52_osd_surface_t osd;
            uint32_t cw = (st->last_w >= 16u && st->last_w <= 1024u) ? st->last_w : 1024u;
            uint32_t ch = (st->last_h >= 16u && st->last_h <= 682u)  ? st->last_h : 682u;
            if (z52_osd_acquire(&osd, cw, ch)) {
                photo_lut_clear_osd(&osd, cw, ch);
                st->osd_painted = 0u;
            }
        }
        return;
    }

    /* Throttle preview to ~10 Hz (renders immediately on tick_div == 0) */
    if ((st->tick_div++ & 1u) != 0u) {
        return;
    }

    lv_source_t src;
    if (!probe_disp_nv12(FW_DISP1_BASE, &src) && !probe_disp_nv12(Z52_DISP0_BASE, &src)) {
        if (st->osd_painted) {
            z52_osd_surface_t osd;
            uint32_t cw = (st->last_w >= 16u && st->last_w <= 1024u) ? st->last_w : 1024u;
            uint32_t ch = (st->last_h >= 16u && st->last_h <= 682u)  ? st->last_h : 682u;
            if (z52_osd_acquire(&osd, cw, ch)) {
                photo_lut_clear_osd(&osd, cw, ch);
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

    if (photo_lut_menu_is_open(&osd, rw, rh)) {
        st->menu_paused = 1u;
        if (st->osd_painted) {
            photo_lut_clear_osd(&osd, rw, rh);
            st->osd_painted = 0u;
        }
        return;
    }
    st->menu_paused = 0u;

    const uint8_t *lut = k_z52_photo_luts[mode - 1u];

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

            int ok0 = (a00 == 0u || a00 == Z52_PHOTO_LUT_ALPHA) &&
                      (a01 == 0u || a01 == Z52_PHOTO_LUT_ALPHA);
            int ok1 = (a10 == 0u || a10 == Z52_PHOTO_LUT_ALPHA) &&
                      (a11 == 0u || a11 == Z52_PHOTO_LUT_ALPHA);
            if (!ok0 && !ok1) {
                continue;
            }

            uint8_t oy, ocb, ocr;
            photo_lut_eval(lut, yrow[x], uvrow[x], uvrow[x + 1u], &oy, &ocb, &ocr);

            uint32_t coff = x * 2u;
            if (ok0) {
                crow0[coff]      = oy;
                crow0[coff + 1u] = oy;
                crow0[coff + 2u] = ocb;
                crow0[coff + 3u] = ocr;
                arow0[x]         = Z52_PHOTO_LUT_ALPHA;
                arow0[x + 1u]    = Z52_PHOTO_LUT_ALPHA;
            }
            if (ok1) {
                crow1[coff]      = oy;
                crow1[coff + 1u] = oy;
                crow1[coff + 2u] = ocb;
                crow1[coff + 3u] = ocr;
                arow1[x]         = Z52_PHOTO_LUT_ALPHA;
                arow1[x + 1u]    = Z52_PHOTO_LUT_ALPHA;
            }
        }
    }

    st->osd_painted = 1u;
    st->last_w      = rw;
    st->last_h      = rh;
    st->lv_frames++;
}

/* ---- Path B: Still JPEG Pre-Encode In-Place 3D LUT Bake ---- */

static void dcache_clean_range(uint64_t addr, uint64_t len) {
    uint64_t cur = addr & ~63ULL;
    uint64_t end = addr + len;
    while (cur < end) {
        __asm__ volatile("dc cvac, %0" :: "r"(cur) : "memory");
        cur += 64ULL;
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

static uint64_t resolve_jpeg_mmio(const uint64_t *regs) {
    if (!regs) {
        return 0ULL;
    }
    uint64_t desc = regs[0];
    if (desc >= FW_DRAM_BASE && desc + 16ULL <= FW_DRAM_LIMIT) {
        uint64_t c0 = *(volatile const uint64_t *)(uintptr_t)desc;
        if (c0 == Z52_JPEG0_MMIO_BASE || c0 == Z52_JPEG1_MMIO_BASE) {
            return c0;
        }
        uint64_t c1 = *(volatile const uint64_t *)(uintptr_t)(desc + 8ULL);
        if (c1 == Z52_JPEG0_MMIO_BASE || c1 == Z52_JPEG1_MMIO_BASE) {
            return c1;
        }
    }
    return 0ULL;
}

void z52_photo_lut_pre_jpeg(uint64_t *regs) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    if (st->magic != Z52_PHOTO_LUT_MAGIC || !z52_is_armed()) {
        return;
    }
    uint32_t mode = st->mode;
    if (mode < 1u || mode > Z52_PHOTO_LUT_COUNT) {
        return;
    }

    uint64_t mmio = resolve_jpeg_mmio(regs);
    if (!mmio) {
        return;
    }
    if ((mmio_rd32(mmio, JPEG_R_MODE) & 0xFFu) != JPEG_MODE_ENCODE) {
        return;
    }

    uint32_t stride   = mmio_rd32(mmio, JPEG_R_Y_STRIDE);
    uint32_t uvstride = mmio_rd32(mmio, JPEG_R_UV_STRIDE);
    uint32_t w        = mmio_rd32(mmio, JPEG_R_WIDTH);
    uint32_t h        = mmio_rd32(mmio, JPEG_R_HEIGHT);
    uint64_t y_pa     = (uint64_t)mmio_rd32(mmio, JPEG_R_Y_ADDR) << 4;
    uint64_t uv_pa    = (uint64_t)mmio_rd32(mmio, JPEG_R_UV_ADDR) << 4;

    /* Strict geometry & Image Bank DRAM bounds check */
    if (w == 0u || w > JPEG_MAX_W || (w & 1u) != 0u ||
        h == 0u || h > JPEG_MAX_H || (h & 1u) != 0u ||
        stride < w || stride > JPEG_MAX_STRIDE || uvstride != stride) {
        st->jpeg_skips++;
        return;
    }

    uint64_t plane = (uint64_t)stride * (uint64_t)h;
    if (plane == 0ULL || plane > JPEG_MAX_PLANE || y_pa == uv_pa ||
        y_pa < Z52_IMG_DRAM_BASE || y_pa > Z52_IMG_DRAM_LIMIT - plane ||
        uv_pa < Z52_IMG_DRAM_BASE || uv_pa > Z52_IMG_DRAM_LIMIT - plane) {
        st->jpeg_skips++;
        return;
    }

    /* Deduplicate (y_pa, uv_pa) so preflight count-only passes never double-grade */
    if (y_pa == st->last_graded_y && uv_pa == st->last_graded_uv) {
        st->jpeg_skips++;
        return;
    }

    const uint8_t *lut = k_z52_photo_luts[mode - 1u];

    /* In-place NV16 (4:2:2) Y + interleaved UV transform */
    for (uint32_t row = 0u; row < h; row++) {
        volatile uint8_t *yr  = (volatile uint8_t *)(uintptr_t)(y_pa  + (uint64_t)row * stride);
        volatile uint8_t *uvr = (volatile uint8_t *)(uintptr_t)(uv_pa + (uint64_t)row * uvstride);
        for (uint32_t x = 0u; x < w; x += 2u) {
            uint8_t y0 = yr[x];
            uint8_t y1 = yr[x + 1u];
            uint8_t cb = uvr[x];
            uint8_t cr = uvr[x + 1u];

            uint8_t oy0, cb0, cr0;
            uint8_t oy1, cb1, cr1;
            photo_lut_eval(lut, y0, cb, cr, &oy0, &cb0, &cr0);
            photo_lut_eval(lut, y1, cb, cr, &oy1, &cb1, &cr1);

            yr[x]       = oy0;
            yr[x + 1u]  = oy1;
            uvr[x]      = (uint8_t)(((uint32_t)cb0 + (uint32_t)cb1 + 1u) >> 1);
            uvr[x + 1u] = (uint8_t)(((uint32_t)cr0 + (uint32_t)cr1 + 1u) >> 1);
        }
    }

    /* Clean D-cache so the 0x15E20000/0x15E21000 hardware JPEG engine reads graded pixels */
    dcache_clean_range(y_pa, plane);
    dcache_clean_range(uv_pa, plane);

    st->last_graded_y  = y_pa;
    st->last_graded_uv = uv_pa;
    st->last_w         = w;
    st->last_h         = h;
    st->jpeg_bakes++;
}

/* ---- Native Menu callbacks ---- */

uint32_t z52_photo_lut_menu_get(void) {
    photo_lut_sync_from_persist();
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    if (st->magic != Z52_PHOTO_LUT_MAGIC) {
        return Z52_PHOTO_LUT_MODE_OFF;
    }
    uint32_t m = st->mode;
    return (m <= Z52_PHOTO_LUT_MODE_MAX) ? m : Z52_PHOTO_LUT_MODE_OFF;
}

void z52_photo_lut_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_LUT_MODE_MAX) {
        mode = Z52_PHOTO_LUT_MODE_OFF;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    st->persist_loaded = 1u;
    st->mode           = mode;
    st->tick_div       = 0u;  /* Refresh preview immediately on next tick */
    __asm__ volatile("dmb ishst" ::: "memory");

    if (mode != Z52_PHOTO_LUT_MODE_OFF) {
        z52_gate_arm_from_menu();
    }
    z52_persist_set_field(Z52_PERSIST_LUT_SHIFT, Z52_PERSIST_LUT_MASK, mode);
    st->persist_saves++;
}
