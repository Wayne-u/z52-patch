#include "photo_fx.h"
#include "z52_lv_pipe.h"
#include "z52_osd.h"
#include "z52_mem.h"
#include "z52_still_addrs.h"

#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif

/* Pure-RO Layer-3 Single-Shot Soft Focus (White/Black Mist) & Film Grain module.
 *
 * Hooks the existing canonical Loader v2 JPEG pre-encode slots 0 & 1
 * (0x40C9C89C / 0x40C9C8E4 -> fw_jpeg_kick) with ZERO Loader changes:
 *   - 0% CPU overhead when both Mist and Grain are OFF
 *   - Auto-bypasses HSFC+ C15/C30 bursts (FW_STILL_IMB_LAYOUT_SEL_VA == 1)
 *   - Auto-bypasses Video mode and Playback/Retouch (disp_state == 2 || 3)
 *   - Stack-only 5-row sliding-strip 32x32 bloom (~2.6 KiB stack, 0 DRAM pool)
 *   - Single Write-Back cacheable Y-plane pass fusing Mist + Correlated Grain
 */

#define FX_JPEG_R_MODE        0x0000u
#define FX_JPEG_R_Y_STRIDE    0x0410u
#define FX_JPEG_R_UV_STRIDE   0x0414u
#define FX_JPEG_R_WIDTH       0x0418u
#define FX_JPEG_R_HEIGHT      0x041Cu
#define FX_JPEG_R_Y_ADDR      0x0430u

#define FX_JPEG_MODE_ENCODE   0x31u
#define FX_JPEG_MAX_W         8192u
#define FX_JPEG_MAX_H         6144u
#define FX_JPEG_MAX_STRIDE    16384u
#define FX_JPEG_MAX_PLANE     (64ULL * 1024ULL * 1024ULL)

#define FX_CELL_SHIFT         5u       /* 32x32 pixel downsampling cells */
#define FX_CELL_SIZE          (1u << FX_CELL_SHIFT)
#define FX_MAX_GRID_W         (FX_JPEG_MAX_W >> FX_CELL_SHIFT) /* 256 */
#define FX_BLACK_MIST_THRESH  176u     /* Highlight extraction threshold for Black Mist */

static inline void fx_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline uint32_t fx_mmio_rd32(uint64_t base, uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

static inline uint8_t fx_clamp_u8(int32_t v) {
    if (v < 0) {
        return 0u;
    }
    if (v > 255) {
        return 255u;
    }
    return (uint8_t)v;
}

static void fx_init_if_needed(volatile z52_photo_fx_state_t *st) {
    if (st->magic == Z52_PHOTO_FX_MAGIC && st->version == Z52_PHOTO_FX_VERSION) {
        return;
    }
    st->version          = Z52_PHOTO_FX_VERSION;
    st->mist_mode        = Z52_PHOTO_FX_MIST_OFF;
    st->grain_mode       = Z52_PHOTO_FX_GRAIN_OFF;
    st->processed_frames = 0u;
    st->skipped_frames   = 0u;
    st->hsfc_bypasses    = 0u;
    st->frame_seq        = 1u;
    st->last_y_pa        = 0ULL;
    st->dedup_ttl        = 0u;
    st->dedup_cfg        = 0u;
    st->last_w           = 0u;
    st->last_h           = 0u;
    st->mist_lv_preview  = Z52_PHOTO_FX_LV_STATIC; /* Default ON */
    st->grain_lv_preview = Z52_PHOTO_FX_LV_DYNAMIC;
    st->lv_frames        = 0u;
    st->mist_strength    = 1u; /* Default 1/2 */
    st->grain_strength   = 1u; /* Default Med */
    st->badge_busy       = 0u;
    st->last_lv_y_pa     = 0ULL;
    for (uint32_t i = 0u; i < 3u; i++) st->badge_planes[i] = 0;
    st->lv_task_active   = 0u;
    st->lv_busy          = 0u;
    fx_dmb_ishst();
    st->magic = Z52_PHOTO_FX_MAGIC;
}

static void fx_vblur_row(
    const uint16_t *r_prev, const uint16_t *r_cur, const uint16_t *r_next,
    uint32_t gw, uint16_t *dst) {
    for (uint32_t bx = 0u; bx < gw; bx++) {
        uint32_t v = (uint32_t)r_prev[bx] + ((uint32_t)r_cur[bx] << 1) + (uint32_t)r_next[bx] + 2u;
        dst[bx] = (uint16_t)(v >> 2);
    }
}

/* ---- Unified AArch64 NEON + L1D-Hot Streaming Mist & Film Grain Engine ----
 *
 * Powers BOTH 60-FPS LiveView (Slot 53, cell_shift=4 -> 16x16 cells, ~1.0-1.5 ms/frame)
 * AND 24 MP Still JPEG (Slots 0/1, cell_shift=5 -> 32x32 cells, ~35-65 ms/frame vs
 * ~1.0-1.5 s scalar, eliminating post-shot Menu/Playback stutter). */

static void fx_update_badge(volatile z52_photo_fx_state_t *st);

/* Zero-mean 512+16 byte signed film grain noise tile in .rodata (16B wrap tail). */
static const int8_t k_fx_grain_tile[528] = {
     -80,   96,  103,  -55,  -66,  -34,   23,    7,  -63,  119,   -6, -114,  124, -107,  103, -125,
      88,  -13,  -92,   97,  103,  112,  111,  -12,  -51,  125,  -93,  -41,  -45,   50,   89,   92,
       5,  -63,   42,   68,  -95,  -55,   52,  102,   17,   88,    5, -115, -115,  125, -101,  -64,
      -4,  -80,  -93,  124,  -59, -126,  -73,  -32,  114,  -76,  -78,   82,  -86, -126,  -45,  -65,
    -112,  -62,   98,   71,  -72,   80,  125, -113,   27,   75,   63,   90,  -12, -101, -119,   62,
     -22,   74,  -67,   37,   94,   98,  -92,   91,  -55,  -55,  -80,  123,  107,    3,  -81,  -83,
    -120, -105,  -55, -108,   36, -112,    7, -116,  -33,  110,   16,   -1,  -77,  -49,   19,  -88,
       5,   47,    1,   32,   -4,   18,   87,  114,  117,   36,  -68,  -56,  -24,  -69,  -28,   57,
    -123,  117, -118,   99,  -91,   14,    2,  111,  121,  -35,  -88,  -50,    8,   -5,    8, -126,
      39,  123,   59,  116,  112,   -2,   36,  -99,   38,   87,  127,  -83, -104,   76, -125,  -17,
    -115,   57,  -76,   24,   76,  -15,   56,   -7,   22,   57, -117,  114,  -12,  114,  -72,    4,
    -125,  -20,   61,  102,  -67,  -63,  -18,   12,   31,    6,   42,  -17,  103,  106,  -30,   66,
     121,  -74,   60,  105,  115,  -41, -124,   83,  -58,   79,    0,   -9,   19,  104,    8,  -86,
     -89,  -64,  -47,   -8,  -84,  -75,    0,   89,  -15,  111, -112,  -94,   50,  -81,  -43,  -69,
     125,  -58,   33, -124,    7,  108,  -20,  -38,   92,   45, -100,  -79,   86,    1,    9,   58,
      98,  114,  -67,  -47,   28,   75,    1,  -69,  -31,  -19,   90,   -6,   18,  -24,  -85,  -89,
      22,    4,  -69,   37,  -54,  -23,  107,   12,   -2,  113,  -87,   65,   80,   84,  -42,   99,
     -65,  -17,  -24,  -36,   45,   70,   68,    9,  -53,   50,  -32,    1, -118,  -43,  107, -123,
      47,   12,  -50,  -24,  101,  -18,  125,  112,  -87,  -23,   92,   24, -101,    1,  -97,   36,
     -84,  -73,   85,   62,   66,   57,   53,   47,   22,   30,   79, -121,  -20,   51,  -91,  -22,
     125,   -3,  -72, -118,   71,  121,   65,  -60,  -45,  -40,  112,   26,   15,  -40,   -1,  -41,
      49,  -79,    3,   59, -124,   26,  -20, -125,  -55,   33, -120,   13,  -37,   58,   32,  -68,
    -124,   40, -119,  -24,   64,  -33, -127, -117,  -91,   50,  -22,   57, -111,  -71,  -87,  115,
      23, -115,   96,  -38,  -58,   20, -102,  -62,   19,  121,   64,   26,   80,   10,  104,   78,
     -28,   79,  125,  -24, -107,  -98,  -11,  -38, -105,  -32,  -87,   42,  124,  118,   -9,   39,
      16,  -17, -112,  -80,   46,  -45, -124,   64,  -31,    1,  -87,  123,   30,  -81,  -20,  -84,
       0,  109,   41,  -49, -122,   82,   54,  -99,   74,  112,  -18,  -60,   51, -101,  -64,  -78,
     -29,  110,   14,  -94,  -14,  120,  -24,   64,  -70,   28,   54,   59,   80,  -94,  100,   97,
      31, -121,   39,    8,   82,  -73,   76,    1,  -57,  111,   14,  -91,   24,   66,  -90,   -9,
     -94, -100,   96,   65,  -67,  117,   61,  -89,  -87,  106,  110,   86,  -41,  -78,  -20,   -2,
      58,   10,  -50,   75,  -93,   28, -121,   -1,    0,  -24,  -21,  -87,   38,  -36,   27,   91,
      67,  -35,   96,  107,   54,  -98,   59,    9,  -74,  -77,   -6,  107,  -10,   18,   57,    8,
     -80,   96,  103,  -55,  -66,  -34,   23,    7,  -63,  119,   -6, -114,  124, -107,  103, -125,
};

static inline uint32_t fx_fnv1a_byte(uint32_t h, uint8_t b) {
    h ^= (uint32_t)b;
    return h * 16777619u;
}

static inline uint32_t fx_row_hash_off(uint32_t y, uint32_t seed) {
    uint32_t h = (y * 0x165667B1u) ^ seed;
    h ^= h >> 15;
    h *= 0x85EBCA6Bu;
    return (h >> 16) & 511u;
}

static inline void fx_dcache_inv_nodsb(const void *addr, uint32_t len) {
    if (!addr || len == 0u) {
        return;
    }
#if defined(__aarch64__)
    uintptr_t raw_start = (uintptr_t)addr;
    uintptr_t raw_end   = raw_start + (uintptr_t)len;
    uintptr_t p         = raw_start & ~63ULL;
    if (p < raw_start) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
    uintptr_t full_end = raw_end & ~63ULL;
    while (p < full_end) {
        __asm__ volatile("dc ivac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
    if (p < raw_end) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
#else
    (void)addr;
    (void)len;
#endif
}

static inline void fx_dcache_clean_inv_nodsb(const void *addr, uint32_t len) {
    if (!addr || len == 0u) {
        return;
    }
#if defined(__aarch64__)
    uintptr_t p   = ((uintptr_t)addr) & ~63ULL;
    uintptr_t end = (uintptr_t)addr + (uintptr_t)len;
    while (p < end) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
#else
    (void)addr;
    (void)len;
#endif
}

static inline void fx_dsb_sy(void) {
#if defined(__aarch64__)
    __asm__ volatile("dsb sy" ::: "memory");
#endif
}

/* 8-point (2 rows x 4 cols x 4 bytes) Y-plane FNV-1a fingerprint inside the active crop box.
 * Invalidates at most 8 cache lines when inv_first != 0 (< 1 us). */
static uint32_t fx_lv_sample_fp(
    const uint8_t *y_crop, uint32_t w, uint32_t h, uint32_t stride, int inv_first) {
    uint32_t ys[2];
    ys[0] = (h >> 2) & ~1u;
    ys[1] = ((h * 3u) >> 2) & ~1u;

    uint32_t xs[4];
    xs[0] = (w >> 3) & ~3u;
    xs[1] = ((w * 3u) >> 3) & ~3u;
    xs[2] = ((w * 5u) >> 3) & ~3u;
    xs[3] = ((w * 7u) >> 3) & ~3u;

    if (inv_first) {
        for (uint32_t r = 0u; r < 2u; r++) {
            const uint8_t *yr = y_crop + (uint64_t)ys[r] * stride;
            for (uint32_t c = 0u; c < 4u; c++) {
                fx_dcache_inv_nodsb(yr + xs[c], 4u);
            }
        }
        fx_dsb_sy();
    }

    uint32_t hash = 2166136261u;
    for (uint32_t r = 0u; r < 2u; r++) {
        const uint8_t *yr = y_crop + (uint64_t)ys[r] * stride;
        for (uint32_t c = 0u; c < 4u; c++) {
            uint32_t x = xs[c];
            hash = fx_fnv1a_byte(hash, yr[x]);
            hash = fx_fnv1a_byte(hash, yr[x + 1u]);
            hash = fx_fnv1a_byte(hash, yr[x + 2u]);
            hash = fx_fnv1a_byte(hash, yr[x + 3u]);
        }
    }
    return hash;
}

static void fx_lv_cache_init_if_needed(z52_lv_pipe_cache_t *c) {
    if (c->magic == Z52_LV_CACHE_MAGIC) {
        return;
    }
    c->guard_next = 0u;
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        c->guard[i].y_pa      = 0ULL;
        c->guard[i].uv_pa     = 0ULL;
        c->guard[i].active_va = 0ULL;
        c->guard[i].owner     = Z52_LV_OWNER_NONE;
        c->guard[i].gen       = 0u;
        c->guard[i].pre_fp    = 0u;
        c->guard[i].post_fp   = 0u;
        c->guard[i].crop_xy   = 0u;
        c->guard[i].crop_wh   = 0u;
    }
    c->fc_cache_va  = 0ULL;
    c->fc_cache_gen = 0u;
    fx_dmb_ishst();
    c->magic = Z52_LV_CACHE_MAGIC;
}

static int fx_lv_guard_check(
    const z52_lv_pipe_cache_t *c,
    uint64_t y_pa, uint64_t cfg_key,
    uint32_t crop_xy, uint32_t crop_wh, uint32_t pre_fp) {
    if (c->magic != Z52_LV_CACHE_MAGIC) {
        return 0;
    }
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        const z52_lv_guard_entry_t *e = &c->guard[i];
        if (e->y_pa == y_pa &&
            e->uv_pa == 0ULL &&
            e->owner == Z52_LV_OWNER_PHOTO_FX &&
            e->active_va == cfg_key &&
            e->crop_xy == crop_xy &&
            e->crop_wh == crop_wh &&
            e->post_fp != e->pre_fp &&
            pre_fp == e->post_fp) {
            return 1;
        }
    }
    return 0;
}

static void fx_lv_guard_record(
    z52_lv_pipe_cache_t *c,
    uint64_t y_pa, uint64_t cfg_key,
    uint32_t crop_xy, uint32_t crop_wh,
    uint32_t pre_fp, uint32_t post_fp) {
    uint32_t slot = Z52_LV_GUARD_SLOTS;
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        if (c->guard[i].y_pa == y_pa && c->guard[i].owner == Z52_LV_OWNER_PHOTO_FX) {
            slot = i;
            break;
        }
    }
    if (slot >= Z52_LV_GUARD_SLOTS) {
        slot = c->guard_next & (Z52_LV_GUARD_SLOTS - 1u);
        c->guard_next = (slot + 1u) & (Z52_LV_GUARD_SLOTS - 1u);
    }
    z52_lv_guard_entry_t *e = &c->guard[slot];
    e->y_pa      = y_pa;
    e->uv_pa     = 0ULL;
    e->active_va = cfg_key;
    e->owner     = Z52_LV_OWNER_PHOTO_FX;
    e->gen       = 0u;
    e->pre_fp    = pre_fp;
    e->post_fp   = post_fp;
    e->crop_xy   = crop_xy;
    e->crop_wh   = crop_wh;
}

static inline void fx_inv_band(
    const uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t by, uint32_t cell_shift) {
    uint32_t cell_size = 1u << cell_shift;
    uint32_t y0 = by << cell_shift;
    uint32_t y1 = y0 + cell_size;
    if (y1 > h) {
        y1 = h;
    }
    for (uint32_t yy = y0; yy < y1; yy++) {
        fx_dcache_inv_nodsb(y_buf + (uint64_t)yy * (uint64_t)stride, w);
    }
    fx_dsb_sy();
}

/* Fast band downsampler for:
 *   - cell_shift=3 (8x8 LV:    4 rows x  8 cols =  32 px/cell -> sum<<3)
 *   - cell_shift=4 (16x16 LV:  4 rows x 16 cols =  64 px/cell -> sum<<2)
 *   - cell_shift=5 (32x32 JPG: 8 rows x 32 cols = 256 px/cell -> sum<<0)
 * Zero division in NEON, followed by 2-pass horizontal [1,2,1]/4 blur. */
static void fx_build_band_row_fast(
    const uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t by, uint32_t gw, uint32_t cell_shift, int is_black_mist, uint16_t *out_row) {
    uint32_t cell_size = 1u << cell_shift;
    uint32_t y0 = by << cell_shift;
    uint32_t y1 = y0 + cell_size;
    if (y1 > h) {
        y1 = h;
    }
    uint32_t bx = 0u;

#if defined(__aarch64__) && defined(__ARM_NEON)
    if (y1 - y0 == cell_size && cell_shift == 3u) {
        const uint8_t *r0 = y_buf + (uint64_t)(y0 + 0u) * (uint64_t)stride;
        const uint8_t *r2 = y_buf + (uint64_t)(y0 + 2u) * (uint64_t)stride;
        const uint8_t *r4 = y_buf + (uint64_t)(y0 + 4u) * (uint64_t)stride;
        const uint8_t *r6 = y_buf + (uint64_t)(y0 + 6u) * (uint64_t)stride;
        const uint8x16_t v_thr = vdupq_n_u8(FX_BLACK_MIST_THRESH);

        for (; (bx + 2u) <= gw && ((bx + 2u) << 3) <= w; bx += 2u) {
            uint32_t x0 = bx << 3;
            uint8x16_t v0 = vld1q_u8(r0 + x0);
            uint8x16_t v2 = vld1q_u8(r2 + x0);
            uint8x16_t v4 = vld1q_u8(r4 + x0);
            uint8x16_t v6 = vld1q_u8(r6 + x0);
            if (is_black_mist) {
                uint8x16_t d0 = vqsubq_u8(v0, v_thr);
                uint8x16_t d2 = vqsubq_u8(v2, v_thr);
                uint8x16_t d4 = vqsubq_u8(v4, v_thr);
                uint8x16_t d6 = vqsubq_u8(v6, v_thr);
                v0 = vqaddq_u8(vqaddq_u8(d0, d0), d0);
                v2 = vqaddq_u8(vqaddq_u8(d2, d2), d2);
                v4 = vqaddq_u8(vqaddq_u8(d4, d4), d4);
                v6 = vqaddq_u8(vqaddq_u8(d6, d6), d6);
            }
            uint16x8_t s = vpadalq_u8(vpaddlq_u8(v0), v2);
            s = vpadalq_u8(s, v4);
            s = vpadalq_u8(s, v6);
            uint64x2_t s64 = vpaddlq_u32(vpaddlq_u16(s));
            uint32_t a0 = (uint32_t)vgetq_lane_u64(s64, 0) << 3;
            uint32_t a1 = (uint32_t)vgetq_lane_u64(s64, 1) << 3;
            out_row[bx]      = (uint16_t)((a0 > 65280u) ? 65280u : a0);
            out_row[bx + 1u] = (uint16_t)((a1 > 65280u) ? 65280u : a1);
        }
    } else if (y1 - y0 == cell_size && (cell_shift == 4u || cell_shift == 5u)) {
        const uint8x16_t v_thr = vdupq_n_u8(FX_BLACK_MIST_THRESH);
        uint32_t y_step = 4u;
        uint32_t q8_shift = (cell_shift == 4u) ? 2u : 0u; /* 64 px -> <<2; 256 px -> <<0 */
        for (; bx < gw && ((bx + 1u) << cell_shift) <= w; bx++) {
            uint32_t x0 = bx << cell_shift;
            uint32x4_t acc32 = vdupq_n_u32(0u);
            for (uint32_t yy = y0; yy < y1; yy += y_step) {
                const uint8_t *row = y_buf + (uint64_t)yy * (uint64_t)stride + x0;
                uint8x16_t v0 = vld1q_u8(row);
                if (is_black_mist) {
                    uint8x16_t d0 = vqsubq_u8(v0, v_thr);
                    v0 = vqaddq_u8(vqaddq_u8(d0, d0), d0);
                }
                uint16x8_t s16 = vpaddlq_u8(v0);
                if (cell_shift == 5u) {
                    uint8x16_t v1 = vld1q_u8(row + 16u);
                    if (is_black_mist) {
                        uint8x16_t d1 = vqsubq_u8(v1, v_thr);
                        v1 = vqaddq_u8(vqaddq_u8(d1, d1), d1);
                    }
                    s16 = vpadalq_u8(s16, v1);
                }
                acc32 = vpadalq_u16(acc32, s16);
            }
            uint64x2_t s64 = vpaddlq_u32(acc32);
            uint32_t sum = (uint32_t)(vgetq_lane_u64(s64, 0) + vgetq_lane_u64(s64, 1));
            uint32_t avg_q8 = sum << q8_shift;
            out_row[bx] = (uint16_t)((avg_q8 > 65280u) ? 65280u : avg_q8);
        }
    }
#endif

    for (; bx < gw; bx++) {
        uint32_t x0 = bx << cell_shift;
        uint32_t x1 = x0 + cell_size;
        if (x1 > w) {
            x1 = w;
        }
        uint32_t sum = 0u;
        uint32_t cnt = 0u;
        uint32_t y_step = (cell_shift == 3u) ? 2u : 4u;
        for (uint32_t yy = y0; yy < y1; yy += y_step) {
            const uint8_t *row = y_buf + (uint64_t)yy * (uint64_t)stride;
            for (uint32_t xx = x0; xx < x1; xx++) {
                uint32_t p = (uint32_t)row[xx];
                if (is_black_mist) {
                    if (p > FX_BLACK_MIST_THRESH) {
                        uint32_t hi = (p - FX_BLACK_MIST_THRESH) * 3u;
                        sum += (hi > 255u) ? 255u : hi;
                    }
                } else {
                    sum += p;
                }
                cnt++;
            }
        }
        if (cnt == 0u) {
            cnt = 1u;
        }
        uint32_t avg_q8 = (sum << 8) / cnt;
        out_row[bx] = (uint16_t)((avg_q8 > 65280u) ? 65280u : avg_q8);
    }

    if (gw > 1u) {
        for (uint32_t pass = 0u; pass < 2u; pass++) {
            uint32_t prev = (uint32_t)out_row[0];
            for (uint32_t i = 0u; i < gw; i++) {
                uint32_t cur = (uint32_t)out_row[i];
                uint32_t nxt = (i + 1u < gw) ? (uint32_t)out_row[i + 1u] : cur;
                out_row[i] = (uint16_t)((prev + (cur << 1) + nxt + 2u) >> 2);
                prev = cur;
            }
        }
    }
}

/* Fast L1D-hot streaming Grain-only pass (NEON 16 px/iter; shared by LiveView & 24 MP JPEG). */
static __attribute__((noinline)) void fx_apply_grain_only_fast(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    int is_hp5, int32_t grain_amp, uint32_t seed) {
#if defined(__aarch64__) && defined(__ARM_NEON)
    const uint8x8_t v_amp = vdup_n_u8((uint8_t)grain_amp);
#endif
    for (uint32_t y = 0u; y < h; y += 2u) {
        uint32_t rows = (y + 1u < h) ? 2u : 1u;
        uint8_t *r0 = y_buf + (uint64_t)y * (uint64_t)stride;
        fx_dcache_inv_nodsb(r0, w);
        if (rows == 2u) {
            fx_dcache_inv_nodsb(r0 + stride, w);
        }
        fx_dsb_sy();

        uint32_t clump_off = fx_row_hash_off(y >> 1, seed ^ 0xA5A55A5Au);
        for (uint32_t ri = 0u; ri < rows; ri++) {
            uint8_t *row = r0 + (uint64_t)ri * (uint64_t)stride;
            uint32_t fine_off = fx_row_hash_off(y + ri, seed);
            uint32_t x = 0u;
#if defined(__aarch64__) && defined(__ARM_NEON)
            for (; x + 16u <= w; x += 16u) {
                uint8x16_t p = vld1q_u8(row + x);
                uint8x16_t inv_p = vmvnq_u8(p);
                uint16x8_t e_lo = vmull_u8(vget_low_u8(p), vget_low_u8(inv_p));
                uint16x8_t e_hi = vmull_high_u8(p, inv_p);
                uint8x16_t env = vuzp2q_u8(vreinterpretq_u8_u16(e_lo), vreinterpretq_u8_u16(e_hi));

                int8x16_t fine = vld1q_s8(k_fx_grain_tile + ((x + fine_off) & 511u));
                int8x8_t c8 = vld1_s8(k_fx_grain_tile + (((x >> 1) + clump_off) & 511u));
                int8x16_t c16 = vcombine_s8(c8, c8);
                int8x16_t clump = vzip1q_s8(c16, c16);
                int8x16_t n = is_hp5
                    ? vrhaddq_s8(clump, vrhaddq_s8(clump, fine))
                    : vrhaddq_s8(fine, clump);

                int16x8_t sc_lo = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(vget_low_u8(env), v_amp), 4));
                int16x8_t sc_hi = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(vget_high_u8(env), v_amp), 4));
                int16x8_t d_lo = vshrq_n_s16(vmulq_s16(vmovl_s8(vget_low_s8(n)), sc_lo), 9);
                int16x8_t d_hi = vshrq_n_s16(vmulq_s16(vmovl_high_s8(n), sc_hi), 9);

                uint8x8_t out_lo = vqmovun_s16(vaddq_s16(vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(p))), d_lo));
                uint8x8_t out_hi = vqmovun_s16(vaddq_s16(vreinterpretq_s16_u16(vmovl_high_u8(p)), d_hi));
                vst1q_u8(row + x, vcombine_u8(out_lo, out_hi));
            }
#endif
            for (; x < w; x++) {
                int32_t p = (int32_t)row[x];
                int32_t env = (p * (255 - p)) >> 8;
                int32_t fine = (int32_t)k_fx_grain_tile[(x + fine_off) & 511u];
                int32_t clump = (int32_t)k_fx_grain_tile[((x >> 1) + clump_off) & 511u];
                int32_t n = is_hp5 ? ((clump * 3 + fine + 2) >> 2) : ((clump + fine + 1) >> 1);
                int32_t sc = (env * grain_amp) >> 4;
                row[x] = fx_clamp_u8(p + ((n * sc) >> 9));
            }
            fx_dcache_clean_inv_nodsb(row, w);
        }
    }
    fx_dsb_sy();
}

#if defined(__aarch64__) && defined(__ARM_NEON)
/* Apply Mist (+ optional fused Grain) to 8 horizontal pixels interpolating b0 -> b1 over 8 px. */
static inline void fx_mist_span8_neon(
    uint8_t *dst, uint32_t x, uint8_t b0_u8, uint8_t b1_u8,
    uint8x8_t v_wx8, uint8x8_t v_iwx8,
    int is_black_mist, int16x8_t v_alpha_s16, uint8x8_t v_alpha_u8,
    int use_grain, int is_hp5, uint8x8_t v_amp,
    uint32_t fine_off, uint32_t clump_off) {
    uint8x8_t b0 = vdup_n_u8(b0_u8);
    uint8x8_t b1 = vdup_n_u8(b1_u8);
    uint8x8_t bloom = vrshrn_n_u16(vmlal_u8(vmull_u8(b0, v_iwx8), b1, v_wx8), 3);

    uint8x8_t p = vld1_u8(dst);
    int16x8_t out16;
    if (is_black_mist) {
        uint8x8_t t = vshrn_n_u16(vmull_u8(vmvn_u8(p), bloom), 8);
        uint8x8_t add = vshrn_n_u16(vmull_u8(t, v_alpha_u8), 8);
        out16 = vreinterpretq_s16_u16(vmovl_u8(vqadd_u8(p, add)));
    } else {
        int16x8_t p16 = vreinterpretq_s16_u16(vmovl_u8(p));
        int16x8_t diff = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(bloom)), p16);
        out16 = vaddq_s16(p16, vshrq_n_s16(vmulq_s16(diff, v_alpha_s16), 8));
    }

    if (use_grain) {
        uint8x8_t cy = vqmovun_s16(out16);
        uint8x8_t env = vshrn_n_u16(vmull_u8(cy, vmvn_u8(cy)), 8);
        int8x8_t fine = vld1_s8(k_fx_grain_tile + ((x + fine_off) & 511u));
        int8x8_t c8 = vld1_s8(k_fx_grain_tile + (((x >> 1) + clump_off) & 511u));
        int8x8_t clump = vzip1_s8(c8, c8);
        int8x8_t n = is_hp5
            ? vrhadd_s8(clump, vrhadd_s8(clump, fine))
            : vrhadd_s8(fine, clump);
        int16x8_t sc = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(env, v_amp), 4));
        out16 = vaddq_s16(out16, vshrq_n_s16(vmulq_s16(vmovl_s8(n), sc), 9));
    }

    vst1_u8(dst, vqmovun_s16(out16));
}

/* Apply Mist (+ optional fused Grain) to 16 horizontal pixels interpolating b0 -> b1 over 16 px. */
static inline void fx_mist_span16_neon(
    uint8_t *dst, uint32_t x, uint8_t b0_u8, uint8_t b1_u8,
    uint8x8_t v_wx_lo, uint8x8_t v_iwx_lo, uint8x8_t v_wx_hi, uint8x8_t v_iwx_hi,
    int is_black_mist, int16x8_t v_alpha_s16, uint8x8_t v_alpha_u8,
    int use_grain, int is_hp5, uint8x8_t v_amp,
    uint32_t fine_off, uint32_t clump_off) {
    uint8x8_t b0 = vdup_n_u8(b0_u8);
    uint8x8_t b1 = vdup_n_u8(b1_u8);
    uint8x8_t bl_lo = vrshrn_n_u16(vmlal_u8(vmull_u8(b0, v_iwx_lo), b1, v_wx_lo), 4);
    uint8x8_t bl_hi = vrshrn_n_u16(vmlal_u8(vmull_u8(b0, v_iwx_hi), b1, v_wx_hi), 4);

    uint8x16_t p16 = vld1q_u8(dst);
    uint8x8_t p_lo = vget_low_u8(p16);
    uint8x8_t p_hi = vget_high_u8(p16);

    int16x8_t o_lo, o_hi;
    if (is_black_mist) {
        uint8x8_t t_lo = vshrn_n_u16(vmull_u8(vmvn_u8(p_lo), bl_lo), 8);
        uint8x8_t t_hi = vshrn_n_u16(vmull_u8(vmvn_u8(p_hi), bl_hi), 8);
        uint8x8_t a_lo = vshrn_n_u16(vmull_u8(t_lo, v_alpha_u8), 8);
        uint8x8_t a_hi = vshrn_n_u16(vmull_u8(t_hi, v_alpha_u8), 8);
        o_lo = vreinterpretq_s16_u16(vmovl_u8(vqadd_u8(p_lo, a_lo)));
        o_hi = vreinterpretq_s16_u16(vmovl_u8(vqadd_u8(p_hi, a_hi)));
    } else {
        int16x8_t ps_lo = vreinterpretq_s16_u16(vmovl_u8(p_lo));
        int16x8_t ps_hi = vreinterpretq_s16_u16(vmovl_u8(p_hi));
        int16x8_t d_lo  = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(bl_lo)), ps_lo);
        int16x8_t d_hi  = vsubq_s16(vreinterpretq_s16_u16(vmovl_u8(bl_hi)), ps_hi);
        o_lo = vaddq_s16(ps_lo, vshrq_n_s16(vmulq_s16(d_lo, v_alpha_s16), 8));
        o_hi = vaddq_s16(ps_hi, vshrq_n_s16(vmulq_s16(d_hi, v_alpha_s16), 8));
    }

    if (use_grain) {
        uint8x8_t cy_lo = vqmovun_s16(o_lo);
        uint8x8_t cy_hi = vqmovun_s16(o_hi);
        uint8x8_t env_lo = vshrn_n_u16(vmull_u8(cy_lo, vmvn_u8(cy_lo)), 8);
        uint8x8_t env_hi = vshrn_n_u16(vmull_u8(cy_hi, vmvn_u8(cy_hi)), 8);

        int8x16_t fine = vld1q_s8(k_fx_grain_tile + ((x + fine_off) & 511u));
        int8x8_t c8 = vld1_s8(k_fx_grain_tile + (((x >> 1) + clump_off) & 511u));
        int8x16_t c16 = vcombine_s8(c8, c8);
        int8x16_t clump = vzip1q_s8(c16, c16);
        int8x16_t n = is_hp5
            ? vrhaddq_s8(clump, vrhaddq_s8(clump, fine))
            : vrhaddq_s8(fine, clump);

        int16x8_t sc_lo = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(env_lo, v_amp), 4));
        int16x8_t sc_hi = vreinterpretq_s16_u16(vshrq_n_u16(vmull_u8(env_hi, v_amp), 4));
        o_lo = vaddq_s16(o_lo, vshrq_n_s16(vmulq_s16(vmovl_s8(vget_low_s8(n)), sc_lo), 9));
        o_hi = vaddq_s16(o_hi, vshrq_n_s16(vmulq_s16(vmovl_high_s8(n), sc_hi), 9));
    }

    vst1q_u8(dst, vcombine_u8(vqmovun_s16(o_lo), vqmovun_s16(o_hi)));
}
#endif

/* Fast band-streaming Mist (+ optional fused Grain) pass supporting cell_shift=4 (16x16 LV)
 * and cell_shift=5 (32x32 Still JPEG), NEON 16 px/iter on AArch64. */
static __attribute__((noinline)) void fx_apply_mist_fast(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t cell_shift, int is_black_mist, int32_t mist_alpha,
    int use_grain, int is_hp5, int32_t grain_amp, uint32_t seed) {
    uint32_t cell_size = 1u << cell_shift;
    uint32_t cell_mask = cell_size - 1u;
    uint32_t v_shift   = cell_shift + 8u;
    uint32_t v_round   = 1u << (v_shift - 1u);
    uint32_t gw = (w + cell_size - 1u) >> cell_shift;
    uint32_t gh = (h + cell_size - 1u) >> cell_shift;
    if (gw == 0u || gw > FX_MAX_GRID_W || gh == 0u) {
        return;
    }

    uint16_t hrow[3][FX_MAX_GRID_W];
    uint16_t vrow[2][FX_MAX_GRID_W];
    uint8_t  row_bloom[FX_MAX_GRID_W + 2u];

    fx_inv_band(y_buf, w, h, stride, 0u, cell_shift);
    fx_build_band_row_fast(y_buf, w, h, stride, 0u, gw, cell_shift, is_black_mist, hrow[0]);
    if (gh > 1u) {
        fx_inv_band(y_buf, w, h, stride, 1u, cell_shift);
        fx_build_band_row_fast(y_buf, w, h, stride, 1u, gw, cell_shift, is_black_mist, hrow[1]);
    } else {
        for (uint32_t bx = 0u; bx < gw; bx++) {
            hrow[1][bx] = hrow[0][bx];
        }
    }
    fx_vblur_row(hrow[0], hrow[0], hrow[1], gw, vrow[0]);

#if defined(__aarch64__) && defined(__ARM_NEON)
    static const uint8_t k_wx8[8]    = { 0u,  1u,  2u,  3u,  4u,  5u,  6u,  7u};
    static const uint8_t k_iwx8[8]   = { 8u,  7u,  6u,  5u,  4u,  3u,  2u,  1u};
    static const uint8_t k_wx_lo[8]  = { 0u,  1u,  2u,  3u,  4u,  5u,  6u,  7u};
    static const uint8_t k_iwx_lo[8] = {16u, 15u, 14u, 13u, 12u, 11u, 10u,  9u};
    static const uint8_t k_wx_hi[8]  = { 8u,  9u, 10u, 11u, 12u, 13u, 14u, 15u};
    static const uint8_t k_iwx_hi[8] = { 8u,  7u,  6u,  5u,  4u,  3u,  2u,  1u};
    const uint8x8_t v_wx8       = vld1_u8(k_wx8);
    const uint8x8_t v_iwx8      = vld1_u8(k_iwx8);
    const uint8x8_t v_wx_lo     = vld1_u8(k_wx_lo);
    const uint8x8_t v_iwx_lo    = vld1_u8(k_iwx_lo);
    const uint8x8_t v_wx_hi     = vld1_u8(k_wx_hi);
    const uint8x8_t v_iwx_hi    = vld1_u8(k_iwx_hi);
    const int16x8_t v_alpha_s16 = vdupq_n_s16((int16_t)mist_alpha);
    const uint8x8_t v_alpha_u8  = vdup_n_u8((uint8_t)mist_alpha);
    const uint8x8_t v_amp       = vdup_n_u8((uint8_t)grain_amp);
#endif

    for (uint32_t by = 0u; by < gh; by++) {
        uint32_t cur_slot  = by % 3u;
        uint32_t next_slot = (by + 1u) % 3u;
        uint32_t n2_slot   = (by + 2u) % 3u;

        if (by + 2u < gh) {
            fx_inv_band(y_buf, w, h, stride, by + 2u, cell_shift);
            fx_build_band_row_fast(y_buf, w, h, stride, by + 2u, gw, cell_shift, is_black_mist, hrow[n2_slot]);
            fx_vblur_row(hrow[cur_slot], hrow[next_slot], hrow[n2_slot], gw, vrow[(by + 1u) & 1u]);
        } else if (by + 1u < gh) {
            fx_vblur_row(hrow[cur_slot], hrow[next_slot], hrow[next_slot], gw, vrow[(by + 1u) & 1u]);
        } else {
            for (uint32_t bx = 0u; bx < gw; bx++) {
                vrow[(by + 1u) & 1u][bx] = vrow[by & 1u][bx];
            }
        }

        const uint16_t *vr0 = vrow[by & 1u];
        const uint16_t *vr1 = vrow[(by + 1u) & 1u];

        uint32_t y0 = by << cell_shift;
        uint32_t y1 = y0 + cell_size;
        if (y1 > h) {
            y1 = h;
        }

        for (uint32_t y = y0; y < y1; y++) {
            uint8_t *row = y_buf + (uint64_t)y * (uint64_t)stride;
            uint32_t wy  = y - y0;
            uint32_t iwy = cell_size - wy;

            for (uint32_t bx = 0u; bx < gw; bx++) {
                uint32_t v = ((uint32_t)vr0[bx] * iwy + (uint32_t)vr1[bx] * wy + v_round) >> v_shift;
                row_bloom[bx] = (uint8_t)((v > 255u) ? 255u : v);
            }
            row_bloom[gw] = row_bloom[gw - 1u];

            uint32_t fine_off  = use_grain ? fx_row_hash_off(y, seed) : 0u;
            uint32_t clump_off = use_grain ? fx_row_hash_off(y >> 1, seed ^ 0xA5A55A5Au) : 0u;
            uint32_t x = 0u;

#if defined(__aarch64__) && defined(__ARM_NEON)
            if (cell_shift == 3u) {
                for (uint32_t bx = 0u; x + 8u <= w; x += 8u, bx++) {
                    fx_mist_span8_neon(
                        row + x, x, row_bloom[bx], row_bloom[bx + 1u],
                        v_wx8, v_iwx8,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                }
            } else if (cell_shift == 4u) {
                for (uint32_t bx = 0u; x + 16u <= w; x += 16u, bx++) {
                    fx_mist_span16_neon(
                        row + x, x, row_bloom[bx], row_bloom[bx + 1u],
                        v_wx_lo, v_iwx_lo, v_wx_hi, v_iwx_hi,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                }
            } else if (cell_shift == 5u) {
                for (uint32_t bx = 0u; x + 32u <= w; x += 32u, bx++) {
                    uint8_t b0 = row_bloom[bx];
                    uint8_t b1 = row_bloom[bx + 1u];
                    uint8_t bm = (uint8_t)(((uint32_t)b0 + (uint32_t)b1 + 1u) >> 1);
                    fx_mist_span16_neon(
                        row + x, x, b0, bm,
                        v_wx_lo, v_iwx_lo, v_wx_hi, v_iwx_hi,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                    fx_mist_span16_neon(
                        row + x + 16u, x + 16u, bm, b1,
                        v_wx_lo, v_iwx_lo, v_wx_hi, v_iwx_hi,
                        is_black_mist, v_alpha_s16, v_alpha_u8,
                        use_grain, is_hp5, v_amp, fine_off, clump_off);
                }
            }
#endif
            for (; x < w; x++) {
                uint32_t bx0 = x >> cell_shift;
                uint32_t wx  = x & cell_mask;
                uint32_t iwx = cell_size - wx;
                int32_t bloom = (int32_t)(((uint32_t)row_bloom[bx0] * iwx +
                                           (uint32_t)row_bloom[bx0 + 1u] * wx + (cell_size >> 1)) >> cell_shift);
                int32_t p = (int32_t)row[x];
                int32_t out_y;
                if (is_black_mist) {
                    int32_t add = ((((255 - p) * bloom) >> 8) * mist_alpha) >> 8;
                    out_y = p + add;
                } else {
                    out_y = p + ((mist_alpha * (bloom - p)) >> 8);
                }
                if (use_grain) {
                    int32_t cy = (out_y < 0) ? 0 : ((out_y > 255) ? 255 : out_y);
                    int32_t env = (cy * (255 - cy)) >> 8;
                    int32_t fine = (int32_t)k_fx_grain_tile[(x + fine_off) & 511u];
                    int32_t clump = (int32_t)k_fx_grain_tile[((x >> 1) + clump_off) & 511u];
                    int32_t n = is_hp5 ? ((clump * 3 + fine + 2) >> 2) : ((clump + fine + 1) >> 1);
                    int32_t sc = (env * grain_amp) >> 4;
                    out_y += (n * sc) >> 9;
                }
                row[x] = fx_clamp_u8(out_y);
            }
            fx_dcache_clean_inv_nodsb(row, w);
        }
    }
    fx_dsb_sy();
}

static void fx_apply_y_plane_fast(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t mist_mode, uint32_t grain_mode, uint32_t seed, uint32_t cell_shift) {
    if (!y_buf || w == 0u || h == 0u || stride < w) {
        return;
    }
    int use_mist = (mist_mode != Z52_PHOTO_FX_MIST_OFF && mist_mode <= Z52_PHOTO_FX_MIST_MAX) ? 1 : 0;
    int is_black_mist = (mist_mode >= Z52_PHOTO_FX_MIST_BLACK_20) ? 1 : 0;
    int32_t mist_alpha = 0;
    switch (mist_mode) {
        case Z52_PHOTO_FX_MIST_WHITE_20: mist_alpha = 51;  break;
        case Z52_PHOTO_FX_MIST_WHITE_35: mist_alpha = 90;  break;
        case Z52_PHOTO_FX_MIST_WHITE_50: mist_alpha = 128; break;
        case Z52_PHOTO_FX_MIST_BLACK_20: mist_alpha = 90;  break;
        case Z52_PHOTO_FX_MIST_BLACK_35: mist_alpha = 155; break;
        case Z52_PHOTO_FX_MIST_BLACK_50: mist_alpha = 220; break;
        default: mist_alpha = 0; break;
    }

    int use_grain = (grain_mode != Z52_PHOTO_FX_GRAIN_OFF && grain_mode <= Z52_PHOTO_FX_GRAIN_MAX) ? 1 : 0;
    int is_hp5 = (grain_mode >= Z52_PHOTO_FX_GRAIN_HP5_LO) ? 1 : 0;
    int32_t grain_amp = 0;
    switch (grain_mode) {
        case Z52_PHOTO_FX_GRAIN_FUJI_LO: grain_amp = 10; break;
        case Z52_PHOTO_FX_GRAIN_FUJI_MD: grain_amp = 18; break;
        case Z52_PHOTO_FX_GRAIN_FUJI_HI: grain_amp = 28; break;
        case Z52_PHOTO_FX_GRAIN_HP5_LO:  grain_amp = 14; break;
        case Z52_PHOTO_FX_GRAIN_HP5_MD:  grain_amp = 24; break;
        case Z52_PHOTO_FX_GRAIN_HP5_HI:  grain_amp = 38; break;
        default: grain_amp = 0; break;
    }

    if (!use_mist && !use_grain) {
        return;
    }
    if (!use_mist) {
        fx_apply_grain_only_fast(y_buf, w, h, stride, is_hp5, grain_amp, seed);
    } else {
        fx_apply_mist_fast(y_buf, w, h, stride, cell_shift, is_black_mist, mist_alpha,
                           use_grain, is_hp5, grain_amp, seed);
    }
}

void z52_photo_fx_apply_y_plane(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t mist_mode, uint32_t grain_mode, uint32_t seed) {
    fx_apply_y_plane_fast(y_buf, w, h, stride, mist_mode, grain_mode, seed, FX_CELL_SHIFT);
}

static void fx_lv_grade_frame(
    volatile z52_photo_fx_state_t *st,
    uint64_t desc,
    uint32_t buf_w, uint32_t buf_h,
    uint32_t ystride,
    uint32_t crop_x0, int32_t crop_y0,
    uint32_t crop_x1, uint32_t crop_y1) {
    uint32_t lv_mist  = st->mist_mode;
    uint32_t lv_grain = st->grain_mode;
    if (lv_mist == Z52_PHOTO_FX_MIST_OFF && lv_grain == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }

    /* Photo LiveView only (shoot_mode == 0, disp_state <= 1, never collide with False Color) */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (shoot_mode != 0u || disp_state > 1u || z52_core_ram()->lv.fc_lut_va != 0ULL) {
        return;
    }

    if ((desc & 3ULL) != 0ULL || z52_mem_to_pa(desc, FW_LV_DESC_MIN_SIZE) == 0ULL) {
        return;
    }

    uint32_t fmt = *(volatile const uint32_t *)(uintptr_t)(desc + FW_LV_DESC_FMT_OFF);
    if (fmt != 3u && fmt != 4u) {
        return;
    }

    if (crop_y0 < 0) {
        crop_y0 = 0;
    }
    uint32_t uy0 = (uint32_t)crop_y0;
    if (crop_x1 <= crop_x0 || crop_y1 <= uy0) {
        return;
    }
    uint32_t crop_w = crop_x1 - crop_x0;
    uint32_t crop_h = crop_y1 - uy0;
    if (crop_w < 64u || crop_w > 2048u || crop_h < 64u || crop_h > 1536u) {
        return;
    }
    if (ystride == 0u || ystride > 4096u || crop_x0 + crop_w > ystride) {
        return;
    }
    if ((buf_w != 0u && crop_x0 + crop_w > buf_w) ||
        (buf_h != 0u && uy0 + crop_h > buf_h)) {
        return;
    }

    uint64_t raw_y   = *(volatile const uint64_t *)(uintptr_t)(desc + FW_LV_DESC_Y_VA_OFF);
    uint64_t y_addr  = raw_y + (uint64_t)ystride * (uint64_t)uy0;
    uint64_t y_bytes = (uint64_t)ystride * (uint64_t)crop_h;
    if (y_addr < raw_y) {
        return;
    }
    uint64_t y_pa = z52_mem_to_pa(y_addr, y_bytes);
    uint64_t y_va = z52_mem_to_cacheable(y_addr, y_bytes);
    if (!y_pa || !y_va) {
        return;
    }

    /* Non-blocking dedicated atomic lock prevents concurrent/nested overlap on DRAM */
    if (__atomic_exchange_n(&st->lv_busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }
    z52_lv_pipe_cache_t *cache = z52_lv_pipe_cache();
    fx_lv_cache_init_if_needed(cache);

    uint8_t *y_crop  = (uint8_t *)(uintptr_t)y_va + crop_x0;
    uint64_t cfg_key = (uint64_t)((lv_mist & 0xFFu) | ((lv_grain & 0xFFu) << 8));
    uint32_t crop_xy = crop_x0 | (crop_w << 16);
    uint32_t crop_wh = crop_h | (fmt << 16);
    uint32_t pre_fp  = fx_lv_sample_fp(y_crop, crop_w, crop_h, ystride, 1);

    /* 8-slot ring guard: skip duplicate VSYNC / EVF+LCD re-submits without skipping fresh frames */
    if (fx_lv_guard_check(cache, y_pa, cfg_key, crop_xy, crop_wh, pre_fp)) {
        __atomic_store_n(&st->lv_busy, 0u, __ATOMIC_RELEASE);
        return;
    }

    /* Theoretical alignment with 6048x4032 Still JPEG (32x32 cells -> 32/6048 = 0.529% width):
     *   - Mist: cell_shift=3 (8x8) for W < 2048 (0.50-0.78% width), cell_shift=4 (16x16) for W >= 2048.
     *   - Grain: static spatial seed prevents 60 FPS temporal integration (1/sqrt(N)) attenuation,
     *     preserving exact 1:1 per-pixel RMS contrast with the final Still JPEG. */
    uint32_t lv_cell_shift = (crop_w >= 2048u) ? 4u : 3u;
    uint32_t seed          = 0x5A35F11Au;

    fx_apply_y_plane_fast(y_crop, crop_w, crop_h, ystride, lv_mist, lv_grain, seed, lv_cell_shift);

    uint32_t post_fp = fx_lv_sample_fp(y_crop, crop_w, crop_h, ystride, 0);
    fx_lv_guard_record(cache, y_pa, cfg_key, crop_xy, crop_wh, pre_fp, post_fp);

    st->last_lv_y_pa = y_pa;
    st->lv_frames    = st->lv_frames + 1u;
    __atomic_store_n(&st->lv_busy, 0u, __ATOMIC_RELEASE);
    /* On lever changes LV submissions can resume before periodic ticks. */
    fx_update_badge(st);
}

void z52_photo_fx_lv_submit_before(uint64_t *regs) {
    if (!regs) {
        return;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC || !z52_feature_enabled(Z52_FEAT_PHOTO_FX)) {
        return;
    }
    if (st->mist_mode == Z52_PHOTO_FX_MIST_OFF && st->grain_mode == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }

    uint64_t req = regs[0];
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) {
        return;
    }
    /* Only cmd_type == 0 is LiveView Direct Input (never touch OSD/graphics commands 1..4) */
    if (*(volatile const uint32_t *)(uintptr_t)req != 0u) {
        return;
    }

    if (st->lv_task_active == 0u) {
        st->lv_task_active = 1u;
        fx_dmb_ishst();
    }

    uint32_t dim      = *(volatile const uint32_t *)(uintptr_t)FW_DISP_DRV_DIM_VA;
    uint32_t buf_w    = dim & 0xFFFFu;
    uint32_t buf_h    = (dim >> 16) & 0x3FFFu;
    uint32_t ystride  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_Y_STRIDE_VA;
    uint32_t crop_x0  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X0_VA;
    int32_t  crop_y0  = (int32_t)*(volatile const int16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y0_VA;
    uint32_t crop_x1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X1_VA;
    uint32_t crop_y1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y1_VA;

    if (*(volatile const uint8_t *)(uintptr_t)(req + 0x14ULL) != 0u) {
        buf_w   = *(volatile const uint16_t *)(uintptr_t)(req + 0x16ULL);
        buf_h   = *(volatile const uint16_t *)(uintptr_t)(req + 0x18ULL);
        ystride = *(volatile const uint16_t *)(uintptr_t)(req + 0x1AULL);
    }
    if (*(volatile const uint8_t *)(uintptr_t)(req + 0x1EULL) != 0u) {
        crop_x0 = *(volatile const uint16_t *)(uintptr_t)(req + 0x20ULL);
        crop_y0 = (int32_t)*(volatile const int16_t *)(uintptr_t)(req + 0x22ULL);
        crop_x1 = *(volatile const uint16_t *)(uintptr_t)(req + 0x24ULL);
        crop_y1 = *(volatile const uint16_t *)(uintptr_t)(req + 0x26ULL);
    }

    fx_lv_grade_frame(st, req + 0x08ULL, buf_w, buf_h, ystride, crop_x0, crop_y0, crop_x1, crop_y1);
}

/* Slot 17 fallback (0x402D5C28 -> bl 0x402D9094): exits immediately once Slot 53 is active. */
void z52_photo_fx_lv_disp_before(uint64_t *regs) {
    if (!regs) {
        return;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC || st->lv_task_active != 0u ||
        !z52_feature_enabled(Z52_FEAT_PHOTO_FX)) {
        return;
    }
    if (st->mist_mode == Z52_PHOTO_FX_MIST_OFF && st->grain_mode == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }

    uint32_t dim      = *(volatile const uint32_t *)(uintptr_t)FW_DISP_DRV_DIM_VA;
    uint32_t buf_w    = dim & 0xFFFFu;
    uint32_t buf_h    = (dim >> 16) & 0x3FFFu;
    uint32_t ystride  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_Y_STRIDE_VA;
    uint32_t crop_x0  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X0_VA;
    int32_t  crop_y0  = (int32_t)*(volatile const int16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y0_VA;
    uint32_t crop_x1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X1_VA;
    uint32_t crop_y1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y1_VA;

    fx_lv_grade_frame(st, regs[0], buf_w, buf_h, ystride, crop_x0, crop_y0, crop_x1, crop_y1);
}

/* Keep the Assist row and all capture buffers untouched. Only claim a fully
 * transparent rectangle on the active OSD. A distinct alpha per effect lets
 * us recognize our own pixels across Nikon's buffer flips. */
enum { FX_X = 8, FX_Y = 132, FX_W = 68, FX_H = 30, FX_ALPHA = 248 };

static void fx_paint_badge(volatile z52_photo_fx_state_t *st) {
    uint32_t badge = 0u;
    if ((st->mist_mode || st->grain_mode) && z52_feature_enabled(Z52_FEAT_PHOTO_FX) &&
        *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA == 0u &&
        *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA <= 1u &&
        !z52_core_ram()->lv.fc_lut_va) {
        badge = (st->mist_mode ? 1u : 0u) | (st->grain_mode ? 2u : 0u);
    }
    if (!badge && !st->badge_planes[0] && !st->badge_planes[1] && !st->badge_planes[2]) return;

    z52_osd_surface_t s;
    if (!z52_osd_acquire(&s, FX_X + FX_W, FX_Y + FX_H)) return;
    s.alpha = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.alpha, s.astride * (FX_Y + FX_H));
    s.color = (volatile uint8_t *)(uintptr_t)z52_mem_to_cacheable(
        (uintptr_t)s.color, s.stride * (FX_Y + FX_H));
    if (!s.alpha || !s.color) return;

    /* Retire a plane only when it is current. Never follow a stale DMA pointer. */
    uint64_t plane = (uintptr_t)s.alpha;
    unsigned slot = 0;
    while (slot < 3 && st->badge_planes[slot] != plane) ++slot;
    if (!badge && slot == 3) return;

    uint8_t first = 0;
    int occupied = 0;
    for (unsigned y = FX_Y; y < FX_Y + FX_H; ++y) {
        volatile uint8_t *a = s.alpha + y * s.astride + FX_X;
        z52_mem_dcache_inv((const void *)a, FX_W);
        if (y == FX_Y) first = a[0];
        for (unsigned x = 0; x < FX_W; ++x) occupied |= a[x] != first;
    }
    if (occupied || (first && (slot == 3 || first <= FX_ALPHA || first > FX_ALPHA + 3))) {
        if (slot < 3) st->badge_planes[slot] = 0;
        return;
    }
    if (!badge) {
        if (first) z52_osd_clear_rect(&s, FX_X, FX_Y, FX_W, FX_H);
        st->badge_planes[slot] = 0;
        return;
    }
    if (first == FX_ALPHA + badge) return;
    z52_osd_record_alpha_ring(st->badge_planes, plane);
    for (unsigned y = FX_Y; y < FX_Y + FX_H; ++y)
        z52_mem_dcache_inv((const void *)(s.color + y * s.stride + FX_X * 2), FX_W * 2);

    z52_yuva_t white = {235, 128, 128, FX_ALPHA + badge};
    z52_yuva_t black = {16, 128, 128, FX_ALPHA + badge};
    z52_osd_fill_box(&s, FX_X, FX_Y, FX_W, FX_H, black, white);
    const char *label = badge == 1 ? "MIST" : badge == 2 ? "GRN" : "M G";
    z52_osd_draw_text_2x(&s, FX_X + (badge == 1 ? 8 : 15), FX_Y + 8, label, white);
    if (badge == 3) {
        z52_osd_fill_box(&s, FX_X + 28, FX_Y + 14, 12, 2, white, white);
        z52_osd_fill_box(&s, FX_X + 32, FX_Y + 10, 2, 10, white, white);
    }
}

static void fx_update_badge(volatile z52_photo_fx_state_t *st) {
    /* Never stall the display task waiting for a concurrent tick. */
    if (__atomic_exchange_n(&st->badge_busy, 1u, __ATOMIC_ACQUIRE)) return;
    fx_paint_badge(st);
    __atomic_store_n(&st->badge_busy, 0u, __ATOMIC_RELEASE);
}

static uint64_t fx_resolve_jpeg_mmio(const uint64_t *regs) {
    if (!regs) {
        return 0ULL;
    }
    uint64_t desc = regs[0];
    if (desc >= FW_DRAM_BASE && desc + 16ULL <= FW_DRAM_LIMIT) {
        uint64_t c0 = *(volatile const uint64_t *)(uintptr_t)desc;
        if (c0 == Z52_PHOTO_FX_JPEG0_MMIO || c0 == Z52_PHOTO_FX_JPEG1_MMIO) {
            return c0;
        }
        uint64_t c1 = *(volatile const uint64_t *)(uintptr_t)(desc + 8ULL);
        if (c1 == Z52_PHOTO_FX_JPEG0_MMIO || c1 == Z52_PHOTO_FX_JPEG1_MMIO) {
            return c1;
        }
    }
    return 0ULL;
}

void z52_photo_fx_tick(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);

    if (st->dedup_ttl > 0u) {
        uint32_t next_ttl = st->dedup_ttl - 1u;
        st->dedup_ttl = next_ttl;
        if (next_ttl == 0u) {
            st->last_y_pa = 0ULL;
            st->dedup_cfg = 0u;
        }
    }

    fx_update_badge(st);
}

void z52_photo_fx_pre_jpeg(uint64_t *regs) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    if (st->magic != Z52_PHOTO_FX_MAGIC || !z52_feature_enabled(Z52_FEAT_PHOTO_FX)) {
        return;
    }
    uint32_t mist_mode  = st->mist_mode;
    uint32_t grain_mode = st->grain_mode;
    if (mist_mode == Z52_PHOTO_FX_MIST_OFF && grain_mode == Z52_PHOTO_FX_GRAIN_OFF) {
        return;
    }

    /* Strictly gate to Photo mode (0) and non-Playback (disp_state != 2 && != 3) */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (shoot_mode != 0u || disp_state == 2u || disp_state == 3u) {
        return;
    }

    /* Auto-bypass HSFC+ C15/C30 high-speed bursts (IMB layout selector == 1) */
    uint32_t imb_layout = *(volatile const uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA;
    if (imb_layout == 1u) {
        st->hsfc_bypasses++;
        return;
    }

    uint64_t mmio = fx_resolve_jpeg_mmio(regs);
    if (!mmio) {
        return;
    }
    if ((fx_mmio_rd32(mmio, FX_JPEG_R_MODE) & 0xFFu) != FX_JPEG_MODE_ENCODE) {
        return;
    }

    uint32_t stride   = fx_mmio_rd32(mmio, FX_JPEG_R_Y_STRIDE);
    uint32_t uvstride = fx_mmio_rd32(mmio, FX_JPEG_R_UV_STRIDE);
    uint32_t w        = fx_mmio_rd32(mmio, FX_JPEG_R_WIDTH);
    uint32_t h        = fx_mmio_rd32(mmio, FX_JPEG_R_HEIGHT);
    uint64_t y_bus    = (uint64_t)fx_mmio_rd32(mmio, FX_JPEG_R_Y_ADDR) << 4;

    if (w == 0u || w > FX_JPEG_MAX_W || (w & 1u) != 0u ||
        h == 0u || h > FX_JPEG_MAX_H || (h & 1u) != 0u ||
        stride < w || stride > FX_JPEG_MAX_STRIDE || uvstride != stride) {
        st->skipped_frames++;
        return;
    }

    uint64_t plane = (uint64_t)stride * (uint64_t)h;
    if (plane == 0ULL || plane > FX_JPEG_MAX_PLANE) {
        st->skipped_frames++;
        return;
    }

    uint64_t y_pa = z52_mem_to_pa(y_bus, plane);
    if (!y_pa) {
        st->skipped_frames++;
        return;
    }
    uint64_t y_va = z52_mem_to_cacheable(y_pa, plane);
    if (!y_va) {
        st->skipped_frames++;
        return;
    }

    uint32_t cfg = (mist_mode & 0xFFu) | ((grain_mode & 0xFFu) << 8);
    if (st->dedup_ttl > 0u && st->dedup_cfg == cfg && st->last_y_pa == y_pa) {
        st->skipped_frames++;
        return;
    }

    uint32_t seq  = st->frame_seq++;
    uint32_t seed = (seq * 0x9E3779B1u) ^ 0x5A35F11Au;

    /* Unified NEON + L1D/L2 streaming dcache inv/clean_inv (~35-65 ms on 24 MP JPEG) */
    z52_photo_fx_apply_y_plane((uint8_t *)(uintptr_t)y_va, w, h, stride, mist_mode, grain_mode, seed);

    st->last_y_pa        = y_pa;
    st->dedup_cfg        = cfg;
    st->dedup_ttl        = Z52_PHOTO_FX_DEDUP_TICKS;
    st->last_w           = w;
    st->last_h           = h;
    st->processed_frames++;
    fx_dmb_ishst();
}

/* ---- Native Menu Callbacks ---- */

uint32_t z52_photo_fx_mist_menu_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    uint32_t m = st->mist_mode;
    return (m <= Z52_PHOTO_FX_MIST_MAX) ? m : Z52_PHOTO_FX_MIST_OFF;
}

void z52_photo_fx_mist_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_FX_MIST_MAX) {
        mode = Z52_PHOTO_FX_MIST_OFF;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    st->mist_mode = mode;
    st->last_y_pa = 0ULL;
    st->dedup_ttl = 0u;
    if (mode != Z52_PHOTO_FX_MIST_OFF) {
        z52_gate_arm_from_menu();
    }
    fx_dmb_ishst();
}

uint32_t z52_photo_fx_grain_menu_get(void) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    uint32_t m = st->grain_mode;
    return (m <= Z52_PHOTO_FX_GRAIN_MAX) ? m : Z52_PHOTO_FX_GRAIN_OFF;
}

void z52_photo_fx_grain_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_FX_GRAIN_MAX) {
        mode = Z52_PHOTO_FX_GRAIN_OFF;
    }
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    st->grain_mode = mode;
    st->last_y_pa  = 0ULL;
    st->dedup_ttl  = 0u;
    if (mode != Z52_PHOTO_FX_GRAIN_OFF) {
        z52_gate_arm_from_menu();
    }
    fx_dmb_ishst();
}

/* ---- 2-row cyclic detail panel callbacks ("Mist filter" & "Film grain") ---- */

static const char *const k_mist_type_labels[3] = {
    "Type                        <  OFF  >",
    "Type                        <  White  >",
    "Type                        <  Black  >",
};

static const char *const k_mist_str_labels[3] = {
    "Strength                 <  1/4  >",
    "Strength                 <  1/2  >",
    "Strength                 <  1  >",
};

static const char *const k_mist_shorts[7] = {
    "OFF",
    "W 1/4",
    "W 1/2",
    "W 1",
    "B 1/4",
    "B 1/2",
    "B 1",
};

static const char *const k_grain_style_labels[3] = {
    "Style                        <  OFF  >",
    "Style                        <  Fuji 400  >",
    "Style                        <  HP5  >",
};

static const char *const k_grain_str_labels[3] = {
    "Strength                 <  Low  >",
    "Strength                 <  Med  >",
    "Strength                 <  High  >",
};

static const char *const k_grain_shorts[7] = {
    "OFF",
    "F400 L",
    "F400 M",
    "F400 H",
    "HP5 L",
    "HP5 M",
    "HP5 H",
};

static inline uint32_t mist_type_from_mode(uint32_t mode) {
    if (mode >= Z52_PHOTO_FX_MIST_BLACK_20 && mode <= Z52_PHOTO_FX_MIST_BLACK_50) {
        return 2u; /* Black */
    }
    if (mode >= Z52_PHOTO_FX_MIST_WHITE_20 && mode <= Z52_PHOTO_FX_MIST_WHITE_50) {
        return 1u; /* White */
    }
    return 0u; /* OFF */
}

static inline uint32_t grain_style_from_mode(uint32_t mode) {
    if (mode >= Z52_PHOTO_FX_GRAIN_HP5_LO && mode <= Z52_PHOTO_FX_GRAIN_HP5_HI) {
        return 2u; /* HP5 */
    }
    if (mode >= Z52_PHOTO_FX_GRAIN_FUJI_LO && mode <= Z52_PHOTO_FX_GRAIN_FUJI_HI) {
        return 1u; /* Fuji 400 */
    }
    return 0u; /* OFF */
}

void z52_photo_fx_mist_panel_pick(uint32_t row) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    uint32_t type = mist_type_from_mode(st->mist_mode);
    uint32_t str  = (st->mist_strength <= 2u) ? st->mist_strength : 1u;
    if (row == 0u) {
        type = (type + 1u) % 3u;
        uint32_t new_mode = (type == 0u) ? Z52_PHOTO_FX_MIST_OFF
                          : (type == 1u) ? (Z52_PHOTO_FX_MIST_WHITE_20 + str)
                                         : (Z52_PHOTO_FX_MIST_BLACK_20 + str);
        z52_photo_fx_mist_menu_pick(new_mode);
    } else if (row == 1u) {
        str = (str + 1u) % 3u;
        st->mist_strength = str;
        if (type != 0u) {
            uint32_t new_mode = (type == 1u) ? (Z52_PHOTO_FX_MIST_WHITE_20 + str)
                                             : (Z52_PHOTO_FX_MIST_BLACK_20 + str);
            z52_photo_fx_mist_menu_pick(new_mode);
        }
    }
    fx_dmb_ishst();
}

const char *z52_photo_fx_mist_panel_option_label(uint32_t row) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    if (row == 0u) {
        return k_mist_type_labels[mist_type_from_mode(st->mist_mode)];
    }
    if (row == 1u) {
        uint32_t str = (st->mist_strength <= 2u) ? st->mist_strength : 1u;
        return k_mist_str_labels[str];
    }
    return NULL;
}

const char *z52_photo_fx_mist_panel_short_label(uint32_t unused) {
    (void)unused;
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    uint32_t m = (st->mist_mode <= Z52_PHOTO_FX_MIST_MAX) ? st->mist_mode : 0u;
    return k_mist_shorts[m];
}

void z52_photo_fx_grain_panel_pick(uint32_t row) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    uint32_t style = grain_style_from_mode(st->grain_mode);
    uint32_t str   = (st->grain_strength <= 2u) ? st->grain_strength : 1u;
    if (row == 0u) {
        style = (style + 1u) % 3u;
        uint32_t new_mode = (style == 0u) ? Z52_PHOTO_FX_GRAIN_OFF
                          : (style == 1u) ? (Z52_PHOTO_FX_GRAIN_FUJI_LO + str)
                                          : (Z52_PHOTO_FX_GRAIN_HP5_LO + str);
        z52_photo_fx_grain_menu_pick(new_mode);
    } else if (row == 1u) {
        str = (str + 1u) % 3u;
        st->grain_strength = str;
        if (style != 0u) {
            uint32_t new_mode = (style == 1u) ? (Z52_PHOTO_FX_GRAIN_FUJI_LO + str)
                                              : (Z52_PHOTO_FX_GRAIN_HP5_LO + str);
            z52_photo_fx_grain_menu_pick(new_mode);
        }
    }
    fx_dmb_ishst();
}

const char *z52_photo_fx_grain_panel_option_label(uint32_t row) {
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    if (row == 0u) {
        return k_grain_style_labels[grain_style_from_mode(st->grain_mode)];
    }
    if (row == 1u) {
        uint32_t str = (st->grain_strength <= 2u) ? st->grain_strength : 1u;
        return k_grain_str_labels[str];
    }
    return NULL;
}

const char *z52_photo_fx_grain_panel_short_label(uint32_t unused) {
    (void)unused;
    volatile z52_photo_fx_state_t *st = z52_photo_fx_state();
    fx_init_if_needed(st);
    uint32_t m = (st->grain_mode <= Z52_PHOTO_FX_GRAIN_MAX) ? st->grain_mode : 0u;
    return k_grain_shorts[m];
}
