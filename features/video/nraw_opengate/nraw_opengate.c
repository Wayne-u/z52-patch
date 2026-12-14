#include "nraw_opengate.h"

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
    st->stock_nctg_height_fn = 0ULL;
    st->stock_nctg_proxy_fn  = 0ULL;
    st->stock_nctg_crop_fn   = 0ULL;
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

static uint64_t z52_og_nctg_height_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_height_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (st->magic == Z52_NRAW_OG_MAGIC && st->applied_format != Z52_NRAW_FMT_4K_16_9) {
        st->hook_hits++;
        /* Patch stock 16:9 height at record +0xA6 when present */
        if (a0 >= FW_DRAM_BASE && a0 < FW_DRAM_LIMIT - 0x200ULL) {
            volatile uint16_t *hp = (volatile uint16_t *)(uintptr_t)(a0 + 0xA6ULL);
            uint16_t cur = *hp;
            if (cur == 2268u || cur == 3402u) {
                *hp = (uint16_t)st->active_h;
            }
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
    if (st->magic == Z52_NRAW_OG_MAGIC && st->applied_format != Z52_NRAW_FMT_4K_16_9) {
        st->hook_hits++;
        if (a0 >= FW_DRAM_BASE && a0 < FW_DRAM_LIMIT - 0x200ULL) {
            volatile uint16_t *hp = (volatile uint16_t *)(uintptr_t)(a0 + 0x104ULL);
            uint16_t cur = *hp;
            if (cur == 2268u || cur == 3402u) {
                *hp = (uint16_t)st->active_h;
            }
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
    if (st->magic == Z52_NRAW_OG_MAGIC &&
        (st->applied_format == Z52_NRAW_FMT_4K_3_2_OG || st->applied_format == Z52_NRAW_FMT_6K_3_2_OG)) {
        st->hook_hits++;
        if (a0 >= FW_DRAM_BASE && a0 < FW_DRAM_LIMIT - 0x400ULL) {
            volatile uint16_t *crop = (volatile uint16_t *)(uintptr_t)(a0 + 0x336ULL);
            crop[0] = 11u;
            crop[1] = 6064u;
            crop[2] = 4040u;
            crop[3] = 6064u;
            crop[4] = 4040u;
            crop[5] = 0u;
            crop[6] = 0u;
        }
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

static void write_tenc_factor(uint32_t factor) {
    volatile uint32_t *t0 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL0_VA;
    volatile uint32_t *t1 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL1_VA;
    t0[Z52_TENC_NORMAL_IDX] = factor;
    t1[Z52_TENC_NORMAL_IDX] = factor;
}

static void write_fx_mode_dims(uint16_t w, uint16_t h) {
    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        dims[i * 4u + 2u] = h;
        dims[i * 4u + 3u] = w;
    }
}

static void set_nctg_hooks(volatile z52_nraw_opengate_state_t *st, uint32_t enable) {
    if (enable && !st->nctg_swapped) {
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_HEIGHT_PTR_VA = (uint64_t)(uintptr_t)&z52_og_nctg_height_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_PROXY_PTR_VA  = (uint64_t)(uintptr_t)&z52_og_nctg_proxy_wrap;
        *(volatile uint64_t *)(uintptr_t)Z52_NCTG_CROP_PTR_VA   = (uint64_t)(uintptr_t)&z52_og_nctg_crop_wrap;
        st->nctg_swapped = 1u;
    } else if (!enable && st->nctg_swapped) {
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

    /* Gate TENC factor override on N-RAW video file type (6) unless force_apply is set */
    uint32_t vft = *(volatile const uint32_t *)(uintptr_t)FW_VIDEO_FILE_TYPE_VA;
    uint32_t target_factor = 15u;
    if (want_qual != Z52_NRAW_QUAL_NORMAL_15 &&
        (vft == Z52_VIDEO_FILE_TYPE_NRAW || st->force_apply != 0u)) {
        target_factor = quality_to_tenc_factor(want_qual);
    }

    uint32_t target_w = 4032u, target_h = 2268u;
    format_to_dims(want_fmt, &target_w, &target_h);
    update_bitrate_estimate(st, target_w, target_h, quality_to_tenc_factor(want_qual));

    if (target_factor != st->applied_tenc_factor || want_fmt != st->applied_format) {
        nraw_og_backup_stock(st);

        if (target_factor == 15u && want_fmt == Z52_NRAW_FMT_4K_16_9) {
            write_tenc_factor(st->stock_tenc0_idx7);
            volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
            for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
                dims[i * 4u + 2u] = st->stock_mode_dims[i * 2u + 0u];
                dims[i * 4u + 3u] = st->stock_mode_dims[i * 2u + 1u];
            }
            set_nctg_hooks(st, 0u);
            st->restore_count++;
        } else {
            write_tenc_factor(target_factor);
            write_fx_mode_dims((uint16_t)target_w, (uint16_t)target_h);
            set_nctg_hooks(st, want_fmt != Z52_NRAW_FMT_4K_16_9 ? 1u : 0u);
            st->apply_count++;
        }

        __asm__ volatile("dmb ishst" ::: "memory");
        st->applied_tenc_factor = target_factor;
        st->applied_format      = want_fmt;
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

/* ---- Shared HookSpec callbacks (stage="after") ---- */

void z52_nraw_rate_row_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t fmt = st->applied_format;
    uint32_t fac = st->applied_tenc_factor;
    if (fmt == Z52_NRAW_FMT_4K_16_9 && fac == 15u) {
        return; /* 100% stock pass-through */
    }
    st->hook_hits++;
    /* If return value x0 points to a valid 24-byte rate row in DRAM, adjust coded geometry */
    uint64_t row_va = regs[0];
    if (row_va >= FW_DRAM_BASE && row_va < FW_DRAM_LIMIT - sizeof(z52_nraw_rate_row_t)) {
        volatile z52_nraw_rate_row_t *row = (volatile z52_nraw_rate_row_t *)(uintptr_t)row_va;
        if (row->flags == 1u && row->width == 4040u && row->height == 2276u) {
            if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
                row->height = 2692u;
            } else if (fmt == Z52_NRAW_FMT_6K_16_9) {
                row->width = 6060u;
                row->height = 3410u;
            } else if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
                row->width = 6060u;
                row->height = 4040u;
            }
        }
    }
}

void z52_og_active_geom_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return; /* 100% stock pass-through */
    }
    st->hook_hits++;
    (void)regs;
}

void z52_og_coded_geom_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || st->applied_format == Z52_NRAW_FMT_4K_16_9) {
        return; /* 100% stock pass-through */
    }
    st->hook_hits++;
    (void)regs;
}
