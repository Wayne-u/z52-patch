#include "nraw_opengate.h"
#include "nraw_plan.h"
#include "z52_hud_addrs.h"
#include "z52_mem.h"
#include "z52_menu_kit.h"
#include "z52_nraw_vft_fsfr_gen.h"

typedef uint64_t (*nctg_fn_t)(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

/* ---- Low-level DRAM & atomic helpers (100% pure-RO) ---- */

static inline uint32_t dram_ptr_ok(uint64_t va, uint64_t len) {
    return (z52_mem_to_pa(va, len) != 0ULL) ? 1u : 0u;
}

static inline uint8_t rd8(uint64_t va) {
    return *(volatile const uint8_t *)(uintptr_t)va;
}

static inline void wr8(uint64_t va, uint8_t v) {
    *(volatile uint8_t *)(uintptr_t)va = v;
}

static inline uint16_t rd16(uint64_t va) {
    return *(volatile const uint16_t *)(uintptr_t)va;
}

static inline void wr16(uint64_t va, uint16_t v) {
    *(volatile uint16_t *)(uintptr_t)va = v;
}

static inline uint32_t rd32(uint64_t va) {
    return *(volatile const uint32_t *)(uintptr_t)va;
}

static inline void wr32(uint64_t va, uint32_t v) {
    *(volatile uint32_t *)(uintptr_t)va = v;
}

static inline uint64_t rd64(uint64_t va) {
    return *(volatile const uint64_t *)(uintptr_t)va;
}

static inline uint32_t rbe32(uint64_t va) {
    return ((uint32_t)rd8(va) << 24)
         | ((uint32_t)rd8(va + 1ULL) << 16)
         | ((uint32_t)rd8(va + 2ULL) << 8)
         | (uint32_t)rd8(va + 3ULL);
}

static inline uint32_t rle16_u(uint64_t va) {
    return (uint32_t)rd8(va) | ((uint32_t)rd8(va + 1ULL) << 8);
}

static inline void wle16_u(uint64_t va, uint32_t v) {
    wr8(va, (uint8_t)(v & 0xFFu));
    wr8(va + 1ULL, (uint8_t)((v >> 8) & 0xFFu));
}

static inline uint32_t rle32_u(uint64_t va) {
    return rle16_u(va) | (rle16_u(va + 2ULL) << 16);
}

static inline uint32_t nraw_og_cpu_slot(void) {
#ifdef __aarch64__
    uint64_t mpidr = 0ULL;
    __asm__ volatile("mrs %0, mpidr_el1" : "=r"(mpidr));
    return (uint32_t)(mpidr & 3ULL);
#else
    return 0u;
#endif
}

/*
 * Swap an aligned u16 .data word only between its verified stock & open values
 * (returns 1 if foreign).
 *
 * NOTE: Do NOT use ldaxrh/stlxrh here — on real Cortex-A53 EXPEED 7 silicon,
 * exclusive stores to Non-Cacheable DRAM fail unconditionally without an
 * external global monitor. A 2-byte aligned strh is already single-copy atomic
 * on ARMv8-A.
 */
static uint32_t og_swap16(uint64_t va, uint32_t stock_v, uint32_t open_v, uint32_t enable) {
    uint32_t want  = enable ? open_v : stock_v;
    uint32_t other = enable ? stock_v : open_v;
    uint32_t cur   = (uint32_t)rd16(va);
    if (cur == want) {
        return 0u;
    }
    if (cur == other) {
        wr16(va, (uint16_t)want);
        __asm__ volatile("dmb ishst" ::: "memory");
        return ((uint32_t)rd16(va) == want) ? 0u : 1u;
    }
    return 1u;
}

static uint32_t og_block_mixed(uint64_t va) {
    uint32_t ok = 1u;
    for (uint32_t i = 0u; i < 16u; i += 2u) {
        uint16_t v = rd16(va + i);
        ok &= (v == rd16(FW_OG_BLOCK_STOCK_VA + i) || v == rd16(FW_OG_BLOCK_OPEN_VA + i)) ? 1u : 0u;
    }
    return ok;
}

static void og_copy_block16(uint64_t dst_va, uint64_t src_va) {
    for (uint32_t i = 0u; i < 16u; i += 2u) {
        wr16(dst_va + i, rd16(src_va + i));
    }
}

static inline uint32_t og_row_mixed(uint64_t va) {
    uint16_t v = rd16(va);
    return (v == 3432u || v == 4040u) ? 1u : 0u;
}

static inline uint32_t og_apart(uint64_t in_va, uint64_t out_va) {
    return (in_va != 0ULL && out_va != 0ULL && (out_va + 4ULL <= in_va || out_va >= in_va + 0x30ULL)) ? 1u : 0u;
}

/* ---- Format & quality helpers ---- */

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

static inline uint32_t fmt_to_og_kind(uint32_t fmt) {
    if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        return 6u;
    }
    if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
        return 4u;
    }
    return 0u;
}

/* Received-geometry predicate (matches z63patch::og_dims_open). */
static inline uint32_t og_dims_open(uint32_t w, uint32_t h) {
    return ((h == 4040u && w >= 4000u && w <= 6064u) ||
            (w >= 4032u && w <= 4040u && h >= 2688u && h <= 2692u)) ? 1u : 0u;
}

/* Strict movie-mode + N-RAW gating (Photo mode is ALWAYS 100% stock unless force_apply is set). */
static inline uint32_t og_in_movie_nraw(volatile const z52_nraw_opengate_state_t *st) {
    if (st->force_apply != 0u) {
        return 1u;
    }
    if (rd32(FW_OG_SHOOT_MODE_VA) != 1u) {
        return 0u; /* Photo mode: strictly pass-through */
    }
    return (rd32(FW_OG_VIDEO_FILE_TYPE_VA) == Z52_VIDEO_FILE_TYPE_NRAW) ? 1u : 0u;
}

/* Geometry readers follow the last applied plan, never a pending menu row. */
static uint32_t og_effective_format(volatile const z52_nraw_opengate_state_t *st) {
    if (st->magic != Z52_NRAW_OG_MAGIC || !og_in_movie_nraw(st) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) return Z52_NRAW_FMT_4K_16_9;
    return st->applied_format;
}

/* The input to the native applier is authoritative during a property change. */
static uint32_t og_requested_format(volatile const z52_nraw_opengate_state_t *st, uint64_t ctx) {
    if (!dram_ptr_ok(ctx, 0x390u) || !og_in_movie_nraw(st) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) ||
        rd32(ctx) != 1u || rd32(ctx + 4u) != 0u ||
        rd32(ctx + 0x38Cu) != Z52_VIDEO_FILE_TYPE_NRAW) return Z52_NRAW_FMT_4K_16_9;
    uint32_t pending = st->pending_format;
    uint32_t fmt = pending ? pending - 1u : st->format_mode;
    uint32_t size = rd32(ctx + 0x37Cu);
    if (size == 6u) {
        if (!og_6k_plan(ctx)) return Z52_NRAW_FMT_4K_16_9;
        return fmt == Z52_NRAW_FMT_6K_3_2_OG ? fmt : Z52_NRAW_FMT_6K_16_9;
    }
    return size == 4u && fmt == Z52_NRAW_FMT_4K_3_2_OG ? fmt : Z52_NRAW_FMT_4K_16_9;
}

/* Active OpenGate 3:2 kind: 0 (off / 16:9 / Photo), 4 (4K 3:2), or 6 (6K 3:2). */
static inline uint32_t og_active_32_kind(volatile const z52_nraw_opengate_state_t *st) {
    return fmt_to_og_kind(og_effective_format(st));
}

/* Estimate 24p (23.976 fps) bitrate in Mbps & MB/s including ~6% container/audio overhead. */
static void update_bitrate_estimate(volatile z52_nraw_opengate_state_t *st, uint32_t w, uint32_t h, uint32_t factor) {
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
    if (st->magic == Z52_NRAW_OG_MAGIC && st->version == Z52_NRAW_OG_VERSION) {
        return;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < __builtin_offsetof(z52_nraw_opengate_state_t, snapshots); i++) {
        raw[i] = 0u;
    }
    st->version             = Z52_NRAW_OG_VERSION;
    st->quality_mode        = Z52_NRAW_QUAL_NORMAL_15;
    st->format_mode         = Z52_NRAW_FMT_4K_16_9;
    st->applied_tenc_factor = 15u;
    st->applied_format      = Z52_NRAW_FMT_4K_16_9;
    st->stock_tenc0_idx7    = 15u;
    st->stock_tenc1_idx7    = 15u;
    update_bitrate_estimate(st, 4032u, 2268u, 15u);
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_NRAW_OG_MAGIC;
}

void z52_nraw_opengate_init(void) {
    nraw_og_init_if_needed(z52_nraw_og_state());
}

static void nraw_og_sync_from_persist(volatile z52_nraw_opengate_state_t *st) {
    if (__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE)) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist_read_raw(&raw)) {
        uint32_t q = ((uint32_t)raw >> Z52_PERSIST_NRAW_TIER_SHIFT) & Z52_PERSIST_NRAW_TIER_MASK;
        uint32_t f = ((uint32_t)raw >> Z52_PERSIST_OPENGATE_SHIFT) & Z52_PERSIST_OPENGATE_MASK;
        st->quality_mode = q;
        st->format_mode = f;
        __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
        if (q != Z52_NRAW_QUAL_NORMAL_15 || f != Z52_NRAW_FMT_4K_16_9) {
            z52_gate_arm_from_menu();
        }
    }
}

/* ---- Runtime NCTG metadata wrappers (swapped via .data pointers when in Movie N-RAW) ---- */
static int nctg_should_patch(
    uint64_t a0, uint64_t a1, uint64_t out_need,
    volatile const z52_nraw_opengate_state_t *st) {
    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9) {
        return 0;
    }
    if (!dram_ptr_ok(a1, out_need)) {
        return 0;
    }
    if (st->force_apply != 0u) {
        return 1;
    }
    if (dram_ptr_ok(a0, 0x40ULL)) {
        return (rd32(a0 + 0x20ULL) == Z52_VIDEO_FILE_TYPE_NRAW) ? 1 : 0;
    }
    return (rd32(FW_OG_VIDEO_FILE_TYPE_VA) == Z52_VIDEO_FILE_TYPE_NRAW) ? 1 : 0;
}

static uint64_t z52_og_nctg_width_wrap(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nctg_fn_t orig = (nctg_fn_t)(uintptr_t)st->stock_nctg_width_fn;
    uint64_t r = orig ? orig(a0, a1, a2, a3, a4, a5, a6, a7) : 0ULL;
    if (nctg_should_patch(a0, a1, 0x100ULL, st)) {
        uint32_t target_w = 4032u, target_h = 2268u;
        format_to_dims(og_effective_format(st), &target_w, &target_h);
        uint16_t cur = rd16(a1 + 0xA4ULL);
        if (cur == 4032u || cur == 6048u) {
            wr16(a1 + 0xA4ULL, (uint16_t)target_w);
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
        format_to_dims(og_effective_format(st), &target_w, &target_h);
        uint16_t cur_h = rd16(a1 + 0xA6ULL);
        if (cur_h == 2268u || cur_h == 3402u) {
            wr16(a1 + 0xA6ULL, (uint16_t)target_h);
            uint16_t cur_w = rd16(a1 + 0xA4ULL);
            if (cur_w == 4032u || cur_w == 6048u) {
                wr16(a1 + 0xA4ULL, (uint16_t)target_w);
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
        format_to_dims(og_effective_format(st), &target_w, &target_h);
        uint16_t cur_w = rd16(a1 + 0x102ULL);
        uint16_t cur_h = rd16(a1 + 0x104ULL);
        if ((cur_w == 4032u && cur_h == 2268u) || (cur_w == 6048u && cur_h == 3402u)) {
            wr16(a1 + 0x102ULL, (uint16_t)target_w);
            wr16(a1 + 0x104ULL, (uint16_t)target_h);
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
    if (nctg_should_patch(a0, a1, 0x400ULL, st) && og_active_32_kind(st) != 0u) {
        /* Main file only (proxy flag at [a0 + 0xEC] clear, or force_apply) */
        if (st->force_apply != 0u || (dram_ptr_ok(a0, 0xF0ULL) && rd8(a0 + 0xECULL) == 0u)) {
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
    }
    return r;
}

/* ---- Separated 6K vs 4K atomic .data table sync (matches z63patch::og_sync) ---- */

static void og_sync_data_tables(volatile z52_nraw_opengate_state_t *st, uint32_t kind) {
    /* Strict safety guard: never mutate sensor tables in Photo mode */
    if (kind != 0u && !og_in_movie_nraw(st)) {
        kind = 0u;
    }

    uint32_t bad = 0u;
    uint32_t on_any = (kind != 0u) ? 1u : 0u;
    uint32_t on_6k  = (kind == 6u) ? 1u : 0u;
    uint32_t on_4k  = (kind == 4u) ? 1u : 0u;

    /* Shared 3:2 sensor readout & size rectangle rows */
    bad |= og_swap16(FW_OG_RAW_ROWS_VA,     3432u, 4040u, on_any);
    bad |= og_swap16(FW_OG_READOUT_ROWS_VA, 3432u, 4040u, on_any);
    bad |= og_swap16(FW_OG_SZ_RECT_ROWS_VA, 3432u, 4040u, on_any);

    /* 6K-only .data words */
    bad |= og_swap16(FW_OG_ACTIVE_ROWS_VA,  3402u, 4032u, on_6k);
    bad |= og_swap16(FW_OG_SZ_6K_TOP_VA,      14u,    4u, on_6k);
    bad |= og_swap16(FW_OG_SZ_6K_ROWS_VA,   3402u, 4032u, on_6k);

    /* 4K-only .data words (REC4 rows are never rewritten by stock og_plan) */
    bad |= og_swap16(FW_OG_REC4_VA + 0x002ULL, 3432u, 4038u, on_4k);
    bad |= og_swap16(FW_OG_REC4_VA + 0x19EULL, 3432u, 4038u, on_4k);
    bad |= og_swap16(FW_OG_REC4_VA + 0x1F4ULL, 2288u, 2692u, on_4k);
    bad |= og_swap16(FW_OG_SZ_4K_TOP_VA,         10u,    2u, on_4k);

    /* Retire the previous record even on direct 6K <-> 4K OpenGate switches. */
    if (!on_6k && st->og_synced_kind == 6u) {
        (void)og_swap16(FW_OG_REC6_VA + 0x002ULL, 3432u, 4040u, 0u);
        (void)og_swap16(FW_OG_REC6_VA + 0x19EULL, 3432u, 4040u, 0u);
        (void)og_swap16(FW_OG_REC6_VA + 0x1F4ULL, 3432u, 4040u, 0u);
        if (og_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
            og_copy_block16(FW_OG_REC6_VA + 0x202ULL, FW_OG_BLOCK_STOCK_VA);
        }
    }
    if (!on_4k && st->og_synced_kind == 4u) {
        if (og_block_mixed(FW_OG_REC4_VA + 0x202ULL)) {
            og_copy_block16(FW_OG_REC4_VA + 0x202ULL, FW_OG_BLOCK_STOCK_VA);
        }
    }

    __asm__ volatile("dmb ishst" ::: "memory");
    st->og_sync_foreign   = bad;
    st->og_synced_kind    = kind;
    st->og_tables_swapped = (kind != 0u) ? 1u : 0u;
}

static void nraw_og_backup_stock(volatile z52_nraw_opengate_state_t *st) {
    if (st->backup_ready) {
        return;
    }
    volatile uint32_t *t0 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL0_VA;
    volatile uint32_t *t1 = (volatile uint32_t *)(uintptr_t)FW_TENC_FACTOR_TBL1_VA;
    st->stock_tenc0_idx7 = t0[Z52_TENC_NORMAL_IDX];
    st->stock_tenc1_idx7 = t1[Z52_TENC_NORMAL_IDX];

    st->stock_nctg_width_fn  = rd64(Z52_NCTG_WIDTH_PTR_VA);
    st->stock_nctg_height_fn = rd64(Z52_NCTG_HEIGHT_PTR_VA);
    st->stock_nctg_proxy_fn  = rd64(Z52_NCTG_PROXY_PTR_VA);
    st->stock_nctg_crop_fn   = rd64(Z52_NCTG_CROP_PTR_VA);

    volatile uint16_t *dims = (volatile uint16_t *)(uintptr_t)Z52_DATA_NRAW_FX_DIMS_VA;
    for (uint32_t i = 0u; i < Z52_DATA_NRAW_FX_COUNT; i++) {
        st->stock_mode_dims[i * 2u + 0u] = dims[i * 4u + 2u]; /* height */
        st->stock_mode_dims[i * 2u + 1u] = dims[i * 4u + 3u]; /* width  */
    }

    st->stock_og_u16[0]  = rd16(FW_OG_RAW_ROWS_VA);
    st->stock_og_u16[1]  = rd16(FW_OG_READOUT_ROWS_VA);
    st->stock_og_u16[2]  = rd16(FW_OG_ACTIVE_ROWS_VA);
    st->stock_og_u16[3]  = rd16(FW_OG_SZ_RECT_ROWS_VA);
    st->stock_og_u16[4]  = rd16(FW_OG_SZ_6K_TOP_VA);
    st->stock_og_u16[5]  = rd16(FW_OG_SZ_6K_ROWS_VA);
    st->stock_og_u16[6]  = rd16(FW_OG_SZ_4K_TOP_VA);
    st->stock_og_u16[7]  = rd16(FW_OG_REC6_VA + 0x002ULL);
    st->stock_og_u16[8]  = rd16(FW_OG_REC6_VA + 0x19EULL);
    st->stock_og_u16[9]  = rd16(FW_OG_REC6_VA + 0x1F4ULL);
    st->stock_og_u16[10] = rd16(FW_OG_REC4_VA + 0x002ULL);
    st->stock_og_u16[11] = rd16(FW_OG_REC4_VA + 0x19EULL);
    st->stock_og_u16[12] = rd16(FW_OG_REC4_VA + 0x1F4ULL);

    for (uint32_t i = 0u; i < 16u; i++) {
        st->stock_rec6_block[i] = rd8(FW_OG_REC6_VA + 0x202ULL + i);
        st->stock_rec4_block[i] = rd8(FW_OG_REC4_VA + 0x202ULL + i);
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

static void og_apply_format(volatile z52_nraw_opengate_state_t *st, uint32_t fmt) {
    uint32_t kind = fmt_to_og_kind(fmt);
    if (fmt == st->applied_format && kind == st->og_synced_kind) return;
    nraw_og_backup_stock(st);
    og_sync_data_tables(st, kind);
    if (kind && st->og_sync_foreign) {
        og_sync_data_tables(st, 0u);
        st->og_sync_foreign = 1u;
        fmt = Z52_NRAW_FMT_4K_16_9;
    }
    if (fmt == Z52_NRAW_FMT_4K_16_9) {
        restore_fx_mode_dims(st);
        set_nctg_hooks(st, 0u);
        st->restore_count++;
    } else {
        uint32_t w, h;
        format_to_dims(fmt, &w, &h);
        write_fx_mode_dims((uint16_t)w, (uint16_t)h);
        set_nctg_hooks(st, 1u);
        st->apply_count++;
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->applied_format = fmt;
}

/* C1.20 compares and writes individual blocks via x2. Keep x1, all dirty
 * flags, and every live property intact. Only substitute private block data. */
enum {
    OG_SIZE = (FW_OG_NRAW_SIZE_VA - FW_OG_BANK_BASE) / 4,
    OG_RATE = (FW_OG_NRAW_RATE_VA - FW_OG_BANK_BASE) / 4,
    OG_FORMAT = (FW_PERSIST_WORD_VA - FW_OG_BANK_BASE) / 4,
    OG_RESTORE = (FW_PERSIST_WORD2_VA - FW_OG_BANK_BASE) / 4
};

static uint32_t og_restore_tag(uint32_t fmt, uint32_t rate) {
    return fmt && rate >= 6u && rate <= 8u ? 16u | ((rate - 6u) << 2) | fmt : 0u;
}

static int og_bank_needs_shadow(
    volatile const uint32_t *src, int og_enabled,
    uint32_t *out_size, uint32_t *out_rate, uint32_t *out_prev, uint32_t *out_tag) {
    uint16_t first = 0u, second = 0u;
    int w1_ok = (z52_persist_classify_word(src[OG_FORMAT], &first) == Z52_PERSIST_WORD_VALID);
    int w2_ok = (z52_persist_classify_word(src[OG_RESTORE], &second) == Z52_PERSIST_WORD_VALID);
    uint32_t fmt  = w1_ok ? (((uint32_t)first >> Z52_PERSIST_OPENGATE_SHIFT) & Z52_PERSIST_OPENGATE_MASK) : 0u;
    uint32_t size = src[OG_SIZE], rate = src[OG_RATE];
    uint32_t prev = w2_ok ? (((uint32_t)second >> Z52_PERSIST2_NRAW_SHIFT) & Z52_PERSIST2_NRAW_MASK) : 0u;
    uint32_t tag  = og_restore_tag(fmt, rate);

    if (size != 6u) {
        if (size != 4u) return 0;
        /* An inactive user bank may already contain a serialized 6K choice. */
        if (fmt >= Z52_NRAW_FMT_6K_16_9 && prev != tag) tag = 0u;
        /* When OpenGate is disabled/DISARMED, avoid creating a new tag on an
         * already-safe size=4 bank; still clear stale tags. */
        if (!og_enabled && fmt == Z52_NRAW_FMT_4K_3_2_OG && prev == 0u) return 0;
        if (prev == tag) return 0;
    } else if (fmt < Z52_NRAW_FMT_6K_16_9) {
        tag = 0u;
    }

    *out_size = size;
    *out_rate = rate;
    *out_prev = prev;
    *out_tag  = tag;
    return 1;
}

static void og_shadow_bank_apply(
    volatile uint32_t *dst, volatile const uint32_t *src,
    uint32_t size, uint32_t rate, uint32_t prev, uint32_t tag) {
    for (unsigned j = 0; j < FW_OG_BANK_BYTES / 4; j++) dst[j] = src[j];
    dst[OG_SIZE] = 4u;
    if (size == 6u && (rate < 6u || rate > 8u)) dst[OG_RATE] = 6u;
    if (prev != tag) {
        dst[OG_RESTORE] = z52_persist2_update_word(
            src[OG_RESTORE], src[OG_FORMAT],
            Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, tag);
    }
}

static void og_live_bank_normalize(
    volatile uint32_t *bank, uint32_t size, uint32_t rate, uint32_t prev, uint32_t tag) {
    bank[OG_SIZE] = 4u;
    if (size == 6u && (rate < 6u || rate > 8u)) bank[OG_RATE] = 6u;
    if (prev != tag) {
        bank[OG_RESTORE] = z52_persist2_update_word(
            bank[OG_RESTORE], bank[OG_FORMAT],
            Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, tag);
    }
}

void z52_og_settings_before(uint64_t *regs) {
    uint64_t image = regs[1], hdr = regs[2];
    if ((uint32_t)regs[0] != 0x10u || ((image | hdr) & 7u) ||
        !dram_ptr_ok(image, 16) || !dram_ptr_ok(hdr, 32) ||
        rd64(image) != FW_OG_SETTINGS_BASE || rd32(image + 8) != FW_OG_SETTINGS_LEN ||
        rd32(hdr) != FW_OG_SETTINGS_COUNT || rd64(hdr + 8) != FW_OG_SETTINGS_TABLE) return;

    int og_enabled = z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW);
    uint32_t b_size[FW_OG_BANK_COUNT], b_rate[FW_OG_BANK_COUNT];
    uint32_t b_prev[FW_OG_BANK_COUNT], b_tag[FW_OG_BANK_COUNT];
    unsigned need_mask = 0u;

    /* Pass 1: zero-copy validation & read-only scan of all 6 settings banks. */
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        uint64_t desc_va = FW_OG_SETTINGS_TABLE + 24u * (FW_OG_BANK_FIRST + i);
        uint64_t bank_va = rd64(desc_va);
        uint32_t bank_sz = (uint32_t)rd64(desc_va + 8u);
        if (bank_va != FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES ||
            bank_sz != FW_OG_BANK_BYTES) return;
        if (og_bank_needs_shadow((volatile const uint32_t *)(uintptr_t)bank_va, og_enabled,
                                 &b_size[i], &b_rate[i], &b_prev[i], &b_tag[i])) {
            need_mask |= (1u << i);
        }
    }
    if (!need_mask) return; /* Fast path: 0 bytes copied, 100% stock save */

    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);

    /* During shutdown (0x40D64B88 -> power_state == 2), UI and the property
     * subsystem are already stopped. Normalize live banks in-place so the stock
     * settings save runs unmodified AND an aborted-shutdown quick restart
     * (0x40D64A3C) resumes with stock-compatible size=4 in DRAM. */
    if (rd32(FW_OG_POWER_STATE_VA) == FW_OG_POWER_SHUTDOWN) {
        for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
            if ((need_mask & (1u << i)) != 0u) {
                volatile uint32_t *bank =
                    (volatile uint32_t *)(uintptr_t)(FW_OG_BANK_BASE + i * FW_OG_BANK_BYTES);
                og_live_bank_normalize(bank, b_size[i], b_rate[i], b_prev[i], b_tag[i]);
            }
        }
        __atomic_store_n(&st->restore_checked, 0u, __ATOMIC_RELEASE);
        st->shadow_saves++;
        __asm__ volatile("dmb ishst" ::: "memory");
        return;
    }

    /* Runtime save: copy descriptors and only the bank(s) needing compatibility conversion. */
    volatile z52_og_snapshot_t *s = &st->snapshots[nraw_og_cpu_slot()];
    for (unsigned i = 0; i < FW_OG_SETTINGS_COUNT; i++)
        for (unsigned j = 0; j < 3; j++)
            s->descriptors[i][j] = rd64(FW_OG_SETTINGS_TABLE + 24u * i + 8u * j);
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        if ((need_mask & (1u << i)) != 0u) {
            volatile uint64_t *block = s->descriptors[FW_OG_BANK_FIRST + i];
            og_shadow_bank_apply(s->banks[i], (volatile const uint32_t *)(uintptr_t)block[0],
                                 b_size[i], b_rate[i], b_prev[i], b_tag[i]);
            block[0] = (uintptr_t)s->banks[i];
        }
    }
    for (unsigned i = 0; i < 4; i++) s->header[i] = rd64(hdr + 8u * i);
    s->header[1] = (uintptr_t)s->descriptors;
    st->shadow_saves++;
    __asm__ volatile("dmb ishst" ::: "memory");
    regs[2] = (uintptr_t)s->header;
}

static int og_release_held(void) {
    return (rd32(FW_UI_SW1_VA) & FW_UI_SW1_RELEASE_MODE) != 0u;
}

static void og_restore_once(volatile z52_nraw_opengate_state_t *st) {
    if (__atomic_load_n(&st->restore_checked, __ATOMIC_ACQUIRE) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) || st->pending_format ||
        rd32(FW_OG_POWER_STATE_VA) >= FW_OG_POWER_SHUTDOWN ||
        rd32(FW_OG_LV_MODE_VA) == 7u || rd32(FW_OG_LV_PHASE_VA) == 3u ||
        rd32(FW_STILL_MOVIE_REC_STATE_VA) >= 2u || og_release_held()) return;

    uint32_t size = rd32(FW_OG_NRAW_SIZE_VA), rate = rd32(FW_OG_NRAW_RATE_VA);
    if (!rate || (size != 6u && (size != 4u || rd32(FW_OG_SHOOT_MODE_VA) != 1u ||
        rd32(FW_OG_VIDEO_FILE_TYPE_VA) != Z52_VIDEO_FILE_TYPE_NRAW ||
        !__atomic_load_n(&st->persist_loaded, __ATOMIC_ACQUIRE)))) return;
    uint32_t tag = og_restore_tag(st->format_mode, rate);
    uint32_t saved = z52_persist2_get_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0);
    /* A transient rate or incomplete settings bank must not consume the request. */
    if (size == 4u && (st->format_mode < Z52_NRAW_FMT_6K_16_9 || !tag || saved != tag)) return;
    if (__atomic_exchange_n(&st->restore_checked, 1u, __ATOMIC_ACQ_REL)) return;
    if (size == 6u) {
        /* A retained live 6K size does not by itself prove a legacy bank. */
        if (st->format_mode < Z52_NRAW_FMT_6K_16_9 || !tag || saved != tag)
            fw_save_settings();
        return;
    }
    const uint32_t keys[] = {FW_PROP_NRAW_SIZE, FW_PROP_NRAW_RATE};
    const uint32_t values[] = {6u, rate};
    st->restore_requests++;
    st->restore_result = fw_prop_set_batch(keys, values, 2u);
}

/* Slot 37 (flag_pred_eval, 0x403A8D98): run 6K batch property restoration on
 * the native UI thread (all 125 stock callers of 0x403F8D74 are in UI) instead
 * of the pipeline worker tick at 0x41013668. Never modifies regs[]. */
void z52_og_ui_restore_before(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC ||
        __atomic_load_n(&st->restore_checked, __ATOMIC_ACQUIRE) ||
        rd32(FW_OG_POWER_STATE_VA) >= FW_OG_POWER_SHUTDOWN) return;
    nraw_og_sync_from_persist(st);
    og_restore_once(st);
}

static void nraw_sync_hud_vid_fmt(volatile z52_nraw_opengate_state_t *st) {
    if (!og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) {
        return;
    }
    uint32_t sz   = rd32(FW_OG_NRAW_SIZE_VA);
    uint32_t rate = rd32(FW_OG_NRAW_RATE_VA);
    if (rate < 6u || rate > 8u) {
        return;
    }
    uint32_t fmt = (st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG)
        ? st->format_mode : Z52_NRAW_FMT_4K_16_9;
    uint32_t ridx = rate - 6u; /* 0=30p, 1=25p, 2=24p */
    uint32_t desired = 0u;
    if (sz == 6u) {
        desired = (fmt == Z52_NRAW_FMT_6K_3_2_OG)
            ? (FW_LV_HUD_VID_FMT_6K_30_STAR + ridx * 2u)
            : (FW_LV_HUD_VID_FMT_6K_30      + ridx * 2u);
    } else if (sz == 4u) {
        desired = (fmt == Z52_NRAW_FMT_4K_3_2_OG)
            ? (FW_LV_HUD_VID_FMT_4K_30_STAR + ridx * 2u)
            : (FW_LV_HUD_VID_FMT_4K_30      + ridx * 2u);
    } else {
        return;
    }
    if (fw_prop_get(FW_PROP_ID_LV_HUD_VID_FMT) != desired) {
        fw_prop_set(FW_PROP_ID_LV_HUD_VID_FMT, desired);
    }
}

void z52_nraw_video_menu_refresh(void *window) {
    if (!window) {
        return;
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    if (fw_prop_get(FW_PROP_VIDEO_FILE_TYPE) != Z52_VIDEO_FILE_TYPE_NRAW) {
        return;
    }
    uint32_t sz   = fw_prop_get(FW_PROP_NRAW_SIZE);
    uint32_t rate = fw_prop_get(FW_PROP_NRAW_RATE);
    if (rate < 6u || rate > 8u) {
        return;
    }
    uint32_t fmt  = z52_nraw_format_menu_get();
    uint32_t ridx = rate - 6u;
    uint32_t icon = 0u;
    if (sz == 6u) {
        icon = (fmt == Z52_NRAW_FMT_6K_3_2_OG)
            ? (FW_ICON_6K_30_STAR + ridx * 2u)
            : (FW_ICON_6K_30      + ridx * 2u);
    } else if (sz == 4u) {
        icon = (fmt == Z52_NRAW_FMT_4K_3_2_OG)
            ? (FW_ICON_4K_30_STAR + ridx * 2u)
            : (FW_ICON_4K_30      + ridx * 2u);
    } else {
        return;
    }
    void *fsfr_w = fw_row_value(window, FW_VIDEO_MENU_ITEM_FSFR, FW_MENU_VALUE_WIDGET);
    if (fsfr_w) {
        fw_text_bind(fsfr_w, icon);
    }
    nraw_sync_hud_vid_fmt(st);
}

void z52_nraw_opengate_tick(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    uint32_t q = z52_feature_enabled(Z52_FEAT_NRAW_TIERS) ? st->quality_mode : 0u;
    uint32_t factor = og_in_movie_nraw(st) ? quality_to_tenc_factor(q) : 15u;
    uint32_t prev_factor = st->applied_tenc_factor;
    if (factor != prev_factor) {
        nraw_og_backup_stock(st);
        write_tenc_factor(factor == 15u ? st->stock_tenc0_idx7 : factor,
                          factor == 15u ? st->stock_tenc1_idx7 : factor);
        st->applied_tenc_factor = factor;
    }
    if (!og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) {
        og_apply_format(st, Z52_NRAW_FMT_4K_16_9);
        st->replan_mark = 0u;
    } else if (st->force_apply && st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG) {
        og_apply_format(st, st->format_mode); /* QEMU only */
    }
    uint32_t w, h;
    format_to_dims(st->applied_format, &w, &h);
    if (w != st->active_w || h != st->active_h || factor != prev_factor) {
        update_bitrate_estimate(st, w, h, factor);
    }
    nraw_sync_hud_vid_fmt(st);
}

/* Only the second comparison decides the rebuild. Capture the decision
 * before stock clobbers x1. Leave native differences and overrides intact. */
void z52_og_compare_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    st->compare_format[cpu] = 0u;
    uint64_t old = regs[0], next = regs[1];
    if (!og_in_movie_nraw(st) || st->force_apply ||
        !dram_ptr_ok(old, 0x390u) || !dram_ptr_ok(next, 0x390u) ||
        rd32(old) != 1u || rd32(next) != 1u || rd32(old + 4u) || rd32(next + 4u) ||
        rd32(old + 0x38Cu) != Z52_VIDEO_FILE_TYPE_NRAW ||
        rd32(next + 0x38Cu) != Z52_VIDEO_FILE_TYPE_NRAW ||
        rd32(old + 0x37Cu) != rd32(next + 0x37Cu) ||
        rd32(old + 0x380u) != rd32(next + 0x380u)) return;
    uint32_t size = rd32(next + 0x37Cu);
    if (size != 4u && size != 6u) return;
    uint32_t want = og_requested_format(st, next);
    if (want == st->applied_format) {
        st->replan_mark = 0u;
        return;
    }
    /* The first native plan can precede patch activation. */
    if ((want >= Z52_NRAW_FMT_6K_16_9) != (size == 6u) ||
        (st->lv_applies && (st->applied_format >= Z52_NRAW_FMT_6K_16_9) != (size == 6u))) return;
    st->compare_format[cpu] = (uint8_t)(want + 1u);
}

void z52_og_compare_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    uint8_t mark = st->compare_format[cpu];
    st->compare_format[cpu] = 0u;
    if (!mark || (regs[0] & 1u) || mark == st->replan_mark || og_release_held() ||
        !og_in_movie_nraw(st) || rd32(FW_OG_LV_MODE_VA) == 7u ||
        rd32(FW_OG_LV_PHASE_VA) == 3u) return;
    st->replan_mark = mark;
    st->replan_requests++;
    regs[0] = 1u;
}

/* The view pass precedes the sensor-plan latch. Both the change mask
 * and the rectangle lookup must see the same requested aspect. */
static uint32_t og_monitor_open(volatile const z52_nraw_opengate_state_t *st) {
    uint32_t pending = st->pending_format;
    uint32_t kind = fmt_to_og_kind(pending ? pending - 1u : st->format_mode);
    return !st->og_sync_foreign && kind && kind == rd32(FW_OG_NRAW_SIZE_VA);
}

void z52_og_view_mask_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || !og_in_movie_nraw(st) ||
        !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) return;
    /* Native area override sets bit 3, shared by both window masks
     * (0x5d and 0x6e). Keep it pending until output 0 actually refreshes. */
    if (!og_release_held() && og_monitor_open(st) != st->window_og) regs[24] |= 8u;
}

void z52_og_window_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || (uint32_t)regs[0] != 0u ||
        (uint32_t)regs[1] != 1u) return;
    uint32_t open = og_in_movie_nraw(st) && z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) &&
                    og_monitor_open(st);
    if (open) {
        regs[1] = 0u;
        st->window_fixes++;
    }
    st->window_og = open;
}

/* AVC sample entry only. Match all 24 bytes of C1.20's three FX proxy
 * SPS variants, including copies in RAM. The MP4 stts supplies timing.
 * Replace only the source of the avcC copy, never the encoder buffer. */
void z52_og_proxy_sps_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    uint64_t src = regs[1];
    if ((uint32_t)regs[2] != 24u || !og_active_32_kind(st)) return;
    if (src != FW_OG_SPS_30_VA && src != FW_OG_SPS_25_VA &&
        src != FW_OG_SPS_24_VA && !dram_ptr_ok(src, 24u)) return;
    static const uint8_t sar_27_32[24] = {
        0x67,0x64,0x00,0x2a,0xac,0xd3,0x01,0xe0,0x08,0x9f,0x97,0xff,
        0x00,0x1b,0x00,0x20,0x6e,0x02,0x02,0x02,0x0f,0x1c,0x31,0x96
    };
    if (rbe32(src) != 0x6764002au || rbe32(src+4) != 0xacd301e0u ||
        rbe32(src+8) != 0x089f966eu || rbe32(src+12) != 0x02020280u) return;
    uint32_t a = rbe32(src+16), b = rbe32(src+20);
    if ((a == 0x0001f480u && (b == 0x00753042u || b == 0x005dc042u)) ||
        (a == 0x0001f400u && b == 0x0061a842u)) {
        regs[1] = (uint64_t)(uintptr_t)sar_27_32;
        st->proxy_fixes++;
    }
}

void z52_og_apply_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    uint64_t ctx = regs[0];
    if (!dram_ptr_ok(ctx, 0x390u)) return;
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    if (st->force_apply) return;
    uint32_t fmt = og_requested_format(st, ctx);
    if (rd32(ctx) == 1u && rd32(ctx + 0x38Cu) == Z52_VIDEO_FILE_TYPE_NRAW &&
        rd32(ctx + 0x37Cu) == 6u && fmt == Z52_NRAW_FMT_4K_16_9) st->plan_fallbacks++;
    og_apply_format(st, fmt);
    st->replan_mark = 0u;
    st->lv_applies++;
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
    nraw_og_sync_from_persist(st);
    st->quality_mode = mode;
    if (mode != Z52_NRAW_QUAL_NORMAL_15) {
        z52_gate_arm_from_menu();
    }
    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
    if (!z52_persist_try_set_field(Z52_PERSIST_NRAW_TIER_SHIFT, Z52_PERSIST_NRAW_TIER_MASK, mode)) {
        st->persist_failures++;
    }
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
    nraw_og_sync_from_persist(st);
    /* Manual selection wins over deferred restore. */
    __atomic_store_n(&st->restore_checked, 1u, __ATOMIC_RELEASE);
    st->format_mode = mode;
    if (mode != Z52_NRAW_FMT_4K_16_9) {
        z52_gate_arm_from_menu();
    }
    __atomic_store_n(&st->persist_loaded, 1u, __ATOMIC_RELEASE);
    /* The save snapshot is not the bank retained on a quick power cycle.
     * Publish the rate tag in the live bank too, even for a rate-only edit. */
    int dirty;
    uint32_t tag = og_restore_tag(mode, rd32(FW_OG_NRAW_RATE_VA));
    int tagged = z52_persist2_try_stage_field(
        Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, tag, &dirty);
    if (!z52_persist_try_flush_field(Z52_PERSIST_OPENGATE_SHIFT,
            Z52_PERSIST_OPENGATE_MASK, mode, dirty) || !tagged) {
        st->persist_failures++;
    }
    z52_nraw_opengate_tick();
}

/* ---- Native Frame size/frame rate (0x113) integration (z63patch-style unified list) ---- */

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

static const char *const k_fsfr_labels[9] = {
    "[FX 3:2] 6048x4032;  30p",
    "[FX 3:2] 6048x4032;  25p",
    "[FX 3:2] 6048x4032;  24p",
    "[FX] 6048x3402;  30p",
    "[FX] 6048x3402;  25p",
    "[FX] 6048x3402;  24p",
    "[FX 3:2] 4032x2688;  30p",
    "[FX 3:2] 4032x2688;  25p",
    "[FX 3:2] 4032x2688;  24p",
};

static uint32_t fsfr_slot_for_idx(uint32_t i) {
    if (i < 3u) return Z52_SLOT_FSFR_32_BASE + i;
    if (i < 6u) return Z52_SLOT_FSFR_6K_BASE + (i - 3u);
    return Z52_SLOT_FSFR_32_BASE + (i - 3u);
}

uint64_t z52_fsfr_entry(void *window) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    st->fsfr_entry_cnt++;

    uint32_t vft = fw_prop_get(FW_PROP_VIDEO_FILE_TYPE);
    if (vft == Z52_VIDEO_FILE_TYPE_NRAW) {
        for (uint32_t i = 0u; i < 9u; i++) {
            z52_menu_set_label(k_fsfr_labels[i], fsfr_slot_for_idx(i));
        }
    }

    uint64_t ret = fw_fsfr_entry(window);
    if (vft != Z52_VIDEO_FILE_TYPE_NRAW) {
        return ret;
    }

    /* Unhide & bind the 9 custom-labeled FX rows:
     *   0x2FEE..0x2FF0 (6K 3:2 OpenGate), 0x305E..0x3060 (6K 16:9), 0x2FF5..0x2FF7 (4K 3:2 OpenGate).
     *   Stock 4K 16:9 (0x3063..0x3065) and DX 4K (0x3066..0x306C) remain natively visible. */
    static const uint32_t k_fsfr_items[9] = {
        0x2FEEu, 0x2FEFu, 0x2FF0u,
        0x305Eu, 0x305Fu, 0x3060u,
        0x2FF5u, 0x2FF6u, 0x2FF7u,
    };
    for (uint32_t i = 0u; i < 9u; i++) {
        show_and_enable_item(window, k_fsfr_items[i], 0u);
        void *rw = fw_widget_find(k_fsfr_items[i], (uint8_t *)window + 0x18);
        if (rw) {
            fw_text_bind(rw, fsfr_slot_for_idx(i));
        }
    }

    /* When an [FX 3:2] OpenGate format is active, move the stock checkmark & cursor
     * from the 16:9 twin row onto the matching [FX 3:2] twin row (matches z63patch ENT). */
    uint32_t fmt  = z52_nraw_format_menu_get();
    uint32_t sz   = fw_prop_get(FW_PROP_NRAW_SIZE);
    uint32_t rate = fw_prop_get(FW_PROP_NRAW_RATE);
    if (rate >= 6u && rate <= 8u) {
        uint32_t ridx = rate - 6u; /* 0=30p, 1=25p, 2=24p */
        if (sz == 6u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
            fw_set_mark(window, 0x305Eu + ridx, 0u);
            if (fw_entry_guard() != 1u) {
                fw_set_cursor(window, 0x2FEEu + ridx);
            }
            fw_set_mark(window, 0x2FEEu + ridx, 1u);
        } else if (sz == 4u && fmt == Z52_NRAW_FMT_4K_3_2_OG) {
            fw_set_mark(window, 0x3063u + ridx, 0u);
            if (fw_entry_guard() != 1u) {
                fw_set_cursor(window, 0x2FF5u + ridx);
            }
            fw_set_mark(window, 0x2FF5u + ridx, 1u);
        }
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
    uint32_t row = (uint32_t)rd16(w + 0x32ULL) + (uint32_t)rd16(w + 0x58ULL);

    uint32_t next_fmt = Z52_NRAW_FMT_4K_16_9;
    if (row >= 70u && row <= 72u) {
        next_fmt = Z52_NRAW_FMT_6K_3_2_OG;  /* [FX 3:2] 6048x4032; 30/25/24p (size=6) */
    } else if (row >= 75u && row <= 77u) {
        next_fmt = Z52_NRAW_FMT_6K_16_9;    /* [FX]     6048x3402; 30/25/24p (size=6) */
    } else if (row >= 82u && row <= 84u) {
        next_fmt = Z52_NRAW_FMT_4K_3_2_OG;  /* [FX 3:2] 4032x2688; 30/25/24p (size=4) */
    } else {
        next_fmt = Z52_NRAW_FMT_4K_16_9;    /* [FX] 4K 16:9 (87..89) or [DX] 4K (95..101) */
    }

    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    nraw_og_sync_from_persist(st);
    if (next_fmt != Z52_NRAW_FMT_4K_16_9) z52_gate_arm_from_menu();
    /* Cancel deferred restore before the stock OK handler. */
    __atomic_store_n(&st->restore_checked, 1u, __ATOMIC_RELEASE);
    st->pending_format = next_fmt + 1u;
    __asm__ volatile("dmb ish" ::: "memory");
    fw_fsfr_ok(nav);
    st->format_mode = next_fmt;
    st->pending_format = 0u;
    z52_nraw_format_menu_pick(next_fmt);
}

/* ---- Hook 1: Movie plan-type chooser (0x4103BB48: b 0x4103E540) ---- */
/*
 * Disassembly-verified Z5 II C1.20 0x4103E540(x0 = movie state):
 *   [x0 + 0x38C] == 6 (N-RAW) && [x0 + 0x37C] == 6 (6K FX N-RAW):
 *   Stock Z5 II rejects size == 6 via `and w8, w1, #~1; cmp w8, #4; b.ne 0x4103e5a0`
 *   and falls back to plan type 3 (1138-row FHD binning).
 *   Returning plan type 6 (or 9 when [x0+0x0C] != 0) routes all 34 callers of 0x4103BAE0
 *   into Z5 II's native 6064x3432 REC6 6K sensor/ISP/size path!
 */
void z52_og_plan_type_mov_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t fmt = og_effective_format(st);
    if (fmt != Z52_NRAW_FMT_6K_16_9 && fmt != Z52_NRAW_FMT_6K_3_2_OG) {
        return;
    }
    st->saved_plan_type_ctx[nraw_og_cpu_slot()] = regs[0];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_plan_type_mov_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t ctx = st->saved_plan_type_ctx[cpu];
    st->saved_plan_type_ctx[cpu] = 0ULL;
    if (!dram_ptr_ok(ctx, 0x390ULL)) {
        return;
    }
    uint32_t fmt = og_effective_format(st);
    if (fmt != Z52_NRAW_FMT_6K_16_9 && fmt != Z52_NRAW_FMT_6K_3_2_OG) {
        return;
    }
    uint32_t plan = og_6k_plan(ctx);
    if ((uint32_t)regs[0] == 3u && plan) {
        regs[0] = plan;
        st->plan_type_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 2: Sensor plan selector (0x4103B3BC BL & 0x4103AEB4 B-tail -> 0x4103D000) ---- */
/*
 * Disassembly-verified Z5 II C1.20 0x4103D000 jump table 0x0A02BB21D0:
 *   area == 4 && (type == 6 || type == 9)   -> 6K REC6 (0x0A029842B8)
 *   area == 4 && (type == 11 || type == 13) -> 4K REC4 (0x0A029844D4)
 */
static uint32_t og_plan_path(uint64_t spec) {
    if (!dram_ptr_ok(spec, 0x10ULL)) {
        return 0u;
    }
    uint32_t t    = rd32(spec + 0x0ULL);
    uint32_t area = rd32(spec + 0x4ULL);
    if (area != 4u) {
        return 0u;
    }
    if (t == 6u || t == 9u) {
        return 6u;
    }
    if (t == 11u || t == 13u) {
        return 4u;
    }
    return 0u;
}

void z52_og_plan_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    if (og_active_32_kind(st) != 0u) {
        st->saved_plan_spec[nraw_og_cpu_slot()] = regs[2];
        __asm__ volatile("dmb ishst" ::: "memory");
    }
}

void z52_og_plan_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = nraw_og_cpu_slot();
    uint64_t spec = st->saved_plan_spec[cpu];
    st->saved_plan_spec[cpu] = 0ULL;

    uint32_t kind = og_active_32_kind(st);
    uint32_t path = og_plan_path(spec);

    /* Only the applier owns shared geometry. A late query must not swap it back. */
    if (!kind || st->og_synced_kind != kind || st->og_sync_foreign ||
        (path != kind && !st->force_apply)) {
        return;
    }

    uint64_t rec = regs[0];
    if (kind == 6u && rec == FW_OG_REC6_VA) {
        if (rd16(FW_OG_REC6_VA + 6ULL) == 6064u &&
            og_row_mixed(FW_OG_REC6_VA + 0x002ULL) &&
            og_row_mixed(FW_OG_REC6_VA + 0x19EULL) &&
            og_row_mixed(FW_OG_REC6_VA + 0x1F4ULL) &&
            og_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
            wr16(FW_OG_REC6_VA + 0x002ULL, 4040u);
            wr16(FW_OG_REC6_VA + 0x19EULL, 4040u);
            wr16(FW_OG_REC6_VA + 0x1F4ULL, 4040u);
            og_copy_block16(FW_OG_REC6_VA + 0x202ULL, FW_OG_BLOCK_OPEN_VA);
            st->hook_hits++;
        }
    } else if (kind == 4u && rec == FW_OG_REC4_VA) {
        if (og_block_mixed(FW_OG_REC4_VA + 0x202ULL)) {
            wr16(FW_OG_REC4_VA + 0x002ULL, 4038u);
            wr16(FW_OG_REC4_VA + 0x19EULL, 4038u);
            wr16(FW_OG_REC4_VA + 0x1F4ULL, 2692u);
            og_copy_block16(FW_OG_REC4_VA + 0x202ULL, FW_OG_BLOCK_OPEN_VA);
            st->hook_hits++;
        }
    }
}

/* ---- Hook 3: Dims query race-fix (5 BL callers -> 0x4103B37C, matches z63patch::g10_dims) ---- */
void z52_og_dims_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) != 6u) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_dims_spec[cpu] = regs[0];
    st->saved_dims_out[cpu]  = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_dims_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = nraw_og_cpu_slot();
    uint64_t spec = st->saved_dims_spec[cpu];
    uint64_t out  = st->saved_dims_out[cpu];
    st->saved_dims_spec[cpu] = 0ULL;
    st->saved_dims_out[cpu]  = 0ULL;

    if ((uint32_t)regs[0] == 0u || og_active_32_kind(st) != 6u) {
        return;
    }
    if (!dram_ptr_ok(out, 4ULL) || (out & 1ULL) != 0ULL) {
        return;
    }
    if (og_plan_path(spec) != 6u && st->force_apply == 0u) {
        return;
    }
    if (rd16(out) == 6064u && rd16(out + 2ULL) == 3432u) {
        wr16(out + 2ULL, 4040u);
        st->dims_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 4: Sensor setup memcpy race-fix (0x4108ADC0 -> fw_memcpy, matches z63patch::g10_sens) ---- */
void z52_og_sens_copy_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) == 0u) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_sens_dst[cpu] = regs[0];
    st->saved_sens_src[cpu] = regs[1];
    st->saved_sens_len[cpu] = (uint32_t)regs[2];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_sens_copy_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t dst = st->saved_sens_dst[cpu];
    uint64_t src = st->saved_sens_src[cpu];
    uint32_t len = st->saved_sens_len[cpu];
    st->saved_sens_dst[cpu] = 0ULL;
    st->saved_sens_src[cpu] = 0ULL;
    st->saved_sens_len[cpu] = 0u;

    uint32_t kind = og_active_32_kind(st);
    if (kind == 0u || dst != FW_OG_SENS_COPY2_VA || len != FW_OG_SENS_COPY2_LEN) {
        return;
    }
    if (kind == 6u && src == FW_OG_REC6_VA + 0x19CULL) {
        if (rd16(FW_OG_SENS_COPY1_VA + 6ULL) == 6064u &&
            og_row_mixed(FW_OG_SENS_COPY1_VA + 2ULL) &&
            og_row_mixed(FW_OG_SENS_COPY2_VA + 2ULL) &&
            og_row_mixed(FW_OG_SENS_COPY2_VA + 0x58ULL) &&
            og_block_mixed(FW_OG_SENS_COPY2_VA + 0x66ULL)) {
            wr16(FW_OG_SENS_COPY1_VA + 2ULL, 4040u);
            wr16(FW_OG_SENS_COPY2_VA + 2ULL, 4040u);
            wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 4040u);
            og_copy_block16(FW_OG_SENS_COPY2_VA + 0x66ULL, FW_OG_BLOCK_OPEN_VA);
            st->sens_fixes++;
            st->hook_hits++;
        }
    } else if (kind == 4u && src == FW_OG_REC4_VA + 0x19CULL) {
        if (og_block_mixed(FW_OG_SENS_COPY2_VA + 0x66ULL)) {
            uint16_t c1_r = rd16(FW_OG_SENS_COPY1_VA + 2ULL);
            uint16_t c2_r = rd16(FW_OG_SENS_COPY2_VA + 2ULL);
            uint16_t c2_o = rd16(FW_OG_SENS_COPY2_VA + 0x58ULL);
            if (c1_r == 3432u || c1_r == 4038u) wr16(FW_OG_SENS_COPY1_VA + 2ULL, 4038u);
            if (c2_r == 3432u || c2_r == 4038u) wr16(FW_OG_SENS_COPY2_VA + 2ULL, 4038u);
            if (c2_o == 2288u || c2_o == 2692u) wr16(FW_OG_SENS_COPY2_VA + 0x58ULL, 2692u);
            og_copy_block16(FW_OG_SENS_COPY2_VA + 0x66ULL, FW_OG_BLOCK_OPEN_VA);
            st->sens_fixes++;
            st->hook_hits++;
        }
    }
}

/* ---- Hook 5: Size function (~0x4103D4F4) 6K & 4K register-preserving tail B hooks ---- */
/*
 * Disassembly-verified Z5 II C1.20 straight-line blocks (zero mid-block targets, dead NZCV):
 *   6K branch (0x4103D614..0x4103D638 -> b 0x4103DB28):
 *     w20 = 3432 -> 4040, w14 = 14 -> 4, w16 = 3402 -> 4032
 *   4K branch (0x4103D698..0x4103D6C8 -> b 0x4103E070):
 *     w23 = 3432 -> 4040, w20 = 2288 -> 2692, w16 = 2268 -> 2688
 */
void z52_og_size_6k_tail(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) != 6u) {
        return;
    }
    regs[20] = 4040ULL; /* w20: readout rows 3432 -> 4040 */
    regs[14] = 4ULL;    /* w14: 6K top offset  14 -> 4 */
    regs[16] = 4032ULL; /* w16: 6K active rows 3402 -> 4032 */
    st->size_fixes++;
    st->hook_hits++;
}

void z52_og_size_4k_tail(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) != 4u) {
        return;
    }
    regs[23] = 4040ULL; /* w23: sensor raw rows 3432 -> 4040 */
    regs[20] = 2692ULL; /* w20: 4K reduced rows 2288 -> 2692 */
    regs[16] = 2688ULL; /* w16: 4K active rows  2268 -> 2688 */
    st->size_fixes++;
    st->hook_hits++;
}

/* ---- Hook 6: Sensor-mode classifier (17 BL callers -> 0x41143EEC) ---- */
/*
 * Disassembly-verified Z5 II C1.20 0x41143EEC (jump table 0x0A02BB46D0):
 *   type [x0] == 5 -> 0x41143FCC:
 *     sub w9, [x0+4], #3; cmp w9, #4; b.hs 0x41143ffc (mov w0, #9; ret)
 *   On Z5 II, FX movie area is 2 -> returns 9 (FX 16:9 movie); 3:2 photo mode is 8!
 *   (Note: Z6 III had 10 -> 8 because its area indices were shifted +1.)
 */
void z52_og_cls_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) == 0u) {
        return;
    }
    st->saved_cls_in[nraw_og_cpu_slot()] = regs[0];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_cls_after(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t in  = st->saved_cls_in[cpu];
    st->saved_cls_in[cpu] = 0ULL;

    if (og_active_32_kind(st) == 0u || (uint32_t)regs[0] != 9u || !dram_ptr_ok(in, 8ULL)) {
        return;
    }
    if (rd32(in + 0x0ULL) == 5u && (rd32(in + 0x4ULL) - 3u) >= 4u) {
        regs[0] = 8ULL;
        st->cls_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 7: N-RAW TENC frame budget ring-slot cap (2 BL callers -> 0x40E550DC) ---- */
/*
 * PASS-safe ring-slot cap (matches z63patch::og_budget_cap):
 *   - Request type [req + 0x00] MUST be 10 (movie N-RAW; never touches still HE type 12!).
 *   - Primary buffer ([req+0x30] != 0) dims at +0x1A/+0x1C; else secondary ([req+0x80] != 0) at +0x78/+0x7A.
 *   - Factor index at [req + 0xB8], table FW_OG_TENC_FACTOR_TBL1_VA (0x0A02AF5310).
 *   - If received dims satisfy og_dims_open(w, h) and rounded-up budget > 7,763,456 B,
 *     caps factor index to 8 (2.5 bpp = 7,650,816 B at 6060x4040).
 */
void z52_og_budget_before(uint64_t *regs) {
    uint64_t req = regs[0];
    if (!dram_ptr_ok(req, 0xC0ULL)) {
        return;
    }
    if (rd32(req + 0x00ULL) != FW_OG_NRAW_BUDGET_TYPE) {
        return; /* Movie N-RAW only; never alter still HE (type 12) */
    }
    uint32_t w = 0u, h = 0u;
    if (rd64(req + 0x30ULL) != 0ULL) {
        w = rd16(req + 0x1AULL);
        h = rd16(req + 0x1CULL);
    } else if (rd64(req + 0x80ULL) != 0ULL) {
        w = rd16(req + 0x78ULL);
        h = rd16(req + 0x7AULL);
    } else {
        return;
    }
    if (!og_dims_open(w, h)) {
        return;
    }
    uint32_t idx = rd32(req + 0xB8ULL);
    if (idx > 8u) {
        return;
    }
    uint64_t factor = (uint64_t)rd32(FW_OG_TENC_FACTOR_TBL1_VA + 4ULL * (uint64_t)idx);
    uint64_t bytes  = ((factor * (uint64_t)w * (uint64_t)h) / 80ULL + 511ULL) & ~511ULL;
    if (bytes > FW_OG_RING_SLOT_BYTES) {
        wr32(req + 0xB8ULL, FW_OG_HIGH_INDEX_6K);
        volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
        if (st->magic == Z52_NRAW_OG_MAGIC) {
            st->budget_caps++;
            st->hook_hits++;
        }
    }
}

/* ---- Hook 8: NRAW container header box fixer (2 BL callers -> 0x4107C468) ---- */
/*
 * Matches z63patch::g10_nraw_header:
 *   When w0 == 4, 0x4107C468 fills a 0x400-byte NRAW box at [x3+0x18] (size [x3+0x20]).
 *   Walks NRAW -> NRFM(12) -> NRFH -> NRMT tags:
 *     0x01100101 (coded rows: 3410 -> 4040 / 2276 -> 2692)
 *     0x0190000B (margins [L,R,T,B]: 4K [4,4,4,4] -> [4,4,2,2]; 6K already [6,6,4,4])
 *     0x02000001 (IFD tag 0x45 (x,y,w,h): 6K active rows 3402 -> 4032; 4K y 4 -> 2, active rows 2268 -> 2688)
 */
#define OG_FOURCC(a, b, c, d) \
    (((uint32_t)(a) << 24) | ((uint32_t)(b) << 16) | ((uint32_t)(c) << 8) | (uint32_t)(d))

static uint32_t og_ifd_type_size(uint32_t type) {
    if (type == 1u || type == 2u || type == 6u || type == 7u) return 1u;
    if (type == 3u || type == 8u) return 2u;
    if (type == 4u || type == 9u || type == 11u) return 4u;
    if (type == 5u || type == 10u || type == 12u) return 8u;
    return 0u;
}

static uint64_t og_find_ifd_45(uint64_t v, uint32_t n) {
    if (n < 3u || rd8(v) != 0u || rd8(v + 1ULL) != (uint8_t)'I' || rd8(v + 2ULL) != (uint8_t)'I') {
        return 0ULL;
    }
    uint64_t at  = v + 3ULL;
    uint64_t end = v + (uint64_t)n;
    uint64_t ifd = 0ULL;
    for (uint32_t step = 0u; step < 16u && at < end; step++) {
        if (end - at < 8ULL) {
            return 0ULL;
        }
        uint32_t tag   = rle16_u(at);
        uint32_t type  = rle16_u(at + 2ULL);
        uint32_t count = rle32_u(at + 4ULL);
        uint32_t sz    = og_ifd_type_size(type);
        if (sz == 0u || count > 0x400u || (uint64_t)count * (uint64_t)sz > end - at - 8ULL) {
            return 0ULL;
        }
        if (tag == 0x45u) {
            if (ifd != 0ULL || type != 3u || count != 4u) {
                return 0ULL;
            }
            ifd = at + 8ULL;
        }
        at += 8ULL + (uint64_t)count * (uint64_t)sz;
    }
    return (at == end) ? ifd : 0ULL;
}

static uint32_t og_nraw_header_fix(uint64_t buf, uint32_t kind) {
    if (!dram_ptr_ok(buf, 0x400ULL)) {
        return 0u;
    }
    /* The box spans the header plus the JPEG XS payload. Only the first
     * 1024 bytes are in this buffer, irrespective of the declared size. */
    uint32_t total = rbe32(buf);
    if (total < 0x400u || total > FW_OG_RING_SLOT_BYTES ||
        rbe32(buf + 4ULL) != OG_FOURCC('N', 'R', 'A', 'W')) {
        return 0u;
    }
    if (rbe32(buf + 8ULL) != 12u || rbe32(buf + 12ULL) != OG_FOURCC('N', 'R', 'F', 'M')) {
        return 0u;
    }
    uint32_t fh = rbe32(buf + 0x14ULL);
    if (rbe32(buf + 0x18ULL) != OG_FOURCC('N', 'R', 'F', 'H') || fh < 8u || fh > 0x400u - 0x14u) {
        return 0u;
    }

    uint64_t at    = buf + 0x1CULL;
    uint64_t end   = buf + 0x14ULL + (uint64_t)fh;
    uint64_t rows  = 0ULL;
    uint64_t ratio = 0ULL;
    uint64_t ifd   = 0ULL;
    uint32_t seen  = 0u;

    for (uint32_t step = 0u; step < 24u && at < end; step++) {
        if (end - at < 8ULL) {
            return 0u;
        }
        uint32_t sz = rbe32(at);
        if (sz < 8u || (uint64_t)sz > end - at) {
            return 0u;
        }
        if (rbe32(at + 4ULL) == OG_FOURCC('N', 'R', 'M', 'T')) {
            if (sz < 12u) {
                return 0u;
            }
            uint32_t tag = rbe32(at + 8ULL);
            uint32_t n   = sz - 12u;
            uint64_t v   = at + 12ULL;
            if (tag == 0x01100101u) {
                if ((seen & 1u) || n != 5u) return 0u;
                seen |= 1u;
                rows = v;
            } else if (tag == 0x0190000Bu) {
                if ((seen & 2u) || n != 5u) return 0u;
                seen |= 2u;
                ratio = v;
            } else if (tag == 0x02000001u) {
                if (seen & 4u) return 0u;
                seen |= 4u;
                ifd = og_find_ifd_45(v, n);
                if (ifd == 0ULL) return 0u;
            }
        }
        at += (uint64_t)sz;
    }
    if (at != end || seen != 7u) {
        return 0u;
    }

    uint32_t h = ((uint32_t)rd8(rows + 3ULL) << 8) | (uint32_t)rd8(rows + 4ULL);
    uint32_t a = (uint32_t)rd8(ratio + 1ULL);
    uint32_t ok = (rd8(rows) == 0u && rd8(rows + 1ULL) == 0u && rd8(rows + 2ULL) == 0u &&
                   rd8(ratio) == 0u && rd8(ratio + 2ULL) == a &&
                   rd8(ratio + 3ULL) == 4u && rd8(ratio + 4ULL) == 4u &&
                   rle16_u(ifd + 2ULL) == 4u) ? 1u : 0u;
    if (kind == 6u) {
        ok &= (h == 3410u && a == 6u &&
               rle16_u(ifd) == 6u && rle16_u(ifd + 4ULL) == 6048u && rle16_u(ifd + 6ULL) == 3402u) ? 1u : 0u;
    } else if (kind == 4u) {
        ok &= (h == 2276u && a == 4u &&
               rle16_u(ifd) == 4u && rle16_u(ifd + 4ULL) == 4032u && rle16_u(ifd + 6ULL) == 2268u) ? 1u : 0u;
    } else {
        ok = 0u;
    }
    if (!ok) {
        return 0u;
    }

    uint32_t open_coded  = (kind == 6u) ? 4040u : 2692u;
    uint32_t open_active = (kind == 6u) ? 4032u : 2688u;
    wr8(rows + 3ULL, (uint8_t)(open_coded >> 8));
    wr8(rows + 4ULL, (uint8_t)(open_coded & 0xFFu));
    if (kind == 4u) {
        wr8(ratio + 3ULL, 2u);
        wr8(ratio + 4ULL, 2u);
        wle16_u(ifd + 2ULL, 2u);
    }
    wle16_u(ifd + 6ULL, open_active);
    return kind;
}

void z52_og_nraw_header_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_active_32_kind(st) == 0u) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_nraw_hdr_mode[cpu] = (uint32_t)regs[0];
    st->saved_nraw_hdr_out[cpu]  = regs[3];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_nraw_header_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu  = nraw_og_cpu_slot();
    uint32_t mode = st->saved_nraw_hdr_mode[cpu];
    uint64_t out  = st->saved_nraw_hdr_out[cpu];
    st->saved_nraw_hdr_mode[cpu] = 0u;
    st->saved_nraw_hdr_out[cpu]  = 0ULL;

    uint32_t kind = og_active_32_kind(st);
    if (kind == 0u || mode != 4u || !dram_ptr_ok(out, 0x28ULL)) {
        return;
    }
    uint64_t buf = rd64(out + 0x18ULL);
    uint32_t sz  = rd32(out + 0x20ULL);
    if (sz == 0x400u && og_nraw_header_fix(buf, kind) != 0u) {
        st->hdr_fixes++;
        st->hook_hits++;
    }
}

/* ---- Hook 9: N-RAW high/normal rate-row copies ---- */
static uint64_t scale_rate_bps(
    uint64_t stock_bps,
    uint32_t stock_w, uint32_t stock_h,
    uint32_t new_w, uint32_t new_h,
    uint32_t stock_factor, uint32_t tenc_factor) {
    if (stock_bps == 0ULL) {
        return 0ULL;
    }
    uint64_t stock_px = (uint64_t)stock_w * (uint64_t)stock_h;
    uint64_t new_px   = (uint64_t)new_w * (uint64_t)new_h;
    if (stock_px == 0ULL) {
        return stock_bps;
    }
    uint64_t kbps = stock_bps / 1000ULL;
    uint64_t denom = stock_px * stock_factor;
    uint64_t scaled_kbps = (kbps * new_px * (uint64_t)tenc_factor + (denom >> 1u)) / denom;
    return scaled_kbps * 1000ULL;
}

void z52_nraw_rate_row_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_rate_row_ptr[cpu] = 0ULL;
    if (!og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) ||
        !dram_ptr_ok(regs[0], 16u)) return;
    /* The native indexer selects High (0) or Normal (1) at request +12. */
    uint32_t normal = rd32(regs[0] + 12u);
    if (normal > 1u) return;
    st->rate_normal[cpu] = (uint8_t)normal;
    st->saved_rate_row_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_nraw_rate_row_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) return;
    uint32_t cpu = nraw_og_cpu_slot();
    uint64_t row_va = st->saved_rate_row_ptr[cpu];
    st->saved_rate_row_ptr[cpu] = 0ULL;
    if (!dram_ptr_ok(row_va, sizeof(z52_nraw_rate_row_t)) || (row_va & 7u) ||
        !og_in_movie_nraw(st) || !z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW)) return;

    volatile z52_nraw_rate_row_t *row = (volatile z52_nraw_rate_row_t *)(uintptr_t)row_va;
    uint32_t fmt = og_effective_format(st);
    uint16_t w, h;
    format_to_coded_dims(fmt, &w, &h);
    uint16_t stock_h = w == 6060u ? 3410u : 2276u;
    if (row->flags != 1u || row->width != w || row->height != stock_h ||
        !row->bits_per_second) return;
    /* Only Normal uses the adjustable factor. High is capped for 6K OG. */
    uint32_t normal = st->rate_normal[cpu];
    uint32_t stock = normal ? 15u : 30u;
    uint32_t fac = normal ? st->applied_tenc_factor :
                   (fmt == Z52_NRAW_FMT_6K_3_2_OG ? 25u : 30u);
    if (h == stock_h && fac == stock) return;
    row->height = h;
    row->bits_per_second = scale_rate_bps(row->bits_per_second, w, stock_h, w, h, stock, fac);
    st->hook_hits++;
}

/* ---- Hook 10-12: Geometry leaves (0x4103E994, 0x4103E934, 0x4103E8C0) ---- */
/*
 * Disassembly-verified Z5 II C1.20 FX N-RAW leaf predicate:
 *   [in + 0x00] == 0, [in + 0x14] == 1, [in + 0x24] in 3..4, [in + 0x04] == 2 (FX movie area!)
 */
static inline uint32_t og_z52_leaf_nraw_fx(uint64_t in_va, uint32_t fmt) {
    if (!dram_ptr_ok(in_va, 0x28ULL)) {
        return 0u;
    }
    uint32_t size = fmt == Z52_NRAW_FMT_4K_3_2_OG ? 4u : 6u;
    return (rd8(in_va) == 0u && rd32(in_va + 0x20u) == size &&
            rd32(in_va + 0x14ULL) == 1u &&
            (rd32(in_va + 0x24ULL) - 3u) <= 1u &&
            rd32(in_va + 0x04ULL) == 2u) ? 1u : 0u;
}

void z52_og_active_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_effective_format(st) == Z52_NRAW_FMT_4K_16_9) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_active_in[cpu]       = regs[0];
    st->saved_active_geom_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_active_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t in_va  = st->saved_active_in[cpu];
    uint64_t out_va = st->saved_active_geom_ptr[cpu];
    st->saved_active_in[cpu]       = 0ULL;
    st->saved_active_geom_ptr[cpu] = 0ULL;

    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 || !dram_ptr_ok(out_va, 4ULL) || (out_va & 1ULL) != 0ULL) {
        return;
    }
    if (!st->force_apply && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va, fmt))) {
        return;
    }

    uint16_t cur_w = rd16(out_va);
    uint16_t cur_h = rd16(out_va + 2ULL);
    if (cur_w == 4032u && cur_h == 2268u) {
        uint32_t new_w = 4032u, new_h = 2268u;
        format_to_dims(fmt, &new_w, &new_h);
        wr16(out_va, (uint16_t)new_w);
        wr16(out_va + 2ULL, (uint16_t)new_h);
        st->hook_hits++;
    } else if (cur_w == 3466u && cur_h == 2268u) {
        if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
            wr16(out_va + 2ULL, 2688u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_16_9) {
            wr16(out_va, 5200u);
            wr16(out_va + 2ULL, 3402u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
            wr16(out_va, 5200u);
            wr16(out_va + 2ULL, 4032u);
            st->hook_hits++;
        }
    } else if (cur_w == 6048u && cur_h == 3402u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        wr16(out_va + 2ULL, 4032u);
        st->hook_hits++;
    }
}

void z52_og_coded_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_effective_format(st) == Z52_NRAW_FMT_4K_16_9) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_coded_in[cpu]       = regs[0];
    st->saved_coded_geom_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_coded_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t in_va  = st->saved_coded_in[cpu];
    uint64_t out_va = st->saved_coded_geom_ptr[cpu];
    st->saved_coded_in[cpu]       = 0ULL;
    st->saved_coded_geom_ptr[cpu] = 0ULL;

    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 || !dram_ptr_ok(out_va, 4ULL) || (out_va & 1ULL) != 0ULL) {
        return;
    }
    if (!st->force_apply && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va, fmt))) {
        return;
    }

    uint16_t cur_w = rd16(out_va);
    uint16_t cur_h = rd16(out_va + 2ULL);
    if (cur_w == 4040u && cur_h == 2276u) {
        uint16_t new_w = 4040u, new_h = 2276u;
        format_to_coded_dims(fmt, &new_w, &new_h);
        wr16(out_va, new_w);
        wr16(out_va + 2ULL, new_h);
        st->hook_hits++;
    } else if (cur_w == 6060u && cur_h == 3410u && fmt == Z52_NRAW_FMT_6K_3_2_OG) {
        wr16(out_va + 2ULL, 4040u);
        st->hook_hits++;
    }
}

void z52_og_reduced_geom_before(uint64_t *regs) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC || og_effective_format(st) == Z52_NRAW_FMT_4K_16_9) {
        return;
    }
    uint32_t cpu = nraw_og_cpu_slot();
    st->saved_reduced_in[cpu]       = regs[0];
    st->saved_reduced_geom_ptr[cpu] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_og_reduced_geom_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t in_va  = st->saved_reduced_in[cpu];
    uint64_t out_va = st->saved_reduced_geom_ptr[cpu];
    st->saved_reduced_in[cpu]       = 0ULL;
    st->saved_reduced_geom_ptr[cpu] = 0ULL;

    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 || !dram_ptr_ok(out_va, 4ULL) || (out_va & 1ULL) != 0ULL) {
        return;
    }
    if (!st->force_apply && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va, fmt))) {
        return;
    }

    /* Guarantee sensor readout >= active geometry so (sensor - active) >> 1 never underflows */
    uint16_t cur_w = rd16(out_va);
    uint16_t cur_h = rd16(out_va + 2ULL);
    if (cur_w == 4040u && cur_h == 2288u) {
        if (fmt == Z52_NRAW_FMT_4K_3_2_OG) {
            wr16(out_va, 4040u);
            wr16(out_va + 2ULL, 2692u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_16_9) {
            wr16(out_va, 6064u);
            wr16(out_va + 2ULL, 3432u);
            st->hook_hits++;
        } else if (fmt == Z52_NRAW_FMT_6K_3_2_OG) {
            wr16(out_va, 6064u);
            wr16(out_va + 2ULL, 4040u);
            st->hook_hits++;
        }
    } else if (cur_w == 6064u && cur_h == 3432u &&
               (fmt == Z52_NRAW_FMT_4K_3_2_OG || fmt == Z52_NRAW_FMT_6K_3_2_OG)) {
        wr16(out_va + 2ULL, 4040u);
        st->hook_hits++;
    }
}
