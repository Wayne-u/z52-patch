#include "z52_cube_fit_internal.h"

/* ============================================================================
 * 3. Video LUT: OKLab EXPEED 7 DISP View Assist Fitter (448 B z52_va_bundle_t)
 * ============================================================================ */

static const uint16_t k_va_cra_x[31] = {
    32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 480, 512,
    544, 576, 608, 640, 672, 704, 736, 768, 800, 832, 864, 896, 928, 960, 992,
};
static const uint16_t k_va_crb_x[31] = {
    2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512,
    768, 1024, 1536, 2048, 2560, 3072, 3584, 4096, 4608, 5120, 5632, 6144, 6656, 7168, 7680,
};
static const uint16_t k_va_crb_m0_evf_y[33] = {
    0, 256, 342, 404, 456, 540, 608, 720, 812, 962, 1084, 1284, 1448, 1714, 1934, 2288,
    2580, 3056, 3444, 4078, 4598, 5046, 5444, 5804, 6138, 6446, 6736, 7008, 7266, 7514, 7748, 7974, 8190,
};
static const float k_va_evf_mat[3][3] = {
    { 892.0f / 1024.0f, 123.0f / 1024.0f,   9.0f / 1024.0f },
    {   6.0f / 1024.0f, 1041.0f / 1024.0f, -23.0f / 1024.0f },
    {   6.0f / 1024.0f,  -19.0f / 1024.0f, 1037.0f / 1024.0f },
};

/* Precomputed Curve A initializers (0..8192): 0=linear, 1=sRGB, 2=exp2(Log) */
static const uint16_t k_va_cra_exp2[33] = {
    0, 13, 27, 45, 65, 88, 115, 147, 183, 225, 273, 329, 394, 468, 554, 654,
    769, 902, 1055, 1232, 1436, 1672, 1945, 2259, 2623, 3042, 3527, 4086, 4732, 5478, 6338, 7332, 8192,
};

static inline float va_knot(uint32_t k) {
    if (k == 0u) return 0.0f;
    if (k >= 32u) return 1.0f;
    return (float)k_va_crb_x[k - 1u] * (1.0f / 8192.0f);
}

static inline float va_eval_cra(const float cra[33], float u) {
    float pos = cf_clamp01(u) * 32.0f;
    uint32_t i = (uint32_t)pos;
    if (i >= 32u) return cra[32];
    return cra[i] + (cra[i + 1u] - cra[i]) * (pos - (float)i);
}

static float va_eval_crb(const float crb[33], float x) {
    if (x <= 0.0f) return crb[0];
    if (x >= 1.0f) return crb[32];
    uint32_t lo = 0u, hi = 32u;
    while (hi - lo > 1u) {
        uint32_t mid = (lo + hi) >> 1u;
        if (x < va_knot(mid)) hi = mid;
        else lo = mid;
    }
    float k0 = va_knot(lo), dk = va_knot(hi) - k0;
    float t = (dk > 1e-7f) ? ((x - k0) / dk) : 0.0f;
    return crb[lo] + (crb[hi] - crb[lo]) * t;
}

static float va_inv_crb(const float crb[33], float y) {
    if (y <= crb[0]) return 0.0f;
    if (y >= crb[32]) return 1.0f;
    for (uint32_t i = 0u; i < 32u; i++) {
        if (y <= crb[i + 1u] || i == 31u) {
            float dy = crb[i + 1u] - crb[i];
            float t = (dy > 1e-6f) ? cf_clamp01((y - crb[i]) / dy) : 0.0f;
            return va_knot(i) + (va_knot(i + 1u) - va_knot(i)) * t;
        }
    }
    return 1.0f;
}

static void va_pack_curve128(uint8_t out[128], const uint16_t ys[33], const uint16_t xs[31]) {
    for (uint32_t i = 0u; i < 33u; i++) {
        out[i * 2u]      = (uint8_t)(ys[i] & 0xFFu);
        out[i * 2u + 1u] = (uint8_t)(ys[i] >> 8u);
    }
    for (uint32_t i = 0u; i < 31u; i++) {
        out[66u + i * 2u]      = (uint8_t)(xs[i] & 0xFFu);
        out[66u + i * 2u + 1u] = (uint8_t)(xs[i] >> 8u);
    }
}

static void va_pack_mat24_and_rescale(
    const float M[3][3], const float crb_in[33], uint8_t mat24[24], float crb_out[33]) {
    float peak = 0.0f;
    for (int r = 0; r < 3; r++)
        for (int c = 0; c < 3; c++) {
            float v = cf_fabs(M[r][c]);
            if (v > peak) peak = v;
        }
    const float limit = 2040.0f / 1024.0f;
    float alpha = (peak > limit) ? (limit / peak) : 1.0f;
    mat24[0] = 0x01u; mat24[1] = 0x01u;
    int idx = 0;
    for (int r = 0; r < 3; r++) {
        for (int c = 0; c < 3; c++) {
            int32_t q = cf_iround(M[r][c] * alpha * 1024.0f);
            if (q < -2048) q = -2048;
            if (q > 2047)  q = 2047;
            uint16_t u = (uint16_t)(int16_t)q;
            mat24[2 + idx * 2]     = (uint8_t)(u & 0xFFu);
            mat24[2 + idx * 2 + 1] = (uint8_t)(u >> 8u);
            idx++;
        }
    }
    mat24[20] = 0x01u; mat24[21] = 0u; mat24[22] = 0u; mat24[23] = 0u;
    for (uint32_t k = 0u; k < 33u; k++) {
        crb_out[k] = (alpha < 1.0f) ? va_eval_crb(crb_in, va_knot(k) / alpha) : crb_in[k];
    }
}

typedef struct va_sample {
    float in_rgb[3];
    float out_rgb[3];
    cf_oklab_t ref_ok;
    float w;
} va_sample_t;

static float va_eval_ok_loss(
    const va_sample_t *samps, uint32_t ns, float wtot,
    const float a_in[][3], const float M[3][3], const float crb[33]) {
    float tot = 0.0f;
    for (uint32_t i = 0u; i < ns; i++) {
        const float *a = a_in[i];
        float rh = va_eval_crb(crb, M[0][0]*a[0] + M[0][1]*a[1] + M[0][2]*a[2]);
        float gh = va_eval_crb(crb, M[1][0]*a[0] + M[1][1]*a[1] + M[1][2]*a[2]);
        float bh = va_eval_crb(crb, M[2][0]*a[0] + M[2][1]*a[1] + M[2][2]*a[2]);
        tot += samps[i].w * cf_oklab_dist(samps[i].ref_ok, cf_srgb_to_oklab(rh, gh, bh));
    }
    return tot / wtot;
}

/* Log-aware sample builder (mirrors tools/cube2zlut.py::_va_build_samples).
 * prof ids: 0 linear, 1 sRGB, 2 S-Log3, 3 N-Log, 4 Log3G10, 5 exp2. */
static const uint16_t k_va_cra_slog3[33] = {
    0, 0, 0, 0, 1, 2, 3, 5, 7, 11, 15, 20, 27, 37, 50, 66, 89, 118, 157, 209, 277, 368, 489, 648,
    860, 1140, 1511, 2003, 2656, 3520, 4664, 6182, 8192,
};
static const uint16_t k_va_cra_nlog[33] = {
    0, 0, 0, 0, 0, 4, 10, 18, 30, 44, 62, 84, 110, 141, 177, 219, 271, 335, 415, 513, 635, 786, 972,
    1203, 1489, 1843, 2281, 2822, 3493, 4322, 5349, 6620, 8192,
};
static const uint16_t k_va_cra_log3g10[33] = {
    0, 0, 0, 0, 0, 1, 1, 2, 3, 4, 6, 9, 13, 18, 25, 34, 48, 66, 91, 126, 174, 240, 330, 456, 628,
    866, 1194, 1647, 2270, 3128, 4312, 5943, 8192,
};
static const float k_va_prof_range[6][2] = {
    { 0.0f, 1.0f }, { 0.0f, 1.0f }, { 0.093f, 0.90f }, { 0.125f, 0.95f }, { 0.0f, 0.85f }, { 0.04f, 0.95f },
};
static const float k_va_709_to_sg3c[3][3] = {
    { 0.645721f, 0.259112f, 0.095167f }, { 0.087539f, 0.759656f, 0.152805f }, { 0.036954f, 0.129285f, 0.833761f },
};
static const float k_va_709_to_2020[3][3] = {
    { 0.627404f, 0.329283f, 0.043313f }, { 0.069097f, 0.919540f, 0.011362f }, { 0.016391f, 0.088013f, 0.895595f },
};
static const float k_va_709_to_rwg[3][3] = {
    { 0.544632f, 0.371170f, 0.084198f }, { 0.061394f, 0.785051f, 0.153555f }, { 0.019937f, 0.149927f, 0.830136f },
};
/* Linear Rec.709 ColorChecker / skin / primaries + weight */
static const float k_va_real_lin[20][4] = {
    { 0.171457f, 0.084608f, 0.057949f, 2.5f }, { 0.539822f, 0.304720f, 0.223414f, 2.5f },
    { 0.672054f, 0.391805f, 0.237915f, 2.5f }, { 0.807346f, 0.563945f, 0.445146f, 2.5f },
    { 0.121930f, 0.194240f, 0.337542f, 1.5f }, { 0.095206f, 0.150314f, 0.056237f, 1.5f },
    { 0.234972f, 0.215897f, 0.439491f, 1.2f }, { 0.135689f, 0.508611f, 0.402424f, 1.2f },
    { 0.672054f, 0.208530f, 0.025307f, 1.5f }, { 0.080363f, 0.104700f, 0.381351f, 1.2f },
    { 0.533493f, 0.102277f, 0.124613f, 1.5f }, { 0.112169f, 0.045076f, 0.150314f, 1.2f },
    { 0.337542f, 0.502498f, 0.051277f, 1.5f }, { 0.744578f, 0.365980f, 0.027212f, 1.5f },
    { 0.577062f, 0.029488f, 0.034365f, 1.2f }, { 0.039682f, 0.371063f, 0.072253f, 1.2f },
    { 0.029488f, 0.064641f, 0.445146f, 1.2f }, { 0.837793f, 0.617476f, 0.019378f, 1.2f },
    { 0.014350f, 0.391805f, 0.603827f, 1.2f }, { 0.527207f, 0.057949f, 0.313898f, 1.2f },
};
static const float k_va_exp_gain[5][2] = {
    { 0.22f, 0.8f }, { 0.55f, 1.2f }, { 1.0f, 1.5f }, { 2.2f, 1.2f }, { 4.8f, 0.7f },
};

static float cf_log2f(float x) {
    if (x <= 1e-30f) return -100.0f;
    union { float f; uint32_t u; } v = { .f = x };
    int32_t e = (int32_t)((v.u >> 23) & 0xFFu) - 127;
    v.u = (v.u & 0x007FFFFFu) | 0x3F800000u;
    float m = v.f;
    float t = (m - 1.0f) / (m + 1.0f);
    float t2 = t * t;
    float ln = 2.0f * t * (1.0f + t2 * (1.0f / 3.0f + t2 * (0.2f + t2 * (1.0f / 7.0f + t2 * (1.0f / 9.0f)))));
    return (float)e + ln * 1.44269504f;
}

static float va_encode_log(uint32_t prof, float x) {
    if (x < 0.0f) x = 0.0f;
    if (prof == 2u) {
        float c = (x >= 0.01125f)
            ? 420.0f + cf_log2f((x + 0.01f) / 0.19f) * 0.30102999566f * 261.5f
            : x * (171.2102946929f - 95.0f) / 0.01125f + 95.0f;
        return cf_clamp01(c / 1023.0f);
    }
    if (prof == 3u) {
        float c = (x < 0.328f) ? 650.0f * cf_cbrtf(x + 0.0075f)
                               : 150.0f * cf_log2f(x) * 0.69314718056f + 619.0f;
        return cf_clamp01(c / 1023.0f);
    }
    if (prof == 4u) {
        float xp = x + 0.01f;
        return cf_clamp01(0.224282f * cf_log2f(xp * 155.975327f + 1.0f) * 0.30102999566f);
    }
    return cf_clamp01(x);
}

static float va_build_samples(const uint8_t *rgb17, uint32_t prof, va_sample_t *samps, uint32_t *ns_out) {
    uint32_t ns = 0u;
    float wtot = 0.0f;
    float lo = k_va_prof_range[prof][0], hi = k_va_prof_range[prof][1];
    float wn = (prof >= 2u && prof <= 4u) ? 2.5f : 2.0f;
    for (uint32_t i = 0u; i < 25u; i++) {
        float u = lo + (hi - lo) * (float)i / 24.0f;
        va_sample_t *s = &samps[ns++];
        s->in_rgb[0] = u; s->in_rgb[1] = u; s->in_rgb[2] = u;
        z52_cf_eval_rgb17(rgb17, u, u, u, &s->out_rgb[0], &s->out_rgb[1], &s->out_rgb[2]);
        s->ref_ok = cf_srgb_to_oklab(s->out_rgb[0], s->out_rgb[1], s->out_rgb[2]);
        s->w = wn;
        wtot += wn;
    }
    if (prof >= 2u && prof <= 4u) {
        const float (*mat)[3] = (prof == 2u) ? k_va_709_to_sg3c : ((prof == 3u) ? k_va_709_to_2020 : k_va_709_to_rwg);
        for (uint32_t c = 0u; c < 20u; c++) {
            const float *l = k_va_real_lin[c];
            float g[3];
            for (int r = 0; r < 3; r++) g[r] = mat[r][0] * l[0] + mat[r][1] * l[1] + mat[r][2] * l[2];
            for (uint32_t e = 0u; e < 5u; e++) {
                va_sample_t *s = &samps[ns++];
                for (int r = 0; r < 3; r++) s->in_rgb[r] = va_encode_log(prof, g[r] * k_va_exp_gain[e][0]);
                z52_cf_eval_rgb17(rgb17, s->in_rgb[0], s->in_rgb[1], s->in_rgb[2], &s->out_rgb[0], &s->out_rgb[1], &s->out_rgb[2]);
                s->ref_ok = cf_srgb_to_oklab(s->out_rgb[0], s->out_rgb[1], s->out_rgb[2]);
                s->w = l[3] * k_va_exp_gain[e][1];
                wtot += s->w;
            }
        }
    } else {
        for (uint32_t ir = 0u; ir < 5u; ir++)
            for (uint32_t ig = 0u; ig < 5u; ig++)
                for (uint32_t ib = 0u; ib < 5u; ib++) {
                    if (ir == ig && ig == ib) continue;
                    float r = lo + (hi - lo) * (float)ir * 0.25f;
                    float g = lo + (hi - lo) * (float)ig * 0.25f;
                    float b = lo + (hi - lo) * (float)ib * 0.25f;
                    va_sample_t *s = &samps[ns++];
                    s->in_rgb[0] = r; s->in_rgb[1] = g; s->in_rgb[2] = b;
                    z52_cf_eval_rgb17(rgb17, r, g, b, &s->out_rgb[0], &s->out_rgb[1], &s->out_rgb[2]);
                    s->ref_ok = cf_srgb_to_oklab(s->out_rgb[0], s->out_rgb[1], s->out_rgb[2]);
                    s->w = 1.0f;
                    wtot += 1.0f;
                }
    }
    *ns_out = ns;
    return wtot;
}

typedef struct {
    va_sample_t samps[150];
    float       a_list[150][3];
} va_fit_work_t;

_Static_assert(sizeof(va_fit_work_t) <= Z52_CUBE_FIT_WORK_SIZE,
               "va_fit_work_t exceeds 16 KiB fitting workspace");

static void va_fit(const uint8_t *rgb17, uint32_t table_crc32, z52_va_bundle_t *out_bundle, uint32_t hint) {
    va_fit_work_t *wk = (va_fit_work_t *)(uintptr_t)Z52_CUBE_FIT_WORK_VA;
    va_sample_t *samps = wk->samps;
    float (*a_list)[3] = wk->a_list;
    uint32_t ns = 0u;
    float wtot = 0.0f;

    float best_loss = 1e9f;
    uint32_t best_pid = 0u;
    float best_cra[33], best_M[3][3], best_crb[33];

    /* Explicit input encoding defines the sample domain; evaluate compatible
     * hardware decoders on that same sample set. */
    const uint32_t sprof = (hint <= Z52_INPUT_LOG3G10) ? hint : Z52_INPUT_NLOG;
    wtot = va_build_samples(rgb17, sprof, samps, &ns);
    static const uint8_t k_cand[6] = { 3u, 2u, 4u, 1u, 0u, 5u };
    for (uint32_t ci = 0u; ci < 6u; ci++) {
        uint32_t pid = k_cand[ci];
        if (pid != sprof) {
            if (sprof <= Z52_INPUT_SDR) {
                if (pid != Z52_INPUT_LINEAR) continue;
            } else if (pid != Z52_INPUT_SDR && pid != 5u) continue;
        }
        float cra[33], crb[33], M[3][3];
        for (uint32_t k = 0u; k < 33u; k++) {
            uint16_t v;
            switch (pid) {
            case 1u: v = z52_cf_srgb_eotf33[k]; break;
            case 2u: v = k_va_cra_slog3[k]; break;
            case 3u: v = k_va_cra_nlog[k]; break;
            case 4u: v = k_va_cra_log3g10[k]; break;
            case 5u: v = k_va_cra_exp2[k]; break;
            default: v = (uint16_t)((k * 8192u + 16u) / 32u); break;
            }
            cra[k] = (float)v * (1.0f / 8192.0f);
        }
        for (uint32_t i = 0u; i < ns; i++) {
            a_list[i][0] = va_eval_cra(cra, samps[i].in_rgb[0]);
            a_list[i][1] = va_eval_cra(cra, samps[i].in_rgb[1]);
            a_list[i][2] = va_eval_cra(cra, samps[i].in_rgb[2]);
        }
        for (int r = 0; r < 3; r++)
            for (int c = 0; c < 3; c++) M[r][c] = (r == c) ? 1.0f : 0.0f;

        /* Init Curve B from 25 neutrals */
        for (uint32_t k = 0u; k < 33u; k++) {
            float kn = va_knot(k);
            float val = (samps[24].out_rgb[0] + samps[24].out_rgb[1] + samps[24].out_rgb[2]) * (1.0f / 3.0f);
            if (kn <= a_list[0][0]) {
                val = (samps[0].out_rgb[0] + samps[0].out_rgb[1] + samps[0].out_rgb[2]) * (1.0f / 3.0f);
            } else {
                for (uint32_t j = 0u; j < 24u; j++) {
                    if (kn <= a_list[j + 1u][0]) {
                        float da = a_list[j + 1u][0] - a_list[j][0];
                        float t = (da > 1e-6f) ? ((kn - a_list[j][0]) / da) : 0.0f;
                        float y0 = (samps[j].out_rgb[0] + samps[j].out_rgb[1] + samps[j].out_rgb[2]) * (1.0f / 3.0f);
                        float y1 = (samps[j + 1u].out_rgb[0] + samps[j + 1u].out_rgb[1] + samps[j + 1u].out_rgb[2]) * (1.0f / 3.0f);
                        val = y0 + (y1 - y0) * t;
                        break;
                    }
                }
            }
            crb[k] = cf_clamp01(val);
            if (k > 0u && crb[k] < crb[k - 1u]) crb[k] = crb[k - 1u];
        }

        /* Alternating M + Curve B least squares (5 rounds) */
        for (int it = 0; it < 5; it++) {
            float AtA[3][3] = { {1e-4f, 0, 0}, {0, 1e-4f, 0}, {0, 0, 1e-4f} };
            float Atb[3][3] = { {0} };
            for (uint32_t i = 0u; i < ns; i++) {
                float w = samps[i].w;
                float yt[3] = {
                    va_inv_crb(crb, samps[i].out_rgb[0]),
                    va_inv_crb(crb, samps[i].out_rgb[1]),
                    va_inv_crb(crb, samps[i].out_rgb[2]),
                };
                for (int r = 0; r < 3; r++) {
                    for (int c = 0; c < 3; c++) AtA[r][c] += w * a_list[i][r] * a_list[i][c];
                    for (int ch = 0; ch < 3; ch++) Atb[ch][r] += w * a_list[i][r] * yt[ch];
                }
            }
            for (int ch = 0; ch < 3; ch++) (void)z52_cf_solve3x3(AtA, Atb[ch], M[ch]);

            float num[33] = {0}, den[33] = {0};
            for (uint32_t i = 0u; i < ns; i++) {
                float w = samps[i].w;
                for (int ch = 0; ch < 3; ch++) {
                    float v = cf_clamp01(M[ch][0]*a_list[i][0] + M[ch][1]*a_list[i][1] + M[ch][2]*a_list[i][2]);
                    uint32_t lo = 0u, hi = 32u;
                    while (hi - lo > 1u) {
                        uint32_t mid = (lo + hi) >> 1u;
                        if (v < va_knot(mid)) hi = mid; else lo = mid;
                    }
                    float dk = va_knot(hi) - va_knot(lo);
                    float t = (dk > 1e-6f) ? ((v - va_knot(lo)) / dk) : 0.0f;
                    num[lo] += w * (1.0f - t) * samps[i].out_rgb[ch];
                    den[lo] += w * (1.0f - t);
                    num[hi] += w * t * samps[i].out_rgb[ch];
                    den[hi] += w * t;
                }
            }
            for (uint32_t k = 0u; k < 33u; k++) {
                if (den[k] > 1e-6f) crb[k] = cf_clamp01(0.75f * (num[k] / den[k]) + 0.25f * crb[k]);
                if (k > 0u && crb[k] < crb[k - 1u]) crb[k] = crb[k - 1u];
            }
        }

        float loss = va_eval_ok_loss(samps, ns, wtot, a_list, M, crb);
        if (loss < best_loss) {
            best_loss = loss;
            best_pid = pid;
            for (uint32_t k = 0u; k < 33u; k++) { best_cra[k] = cra[k]; best_crb[k] = crb[k]; }
            for (int r = 0; r < 3; r++) for (int c = 0; c < 3; c++) best_M[r][c] = M[r][c];
        }
    }

    /* Joint OKLab polish on the fixed sample set: 2 rounds of (M -> Curve B -> Curve A) */
    for (uint32_t i = 0u; i < ns; i++) {
        a_list[i][0] = va_eval_cra(best_cra, samps[i].in_rgb[0]);
        a_list[i][1] = va_eval_cra(best_cra, samps[i].in_rgb[1]);
        a_list[i][2] = va_eval_cra(best_cra, samps[i].in_rgb[2]);
    }
    float cur = va_eval_ok_loss(samps, ns, wtot, a_list, best_M, best_crb);

    static const float k_m_steps[3] = { 0.04f, 0.015f, 0.005f };
    static const float k_c_steps[2] = { 0.020f, 0.008f };
    for (int outer = 0; outer < 2; outer++) {
        for (int si = 0; si < 3; si++) {
            float step = k_m_steps[si];
            for (int r = 0; r < 3; r++) {
                for (int c = 0; c < 3; c++) {
                    float orig = best_M[r][c];
                    for (int sg = -1; sg <= 1; sg += 2) {
                        best_M[r][c] = orig + (float)sg * step;
                        float cand = va_eval_ok_loss(samps, ns, wtot, a_list, best_M, best_crb);
                        if (cand < cur - 1e-5f) { cur = cand; orig = best_M[r][c]; }
                    }
                    best_M[r][c] = orig;
                }
            }
        }
        float cstep = k_c_steps[outer];
        for (uint32_t k = 0u; k < 33u; k++) {
            float lo_b = (k == 0u) ? 0.0f : best_crb[k - 1u];
            float hi_b = (k == 32u) ? 1.0f : best_crb[k + 1u];
            float orig = best_crb[k];
            for (int sg = -1; sg <= 1; sg += 2) {
                float nv = orig + (float)sg * cstep;
                if (nv < lo_b) nv = lo_b;
                if (nv > hi_b) nv = hi_b;
                if (cf_fabs(nv - orig) < 1e-5f) continue;
                best_crb[k] = nv;
                float cand = va_eval_ok_loss(samps, ns, wtot, a_list, best_M, best_crb);
                if (cand < cur - 1e-5f) { cur = cand; orig = nv; }
            }
            best_crb[k] = orig;
        }
        for (uint32_t k = 1u; k < 32u; k++) {
            float lo_a = best_cra[k - 1u], hi_a = best_cra[k + 1u];
            float orig = best_cra[k];
            for (int sg = -1; sg <= 1; sg += 2) {
                float nv = orig + (float)sg * cstep;
                if (nv < lo_a) nv = lo_a;
                if (nv > hi_a) nv = hi_a;
                if (cf_fabs(nv - orig) < 1e-5f) continue;
                best_cra[k] = nv;
                for (uint32_t i = 0u; i < ns; i++) {
                    a_list[i][0] = va_eval_cra(best_cra, samps[i].in_rgb[0]);
                    a_list[i][1] = va_eval_cra(best_cra, samps[i].in_rgb[1]);
                    a_list[i][2] = va_eval_cra(best_cra, samps[i].in_rgb[2]);
                }
                float cand = va_eval_ok_loss(samps, ns, wtot, a_list, best_M, best_crb);
                if (cand < cur - 1e-5f) { cur = cand; orig = nv; }
            }
            best_cra[k] = orig;
        }
        for (uint32_t i = 0u; i < ns; i++) {
            a_list[i][0] = va_eval_cra(best_cra, samps[i].in_rgb[0]);
            a_list[i][1] = va_eval_cra(best_cra, samps[i].in_rgb[1]);
            a_list[i][2] = va_eval_cra(best_cra, samps[i].in_rgb[2]);
        }
    }

    /* Pack 448 B z52_va_bundle_t (LCD + EVF OLED) */
    uint16_t cra_u13[33];
    for (uint32_t k = 0u; k < 33u; k++) {
        int32_t v = cf_iround(best_cra[k] * 8192.0f);
        cra_u13[k] = (uint16_t)((v < 0) ? 0 : ((v > 8192) ? 8192 : v));
    }
    cra_u13[0] = 0u; cra_u13[32] = 8192u;
    va_pack_curve128(out_bundle->cra, cra_u13, k_va_cra_x);

    float crb_lcd[33], crb_evf[33];
    va_pack_mat24_and_rescale(best_M, best_crb, out_bundle->mat_lcd, crb_lcd);
    uint16_t crb_u13[33];
    for (uint32_t k = 0u; k < 33u; k++) {
        int32_t v = cf_iround(cf_clamp01(crb_lcd[k]) * 8190.0f);
        crb_u13[k] = (uint16_t)((v < 0) ? 0 : ((v > 8190) ? 8190 : v));
    }
    va_pack_curve128(out_bundle->curb_lcd, crb_u13, k_va_crb_x);

    float M_evf[3][3];
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 3; j++)
            M_evf[i][j] = k_va_evf_mat[i][0]*best_M[0][j] + k_va_evf_mat[i][1]*best_M[1][j] + k_va_evf_mat[i][2]*best_M[2][j];
    va_pack_mat24_and_rescale(M_evf, best_crb, out_bundle->mat_evf, crb_evf);

    float evf_oetf[33];
    for (uint32_t k = 0u; k < 33u; k++) evf_oetf[k] = (float)k_va_crb_m0_evf_y[k] * (1.0f / 8190.0f);
    for (uint32_t k = 0u; k < 33u; k++) {
        float lin = cf_srgb_eotf(crb_evf[k]);
        float ey = va_eval_crb(evf_oetf, lin);
        int32_t v = cf_iround(cf_clamp01(ey) * 8190.0f);
        crb_u13[k] = (uint16_t)((v < 0) ? 0 : ((v > 8190) ? 8190 : v));
    }
    va_pack_curve128(out_bundle->curb_evf, crb_u13, k_va_crb_x);

    out_bundle->magic       = Z52_VA_SLOT_CACHE_MAGIC;
    out_bundle->crc32       = table_crc32;
    out_bundle->cra_profile = 0x100u | best_pid;
    out_bundle->rmse_q8     = (uint32_t)cf_iround(cur * 100.0f * 256.0f);
}


/* ============================================================================
 * Video Managed Library I/O: .ZVL (512 B = 64 B header + 448 B VA bundle)
 * ============================================================================ */

void z52_cube_fit_va_bundle_hint(const uint8_t *rgb17, uint32_t table_crc32, z52_va_bundle_t *out_bundle, uint32_t hint) {
    va_fit(rgb17, table_crc32, out_bundle, hint);
}

void z52_zvl_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_ui_strlcpy(out, "Z52\\LIB\\VIDEO\\S", cap);
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(out, num, cap);
    z52_ui_strlcat(out, ".ZVL", cap);
}



int32_t z52_zvl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    uint32_t                 input_curve,
    z52_zvl_header_t        *out_hdr,
    z52_va_bundle_t         *out_bundle) {
    if (!item || slot < 2u || slot > 16u || input_curve > Z52_INPUT_LOG3G10) return Z52_CUBE_ERR_ARG;

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) return Z52_CUBE_ERR_BUSY;

    uint8_t *rgb17 = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    char title[64];
    uint16_t cube_sz = 0u;
    int32_t rc = z52_cf_stream_parse_cube("IMPORT\\VIDEO", item, src_drive, rgb17, title, sizeof(title), &cube_sz);
    if (rc != Z52_CUBE_OK) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return rc;
    }

    uint32_t tcrc = z52_cf_crc32(rgb17, Z52_CUBE_RGB17_BYTES);
    uint8_t file_buf[Z52_ZVL_FILE_SIZE];
    for (uint32_t i = 0u; i < Z52_ZVL_FILE_SIZE; i++) file_buf[i] = 0u;
    z52_zvl_header_t *hdr = (z52_zvl_header_t *)file_buf;
    z52_va_bundle_t  *bnd = (z52_va_bundle_t *)(file_buf + Z52_ZVL_HDR_SIZE);

    z52_cube_fit_va_bundle_hint(rgb17, tcrc, bnd, input_curve);
    hdr->magic     = Z52_ZVL_MAGIC;
    hdr->version   = Z52_ZVL_VERSION;
    hdr->cube_size = cube_sz;
    hdr->va_crc32  = z52_cf_crc32((const uint8_t *)bnd, sizeof(z52_va_bundle_t));
    z52_cf_choose_name(title, item->name, hdr->name, sizeof(hdr->name), hdr->short_name, sizeof(hdr->short_name));

    char dst_path[48];
    z52_zvl_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\VIDEO", src_drive);
    int32_t wrc = z52_fs_replace_file(dst_path, file_buf, Z52_ZVL_FILE_SIZE, src_drive);

    if (wrc == Z52_FS_OK) {
        if (out_hdr) z52_cf_copy_bytes(out_hdr, hdr, sizeof(*hdr));
        if (out_bundle) z52_cf_copy_bytes(out_bundle, bnd, sizeof(*bnd));
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return (wrc == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}

int32_t z52_zvl_load_slot(uint32_t slot, z52_zvl_header_t *out_hdr, z52_va_bundle_t *out_bundle) {
    if (slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zvl_slot_path(slot, path, sizeof(path));
    uint8_t buf[Z52_ZVL_FILE_SIZE];
    uint32_t rd = 0u;
    int32_t rc = z52_fs_read_file(path, buf, Z52_ZVL_FILE_SIZE, &rd, NULL);
    if (rc != Z52_FS_OK || rd != Z52_ZVL_FILE_SIZE) return Z52_CUBE_ERR_OPEN;
    const z52_zvl_header_t *h = (const z52_zvl_header_t *)buf;
    const z52_va_bundle_t  *b = (const z52_va_bundle_t *)(buf + Z52_ZVL_HDR_SIZE);
    if (h->magic != Z52_ZVL_MAGIC || h->version != Z52_ZVL_VERSION || b->magic != Z52_VA_SLOT_CACHE_MAGIC) {
        return Z52_CUBE_ERR_FORMAT;
    }
    if (z52_cf_crc32((const uint8_t *)b, sizeof(z52_va_bundle_t)) != h->va_crc32) return Z52_CUBE_ERR_CRC;
    if (out_hdr) {
        z52_cf_copy_bytes(out_hdr, h, sizeof(*h));
        out_hdr->name[Z52_CUBE_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_CUBE_SHORT_MAX - 1u] = '\0';
    }
    if (out_bundle) z52_cf_copy_bytes(out_bundle, b, sizeof(*b));
    return Z52_CUBE_OK;
}

int32_t z52_zvl_delete_slot(uint32_t slot) {
    if (slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zvl_slot_path(slot, path, sizeof(path));
    return (z52_fs_unlink(path, 0) == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}
