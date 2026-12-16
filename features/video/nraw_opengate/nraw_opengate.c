#include "nraw_opengate.h"
#include "z52_menu_kit.h"
#include "z52_nraw_vft_fsfr_gen.h"

typedef uint64_t (*nctg_fn_t)(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

/* ---- Low-level DRAM & atomic helpers (100% pure-RO) ---- */

static inline uint32_t dram_ptr_ok(uint64_t va, uint64_t len) {
    return (va >= FW_DRAM_BASE && va <= FW_DRAM_LIMIT - len) ? 1u : 0u;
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

/* Bounded 16-bit CAS (64 attempts, matches z63patch::og_cas16): returns 1 if stored. */
static uint32_t og_cas16(uint64_t va, uint32_t old_v, uint32_t new_v) {
#ifdef __aarch64__
    uint32_t v = 0u, s = 0u, t = 0u, r = 0u;
    __asm__ volatile(
        "mov %w[t], #64\n"
        "1: ldaxrh %w[v], [%[a]]\n"
        "cmp %w[v], %w[o]\n"
        "b.ne 3f\n"
        "stlxrh %w[s], %w[n], [%[a]]\n"
        "cbz %w[s], 2f\n"
        "subs %w[t], %w[t], #1\n"
        "b.ne 1b\n"
        "3: clrex\n"
        "mov %w[r], #0\n"
        "b 4f\n"
        "2: mov %w[r], #1\n"
        "4:\n"
        : [v] "=&r"(v), [s] "=&r"(s), [t] "=&r"(t), [r] "=&r"(r)
        : [a] "r"(va), [o] "r"(old_v & 0xFFFFu), [n] "r"(new_v & 0xFFFFu)
        : "memory", "cc"
    );
    return r;
#else
    if (rd16(va) == (uint16_t)old_v) {
        wr16(va, (uint16_t)new_v);
        return 1u;
    }
    return 0u;
#endif
}

/* Swap a u16 .data word only between its verified stock & open values (returns 1 if foreign). */
static uint32_t og_swap16(uint64_t va, uint32_t stock_v, uint32_t open_v, uint32_t enable) {
    uint32_t want  = enable ? open_v : stock_v;
    uint32_t other = enable ? stock_v : open_v;
    uint32_t cur   = (uint32_t)rd16(va);
    if (cur == want) {
        return 0u;
    }
    if (cur == other && og_cas16(va, other, want)) {
        return 0u;
    }
    return ((uint32_t)rd16(va) == want) ? 0u : 1u;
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

/* Effective format while in Movie + N-RAW (zero race window on Photo -> Video lever flip). */
static uint32_t og_effective_format(volatile const z52_nraw_opengate_state_t *st) {
    if (st->magic != Z52_NRAW_OG_MAGIC || !og_in_movie_nraw(st)) {
        return Z52_NRAW_FMT_4K_16_9;
    }
    uint32_t fmt = st->applied_format;
    if (fmt == Z52_NRAW_FMT_4K_16_9 &&
        z52_feature_enabled(Z52_FEAT_OPENGATE_NRAW) &&
        st->format_mode <= Z52_NRAW_FMT_6K_3_2_OG) {
        fmt = st->format_mode;
    }
    if (st->force_apply == 0u) {
        /* Respect stock N-RAW size slot (0x05000F4E): 5 = DX 4K (never open-gate), 4 = FX 4K, 6 = FX 6K */
        uint32_t sz = rd32(FW_OG_NRAW_SIZE_VA);
        if (sz == 5u) {
            return Z52_NRAW_FMT_4K_16_9;
        }
        if (sz == 6u && (fmt == Z52_NRAW_FMT_4K_3_2_OG || fmt == Z52_NRAW_FMT_4K_16_9)) {
            fmt = (fmt == Z52_NRAW_FMT_4K_3_2_OG) ? Z52_NRAW_FMT_6K_3_2_OG : Z52_NRAW_FMT_6K_16_9;
        } else if (sz == 4u && (fmt == Z52_NRAW_FMT_6K_3_2_OG || fmt == Z52_NRAW_FMT_6K_16_9)) {
            fmt = (fmt == Z52_NRAW_FMT_6K_3_2_OG) ? Z52_NRAW_FMT_4K_3_2_OG : Z52_NRAW_FMT_4K_16_9;
        }
    }
    return fmt;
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
    for (uint32_t i = 0u; i < sizeof(z52_nraw_opengate_state_t); i++) {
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

    /* On restore to stock (kind == 0), also sanitize REC6/REC4 live blocks & REC6 rows */
    if (kind == 0u && st->og_tables_swapped != 0u) {
        (void)og_swap16(FW_OG_REC6_VA + 0x002ULL, 3432u, 4040u, 0u);
        (void)og_swap16(FW_OG_REC6_VA + 0x19EULL, 3432u, 4040u, 0u);
        (void)og_swap16(FW_OG_REC6_VA + 0x1F4ULL, 3432u, 4040u, 0u);
        if (og_block_mixed(FW_OG_REC6_VA + 0x202ULL)) {
            og_copy_block16(FW_OG_REC6_VA + 0x202ULL, FW_OG_BLOCK_STOCK_VA);
        }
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

    /* Strict gating: ONLY active in Video mode (FW_OG_SHOOT_MODE_VA == 1) AND N-RAW (6) */
    uint32_t movie_nraw = og_in_movie_nraw(st);

    uint32_t target_factor = 15u;
    uint32_t target_fmt    = Z52_NRAW_FMT_4K_16_9;
    if (movie_nraw) {
        if (want_qual != Z52_NRAW_QUAL_NORMAL_15) {
            target_factor = quality_to_tenc_factor(want_qual);
        }
        target_fmt = want_fmt;
        /* Keep target_fmt consistent with stock N-RAW size slot (0x05000F4E) */
        if (st->force_apply == 0u) {
            uint32_t sz = rd32(FW_OG_NRAW_SIZE_VA);
            if (sz == 5u) {
                target_fmt = Z52_NRAW_FMT_4K_16_9; /* DX 4K: never apply FX OpenGate */
            } else if (sz == 6u && (target_fmt == Z52_NRAW_FMT_4K_16_9 || target_fmt == Z52_NRAW_FMT_4K_3_2_OG)) {
                target_fmt = (target_fmt == Z52_NRAW_FMT_4K_3_2_OG) ? Z52_NRAW_FMT_6K_3_2_OG : Z52_NRAW_FMT_6K_16_9;
            } else if (sz == 4u && (target_fmt == Z52_NRAW_FMT_6K_16_9 || target_fmt == Z52_NRAW_FMT_6K_3_2_OG)) {
                target_fmt = (target_fmt == Z52_NRAW_FMT_6K_3_2_OG) ? Z52_NRAW_FMT_4K_3_2_OG : Z52_NRAW_FMT_4K_16_9;
            }
        }
    }

    uint32_t target_kind = fmt_to_og_kind(target_fmt);

    uint32_t est_w = 4032u, est_h = 2268u;
    format_to_dims(want_fmt, &est_w, &est_h);
    update_bitrate_estimate(st, est_w, est_h, quality_to_tenc_factor(want_qual));

    if (target_factor != st->applied_tenc_factor ||
        target_fmt != st->applied_format ||
        target_kind != st->og_synced_kind) {
        nraw_og_backup_stock(st);

        if (target_factor == 15u && target_fmt == Z52_NRAW_FMT_4K_16_9) {
            write_tenc_factor(st->stock_tenc0_idx7, st->stock_tenc1_idx7);
            restore_fx_mode_dims(st);
            og_sync_data_tables(st, 0u);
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
                og_sync_data_tables(st, 0u);
                set_nctg_hooks(st, 0u);
            } else {
                uint32_t apply_w = 4032u, apply_h = 2268u;
                format_to_dims(target_fmt, &apply_w, &apply_h);
                write_fx_mode_dims((uint16_t)apply_w, (uint16_t)apply_h);
                og_sync_data_tables(st, target_kind);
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
    if (fw_prop_get(FW_PROP_NRAW_SIZE) == 6u) {
        return 1u;
    }
    uint32_t f = z52_nraw_format_menu_get();
    return (f == Z52_NRAW_FMT_6K_16_9 || f == Z52_NRAW_FMT_6K_3_2_OG) ? 1u : 0u;
}

static void store_nraw_label(const char *txt, uint32_t slot) {
    z52_menu_set_label(txt, slot);
}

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
    uint32_t is_6k = (fw_prop_get(FW_PROP_NRAW_SIZE) == 6u) ? 1u : 0u;
    uint32_t next_fmt = is_6k ? Z52_NRAW_FMT_6K_16_9 : Z52_NRAW_FMT_4K_16_9;
    fw_vft_ok(nav);
    z52_nraw_format_menu_pick(next_fmt);
}

void z52_vft_pick_nraw_3_2(void *nav) {
    /* If currently on DX 4K (size == 5), move stock N-RAW size to FX 4K (size == 4) */
    uint32_t sz = fw_prop_get(FW_PROP_NRAW_SIZE);
    if (sz != 6u && sz != 4u) {
        fw_prop_set(FW_PROP_NRAW_SIZE, 4u);
        sz = 4u;
    }
    uint32_t next_fmt = (sz == 6u) ? Z52_NRAW_FMT_6K_3_2_OG : Z52_NRAW_FMT_4K_3_2_OG;

    /* Pre-set format_mode & arm BEFORE fw_vft_ok so any immediate re-plan during OK sees 3:2 */
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    nraw_og_init_if_needed(st);
    st->format_mode = next_fmt;
    z52_gate_arm_from_menu();
    __asm__ volatile("dmb ishst" ::: "memory");

    if (nav) {
        struct z52_nav *n = (struct z52_nav *)nav;
        if (n->window) {
            uint64_t w = (uint64_t)(uintptr_t)n->window;
            uint16_t saved_cur = rd16(w + 0x32ULL);
            uint16_t saved_top = rd16(w + 0x58ULL);
            wr16(w + 0x32ULL, 0u);
            wr16(w + 0x58ULL, 0u);
            fw_vft_ok(nav);
            wr16(w + 0x32ULL, saved_cur);
            wr16(w + 0x58ULL, saved_top);
        }
    }
    z52_nraw_format_menu_pick(next_fmt);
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

    uint32_t vft   = fw_prop_get(FW_PROP_VIDEO_FILE_TYPE);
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
        bind_dyn_text_widget(
            fw_widget_find(FW_MENU_SUBTITLE_WIDGET, (uint8_t *)window + 0x18),
            Z52_SLOT_VFT_NRAW_3_2
        );
        show_and_enable_item(window, 0x306Au, 1u);
        show_and_enable_item(window, 0x306Bu, 1u);
        show_and_enable_item(window, 0x306Cu, 1u);
    }

    /* Stock fw_fsfr_entry now places cursor/mark on 6K (0x305E..0x3060) natively when 0x05000F4E==6;
     * still handle DX fallback cleanly when in 3:2 mode. */
    uint64_t w = (uint64_t)(uintptr_t)window;
    uint32_t cur_row = (uint32_t)rd16(w + 0x32ULL) + (uint32_t)rd16(w + 0x58ULL);
    if (is_32 && cur_row >= 99u && cur_row <= 101u) {
        uint32_t fps_idx = cur_row - 99u;
        uint32_t tgt = is_6k ? (0x305Eu + fps_idx) : (0x3063u + fps_idx);
        if (fw_entry_guard() != 1u) {
            fw_set_cursor(window, tgt);
        }
        fw_set_mark(window, tgt, 1u);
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
    uint32_t is_32 = nraw_is_3_2();

    if (row >= 75u && row <= 77u) {
        /* Native 6K FX 30p/25p/24p: stock fw_fsfr_ok table 0x429F6750 natively sets
         * 0x05000F4E = 6 (6K) & 0x05000F50 = 6/7/8 (30p/25p/24p)! Do NOT redirect to 4K! */
        z52_nraw_format_menu_pick(is_32 ? Z52_NRAW_FMT_6K_3_2_OG : Z52_NRAW_FMT_6K_16_9);
        fw_fsfr_ok(nav);
        z52_nraw_opengate_tick();
    } else if (row >= 87u && row <= 89u) {
        /* Native 4K FX 30p/25p/24p: stock fw_fsfr_ok sets 0x05000F4E = 4 */
        z52_nraw_format_menu_pick(is_32 ? Z52_NRAW_FMT_4K_3_2_OG : Z52_NRAW_FMT_4K_16_9);
        fw_fsfr_ok(nav);
        z52_nraw_opengate_tick();
    } else {
        fw_fsfr_ok(nav);
    }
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
    if ((uint32_t)regs[0] == 3u &&
        rd32(ctx + 0x38CULL) == Z52_VIDEO_FILE_TYPE_NRAW &&
        rd32(ctx + 0x37CULL) == 6u) {
        regs[0] = (rd8(ctx + 0x0CULL) == 0u) ? 6ULL : 9ULL;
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
    /* Capture x2 (spec) whenever OpenGate is active OR tables are currently swapped (so Photo plan restores) */
    if (st->og_tables_swapped != 0u || og_active_32_kind(st) != 0u) {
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

    if (kind == 0u) {
        /* Photo plan or non-3:2 mode: restore tables immediately if still swapped */
        if (path == 0u && st->og_tables_swapped != 0u) {
            og_sync_data_tables(st, 0u);
        }
        return;
    }

    /* If spec was captured and does not match the latched 6K/4K path, leave stock alone */
    if (spec != 0ULL && path != kind && st->force_apply == 0u) {
        return;
    }

    /* Keep static .data tables synchronized with active 3:2 kind before patching record */
    if (st->og_synced_kind != kind) {
        og_sync_data_tables(st, kind);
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
 *     0x0190000B (ratio: 4K 4 -> 6; 6K already 6)
 *     0x02000001 (IFD tag 0x45: active rows 3402 -> 4032 / 2268 -> 2688, 4K ratio 4 -> 6)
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
    if (rbe32(buf) != 0x400u || rbe32(buf + 4ULL) != OG_FOURCC('N', 'R', 'A', 'W')) {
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
        wr8(ratio + 1ULL, 6u);
        wr8(ratio + 2ULL, 6u);
        wle16_u(ifd, 6u);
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

/* ---- Hook 9: N-RAW rate-row lookup/copy (4 BL callers -> 0x40D218C0) ---- */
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
    uint32_t fmt = og_effective_format(st);
    if (fmt == Z52_NRAW_FMT_4K_16_9 && st->applied_tenc_factor == 15u) {
        return;
    }
    st->saved_rate_row_ptr[nraw_og_cpu_slot()] = regs[1];
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_nraw_rate_row_after(uint64_t *regs) {
    (void)regs;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    if (st->magic != Z52_NRAW_OG_MAGIC) {
        return;
    }
    uint32_t fmt = og_effective_format(st);
    uint32_t fac = st->applied_tenc_factor;
    if (fmt == Z52_NRAW_FMT_4K_16_9 && fac == 15u) {
        return;
    }
    uint32_t cpu    = nraw_og_cpu_slot();
    uint64_t row_va = st->saved_rate_row_ptr[cpu];
    st->saved_rate_row_ptr[cpu] = 0ULL;
    if (!dram_ptr_ok(row_va, sizeof(z52_nraw_rate_row_t)) || (row_va & 3ULL) != 0ULL) {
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

/* ---- Hook 10-12: Geometry leaves (0x4103E994, 0x4103E934, 0x4103E8C0) ---- */
/*
 * Disassembly-verified Z5 II C1.20 FX N-RAW leaf predicate:
 *   [in + 0x00] == 0, [in + 0x14] == 1, [in + 0x24] in 3..4, [in + 0x04] == 2 (FX movie area!)
 */
static inline uint32_t og_z52_leaf_nraw_fx(uint64_t in_va) {
    if (!dram_ptr_ok(in_va, 0x28ULL)) {
        return 0u;
    }
    return (rd8(in_va) == 0u &&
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
    if (st->force_apply == 0u && in_va != 0ULL && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va))) {
        /* Still allow 6048x3402 -> 6048x4032 fallback when area==2 in 6K 3:2 */
        if (!(fmt == Z52_NRAW_FMT_6K_3_2_OG && rd16(out_va) == 6048u && rd16(out_va + 2ULL) == 3402u)) {
            return;
        }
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
    if (st->force_apply == 0u && in_va != 0ULL && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va))) {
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
    if (st->force_apply == 0u && in_va != 0ULL && (!og_apart(in_va, out_va) || !og_z52_leaf_nraw_fx(in_va))) {
        /* Fallback table 0x0A02BB28F8 area 2 (6064x3432 -> 6064x4040) when 3:2 active */
        if (!(fmt_to_og_kind(fmt) != 0u && rd16(out_va) == 6064u && rd16(out_va + 2ULL) == 3432u)) {
            return;
        }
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
