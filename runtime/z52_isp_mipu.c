#include "z52_isp_mipu.h"
#include "z52_lut_io.h"
#include "z52_mem.h"

/*
 * Reusable EXPEED 7 LiveView ISP MIPU_LV Hardware Color Pipeline Driver (Layer 2, Pure-RO).
 *
 * ZERO writable .data/.bss/.data.rel.ro sections; all mutable state lives in
 * z52_isp_mipu_ram_t (2,560 B at Z52_RAM_ISP_MIPU_VA).
 * ZERO external libm dependencies (exact IEC 61966-2-1 sRGB EOTF/OETF and
 * 32-sector CPXS trig tables are pure const .rodata).
 */

/* Exact IEC 61966-2-1 sRGB EOTF sampled at 65 uniform nodes k/64 (k=0..64). */
static const float k_srgb_eotf_65[65] = {
    0.0000000f, 0.0012094f, 0.0024187f, 0.0036606f, 0.0051557f, 0.0069569f, 0.0090801f, 0.0115398f,
    0.0143499f, 0.0175232f, 0.0210720f, 0.0250082f, 0.0293428f, 0.0340868f, 0.0392504f, 0.0448436f,
    0.0508761f, 0.0573572f, 0.0642959f, 0.0717012f, 0.0795814f, 0.0879450f, 0.0968001f, 0.1061545f,
    0.1160161f, 0.1263924f, 0.1372908f, 0.1487185f, 0.1606827f, 0.1731903f, 0.1862481f, 0.1998628f,
    0.2140411f, 0.2287895f, 0.2441141f, 0.2600215f, 0.2765176f, 0.2936086f, 0.3113005f, 0.3295991f,
    0.3485102f, 0.3680396f, 0.3881929f, 0.4089757f, 0.4303934f, 0.4524515f, 0.4751554f, 0.4985104f,
    0.5225216f, 0.5471942f, 0.5725334f, 0.5985442f, 0.6252315f, 0.6526004f, 0.6806557f, 0.7094022f,
    0.7388447f, 0.7689880f, 0.7998367f, 0.8313955f, 0.8636690f, 0.8966617f, 0.9303781f, 0.9648228f,
    1.0000000f,
};

/* 32-sector CPXS hue unit vectors cos/sin((s + 0.5) * 2*pi / 32) in Cb/Cr plane. */
static const float k_cpxs_cos32[32] = {
    +0.9951847f, +0.9569403f, +0.8819213f, +0.7730105f, +0.6343933f, +0.4713967f, +0.2902847f, +0.0980171f,
    -0.0980171f, -0.2902847f, -0.4713967f, -0.6343933f, -0.7730105f, -0.8819213f, -0.9569403f, -0.9951847f,
    -0.9951847f, -0.9569403f, -0.8819213f, -0.7730105f, -0.6343933f, -0.4713967f, -0.2902847f, -0.0980171f,
    +0.0980171f, +0.2902847f, +0.4713967f, +0.6343933f, +0.7730105f, +0.8819213f, +0.9569403f, +0.9951847f,
};

static const float k_cpxs_sin32[32] = {
    +0.0980171f, +0.2902847f, +0.4713967f, +0.6343933f, +0.7730105f, +0.8819213f, +0.9569403f, +0.9951847f,
    +0.9951847f, +0.9569403f, +0.8819213f, +0.7730105f, +0.6343933f, +0.4713967f, +0.2902847f, +0.0980171f,
    -0.0980171f, -0.2902847f, -0.4713967f, -0.6343933f, -0.7730105f, -0.8819213f, -0.9569403f, -0.9951847f,
    -0.9951847f, -0.9569403f, -0.8819213f, -0.7730105f, -0.6343933f, -0.4713967f, -0.2902847f, -0.0980171f,
};

static const uint16_t k_cpxs_col_offs[FW_MIPU_S2_CPXS_ROWS] = {
    FW_MIPU_S2_CPXS_A_OFF,
    FW_MIPU_S2_CPXS_B_OFF,
    FW_MIPU_S2_CPXS_C_OFF,
    FW_MIPU_S2_CPXS_D_OFF,
    FW_MIPU_S2_CPXS_E_OFF,
    FW_MIPU_S2_CPXS_F_OFF,
};

static const uint8_t k_cpxs_flg_idx[FW_MIPU_S2_CPXS_ROWS] = {
    FW_MIPU_FLG_CPXS_A,
    FW_MIPU_FLG_CPXS_B,
    FW_MIPU_FLG_CPXS_C,
    FW_MIPU_FLG_CPXS_D,
    FW_MIPU_FLG_CPXS_E,
    FW_MIPU_FLG_CPXS_F,
};

static const uint16_t k_rgb65_col_offs[3] = {
    FW_MIPU_S2_RGB65_R_OFF,
    FW_MIPU_S2_RGB65_G_OFF,
    FW_MIPU_S2_RGB65_B_OFF,
};

static const uint8_t k_rgb65_flg_idx[3] = {
    FW_MIPU_FLG_RGB65_R,
    FW_MIPU_FLG_RGB65_G,
    FW_MIPU_FLG_RGB65_B,
};

static inline void mipu_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static inline int mipu_ptr_valid(uint64_t ptr, uint64_t len) {
    if (ptr == 0ULL || (ptr & 3ULL) != 0ULL) {
        return 0;
    }
#ifdef __aarch64__
    return z52_mem_to_pa(ptr, len) != 0ULL;
#else
    (void)len;
    return 1;
#endif
}

static inline float clampf01(float x) {
    if (x <= 0.0f) return 0.0f;
    if (x >= 1.0f) return 1.0f;
    return x;
}

static inline int32_t clamp_i32(int32_t v, int32_t lo, int32_t hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

static inline int32_t round_f2i(float x) {
    return (x >= 0.0f) ? (int32_t)(x + 0.5f) : (int32_t)(x - 0.5f);
}

static inline uint8_t clamp_u8_f(float x) {
    int32_t v = round_f2i(x);
    if (v < 0) return 0u;
    if (v > 255) return 255u;
    return (uint8_t)v;
}

static inline float srgb_to_lin(float x) {
    x = clampf01(x);
    float pos = x * 64.0f;
    uint32_t idx = (uint32_t)pos;
    if (idx >= 64u) {
        return 1.0f;
    }
    float f = pos - (float)idx;
    return k_srgb_eotf_65[idx] + f * (k_srgb_eotf_65[idx + 1u] - k_srgb_eotf_65[idx]);
}

static inline float lin_to_srgb(float y) {
    y = clampf01(y);
    uint32_t lo = 0u;
    uint32_t hi = 64u;
    while (lo + 1u < hi) {
        uint32_t mid = (lo + hi) >> 1;
        if (k_srgb_eotf_65[mid] <= y) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    float span = k_srgb_eotf_65[hi] - k_srgb_eotf_65[lo];
    float frac = (span > 1e-7f) ? ((y - k_srgb_eotf_65[lo]) / span) : 0.0f;
    return ((float)lo + frac) * (1.0f / 64.0f);
}

static inline void ycbcr_to_rgb_f(float y, float cb, float cr, float *r, float *g, float *b) {
    float yf  = y * (1.0f / 255.0f);
    float cbf = (cb - 128.0f) * (1.0f / 255.0f);
    float crf = (cr - 128.0f) * (1.0f / 255.0f);
    *r = clampf01(yf + 1.402000f * crf);
    *g = clampf01(yf - 0.344136f * cbf - 0.714136f * crf);
    *b = clampf01(yf + 1.772000f * cbf);
}

static inline void rgb_to_ycbcr_f(float r, float g, float b, float *y, float *cb, float *cr) {
    r = clampf01(r);
    g = clampf01(g);
    b = clampf01(b);
    *y  = (0.299000f * r + 0.587000f * g + 0.114000f * b) * 255.0f;
    *cb = 128.0f + (-0.168736f * r - 0.331264f * g + 0.500000f * b) * 255.0f;
    *cr = 128.0f + ( 0.500000f * r - 0.418688f * g - 0.081312f * b) * 255.0f;
}

/* Evaluate a 65-point curve (0..4095) at normalized x in [0..1], returning [0..1]. */
static inline float eval_rgb65_f(const uint16_t curve[65], float x) {
    x = clampf01(x);
    float pos = x * 64.0f;
    uint32_t idx = (uint32_t)pos;
    if (idx >= 64u) {
        return (float)curve[64] * (1.0f / 4095.0f);
    }
    float f = pos - (float)idx;
    float v = (float)curve[idx] + f * ((float)curve[idx + 1u] - (float)curve[idx]);
    return v * (1.0f / 4095.0f);
}

/* Invert a monotonic-ish 65-point curve (0..4095) at normalized y in [0..1]. */
static float invert_rgb65_f(const uint16_t curve[65], float y) {
    float target = clampf01(y) * 4095.0f;
    if (target <= (float)curve[0]) {
        return 0.0f;
    }
    if (target >= (float)curve[64]) {
        return 1.0f;
    }
    for (uint32_t i = 0u; i < 64u; i++) {
        float y0 = (float)curve[i];
        float y1 = (float)curve[i + 1u];
        if (target >= y0 && target <= y1) {
            float span = y1 - y0;
            float frac = (span > 0.5f) ? ((target - y0) / span) : 0.0f;
            return ((float)i + frac) * (1.0f / 64.0f);
        }
    }
    /* Fallback: nearest node if curve had a slight non-monotonic dip */
    uint32_t best = 0u;
    float best_d = 1e9f;
    for (uint32_t i = 0u; i < 65u; i++) {
        float d = (float)curve[i] - target;
        if (d < 0.0f) d = -d;
        if (d < best_d) {
            best_d = d;
            best = i;
        }
    }
    return (float)best * (1.0f / 64.0f);
}

/* Evaluate a 65-point curve (0..4095) at integer 12-bit input x in 0..4095. */
static inline uint16_t eval_rgb65_u12(const volatile uint16_t curve[65], uint16_t x) {
    if (x >= FW_MIPU_S2_RGB65_MAX) {
        return curve[64];
    }
    uint32_t idx  = (uint32_t)x >> 6;
    uint32_t frac = (uint32_t)x & 63u;
    if (idx >= 64u) {
        return curve[64];
    }
    uint32_t v0 = curve[idx];
    uint32_t v1 = curve[idx + 1u];
    uint32_t v  = (v0 * (64u - frac) + v1 * frac + 32u) >> 6;
    return (uint16_t)(v > FW_MIPU_S2_RGB65_MAX ? FW_MIPU_S2_RGB65_MAX : v);
}

static void mipu_init_if_needed(volatile z52_isp_mipu_ram_t *st) {
    if (st->magic == Z52_ISP_MIPU_MAGIC && st->version == Z52_ISP_MIPU_VERSION) {
        return;
    }
    st->version         = Z52_ISP_MIPU_VERSION;
    st->active          = 0u;
    st->shoot_mode_mask = 0u;
    st->fitted_src_va   = 0ULL;
    st->fitted_src_gen  = 0u;
    st->grade_gen       = 1u;
    st->fit_count       = 0u;
    st->s1_apply_count  = 0u;
    st->s2_apply_count  = 0u;
    st->restore_count   = 0u;
    st->grade.flags     = 0u;
    for (uint32_t p = 0u; p < 2u; p++) {
        st->pipe[p].snap_flags  = 0u;
        st->pipe[p].applied_gen = 0u;
        st->pipe[p].was_applied = 0u;
    }
    st->still_enable         = Z52_MIPU_STILL_EN_ALL;
    st->still_fe_s1_hits     = 0u;
    st->still_fe_s2_hits     = 0u;
    st->still_be_s1_hits     = 0u;
    st->still_be_s2_hits     = 0u;
    st->still_s1_apply_count = 0u;
    st->still_s2_apply_count = 0u;
    st->still_restore_count  = 0u;
    st->still_bypass_count   = 0u;
    st->still_last_cat       = 0u;
    st->still_last_heif      = 0u;
    st->still_last_flags     = 0u;
    st->base_profile         = Z52_MIPU_BASE_STOCK;
    st->base_override_count  = 0u;
    st->native_pc_recipe_va  = 0ULL;
    st->native_pc_curve_va   = 0ULL;
    st->native_pc_gen        = 1u;
    st->native_pc_flags      = 0u;
    st->lv_s0_inject_count   = 0u;
    st->still_s0_inject_count = 0u;
    st->s2_curve_inject_count = 0u;
    st->native_pc_bypass_count = 0u;
    st->lv_s0_in_use         = 0u;
    st->still_s0_in_use      = 0u;
    st->lv_npc_last_gen      = 0u;
    st->still_npc_last_gen   = 0u;
    st->still_pipe.snap_flags  = 0u;
    st->still_pipe.applied_gen = 0u;
    st->still_pipe.was_applied = 0u;
    st->lv_s0_ok             = 0u;
    st->still_s0_ok          = 0u;
    mipu_dmb_ishst();
    st->magic = Z52_ISP_MIPU_MAGIC;
}

/* ---- On-Camera 17^3 .ZLUT -> EXPEED 7 MIPU_LV Hardware Fitter ---- */

void z52_isp_mipu_fit_zlut(const uint8_t *lut17, z52_mipu_grade_t *out) {
    if (!lut17 || !out) {
        return;
    }

    /* 1. Fit exact 3 x 65 post-gamma RGB65 curves along neutral gray axis (Cb=128, Cr=128). */
    for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
        uint8_t y_in = (uint8_t)((k * 255u + 32u) >> 6);
        uint8_t oy, ocb, ocr;
        z52_lut_trilinear_17(lut17, y_in, 128u, 128u, &oy, &ocb, &ocr);
        float r, g, b;
        ycbcr_to_rgb_f((float)oy, (float)ocb, (float)ocr, &r, &g, &b);
        out->rgb65[0][k] = (uint16_t)clamp_i32(round_f2i(r * 4095.0f), 0, (int32_t)FW_MIPU_S2_RGB65_MAX);
        out->rgb65[1][k] = (uint16_t)clamp_i32(round_f2i(g * 4095.0f), 0, (int32_t)FW_MIPU_S2_RGB65_MAX);
        out->rgb65[2][k] = (uint16_t)clamp_i32(round_f2i(b * 4095.0f), 0, (int32_t)FW_MIPU_S2_RGB65_MAX);
    }

    /* Detect monochrome / toned-mono LUTs: for saturated in-gamut primaries,
     * output (Cb, Cr) must match the LUT's own neutral-axis (Cb, Cr) at the same output luma. */
    uint32_t max_hue_spread = 0u;
    static const float k_mono_rgb[6][3] = {
        { 0.75f, 0.25f, 0.25f }, { 0.25f, 0.75f, 0.25f }, { 0.25f, 0.25f, 0.75f },
        { 0.75f, 0.75f, 0.25f }, { 0.25f, 0.75f, 0.75f }, { 0.75f, 0.25f, 0.75f },
    };
    for (uint32_t pi = 0u; pi < 6u; pi++) {
        float yf, cbf, crf;
        rgb_to_ycbcr_f(k_mono_rgb[pi][0], k_mono_rgb[pi][1], k_mono_rgb[pi][2], &yf, &cbf, &crf);
        uint8_t oy, ocb, ocr;
        z52_lut_trilinear_17(
            lut17, clamp_u8_f(yf), clamp_u8_f(cbf), clamp_u8_f(crf), &oy, &ocb, &ocr);
        /* Find neutral-axis output whose Y is closest to oy */
        uint32_t best_d = 255u;
        uint8_t gcb = 128u, gcr = 128u;
        for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
            float nr = (float)out->rgb65[0][k] * (1.0f / 4095.0f);
            float ng = (float)out->rgb65[1][k] * (1.0f / 4095.0f);
            float nb = (float)out->rgb65[2][k] * (1.0f / 4095.0f);
            float ny, ncb, ncr;
            rgb_to_ycbcr_f(nr, ng, nb, &ny, &ncb, &ncr);
            uint8_t uy = clamp_u8_f(ny);
            uint32_t dy = (uy >= oy) ? (uint32_t)(uy - oy) : (uint32_t)(oy - uy);
            if (dy < best_d) {
                best_d = dy;
                gcb = clamp_u8_f(ncb);
                gcr = clamp_u8_f(ncr);
            }
        }
        uint32_t dcb = (ocb >= gcb) ? (uint32_t)(ocb - gcb) : (uint32_t)(gcb - ocb);
        uint32_t dcr = (ocr >= gcr) ? (uint32_t)(ocr - gcr) : (uint32_t)(gcr - ocr);
        if (dcb > max_hue_spread) max_hue_spread = dcb;
        if (dcr > max_hue_spread) max_hue_spread = dcr;
    }
    int is_mono = (max_hue_spread <= 5u) ? 1 : 0;

    /* 2. Fit linear-space 3x3 CMAT (M1, Q10, exact row-sum = 1024). */
    if (is_mono) {
        /* Fit luminance projection weights (or BT.601 fallback), identical across all 3 rows,
         * collapsing all input hues to monochrome before RGB65 applies tone + optional selenium/sepia tint. */
        for (uint32_t r = 0u; r < 3u; r++) {
            out->cmat[r * 3u + 0u] = 306;
            out->cmat[r * 3u + 1u] = 601;
            out->cmat[r * 3u + 2u] = 117;
        }
    } else {
        /* Build shared luminance curve (avg of R/G/B65) to invert contrast without
         * letting luma-dependent split-tone offsets distort the linear color matrix. */
        uint16_t avg_curve[FW_MIPU_S2_RGB65_POINTS];
        for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
            avg_curve[k] = (uint16_t)(((uint32_t)out->rgb65[0][k] +
                                       (uint32_t)out->rgb65[1][k] +
                                       (uint32_t)out->rgb65[2][k] + 1u) / 3u);
        }

        /* Closed-form constrained least-squares per row (m_i2 = 1 - m_i0 - m_i1)
         * over a 5x5x5 interior sRGB grid, skipping curve-clipped endpoints. */
        static const float k_grid5[5] = { 0.14f, 0.32f, 0.50f, 0.68f, 0.86f };
        const float reg = 0.35f;
        float a00 = reg, a01 = 0.0f, a11 = reg;
        float rhs[3][2] = { { reg, 0.0f }, { 0.0f, reg }, { 0.0f, 0.0f } };

        for (uint32_t ri = 0u; ri < 5u; ri++) {
            for (uint32_t gi = 0u; gi < 5u; gi++) {
                for (uint32_t bi = 0u; bi < 5u; bi++) {
                    float rs = k_grid5[ri];
                    float gs = k_grid5[gi];
                    float bs = k_grid5[bi];
                    float yf, cbf, crf;
                    rgb_to_ycbcr_f(rs, gs, bs, &yf, &cbf, &crf);

                    uint8_t oy, ocb, ocr;
                    z52_lut_trilinear_17(
                        lut17, clamp_u8_f(yf), clamp_u8_f(cbf), clamp_u8_f(crf),
                        &oy, &ocb, &ocr);
                    float tr, tg, tb;
                    ycbcr_to_rgb_f((float)oy, (float)ocb, (float)ocr, &tr, &tg, &tb);

                    /* Remove neutral split-tone delta at this pixel's luma before matrix inversion */
                    float luma_in = 0.299000f * rs + 0.587000f * gs + 0.114000f * bs;
                    float nr = eval_rgb65_f(out->rgb65[0], luma_in);
                    float ng = eval_rgb65_f(out->rgb65[1], luma_in);
                    float nb = eval_rgb65_f(out->rgb65[2], luma_in);
                    float na = (nr + ng + nb) * (1.0f / 3.0f);
                    float dr_s = clampf01(tr - (nr - na));
                    float dg_s = clampf01(tg - (ng - na));
                    float db_s = clampf01(tb - (nb - na));

                    float ir = invert_rgb65_f(avg_curve, dr_s);
                    float ig = invert_rgb65_f(avg_curve, dg_s);
                    float ib = invert_rgb65_f(avg_curve, db_s);
                    if (ir <= 0.03f || ir >= 0.97f ||
                        ig <= 0.03f || ig >= 0.97f ||
                        ib <= 0.03f || ib >= 0.97f) {
                        continue;
                    }
                    float pr = srgb_to_lin(ir);
                    float pg = srgb_to_lin(ig);
                    float pb = srgb_to_lin(ib);

                    float xr = srgb_to_lin(rs);
                    float xg = srgb_to_lin(gs);
                    float xb = srgb_to_lin(bs);

                    float d0 = xr - xb;
                    float d1 = xg - xb;
                    a00 += d0 * d0;
                    a01 += d0 * d1;
                    a11 += d1 * d1;

                    float tgt[3] = { pr - xb, pg - xb, pb - xb };
                    for (uint32_t row = 0u; row < 3u; row++) {
                        rhs[row][0] += d0 * tgt[row];
                        rhs[row][1] += d1 * tgt[row];
                    }
                }
            }
        }

        float det = a00 * a11 - a01 * a01;
        for (uint32_t row = 0u; row < 3u; row++) {
            float m0 = (row == 0u) ? 1.0f : 0.0f;
            float m1 = (row == 1u) ? 1.0f : 0.0f;
            if (det > 1e-6f) {
                float inv_det = 1.0f / det;
                m0 = ( a11 * rhs[row][0] - a01 * rhs[row][1]) * inv_det;
                m1 = (-a01 * rhs[row][0] + a00 * rhs[row][1]) * inv_det;
            }
            float m2 = 1.0f - m0 - m1;
            int32_t q[3];
            q[0] = clamp_i32(round_f2i(m0 * 1024.0f), -1024, 2048);
            q[1] = clamp_i32(round_f2i(m1 * 1024.0f), -1024, 2048);
            q[2] = clamp_i32(round_f2i(m2 * 1024.0f), -1024, 2048);
            /* Enforce exact EXPEED 7 Q10 row-sum = 1024 invariant */
            int32_t diff = 1024 - (q[0] + q[1] + q[2]);
            q[row] = clamp_i32(q[row] + diff, -1024, 2048);
            out->cmat[row * 3u + 0u] = (int16_t)q[0];
            out->cmat[row * 3u + 1u] = (int16_t)q[1];
            out->cmat[row * 3u + 2u] = (int16_t)q[2];
        }
    }

    /* 3. Fit 32-sector per-hue CPXS HSL (6 x 32 int16_t, Q8) for residual hue/sat/luma.
     *
     * For monochrome / toned-mono LUTs: CMAT already eliminated all input hue, so CPXS is
     * identity [256, 0, 0, 256, 0, 0] to preserve optional selenium/sepia tint painted by RGB65.
     * For color LUTs: bin each sample into its ACTUAL post-(CMAT->RGB65) hardware hue sector
     * and solve a well-conditioned 2D similarity transform (p, q):
     *   a = d = p (saturation),  b = -q, c = +q (hue rotation),  e = ky*cos, f = ky*sin.
     */
    if (is_mono) {
        for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
            out->cpxs[0][s] = 256;
            out->cpxs[1][s] = 0;
            out->cpxs[2][s] = 0;
            out->cpxs[3][s] = 256;
            out->cpxs[4][s] = 0;
            out->cpxs[5][s] = 0;
        }
    } else {
        float cmat_f[9];
        for (uint32_t i = 0u; i < 9u; i++) {
            cmat_f[i] = (float)out->cmat[i] * (1.0f / 1024.0f);
        }

        const float reg = 2500.0f;
        float acc_den[FW_MIPU_S2_CPXS_SECTORS];
        float acc_p[FW_MIPU_S2_CPXS_SECTORS];
        float acc_q[FW_MIPU_S2_CPXS_SECTORS];
        float acc_ky[FW_MIPU_S2_CPXS_SECTORS];
        for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
            acc_den[s] = reg;
            acc_p[s]   = reg;
            acc_q[s]   = 0.0f;
            acc_ky[s]  = 0.0f;
        }

        static const float k_grid7[7] = { 0.08f, 0.22f, 0.36f, 0.50f, 0.64f, 0.78f, 0.92f };
        for (uint32_t ri = 0u; ri < 7u; ri++) {
            for (uint32_t gi = 0u; gi < 7u; gi++) {
                for (uint32_t bi = 0u; bi < 7u; bi++) {
                    float rs = k_grid7[ri];
                    float gs = k_grid7[gi];
                    float bs = k_grid7[bi];

                    /* Forward-simulate CMAT -> RGB65 -> YCbCr */
                    float lr = srgb_to_lin(rs);
                    float lg = srgb_to_lin(gs);
                    float lb = srgb_to_lin(bs);
                    float mr = cmat_f[0] * lr + cmat_f[1] * lg + cmat_f[2] * lb;
                    float mg = cmat_f[3] * lr + cmat_f[4] * lg + cmat_f[5] * lb;
                    float mb = cmat_f[6] * lr + cmat_f[7] * lg + cmat_f[8] * lb;
                    float gr = eval_rgb65_f(out->rgb65[0], lin_to_srgb(mr));
                    float gg = eval_rgb65_f(out->rgb65[1], lin_to_srgb(mg));
                    float gb = eval_rgb65_f(out->rgb65[2], lin_to_srgb(mb));

                    float ym, cbm, crm;
                    rgb_to_ycbcr_f(gr, gg, gb, &ym, &cbm, &crm);
                    float u_m = cbm - 128.0f;
                    float v_m = crm - 128.0f;
                    float r2  = u_m * u_m + v_m * v_m;
                    if (r2 < 100.0f) {
                        continue; /* near-neutral: let RGB65 own neutral split-toning */
                    }

                    /* Find actual hardware CPXS hue sector s = argmax(u_m*cos + v_m*sin) */
                    uint32_t best_s = 0u;
                    float best_dot = -1e30f;
                    for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                        float d = u_m * k_cpxs_cos32[s] + v_m * k_cpxs_sin32[s];
                        if (d > best_dot) {
                            best_dot = d;
                            best_s = s;
                        }
                    }

                    /* Ground-truth 17^3 .ZLUT output */
                    float y_in, cb_in, cr_in;
                    rgb_to_ycbcr_f(rs, gs, bs, &y_in, &cb_in, &cr_in);
                    uint8_t oy, ocb, ocr;
                    z52_lut_trilinear_17(
                        lut17, clamp_u8_f(y_in), clamp_u8_f(cb_in), clamp_u8_f(cr_in),
                        &oy, &ocb, &ocr);
                    float u_t = (float)ocb - 128.0f;
                    float v_t = (float)ocr - 128.0f;
                    float dy  = (float)oy - ym;

                    acc_den[best_s] += r2;
                    acc_p[best_s]   += u_m * u_t + v_m * v_t;
                    acc_q[best_s]   += u_m * v_t - v_m * u_t;
                    acc_ky[best_s]  += dy * best_dot;
                }
            }
        }

        int16_t raw_cpxs[FW_MIPU_S2_CPXS_ROWS][FW_MIPU_S2_CPXS_SECTORS];
        for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
            float inv = 1.0f / acc_den[s];
            float p   = acc_p[s] * inv;
            float q   = acc_q[s] * inv;
            float ky  = acc_ky[s] * inv;
            float fe  = ky * k_cpxs_cos32[s];
            float ff  = ky * k_cpxs_sin32[s];

            int16_t qp = (int16_t)clamp_i32(round_f2i(p * 256.0f), 0, 512);
            int16_t qq = (int16_t)clamp_i32(round_f2i(q * 256.0f), -256, 256);
            raw_cpxs[0][s] = qp;
            raw_cpxs[1][s] = (int16_t)(-qq);
            raw_cpxs[2][s] = qq;
            raw_cpxs[3][s] = qp;
            raw_cpxs[4][s] = (int16_t)clamp_i32(round_f2i(fe * 256.0f), -192, 192);
            raw_cpxs[5][s] = (int16_t)clamp_i32(round_f2i(ff * 256.0f), -192, 192);
        }

        /* 2-pass circular (1, 2, 1) / 4 smoothing across adjacent sectors for seamless hue roll */
        int16_t sm_cpxs[FW_MIPU_S2_CPXS_ROWS][FW_MIPU_S2_CPXS_SECTORS];
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                uint32_t sm = (s + 31u) & 31u;
                uint32_t sp = (s + 1u) & 31u;
                int32_t v = (int32_t)raw_cpxs[r][sm] + 2 * (int32_t)raw_cpxs[r][s] +
                            (int32_t)raw_cpxs[r][sp];
                sm_cpxs[r][s] = (int16_t)((v >= 0) ? ((v + 2) >> 2) : ((v - 2) / 4));
            }
        }
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                uint32_t sm = (s + 31u) & 31u;
                uint32_t sp = (s + 1u) & 31u;
                int32_t v = (int32_t)sm_cpxs[r][sm] + 2 * (int32_t)sm_cpxs[r][s] +
                            (int32_t)sm_cpxs[r][sp];
                out->cpxs[r][s] = (int16_t)((v >= 0) ? ((v + 2) >> 2) : ((v - 2) / 4));
            }
        }

        /* 4. Pre-compensate split-toned RGB65 neutral axis for downstream CPXS gain/rotation
         *    so gray inputs (v,v,v) land within ~1 LSB of the exact .ZLUT neutral axis! */
        for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
            uint8_t y_in = (uint8_t)((k * 255u + 32u) >> 6);
            uint8_t oy, ocb, ocr;
            z52_lut_trilinear_17(lut17, y_in, 128u, 128u, &oy, &ocb, &ocr);
            float tr, tg, tb;
            ycbcr_to_rgb_f((float)oy, (float)ocb, (float)ocr, &tr, &tg, &tb);

            float cr_val = (float)out->rgb65[0][k] * (1.0f / 4095.0f);
            float cg_val = (float)out->rgb65[1][k] * (1.0f / 4095.0f);
            float cb_val = (float)out->rgb65[2][k] * (1.0f / 4095.0f);

            for (uint32_t iter = 0u; iter < 5u; iter++) {
                float y0, u0_255, v0_255;
                rgb_to_ycbcr_f(cr_val, cg_val, cb_val, &y0, &u0_255, &v0_255);
                float u0 = (u0_255 - 128.0f) * (1.0f / 255.0f);
                float v0 = (v0_255 - 128.0f) * (1.0f / 255.0f);
                if (u0 * u0 + v0 * v0 < 1e-6f) {
                    break;
                }
                uint32_t best_s = 0u;
                float best_dot = -1e30f;
                for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                    float d = u0 * k_cpxs_cos32[s] + v0 * k_cpxs_sin32[s];
                    if (d > best_dot) {
                        best_dot = d;
                        best_s = s;
                    }
                }
                float fa = (float)out->cpxs[0][best_s] * (1.0f / 256.0f);
                float fb = (float)out->cpxs[1][best_s] * (1.0f / 256.0f);
                float fc = (float)out->cpxs[2][best_s] * (1.0f / 256.0f);
                float fd = (float)out->cpxs[3][best_s] * (1.0f / 256.0f);
                float fe = (float)out->cpxs[4][best_s] * (1.0f / 256.0f);
                float ff = (float)out->cpxs[5][best_s] * (1.0f / 256.0f);

                float y2 = clampf01(y0 * (1.0f / 255.0f) + fe * u0 + ff * v0);
                float u2 = fa * u0 + fb * v0;
                float v2 = fc * u0 + fd * v0;
                float pr = clampf01(y2 + 1.402000f * v2);
                float pg = clampf01(y2 - 0.344136f * u2 - 0.714136f * v2);
                float pb = clampf01(y2 + 1.772000f * u2);

                cr_val = clampf01(cr_val + 0.65f * (tr - pr));
                cg_val = clampf01(cg_val + 0.65f * (tg - pg));
                cb_val = clampf01(cb_val + 0.65f * (tb - pb));
            }
            out->rgb65[0][k] = (uint16_t)clamp_i32(round_f2i(cr_val * 4095.0f), 0, (int32_t)FW_MIPU_S2_RGB65_MAX);
            out->rgb65[1][k] = (uint16_t)clamp_i32(round_f2i(cg_val * 4095.0f), 0, (int32_t)FW_MIPU_S2_RGB65_MAX);
            out->rgb65[2][k] = (uint16_t)clamp_i32(round_f2i(cb_val * 4095.0f), 0, (int32_t)FW_MIPU_S2_RGB65_MAX);
        }
    }

    out->flags = Z52_MIPU_GRADE_VALID | (is_mono ? Z52_MIPU_GRADE_MONO : 0u);
}

/* ---- Control API ---- */

void z52_isp_mipu_set_zlut(const uint8_t *lut17, uint32_t lut_gen, uint32_t shoot_mode_mask) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);

    if (!lut17 || shoot_mode_mask == 0u) {
        z52_isp_mipu_clear();
        return;
    }

    uint64_t src_va = (uint64_t)(uintptr_t)lut17;
    if (st->fitted_src_va != src_va ||
        st->fitted_src_gen != lut_gen ||
        (st->grade.flags & Z52_MIPU_GRADE_VALID) == 0u) {
        z52_mipu_grade_t tmp;
        z52_isp_mipu_fit_zlut(lut17, &tmp);
        /* Publish fitted grade before bumping grade_gen & active flag */
        volatile uint8_t *dst = (volatile uint8_t *)&st->grade;
        const uint8_t *src = (const uint8_t *)&tmp;
        for (uint32_t i = 0u; i < sizeof(z52_mipu_grade_t); i++) {
            dst[i] = src[i];
        }
        st->fitted_src_va  = src_va;
        st->fitted_src_gen = lut_gen;
        st->fit_count++;
        st->grade_gen++;
    } else if (st->active == 0u || st->shoot_mode_mask != shoot_mode_mask) {
        st->grade_gen++;
    }

    st->shoot_mode_mask = shoot_mode_mask;
    mipu_dmb_ishst();
    st->active = 1u;
}

void z52_isp_mipu_set_grade(const z52_mipu_grade_t *grade, uint32_t grade_key, uint32_t shoot_mode_mask) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);

    if (!grade || (grade->flags & Z52_MIPU_GRADE_VALID) == 0u || shoot_mode_mask == 0u) {
        if (st->active != 0u) {
            st->active = 0u;
            st->grade_gen++;
            mipu_dmb_ishst();
        }
        return;
    }

    uint64_t src_va = (uint64_t)(uintptr_t)grade;
    if (st->fitted_src_va != src_va ||
        st->fitted_src_gen != grade_key ||
        (st->grade.flags & Z52_MIPU_GRADE_VALID) == 0u) {
        volatile uint8_t *dst = (volatile uint8_t *)&st->grade;
        const uint8_t *src = (const uint8_t *)grade;
        for (uint32_t i = 0u; i < sizeof(z52_mipu_grade_t); i++) {
            dst[i] = src[i];
        }
        st->fitted_src_va  = src_va;
        st->fitted_src_gen = grade_key;
        st->grade_gen++;
    } else if (st->active == 0u || st->shoot_mode_mask != shoot_mode_mask) {
        st->grade_gen++;
    }

    st->shoot_mode_mask = shoot_mode_mask;
    mipu_dmb_ishst();
    st->active = 1u;
}

void z52_isp_mipu_set_still_mask(uint32_t still_mask) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    uint32_t m = still_mask & Z52_MIPU_STILL_EN_ALL;
    if (st->still_enable != m) {
        st->still_enable = m;
        st->grade_gen++;
        mipu_dmb_ishst();
    }
}

void z52_isp_mipu_set_base_profile(uint32_t base_profile) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    uint32_t bp = (base_profile == Z52_MIPU_BASE_NEUTRAL)
        ? Z52_MIPU_BASE_NEUTRAL : Z52_MIPU_BASE_STOCK;
    if (st->base_profile != bp) {
        st->base_profile = bp;
        st->grade_gen++;
        st->native_pc_gen++;
        mipu_dmb_ishst();
    }
}

void z52_isp_mipu_set_native_pc(const uint8_t *recipe_344, const uint8_t *curve_578) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    uint64_t rva = (uint64_t)(uintptr_t)recipe_344;
    uint64_t cva = (uint64_t)(uintptr_t)curve_578;
    /* Reject curve without recipe; recipe-only (curve_578 == NULL, e.g. stock Neutral) is valid */
    if (rva == 0ULL && cva != 0ULL) {
        cva = 0ULL;
        st->native_pc_bypass_count++;
    }
    if (st->native_pc_recipe_va != rva || st->native_pc_curve_va != cva) {
        st->native_pc_recipe_va = rva;
        st->native_pc_curve_va  = cva;
        st->native_pc_gen++;
        st->grade_gen++;
        if (rva == 0ULL) {
            st->lv_s0_ok    = 0u;
            st->still_s0_ok = 0u;
        }
        mipu_dmb_ishst();
    }
}

void z52_isp_mipu_set_native_pc_flags(uint32_t flags) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    if (st->native_pc_flags != flags) {
        st->native_pc_flags = flags;
        st->grade_gen++;
        mipu_dmb_ishst();
    }
}

void z52_isp_mipu_clear(void) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    if (st->active != 0u || st->native_pc_recipe_va != 0ULL || st->native_pc_curve_va != 0ULL) {
        st->active = 0u;
        st->native_pc_recipe_va = 0ULL;
        st->native_pc_curve_va  = 0ULL;
        st->lv_s0_ok            = 0u;
        st->still_s0_ok         = 0u;
        st->grade_gen++;
        st->native_pc_gen++;
        mipu_dmb_ishst();
    }
}

uint32_t z52_isp_mipu_apply_count(void) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    if (st->magic != Z52_ISP_MIPU_MAGIC) {
        return 0u;
    }
    return st->s2_apply_count;
}

uint32_t z52_isp_mipu_still_apply_count(void) {
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    if (st->magic != Z52_ISP_MIPU_MAGIC) {
        return 0u;
    }
    return st->still_s2_apply_count;
}

/* ---- Hardware Stage 1 & Stage 2 Composition Helpers ---- */

static inline int mipu_is_active_now(volatile const z52_isp_mipu_ram_t *st) {
    if (st->magic != Z52_ISP_MIPU_MAGIC ||
        st->active == 0u ||
        (st->grade.flags & Z52_MIPU_GRADE_VALID) == 0u) {
        return 0;
    }
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    if (shoot_mode >= 31u) {
        return 0;
    }
    return ((st->shoot_mode_mask & (1u << shoot_mode)) != 0u) ? 1 : 0;
}

static void mipu_compose_m1_cmat(
    volatile const z52_isp_mipu_ram_t *st, uint64_t out_s1, uint32_t col_off) {
    volatile int16_t *m1 = (volatile int16_t *)(uintptr_t)(out_s1 + (uint64_t)col_off + FW_MIPU_S1_M1_OFF);
    int32_t s[9];
    int32_t l[9];
    for (uint32_t i = 0u; i < 9u; i++) {
        s[i] = (int32_t)m1[i];
        l[i] = (int32_t)st->grade.cmat[i];
    }

    /* Compose M_out = round(M_lut * M_stock / 1024), preserving exact Q10 row-sum = 1024 */
    for (uint32_t r = 0u; r < 3u; r++) {
        int32_t q[3];
        for (uint32_t c = 0u; c < 3u; c++) {
            int32_t acc = l[r * 3u + 0u] * s[0u * 3u + c] +
                          l[r * 3u + 1u] * s[1u * 3u + c] +
                          l[r * 3u + 2u] * s[2u * 3u + c];
            int32_t v = (acc >= 0) ? ((acc + 512) >> 10) : -((-acc + 512) >> 10);
            q[c] = clamp_i32(v, -4096, 4096);
        }
        int32_t diff = 1024 - (q[0] + q[1] + q[2]);
        uint32_t best = 0u;
        int32_t best_abs = (q[0] >= 0) ? q[0] : -q[0];
        for (uint32_t c = 1u; c < 3u; c++) {
            int32_t a = (q[c] >= 0) ? q[c] : -q[c];
            if (a > best_abs) {
                best_abs = a;
                best = c;
            }
        }
        q[best] = clamp_i32(q[best] + diff, -4096, 4096);
        m1[r * 3u + 0u] = (int16_t)q[0];
        m1[r * 3u + 1u] = (int16_t)q[1];
        m1[r * 3u + 2u] = (int16_t)q[2];
    }
}

static inline int mipu_native_pc_ready(volatile const z52_isp_mipu_ram_t *st) {
    return (st->base_profile == Z52_MIPU_BASE_NEUTRAL &&
            st->native_pc_recipe_va != 0ULL) ? 1 : 0;
}

/* Returns 1 if 2A M1/RGB65/CPXS grading is allowed to apply for this path.
 * Never apply 2A grade on an unknown base when native Neutral was requested but
 * Stage-0 injection was unavailable or failed, or when BYPASS_2A is set. */
static inline int mipu_grade_allowed(volatile const z52_isp_mipu_ram_t *st, int is_still) {
    if ((st->native_pc_flags & Z52_MIPU_NPC_BYPASS_2A) != 0u) {
        return 0;
    }
    if (st->base_profile == Z52_MIPU_BASE_NEUTRAL) {
        if (!mipu_native_pc_ready(st)) {
            return 0;
        }
        uint32_t ok = is_still ? st->still_s0_ok : st->lv_s0_ok;
        if (ok == 0u) {
            return 0;
        }
    }
    return 1;
}

static void mipu_apply_s1_pipe(uint64_t out_s1, uint32_t col_off) {
    if (!mipu_ptr_valid(out_s1, FW_MIPU_S1_MIN_BYTES)) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    if (!mipu_is_active_now(st) || !mipu_grade_allowed(st, 0)) {
        return;
    }
    mipu_compose_m1_cmat(st, out_s1, col_off);
    st->s1_apply_count++;
}

static void mipu_apply_s2_pipe(
    uint32_t pipe_idx, uint64_t out_s2, uint32_t col_off, uint32_t flg_off, uint32_t min_bytes) {
    if (pipe_idx >= 2u || !mipu_ptr_valid(out_s2, min_bytes)) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);

    volatile z52_mipu_pipe_snap_t *pipe = &st->pipe[pipe_idx];
    uint64_t s2_col = out_s2 + (uint64_t)col_off;
    volatile uint8_t *s2_flg = (volatile uint8_t *)(uintptr_t)(out_s2 + (uint64_t)flg_off);

    int fw_wrote_rgb65 = (s2_flg[FW_MIPU_FLG_RGB65_R] != 0u ||
                          s2_flg[FW_MIPU_FLG_RGB65_G] != 0u ||
                          s2_flg[FW_MIPU_FLG_RGB65_B] != 0u) ? 1 : 0;
    int fw_wrote_cpxs  = (s2_flg[FW_MIPU_FLG_CPXS_A] != 0u ||
                          s2_flg[FW_MIPU_FLG_CPXS_D] != 0u) ? 1 : 0;

    /* 1. Snapshot Nikon's stock RGB65 & CPXS whenever stock firmware writes them */
    if (fw_wrote_rgb65) {
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            volatile const uint16_t *src =
                (volatile const uint16_t *)(uintptr_t)(s2_col + (uint64_t)k_rgb65_col_offs[ch]);
            for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                pipe->stock_rgb65[ch][k] = src[k];
            }
        }
        pipe->snap_flags |= Z52_MIPU_SNAP_RGB65;
    }
    if (fw_wrote_cpxs) {
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            volatile const int16_t *src =
                (volatile const int16_t *)(uintptr_t)(s2_col + (uint64_t)k_cpxs_col_offs[r]);
            for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                pipe->stock_cpxs[r][s] = src[s];
            }
        }
        pipe->snap_flags |= Z52_MIPU_SNAP_CPXS;
    }

    int active = mipu_is_active_now(st) && mipu_grade_allowed(st, 0);
    uint32_t cur_gen = st->grade_gen;

    /* 2. Inactive -> restore stock tables once if hardware previously held a custom grade */
    if (!active) {
        if (pipe->was_applied != 0u) {
            if (!fw_wrote_rgb65) {
                int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
                for (uint32_t ch = 0u; ch < 3u; ch++) {
                    volatile uint16_t *dst =
                        (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)k_rgb65_col_offs[ch]);
                    for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                        uint16_t id_v = (k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6);
                        dst[k] = have_snap ? pipe->stock_rgb65[ch][k] : id_v;
                    }
                    s2_flg[k_rgb65_flg_idx[ch]] = 1u;
                }
            }
            if (!fw_wrote_cpxs) {
                int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
                for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
                    volatile int16_t *dst =
                        (volatile int16_t *)(uintptr_t)(s2_col + (uint64_t)k_cpxs_col_offs[r]);
                    int16_t id_v = (r == 0u || r == 3u) ? 256 : 0;
                    for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                        dst[s] = have_snap ? pipe->stock_cpxs[r][s] : id_v;
                    }
                    s2_flg[k_cpxs_flg_idx[r]] = 1u;
                }
            }
            pipe->was_applied = 0u;
            st->restore_count++;
        }
        return;
    }

    /* 3. Active -> upload whenever Nikon rewrote tables OR grade_gen changed */
    int need_upload = (fw_wrote_rgb65 || fw_wrote_cpxs ||
                       pipe->was_applied == 0u || pipe->applied_gen != cur_gen) ? 1 : 0;
    if (!need_upload) {
        return;
    }

    /* 3a. Compose RGB65: out[ch][k] = lut_rgb65[ch](stock_rgb65[ch][k]) */
    int have_rgb_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
    for (uint32_t ch = 0u; ch < 3u; ch++) {
        volatile uint16_t *dst =
            (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)k_rgb65_col_offs[ch]);
        for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
            uint16_t base_v = have_rgb_snap
                ? pipe->stock_rgb65[ch][k]
                : ((k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6));
            dst[k] = eval_rgb65_u12(st->grade.rgb65[ch], base_v);
        }
        s2_flg[k_rgb65_flg_idx[ch]] = 1u;
    }

    /* 3b. Compose 32-sector CPXS HSL: M_out = M_lut * M_stock (or pure identity for mono/toned-mono
     *     since M1 already collapsed input chroma and RGB65 carries any selenium/sepia split tint). */
    int is_mono = ((st->grade.flags & Z52_MIPU_GRADE_MONO) != 0u);
    int have_cpxs_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
    volatile int16_t *d0 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_A_OFF);
    volatile int16_t *d1 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_B_OFF);
    volatile int16_t *d2 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_C_OFF);
    volatile int16_t *d3 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_D_OFF);
    volatile int16_t *d4 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_E_OFF);
    volatile int16_t *d5 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_F_OFF);

    for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
        if (is_mono) {
            d0[s] = 256; d1[s] = 0; d2[s] = 0; d3[s] = 256; d4[s] = 0; d5[s] = 0;
            continue;
        }
        int32_t sa = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[0][s] : 256;
        int32_t sb = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[1][s] : 0;
        int32_t sc = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[2][s] : 0;
        int32_t sd = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[3][s] : 256;
        int32_t se = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[4][s] : 0;
        int32_t sf = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[5][s] : 0;

        int32_t la = (int32_t)st->grade.cpxs[0][s];
        int32_t lb = (int32_t)st->grade.cpxs[1][s];
        int32_t lc = (int32_t)st->grade.cpxs[2][s];
        int32_t ld = (int32_t)st->grade.cpxs[3][s];
        int32_t le = (int32_t)st->grade.cpxs[4][s];
        int32_t lf = (int32_t)st->grade.cpxs[5][s];

        int32_t oa = (la * sa + lb * sc);
        int32_t ob = (la * sb + lb * sd);
        int32_t oc = (lc * sa + ld * sc);
        int32_t od = (lc * sb + ld * sd);
        int32_t oe = (le * sa + lf * sc);
        int32_t of = (le * sb + lf * sd);

        oa = (oa >= 0) ? ((oa + 128) >> 8) : -((-oa + 128) >> 8);
        ob = (ob >= 0) ? ((ob + 128) >> 8) : -((-ob + 128) >> 8);
        oc = (oc >= 0) ? ((oc + 128) >> 8) : -((-oc + 128) >> 8);
        od = (od >= 0) ? ((od + 128) >> 8) : -((-od + 128) >> 8);
        oe = se + ((oe >= 0) ? ((oe + 128) >> 8) : -((-oe + 128) >> 8));
        of = sf + ((of >= 0) ? ((of + 128) >> 8) : -((-of + 128) >> 8));

        d0[s] = (int16_t)clamp_i32(oa, -1024, 1024);
        d1[s] = (int16_t)clamp_i32(ob, -1024, 1024);
        d2[s] = (int16_t)clamp_i32(oc, -1024, 1024);
        d3[s] = (int16_t)clamp_i32(od, -1024, 1024);
        d4[s] = (int16_t)clamp_i32(oe, -512,  512);
        d5[s] = (int16_t)clamp_i32(of, -512,  512);
    }
    for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
        s2_flg[k_cpxs_flg_idx[r]] = 1u;
    }

    pipe->was_applied = 1u;
    pipe->applied_gen = cur_gen;
    st->s2_apply_count++;
}

static inline void mipu_copy_bytes_vol(volatile uint8_t *dst, volatile const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

/* ---- Native Picture Control Stage-0 & Stage-2 Injection ----
 * Stage 0 (0x4102B394 LV / 0x4102C37C Still FE & BE) compiles the 0x158-byte
 * Picture Control recipe into pc_s1 (884 B) and pc_s2 (134 B) BEFORE Stage 0.5,
 * Stage 1, and Stage 2. Temporarily swapping the task metadata's 0x158-byte
 * recipe during Stage 0 and curve_ptr (+0x4F0 / +0x420) during Stage 2 yields
 * 100% authentic native WL Flat processing while keeping user NP3, SNOR, and
 * NEF MakerNotes completely untouched. */

static inline int mipu_native_pc_env_ok(volatile const z52_isp_mipu_ram_t *st, int is_still) {
    if (!mipu_is_active_now(st)) {
        return 0;
    }
    if (is_still) {
        if ((st->still_enable & (Z52_MIPU_STILL_EN_FE | Z52_MIPU_STILL_EN_BE)) == 0u) {
            return 0;
        }
        uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
        if (disp_state == 2u || disp_state == 3u) {
            return 0;
        }
    }
    return 1;
}

static inline void mipu_stage0_swap_in(
    uint64_t *regs, volatile z52_isp_mipu_ram_t *st, uint64_t recipe_va, int is_still) {
    volatile uint32_t *lock_p = is_still ? &st->still_s0_in_use : &st->lv_s0_in_use;
    volatile uint32_t *ok_p   = is_still ? &st->still_s0_ok     : &st->lv_s0_ok;
    volatile uint8_t  *save_p = is_still ? st->still_s0_saved_recipe : st->lv_s0_saved_recipe;

    if (!mipu_ptr_valid(recipe_va, FW_PC_RECIPE_SIZE)) {
        *ok_p = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    if (__atomic_exchange_n(lock_p, 1u, __ATOMIC_ACQUIRE) != 0u) {
        *ok_p = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    volatile uint8_t *dst = (volatile uint8_t *)(uintptr_t)recipe_va;
    const uint8_t    *src = (const uint8_t *)(uintptr_t)st->native_pc_recipe_va;
    mipu_copy_bytes_vol(save_p, dst, FW_PC_RECIPE_SIZE);
    mipu_copy_bytes_vol(dst, src, FW_PC_RECIPE_SIZE);
    *(volatile uint64_t *)(uintptr_t)(recipe_va + FW_PC_RECIPE_CURVE_PTR_OFF) = st->native_pc_curve_va;
    *(volatile uint32_t *)(uintptr_t)(recipe_va + FW_PC_RECIPE_CURVE_GEN_OFF) =
        (st->native_pc_curve_va != 0ULL) ? st->native_pc_gen : 0u;
    regs[4] = recipe_va;
    regs[5] = 1ULL;
    *ok_p = 1u;
    if (is_still) {
        st->still_s0_inject_count++;
    } else {
        st->lv_s0_inject_count++;
    }
}

static inline void mipu_stage0_restore(uint64_t *regs, int is_still) {
    if (regs[4] == 0ULL || regs[5] == 0ULL) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    volatile uint8_t  *save_p = is_still ? st->still_s0_saved_recipe : st->lv_s0_saved_recipe;
    volatile uint32_t *lock_p = is_still ? &st->still_s0_in_use : &st->lv_s0_in_use;
    mipu_copy_bytes_vol((volatile uint8_t *)(uintptr_t)regs[4], save_p, FW_PC_RECIPE_SIZE);
    __atomic_store_n(lock_p, 0u, __ATOMIC_RELEASE);
    regs[4] = 0ULL;
    regs[5] = 0ULL;
}

void z52_isp_pc_lv_stage0_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    if (st->base_profile != Z52_MIPU_BASE_NEUTRAL) {
        st->lv_s0_ok = 0u;
        return;
    }
    if (!mipu_native_pc_env_ok(st, 0)) {
        st->lv_s0_ok = 0u;
        return;
    }
    if (!mipu_native_pc_ready(st)) {
        st->lv_s0_ok = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    if (!mipu_ptr_valid(regs[0], 8ULL)) {
        st->lv_s0_ok = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    uint64_t lv_obj = *(volatile const uint64_t *)(uintptr_t)regs[0];
    if (!mipu_ptr_valid(lv_obj, FW_PC_LV_OBJ_META_OFF + 8ULL)) {
        st->lv_s0_ok = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    uint64_t lv_meta = *(volatile const uint64_t *)(uintptr_t)(lv_obj + FW_PC_LV_OBJ_META_OFF);
    if (!mipu_ptr_valid(lv_meta, FW_PC_LV_META_RECIPE_OFF + FW_PC_RECIPE_SIZE)) {
        st->lv_s0_ok = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    mipu_stage0_swap_in(regs, st, lv_meta + FW_PC_LV_META_RECIPE_OFF, 0);
}

void z52_isp_pc_lv_stage0_after(uint64_t *regs) {
    mipu_stage0_restore(regs, 0);
}

void z52_isp_pc_still_stage0_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    if (st->base_profile != Z52_MIPU_BASE_NEUTRAL) {
        st->still_s0_ok = 0u;
        return;
    }
    if (!mipu_native_pc_env_ok(st, 1)) {
        st->still_s0_ok = 0u;
        return;
    }
    if (!mipu_native_pc_ready(st)) {
        st->still_s0_ok = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    if (!mipu_ptr_valid(regs[0], FW_PC_STILL_FE_X0_LV_OBJ_OFF + 8ULL)) {
        st->still_s0_ok = 0u;
        st->native_pc_bypass_count++;
        return;
    }
    uint64_t still_r = *(volatile const uint64_t *)(uintptr_t)regs[0];
    uint64_t recipe_va = 0ULL;
    if (still_r != 0ULL) {
        /* Still Backend: R -> M = [R + 0x710], bypass HEIF (M + 0x2FC != 0), recipe @ M + 0x300 */
        if (!mipu_ptr_valid(still_r, FW_MIPU_STILL_R_META_OFF + 8ULL)) {
            st->still_s0_ok = 0u;
            st->native_pc_bypass_count++;
            return;
        }
        uint64_t meta_m = *(volatile const uint64_t *)(uintptr_t)(still_r + FW_MIPU_STILL_R_META_OFF);
        if (!mipu_ptr_valid(meta_m, FW_PC_STILL_M_RECIPE_OFF + FW_PC_RECIPE_SIZE)) {
            st->still_s0_ok = 0u;
            st->native_pc_bypass_count++;
            return;
        }
        uint32_t heif = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_HEIF_OFF);
        if (heif != 0u) {
            st->still_s0_ok = 0u;
            st->native_pc_bypass_count++;
            return;
        }
        recipe_va = meta_m + FW_PC_STILL_M_RECIPE_OFF;
    } else {
        /* Still Frontend: [x0]==0 -> lv_obj = [x0 + 0x38] -> lv_meta = [lv_obj + 0xA58] -> +0x3D0 */
        uint64_t lv_obj = *(volatile const uint64_t *)(uintptr_t)(regs[0] + FW_PC_STILL_FE_X0_LV_OBJ_OFF);
        if (!mipu_ptr_valid(lv_obj, FW_PC_LV_OBJ_META_OFF + 8ULL)) {
            st->still_s0_ok = 0u;
            st->native_pc_bypass_count++;
            return;
        }
        uint64_t lv_meta = *(volatile const uint64_t *)(uintptr_t)(lv_obj + FW_PC_LV_OBJ_META_OFF);
        if (!mipu_ptr_valid(lv_meta, FW_PC_LV_META_RECIPE_OFF + FW_PC_RECIPE_SIZE)) {
            st->still_s0_ok = 0u;
            st->native_pc_bypass_count++;
            return;
        }
        recipe_va = lv_meta + FW_PC_LV_META_RECIPE_OFF;
    }
    mipu_stage0_swap_in(regs, st, recipe_va, 1);
}

void z52_isp_pc_still_stage0_after(uint64_t *regs) {
    mipu_stage0_restore(regs, 1);
}

/* Stage-2 257-point custom curve pointer & cache-invalidation gate injection.
 * Uses trampoline-preserved regs[4..5] for (curve_ptr_va, orig_curve_ptr) and
 * regs[2..3] for (gate_va, orig_gate). */
static inline int mipu_native_curve_s2_before(
    uint64_t *regs, int is_still, uint32_t path_bit, int force_bypass) {
    regs[2] = 0ULL;
    regs[3] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    volatile uint32_t *last_gen_p = is_still ? &st->still_npc_last_gen : &st->lv_npc_last_gen;
    uint32_t gate_off = is_still ? FW_MIPU_STILL_S2_IN_GATE_OFF : FW_MIPU_LV_S2_IN_GATE_OFF;

    int want_native = (!force_bypass) &&
                      (st->base_profile == Z52_MIPU_BASE_NEUTRAL) &&
                      mipu_native_pc_ready(st) &&
                      mipu_native_pc_env_ok(st, is_still) &&
                      ((!is_still) || ((st->still_enable & path_bit) != 0u)) &&
                      ((is_still ? st->still_s0_ok : st->lv_s0_ok) != 0u);

    if (!want_native) {
        /* Transitioning OFF from native PC: force Stage-2 gate=1 once so stock 0x410F584C
         * reloads the user's original 257-pt curve / tone curve into MIPU SRAM. */
        if (*last_gen_p != 0u && mipu_ptr_valid(regs[0], (uint64_t)gate_off + 1ULL)) {
            uint64_t gate_va = regs[0] + (uint64_t)gate_off;
            regs[2] = gate_va;
            regs[3] = (uint64_t)(*(volatile const uint8_t *)(uintptr_t)gate_va);
            *(volatile uint8_t *)(uintptr_t)gate_va = 1u;
            *last_gen_p = 0u;
        }
        return 0;
    }

    uint64_t curve_ptr_va = 0ULL;
    if (!is_still) {
        if (mipu_ptr_valid(regs[0], FW_MIPU_LV_S2_IN_META_PTR_OFF + 8ULL)) {
            uint64_t lv_meta = *(volatile const uint64_t *)(uintptr_t)(regs[0] + FW_MIPU_LV_S2_IN_META_PTR_OFF);
            if (mipu_ptr_valid(lv_meta, FW_PC_LV_META_CURVE_PTR_OFF + 8ULL)) {
                curve_ptr_va = lv_meta + FW_PC_LV_META_CURVE_PTR_OFF;
            }
        }
    } else {
        if (mipu_ptr_valid(regs[0], FW_PC_STILL_S2_X0_LV_OBJ_OFF + 8ULL)) {
            uint64_t still_r = *(volatile const uint64_t *)(uintptr_t)regs[0];
            if (still_r != 0ULL) {
                if (mipu_ptr_valid(still_r, FW_MIPU_STILL_R_META_OFF + 8ULL)) {
                    uint64_t meta_m = *(volatile const uint64_t *)(uintptr_t)(still_r + FW_MIPU_STILL_R_META_OFF);
                    if (mipu_ptr_valid(meta_m, FW_PC_STILL_M_CURVE_PTR_OFF + 8ULL)) {
                        curve_ptr_va = meta_m + FW_PC_STILL_M_CURVE_PTR_OFF;
                    }
                }
            } else {
                uint64_t lv_obj = *(volatile const uint64_t *)(uintptr_t)(regs[0] + FW_PC_STILL_S2_X0_LV_OBJ_OFF);
                if (mipu_ptr_valid(lv_obj, FW_PC_LV_OBJ_META_OFF + 8ULL)) {
                    uint64_t lv_meta = *(volatile const uint64_t *)(uintptr_t)(lv_obj + FW_PC_LV_OBJ_META_OFF);
                    if (mipu_ptr_valid(lv_meta, FW_PC_LV_META_CURVE_PTR_OFF + 8ULL)) {
                        curve_ptr_va = lv_meta + FW_PC_LV_META_CURVE_PTR_OFF;
                    }
                }
            }
        }
    }

    if (curve_ptr_va == 0ULL) {
        st->native_pc_bypass_count++;
        return 0;
    }

    uint64_t orig_ptr = *(volatile const uint64_t *)(uintptr_t)curve_ptr_va;
    regs[4] = curve_ptr_va;
    regs[5] = orig_ptr;
    *(volatile uint64_t *)(uintptr_t)curve_ptr_va = st->native_pc_curve_va;
    st->s2_curve_inject_count++;

    uint32_t cur_npc_gen = st->native_pc_gen;
    if (*last_gen_p != cur_npc_gen && mipu_ptr_valid(regs[0], (uint64_t)gate_off + 1ULL)) {
        uint64_t gate_va = regs[0] + (uint64_t)gate_off;
        regs[2] = gate_va;
        regs[3] = (uint64_t)(*(volatile const uint8_t *)(uintptr_t)gate_va);
        *(volatile uint8_t *)(uintptr_t)gate_va = 1u;
        *last_gen_p = cur_npc_gen;
    }
    return 1;
}

static inline void mipu_native_curve_s2_after(uint64_t *regs) {
    if (regs[2] != 0ULL) {
        *(volatile uint8_t *)(uintptr_t)regs[2] = (uint8_t)regs[3];
        regs[2] = 0ULL;
    }
    if (regs[4] != 0ULL) {
        *(volatile uint64_t *)(uintptr_t)regs[4] = regs[5];
        regs[4] = 0ULL;
    }
}

/* ---- LiveView-ONLY HookSpec Callbacks ----
 * All 4 stock callees take only (x0, x1); z52patch/hooks.py preserves regs[2..7]
 * across the original call, so before() stashes output struct pointers in regs[6..7]
 * and native Stage-2 curve/gate restore info in regs[2..5] on the trampoline's stack
 * frame (100% reentrant, zero shared scratch). */

void z52_isp_mipu_s1_single_before(uint64_t *regs) {
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    if (mipu_ptr_valid(regs[1], 16ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
    }
}

void z52_isp_mipu_s1_single_after(uint64_t *regs) {
    if (regs[6] != 0ULL) {
        mipu_apply_s1_pipe(regs[6], FW_MIPU_S1_PRIMARY_COL_OFF);
    }
}

void z52_isp_mipu_s1_dual_before(uint64_t *regs) {
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    if (mipu_ptr_valid(regs[1], 24ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
        regs[7] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 16ULL);
    }
}

void z52_isp_mipu_s1_dual_after(uint64_t *regs) {
    if (regs[6] != 0ULL) {
        mipu_apply_s1_pipe(regs[6], FW_MIPU_S1_PRIMARY_COL_OFF);
    }
    if (regs[7] != 0ULL) {
        mipu_apply_s1_pipe(regs[7], FW_MIPU_S1_SECOND_COL_OFF);
    }
}

void z52_isp_mipu_s2_single_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    if (mipu_ptr_valid(regs[1], 8ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)regs[1];
    }
    mipu_native_curve_s2_before(regs, 0, 0u, 0);
}

void z52_isp_mipu_s2_single_after(uint64_t *regs) {
    mipu_native_curve_s2_after(regs);
    if (regs[6] != 0ULL) {
        mipu_apply_s2_pipe(
            0u, regs[6],
            FW_MIPU_S2_PRIMARY_COL_OFF, FW_MIPU_S2_PRIMARY_FLG_OFF,
            FW_MIPU_S2_PRIMARY_MIN_BYTES);
    }
}

void z52_isp_mipu_s2_dual_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    if (mipu_ptr_valid(regs[1], 16ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)regs[1];
        regs[7] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
    }
    mipu_native_curve_s2_before(regs, 0, 0u, 0);
}

void z52_isp_mipu_s2_dual_after(uint64_t *regs) {
    mipu_native_curve_s2_after(regs);
    if (regs[6] != 0ULL) {
        mipu_apply_s2_pipe(
            0u, regs[6],
            FW_MIPU_S2_PRIMARY_COL_OFF, FW_MIPU_S2_PRIMARY_FLG_OFF,
            FW_MIPU_S2_PRIMARY_MIN_BYTES);
    }
    if (regs[7] != 0ULL) {
        mipu_apply_s2_pipe(
            1u, regs[7],
            FW_MIPU_S2_SECOND_COL_OFF, FW_MIPU_S2_SECOND_FLG_OFF,
            FW_MIPU_S2_SECOND_MIN_BYTES);
    }
}

/* ---- Still Capture (MIPU Main @ 0x15100000) Stage 1 & Stage 2 Composition ---- */

static inline int mipu_still_env_ok(volatile const z52_isp_mipu_ram_t *st, uint32_t path_bit) {
    if (!mipu_is_active_now(st)) {
        return 0;
    }
    if ((st->still_enable & path_bit) == 0u) {
        return 0;
    }
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    /* Never grade Playback / Retouch in-camera develop (disp_state == 2 or 3) */
    if (disp_state == 2u || disp_state == 3u) {
        return 0;
    }
    return 1;
}

static void mipu_apply_still_s1(uint64_t out_s1, uint32_t path_bit) {
    if (!mipu_ptr_valid(out_s1, FW_MIPU_S1_MIN_BYTES)) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    if (!mipu_still_env_ok(st, path_bit) || !mipu_grade_allowed(st, 1)) {
        return;
    }
    if ((st->still_enable & Z52_MIPU_STILL_EN_M1) == 0u) {
        return;
    }
    mipu_compose_m1_cmat(st, out_s1, FW_MIPU_S1_PRIMARY_COL_OFF);
    st->still_s1_apply_count++;
}

static void mipu_apply_still_s2(uint64_t out_s2, uint32_t path_bit, int force_bypass) {
    if (!mipu_ptr_valid(out_s2, FW_MIPU_S2_STILL_MIN_BYTES)) {
        return;
    }
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);

    volatile z52_mipu_pipe_snap_t *pipe = &st->still_pipe;
    uint64_t s2_col = out_s2 + (uint64_t)FW_MIPU_S2_STILL_COL_OFF;
    volatile uint8_t *s2_flg = (volatile uint8_t *)(uintptr_t)(out_s2 + (uint64_t)FW_MIPU_S2_STILL_FLG_OFF);

    int fw_wrote_rgb65 = (s2_flg[FW_MIPU_FLG_RGB65_R] != 0u ||
                          s2_flg[FW_MIPU_FLG_RGB65_G] != 0u ||
                          s2_flg[FW_MIPU_FLG_RGB65_B] != 0u) ? 1 : 0;
    int fw_wrote_cpxs  = (s2_flg[FW_MIPU_FLG_CPXS_A] != 0u ||
                          s2_flg[FW_MIPU_FLG_CPXS_D] != 0u) ? 1 : 0;
    st->still_last_flags = ((uint32_t)fw_wrote_rgb65) | ((uint32_t)fw_wrote_cpxs << 1);

    /* 1. Snapshot Nikon's stock Still RGB65 & CPXS whenever stock firmware writes them */
    if (fw_wrote_rgb65) {
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            volatile const uint16_t *src =
                (volatile const uint16_t *)(uintptr_t)(s2_col + (uint64_t)k_rgb65_col_offs[ch]);
            for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                pipe->stock_rgb65[ch][k] = src[k];
            }
        }
        pipe->snap_flags |= Z52_MIPU_SNAP_RGB65;
    }
    if (fw_wrote_cpxs) {
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            volatile const int16_t *src =
                (volatile const int16_t *)(uintptr_t)(s2_col + (uint64_t)k_cpxs_col_offs[r]);
            for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                pipe->stock_cpxs[r][s] = src[s];
            }
        }
        pipe->snap_flags |= Z52_MIPU_SNAP_CPXS;
    }

    uint32_t mask = st->still_enable;
    int en_rgb65 = ((mask & Z52_MIPU_STILL_EN_RGB65) != 0u) ? 1 : 0;
    int en_cpxs  = ((mask & Z52_MIPU_STILL_EN_CPXS) != 0u) ? 1 : 0;
    int active   = (!force_bypass) && mipu_still_env_ok(st, path_bit) &&
                   mipu_grade_allowed(st, 1) && (en_rgb65 || en_cpxs);
    uint32_t cur_gen = st->grade_gen;

    /* 2. Inactive or bypassed -> restore stock tables once if MIPU SRAM held custom grade */
    if (!active) {
        if (force_bypass) {
            st->still_bypass_count++;
        }
        if (pipe->was_applied != 0u) {
            if (!fw_wrote_rgb65) {
                int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
                for (uint32_t ch = 0u; ch < 3u; ch++) {
                    volatile uint16_t *dst =
                        (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)k_rgb65_col_offs[ch]);
                    for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                        uint16_t id_v = (k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6);
                        dst[k] = have_snap ? pipe->stock_rgb65[ch][k] : id_v;
                    }
                    s2_flg[k_rgb65_flg_idx[ch]] = 1u;
                }
            }
            if (!fw_wrote_cpxs) {
                int have_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
                for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
                    volatile int16_t *dst =
                        (volatile int16_t *)(uintptr_t)(s2_col + (uint64_t)k_cpxs_col_offs[r]);
                    int16_t id_v = (r == 0u || r == 3u) ? 256 : 0;
                    for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
                        dst[s] = have_snap ? pipe->stock_cpxs[r][s] : id_v;
                    }
                    s2_flg[k_cpxs_flg_idx[r]] = 1u;
                }
            }
            pipe->was_applied = 0u;
            st->still_restore_count++;
        }
        return;
    }

    /* 3. Active -> upload whenever Nikon rewrote tables OR grade_gen changed */
    int need_upload = (fw_wrote_rgb65 || fw_wrote_cpxs ||
                       pipe->was_applied == 0u || pipe->applied_gen != cur_gen) ? 1 : 0;
    if (!need_upload) {
        return;
    }

    /* 3a. Compose RGB65 if enabled */
    if (en_rgb65) {
        int have_rgb_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_RGB65) != 0u);
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            volatile uint16_t *dst =
                (volatile uint16_t *)(uintptr_t)(s2_col + (uint64_t)k_rgb65_col_offs[ch]);
            for (uint32_t k = 0u; k < FW_MIPU_S2_RGB65_POINTS; k++) {
                uint16_t base_v = have_rgb_snap
                    ? pipe->stock_rgb65[ch][k]
                    : ((k == 64u) ? FW_MIPU_S2_RGB65_MAX : (uint16_t)(k << 6));
                dst[k] = eval_rgb65_u12(st->grade.rgb65[ch], base_v);
            }
            s2_flg[k_rgb65_flg_idx[ch]] = 1u;
        }
    }

    /* 3b. Compose 32-sector CPXS HSL if enabled */
    if (en_cpxs) {
        int is_mono = ((st->grade.flags & Z52_MIPU_GRADE_MONO) != 0u);
        int have_cpxs_snap = ((pipe->snap_flags & Z52_MIPU_SNAP_CPXS) != 0u);
        volatile int16_t *d0 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_A_OFF);
        volatile int16_t *d1 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_B_OFF);
        volatile int16_t *d2 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_C_OFF);
        volatile int16_t *d3 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_D_OFF);
        volatile int16_t *d4 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_E_OFF);
        volatile int16_t *d5 = (volatile int16_t *)(uintptr_t)(s2_col + FW_MIPU_S2_CPXS_F_OFF);

        for (uint32_t s = 0u; s < FW_MIPU_S2_CPXS_SECTORS; s++) {
            if (is_mono) {
                d0[s] = 256; d1[s] = 0; d2[s] = 0; d3[s] = 256; d4[s] = 0; d5[s] = 0;
                continue;
            }
            int32_t sa = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[0][s] : 256;
            int32_t sb = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[1][s] : 0;
            int32_t sc = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[2][s] : 0;
            int32_t sd = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[3][s] : 256;
            int32_t se = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[4][s] : 0;
            int32_t sf = have_cpxs_snap ? (int32_t)pipe->stock_cpxs[5][s] : 0;

            int32_t la = (int32_t)st->grade.cpxs[0][s];
            int32_t lb = (int32_t)st->grade.cpxs[1][s];
            int32_t lc = (int32_t)st->grade.cpxs[2][s];
            int32_t ld = (int32_t)st->grade.cpxs[3][s];
            int32_t le = (int32_t)st->grade.cpxs[4][s];
            int32_t lf = (int32_t)st->grade.cpxs[5][s];

            int32_t oa = (la * sa + lb * sc);
            int32_t ob = (la * sb + lb * sd);
            int32_t oc = (lc * sa + ld * sc);
            int32_t od = (lc * sb + ld * sd);
            int32_t oe = (le * sa + lf * sc);
            int32_t of = (le * sb + lf * sd);

            oa = (oa >= 0) ? ((oa + 128) >> 8) : -((-oa + 128) >> 8);
            ob = (ob >= 0) ? ((ob + 128) >> 8) : -((-ob + 128) >> 8);
            oc = (oc >= 0) ? ((oc + 128) >> 8) : -((-oc + 128) >> 8);
            od = (od >= 0) ? ((od + 128) >> 8) : -((-od + 128) >> 8);
            oe = se + ((oe >= 0) ? ((oe + 128) >> 8) : -((-oe + 128) >> 8));
            of = sf + ((of >= 0) ? ((of + 128) >> 8) : -((-of + 128) >> 8));

            d0[s] = (int16_t)clamp_i32(oa, -1024, 1024);
            d1[s] = (int16_t)clamp_i32(ob, -1024, 1024);
            d2[s] = (int16_t)clamp_i32(oc, -1024, 1024);
            d3[s] = (int16_t)clamp_i32(od, -1024, 1024);
            d4[s] = (int16_t)clamp_i32(oe, -512,  512);
            d5[s] = (int16_t)clamp_i32(of, -512,  512);
        }
        for (uint32_t r = 0u; r < FW_MIPU_S2_CPXS_ROWS; r++) {
            s2_flg[k_cpxs_flg_idx[r]] = 1u;
        }
    }

    pipe->was_applied = 1u;
    pipe->applied_gen = cur_gen;
    st->still_s2_apply_count++;
}

/* ---- Still Capture HookSpec Callbacks ---- */

void z52_isp_mipu_still_fe_s1_before(uint64_t *regs) {
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    st->still_fe_s1_hits++;
    if (mipu_ptr_valid(regs[1], 16ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
    }
}

void z52_isp_mipu_still_fe_s1_after(uint64_t *regs) {
    if (regs[6] != 0ULL) {
        mipu_apply_still_s1(regs[6], Z52_MIPU_STILL_EN_FE);
    }
}

void z52_isp_mipu_still_fe_s2_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    st->still_fe_s2_hits++;
    if (mipu_ptr_valid(regs[1], 8ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)regs[1];
    }
    mipu_native_curve_s2_before(regs, 1, Z52_MIPU_STILL_EN_FE, 0);
}

void z52_isp_mipu_still_fe_s2_after(uint64_t *regs) {
    mipu_native_curve_s2_after(regs);
    if (regs[6] != 0ULL) {
        mipu_apply_still_s2(regs[6], Z52_MIPU_STILL_EN_FE, 0);
    }
}

void z52_isp_mipu_still_be_s1_before(uint64_t *regs) {
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    st->still_be_s1_hits++;
    if (mipu_ptr_valid(regs[1], 16ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)(regs[1] + 8ULL);
    }
}

void z52_isp_mipu_still_be_s1_after(uint64_t *regs) {
    if (regs[6] != 0ULL) {
        mipu_apply_still_s1(regs[6], Z52_MIPU_STILL_EN_BE);
    }
}

void z52_isp_mipu_still_be_s2_before(uint64_t *regs) {
    regs[4] = 0ULL;
    regs[5] = 0ULL;
    regs[6] = 0ULL;
    regs[7] = 0ULL;
    volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
    mipu_init_if_needed(st);
    st->still_be_s2_hits++;
    if (mipu_ptr_valid(regs[1], 8ULL)) {
        regs[6] = *(volatile const uint64_t *)(uintptr_t)regs[1];
    }
    int is_heif = 0;
    if (mipu_ptr_valid(regs[0], 8ULL)) {
        regs[7] = *(volatile const uint64_t *)(uintptr_t)regs[0]; /* Backend frame R */
        if (regs[7] != 0ULL && mipu_ptr_valid(regs[7], FW_MIPU_STILL_R_META_OFF + 8ULL)) {
            uint64_t meta_m = *(volatile const uint64_t *)(uintptr_t)(regs[7] + FW_MIPU_STILL_R_META_OFF);
            if (mipu_ptr_valid(meta_m, FW_MIPU_STILL_M_HEIF_OFF + 4ULL)) {
                uint32_t heif = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_HEIF_OFF);
                if (heif != 0u) {
                    is_heif = 1;
                }
            }
        }
    }
    mipu_native_curve_s2_before(regs, 1, Z52_MIPU_STILL_EN_BE, is_heif);
}

void z52_isp_mipu_still_be_s2_after(uint64_t *regs) {
    mipu_native_curve_s2_after(regs);
    if (regs[6] == 0ULL) {
        return;
    }
    int force_bypass = 0;
    if (regs[7] != 0ULL && mipu_ptr_valid(regs[7], FW_MIPU_STILL_R_META_OFF + 8ULL)) {
        uint64_t meta_m = *(volatile const uint64_t *)(uintptr_t)(regs[7] + FW_MIPU_STILL_R_META_OFF);
        if (mipu_ptr_valid(meta_m, FW_MIPU_STILL_M_HEIF_OFF + 4ULL)) {
            uint32_t cat  = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_CAT_OFF);
            uint32_t heif = *(volatile const uint32_t *)(uintptr_t)(meta_m + FW_MIPU_STILL_M_HEIF_OFF);
            volatile z52_isp_mipu_ram_t *st = z52_isp_mipu_ram();
            st->still_last_cat  = cat;
            st->still_last_heif = heif;
            if (heif != 0u) {
                force_bypass = 1;
            }
        }
    }
    mipu_apply_still_s2(regs[6], Z52_MIPU_STILL_EN_BE, force_bypass);
}
