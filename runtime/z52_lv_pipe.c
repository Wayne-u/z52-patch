#include "z52_lv_pipe.h"
#include "z52_gate.h"
#include "z52_mem.h"

#if defined(__aarch64__) && defined(__ARM_NEON)
#include <arm_neon.h>
#endif

/*
 * 60-FPS Pure-RO LiveView NV12/NV16 Display Pipeline (ZERO writable .data/.bss).
 *
 * Called synchronously on every LiveView frame at 0x402D5C28 just before
 * Nikon's Display Driver submit (0x402D9094) programs DISP0/DISP1 Direct Input.
 *
 * Disassembly-verified frame descriptor (x0) & Display Driver state (0x0A02F8DE40):
 *   - *(u32*)(x0 + 0x000): format code (strictly 3=8-bit NV16, 4=8-bit NV12)
 *   - *(u64*)(x0 + 0x108): Y plane base address
 *   - *(u64*)(x0 + 0x110): UV plane base address
 *   - FW_DISP_DRV_DIM_VA       (0x0A02F8E13C): u32 buf_w | (buf_h << 16)
 *   - FW_DISP_DRV_Y_STRIDE_VA  (0x0A02F8E140): u16 y_stride (64B-aligned)
 *   - FW_DISP_DRV_UV_STRIDE_VA (0x0A02F8E142): u16 uv_stride (64B-aligned)
 *   - FW_DISP_DRV_CROP_X0_VA   (0x0A02F8E144): u16 crop_x0 (DISP +0x274, even)
 *   - FW_DISP_DRV_CROP_Y0_VA   (0x0A02F8E146): int16_t crop_y0 (row offset)
 *   - FW_DISP_DRV_CROP_X1_VA   (0x0A02F8E148): u16 crop_x1 (crop_w = x1 - x0)
 *   - FW_DISP_DRV_CROP_Y1_VA   (0x0A02F8E14A): u16 crop_y1 (crop_h = y1 - y0)
 *   - FW_DISP_VA_STATE_VA      (0x0A02F8E154): u32 disp_state (<= 1 == active LiveView)
 */

static inline uint32_t lv_fnv1a_byte(uint32_t h, uint8_t b) {
    h ^= (uint32_t)b;
    return h * 16777619u;
}

/* Row-level 64B cache maintenance helpers (caller issues dsb sy once per strip/frame). */
static inline void lv_dcache_inv_nodsb(const void *addr, uint32_t len) {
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

static inline void lv_dcache_clean_inv_nodsb(const void *addr, uint32_t len) {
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

static inline void lv_dsb_sy(void) {
#if defined(__aarch64__)
    __asm__ volatile("dsb sy" ::: "memory");
#endif
}

/* 8-point (2 rows x 4 cols) Y + UV FNV-1a fingerprint inside the active crop box.
 * When `inv_first` is non-zero, invalidates only the touched 64B cache lines so a
 * VSYNC-context guard check completes in < 1 us instead of invalidating the full frame. */
static uint32_t lv_sample_fp(
    const uint8_t *y_crop,
    const uint8_t *uv_crop,
    uint32_t w, uint32_t h,
    uint32_t ystride, uint32_t uvstride,
    int is_nv12,
    int inv_first) {
    uint32_t ys[2];
    ys[0] = (h >> 2) & ~1u;
    ys[1] = ((h * 3u) >> 2) & ~1u;

    uint32_t xs[4];
    xs[0] = (w >> 3) & ~1u;
    xs[1] = ((w * 3u) >> 3) & ~1u;
    xs[2] = ((w * 5u) >> 3) & ~1u;
    xs[3] = ((w * 7u) >> 3) & ~1u;

    if (inv_first) {
        for (uint32_t r = 0u; r < 2u; r++) {
            uint32_t yr_idx  = ys[r];
            uint32_t uvr_idx = is_nv12 ? (yr_idx >> 1) : yr_idx;
            const uint8_t *yr  = y_crop + (uint64_t)yr_idx * ystride;
            const uint8_t *uvr = uv_crop + (uint64_t)uvr_idx * uvstride;
            for (uint32_t c = 0u; c < 4u; c++) {
                uint32_t x = xs[c];
                lv_dcache_inv_nodsb(yr + x, 1u);
                lv_dcache_inv_nodsb(uvr + x, 2u);
            }
        }
        lv_dsb_sy();
    }

    uint32_t hash = 2166136261u;
    for (uint32_t r = 0u; r < 2u; r++) {
        uint32_t yr_idx  = ys[r];
        uint32_t uvr_idx = is_nv12 ? (yr_idx >> 1) : yr_idx;
        const uint8_t *yr  = y_crop + (uint64_t)yr_idx * ystride;
        const uint8_t *uvr = uv_crop + (uint64_t)uvr_idx * uvstride;
        for (uint32_t c = 0u; c < 4u; c++) {
            uint32_t x = xs[c];
            hash = lv_fnv1a_byte(hash, yr[x]);
            hash = lv_fnv1a_byte(hash, uvr[x]);
            hash = lv_fnv1a_byte(hash, uvr[x + 1u]);
        }
    }
    return hash;
}

/* Lazily unpack packed {Y0, Y1, Cb, Cr} u32[256] LUT into 3x 256B NEON planar tables. */
static void lv_prepare_fc_planar(
    z52_lv_pipe_cache_t *c,
    const uint32_t *fc_lut,
    uint64_t fc_va,
    uint32_t cur_gen) {
    if (c->magic != Z52_LV_CACHE_MAGIC) {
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
    }

    if (c->magic == Z52_LV_CACHE_MAGIC &&
        c->fc_cache_va == fc_va &&
        c->fc_cache_gen == cur_gen) {
        return;
    }

    for (uint32_t i = 0u; i < 256u; i++) {
        uint32_t w   = fc_lut[i];
        c->fc_y[i]   = (uint8_t)(w & 0xFFu);
        c->fc_cb[i]  = (uint8_t)((w >> 16) & 0xFFu);
        c->fc_cr[i]  = (uint8_t)((w >> 24) & 0xFFu);
    }
    c->fc_cache_va  = fc_va;
    c->fc_cache_gen = cur_gen;
#if defined(__aarch64__)
    __asm__ volatile("dmb ishst" ::: "memory");
#endif
    c->magic = Z52_LV_CACHE_MAGIC;
}

#if defined(__aarch64__) && defined(__ARM_NEON)

/*
 * Compute one UV row from untouched luma row `yr` using 4x64B vqtbl4q_u8/vqtbx4q_u8.
 * Processes 64 horizontal pixels (32 CbCr pairs = 64 UV bytes) per main iteration
 * with ZERO register spills (<= 15 NEON regs live), plus 32-px NEON and 2-px scalar tails.
 */
static __attribute__((noinline)) void lv_fc_uv_row_neon(
    const uint8_t *yr,
    uint8_t *uvr,
    uint32_t w,
    const uint8_t *fc_cb,
    const uint8_t *fc_cr) {
    const uint8x16_t c64 = vdupq_n_u8(64u);
    uint32_t x = 0u;

    for (; x + 64u <= w; x += 64u) {
        uint8x16_t e0 = vld2q_u8(yr + x +  0u).val[0];
        uint8x16_t e1 = vld2q_u8(yr + x + 32u).val[0];

        /* Cb lookup across 4x64B banks (each bank loaded once for both vectors) */
        uint8x16x4_t tb = vld1q_u8_x4(fc_cb + 0u);
        uint8x16_t cb0 = vqtbl4q_u8(tb, e0);
        uint8x16_t cb1 = vqtbl4q_u8(tb, e1);

        uint8x16_t i0 = vsubq_u8(e0, c64);
        uint8x16_t i1 = vsubq_u8(e1, c64);
        tb  = vld1q_u8_x4(fc_cb + 64u);
        cb0 = vqtbx4q_u8(cb0, tb, i0);
        cb1 = vqtbx4q_u8(cb1, tb, i1);

        i0  = vsubq_u8(i0, c64);
        i1  = vsubq_u8(i1, c64);
        tb  = vld1q_u8_x4(fc_cb + 128u);
        cb0 = vqtbx4q_u8(cb0, tb, i0);
        cb1 = vqtbx4q_u8(cb1, tb, i1);

        i0  = vsubq_u8(i0, c64);
        i1  = vsubq_u8(i1, c64);
        tb  = vld1q_u8_x4(fc_cb + 192u);
        cb0 = vqtbx4q_u8(cb0, tb, i0);
        cb1 = vqtbx4q_u8(cb1, tb, i1);

        /* Cr lookup across 4x64B banks (e0, e1 remain live in registers) */
        tb = vld1q_u8_x4(fc_cr + 0u);
        uint8x16_t cr0 = vqtbl4q_u8(tb, e0);
        uint8x16_t cr1 = vqtbl4q_u8(tb, e1);

        i0  = vsubq_u8(e0, c64);
        i1  = vsubq_u8(e1, c64);
        tb  = vld1q_u8_x4(fc_cr + 64u);
        cr0 = vqtbx4q_u8(cr0, tb, i0);
        cr1 = vqtbx4q_u8(cr1, tb, i1);

        i0  = vsubq_u8(i0, c64);
        i1  = vsubq_u8(i1, c64);
        tb  = vld1q_u8_x4(fc_cr + 128u);
        cr0 = vqtbx4q_u8(cr0, tb, i0);
        cr1 = vqtbx4q_u8(cr1, tb, i1);

        i0  = vsubq_u8(i0, c64);
        i1  = vsubq_u8(i1, c64);
        tb  = vld1q_u8_x4(fc_cr + 192u);
        cr0 = vqtbx4q_u8(cr0, tb, i0);
        cr1 = vqtbx4q_u8(cr1, tb, i1);

        uint8x16x2_t p0 = {{ cb0, cr0 }};
        uint8x16x2_t p1 = {{ cb1, cr1 }};
        vst2q_u8(uvr + x +  0u, p0);
        vst2q_u8(uvr + x + 32u, p1);
    }

    for (; x + 32u <= w; x += 32u) {
        uint8x16_t e0 = vld2q_u8(yr + x).val[0];
        uint8x16_t i1 = vsubq_u8(e0, c64);
        uint8x16_t i2 = vsubq_u8(i1, c64);
        uint8x16_t i3 = vsubq_u8(i2, c64);

        uint8x16_t cb0 = vqtbl4q_u8(vld1q_u8_x4(fc_cb +   0u), e0);
        cb0 = vqtbx4q_u8(cb0, vld1q_u8_x4(fc_cb +  64u), i1);
        cb0 = vqtbx4q_u8(cb0, vld1q_u8_x4(fc_cb + 128u), i2);
        cb0 = vqtbx4q_u8(cb0, vld1q_u8_x4(fc_cb + 192u), i3);

        uint8x16_t cr0 = vqtbl4q_u8(vld1q_u8_x4(fc_cr +   0u), e0);
        cr0 = vqtbx4q_u8(cr0, vld1q_u8_x4(fc_cr +  64u), i1);
        cr0 = vqtbx4q_u8(cr0, vld1q_u8_x4(fc_cr + 128u), i2);
        cr0 = vqtbx4q_u8(cr0, vld1q_u8_x4(fc_cr + 192u), i3);

        uint8x16x2_t p0 = {{ cb0, cr0 }};
        vst2q_u8(uvr + x, p0);
    }

    for (; x + 1u < w; x += 2u) {
        uint8_t luma = yr[x];
        uvr[x]       = fc_cb[luma];
        uvr[x + 1u]  = fc_cr[luma];
    }
}

/*
 * Transform two L1D-hot luma rows (NV12 2x16 block = 32 pixels/iter) in-place.
 * Entire 256-byte Y LUT resides in 16 NEON registers (v0..v15) with zero reloads.
 */
static void lv_fc_y_pair_neon(
    uint8_t *yr0,
    uint8_t *yr1,
    uint32_t w,
    const uint8_t *fc_y) {
    const uint8x16x4_t b0 = vld1q_u8_x4(fc_y +   0u);
    const uint8x16x4_t b1 = vld1q_u8_x4(fc_y +  64u);
    const uint8x16x4_t b2 = vld1q_u8_x4(fc_y + 128u);
    const uint8x16x4_t b3 = vld1q_u8_x4(fc_y + 192u);
    const uint8x16_t   c64 = vdupq_n_u8(64u);

    uint32_t x = 0u;
    for (; x + 16u <= w; x += 16u) {
        uint8x16_t a  = vld1q_u8(yr0 + x);
        uint8x16_t b  = vld1q_u8(yr1 + x);
        uint8x16_t ra = vqtbl4q_u8(b0, a);
        uint8x16_t rb = vqtbl4q_u8(b0, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b1, a);
        rb = vqtbx4q_u8(rb, b1, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b2, a);
        rb = vqtbx4q_u8(rb, b2, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b3, a);
        rb = vqtbx4q_u8(rb, b3, b);
        vst1q_u8(yr0 + x, ra);
        vst1q_u8(yr1 + x, rb);
    }

    for (; x < w; x++) {
        yr0[x] = fc_y[yr0[x]];
        yr1[x] = fc_y[yr1[x]];
    }
}

/* Transform a single luma row (NV16, 32 pixels/iter) in-place with 16-reg Y LUT. */
static void lv_fc_y_row_neon(
    uint8_t *yr,
    uint32_t w,
    const uint8_t *fc_y) {
    const uint8x16x4_t b0 = vld1q_u8_x4(fc_y +   0u);
    const uint8x16x4_t b1 = vld1q_u8_x4(fc_y +  64u);
    const uint8x16x4_t b2 = vld1q_u8_x4(fc_y + 128u);
    const uint8x16x4_t b3 = vld1q_u8_x4(fc_y + 192u);
    const uint8x16_t   c64 = vdupq_n_u8(64u);

    uint32_t x = 0u;
    for (; x + 32u <= w; x += 32u) {
        uint8x16_t a  = vld1q_u8(yr + x);
        uint8x16_t b  = vld1q_u8(yr + x + 16u);
        uint8x16_t ra = vqtbl4q_u8(b0, a);
        uint8x16_t rb = vqtbl4q_u8(b0, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b1, a);
        rb = vqtbx4q_u8(rb, b1, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b2, a);
        rb = vqtbx4q_u8(rb, b2, b);
        a  = vsubq_u8(a, c64);
        b  = vsubq_u8(b, c64);
        ra = vqtbx4q_u8(ra, b3, a);
        rb = vqtbx4q_u8(rb, b3, b);
        vst1q_u8(yr + x, ra);
        vst1q_u8(yr + x + 16u, rb);
    }

    for (; x + 16u <= w; x += 16u) {
        uint8x16_t a  = vld1q_u8(yr + x);
        uint8x16_t ra = vqtbl4q_u8(b0, a);
        a  = vsubq_u8(a, c64);
        ra = vqtbx4q_u8(ra, b1, a);
        a  = vsubq_u8(a, c64);
        ra = vqtbx4q_u8(ra, b2, a);
        a  = vsubq_u8(a, c64);
        ra = vqtbx4q_u8(ra, b3, a);
        vst1q_u8(yr + x, ra);
    }

    for (; x < w; x++) {
        yr[x] = fc_y[yr[x]];
    }
}

static void lv_apply_false_color(
    uint8_t *y_crop, uint8_t *uv_crop,
    uint32_t w, uint32_t h,
    uint32_t ystride, uint32_t uvstride,
    int is_nv12,
    const uint8_t *fc_y,
    const uint8_t *fc_cb,
    const uint8_t *fc_cr) {
    if (is_nv12) {
        for (uint32_t y = 0u; y + 1u < h; y += 2u) {
            uint8_t *yr0 = y_crop + (uint64_t)y * ystride;
            uint8_t *yr1 = yr0 + ystride;
            uint8_t *uvr = uv_crop + (uint64_t)(y >> 1) * uvstride;
            /* L1D-hot row-pair streaming: invalidate strip -> NEON -> clean&invalidate strip */
            lv_dcache_inv_nodsb(yr0, w);
            lv_dcache_inv_nodsb(yr1, w);
            lv_dcache_inv_nodsb(uvr, w);
            lv_dsb_sy();
            lv_fc_uv_row_neon(yr0, uvr, w, fc_cb, fc_cr);
            lv_fc_y_pair_neon(yr0, yr1, w, fc_y);
            lv_dcache_clean_inv_nodsb(yr0, w);
            lv_dcache_clean_inv_nodsb(yr1, w);
            lv_dcache_clean_inv_nodsb(uvr, w);
        }
    } else {
        for (uint32_t y = 0u; y < h; y++) {
            uint8_t *yr  = y_crop + (uint64_t)y * ystride;
            uint8_t *uvr = uv_crop + (uint64_t)y * uvstride;
            lv_dcache_inv_nodsb(yr, w);
            lv_dcache_inv_nodsb(uvr, w);
            lv_dsb_sy();
            lv_fc_uv_row_neon(yr, uvr, w, fc_cb, fc_cr);
            lv_fc_y_row_neon(yr, w, fc_y);
            lv_dcache_clean_inv_nodsb(yr, w);
            lv_dcache_clean_inv_nodsb(uvr, w);
        }
    }
    lv_dsb_sy();
}

#else /* Portable scalar fallback for non-NEON host unit tests */

static void lv_apply_false_color(
    uint8_t *y_crop, uint8_t *uv_crop,
    uint32_t w, uint32_t h,
    uint32_t ystride, uint32_t uvstride,
    int is_nv12,
    const uint8_t *fc_y,
    const uint8_t *fc_cb,
    const uint8_t *fc_cr) {
    if (is_nv12) {
        for (uint32_t y = 0u; y + 1u < h; y += 2u) {
            uint8_t *yr0 = y_crop + (uint64_t)y * ystride;
            uint8_t *yr1 = yr0 + ystride;
            uint8_t *uvr = uv_crop + (uint64_t)(y >> 1) * uvstride;
            for (uint32_t x = 0u; x + 1u < w; x += 2u) {
                uint8_t y00 = yr0[x];
                uint8_t y01 = yr0[x + 1u];
                uint8_t y10 = yr1[x];
                uint8_t y11 = yr1[x + 1u];
                yr0[x]      = fc_y[y00];
                yr0[x + 1u] = fc_y[y01];
                yr1[x]      = fc_y[y10];
                yr1[x + 1u] = fc_y[y11];
                uvr[x]      = fc_cb[y00];
                uvr[x + 1u] = fc_cr[y00];
            }
        }
    } else {
        for (uint32_t y = 0u; y < h; y++) {
            uint8_t *yr  = y_crop + (uint64_t)y * ystride;
            uint8_t *uvr = uv_crop + (uint64_t)y * uvstride;
            for (uint32_t x = 0u; x + 1u < w; x += 2u) {
                uint8_t y0  = yr[x];
                uint8_t y1  = yr[x + 1u];
                yr[x]       = fc_y[y0];
                yr[x + 1u]  = fc_y[y1];
                uvr[x]      = fc_cb[y0];
                uvr[x + 1u] = fc_cr[y0];
            }
        }
    }
}

#endif

/* Check 8-slot ring guard: returns 1 if this exact buffer was already graded. */
static int lv_guard_check(
    const z52_lv_pipe_cache_t *c,
    uint64_t y_pa, uint64_t uv_pa,
    uint64_t active_va, uint32_t owner, uint32_t gen,
    uint32_t crop_xy, uint32_t crop_wh,
    uint32_t pre_fp) {
    if (c->magic != Z52_LV_CACHE_MAGIC) {
        return 0;
    }
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        const z52_lv_guard_entry_t *e = &c->guard[i];
        if (e->y_pa == y_pa &&
            e->uv_pa == uv_pa &&
            e->owner == owner &&
            e->active_va == active_va &&
            e->gen == gen &&
            e->crop_xy == crop_xy &&
            e->crop_wh == crop_wh &&
            e->post_fp != e->pre_fp &&
            pre_fp == e->post_fp) {
            return 1;
        }
    }
    return 0;
}

/* Record graded buffer into 8-slot ring (updating matching PA slot in-place). */
static void lv_guard_record(
    z52_lv_pipe_cache_t *c,
    uint64_t y_pa, uint64_t uv_pa,
    uint64_t active_va, uint32_t owner, uint32_t gen,
    uint32_t crop_xy, uint32_t crop_wh,
    uint32_t pre_fp, uint32_t post_fp) {
    uint32_t slot = Z52_LV_GUARD_SLOTS;
    for (uint32_t i = 0u; i < Z52_LV_GUARD_SLOTS; i++) {
        if (c->guard[i].y_pa == y_pa && c->guard[i].uv_pa == uv_pa) {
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
    e->uv_pa     = uv_pa;
    e->active_va = active_va;
    e->owner     = owner;
    e->gen       = gen;
    e->pre_fp    = pre_fp;
    e->post_fp   = post_fp;
    e->crop_xy   = crop_xy;
    e->crop_wh   = crop_wh;
}

static void lv_pipe_grade_frame(
    uint64_t desc,
    uint32_t buf_w, uint32_t buf_h,
    uint32_t ystride, uint32_t uvstride,
    uint32_t crop_x0, int32_t crop_y0,
    uint32_t crop_x1, uint32_t crop_y1) {
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;

    /* Ultra-fast path: when False Color is disabled, exit in ~3 instructions (0% overhead).
     * Video Log LUT & Photo LV LUT execute in 0%-CPU hardware (DISP View Assist / ISP). */
    uint64_t fc_va = lv->fc_lut_va;
    if (fc_va == 0ULL || (fc_va & 3ULL) != 0ULL) {
        lv->active_owner = Z52_LV_OWNER_NONE;
        return;
    }

    /* Require active LiveView (disp_state <= 1) and Video shoot mode (1) */
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    if (disp_state > 1u) {
        return;
    }
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    if (shoot_mode != 1u) {
        lv->active_owner = Z52_LV_OWNER_NONE;
        return;
    }

    /* Validate frame descriptor pointer inside mapped DRAM */
    if ((desc & 3ULL) != 0ULL || z52_mem_to_pa(desc, FW_LV_DESC_MIN_SIZE) == 0ULL) {
        return;
    }

    /* Strict 8-bit format validation (table 0x416808E0):
     *   fmt == 3 -> DISP fmt 3 (8-bit NV16)
     *   fmt == 4 -> DISP fmt 4 (8-bit NV12)
     *   fmt == 5 -> DISP fmt 7 (10-bit NV12) and all other formats -> safely skipped! */
    uint32_t fmt = *(volatile const uint32_t *)(uintptr_t)(desc + FW_LV_DESC_FMT_OFF);
    int is_nv12;
    if (fmt == FW_LV_FMT_NV12_8BIT) {
        is_nv12 = 1;
    } else if (fmt == FW_LV_FMT_NV16_8BIT) {
        is_nv12 = 0;
    } else {
        return;
    }

    if (crop_y0 < 0 || (crop_x0 & 1u) != 0u) {
        return;
    }
    uint32_t uy0 = (uint32_t)crop_y0;
    if (crop_x1 <= crop_x0 || crop_y1 <= uy0) {
        return;
    }
    uint32_t crop_w = (crop_x1 - crop_x0) & ~1u;
    uint32_t crop_h = (crop_y1 - uy0) & ~1u;

    if (crop_w < 32u || crop_w > 1920u || crop_h < 32u || crop_h > 1080u) {
        return;
    }
    if (ystride > 4096u || uvstride > 4096u ||
        crop_x0 + crop_w > ystride || crop_x0 + crop_w > uvstride) {
        return;
    }
    if ((buf_w != 0u && crop_x0 + crop_w > buf_w) ||
        (buf_h != 0u && uy0 + crop_h > buf_h)) {
        return;
    }

    uint32_t uv_h = is_nv12 ? (crop_h >> 1) : crop_h;

    /* Match exact vertical offset arithmetic of stock 0x402D9094 and translate to
     * Write-Back Cacheable VA (0x0C40..0x0CFF for Image Bank, 0x0E00..0x0E3F for Sys DRAM). */
    uint64_t raw_y   = *(volatile const uint64_t *)(uintptr_t)(desc + FW_LV_DESC_Y_VA_OFF);
    uint64_t raw_uv  = *(volatile const uint64_t *)(uintptr_t)(desc + FW_LV_DESC_UV_VA_OFF);
    uint64_t y_disp  = (uint64_t)ystride * (uint64_t)uy0;
    uint64_t uv_row  = is_nv12 ? ((uint64_t)uy0 >> 1) : (uint64_t)uy0;
    uint64_t uv_disp = (uint64_t)uvstride * uv_row;

    uint64_t y_addr  = raw_y + y_disp;
    uint64_t uv_addr = raw_uv + uv_disp;
    if (y_addr < raw_y || uv_addr < raw_uv) {
        return;
    }

    uint64_t y_bytes  = (uint64_t)ystride * (uint64_t)crop_h;
    uint64_t uv_bytes = (uint64_t)uvstride * (uint64_t)uv_h;
    uint64_t y_pa     = z52_mem_to_pa(y_addr, y_bytes);
    uint64_t uv_pa    = z52_mem_to_pa(uv_addr, uv_bytes);
    uint64_t y_va     = z52_mem_to_cacheable(y_addr, y_bytes);
    uint64_t uv_va    = z52_mem_to_cacheable(uv_addr, uv_bytes);
    if (!y_pa || !uv_pa || !y_va || !uv_va) {
        return;
    }

    uint8_t *y_ptr   = (uint8_t *)(uintptr_t)y_va;
    uint8_t *uv_ptr  = (uint8_t *)(uintptr_t)uv_va;
    uint8_t *y_crop  = y_ptr + crop_x0;
    uint8_t *uv_crop = uv_ptr + crop_x0;

    /* Acquire non-blocking atomic lock so concurrent/nested callers can never double-grade
     * the same frame buffer or overlap NEON strips (eliminates yellow horizontal glitch line). */
    z52_lv_pipe_cache_t *cache = z52_lv_pipe_cache();
    if (__atomic_exchange_n(&cache->busy, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return;
    }

    /* 8-slot double-grade ring guard: invalidate ONLY the 8 sample cache lines (~1 us). */
    uint32_t cur_gen = lv->lut_gen;
    uint32_t crop_xy = crop_x0 | (crop_w << 16);
    uint32_t crop_wh = crop_h | ((uint32_t)is_nv12 << 16);
    uint32_t pre_fp  = lv_sample_fp(y_crop, uv_crop, crop_w, crop_h, ystride, uvstride, is_nv12, 1);

    if (lv_guard_check(cache, y_pa, uv_pa, fc_va, Z52_LV_OWNER_FC, cur_gen,
                       crop_xy, crop_wh, pre_fp)) {
        lv->skip_count++;
        __atomic_store_n(&cache->busy, 0u, __ATOMIC_RELEASE);
        return;
    }

    /* Unpack 256-entry False Color LUT into planar 64B-aligned NEON tables (once per mode) */
    const uint32_t *fc_lut = (const uint32_t *)(uintptr_t)fc_va;
    lv_prepare_fc_planar(cache, fc_lut, fc_va, cur_gen);

    /* Apply 60-FPS L1D-streaming NEON False Color in-place over active crop box
     * (handles per-strip dc ivac before read and dc civac after write + final dsb sy). */
    lv_apply_false_color(
        y_crop, uv_crop,
        crop_w, crop_h,
        ystride, uvstride,
        is_nv12,
        cache->fc_y, cache->fc_cb, cache->fc_cr);

    /* Record 8-slot ring guard fingerprint & diagnostics */
    uint32_t post_fp = lv_sample_fp(y_crop, uv_crop, crop_w, crop_h, ystride, uvstride, is_nv12, 0);
    lv_guard_record(cache, y_pa, uv_pa, fc_va, Z52_LV_OWNER_FC, cur_gen,
                    crop_xy, crop_wh, pre_fp, post_fp);

    lv->fc_frames++;
    lv->active_owner = Z52_LV_OWNER_FC;
    lv->last_w       = crop_w;
    lv->last_h       = crop_h;
    lv->last_y_va    = y_va;
    __atomic_store_n(&cache->busy, 0u, __ATOMIC_RELEASE);
}

/* Unlocked normal-task hook at 0x402BF514 -> b 0x402D5978 (x0 = req, w1 = 0).
 * Runs COMPLETELY OUTSIDE 0x402D5A14(1) (which locks the DISP mutex and writes 0 to
 * DISP+0x1224, pausing hardware shadow-register updates). Only grades cmd_type == 0
 * (LiveView Direct Input), leaving OSD/graphics commands 1..4 untouched. */
void z52_lv_pipe_task_submit_before(uint64_t *regs) {
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    uint64_t fc_va = lv->fc_lut_va;
    if (fc_va == 0ULL || (fc_va & 3ULL) != 0ULL) {
        lv->active_owner = Z52_LV_OWNER_NONE;
        return;
    }

    uint64_t req = regs[0];
    if ((req & 3ULL) != 0ULL || z52_mem_to_pa(req, 0x130ULL) == 0ULL) {
        return;
    }

    /* 0x402D5978 dispatches req->cmd_type 0..4; only cmd_type == 0 is LiveView (0x402D5AC0). */
    if (*(volatile const uint32_t *)(uintptr_t)req != 0u) {
        return;
    }

    /* Latch task_active so the locked/VSYNC 0x402D5C28 hook never runs NEON inside 0x402D5A14. */
    z52_lv_pipe_cache_t *cache = z52_lv_pipe_cache();
    if (cache->task_active == 0u) {
        cache->task_active = 1u;
#if defined(__aarch64__)
        __asm__ volatile("dmb ishst" ::: "memory");
#endif
    }

    uint32_t dim      = *(volatile const uint32_t *)(uintptr_t)FW_DISP_DRV_DIM_VA;
    uint32_t buf_w    = dim & 0xFFFFu;
    uint32_t buf_h    = (dim >> 16) & 0x3FFFu;
    uint32_t ystride  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_Y_STRIDE_VA;
    uint32_t uvstride = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_UV_STRIDE_VA;
    uint32_t crop_x0  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X0_VA;
    int32_t  crop_y0  = (int32_t)*(volatile const int16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y0_VA;
    uint32_t crop_x1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X1_VA;
    uint32_t crop_y1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y1_VA;

    /* Mirror exact pending geometry updates from stock 0x402D5BBC..0x402D5BF4 */
    if (*(volatile const uint8_t *)(uintptr_t)(req + 0x14ULL) != 0u) {
        buf_w    = *(volatile const uint16_t *)(uintptr_t)(req + 0x16ULL);
        buf_h    = *(volatile const uint16_t *)(uintptr_t)(req + 0x18ULL);
        ystride  = *(volatile const uint16_t *)(uintptr_t)(req + 0x1AULL);
        uvstride = *(volatile const uint16_t *)(uintptr_t)(req + 0x1CULL);
    }
    if (*(volatile const uint8_t *)(uintptr_t)(req + 0x1EULL) != 0u) {
        crop_x0  = *(volatile const uint16_t *)(uintptr_t)(req + 0x20ULL);
        crop_y0  = (int32_t)*(volatile const int16_t *)(uintptr_t)(req + 0x22ULL);
        crop_x1  = *(volatile const uint16_t *)(uintptr_t)(req + 0x24ULL);
        crop_y1  = *(volatile const uint16_t *)(uintptr_t)(req + 0x26ULL);
    }

    lv_pipe_grade_frame(
        req + 0x08ULL,
        buf_w, buf_h,
        ystride, uvstride,
        crop_x0, crop_y0,
        crop_x1, crop_y1);
}

/* Locked/VSYNC-context hook at 0x402D5C28 -> bl 0x402D9094 (x0 = desc).
 * Once the unlocked pre-DISP-lock hook (0x402BF514) is active, exits immediately in
 * ~3 instructions so NEON never executes while DISP+0x1224 == 0 or inside VBLANK. */
void z52_lv_pipe_submit_before(uint64_t *regs) {
    if (z52_lv_pipe_cache()->task_active != 0u) {
        return;
    }

    uint32_t dim      = *(volatile const uint32_t *)(uintptr_t)FW_DISP_DRV_DIM_VA;
    uint32_t buf_w    = dim & 0xFFFFu;
    uint32_t buf_h    = (dim >> 16) & 0x3FFFu;
    uint32_t ystride  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_Y_STRIDE_VA;
    uint32_t uvstride = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_UV_STRIDE_VA;
    uint32_t crop_x0  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X0_VA;
    int32_t  crop_y0  = (int32_t)*(volatile const int16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y0_VA;
    uint32_t crop_x1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_X1_VA;
    uint32_t crop_y1  = *(volatile const uint16_t *)(uintptr_t)FW_DISP_DRV_CROP_Y1_VA;

    lv_pipe_grade_frame(
        regs[0],
        buf_w, buf_h,
        ystride, uvstride,
        crop_x0, crop_y0,
        crop_x1, crop_y1);
}
