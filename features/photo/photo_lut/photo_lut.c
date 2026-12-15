#include "photo_lut.h"
#include "photo_lut_tables.h"
#include "z52_osd.h"

/* Pure-RO code module: ZERO writable .data/.bss globals.
 * All mutable state lives in z52_photo_lut_state_t (512 B) and the fixed
 * 256 KB DRAM LUT pool (runtime/z52_lut_io.h). */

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

static const char *const k_builtin_slot_names[Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "1: Cine Teal",
    "2: Kodak Warm",
    "3: B&W High",
};

static const char *const k_builtin_slot_shorts[Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "Teal",
    "Warm",
    "B&W",
};

static const char *const k_empty_slot_names[Z52_PHOTO_LUT_SLOTS - Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "4: (Empty)",
    "5: (Empty)",
    "6: (Empty)",
    "7: (Empty)",
    "8: (Empty)",
};

static const char *const k_empty_slot_shorts[Z52_PHOTO_LUT_SLOTS - Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "S4",
    "S5",
    "S6",
    "S7",
    "S8",
};

static inline uint32_t mmio_rd32(uint64_t base, uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

static inline void photo_lut_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static void copy_str_vol(volatile char *dst, uint32_t cap, const char *src) {
    uint32_t i = 0u;
    if (src) {
        while (i + 1u < cap && src[i] != '\0') {
            dst[i] = src[i];
            i++;
        }
    }
    while (i < cap) {
        dst[i++] = '\0';
    }
}

/* Translate DMA bus address to linear DRAM VA (accepts Image Bank 0x8..0xA and OS DRAM 0xA..0xA8) */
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
    if (bus >= FW_IMG_DRAM_BASE && bus + len <= FW_IMG_DRAM_LIMIT) {
        return bus;
    }
    if (bus >= FW_DRAM_BASE && bus + len <= FW_DRAM_LIMIT) {
        return bus;
    }
    return 0ULL;
}

static inline void photo_lut_reset_jpeg_dedup(volatile z52_photo_lut_state_t *st) {
    st->last_graded_y   = 0ULL;
    st->last_graded_uv  = 0ULL;
    st->jpeg_dedup_ttl  = 0u;
    st->jpeg_dedup_mode = 0u;
}

static void photo_lut_apply_slot_default(
    volatile z52_photo_lut_state_t *st, uint32_t slot, int compute_crc) {
    if (slot < 1u || slot > Z52_PHOTO_LUT_SLOTS) {
        return;
    }
    uint32_t idx = slot - 1u;
    uint32_t bit = 1u << idx;
    st->imported_mask &= ~bit;
    if (idx < Z52_PHOTO_LUT_BUILTIN_COUNT) {
        st->loaded_mask  |= bit;
        st->slot_src[idx] = Z52_LUT_SRC_BUILTIN;
        st->slot_crc[idx] = compute_crc
            ? z52_lut_crc32(k_z52_photo_luts[idx], Z52_ZLUT_TABLE_BYTES)
            : 0u;
        copy_str_vol(st->slot_names[idx], Z52_ZLUT_NAME_MAX, k_builtin_slot_names[idx]);
        copy_str_vol(st->slot_shorts[idx], Z52_ZLUT_SHORT_MAX, k_builtin_slot_shorts[idx]);
    } else {
        uint32_t eidx = idx - Z52_PHOTO_LUT_BUILTIN_COUNT;
        st->loaded_mask  &= ~bit;
        st->slot_src[idx] = Z52_LUT_SRC_NONE;
        st->slot_crc[idx] = 0u;
        copy_str_vol(st->slot_names[idx], Z52_ZLUT_NAME_MAX, k_empty_slot_names[eidx]);
        copy_str_vol(st->slot_shorts[idx], Z52_ZLUT_SHORT_MAX, k_empty_slot_shorts[eidx]);
    }
}

static void photo_lut_init_if_needed(volatile z52_photo_lut_state_t *st) {
    if (st->magic == Z52_PHOTO_LUT_MAGIC && st->version == Z52_PHOTO_LUT_VERSION) {
        return;
    }
    st->version         = Z52_PHOTO_LUT_VERSION;
    st->mode            = Z52_PHOTO_LUT_MODE_OFF;
    st->lv_frames       = 0u;
    st->jpeg_bakes      = 0u;
    st->last_w          = 0u;
    st->last_h          = 0u;
    st->menu_paused     = 0u;
    st->persist_loaded  = 0u;
    st->persist_saves   = 0u;
    st->osd_painted     = 0u;
    st->tick_div        = 0u;
    st->last_graded_y   = 0ULL;
    st->last_graded_uv  = 0ULL;
    st->jpeg_skips      = 0u;
    st->loaded_mask     = 0u;
    st->imported_mask   = 0u;
    st->scan_done       = 0u;
    st->rescan_req      = 0u;
    st->last_vfs_gen    = 0u;
    st->load_errors     = 0u;
    st->active_disp     = 0xFFFFFFFFu;
    st->last_mode       = Z52_PHOTO_LUT_MODE_OFF;
    st->jpeg_dedup_ttl  = 0u;
    st->jpeg_dedup_mode = 0u;
    for (uint32_t i = 0u; i < 11u; i++) {
        st->reserved[i] = 0u;
    }
    for (uint32_t s = 1u; s <= Z52_PHOTO_LUT_SLOTS; s++) {
        photo_lut_apply_slot_default(st, s, 0);
    }
    photo_lut_dmb_ishst();
    st->magic = Z52_PHOTO_LUT_MAGIC;
}

static void photo_lut_sync_from_persist(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }

    /* Primary persistence: SNOR Word 2 (0x0F20, 4-bit photo_lut 0..8) */
    uint16_t raw2 = 0u;
    if (z52_persist2_read_raw(&raw2)) {
        uint32_t m = ((uint32_t)raw2 >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK;
        if (m <= Z52_PHOTO_LUT_MODE_MAX) {
            st->persist_loaded = 1u;
            st->mode           = m;
            st->tick_div       = 0u;
            photo_lut_dmb_ishst();
            if (m != Z52_PHOTO_LUT_MODE_OFF) {
                z52_gate_arm_from_menu();
            }
        }
        return;
    }

    /* Legacy migration: if Word 2 is factory-empty, adopt non-zero 0..3 from Word 1 (0x0F0B) */
    uint16_t raw1 = 0u;
    if (z52_persist_read_raw(&raw1) && st->mode == Z52_PHOTO_LUT_MODE_OFF) {
        uint32_t m = ((uint32_t)raw1 >> Z52_PERSIST_LUT_SHIFT) & Z52_PERSIST_LUT_MASK;
        if (m >= 1u && m <= Z52_PHOTO_LUT_BUILTIN_COUNT) {
            st->persist_loaded = 1u;
            st->mode           = m;
            st->tick_div       = 0u;
            photo_lut_dmb_ishst();
            z52_gate_arm_from_menu();
        }
    }
}

/* Scan all 8 Photo LUT slots from QSD2 / QSD1 / A:\ / B:\ into the fixed DRAM pool.
 * Corrupt/bad-CRC files increment load_errors and never overwrite a live slot. */
static void photo_lut_scan_slots(volatile z52_photo_lut_state_t *st) {
    uint32_t vfs_gen  = z52_lut_vfs_generation();
    int      any_busy = 0;

    for (uint32_t slot = 1u; slot <= Z52_PHOTO_LUT_SLOTS; slot++) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        z52_lut_meta_t meta;
        int32_t rc = z52_lut_load_slot(Z52_LUT_KIND_PHOTO, slot, &meta);

        if (rc == Z52_LUT_OK) {
            char fmt_lbl[Z52_ZLUT_NAME_MAX];
            char fmt_short[Z52_ZLUT_SHORT_MAX];
            z52_lut_format_slot_label(
                slot,
                meta.has_name ? meta.name : NULL,
                meta.short_name,
                fmt_lbl,
                fmt_short);
            st->loaded_mask   |= bit;
            st->imported_mask |= bit;
            st->slot_crc[idx]  = meta.crc32;
            st->slot_src[idx]  = meta.source;
            copy_str_vol(st->slot_names[idx], Z52_ZLUT_NAME_MAX, fmt_lbl);
            copy_str_vol(st->slot_shorts[idx], Z52_ZLUT_SHORT_MAX, fmt_short);
        } else if (rc == Z52_LUT_ERR_BUSY) {
            any_busy = 1;
        } else if (rc == Z52_LUT_ERR_NOT_FOUND) {
            photo_lut_apply_slot_default(st, slot, 1);
        } else {
            /* Corrupt header, CRC mismatch, or read error: preserve any live slot */
            st->load_errors++;
            if ((st->loaded_mask & bit) == 0u) {
                photo_lut_apply_slot_default(st, slot, 1);
            } else if ((st->imported_mask & bit) == 0u &&
                       idx < Z52_PHOTO_LUT_BUILTIN_COUNT &&
                       st->slot_crc[idx] == 0u) {
                st->slot_crc[idx] = z52_lut_crc32(k_z52_photo_luts[idx], Z52_ZLUT_TABLE_BYTES);
            }
        }
    }

    if (!any_busy) {
        st->last_vfs_gen = vfs_gen;
        st->scan_done    = 1u;
        st->rescan_req   = 0u;
    }
    st->tick_div = 0u;
    photo_lut_reset_jpeg_dedup(st);
    photo_lut_dmb_ishst();
}

static const uint8_t *photo_lut_get_table(volatile const z52_photo_lut_state_t *st, uint32_t mode) {
    if (mode < 1u || mode > Z52_PHOTO_LUT_SLOTS) {
        return NULL;
    }
    uint32_t idx = mode - 1u;
    uint32_t bit = 1u << idx;
    if ((st->loaded_mask & bit) == 0u) {
        return NULL;
    }
    if ((st->imported_mask & bit) != 0u) {
        return z52_lut_photo_slot_ptr(mode);
    }
    if (idx < Z52_PHOTO_LUT_BUILTIN_COUNT) {
        return k_z52_photo_luts[idx];
    }
    return NULL;
}

/* Clear ONLY pixels owned by Photo LUT (sentinel alpha 0xD1); never touches Nikon HUD (0xFF). */
static void photo_lut_clear_osd(const z52_osd_surface_t *osd, uint32_t w, uint32_t h) {
    uint32_t cleared_any = 0u;
    for (uint32_t y = 0u; y < h; y++) {
        volatile uint8_t *arow = osd->alpha + (uint64_t)y * osd->astride;
        for (uint32_t x = 0u; x < w; x++) {
            if (arow[x] == Z52_PHOTO_LUT_ALPHA) {
                arow[x] = 0u;
                cleared_any = 1u;
            }
        }
    }
    if (cleared_any) {
        z52_osd_flush_rect(osd, 0u, 0u, w, h);
    }
}

static void photo_lut_clear_unit(uint64_t disp_base, uint32_t cw, uint32_t ch) {
    z52_osd_surface_t osd;
    if (z52_osd_acquire_unit(disp_base, &osd, cw, ch)) {
        photo_lut_clear_osd(&osd, cw, ch);
    } else if (ch > 682u && z52_osd_acquire_unit(disp_base, &osd, cw, 682u)) {
        photo_lut_clear_osd(&osd, cw, 682u);
    }
}

static void photo_lut_clear_active_osd(volatile z52_photo_lut_state_t *st) {
    uint32_t cw = (st->last_w >= 16u && st->last_w <= 1024u) ? (st->last_w & ~1u) : 1024u;
    uint32_t ch = (st->last_h >= 16u && st->last_h <= 768u)  ? (st->last_h & ~1u) : 682u;
    uint64_t first  = (st->active_disp == 0u) ? Z52_DISP_EVF_BASE : Z52_DISP_LCD_BASE;
    uint64_t second = (st->active_disp == 0u) ? Z52_DISP_LCD_BASE : Z52_DISP_EVF_BASE;
    photo_lut_clear_unit(first, cw, ch);
    photo_lut_clear_unit(second, cw, ch);
    st->osd_painted = 0u;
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

    /* Expire same-shot JPEG PA dedup window on real tick boundary */
    if (st->jpeg_dedup_ttl > 0u) {
        uint32_t next_ttl = st->jpeg_dedup_ttl - 1u;
        st->jpeg_dedup_ttl = next_ttl;
        if (next_ttl == 0u) {
            photo_lut_reset_jpeg_dedup(st);
        }
    }

    /* Initial 8-slot scan, explicit rescan_req, or QSD2 VFS hot-reload */
    int did_rescan = 0;
    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (!st->scan_done || st->rescan_req != 0u || vfs_gen != st->last_vfs_gen) {
        photo_lut_scan_slots(st);
        did_rescan = 1;
    }

    uint32_t mode = st->mode;
    if (mode > Z52_PHOTO_LUT_MODE_MAX) {
        mode = Z52_PHOTO_LUT_MODE_OFF;
    }

    /* Detect external mode switch (e.g. z52_ctl.py lut-set) or rescan -> react immediately */
    if (mode != st->last_mode || did_rescan) {
        st->last_mode = mode;
        st->tick_div  = 0u;
        photo_lut_reset_jpeg_dedup(st);
    }

    const uint8_t *lut = photo_lut_get_table(st, mode);
    int active = z52_is_armed() && (lut != NULL);

    if (!active) {
        st->menu_paused = 0u;
        if (st->osd_painted) {
            photo_lut_clear_active_osd(st);
        }
        return;
    }

    /* Throttle steady-state redraw to ~10 Hz (renders immediately when tick_div == 0) */
    if (st->tick_div > 0u) {
        st->tick_div--;
        return;
    }
    st->tick_div = Z52_PHOTO_LUT_TICK_DIV - 1u;

    /* Dual-display probe: DISP1 (rear LCD) first, fallback to DISP0 (EVF) */
    lv_source_t src;
    uint32_t disp_id   = 1u;
    uint64_t disp_base = Z52_DISP_LCD_BASE;
    if (!probe_disp_nv12(Z52_DISP_LCD_BASE, &src)) {
        if (!probe_disp_nv12(Z52_DISP_EVF_BASE, &src)) {
            st->active_disp = 0xFFFFFFFFu;
            if (st->osd_painted) {
                photo_lut_clear_active_osd(st);
            }
            return;
        }
        disp_id   = 0u;
        disp_base = Z52_DISP_EVF_BASE;
    }

    /* If active display switched (LCD <-> EVF), wipe stale 0xD1 pixels on the old unit */
    if (st->osd_painted && st->active_disp != disp_id && st->active_disp <= 1u) {
        uint64_t old_base = (st->active_disp == 0u) ? Z52_DISP_EVF_BASE : Z52_DISP_LCD_BASE;
        uint32_t cw = (st->last_w >= 16u && st->last_w <= 1024u) ? (st->last_w & ~1u) : 1024u;
        uint32_t ch = (st->last_h >= 16u && st->last_h <= 768u)  ? (st->last_h & ~1u) : 682u;
        photo_lut_clear_unit(old_base, cw, ch);
        st->osd_painted = 0u;
    }
    st->active_disp = disp_id;

    uint32_t rw = (src.w <= 1024u) ? (src.w & ~1u) : 1024u;
    uint32_t max_h = (disp_id == 0u) ? 768u : 682u;
    uint32_t rh = (src.h <= max_h) ? (src.h & ~1u) : max_h;
    z52_osd_surface_t osd;
    if (!z52_osd_acquire_unit(disp_base, &osd, rw, rh)) {
        if (rh > 682u) {
            rh = 682u;
            if (!z52_osd_acquire_unit(disp_base, &osd, rw, rh)) {
                return;
            }
        } else {
            return;
        }
    }

    if (photo_lut_menu_is_open(&osd, rw, rh)) {
        st->menu_paused = 1u;
        /* Poll promptly while paused so menu exit redraws immediately */
        st->tick_div = 1u;
        if (st->osd_painted) {
            photo_lut_clear_osd(&osd, rw, rh);
            st->osd_painted = 0u;
        }
        return;
    }
    st->menu_paused = 0u;

    /* LiveView is actively running: any prior still capture is finished -> clear JPEG dedup */
    if (st->last_graded_y != 0ULL || st->last_graded_uv != 0ULL) {
        photo_lut_reset_jpeg_dedup(st);
    }

    /* Invalidate D-cache before reading DMA-written ISP LiveView NV12 planes */
    z52_dcache_inv_range((const void *)(uintptr_t)src.y_plane,  (uint64_t)src.ystride  * (uint64_t)rh);
    z52_dcache_inv_range((const void *)(uintptr_t)src.uv_plane, (uint64_t)src.uvstride * (uint64_t)(rh >> 1));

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

            /* Half-pair cleanup: clear stale 0xD1 adjacent to Nikon HUD pixels */
            if (!ok0) {
                if (a00 == Z52_PHOTO_LUT_ALPHA) arow0[x]      = 0u;
                if (a01 == Z52_PHOTO_LUT_ALPHA) arow0[x + 1u] = 0u;
            }
            if (!ok1) {
                if (a10 == Z52_PHOTO_LUT_ALPHA) arow1[x]      = 0u;
                if (a11 == Z52_PHOTO_LUT_ALPHA) arow1[x + 1u] = 0u;
            }
            if (!ok0 && !ok1) {
                continue;
            }

            uint8_t oy, ocb, ocr;
            z52_lut_trilinear_17(lut, yrow[x], uvrow[x], uvrow[x + 1u], &oy, &ocb, &ocr);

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

    /* Clean OSD color + alpha planes to PoC so DISP0/DISP1 DMA observes graded pixels */
    z52_osd_flush_rect(&osd, 0u, 0u, rw, rh);

    st->osd_painted = 1u;
    st->last_w      = rw;
    st->last_h      = rh;
    st->lv_frames++;
}

/* ---- Path B: Still JPEG Pre-Encode In-Place 3D LUT Bake ---- */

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
    const uint8_t *lut = photo_lut_get_table(st, mode);
    if (!lut) {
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
    uint64_t y_bus    = (uint64_t)mmio_rd32(mmio, JPEG_R_Y_ADDR) << 4;
    uint64_t uv_bus   = (uint64_t)mmio_rd32(mmio, JPEG_R_UV_ADDR) << 4;

    /* Strict geometry & DRAM bounds check (accepts Image Bank 0x08..0x09 and OS DRAM 0x0A..0x0A8) */
    if (w == 0u || w > JPEG_MAX_W || (w & 1u) != 0u ||
        h == 0u || h > JPEG_MAX_H || (h & 1u) != 0u ||
        stride < w || stride > JPEG_MAX_STRIDE || uvstride != stride) {
        st->jpeg_skips++;
        return;
    }

    uint64_t plane = (uint64_t)stride * (uint64_t)h;
    if (plane == 0ULL || plane > JPEG_MAX_PLANE) {
        st->jpeg_skips++;
        return;
    }

    uint64_t y_va  = bus_to_dram_any(y_bus, plane);
    uint64_t uv_va = bus_to_dram_any(uv_bus, plane);
    if (!y_va || !uv_va || (y_va + plane > uv_va && uv_va + plane > y_va)) {
        st->jpeg_skips++;
        return;
    }

    /* Deduplicate same-shot preflight + encode kicks while TTL > 0 and mode unchanged.
     * Consecutive shots reusing the same EXPEED 7 NV16 buffer ALWAYS bake once TTL expires,
     * LiveView ticks, LUT mode changes, or slots rescan. */
    if (st->jpeg_dedup_ttl > 0u &&
        st->jpeg_dedup_mode == mode &&
        y_va == st->last_graded_y &&
        uv_va == st->last_graded_uv) {
        st->jpeg_skips++;
        return;
    }

    /* Invalidate D-cache before CPU reads DMA-written ISP NV16 pixels */
    z52_dcache_inv_range((const void *)(uintptr_t)y_va, plane);
    z52_dcache_inv_range((const void *)(uintptr_t)uv_va, plane);

    /* In-place NV16 (4:2:2) Y + interleaved UV transform */
    for (uint32_t row = 0u; row < h; row++) {
        volatile uint8_t *yr  = (volatile uint8_t *)(uintptr_t)(y_va  + (uint64_t)row * stride);
        volatile uint8_t *uvr = (volatile uint8_t *)(uintptr_t)(uv_va + (uint64_t)row * uvstride);
        for (uint32_t x = 0u; x < w; x += 2u) {
            uint8_t y0 = yr[x];
            uint8_t y1 = yr[x + 1u];
            uint8_t cb = uvr[x];
            uint8_t cr = uvr[x + 1u];

            uint8_t oy0, cb0, cr0;
            uint8_t oy1, cb1, cr1;
            z52_lut_trilinear_17(lut, y0, cb, cr, &oy0, &cb0, &cr0);
            z52_lut_trilinear_17(lut, y1, cb, cr, &oy1, &cb1, &cr1);

            yr[x]       = oy0;
            yr[x + 1u]  = oy1;
            uvr[x]      = (uint8_t)(((uint32_t)cb0 + (uint32_t)cb1 + 1u) >> 1);
            uvr[x + 1u] = (uint8_t)(((uint32_t)cr0 + (uint32_t)cr1 + 1u) >> 1);
        }
    }

    /* Clean & invalidate D-cache so 0x15E20000/0x15E21000 JPEG DMA reads graded pixels
     * and no stale L1/L2 lines persist across subsequent ISP DMA writes. */
    z52_dcache_clean_inv_range((const void *)(uintptr_t)y_va, plane);
    z52_dcache_clean_inv_range((const void *)(uintptr_t)uv_va, plane);

    st->last_graded_y   = y_va;
    st->last_graded_uv  = uv_va;
    st->jpeg_dedup_mode = mode;
    st->jpeg_dedup_ttl  = Z52_PHOTO_LUT_DEDUP_TICKS;
    st->last_w          = w;
    st->last_h          = h;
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
    st->last_mode      = mode;
    st->tick_div       = 0u;  /* Refresh/clear preview immediately on next tick */
    photo_lut_reset_jpeg_dedup(st);
    photo_lut_dmb_ishst();

    if (mode != Z52_PHOTO_LUT_MODE_OFF) {
        z52_gate_arm_from_menu();
    }
    z52_persist2_set_field(Z52_PERSIST2_PHOTO_LUT_SHIFT, Z52_PERSIST2_PHOTO_LUT_MASK, mode);
    st->persist_saves++;
}

void z52_photo_lut_menu_on_open(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    photo_lut_scan_slots(st);
}

const char *z52_photo_lut_menu_option_label(uint32_t idx) {
    if (idx == 0u) {
        return "OFF";
    }
    if (idx > Z52_PHOTO_LUT_SLOTS) {
        return NULL;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    const char *p = (const char *)(uintptr_t)&st->slot_names[idx - 1u][0];
    return (p[0] != '\0') ? p : NULL;
}

const char *z52_photo_lut_menu_short_label(uint32_t idx) {
    if (idx == 0u) {
        return "OFF";
    }
    if (idx > Z52_PHOTO_LUT_SLOTS) {
        return NULL;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (!st->scan_done || st->rescan_req != 0u || z52_lut_vfs_generation() != st->last_vfs_gen) {
        photo_lut_scan_slots(st);
    }
    const char *p = (const char *)(uintptr_t)&st->slot_shorts[idx - 1u][0];
    return (p[0] != '\0') ? p : NULL;
}
