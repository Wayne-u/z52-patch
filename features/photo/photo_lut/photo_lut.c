#include "photo_lut.h"
#include "photo_lut_tables.h"
#include "z52_isp_mipu.h"
#include "z52_mem.h"
#include "z52_osd.h"

/* Pure-RO Layer-3 Photo 3D LUT feature module: ZERO writable .data/.bss globals.
 *
 * Architecture:
 *   - Path A (Photo LiveView Preview, 0% CPU):
 *       Delegates to Layer-2 EXPEED 7 ISP MIPU_LV hardware driver (runtime/z52_isp_mipu.c),
 *       which fits the active 17^3 .ZLUT once on slot change into M1 linear CMAT +
 *       3x65 post-gamma RGB65 + 32-sector CPXS HSL on LiveView-only MIPU_LV (0x15140000).
 *       NEVER touches lv->photo_lut_va (0% CPU pixel work) and NEVER affects Still Capture
 *       MIPU (0x15100000) or RAW/NEF.
 *   - Path B (Still Capture JPEG Bake, exact 17^3 3D LUT):
 *       Runs before EXPEED 7 HW JPEG encode (0x15E20000 / 0x15E21000) on full-range BT.601
 *       NV16 [Cb, Cr] planes mapped through Layer-2 Write-Back Cacheable MMU aliases
 *       (0x0C40..0x0CFF Image Bank / 0x0E00..0x0E3F System DRAM via runtime/z52_mem.h)
 *       with exact 4-vertex tetrahedral 17^3 interpolation (30-50x faster than uncached 0x08).
 */

/* Hardware JPEG encoder (engine15e2) MMIO register offsets */
#define JPEG_R_MODE        0x0000u
#define JPEG_R_Y_STRIDE    0x0410u
#define JPEG_R_UV_STRIDE   0x0414u
#define JPEG_R_WIDTH       0x0418u
#define JPEG_R_HEIGHT      0x041Cu
#define JPEG_R_Y_ADDR      0x0430u
#define JPEG_R_UV_ADDR     0x0434u

#define JPEG_MODE_ENCODE   0x31u /* Full-range BT.601 NV16 (4:2:2, interleaved [Cb, Cr]) */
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
    st->version           = Z52_PHOTO_LUT_VERSION;
    st->mode              = Z52_PHOTO_LUT_MODE_OFF;
    st->lv_frames         = 0u;
    st->jpeg_bakes        = 0u;
    st->last_w            = 0u;
    st->last_h            = 0u;
    st->menu_paused       = 0u;
    st->persist_loaded    = 0u;
    st->persist_saves     = 0u;
    st->osd_painted       = 0u;
    st->tick_div          = 0u;
    st->last_graded_y     = 0ULL;
    st->last_graded_uv    = 0ULL;
    st->jpeg_skips        = 0u;
    st->loaded_mask       = 0u;
    st->imported_mask     = 0u;
    st->scan_done         = 0u;
    st->rescan_req        = 0u;
    st->last_vfs_gen      = 0u;
    st->load_errors       = 0u;
    st->active_disp       = 0xFFFFFFFFu;
    st->last_mode         = Z52_PHOTO_LUT_MODE_OFF;
    st->jpeg_dedup_ttl    = 0u;
    st->jpeg_dedup_mode   = 0u;
    st->last_osd_astride  = 0u;
    st->osd_alpha_ring[0] = 0ULL;
    st->osd_alpha_ring[1] = 0ULL;
    st->osd_alpha_ring[2] = 0ULL;
    st->last_jpeg_w       = 0u;
    st->last_jpeg_h       = 0u;
    st->reserved[0]       = 0u;
    st->reserved[1]       = 0u;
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
        if (m > Z52_PHOTO_LUT_MODE_MAX) {
            m = Z52_PHOTO_LUT_MODE_OFF;
        }
        st->persist_loaded = 1u;
        st->mode           = m;
        st->tick_div       = 0u;
        photo_lut_dmb_ishst();
        if (m != Z52_PHOTO_LUT_MODE_OFF) {
            z52_gate_arm_from_menu();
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

/* ---- Path A: 0%-CPU EXPEED 7 ISP MIPU_LV LiveView Control ---- */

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

    /* Initial 8-slot scan (deferred while INERT & OFF to avoid pointless boot SD probes),
     * explicit rescan_req, or QSD2 VFS hot-reload */
    int did_rescan = 0;
    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (st->rescan_req != 0u || vfs_gen != st->last_vfs_gen ||
        (!st->scan_done && (z52_is_armed() || st->mode >= 1u))) {
        photo_lut_scan_slots(st);
        did_rescan = 1;
    }

    uint32_t mode = st->mode;
    if (mode > Z52_PHOTO_LUT_MODE_MAX) {
        mode = Z52_PHOTO_LUT_MODE_OFF;
    }

    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    /* 0%-CPU hardware architecture: NEVER engage CPU NV12 LiveView LUT path */
    lv->photo_lut_va = 0ULL;

    if (mode != st->last_mode || did_rescan) {
        st->last_mode = mode;
        st->tick_div  = 0u;
        lv->lut_gen++;
        photo_lut_reset_jpeg_dedup(st);
    }

    /* Gate EXPEED 7 ISP MIPU_LV hardware preview strictly to Photo mode (item 0x0003 == 0)
     * and active LiveView (disp_state <= 1). Still Capture uses separate MIPU (0x15100000)
     * and stays 100% stock for exact 17^3 3D LUT bake in Path B. */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    const uint8_t *lut  = photo_lut_get_table(st, mode);
    int active = z52_feature_enabled(Z52_FEAT_PHOTO_LUT) && (lut != NULL) &&
                 (shoot_mode == 0u) && (disp_state <= 1u);

    if (!active) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->menu_paused = 0u;
        st->osd_painted = 0u;
        return;
    }

    /* LiveView is actively running: any prior still capture is finished -> clear JPEG dedup */
    if (st->last_graded_y != 0ULL || st->last_graded_uv != 0ULL) {
        photo_lut_reset_jpeg_dedup(st);
    }

    /* Fit once per slot/gen change and publish to EXPEED 7 ISP MIPU_LV (0% CPU/frame) */
    z52_isp_mipu_set_zlut(lut, lv->lut_gen, Z52_MIPU_SHOOT_PHOTO_ONLY);
    z52_core_ram()->osd.active_mask |= Z52_OSD_OWNER_PHOTO_LUT;
    st->menu_paused = 0u;
    st->osd_painted = 1u;
    st->active_disp = 1u;
    st->lv_frames   = z52_isp_mipu_apply_count();
}

/* ---- Path B: Fast Cached Still JPEG Pre-Encode Exact 17^3 Tetrahedral 3D LUT Bake ---- */

/* Exact 4-vertex tetrahedral interpolation on 17^3 BT.601 full-range YCbCr LUT.
 * Hoists (cbi, cri, cbf, crf) once per NV16 2-pixel pair for ~2.5x fewer loads & multiplies
 * than 8-vertex trilinear while improving neutral-diagonal & chroma-gradient accuracy. */
static inline void photo_lut_tetra_17(
    const uint8_t *restrict cbcr_base,
    uint8_t y, uint32_t cbf, uint32_t crf,
    uint8_t *oy, uint8_t *ocb, uint8_t *ocr) {
    const uint32_t s_cr  = 3u;
    const uint32_t s_cb  = 17u * 3u;
    const uint32_t s_y   = 17u * 17u * 3u;
    const uint32_t s_111 = s_y + s_cb + s_cr;

    uint32_t yi = (uint32_t)y >> 4;
    uint32_t yf = (uint32_t)y & 15u;

    const uint8_t *p0 = cbcr_base + yi * s_y;
    const uint8_t *p1;
    const uint8_t *p2;
    const uint8_t *p3 = p0 + s_111;
    uint32_t w0, w1, w2, w3;

    if (yf >= cbf) {
        if (cbf >= crf) {
            /* yf >= cbf >= crf */
            p1 = p0 + s_y;
            p2 = p1 + s_cb;
            w0 = 16u - yf;
            w1 = yf - cbf;
            w2 = cbf - crf;
            w3 = crf;
        } else if (yf >= crf) {
            /* yf >= crf > cbf */
            p1 = p0 + s_y;
            p2 = p1 + s_cr;
            w0 = 16u - yf;
            w1 = yf - crf;
            w2 = crf - cbf;
            w3 = cbf;
        } else {
            /* crf > yf >= cbf */
            p1 = p0 + s_cr;
            p2 = p1 + s_y;
            w0 = 16u - crf;
            w1 = crf - yf;
            w2 = yf - cbf;
            w3 = cbf;
        }
    } else {
        if (yf >= crf) {
            /* cbf > yf >= crf */
            p1 = p0 + s_cb;
            p2 = p1 + s_y;
            w0 = 16u - cbf;
            w1 = cbf - yf;
            w2 = yf - crf;
            w3 = crf;
        } else if (cbf >= crf) {
            /* cbf >= crf > yf */
            p1 = p0 + s_cb;
            p2 = p1 + s_cr;
            w0 = 16u - cbf;
            w1 = cbf - crf;
            w2 = crf - yf;
            w3 = yf;
        } else {
            /* crf > cbf > yf */
            p1 = p0 + s_cr;
            p2 = p1 + s_cb;
            w0 = 16u - crf;
            w1 = crf - cbf;
            w2 = cbf - yf;
            w3 = yf;
        }
    }

    uint32_t ry  = (w0 * p0[0] + w1 * p1[0] + w2 * p2[0] + w3 * p3[0] + 8u) >> 4;
    uint32_t rcb = (w0 * p0[1] + w1 * p1[1] + w2 * p2[1] + w3 * p3[1] + 8u) >> 4;
    uint32_t rcr = (w0 * p0[2] + w1 * p1[2] + w2 * p2[2] + w3 * p3[2] + 8u) >> 4;

    *oy  = (uint8_t)ry;
    *ocb = (uint8_t)rcb;
    *ocr = (uint8_t)rcr;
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
    if (st->magic != Z52_PHOTO_LUT_MAGIC || !z52_feature_enabled(Z52_FEAT_PHOTO_LUT)) {
        return;
    }
    /* Strictly gate still JPEG LUT baking to Photo mode (item 0x0003 == 0) and non-Playback
     * (disp_state != 2 && disp_state != 3) so Video thumbnails/frame grabs and Playback
     * in-camera retouch JPEGs are never unexpectedly graded. */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (shoot_mode != 0u || disp_state == 2u || disp_state == 3u) {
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

    /* Strict geometry & DRAM bounds check (full-range BT.601 NV16 4:2:2) */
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

    /* Translate DMA bus addresses via Layer-2 MMU helper to canonical PA (for dedup/overlap)
     * and Write-Back Cacheable VA (0x0C40..0x0CFF Image Bank or 0x0E00..0x0E3F System DRAM). */
    uint64_t y_pa  = z52_mem_to_pa(y_bus, plane);
    uint64_t uv_pa = z52_mem_to_pa(uv_bus, plane);
    if (!y_pa || !uv_pa || (y_pa + plane > uv_pa && uv_pa + plane > y_pa)) {
        st->jpeg_skips++;
        return;
    }
    uint64_t y_va  = z52_mem_to_cacheable(y_pa, plane);
    uint64_t uv_va = z52_mem_to_cacheable(uv_pa, plane);
    if (!y_va || !uv_va) {
        st->jpeg_skips++;
        return;
    }

    /* Deduplicate same-shot preflight + encode kicks while TTL > 0 and mode unchanged. */
    if (st->jpeg_dedup_ttl > 0u &&
        st->jpeg_dedup_mode == mode &&
        y_pa == st->last_graded_y &&
        uv_pa == st->last_graded_uv) {
        st->jpeg_skips++;
        return;
    }

    uint8_t *restrict y_base  = (uint8_t *)(uintptr_t)y_va;
    uint8_t *restrict uv_base = (uint8_t *)(uintptr_t)uv_va;

    /* Invalidate D-cache on cacheable VA before CPU reads DMA-written ISP NV16 pixels */
    z52_mem_dcache_inv(y_base, plane);
    z52_mem_dcache_inv(uv_base, plane);

    /* Fast cached in-place NV16 (4:2:2, full-range BT.601 [Cb, Cr]) tetrahedral 3D LUT bake */
    for (uint32_t row = 0u; row < h; row++) {
        uint8_t *restrict yr  = y_base  + (uint64_t)row * stride;
        uint8_t *restrict uvr = uv_base + (uint64_t)row * uvstride;
        for (uint32_t x = 0u; x < w; x += 2u) {
            uint8_t  y0  = yr[x];
            uint8_t  y1  = yr[x + 1u];
            uint32_t cb  = uvr[x];
            uint32_t cr  = uvr[x + 1u];
            uint32_t cbi = cb >> 4;
            uint32_t cbf = cb & 15u;
            uint32_t cri = cr >> 4;
            uint32_t crf = cr & 15u;

            const uint8_t *cbcr_base = lut + (cbi * 17u + cri) * 3u;

            uint8_t oy0, cb0, cr0;
            uint8_t oy1, cb1, cr1;
            photo_lut_tetra_17(cbcr_base, y0, cbf, crf, &oy0, &cb0, &cr0);
            photo_lut_tetra_17(cbcr_base, y1, cbf, crf, &oy1, &cb1, &cr1);

            yr[x]       = oy0;
            yr[x + 1u]  = oy1;
            uvr[x]      = (uint8_t)(((uint32_t)cb0 + (uint32_t)cb1 + 1u) >> 1);
            uvr[x + 1u] = (uint8_t)(((uint32_t)cr0 + (uint32_t)cr1 + 1u) >> 1);
        }
    }

    /* Clean & invalidate D-cache so 0x15E20000/0x15E21000 JPEG DMA reads graded pixels
     * and no stale L1/L2 lines persist across subsequent ISP DMA writes. */
    z52_mem_dcache_clean_inv(y_base, plane);
    z52_mem_dcache_clean_inv(uv_base, plane);

    st->last_graded_y   = y_pa;
    st->last_graded_uv  = uv_pa;
    st->jpeg_dedup_mode = mode;
    st->jpeg_dedup_ttl  = Z52_PHOTO_LUT_DEDUP_TICKS;
    st->last_jpeg_w     = w;
    st->last_jpeg_h     = h;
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
    st->tick_div       = 0u;
    z52_core_ram()->lv.lut_gen++;
    z52_core_ram()->lv.photo_lut_va = 0ULL;

    if (mode == Z52_PHOTO_LUT_MODE_OFF) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->osd_painted = 0u;
    } else {
        z52_gate_arm_from_menu();
        const uint8_t *lut = photo_lut_get_table(st, mode);
        if (lut != NULL) {
            /* Pre-fit immediately while in menu so LiveView exit applies on frame 0 */
            z52_isp_mipu_set_zlut(lut, z52_core_ram()->lv.lut_gen, Z52_MIPU_SHOOT_PHOTO_ONLY);
        } else {
            z52_isp_mipu_clear();
        }
    }
    photo_lut_reset_jpeg_dedup(st);
    photo_lut_dmb_ishst();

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
