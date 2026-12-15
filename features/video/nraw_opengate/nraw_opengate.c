#include "nraw_opengate.h"
#include "z52_menu_kit.h"
#include "z52_nraw_vft_fsfr_gen.h"

typedef uint64_t (*nctg_fn_t)(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

static uint32_t quality_to_tenc_factor(uint32_t q) {
    switch (q) {
        case Z52_NRAW_QUAL_BASIC_10: return 10u;
        case Z52_NRAW_QUAL_LOW_08:   return 8u;
        case Z52_NRAW_QUAL_FINE_20:  return 20u;
        default:                     return 15u;
    }
}

static void format_to_dims(uint32_t fmt, uint32_t *w, uint32_t *h) {
    switch (fmt) {
        case Z52_NRAW_FMT_4K_3_2_OG: *w = 4032u; *h = 2688u; break;
        case Z52_NRAW_FMT_6K_16_9:   *w = 6048u; *h = 3402u; break;
        case Z52_NRAW_FMT_6K_3_2_OG: *w = 6048u; *h = 4032u; break;
        default:                     *w = 4032u; *h = 2268u; break;
    }
}

static void format_to_coded_dims(uint32_t fmt, uint16_t *w, uint16_t *h) {
    switch (fmt) {
        case Z52_NRAW_FMT_4K_3_2_OG: *w = 4040u; *h = 2692u; break;
        case Z52_NRAW_FMT_6K_16_9:   *w = 6060u; *h = 3410u; break;
        case Z52_NRAW_FMT_6K_3_2_OG: *w = 6060u; *h = 4040u; break;
        default:                     *w = 4040u; *h = 2276u; break;
    }
}

/* Estimate 24p (23.976 fps) bitrate in Mbps & MB/s including ~6% container/audio overhead. */
static void update_bitrate_estimate(volatile z52_nraw_opengate_state_t *st, uint32_t w, uint32_t h, uint32_t factor) {
    /* bits/s = w * h * 24 * (factor / 10) * 1.06 */
    uint64_t raw_bps = ((uint64_t)w * (uint64_t)h * 24ULL * (uint64_t)factor * 106ULL) / 1000ULL;
    uint32_t mbps = (uint32_t)((raw_bps + 500000ULL) / 1000000ULL);
    uint32_t mb_s = (uint32_t)((mbps + 4u) / 8u);
    st->active_w     = w;
    st->active_h     = h;
    st->est_mbps     = mbps;
    st->est_mb_per_s = mb_s;
    st->v60_safe     = (mb_s <= 60u) ? 1u : 0u;
}

static void nraw_og_init_if_needed(volatile z52_nraw_opengate_state_t *st) {
    if (st->magic == Z52_NRAW_OG_MAGIC) {
        return;
    }
    st->version             = Z52_NRAW_OG_VERSION;
    st->quality_mode        = Z52_NRAW_QUAL_NORMAL_15;
    st->format_mode         = Z52_NRAW_FMT_4K_16_9;
    st->applied_tenc_factor = 15u;
    st->applied_format      = Z52_NRAW_FMT_4K_16_9;
    st->force_apply         = 0u;
    st->backup_ready        = 0u;
    st->apply_count         = 0u;
    st->restore_count       = 0u;
    st->persist_loaded      = 0u;
    st->hook_hits           = 0u;
    st->stock_tenc0_idx7    = 15u;
    st->stock_tenc1_idx7    = 15u;
    st->nctg_swapped        = 0u;
    st->stock_nctg_width_fn  = 0ULL;
    st->stock_nctg_height_fn = 0ULL;
    st->stock_nctg_proxy_fn  = 0ULL;
    st->stock_nctg_crop_fn   = 0ULL;
    st->cached_nraw_tone     = 0u;
    st->vft_entry_cnt        = 0u;
    st->fsfr_entry_cnt       = 0u;
    st->saved_rate_row_ptr    = 0ULL;
    st->saved_active_geom_ptr = 0ULL;
    st->saved_coded_geom_ptr  = 0ULL;
    for (uint32_t i = 0u; i < 4u; i++) {
        st->_reserved[i] = 0ULL;
    }
    update_bitrate_estimate(st, 4032u, 2268u, 15u);
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_NRAW_OG_MAGIC;
}

static void nraw_og_sync_from_persist(volatile z52_nraw_opengate_state_t *st) {
    if (st->persist_loaded) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist_read_raw(&raw)) {
        uint32_t q = ((uint32_t)raw >> Z52_PERSIST_NRAW_TIER_SHIFT) & Z52_PERSIST_NRAW_TIER_MASK;
        uint32_t f = ((uint32_t)raw >> Z52_PERSIST_OPENGATE_SHIFT) & Z52_PERSIST_OPENGATE_MASK;
        st->persist_loaded = 1u;
        st->quality_mode   = q;
        st->format_mode    = f;
        __asm__ volatile("dmb ishst" ::: "memory");
        if (q != Z52_NRAW_QUAL_NORMAL_15 || f != Z52_NRAW_FMT_4K_16_9) {
            z52_gate_arm_from_menu();
        }
    }
}

/* ---- Runtime NCTG metadata wrappers (swapped via .data pointers when armed) ---- */
/*
 * Disassembly-verified ABI of Nikon Z5 II C1.20 NCTG callbacks:
 *   a0 = input metadata context (a0 + 0x20 = uint32_t file_class; 6 == N-RAW)
 *   a1 = output NCTG record buffer:
 *        0x406DB514 (0x0A02987CB0) -> uint16_t width  at [a1 + 0xA4]
 *        0x406DB594 (0x0A02987CF0) -> uint16_t height at [a1 + 0xA6]
 *        0x406DB9D4 (0x0A02988070) -> uint16_t proxy  at [a1 + 0x102] (w), [a1 + 0x104] (h)
 *        0x406DC2AC (0x0A02988670) -> uint16_t crop[7] at [a1 + 0x336..0x344]
 */
static int nctg_should_patch(
    uint64_t a0, uint64_t a1, uint64_t out_need,
    volatile const z52_nraw_opengate_state_t *st) {
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return 0;
    }
    if (a1 < FW_DRAM_BASE || a1 >= FW_DRAM_LIMIT - out_need) {
        return 0;
    }
    if (st->force_apply != 0u) {
        return 1;
    }
    if (a0 >= FW_DRAM_BASE && a0 < FW_DRAM_LIMIT - 0x40ULL) {
        uint32_t file_class = *(volatile const uint32_t *)(uintptr_t)(a0 + 0x20ULL);
        return (file_class == Z52_VIDEO_FILE_TYPE_NRAW) ? 1 : 0;
    }
    return (*(volatile const uint32_t *)(uintptr_t)FW_VIDEO_FILE_TYPE_VA == Z52_VIDEO_FILE_TYPE_NRAW) ? 1 : 0;
}

static uint64_t z52_og_nctg_width_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_width_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x100ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(st->applied_format, &target_w, &target_h);
        volatile uint16_t *wp = (volatile uint16_t *)(uintptr_t)(a1 + 0xA4ULL);
        uint16_t cur = *wp;
        if (cur == 4032u || cur == 6048u) {
            *wp = (uint16_t)target_w;
            st->hook_hits++;
        }
    }
    return r;
}

static uint64_t z52_og_nctg_height_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_height_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x100ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(st->applied_format, &target_w, &target_h);
        volatile uint16_t *hp = (volatile uint16_t *)(uintptr_t)(a1 + 0xA6ULL);
        uint16_t cur_h = *hp;
        if (cur_h == 2268u || cur_h == 3402u) {
            *hp = (uint16_t)target_h;
            /* Also keep NCTG width at [a1 + 0xA4] consistent for 6K modes */
            volatile uint16_t *wp = (volatile uint16_t *)(uintptr_t)(a1 + 0xA4ULL);
            uint16_t cur_w = *wp;
            if (cur_w == 4032u || cur_w == 6048u) {
                *wp = (uint16_t)target_w;
            }
            st->hook_hits++;
        }
    }
    return r;
}

static uint64_t z52_og_nctg_proxy_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_proxy_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x200ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(st->applied_format, &target_w, &target_h);
        volatile uint16_t *wp = (volatile uint16_t *)(uintptr_t)(a1 + 0x102ULL);
        volatile uint16_t *hp = (volatile uint16_t *)(uintptr_t)(a1 + 0x104ULL);
        uint16_t cur_w = *wp;
        uint16_t cur_h = *hp;
        if ((cur_w == 4032u && cur_h == 2268u) || (cur_w == 6048u && cur_h == 3402u)) {
            *wp = (uint16_t)target_w;
            *hp = (uint16_t)target_h;
            st->hook_hits++;
        }
    }
    return r;
}

static uint64_t z52_og_nctg_crop_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_crop_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x400ULL, st) &&
        (st->applied_format == Z52_NRAW_FMT_4K_3_2_OG || st->applied_format == Z52_NRAW_FMT_6K_3_2_OG)) {
        volatile uint16_t *crop = (volatile uint16_t *)(uintptr_t)(a1 + 0x336ULL);
        crop[0] = 11u;
        crop[1] = 6064u;
        crop[2] = 4040u;
        crop[3] = 6064u;
        crop[4] = 4040u;
        crop[5] = 0u;
        crop[6] = 0u;
        st->hook_hits++;
    }
    return r;
}

/* ---- Backup / Apply / Restore helpers ---- */

static void nraw_og_backup_stock(volatile z52_nraw_opengate_state_t *st) {
    if (st->backup_ready) {
        return;
    }
    volatile uint32_t *t0 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL0_VA;
    volatile uint32_t *t1 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL1_VA;
    st->stock_tenc0_idx7 = t0[Z52_TENC_NORMAL_IDX];
    st->stock_tenc1_idx7 = t1[Z52_TENC_NORMAL_IDX];

    st->stock_nctg_width_fn  = *(volatile uint64_t *)(uintptr_t)Z52_NCTG_WIDTH_PTR_VA;
    st->stock_nctg_height_fn = *(volatile uint64_t *)(uintptr_t)Z52_NCTG_HEIGHT_PTR_VA;
    st->stock_nctg_proxy_fn  = *(volatile uint64_t *)(uintptr_t)Z52_NCTG_PROXY_PTR_VA;
    st->stock_nctg_crop_fn   = *(volatile uint64_t *)(uintptr_t)Z52_NCTG_CROP_PTR_VA;

    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        st->stock_mode_dims[i * 2u + 0u] = dims[i * 4u + 2u]; /* height */
        st->stock_mode_dims[i * 2u + 1u] = dims[i * 4u + 3u]; /* width  */
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->backup_ready = 1u;
}

static void write_tenc_factor(uint32_t factor0, uint32_t factor1) {
    volatile uint32_t *t0 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL0_VA;
    volatile uint32_t *t1 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL1_VA;
    t0[Z52_TENC_NORMAL_IDX] = factor0;
    t1[Z52_TENC_NORMAL_IDX] = factor1;
}

static void write_fx_mode_dims(uint16_t w, uint16_t h) {
    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        dims[i * 4u + 2u] = h;
        dims[i * 4u + 3u] = w;
    }
}

static void restore_fx_mode_dims(volatile const z52_nraw_opengate_state_t *st) {
    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        dims[i * 4u + 2u] = st->stock_mode_dims[i * 2u + 0u];
        dims[i * 4u + 3u] = st->stock_mode_dims[i * 2u + 1u];
    }
}

static void set_nctg_hooks(volatile z52_nraw_opengate_state_t *st, uint32_t enable) {
    if (enable && !st->nctg_swapped) {
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_WIDTH_PTR_VA  = (uint64_t)(uintptr_t)&z52_og_nctg_width_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_HEIGHT_PTR_VA = (uint64_t)(uintptr_t)&z52_og_nctg_height_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_PROXY_PTR_VA  = (uint64_t)(uintptr_t)&z52_og_nctg_proxy_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_CROP_PTR_VA   = (uint64_t)(uintptr_t)&z52_og_nctg_crop_wrap;
        st->nctg_swapped = 1u;
    } else if (!enable && st->nctg_swapped) {
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_WIDTH_PTR_VA  = st->stock_nctg_width_fn;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_HEIGHT_PTR_VA = st->stock_nctg_height_fn;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_PROXY_PTR_VA  = st->stock_nctg_proxy_fn;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_CROP_PTR_VA   = st->stock_nctg_crop_fn;
        st->nctg_swapped = 0u;
    }
}

void z52_nraw_opengate_tick(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);

    uint32_t want_qual = Z52_NRAW_QUAL_NORMAL_15;
    uint32_t want_fmt  = Z52_NRAW_FMT_4K_16_9;

    if (z52_feature_enabled(Z52_FEAT_NRAW_TIERS)) {
        uint32_t q = st->quality_mode;
        if (q <= Z52_NRAW_QUAL_FINE_20) {
            want_qual = q;
        }
    }
    if (z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) {
        uint32_t f = st->format_mode;
        if (f <= Z52_NRAW_FMT_6K_3_2_OG) {
            want_fmt = f;
        }
    }

    /* Gate ALL N-RAW runtime mutations (TENC, FX mode dims, NCTG hooks) on N-RAW file type (6)
     * unless force_apply is set so H.265/H.264/ProRes are never affected. */
    uint32_t vft = *(volatile const uint32_t *)(uintptr_t)FW_VIDEO_FILE_TYPE_VA;
    uint32_t nraw_active = (vft == Z52_VIDEO_FILE_TYPE_NRAW || st->force_apply != 0u) ? 1u : 0u;

    uint32_t target_factor = 15u;
    uint32_t target_fmt    = Z52_NRAW_FMT_4K_16_9;
    if (nraw_active) {
        if (want_qual != Z52_NRAW_QUAL_NORMAL_15) {
            target_factor = quality_to_tenc_factor(want_qual);
        }
        target_fmt = want_fmt;
    }

    uint32_t est_w = 4032u, est_h = 2268u;
    format_to_dims(want_fmt, &est_w, &est_h);
    update_bitrate_estimate(st, est_w, est_h, quality_to_tenc_factor(want_qual));

    if (target_factor != st->applied_tenc_factor || target_fmt != st->applied_format) {
        nraw_og_backup_stock(st);

        if (target_factor == 15u && target_fmt == Z52_NRAW_FMT_4K_16_9) {
            write_tenc_factor(st->stock_tenc0_idx7, st->stock_tenc1_idx7);
            restore_fx_mode_dims(st);
            set_nctg_hooks(st, 0u);
            st->restore_count++;
        } else {
            if (target_factor == 15u) {
                write_tenc_factor(st->stock_tenc0_idx7, st->stock_tenc1_idx7);
            } else {
                write_tenc_factor(target_factor, target_factor);
            }
            if (target_fmt == Z52_NRAW_FMT_4K_16_9) {
                restore_fx_mode_dims(st);
                set_nctg_hooks(st, 0u);
            } else {
                uint32_t apply_w = 4032u, apply_h = 2268u;
                format_to_dims(target_fmt, &apply_w, &apply_h);
                write_fx_mode_dims((uint16_t)apply_w, (uint16_t)apply_h);
                set_nctg_hooks(st, 1u);
            }
            st->apply_count++;
        }

        __asm__ volatile("dmb ishst" ::: "memory");
        st->applied_tenc_factor = target_factor;
        st->applied_format      = target_fmt;
    }
}

/* ---- Native Video Menu callbacks ---- */

uint32_t z52_nraw_quality_menu_get(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    return (st->quality_mode <= Z52_NRAW_QUAL_FINE_20) ? st->quality_mode : 0u;
}

void z52_nraw_quality_menu_pick(uint32_t mode) {
    if (mode > Z52_NRAW_QUAL_FINE_20) {
        return;
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    st->quality_mode = mode;
    if (mode != Z52_NRAW_QUAL_NORMAL_15) {
        z52_gate_arm_from_menu();
    }
    z52_persist_set_field(Z52_PERSIST_NRAW_TIER_SHIFT, Z52_PERSIST_NRAW_TIER_MASK, mode);
    z52_nraw_opengate_tick();
}

uint32_t z52_nraw_format_menu_get(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    return (st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG) ? st->format_mode : 0u;
}

void z52_nraw_format_menu_pick(uint32_t mode) {
    if (mode > Z52_NRAW_FMT_6K_3_2_OG) {
        return;
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    st->format_mode = mode;
    if (mode != Z52_NRAW_FMT_4K_16_9) {
        z52_gate_arm_from_menu();
    }
    z52_persist_set_field(Z52_PERSIST_OPENGATE_SHIFT, Z52_PERSIST_OPENGATE_MASK, mode);
    z52_nraw_opengate_tick();
}

/* ---- Native Video file type (0x111) & Frame size/frame rate (0x113) integration ---- */

static uint32_t nraw_is_3_2(void) {
    uint32_t f = z52_nraw_format_menu_get();
    return (f == Z52_NRAW_FMT_4K_3_2_OG || f == Z52_NRAW_FMT_6K_3_2_OG) ? 1u : 0u;
}

static uint32_t nraw_is_6k(void) {
    uint32_t f = z52_nraw_format_menu_get();
    return (f == Z52_NRAW_FMT_6K_16_9 || f == Z52_NRAW_FMT_6K_3_2_OG) ? 1u : 0u;
}

static void store_nraw_label(const char *txt, uint32_t slot) {
    z52_menu_set_label(txt, slot);
}

/* Nikon's official 3-step sequence (from fw_vft_refresh @ 0x40577e14) to convert
 * any static text widget (mode=2) into a dynamic text slot widget (mode=3). */
static void bind_dyn_text_widget(void *w, uint32_t slot) {
    if (!w) {
        return;
    }
    fw_widget_clear_text(w);
    fw_widget_init_dyn_text(w);
    fw_widget_set_text_mode(w, 3u, slot);
}

static void show_and_enable_item(void *window, uint32_t item_id, uint32_t hide) {
    int32_t ridx = fw_row_index(window, item_id);
    if (ridx >= 0) {
        fw_hide_row(window, (uint32_t)ridx, hide);
    }
    if (!hide) {
        void *rw = fw_widget_find(item_id, (uint8_t *)window + 0x18);
        if (rw) {
            fw_row_enable(rw, 0u);
        }
    }
}

uint64_t z52_vft_entry(void *window) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    st->vft_entry_cnt++;

    /* Keep 0x2FE1 tone mode prop (0x04000F4D) synced with N-RAW tone mode (0x04000F4C) */
    uint32_t tone = fw_prop_get(FW_PROP_NRAW_TONE_MODE);
    st->cached_nraw_tone = tone;
    fw_prop_set(FW_PROP_NRAW_TONE_MODE + 1u, tone);

    store_nraw_label("N-RAW 12-bit 3:2 (NEV)", Z52_SLOT_VFT_NRAW_3_2);

    uint64_t ret = fw_vft_entry(window);

    /* Unhide & enable row 1 (0x2FE1 -> "N-RAW 12-bit 3:2 (NEV)") and invalidate row_w text cache */
    show_and_enable_item(window, 0x2FE1u, 0u);
    void *rw_32 = fw_widget_find(0x2FE1u, (uint8_t *)window + 0x18);
    if (rw_32) {
        fw_text_bind(rw_32, Z52_SLOT_VFT_NRAW_3_2);
    }

    if (fw_prop_get(FW_PROP_VIDEO_FILE_TYPE) == Z52_VIDEO_FILE_TYPE_NRAW && nraw_is_3_2()) {
        fw_set_mark(window, 0x2FE0u, 0u);
        if (fw_entry_guard() != 1u) {
            fw_set_cursor(window, 0x2FE1u);
        }
        fw_set_mark(window, 0x2FE1u, 1u);
    }
    return ret;
}

uint64_t z52_vft_refresh(void *window) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);

    /* Bidirectional sync if user toggled Tone mode (0x112) from either 0x2FE0 or 0x2FE1 */
    uint32_t t0 = fw_prop_get(FW_PROP_NRAW_TONE_MODE);
    uint32_t t1 = fw_prop_get(FW_PROP_NRAW_TONE_MODE + 1u);
    if (t1 != st->cached_nraw_tone) {
        fw_prop_set(FW_PROP_NRAW_TONE_MODE, t1);
        st->cached_nraw_tone = t1;
    } else if (t0 != st->cached_nraw_tone) {
        fw_prop_set(FW_PROP_NRAW_TONE_MODE + 1u, t0);
        st->cached_nraw_tone = t0;
    }
    store_nraw_label("N-RAW 12-bit 3:2 (NEV)", Z52_SLOT_VFT_NRAW_3_2);
    return fw_vft_refresh(window);
}

void z52_vft_pick_nraw_16_9(void *nav) {
    uint32_t next_fmt = nraw_is_6k() ? Z52_NRAW_FMT_6K_16_9 : Z52_NRAW_FMT_4K_16_9;
    z52_nraw_format_menu_pick(next_fmt);
    fw_vft_ok(nav);
}

void z52_vft_pick_nraw_3_2(void *nav) {
    uint32_t next_fmt = nraw_is_6k() ? Z52_NRAW_FMT_6K_3_2_OG : Z52_NRAW_FMT_4K_3_2_OG;
    z52_nraw_format_menu_pick(next_fmt);
    if (!nav) {
        return;
    }
    /* Redirect stock fw_vft_ok row lookup to row 0 (0x2FE0 -> vft=6 N-RAW) so the
     * full stock N-RAW pipeline reconfiguration runs cleanly for 3:2 OpenGate too. */
    struct z52_nav *n = (struct z52_nav *)nav;
    if (!n->window) {
        return;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    uint16_t saved_cur = *(volatile uint16_t *)(uintptr_t)(w + 0x32u);
    uint16_t saved_top = *(volatile uint16_t *)(uintptr_t)(w + 0x58u);
    *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = 0u;
    *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = 0u;
    fw_vft_ok(nav);
    *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = saved_cur;
    *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = saved_top;
}

static const char *const k_fsfr_labels_16_9[6] = {
    "[FX] 6048x3402;  30p",
    "[FX] 6048x3402;  25p",
    "[FX] 6048x3402;  24p",
    "[FX] 4032x2268;  30p",
    "[FX] 4032x2268;  25p",
    "[FX] 4032x2268;  24p",
};

static const char *const k_fsfr_labels_3_2[6] = {
    "[FX] 6048x4032;  30p",
    "[FX] 6048x4032;  25p",
    "[FX] 6048x4032;  24p",
    "[FX] 4032x2688;  30p",
    "[FX] 4032x2688;  25p",
    "[FX] 4032x2688;  24p",
};

uint64_t z52_fsfr_entry(void *window) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    st->fsfr_entry_cnt++;

    uint32_t vft = fw_prop_get(FW_PROP_VIDEO_FILE_TYPE);
    uint32_t is_32 = nraw_is_3_2();
    uint32_t is_6k = nraw_is_6k();

    if (vft == Z52_VIDEO_FILE_TYPE_NRAW) {
        const char *const *lbls = is_32 ? k_fsfr_labels_3_2 : k_fsfr_labels_16_9;
        for (uint32_t i = 0u; i < 6u; i++) {
            store_nraw_label(lbls[i], Z52_SLOT_FSFR_BASE + i);
        }
        if (is_32) {
            store_nraw_label("N-RAW 12-bit 3:2 (NEV)", Z52_SLOT_VFT_NRAW_3_2);
        }
    }

    uint64_t ret = fw_fsfr_entry(window);
    if (vft != Z52_VIDEO_FILE_TYPE_NRAW) {
        return ret;
    }

    /* Expose FX 6K (0x305E..0x3060) & FX 4K (0x3063..0x3065) N-RAW rows and invalidate row_w text cache.
     * The main label lives on row_w itself (mode=3 from r[4]|0x200); calling fw_text_bind(row_w, slot)
     * triggers 0x40331034 -> 0x40329078 cache flush & dirty=1 so fresh 3:2/16:9 strings paint immediately. */
    static const uint32_t k_fsfr_items[6] = {
        0x305Eu, 0x305Fu, 0x3060u, 0x3063u, 0x3064u, 0x3065u,
    };
    for (uint32_t i = 0u; i < 6u; i++) {
        show_and_enable_item(window, k_fsfr_items[i], 0u);
        void *rw = fw_widget_find(k_fsfr_items[i], (uint8_t *)window + 0x18);
        if (rw) {
            fw_text_bind(rw, Z52_SLOT_FSFR_BASE + i);
        }
    }

    if (is_32) {
        /* Update top subtitle to "N-RAW 12-bit 3:2 (NEV)" & hide DX 4K */
        bind_dyn_text_widget(
            fw_widget_find(FW_MENU_SUBTITLE_WIDGET, (uint8_t *)window + 0x18),
            Z52_SLOT_VFT_NRAW_3_2
        );
        show_and_enable_item(window, 0x306Au, 1u);
        show_and_enable_item(window, 0x306Bu, 1u);
        show_and_enable_item(window, 0x306Cu, 1u);
    }

    /* Synchronize active cursor & checkmark for 6K modes (or DX fallback in 3:2) */
    uint64_t w = (uint64_t)(uintptr_t)window;
    uint32_t cur_row = (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x32u) +
                       (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x58u);
    uint32_t fps_idx = 0u;
    if (cur_row >= 87u && cur_row <= 89u) {
        fps_idx = cur_row - 87u;
    } else if (cur_row >= 99u && cur_row <= 101u) {
        fps_idx = cur_row - 99u;
    }
    if (is_6k) {
        fw_set_mark(window, 0x3063u + fps_idx, 0u);
        if (fw_entry_guard() != 1u) {
            fw_set_cursor(window, 0x305Eu + fps_idx);
        }
        fw_set_mark(window, 0x305Eu + fps_idx, 1u);
    } else if (is_32 && cur_row >= 99u) {
        if (fw_entry_guard() != 1u) {
            fw_set_cursor(window, 0x3063u + fps_idx);
        }
        fw_set_mark(window, 0x3063u + fps_idx, 1u);
    }
    return ret;
}

void z52_fsfr_pick_nraw(void *nav) {
    if (!nav) {
        return;
    }
    struct z52_nav *n = (struct z52_nav *)nav;
    if (!n->window) {
        return;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    uint16_t saved_cur = *(volatile uint16_t *)(uintptr_t)(w + 0x32u);
    uint16_t saved_top = *(volatile uint16_t *)(uintptr_t)(w + 0x58u);
    uint32_t row = (uint32_t)saved_cur + (uint32_t)saved_top;
    uint32_t is_32 = nraw_is_3_2();

    if (row >= 75u && row <= 77u) {
        /* 6K FX 30p/25p/24p: map stock timing switch to matching 4K FX row (row + 12 = 87..89) */
        z52_nraw_format_menu_pick(is_32 ? Z52_NRAW_FMT_6K_3_2_OG : Z52_NRAW_FMT_6K_16_9);
        *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = (uint16_t)(row + 12u);
        *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = 0u;
        fw_fsfr_ok(nav);
        *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = saved_cur;
        *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = saved_top;
    } else if (row >= 87u && row <= 89u) {
        z52_nraw_format_menu_pick(is_32 ? Z52_NRAW_FMT_4K_3_2_OG : Z52_NRAW_FMT_4K_16_9);
        fw_fsfr_ok(nav);
    } else {
        fw_fsfr_ok(nav);
    }
}

/* ---- Shared HookSpec callbacks (stage="before" + stage="after") ---- */

static uint64_t scale_rate_bps(
    uint64_t stock_bps,
    uint32_t stock_w, uint32_t stock_h,
    uint32_t new_w, uint32_t new_h,
    uint32_t tenc_factor) {
    if (stock_bps == 0ULL) {
        return 0ULL;
    }
    uint64_t stock_px = (uint64_t)stock_w * (uint64_t)stock_h;
    uint64_t new_px   = (uint64_t)new_w * (uint64_t)new_h;
    if (stock_px == 0ULL) {
        return stock_bps;
    }
    /* Divide by 1000 first so intermediate product stays well within uint64_t (~2.5e15 max) */
    uint64_t kbps = stock_bps / 1000ULL;
    uint64_t denom = stock_px * 15ULL;
    uint64_t scaled_kbps = (kbps * new_px * (uint64_t)tenc_factor + (denom >> 1u)) / denom;
    return scaled_kbps * 1000ULL;
}

void z52_nraw_rate_row_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    if (st->applied_format == Z52_NRAW_FMT_4K_16_9 && st->applied_tenc_factor == 15u) {
        return; /* 100% stock pass-through */
    }
    /* 0x40D218C0(const ctx *x0, z52_nraw_rate_row_t *out_x1) clobbers x1 internally */
    st->saved_rate_row_ptr = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_nraw_rate_row_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t fmt = st->applied_format;
    uint32_t fac = st->applied_tenc_factor;
    if (fmt == Z52_NRAW_FMT_4K_16_9 && fac == 15u) {
        return; /* 100% stock pass-through */
    }
    uint64_t row_va = st->saved_rate_row_ptr;
    st->saved_rate_row_ptr = 0ULL;
    if (row_va < FW_DRAM_BASE || row_va > FW_DRAM_LIMIT - sizeof(z52_nraw_rate_row_t) || (row_va & 3ULL) != 0ULL) {
        return;
    }

    volatile z52_nraw_rate_row_t *row = (volatile z52_nraw_rate_row_t *)(uintptr_t)row_va;
    if (row->flags != 1u) {
        return;
    }
    uint16_t stock_w = row->width;
    uint16_t stock_h = row->height;
    if (stock_w == 4040u && stock_h == 2276u) {
        uint16_t new_w = 4040u, new_h = 2276u;
        format_to_coded_dims(fmt, &new_w, &new_h);
        row->width           = new_w;
        row->height          = new_h;
        row->bits_per_second = scale_rate_bps(row->bits_per_second, 4040u, 2276u, new_w, new_h, fac);
        st->hook_hits++;
    } else if (stock_w == 6060u && stock_h == 3410u) {
        uint16_t new_w = 6060u;
        uint16_t new_h = (fmt == Z52_NRAW_FMT_6K_3_2_OG) ? 4040u : 3410u;
        row->width           = new_w;
        row->height          = new_h;
        row->bits_per_second = scale_rate_bps(row->bits_per_second, 6060u, 3410u, new_w, new_h, fac);
        st->hook_hits++;
    }
}

void z52_og_active_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return; /* 100% stock pass-through */
    }
    /* 0x4103E994(const ctx *x0, uint16_t out_wh[2] in x1) */
    st->saved_active_geom_ptr = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_active_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return; /* 100% stock pass-through */
    }
    uint64_t out_va = st->saved_active_geom_ptr;
    st->saved_active_geom_ptr = 0ULL;
    if (out_va < FW_DRAM_BASE || out_va > FW_DRAM_LIMIT - 4ULL || (out_va & 1ULL) != 0ULL) {
        return;
    }

    volatile uint16_t *out_wh = (volatile uint16_t *)(uintptr_t)out_va;
    uint16_t cur_w = out_wh[0];
    uint16_t cur_h = out_wh[1];
    uint32_t fmt   = st->applied_format;
    if (cur_w == 4032u && cur_h == 2268u) {
        uint32_t new_w = 4032u, new_h = 2268u;
        format_to_dims(fmt, &new_w, &new_h);
        out_wh[0] = (uint16_t)new_w;
        out_wh[1] = (uint16_t)new_h;
        st->hook_hits++;
    } else if (cur_w == 6048u && cur_h == 3402u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        out_wh[0] = 6048u;
        out_wh[1] = 4032u;
        st->hook_hits++;
    }
}

void z52_og_coded_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return; /* 100% stock pass-through */
    }
    /* 0x4103E934(const ctx *x0, uint16_t out_wh[2] in x1) */
    st->saved_coded_geom_ptr = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_coded_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return; /* 100% stock pass-through */
    }
    uint64_t out_va = st->saved_coded_geom_ptr;
    st->saved_coded_geom_ptr = 0ULL;
    if (out_va < FW_DRAM_BASE || out_va > FW_DRAM_LIMIT - 4ULL || (out_va & 1ULL) != 0ULL) {
        return;
    }

    volatile uint16_t *out_wh = (volatile uint16_t *)(uintptr_t)out_va;
    uint16_t cur_w = out_wh[0];
    uint16_t cur_h = out_wh[1];
    uint32_t fmt   = st->applied_format;
    if (cur_w == 4040u && cur_h == 2276u) {
        uint16_t new_w = 4040u, new_h = 2276u;
        format_to_coded_dims(fmt, &new_w, &new_h);
        out_wh[0] = new_w;
        out_wh[1] = new_h;
        st->hook_hits++;
    } else if (cur_w == 6060u && cur_h == 3410u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        out_wh[0] = 6060u;
        out_wh[1] = 4040u;
        st->hook_hits++;
    }
}
