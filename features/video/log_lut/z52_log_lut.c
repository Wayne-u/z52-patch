#include "z52_log_lut.h"
#include "z52_log_lut_tables.h"
#include "z52_gate.h"
#include "z52_osd.h"
#include "z52_persist.h"

/*
 * Pure-RO module: ZERO writable .data/.bss globals.
 * All mutable state lives in z52_log_lut_state() (512 B Feature RAM slot)
 * and the fixed 256 KB DRAM LUT pool (runtime/z52_lut_io.h).
 */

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
    if (bus >= FW_IMG_DRAM_BASE && bus + len <= FW_IMG_DRAM_LIMIT) {
        return bus;
    }
    if (bus >= FW_DRAM_BASE && bus + len <= FW_DRAM_LIMIT) {
        return bus;
    }
    return 0ULL;
}

static void copy_cstr_to_vol(volatile char *dst, const char *src, uint32_t cap) {
    if (cap == 0u) {
        return;
    }
    uint32_t i = 0u;
    if (src) {
        while (src[i] != '\0' && i < cap - 1u) {
            dst[i] = src[i];
            i++;
        }
    }
    while (i < cap) {
        dst[i++] = '\0';
    }
}

static void log_lut_set_empty_slot(volatile z52_log_lut_state_t *st, uint32_t slot) {
    if (slot < Z52_LUT_VIDEO_SLOT_MIN || slot > Z52_LUT_VIDEO_SLOT_MAX) {
        return;
    }
    uint32_t idx = slot - 1u;
    uint32_t bit = 1u << idx;
    st->loaded_mask   &= ~bit;
    st->imported_mask &= ~bit;
    st->slot_crc[idx]  = 0u;
    st->slot_src[idx]  = Z52_LUT_SRC_NONE;

    char lbl[Z52_ZLUT_NAME_MAX];
    char shrt[Z52_ZLUT_SHORT_MAX];
    lbl[0] = (char)('0' + slot);
    lbl[1] = ':';
    lbl[2] = ' ';
    lbl[3] = 'E';
    lbl[4] = 'm';
    lbl[5] = 'p';
    lbl[6] = 't';
    lbl[7] = 'y';
    lbl[8] = '\0';

    shrt[0] = 'S';
    shrt[1] = (char)('0' + slot);
    shrt[2] = '\0';

    copy_cstr_to_vol(st->slot_names[idx], lbl, Z52_ZLUT_NAME_MAX);
    copy_cstr_to_vol(st->slot_shorts[idx], shrt, Z52_ZLUT_SHORT_MAX);
}

static void log_lut_init_if_needed(volatile z52_log_lut_state_t *st) {
    if (st->magic == Z52_LOG_LUT_MAGIC && st->version == Z52_LOG_LUT_VERSION) {
        return;
    }

    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_log_lut_state_t); i++) {
        raw[i] = 0u;
    }

    st->version     = Z52_LOG_LUT_VERSION;
    st->mode        = Z52_LOG_LUT_MODE_OFF;
    st->active_disp = 0xFFFFFFFFu;
    st->last_mode   = Z52_LOG_LUT_MODE_OFF;

    /* Slot 1: built-in Rec.709 (always available, never overwritten by SD) */
    st->loaded_mask = 1u;
    st->slot_src[0] = Z52_LUT_SRC_BUILTIN;
    st->slot_crc[0] = z52_lut_crc32(k_z52_log_lut_slot1_rec709, Z52_ZLUT_TABLE_BYTES);
    copy_cstr_to_vol(st->slot_names[0], "1: Rec.709", Z52_ZLUT_NAME_MAX);
    copy_cstr_to_vol(st->slot_shorts[0], "709", Z52_ZLUT_SHORT_MAX);

    /* Slots 2..8: empty until user imports Z52/LUTS/VIDEO/LUT02..08.ZLUT or QSD2 */
    for (uint32_t slot = Z52_LUT_VIDEO_SLOT_MIN; slot <= Z52_LUT_VIDEO_SLOT_MAX; slot++) {
        log_lut_set_empty_slot(st, slot);
    }

    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_LOG_LUT_MAGIC;
}

static void log_lut_sync_from_persist(volatile z52_log_lut_state_t *st) {
    if (st->persist_loaded != 0u) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist2_read_raw(&raw)) {
        uint32_t saved = ((uint32_t)raw >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK;
        if (saved > Z52_LOG_LUT_MODE_MAX) {
            saved = Z52_LOG_LUT_MODE_OFF;
        }
        st->persist_loaded = 1u;
        st->mode           = saved;
        __asm__ volatile("dmb ishst" ::: "memory");
        if (saved != Z52_LOG_LUT_MODE_OFF) {
            z52_gate_arm_from_menu();
        }
    }
}

static void log_lut_update_active_va(volatile z52_log_lut_state_t *st) {
    uint32_t mode = st->mode;
    if (mode == Z52_LOG_LUT_MODE_REC709) {
        st->sd_lut_va = (uint64_t)(uintptr_t)k_z52_log_lut_slot1_rec709;
    } else if (mode >= Z52_LUT_VIDEO_SLOT_MIN && mode <= Z52_LUT_VIDEO_SLOT_MAX &&
               (st->loaded_mask & (1u << (mode - 1u))) != 0u) {
        st->sd_lut_va = (uint64_t)(uintptr_t)z52_lut_video_slot_ptr(mode);
    } else {
        st->sd_lut_va = 0ULL;
    }
}

/* Scan user Slots 2..8 via shared runtime/z52_lut_io.h (QSD2 -> QSD1 -> A:\ -> B:\).
 * Corrupt/bad-CRC files increment load_errors without disturbing live slots. */
static void log_lut_scan_slots(volatile z52_log_lut_state_t *st) {
    uint32_t vfs_gen = z52_lut_vfs_generation();
    uint32_t retry_busy = 0u;

    st->rescan_req   = 0u;
    st->last_vfs_gen = vfs_gen;

    for (uint32_t slot = Z52_LUT_VIDEO_SLOT_MIN; slot <= Z52_LUT_VIDEO_SLOT_MAX; slot++) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        z52_lut_meta_t meta;
        int32_t rc = z52_lut_load_slot(Z52_LUT_KIND_VIDEO, slot, &meta);

        if (rc == Z52_LUT_OK) {
            char lbl[Z52_ZLUT_NAME_MAX];
            char shrt[Z52_ZLUT_SHORT_MAX];
            z52_lut_format_slot_label(
                slot,
                meta.has_name ? meta.name : NULL,
                meta.short_name,
                lbl,
                shrt
            );
            st->loaded_mask   |= bit;
            st->imported_mask |= bit;
            st->slot_crc[idx]  = meta.crc32;
            st->slot_src[idx]  = meta.source;
            copy_cstr_to_vol(st->slot_names[idx], lbl, Z52_ZLUT_NAME_MAX);
            copy_cstr_to_vol(st->slot_shorts[idx], shrt, Z52_ZLUT_SHORT_MAX);
        } else if (rc == Z52_LUT_ERR_NOT_FOUND) {
            log_lut_set_empty_slot(st, slot);
        } else if (rc == Z52_LUT_ERR_BUSY) {
            retry_busy = 1u;
        } else {
            st->load_errors++;
            /* Preserve already-loaded live slot; only ensure unloaded slot stays cleanly empty */
            if ((st->imported_mask & bit) == 0u) {
                log_lut_set_empty_slot(st, slot);
            }
        }
    }

    st->scan_done      = 1u;
    st->sd_probe_done  = 1u;
    st->sd_slot_loaded = (st->imported_mask != 0u) ? 1u : 0u;
    if (retry_busy) {
        st->rescan_req = 1u;
    }
    log_lut_update_active_va(st);
    __asm__ volatile("dmb ishst" ::: "memory");
}

/* Clear ONLY pixels owned by Video Log LUT (sentinel alpha 0xD2); never touches HUD (0xFF)
 * or other overlays (False Color 0xD0, Photo LUT 0xD1). Flushes D-cache if modified. */
static void log_lut_clear_osd(const z52_osd_surface_t *osd, uint32_t w, uint32_t h) {
    uint32_t dirty = 0u;
    for (uint32_t y = 0u; y < h; y++) {
        volatile uint8_t *arow = osd->alpha + (uint64_t)y * osd->astride;
        for (uint32_t x = 0u; x < w; x++) {
            if (arow[x] == Z52_LOG_LUT_ALPHA) {
                arow[x] = 0u;
                dirty = 1u;
            }
        }
    }
    if (dirty) {
        z52_osd_flush_rect(osd, 0u, 0u, w, h);
    }
}

static void log_lut_clear_unit_osd(uint64_t disp_base, uint32_t w, uint32_t h) {
    z52_osd_surface_t osd;
    if (z52_osd_acquire_unit(disp_base, &osd, w, h)) {
        log_lut_clear_osd(&osd, w, h);
    }
}

static void log_lut_clear_active_osd(volatile z52_log_lut_state_t *st) {
    if (!st->osd_painted) {
        return;
    }
    uint32_t cw = (st->last_w >= 16u && st->last_w <= 1280u) ? (st->last_w & ~1u) : 1024u;
    uint32_t ch = (st->last_h >= 16u && st->last_h <= 1024u) ? (st->last_h & ~1u) : 682u;
    uint64_t first  = (st->active_disp == 0u) ? Z52_DISP_EVF_BASE : Z52_DISP_LCD_BASE;
    uint64_t second = (st->active_disp == 0u) ? Z52_DISP_LCD_BASE : Z52_DISP_EVF_BASE;

    z52_osd_surface_t osd;
    if (z52_osd_acquire_unit(first, &osd, cw, ch) ||
        z52_osd_acquire_unit(second, &osd, cw, ch)) {
        log_lut_clear_osd(&osd, cw, ch);
    } else {
        /* Fallback safe dimensions if display unit resized (e.g. EVF <-> LCD) */
        uint64_t hit_base = 0ULL;
        if (z52_osd_acquire_unit(first, &osd, 64u, 64u)) {
            hit_base = first;
        } else if (z52_osd_acquire_unit(second, &osd, 64u, 64u)) {
            hit_base = second;
        }
        if (hit_base != 0ULL) {
            uint32_t max_w = osd.stride >> 1u;
            if (max_w > osd.astride) max_w = osd.astride;
            if (cw > max_w) cw = max_w & ~1u;
            if (ch > 682u)  ch = 682u;
            if (cw >= 16u && ch >= 16u && z52_osd_acquire_unit(hit_base, &osd, cw, ch)) {
                log_lut_clear_osd(&osd, cw, ch);
            }
        }
    }
    st->osd_painted = 0u;
    st->active_disp = 0xFFFFFFFFu;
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

/*
 * Gate Video Log monitoring LUT on actual LiveView + Log-capable video codec + N-Log tone mode,
 * while preventing double-grading when Nikon's built-in View Assist (va_mode / g14) or HLG HDR
 * is active. Supports force_preview == 1 (default 0) for QEMU/host testing.
 */
static int is_video_monitor_active(volatile z52_log_lut_state_t *st) {
    if (st->force_preview != 0u) {
        return 1;
    }

    /* 1. Require active LiveView (reject Playback 2/3 and Off/Init 7 per sub_402D9620) */
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (disp_state > 1u) {
        return 0;
    }

    /* 2. Reject HLG HDR and Nikon built-in View Assist (avoid double-grading) */
    uint32_t va_mode  = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_MODE_VA;
    uint8_t  hdr_flag = *(volatile const uint8_t  *)(uintptr_t)FW_DISP_VA_HDR_VA;
    uint8_t  g14_va   = *(volatile const uint8_t  *)(uintptr_t)Z52_VA_G14_ITEM_VA;
    if (hdr_flag != 0u || va_mode == 1u || g14_va == 1u) {
        return 0;
    }

    /* 3. Require Log-capable Video File Type (item 0x0f06) with N-Log tone mode (== 2) */
    uint32_t vft = *(volatile const uint32_t *)(uintptr_t)FW_VIDEO_FILE_TYPE_VA;
    uint64_t tone_va = 0ULL;
    switch (vft) {
    case 3u: tone_va = Z52_TONE_H265_MOV_VA; break; /* H.265 10-bit MOV (0x0f3e) */
    case 4u: tone_va = Z52_TONE_H265_MP4_VA; break; /* H.265 10-bit MP4 (0x0f3d) */
    case 5u: tone_va = Z52_TONE_RAW2_VA;     break; /* ProRes/RAW2      (0x0f4d) */
    case 6u: tone_va = Z52_TONE_NRAW_VA;     break; /* N-RAW 12-bit     (0x0f4c) */
    default:
        return 0; /* 8-bit H.264/H.265 (SDR only) or uninitialized */
    }

    uint32_t tone_mode = *(volatile const uint32_t *)(uintptr_t)tone_va;
    return (tone_mode == Z52_TONE_MODE_NLOG) ? 1 : 0;
}

static const uint8_t *resolve_active_lut(volatile z52_log_lut_state_t *st, uint32_t mode) {
    if (mode == Z52_LOG_LUT_MODE_REC709) {
        return k_z52_log_lut_slot1_rec709;
    }
    if (mode >= Z52_LUT_VIDEO_SLOT_MIN && mode <= Z52_LUT_VIDEO_SLOT_MAX) {
        if ((st->loaded_mask & (1u << (mode - 1u))) != 0u) {
            return z52_lut_video_slot_ptr(mode);
        }
    }
    return NULL; /* Empty slot -> clean pass-through (no tint, no Rec.709 fallback) */
}

void z52_log_lut_tick(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);

    int force_redraw = 0;

    /* Auto-scan on rescan_req, QSD2 VFS generation bump, or first armed/custom tick */
    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (st->rescan_req != 0u || vfs_gen != st->last_vfs_gen ||
        (st->scan_done == 0u && (z52_is_armed() || st->mode >= Z52_LUT_VIDEO_SLOT_MIN))) {
        log_lut_scan_slots(st);
        force_redraw = 1;
    }

    uint32_t mode = st->mode;
    if (mode > Z52_LOG_LUT_MODE_MAX) {
        mode = Z52_LOG_LUT_MODE_OFF;
        st->mode = mode;
    }
    if (mode != st->last_mode) {
        st->last_mode = mode;
        log_lut_update_active_va(st);
        force_redraw = 1;
    }

    const uint8_t *lut = resolve_active_lut(st, mode);
    int active = z52_is_armed() && (lut != NULL) && is_video_monitor_active(st);

    if (!active) {
        st->menu_paused = 0u;
        st->tick_div    = 0u;
        log_lut_clear_active_osd(st);
        return;
    }

    /* ~10 Hz steady-state throttle; bypass immediately on preset switch, rescan, or first paint */
    if (!force_redraw && st->osd_painted != 0u) {
        uint32_t cnt = st->tick_div + 1u;
        if (cnt < Z52_LOG_LUT_TICK_DIV) {
            st->tick_div = cnt;
            return;
        }
    }
    st->tick_div = 0u;

    /* Dual-display NV12 probe: try LCD (DISP1) first, then EVF (DISP0) */
    lv_source_t src;
    uint32_t disp_id   = 1u;
    uint64_t disp_base = Z52_DISP_LCD_BASE;
    if (!probe_disp_nv12(Z52_DISP_LCD_BASE, &src)) {
        if (!probe_disp_nv12(Z52_DISP_EVF_BASE, &src)) {
            st->menu_paused = 0u;
            log_lut_clear_active_osd(st);
            return;
        }
        disp_id   = 0u;
        disp_base = Z52_DISP_EVF_BASE;
    }

    /* If display switched between LCD and EVF, clear stale 0xD2 pixels on previous unit */
    if (st->osd_painted != 0u && st->active_disp != disp_id && st->active_disp <= 1u) {
        uint64_t old_base = (st->active_disp == 0u) ? Z52_DISP_EVF_BASE : Z52_DISP_LCD_BASE;
        uint32_t ow = (st->last_w >= 16u && st->last_w <= 1280u) ? (st->last_w & ~1u) : 1024u;
        uint32_t oh = (st->last_h >= 16u && st->last_h <= 1024u) ? (st->last_h & ~1u) : 682u;
        log_lut_clear_unit_osd(old_base, ow, oh);
        st->osd_painted = 0u;
    }

    /* Bound render area to matching Display Unit's OSD dimensions */
    uint32_t osd_cstride = mmio_rd32(disp_base, Z52_DISP_R_STRIDE) & 0xFFFFu;
    uint32_t osd_astride = mmio_rd32(disp_base, Z52_DISP_R_ASTRIDE) & 0xFFFFu;
    uint32_t max_w = osd_cstride >> 1u;
    if (max_w > osd_astride) {
        max_w = osd_astride;
    }
    uint32_t rw = (src.w < max_w) ? src.w : max_w;
    if (rw > 1280u) rw = 1280u;
    rw &= ~1u;
    uint32_t rh = (src.h <= 1024u) ? (src.h & ~1u) : 1024u;
    if (rw < 16u || rh < 16u) {
        return;
    }

    z52_osd_surface_t osd;
    if (!z52_osd_acquire_unit(disp_base, &osd, rw, rh)) {
        return;
    }

    if (log_lut_menu_is_open(&osd, rw, rh)) {
        st->menu_paused = 1u;
        if (st->osd_painted) {
            log_lut_clear_osd(&osd, rw, rh);
            st->osd_painted = 0u;
            st->active_disp = 0xFFFFFFFFu;
        }
        return;
    }
    st->menu_paused = 0u;

    /* Real Cortex-A53 D-cache coherency: invalidate DMA-written NV12 planes before CPU reads */
    z52_dcache_inv_range((const void *)(uintptr_t)src.y_plane,  (uint64_t)src.ystride  * (uint64_t)rh);
    z52_dcache_inv_range((const void *)(uintptr_t)src.uv_plane, (uint64_t)src.uvstride * (uint64_t)(rh >> 1));

    /* 2x2 downsampled trilinear 17^3 YCbCr->YCbCr preview onto matching YUVA422 OSD */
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
                /* Clean stale half-pair 0xD2 pixels adjacent to HUD edges (no 1px halo) */
                if (a00 == Z52_LOG_LUT_ALPHA) arow0[x]      = 0u;
                if (a01 == Z52_LOG_LUT_ALPHA) arow0[x + 1u] = 0u;
                if (a10 == Z52_LOG_LUT_ALPHA) arow1[x]      = 0u;
                if (a11 == Z52_LOG_LUT_ALPHA) arow1[x + 1u] = 0u;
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
                arow0[x]         = Z52_LOG_LUT_ALPHA;
                arow0[x + 1u]    = Z52_LOG_LUT_ALPHA;
            } else {
                if (a00 == Z52_LOG_LUT_ALPHA) arow0[x]      = 0u;
                if (a01 == Z52_LOG_LUT_ALPHA) arow0[x + 1u] = 0u;
            }
            if (ok1) {
                crow1[coff]      = oy;
                crow1[coff + 1u] = oy;
                crow1[coff + 2u] = ocb;
                crow1[coff + 3u] = ocr;
                arow1[x]         = Z52_LOG_LUT_ALPHA;
                arow1[x + 1u]    = Z52_LOG_LUT_ALPHA;
            } else {
                if (a10 == Z52_LOG_LUT_ALPHA) arow1[x]      = 0u;
                if (a11 == Z52_LOG_LUT_ALPHA) arow1[x + 1u] = 0u;
            }
        }
    }

    /* Clean OSD color & alpha planes to PoC so DISP0/DISP1 DMA observes writes */
    z52_osd_flush_rect(&osd, 0u, 0u, rw, rh);

    st->last_w      = rw;
    st->last_h      = rh;
    st->active_disp = disp_id;
    st->osd_painted = 1u;
    st->lv_frames++;
}

/* ---- Native Video Recording Menu dynamic callbacks (MenuItemSpec) ---- */

uint32_t z52_log_lut_menu_get(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    uint32_t m = st->mode;
    return (m <= Z52_LOG_LUT_MODE_MAX) ? m : Z52_LOG_LUT_MODE_OFF;
}

void z52_log_lut_menu_pick(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (idx > Z52_LOG_LUT_MODE_MAX) {
        idx = Z52_LOG_LUT_MODE_OFF;
    }
    st->persist_loaded = 1u;
    st->mode           = idx;
    st->tick_div       = Z52_LOG_LUT_TICK_DIV;
    log_lut_update_active_va(st);
    __asm__ volatile("dmb ishst" ::: "memory");

    if (idx != Z52_LOG_LUT_MODE_OFF) {
        z52_gate_arm_from_menu();
    } else {
        log_lut_clear_active_osd(st);
    }

    /* Persist active slot 0..8 in SNOR Word 2 (item 0x0F20) */
    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, idx);
    st->persist_saves++;
}

void z52_log_lut_menu_open(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    log_lut_scan_slots(st);
}

const char *z52_log_lut_menu_option_label(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (idx == 0u) {
        return "OFF";
    }
    if (idx >= 1u && idx <= Z52_LOG_LUT_SLOT_COUNT) {
        return (const char *)(uintptr_t)&st->slot_names[idx - 1u][0];
    }
    return "OFF";
}

const char *z52_log_lut_menu_short_label(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    if (st->scan_done == 0u && idx >= Z52_LUT_VIDEO_SLOT_MIN && idx <= Z52_LUT_VIDEO_SLOT_MAX) {
        log_lut_scan_slots(st);
    }
    if (idx == 0u) {
        return "OFF";
    }
    if (idx >= 1u && idx <= Z52_LOG_LUT_SLOT_COUNT) {
        return (const char *)(uintptr_t)&st->slot_shorts[idx - 1u][0];
    }
    return "OFF";
}
