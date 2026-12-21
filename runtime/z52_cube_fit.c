#include "z52_cube_fit.h"
#include "z52_ui_kit.h"
#include "z52_lut_io.h"

/* ============================================================================
 * 1. Pure-RO Zero-libm Float Math (OKLab, sRGB, sqrt, cbrt, atan2, CRC32)
 * ============================================================================ */

static inline float cf_clamp01(float x) {
    return (x < 0.0f) ? 0.0f : ((x > 1.0f) ? 1.0f : x);
}

static inline float cf_fabs(float x) {
    return (x < 0.0f) ? -x : x;
}

static inline int32_t cf_iround(float x) {
    return (x >= 0.0f) ? (int32_t)(x + 0.5f) : (int32_t)(x - 0.5f);
}

static inline float cf_sqrtf(float x) {
    if (x <= 0.0f) return 0.0f;
#if defined(__aarch64__)
    float res;
    __asm__("fsqrt %s0, %s1" : "=w"(res) : "w"(x));
    return res;
#else
    /* Portable Newton-Raphson fallback for host builds */
    union { float f; uint32_t u; } v = { .f = x };
    v.u = (v.u >> 1u) + 0x1FC00000u;
    float y = v.f;
    y = 0.5f * (y + x / y);
    y = 0.5f * (y + x / y);
    y = 0.5f * (y + x / y);
    return y;
#endif
}

/* Fast IEEE-754 cbrt(x) for x >= 0: ~1e-6 accuracy in 2 Newton iterations, zero libm */
static inline float cf_cbrtf(float x) {
    if (x <= 1e-12f) return 0.0f;
    union { float f; uint32_t u; } v = { .f = x };
    v.u = v.u / 3u + 0x2A517D3Cu;
    float y = v.f;
    y = (2.0f * y + x / (y * y)) * (1.0f / 3.0f);
    y = (2.0f * y + x / (y * y)) * (1.0f / 3.0f);
    y = (2.0f * y + x / (y * y)) * (1.0f / 3.0f);
    return y;
}

/* Fast atan2f(y, x) returning [-pi, pi], max error < 0.0005 rad, zero libm */
static float cf_atan2f(float y, float x) {
    const float k_pi   = 3.14159265f;
    const float k_pi2  = 1.57079633f;
    float ax = cf_fabs(x);
    float ay = cf_fabs(y);
    if (ax < 1e-9f && ay < 1e-9f) return 0.0f;
    float a = (ax > ay) ? (ay / ax) : (ax / ay);
    float s = a * a;
    float r = ((-0.0464964749f * s + 0.15931422f) * s - 0.327622764f) * s * a + a;
    if (ay > ax) r = k_pi2 - r;
    if (x < 0.0f) r = k_pi - r;
    if (y < 0.0f) r = -r;
    return r;
}

/* Stock 33-node sRGB EOTF table (0..8192) from EXPEED 7 DISP Curve A */
static const uint16_t k_srgb_eotf33[33] = {
    0, 20, 42, 74, 118, 172, 240, 322, 416, 526, 652, 792, 950, 1124, 1316, 1526,
    1754, 2000, 2266, 2550, 2854, 3180, 3526, 3892, 4280, 4690, 5122, 5576, 6052, 6552, 7076, 7622, 8192,
};

/* Fast piecewise-linear sRGB EOTF using k_srgb_eotf33 (zero powf, <0.0003 error) */
static inline float cf_srgb_eotf(float v) {
    v = cf_clamp01(v);
    float p = v * 32.0f;
    uint32_t i = (uint32_t)p;
    if (i >= 32u) return 1.0f;
    float f = p - (float)i;
    return ((float)k_srgb_eotf33[i] + ((float)k_srgb_eotf33[i + 1u] - (float)k_srgb_eotf33[i]) * f) * (1.0f / 8192.0f);
}

/* Fast sRGB OETF via binary search on k_srgb_eotf33 (exact inverse of cf_srgb_eotf!) */
static inline float cf_srgb_oetf(float lin) {
    lin = cf_clamp01(lin);
    float y = lin * 8192.0f;
    uint32_t lo = 0u, hi = 32u;
    while (hi - lo > 1u) {
        uint32_t mid = (lo + hi) >> 1u;
        if (y < (float)k_srgb_eotf33[mid]) hi = mid;
        else lo = mid;
    }
    float y0 = (float)k_srgb_eotf33[lo];
    float dy = (float)k_srgb_eotf33[hi] - y0;
    float t = (dy > 1e-5f) ? ((y - y0) / dy) : 0.0f;
    return ((float)lo + t) * (1.0f / 32.0f);
}

typedef struct cf_oklab {
    float L, a, b;
} cf_oklab_t;

static inline cf_oklab_t cf_srgb_to_oklab(float r, float g, float b) {
    float lr = cf_srgb_eotf(r);
    float lg = cf_srgb_eotf(g);
    float lb = cf_srgb_eotf(b);
    float l = 0.41222147f * lr + 0.53633254f * lg + 0.05144599f * lb;
    float m = 0.21190350f * lr + 0.68069955f * lg + 0.10739696f * lb;
    float s = 0.08830246f * lr + 0.28171884f * lg + 0.62997870f * lb;
    float l_ = cf_cbrtf(l);
    float m_ = cf_cbrtf(m);
    float s_ = cf_cbrtf(s);
    cf_oklab_t o;
    o.L = 0.21045426f * l_ + 0.79361779f * m_ - 0.00407205f * s_;
    o.a = 1.97799850f * l_ - 2.42859221f * m_ + 0.45059371f * s_;
    o.b = 0.02590404f * l_ + 0.78277177f * m_ - 0.80867577f * s_;
    return o;
}

static inline float cf_oklab_dist(cf_oklab_t x, cf_oklab_t y) {
    float dL = x.L - y.L;
    float da = x.a - y.a;
    float db = x.b - y.b;
    return cf_sqrtf(dL * dL + da * da + db * db);
}

static inline void cf_rgb_to_ycbcr(float r, float g, float b, float *y, float *cb, float *cr) {
    *y  = (0.299f * r + 0.587f * g + 0.114f * b) * 255.0f;
    *cb = 128.0f + (-0.168736f * r - 0.331264f * g + 0.5f * b) * 255.0f;
    *cr = 128.0f + (0.5f * r - 0.418688f * g - 0.081312f * b) * 255.0f;
}

static inline void cf_ycbcr_to_rgb(float y, float cb, float cr, float *r, float *g, float *b) {
    float u = cb - 128.0f;
    float v = cr - 128.0f;
    *r = cf_clamp01((y + 1.402f * v) * (1.0f / 255.0f));
    *g = cf_clamp01((y - 0.344136f * u - 0.714136f * v) * (1.0f / 255.0f));
    *b = cf_clamp01((y + 1.772f * u) * (1.0f / 255.0f));
}

static void cf_copy_bytes(void *dst, const void *src, uint32_t len) {
    volatile uint8_t *d = (volatile uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t i = 0u; i < len; i++) d[i] = s[i];
}

static uint32_t cf_crc32(const uint8_t *data, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)data[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = (uint32_t)(-(int32_t)(crc & 1u));
            crc = (crc >> 1u) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

static int cf_solve3x3(const float A[3][3], const float b[3], float out[3]) {
    float M[3][4];
    for (int i = 0; i < 3; i++) {
        for (int j = 0; j < 3; j++) M[i][j] = A[i][j];
        M[i][3] = b[i];
    }
    for (int i = 0; i < 3; i++) {
        int piv = i;
        float best = cf_fabs(M[i][i]);
        for (int r = i + 1; r < 3; r++) {
            float v = cf_fabs(M[r][i]);
            if (v > best) { best = v; piv = r; }
        }
        if (best < 1e-10f) return 0;
        if (piv != i) {
            for (int j = i; j < 4; j++) {
                float t = M[i][j]; M[i][j] = M[piv][j]; M[piv][j] = t;
            }
        }
        float inv = 1.0f / M[i][i];
        for (int j = i; j < 4; j++) M[i][j] *= inv;
        for (int k = 0; k < 3; k++) {
            if (k == i) continue;
            float f = M[k][i];
            for (int j = i; j < 4; j++) M[k][j] -= f * M[i][j];
        }
    }
    out[0] = M[0][3]; out[1] = M[1][3]; out[2] = M[2][3];
    return 1;
}

/* Trilinear evaluation on 17x17x17 uint8 RGB table (indexed [((ir*17+ig)*17+ib)*3]) */
static void cf_eval_rgb17(const uint8_t *rgb17, float r, float g, float b, float *or_, float *og, float *ob) {
    float fr = cf_clamp01(r) * 16.0f;
    float fg = cf_clamp01(g) * 16.0f;
    float fb = cf_clamp01(b) * 16.0f;
    uint32_t r0 = (uint32_t)fr; if (r0 > 15u) r0 = 15u;
    uint32_t g0 = (uint32_t)fg; if (g0 > 15u) g0 = 15u;
    uint32_t b0 = (uint32_t)fb; if (b0 > 15u) b0 = 15u;
    float dr = fr - (float)r0;
    float dg = fg - (float)g0;
    float db = fb - (float)b0;
    float r1w = dr, r0w = 1.0f - dr;
    float g1w = dg, g0w = 1.0f - dg;
    float b1w = db, b0w = 1.0f - db;

    const uint8_t *c000 = rgb17 + (((r0 * 17u + g0) * 17u + b0) * 3u);
    const uint8_t *c001 = c000 + 3u;
    const uint8_t *c010 = c000 + 17u * 3u;
    const uint8_t *c011 = c010 + 3u;
    const uint8_t *c100 = c000 + 289u * 3u;
    const uint8_t *c101 = c100 + 3u;
    const uint8_t *c110 = c100 + 17u * 3u;
    const uint8_t *c111 = c110 + 3u;

    float w000 = r0w * g0w * b0w, w001 = r0w * g0w * b1w;
    float w010 = r0w * g1w * b0w, w011 = r0w * g1w * b1w;
    float w100 = r1w * g0w * b0w, w101 = r1w * g0w * b1w;
    float w110 = r1w * g1w * b0w, w111 = r1w * g1w * b1w;

    float s = 1.0f / 255.0f;
    *or_ = (w000*c000[0] + w001*c001[0] + w010*c010[0] + w011*c011[0] +
            w100*c100[0] + w101*c101[0] + w110*c110[0] + w111*c111[0]) * s;
    *og  = (w000*c000[1] + w001*c001[1] + w010*c010[1] + w011*c011[1] +
            w100*c100[1] + w101*c101[1] + w110*c110[1] + w111*c111[1]) * s;
    *ob  = (w000*c000[2] + w001*c001[2] + w010*c010[2] + w011*c011[2] +
            w100*c100[2] + w101*c101[2] + w110*c110[2] + w111*c111[2]) * s;
}

/* ============================================================================
 * 2. Streaming Adobe .cube Parser (4 KB chunks -> 17^3 uint8 RGB + TITLE)
 * ============================================================================ */

static int cf_parse_f32(const char *s, const char **end_out, float *val_out) {
    while (*s == ' ' || *s == '\t') s++;
    int neg = 0;
    if (*s == '-') { neg = 1; s++; }
    else if (*s == '+') { s++; }
    if ((*s < '0' || *s > '9') && *s != '.') return 0;

    uint32_t ipart = 0u;
    while (*s >= '0' && *s <= '9') {
        if (ipart < 10000000u) ipart = ipart * 10u + (uint32_t)(*s - '0');
        s++;
    }
    float val = (float)ipart;
    if (*s == '.') {
        s++;
        float scale = 0.1f;
        while (*s >= '0' && *s <= '9') {
            val += (float)(*s - '0') * scale;
            scale *= 0.1f;
            s++;
        }
    }
    if (*s == 'e' || *s == 'E') {
        s++;
        int eneg = 0;
        if (*s == '-') { eneg = 1; s++; }
        else if (*s == '+') { s++; }
        int expv = 0;
        while (*s >= '0' && *s <= '9') {
            if (expv < 30) expv = expv * 10 + (*s - '0');
            s++;
        }
        float mul = 1.0f;
        for (int k = 0; k < expv; k++) mul *= 10.0f;
        val = eneg ? (val / mul) : (val * mul);
    }
    *val_out = neg ? -val : val;
    if (end_out) *end_out = s;
    return 1;
}

static int cf_starts_with_nocase(const char *s, const char *pfx) {
    while (*pfx) {
        char a = *s++;
        char b = *pfx++;
        if (a >= 'a' && a <= 'z') a = (char)(a - ('a' - 'A'));
        if (b >= 'a' && b <= 'z') b = (char)(b - ('a' - 'A'));
        if (a != b) return 0;
    }
    return 1;
}

typedef struct cf_cube_parser {
    uint32_t size;
    uint32_t total;
    uint32_t seen;
    uint8_t  idx_map[66];  /* maps 0..size-1 -> 0..16, or 0xFF if skipped */
    uint8_t *dst_rgb17;
    char    *out_title;
    uint32_t title_cap;
    char     line[128];
    uint32_t line_len;
} cf_cube_parser_t;

static void cf_parser_setup_map(cf_cube_parser_t *p, uint32_t n) {
    p->size = n;
    p->total = n * n * n;
    for (uint32_t i = 0u; i < 66u; i++) p->idx_map[i] = 0xFFu;
    if (n < 17u) {
        for (uint32_t i = 0; i < n; ++i) p->idx_map[i] = (uint8_t)i;
        return;
    }
    for (uint32_t k = 0u; k < 17u; k++) {
        uint32_t idx = (k * (n - 1u) + 8u) / 16u;
        if (idx < n) p->idx_map[idx] = (uint8_t)k;
    }
}

static void cf_parser_process_line(cf_cube_parser_t *p) {
    p->line[p->line_len] = '\0';
    const char *s = p->line;
    while (*s == ' ' || *s == '\t') s++;
    if (*s == '\0' || *s == '#') return;

    if (cf_starts_with_nocase(s, "TITLE")) {
        s += 5;
        while (*s == ' ' || *s == '\t') s++;
        if (p->out_title && p->title_cap > 0u && *s != '\0') {
            z52_ui_strlcpy(p->out_title, s, p->title_cap);
        }
        return;
    }
    if (cf_starts_with_nocase(s, "LUT_3D_SIZE")) {
        s += 11;
        while (*s == ' ' || *s == '\t') s++;
        uint32_t n = 0u;
        while (*s >= '0' && *s <= '9') { n = n * 10u + (uint32_t)(*s - '0'); s++; }
        if (n >= 2u && n <= 65u) {
            cf_parser_setup_map(p, n);
        }
        return;
    }
    if (p->size == 0u || p->seen >= p->total) return;

    /* Data triple: R G B (R fastest in Adobe .cube spec!) */
    if ((*s >= '0' && *s <= '9') || *s == '-' || *s == '+' || *s == '.') {
        uint32_t n = p->size;
        uint32_t idx = p->seen++;
        uint32_t ir = idx % n;
        uint32_t tmp = idx / n;
        uint32_t ig = tmp % n;
        uint32_t ib = tmp / n;
        uint8_t kr = p->idx_map[ir];
        uint8_t kg = p->idx_map[ig];
        uint8_t kb = p->idx_map[ib];
        if (kr == 0xFFu || kg == 0xFFu || kb == 0xFFu) return;

        float r = 0.0f, g = 0.0f, b = 0.0f;
        const char *q = s;
        if (!cf_parse_f32(q, &q, &r) || !cf_parse_f32(q, &q, &g) || !cf_parse_f32(q, &q, &b)) {
            return;
        }
        uint8_t *dst = p->dst_rgb17 + (((uint32_t)kr * 17u + (uint32_t)kg) * 17u + (uint32_t)kb) * 3u;
        dst[0] = (uint8_t)cf_iround(cf_clamp01(r) * 255.0f);
        dst[1] = (uint8_t)cf_iround(cf_clamp01(g) * 255.0f);
        dst[2] = (uint8_t)cf_iround(cf_clamp01(b) * 255.0f);
    }
}

static void cf_parser_feed(cf_cube_parser_t *p, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        char c = (char)buf[i];
        if (c == '\n' || c == '\r') {
            if (p->line_len > 0u) {
                cf_parser_process_line(p);
                p->line_len = 0u;
            }
        } else if (p->line_len + 1u < sizeof(p->line)) {
            p->line[p->line_len++] = c;
        }
    }
}

/* Small grids occupy the low corner of the 17^3 scratch table. Expand
 * backwards so every interpolation reads only still-intact source nodes. */
static int32_t cf_parser_finish(cf_cube_parser_t *p, uint16_t *out_size) {
    if (p->line_len) cf_parser_process_line(p);
    if (p->size < 2u || p->seen != p->total) return Z52_CUBE_ERR_FORMAT;
    if (p->size < 17u) {
        float scale = (float)(p->size - 1u) / 256.0f;
        for (uint32_t i = 17u * 17u * 17u; i-- > 0u;) {
            float rgb[3];
            cf_eval_rgb17(p->dst_rgb17, (i / 289u) * scale, (i / 17u % 17u) * scale,
                          (i % 17u) * scale, &rgb[0], &rgb[1], &rgb[2]);
            for (uint32_t c = 0; c < 3; ++c)
                p->dst_rgb17[3u*i+c] = (uint8_t)cf_iround(rgb[c] * 255.0f);
        }
    }
    if (out_size) *out_size = (uint16_t)p->size;
    return Z52_CUBE_OK;
}

/* Stream .cube from SD (or QEMU QSD2 VFS) into dst_rgb17 (14,739 B). */
static int32_t cf_stream_parse_cube(
    const char *rel_dir,
    const z52_fs_dir_item_t *item,
    char        src_drive,
    uint8_t    *dst_rgb17,
    char       *out_title,
    uint32_t    title_cap,
    uint16_t   *out_size) {
    if (!rel_dir || !item || !dst_rgb17) return Z52_CUBE_ERR_ARG;
    if (out_title && title_cap > 0u) out_title[0] = '\0';

    /* Identity fallback init */
    for (uint32_t r = 0u; r < 17u; r++) {
        for (uint32_t g = 0u; g < 17u; g++) {
            for (uint32_t b = 0u; b < 17u; b++) {
                uint8_t *d = dst_rgb17 + (((r * 17u + g) * 17u + b) * 3u);
                d[0] = (uint8_t)((r * 255u + 8u) / 16u);
                d[1] = (uint8_t)((g * 255u + 8u) / 16u);
                d[2] = (uint8_t)((b * 255u + 8u) / 16u);
            }
        }
    }

    cf_cube_parser_t p;
    for (uint32_t i = 0u; i < sizeof(p); i++) ((uint8_t *)&p)[i] = 0u;
    p.dst_rgb17 = dst_rgb17;
    p.out_title = out_title;
    p.title_cap = title_cap;

    char rel[112];
    z52_ui_strlcpy(rel, rel_dir, sizeof(rel));
    z52_ui_strlcat(rel, "\\", sizeof(rel));
    z52_ui_strlcat(rel, item->name, sizeof(rel));

    /* Check QEMU QSD2 VFS first */
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs->magic == Z52_QEMU_VFS_MAGIC && src_drive == 'Q') {
        uint32_t cnt = vfs->count;
        if (cnt > Z52_QEMU_VFS_MAX_FILES) cnt = Z52_QEMU_VFS_MAX_FILES;
        for (uint32_t i = 0u; i < cnt; i++) {
            volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
            if ((e->flags & Z52_QEMU_VFS_FLAG_VALID) == 0u) continue;
            /* Compare case-insensitively */
            uint32_t eq = 1u;
            for (uint32_t k = 0u; k < Z52_QEMU_VFS_PATH_MAX; k++) {
                char a = rel[k], b = e->rel_path[k];
                if (a == '/') a = '\\';
                if (b == '/') b = '\\';
                if (a >= 'a' && a <= 'z') a = (char)(a - 32);
                if (b >= 'a' && b <= 'z') b = (char)(b - 32);
                if (a != b) { eq = 0u; break; }
                if (a == '\0') break;
            }
            if (eq && e->payload_va != 0ULL && e->payload_size > 0u) {
                cf_parser_feed(&p, (const uint8_t *)(uintptr_t)e->payload_va, e->payload_size);
                return cf_parser_finish(&p, out_size);
            }
        }
        return Z52_CUBE_ERR_OPEN;
    }

    /* Real SD card: stream in 1,024-byte stack buffer (DMA cache-aligned) */
    char full[120];
    char drv = (src_drive == 'B') ? 'B' : 'A';
    full[0] = drv; full[1] = ':'; full[2] = '\\'; full[3] = '\0';
    z52_ui_strlcat(full, rel, sizeof(full));

    int32_t fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
    if (fd < 0 && item->short_name[0] != '\0') {
        full[0] = drv; full[1] = ':'; full[2] = '\\'; full[3] = '\0';
        z52_ui_strlcat(full, rel_dir, sizeof(full));
        z52_ui_strlcat(full, "\\", sizeof(full));
        z52_ui_strlcat(full, item->short_name, sizeof(full));
        fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
    }
    if (fd < 0) return Z52_CUBE_ERR_OPEN;

    __attribute__((aligned(64))) uint8_t chunk[1024];
    for (;;) {
        uint32_t got = 0u;
        z52_fs_dcache_clean(chunk, sizeof(chunk));
        int32_t rrc = fw_fs_read(fd, chunk, sizeof(chunk), &got);
        if (rrc != 0 || got == 0u) break;
        z52_fs_dcache_inv(chunk, got);
        cf_parser_feed(&p, chunk, got);
        if (p.size >= 2u && p.seen >= p.total) break;
    }
    (void)fw_fs_close(fd);
    return cf_parser_finish(&p, out_size);
}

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
        cf_eval_rgb17(rgb17, u, u, u, &s->out_rgb[0], &s->out_rgb[1], &s->out_rgb[2]);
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
                cf_eval_rgb17(rgb17, s->in_rgb[0], s->in_rgb[1], s->in_rgb[2], &s->out_rgb[0], &s->out_rgb[1], &s->out_rgb[2]);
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
                    cf_eval_rgb17(rgb17, r, g, b, &s->out_rgb[0], &s->out_rgb[1], &s->out_rgb[2]);
                    s->ref_ok = cf_srgb_to_oklab(s->out_rgb[0], s->out_rgb[1], s->out_rgb[2]);
                    s->w = 1.0f;
                    wtot += 1.0f;
                }
    }
    *ns_out = ns;
    return wtot;
}

static void va_fit(const uint8_t *rgb17, uint32_t table_crc32, z52_va_bundle_t *out_bundle, uint32_t hint) {
    va_sample_t samps[150];
    uint32_t ns = 0u;
    float wtot = 0.0f;

    float best_loss = 1e9f;
    uint32_t best_pid = 0u;
    float best_cra[33], best_M[3][3], best_crb[33];
    float a_list[150][3];

    /* Input encoding defines the sample domain. As in the host fitter,
     * allow alternative hardware decoders on that same sample set. */
    const int manual = hint <= Z52_INPUT_LOG3G10;
    const uint32_t sprof = manual ? hint : Z52_INPUT_NLOG;
    static const uint8_t k_cand[6] = { 3u, 2u, 4u, 1u, 0u, 5u };
    for (uint32_t ci = 0u; ci < 6u; ci++) {
        uint32_t pid = k_cand[ci];
        if (manual && pid != hint) {
            if (hint <= Z52_INPUT_SDR) {
                if (pid != Z52_INPUT_LINEAR) continue;
            } else if (pid != Z52_INPUT_SDR && pid != 5u) continue;
        }
        wtot = va_build_samples(rgb17, sprof, samps, &ns);
        float cra[33], crb[33], M[3][3];
        for (uint32_t k = 0u; k < 33u; k++) {
            uint16_t v;
            switch (pid) {
            case 1u: v = k_srgb_eotf33[k]; break;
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
            for (int ch = 0; ch < 3; ch++) (void)cf_solve3x3(AtA, Atb[ch], M[ch]);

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
        /* Prefer Log decode curves (better 13-bit shadow precision) unless a non-Log curve is clearly better. */
        float score = (manual || ci < 3u) ? loss : loss * 1.25f;
        if (score < best_loss) {
            best_loss = score;
            best_pid = pid;
            for (uint32_t k = 0u; k < 33u; k++) { best_cra[k] = cra[k]; best_crb[k] = crb[k]; }
            for (int r = 0; r < 3; r++) for (int c = 0; c < 3; c++) best_M[r][c] = M[r][c];
        }
    }

    /* Rebuild the winner's sample set, then joint OKLab polish: 2 rounds of (M -> Curve B -> Curve A) */
    wtot = va_build_samples(rgb17, sprof, samps, &ns);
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
 * 4. Photo LUT: OKLab MIPU 2A Fitter (4 Strengths x 800 B z52_mipu_grade_t)
 *    Implements simulation-verified `oklab_compact` (within 0.01 dE00 of PC!)
 * ============================================================================ */

static const float k_skin_anchors[8][3] = {
    { 0.451f, 0.322f, 0.267f }, { 0.761f, 0.588f, 0.510f },
    { 0.839f, 0.659f, 0.525f }, { 0.910f, 0.776f, 0.698f },
    { 0.655f, 0.467f, 0.369f }, { 0.569f, 0.396f, 0.329f },
    { 0.820f, 0.686f, 0.592f }, { 0.365f, 0.251f, 0.204f },
};

/* Precomputed 32 boundary rays (cos(i*pi/16), sin(i*pi/16)) and sin(pi/16) */
static const float k_ray_cos[32] = {
     1.000000f,  0.980785f,  0.923880f,  0.831470f,  0.707107f,  0.555570f,  0.382683f,  0.195090f,
     0.000000f, -0.195090f, -0.382683f, -0.555570f, -0.707107f, -0.831470f, -0.923880f, -0.980785f,
    -1.000000f, -0.980785f, -0.923880f, -0.831470f, -0.707107f, -0.555570f, -0.382683f, -0.195090f,
     0.000000f,  0.195090f,  0.382683f,  0.555570f,  0.707107f,  0.831470f,  0.923880f,  0.980785f,
};
static const float k_ray_sin[32] = {
     0.000000f,  0.195090f,  0.382683f,  0.555570f,  0.707107f,  0.831470f,  0.923880f,  0.980785f,
     1.000000f,  0.980785f,  0.923880f,  0.831470f,  0.707107f,  0.555570f,  0.382683f,  0.195090f,
     0.000000f, -0.195090f, -0.382683f, -0.555570f, -0.707107f, -0.831470f, -0.923880f, -0.980785f,
    -1.000000f, -0.980785f, -0.923880f, -0.831470f, -0.707107f, -0.555570f, -0.382683f, -0.195090f,
};
#define CF_RAY_DET 0.19509032f

static inline float mipu_eval_rgb65(const uint16_t tbl[65], float x) {
    float pos = cf_clamp01(x) * 64.0f;
    uint32_t i = (uint32_t)pos;
    if (i >= 64u) return (float)tbl[64] * (1.0f / 4095.0f);
    float f = pos - (float)i;
    return ((float)tbl[i] + ((float)tbl[i + 1u] - (float)tbl[i]) * f) * (1.0f / 4095.0f);
}

static float mipu_inv_rgb65(const uint16_t tbl[65], float y) {
    float target = cf_clamp01(y) * 4095.0f;
    if (target <= (float)tbl[0]) return 0.0f;
    if (target >= (float)tbl[64]) return 1.0f;
    for (uint32_t i = 0u; i < 64u; i++) {
        if (target <= (float)tbl[i + 1u] || i == 63u) {
            float dy = (float)tbl[i + 1u] - (float)tbl[i];
            float t = (dy > 0.5f) ? cf_clamp01((target - (float)tbl[i]) / dy) : 0.0f;
            return ((float)i + t) * (1.0f / 64.0f);
        }
    }
    return 1.0f;
}

static void mipu_forward_rgb(
    float r, float g, float b,
    const int16_t cmat[9], const uint16_t rgb65[3][65], const int16_t cpxs[6][32],
    float *or_, float *og, float *ob) {
    float lr = cf_srgb_eotf(r), lg = cf_srgb_eotf(g), lb = cf_srgb_eotf(b);
    float mr = cf_clamp01(((float)cmat[0]*lr + (float)cmat[1]*lg + (float)cmat[2]*lb) * (1.0f / 1024.0f));
    float mg = cf_clamp01(((float)cmat[3]*lr + (float)cmat[4]*lg + (float)cmat[5]*lb) * (1.0f / 1024.0f));
    float mb = cf_clamp01(((float)cmat[6]*lr + (float)cmat[7]*lg + (float)cmat[8]*lb) * (1.0f / 1024.0f));
    float gr = mipu_eval_rgb65(rgb65[0], cf_srgb_oetf(mr));
    float gg = mipu_eval_rgb65(rgb65[1], cf_srgb_oetf(mg));
    float gb = mipu_eval_rgb65(rgb65[2], cf_srgb_oetf(mb));
    float y, cb, cr;
    cf_rgb_to_ycbcr(gr, gg, gb, &y, &cb, &cr);
    float u = cb - 128.0f, v = cr - 128.0f;
    float ang = cf_atan2f(v, u);
    if (ang < 0.0f) ang += 6.2831853f;
    uint32_t sec = ((uint32_t)(ang * (16.0f / 3.14159265f))) & 31u;
    float nu = ((float)cpxs[0][sec] * u + (float)cpxs[1][sec] * v) * (1.0f / 256.0f);
    float nv = ((float)cpxs[2][sec] * u + (float)cpxs[3][sec] * v) * (1.0f / 256.0f);
    float dy = ((float)cpxs[4][sec] * u + (float)cpxs[5][sec] * v) * (1.0f / 256.0f);
    cf_ycbcr_to_rgb(y + dy, 128.0f + nu, 128.0f + nv, or_, og, ob);
}

typedef struct mipu_sample {
    float r, g, b, w;
    float yt, ut, vt;
} mipu_sample_t;

typedef struct mipu_eval_pt {
    float r, g, b, w;
    cf_oklab_t ref_ok;
} mipu_eval_pt_t;

static void mipu_fit_continuous_cpxs(
    const int16_t cm[9], const uint16_t curves[3][65],
    const mipu_sample_t *samps, uint32_t ns,
    int16_t out_cpxs[6][32]) {
    float diag[32], edge[32], rhs[3][32];
    for (uint32_t i = 0u; i < 32u; i++) {
        diag[i] = 80.0f; edge[i] = 0.0f;
        rhs[0][i] = 0.0f; rhs[1][i] = 0.0f; rhs[2][i] = 0.0f;
    }
    for (uint32_t k = 0u; k < ns; k++) {
        const mipu_sample_t *s = &samps[k];
        float lr = cf_srgb_eotf(s->r), lg = cf_srgb_eotf(s->g), lb = cf_srgb_eotf(s->b);
        float mr = cf_clamp01(((float)cm[0]*lr + (float)cm[1]*lg + (float)cm[2]*lb) * (1.0f / 1024.0f));
        float mg = cf_clamp01(((float)cm[3]*lr + (float)cm[4]*lg + (float)cm[5]*lb) * (1.0f / 1024.0f));
        float mb = cf_clamp01(((float)cm[6]*lr + (float)cm[7]*lg + (float)cm[8]*lb) * (1.0f / 1024.0f));
        float gr = mipu_eval_rgb65(curves[0], cf_srgb_oetf(mr));
        float gg = mipu_eval_rgb65(curves[1], cf_srgb_oetf(mg));
        float gb = mipu_eval_rgb65(curves[2], cf_srgb_oetf(mb));
        float y, cb, cr;
        cf_rgb_to_ycbcr(gr, gg, gb, &y, &cb, &cr);
        float u = cb - 128.0f, v = cr - 128.0f;
        float ang = cf_atan2f(v, u);
        if (ang < 0.0f) ang += 6.2831853f;
        uint32_t i = ((uint32_t)(ang * (16.0f / 3.14159265f))) & 31u;
        uint32_t j = (i + 1u) & 31u;
        float x = k_ray_cos[i], z = k_ray_sin[i];
        float xx = k_ray_cos[j], zz = k_ray_sin[j];
        float a = (u * zz - v * xx) * (1.0f / CF_RAY_DET);
        float b = (v * x - u * z) * (1.0f / CF_RAY_DET);
        float weight = s->w * 64.0f / (24.0f + cf_sqrtf(u * u + v * v));
        diag[i] += weight * a * a;
        diag[j] += weight * b * b;
        edge[i] += weight * a * b;
        float err[3] = { s->ut - u, s->vt - v, s->yt - y };
        for (int ch = 0; ch < 3; ch++) {
            rhs[ch][i] += weight * a * err[ch];
            rhs[ch][j] += weight * b * err[ch];
        }
    }

    for (int ch = 0; ch < 3; ch++) {
        float nodes[32];
        for (uint32_t i = 0u; i < 32u; i++) nodes[i] = 0.0f;
        for (int sw = 0; sw < 12; sw++) {
            for (uint32_t i = 0u; i < 32u; i++) {
                uint32_t j = (i + 1u) & 31u;
                uint32_t im1 = (i - 1u) & 31u;
                uint32_t im2 = (i - 2u) & 31u;
                uint32_t ip2 = (i + 2u) & 31u;
                float smooth = 4.0f * (nodes[im1] + nodes[j]) - nodes[im2] - nodes[ip2];
                nodes[i] = (rhs[ch][i] - edge[im1] * nodes[im1] - edge[i] * nodes[j] + 180.0f * smooth)
                           / (diag[i] + 1080.0f);
            }
        }
        int32_t lim = (ch == 2) ? 512 : 1024;
        for (uint32_t i = 0u; i < 32u; i++) {
            uint32_t j = (i + 1u) & 31u;
            float du = (nodes[i] * k_ray_sin[j] - nodes[j] * k_ray_sin[i]) * (1.0f / CF_RAY_DET);
            float dv = (nodes[j] * k_ray_cos[i] - nodes[i] * k_ray_cos[j]) * (1.0f / CF_RAY_DET);
            int32_t q0 = cf_iround(256.0f * (du + ((ch == 0) ? 1.0f : 0.0f)));
            int32_t q1 = cf_iround(256.0f * (dv + ((ch == 1) ? 1.0f : 0.0f)));
            if (q0 < -lim) q0 = -lim; if (q0 > lim) q0 = lim;
            if (q1 < -lim) q1 = -lim; if (q1 > lim) q1 = lim;
            out_cpxs[ch * 2][i]     = (int16_t)q0;
            out_cpxs[ch * 2 + 1][i] = (int16_t)q1;
        }
    }
}

static void mipu_precomp_neutral(
    const int16_t cm[9], uint16_t rgb65[3][65], const int16_t cpxs[6][32],
    const float neut[65][3]) {
    for (int it = 0; it < 6; it++) {
        for (uint32_t k = 0u; k < 65u; k++) {
            float t = (float)k * (1.0f / 64.0f);
            float hr, hg, hb;
            mipu_forward_rgb(t, t, t, cm, rgb65, cpxs, &hr, &hg, &hb);
            float tr[3] = { neut[k][0] - hr, neut[k][1] - hg, neut[k][2] - hb };
            for (int ch = 0; ch < 3; ch++) {
                int32_t v = (int32_t)rgb65[ch][k] + cf_iround(0.65f * tr[ch] * 4095.0f);
                if (v < 0) v = 0; if (v > 4095) v = 4095;
                rgb65[ch][k] = (uint16_t)v;
            }
        }
    }
}

static void cf_eval_mixed(const uint8_t *rgb17, float s_mix, float r, float g, float b, float *or_, float *og, float *ob) {
    float tr, tg, tb;
    cf_eval_rgb17(rgb17, r, g, b, &tr, &tg, &tb);
    if (s_mix >= 0.999f) { *or_ = tr; *og = tg; *ob = tb; return; }
    *or_ = cf_clamp01(r + s_mix * (tr - r));
    *og  = cf_clamp01(g + s_mix * (tg - g));
    *ob  = cf_clamp01(b + s_mix * (tb - b));
}

static float mipu_score_oklab(
    const mipu_eval_pt_t *pts, uint32_t npts,
    const int16_t cm[9], const uint16_t curves[3][65], const int16_t cpxs[6][32]) {
    float tot = 0.0f;
    for (uint32_t i = 0u; i < npts; i++) {
        float gr, gg, gb;
        mipu_forward_rgb(pts[i].r, pts[i].g, pts[i].b, cm, curves, cpxs, &gr, &gg, &gb);
        tot += pts[i].w * cf_oklab_dist(pts[i].ref_ok, cf_srgb_to_oklab(gr, gg, gb));
    }
    return tot;
}

static void mipu_fit_one_strength(const uint8_t *rgb17, float s_mix, z52_mipu_grade_t *out_grade) {
    float neut[65][3];
    uint16_t rgb65[3][65], avg_curve[65];
    for (uint32_t k = 0u; k < 65u; k++) {
        float t = (float)k * (1.0f / 64.0f);
        cf_eval_mixed(rgb17, s_mix, t, t, t, &neut[k][0], &neut[k][1], &neut[k][2]);
        for (int ch = 0; ch < 3; ch++) {
            int32_t v = cf_iround(neut[k][ch] * 4095.0f);
            rgb65[ch][k] = (uint16_t)((v < 0) ? 0 : ((v > 4095) ? 4095 : v));
        }
        avg_curve[k] = (uint16_t)((rgb65[0][k] + rgb65[1][k] + rgb65[2][k] + 1u) / 3u);
    }

    /* Monochrome detection */
    static const float k_sat_probes[6][3] = {
        {0.85f,0.15f,0.15f}, {0.15f,0.85f,0.15f}, {0.15f,0.15f,0.85f},
        {0.85f,0.85f,0.15f}, {0.15f,0.85f,0.85f}, {0.85f,0.15f,0.85f},
    };
    float max_chr = 0.0f;
    for (int i = 0; i < 6; i++) {
        float or_, og, ob, oy, ocb, ocr, ny, ncb, ncr;
        cf_eval_mixed(rgb17, s_mix, k_sat_probes[i][0], k_sat_probes[i][1], k_sat_probes[i][2], &or_, &og, &ob);
        cf_rgb_to_ycbcr(or_, og, ob, &oy, &ocb, &ocr);
        float nt = cf_clamp01(oy * (1.0f / 255.0f));
        cf_rgb_to_ycbcr(mipu_eval_rgb65(rgb65[0], nt), mipu_eval_rgb65(rgb65[1], nt), mipu_eval_rgb65(rgb65[2], nt),
                        &ny, &ncb, &ncr);
        float dc = cf_fabs(ocb - ncb); if (dc > max_chr) max_chr = dc;
        dc = cf_fabs(ocr - ncr);       if (dc > max_chr) max_chr = dc;
    }
    int is_mono = (max_chr <= 5.0f) ? 1 : 0;

    int16_t cmat[9] = { 1024, 0, 0, 0, 1024, 0, 0, 0, 1024 };
    int16_t cpxs[6][32];
    for (uint32_t i = 0u; i < 32u; i++) {
        cpxs[0][i] = 256; cpxs[1][i] = 0;
        cpxs[2][i] = 0;   cpxs[3][i] = 256;
        cpxs[4][i] = 0;   cpxs[5][i] = 0;
    }

    if (is_mono) {
        cmat[0] = 306; cmat[1] = 601; cmat[2] = 117;
        cmat[3] = 306; cmat[4] = 601; cmat[5] = 117;
        cmat[6] = 306; cmat[7] = 601; cmat[8] = 117;
    } else {
        /* 1. Initial M1 via 5^3 + 8 skin anchors weighted LS */
        float AtA[3][3] = { {0.20f, 0, 0}, {0, 0.20f, 0}, {0, 0, 0.20f} };
        float Atb[3][3] = { {0.20f, 0, 0}, {0, 0.20f, 0}, {0, 0, 0.20f} };
        for (uint32_t idx = 0u; idx < 133u; idx++) {
            float r, g, b, w;
            if (idx < 125u) {
                r = (float)(idx / 25u) * 0.25f;
                g = (float)((idx / 5u) % 5u) * 0.25f;
                b = (float)(idx % 5u) * 0.25f;
                w = 1.0f;
            } else {
                uint32_t sk = idx - 125u;
                r = k_skin_anchors[sk][0]; g = k_skin_anchors[sk][1]; b = k_skin_anchors[sk][2];
                w = 2.5f;
            }
            float tr, tg, tb;
            cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
            float ty = 0.299f * tr + 0.587f * tg + 0.114f * tb;
            if (ty <= 0.03f || ty >= 0.97f) continue;
            float nt = mipu_inv_rgb65(avg_curve, ty);
            float nr = mipu_eval_rgb65(rgb65[0], nt);
            float ng = mipu_eval_rgb65(rgb65[1], nt);
            float nb = mipu_eval_rgb65(rgb65[2], nt);
            float na = (nr + ng + nb) * (1.0f / 3.0f);
            float dr = cf_clamp01(tr - (nr - na));
            float dg = cf_clamp01(tg - (ng - na));
            float db = cf_clamp01(tb - (nb - na));
            float xr[3] = { cf_srgb_eotf(r), cf_srgb_eotf(g), cf_srgb_eotf(b) };
            float yr[3] = {
                cf_srgb_eotf(mipu_inv_rgb65(avg_curve, dr)),
                cf_srgb_eotf(mipu_inv_rgb65(avg_curve, dg)),
                cf_srgb_eotf(mipu_inv_rgb65(avg_curve, db)),
            };
            for (int i = 0; i < 3; i++)
                for (int j = 0; j < 3; j++) {
                    AtA[i][j] += w * xr[i] * xr[j];
                    Atb[j][i] += w * xr[i] * yr[j];
                }
        }
        for (int row = 0; row < 3; row++) {
            float sol[3];
            if (!cf_solve3x3(AtA, Atb[row], sol)) continue;
            int32_t q[3];
            for (int j = 0; j < 3; j++) {
                q[j] = cf_iround(sol[j] * 1024.0f);
                if (q[j] < -4096) q[j] = -4096;
                if (q[j] >  4096) q[j] =  4096;
            }
            q[row] += 1024 - (q[0] + q[1] + q[2]);
            if (q[row] < -4096) q[row] = -4096;
            if (q[row] >  4096) q[row] =  4096;
            cmat[row * 3 + 0] = (int16_t)q[0];
            cmat[row * 3 + 1] = (int16_t)q[1];
            cmat[row * 3 + 2] = (int16_t)q[2];
        }

        /* 2. Build 7^3 + 8 skin interior samples (351 samples, ~9.8 KB on stack -> use static-sized small buf!)
         *    Wait: keep stack light (< 4 KB)! Put samples & eval_pts in unused tail of Z52_EXT_RAM_VA or
         *    right inside Z52_LUT_SCRATCH_VA? Wait: rgb17 is 14,739 B in scratch; we can use 351*28 = 9.8 KB
         *    on the stack? No, RTOS UI task stack on EXPEED 7 is ~16-32 KB! Let's use 6^3 + 8 = 224 samples
         *    (224 * 28 B = 6.2 KB) or even cleaner: store samples inside a 16 KB temporary workspace at
         *    Z52_LUT_VIDEO_POOL_VA + 64 KB? NO, don't touch video pool! Use 6^3 + 8 = 224 samples
         *    with compact int16_t/float fields (only 4.5 KB) — safe even on an 8 KB RTOS stack! */
        mipu_sample_t interior[224];
        uint32_t ni = 0u;
        for (uint32_t ir = 0u; ir < 6u; ir++) {
            for (uint32_t ig = 0u; ig < 6u; ig++) {
                for (uint32_t ib = 0u; ib < 6u; ib++) {
                    float r = ((float)ir + 0.48f) * (1.0f / 6.0f);
                    float g = ((float)ig + 0.48f) * (1.0f / 6.0f);
                    float b = ((float)ib + 0.48f) * (1.0f / 6.0f);
                    float tr, tg, tb, yt, cb, cr;
                    cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
                    cf_rgb_to_ycbcr(tr, tg, tb, &yt, &cb, &cr);
                    mipu_sample_t *s = &interior[ni++];
                    s->r = r; s->g = g; s->b = b; s->w = 1.0f;
                    s->yt = yt; s->ut = cb - 128.0f; s->vt = cr - 128.0f;
                }
            }
        }
        for (uint32_t sk = 0u; sk < 8u; sk++) {
            float r = k_skin_anchors[sk][0], g = k_skin_anchors[sk][1], b = k_skin_anchors[sk][2];
            float tr, tg, tb, yt, cb, cr;
            cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
            cf_rgb_to_ycbcr(tr, tg, tb, &yt, &cb, &cr);
            mipu_sample_t *s = &interior[ni++];
            s->r = r; s->g = g; s->b = b; s->w = 3.5f;
            s->yt = yt; s->ut = cb - 128.0f; s->vt = cr - 128.0f;
        }

        /* 3. Build 136 OKLab evaluation points (128 LCG pseudo-random + 8 skin anchors, ~3.8 KB) */
        mipu_eval_pt_t epts[136];
        uint32_t ne = 0u;
        uint32_t rng = 0x26011337u;
        for (uint32_t i = 0u; i < 128u; i++) {
            rng = rng * 1664525u + 1013904223u; float r = (float)(rng >> 16u) * (1.0f / 65535.0f);
            rng = rng * 1664525u + 1013904223u; float g = (float)(rng >> 16u) * (1.0f / 65535.0f);
            rng = rng * 1664525u + 1013904223u; float b = (float)(rng >> 16u) * (1.0f / 65535.0f);
            float tr, tg, tb;
            cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
            epts[ne].r = r; epts[ne].g = g; epts[ne].b = b; epts[ne].w = 1.0f;
            epts[ne].ref_ok = cf_srgb_to_oklab(tr, tg, tb);
            ne++;
        }
        for (uint32_t sk = 0u; sk < 8u; sk++) {
            float r = k_skin_anchors[sk][0], g = k_skin_anchors[sk][1], b = k_skin_anchors[sk][2];
            float tr, tg, tb;
            cf_eval_mixed(rgb17, s_mix, r, g, b, &tr, &tg, &tb);
            epts[ne].r = r; epts[ne].g = g; epts[ne].b = b; epts[ne].w = 4.0f;
            epts[ne].ref_ok = cf_srgb_to_oklab(tr, tg, tb);
            ne++;
        }

        /* 4. Fit continuous CPXS + neutral precomp for initial M1 */
        uint16_t best_rgb65[3][65];
        int16_t  best_cmat[9], best_cpxs[6][32];
        for (int i = 0; i < 9; i++) best_cmat[i] = cmat[i];
        for (int ch = 0; ch < 3; ch++)
            for (int k = 0; k < 65; k++) best_rgb65[ch][k] = rgb65[ch][k];
        mipu_fit_continuous_cpxs(best_cmat, best_rgb65, interior, ni, best_cpxs);
        mipu_precomp_neutral(best_cmat, best_rgb65, best_cpxs, neut);
        float best_loss = mipu_score_oklab(epts, ne, best_cmat, best_rgb65, best_cpxs);

        /* Screen M1 attenuation factors 0.0 and 0.5 */
        int16_t cand_cm[9], cand_cx[6][32];
        uint16_t cand_rgb65[3][65];
        static const float k_factors[2] = { 0.0f, 0.5f };
        for (int fi = 0; fi < 2; fi++) {
            float fac = k_factors[fi];
            for (int i = 0; i < 9; i++) cand_cm[i] = (int16_t)cf_iround((float)cmat[i] * fac);
            for (int row = 0; row < 3; row++) {
                int32_t s = cand_cm[row*3] + cand_cm[row*3+1] + cand_cm[row*3+2];
                cand_cm[row * 4] = (int16_t)(cand_cm[row * 4] + (1024 - s));
            }
            for (int ch = 0; ch < 3; ch++)
                for (int k = 0; k < 65; k++) cand_rgb65[ch][k] = rgb65[ch][k];
            mipu_fit_continuous_cpxs(cand_cm, cand_rgb65, interior, ni, cand_cx);
            mipu_precomp_neutral(cand_cm, cand_rgb65, cand_cx, neut);
            float loss = mipu_score_oklab(epts, ne, cand_cm, cand_rgb65, cand_cx);
            if (loss < best_loss) {
                best_loss = loss;
                for (int i = 0; i < 9; i++) best_cmat[i] = cand_cm[i];
                for (int ch = 0; ch < 3; ch++)
                    for (int k = 0; k < 65; k++) best_rgb65[ch][k] = cand_rgb65[ch][k];
                for (int r = 0; r < 6; r++)
                    for (int k = 0; k < 32; k++) best_cpxs[r][k] = cand_cx[r][k];
            }
        }

        /* 5. OKLab M1 coordinate descent (refitting continuous CPXS + neutral precomp on each move) */
        static const int16_t k_steps[3] = { 32, 12, 4 };
        static const uint8_t k_off_idx[6] = { 1u, 2u, 3u, 5u, 6u, 7u };
        for (int si = 0; si < 3; si++) {
            int16_t step = k_steps[si];
            for (int oi = 0; oi < 6; oi++) {
                uint8_t idx = k_off_idx[oi];
                uint8_t diag = (uint8_t)((idx / 3u) * 4u);
                for (int sg = 1; sg >= -1; sg -= 2) {
                    int32_t noff = (int32_t)best_cmat[idx] + sg * (int32_t)step;
                    int32_t ndia = (int32_t)best_cmat[diag] - sg * (int32_t)step;
                    if (noff < -2048 || noff > 2048 || ndia < -3072 || ndia > 3072) continue;
                    for (int i = 0; i < 9; i++) cand_cm[i] = best_cmat[i];
                    cand_cm[idx] = (int16_t)noff;
                    cand_cm[diag] = (int16_t)ndia;
                    for (int ch = 0; ch < 3; ch++)
                        for (int k = 0; k < 65; k++) cand_rgb65[ch][k] = rgb65[ch][k];
                    mipu_fit_continuous_cpxs(cand_cm, cand_rgb65, interior, ni, cand_cx);
                    mipu_precomp_neutral(cand_cm, cand_rgb65, cand_cx, neut);
                    float loss = mipu_score_oklab(epts, ne, cand_cm, cand_rgb65, cand_cx);
                    if (loss < best_loss - 1e-5f) {
                        best_loss = loss;
                        for (int i = 0; i < 9; i++) best_cmat[i] = cand_cm[i];
                        for (int ch = 0; ch < 3; ch++)
                            for (int k = 0; k < 65; k++) best_rgb65[ch][k] = cand_rgb65[ch][k];
                        for (int r = 0; r < 6; r++)
                            for (int k = 0; k < 32; k++) best_cpxs[r][k] = cand_cx[r][k];
                        break;
                    }
                }
            }
        }

        for (int i = 0; i < 9; i++) cmat[i] = best_cmat[i];
        for (int ch = 0; ch < 3; ch++)
            for (int k = 0; k < 65; k++) rgb65[ch][k] = best_rgb65[ch][k];
        for (int r = 0; r < 6; r++)
            for (int k = 0; k < 32; k++) cpxs[r][k] = best_cpxs[r][k];
    }

    /* Pack exact 800-byte z52_mipu_grade_t */
    for (int i = 0; i < 9; i++) out_grade->cmat[i] = cmat[i];
    out_grade->_pad0 = 0u;
    for (int ch = 0; ch < 3; ch++)
        for (int k = 0; k < 65; k++) out_grade->rgb65[ch][k] = rgb65[ch][k];
    out_grade->_pad1 = 0u;
    for (int r = 0; r < 6; r++)
        for (int k = 0; k < 32; k++) out_grade->cpxs[r][k] = cpxs[r][k];
    out_grade->flags = Z52_MIPU_GRADE_VALID | (is_mono ? Z52_MIPU_GRADE_MONO : 0u);
}

void z52_cube_fit_mipu_grades(const uint8_t *rgb17, z52_mipu_grade_t out_grades[4]) {
    static const float k_strengths[4] = { 0.25f, 0.50f, 0.75f, 1.00f };
    for (uint32_t i = 0u; i < 4u; i++) {
        mipu_fit_one_strength(rgb17, k_strengths[i], &out_grades[i]);
    }
}

/* ============================================================================
 * 5. Managed Library I/O: .ZVL (Video) & .ZPL (Photo)
 * ============================================================================ */

void z52_cube_fit_va_bundle(const uint8_t *rgb17, uint32_t table_crc32, z52_va_bundle_t *out_bundle) {
    va_fit(rgb17, table_crc32, out_bundle, 0xFFu);
}

void z52_cube_fit_va_bundle_hint(const uint8_t *rgb17, uint32_t table_crc32, z52_va_bundle_t *out_bundle, uint32_t hint) {
    va_fit(rgb17, table_crc32, out_bundle, hint);
}

/* Infer the authored Log curve from a LUT file name: 2=S-Log3, 3=N-Log, 4=Log3G10, 0xFF=unknown. */
static int cf_name_has(const char *s, const char *needle) {
    for (; *s != '\0'; s++) {
        const char *a = s, *b = needle;
        while (*a != '\0' && *b != '\0') {
            char ca = *a, cb = *b;
            if (ca >= 'A' && ca <= 'Z') ca = (char)(ca + 32);
            if (ca != cb) break;
            a++; b++;
        }
        if (*b == '\0') return 1;
    }
    return 0;
}

static uint32_t cf_name_log_hint(const char *name) {
    if (!name) return 0xFFu;
    if (cf_name_has(name, "slog3") || cf_name_has(name, "s-log3") || cf_name_has(name, "s_log3") ||
        cf_name_has(name, "sgamut3")) return 2u;
    if (cf_name_has(name, "log3g10") || cf_name_has(name, "rwg")) return 4u;
    if (cf_name_has(name, "nlog") || cf_name_has(name, "n-log") || cf_name_has(name, "n_log")) return 3u;
    return 0xFFu;
}

void z52_zvl_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_ui_strlcpy(out, "Z52\\LIB\\VIDEO\\S", cap);
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(out, num, cap);
    z52_ui_strlcat(out, ".ZVL", cap);
}

void z52_zpl_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_ui_strlcpy(out, "Z52\\LIB\\PHOTO\\S", cap);
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(out, num, cap);
    z52_ui_strlcat(out, ".ZPL", cap);
}

static void cf_choose_name(const char *cube_title, const char *filename, char *name_out, uint32_t name_cap, char *short_out, uint32_t short_cap) {
    /* Priority: filename without extension (DaVinci Resolve etc. write a generic
     * TITLE "Generated by Resolve" for every LUT), then .cube TITLE as fallback. */
    char formatted[32];
    formatted[0] = '\0';
    if (filename && filename[0] != '\0') {
        z52_ui_format_name(filename, formatted, sizeof(formatted), Z52_UI_DISPLAY_NAME_MAX, 1);
    }
    if (formatted[0] == '\0' && cube_title && cube_title[0] != '\0') {
        z52_ui_format_name(cube_title, formatted, sizeof(formatted), Z52_UI_DISPLAY_NAME_MAX, 0);
    }
    if (formatted[0] == '\0') {
        z52_ui_strlcpy(formatted, "LUT", sizeof(formatted));
    }
    z52_ui_strlcpy(name_out, formatted, name_cap);
    z52_ui_make_short_name(formatted, short_out, short_cap);
    if (short_out[0] == '\0') z52_ui_strlcpy(short_out, "LUT", short_cap);
}

int32_t z52_zvl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    uint32_t                 input_curve,
    z52_zvl_header_t        *out_hdr,
    z52_va_bundle_t         *out_bundle) {
    if (!item || slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) return Z52_CUBE_ERR_BUSY;

    uint8_t *rgb17 = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    char title[64];
    uint16_t cube_sz = 0u;
    int32_t rc = cf_stream_parse_cube("IMPORT\\VIDEO", item, src_drive, rgb17, title, sizeof(title), &cube_sz);
    if (rc != Z52_CUBE_OK) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return rc;
    }

    uint32_t tcrc = cf_crc32(rgb17, Z52_CUBE_RGB17_BYTES);
    uint8_t file_buf[Z52_ZVL_FILE_SIZE];
    for (uint32_t i = 0u; i < Z52_ZVL_FILE_SIZE; i++) file_buf[i] = 0u;
    z52_zvl_header_t *hdr = (z52_zvl_header_t *)file_buf;
    z52_va_bundle_t  *bnd = (z52_va_bundle_t *)(file_buf + Z52_ZVL_HDR_SIZE);

    if (input_curve == Z52_INPUT_AUTO) input_curve = cf_name_log_hint(item->name);
    z52_cube_fit_va_bundle_hint(rgb17, tcrc, bnd, input_curve);
    hdr->magic     = Z52_ZVL_MAGIC;
    hdr->version   = Z52_ZVL_VERSION;
    hdr->cube_size = cube_sz;
    hdr->va_crc32  = cf_crc32((const uint8_t *)bnd, sizeof(z52_va_bundle_t));
    cf_choose_name(title, item->name, hdr->name, sizeof(hdr->name), hdr->short_name, sizeof(hdr->short_name));

    char dst_path[48];
    z52_zvl_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\VIDEO", src_drive);
    int32_t wrc = z52_fs_replace_file(dst_path, file_buf, Z52_ZVL_FILE_SIZE, src_drive);

    if (wrc == Z52_FS_OK) {
        if (out_hdr) cf_copy_bytes(out_hdr, hdr, sizeof(*hdr));
        if (out_bundle) cf_copy_bytes(out_bundle, bnd, sizeof(*bnd));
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
    if (cf_crc32((const uint8_t *)b, sizeof(z52_va_bundle_t)) != h->va_crc32) return Z52_CUBE_ERR_CRC;
    if (out_hdr) {
        cf_copy_bytes(out_hdr, h, sizeof(*h));
        out_hdr->name[Z52_CUBE_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_CUBE_SHORT_MAX - 1u] = '\0';
    }
    if (out_bundle) cf_copy_bytes(out_bundle, b, sizeof(*b));
    return Z52_CUBE_OK;
}

int32_t z52_zvl_delete_slot(uint32_t slot) {
    if (slot < 2u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zvl_slot_path(slot, path, sizeof(path));
    return (z52_fs_unlink(path, 0) == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}

int32_t z52_zpl_import_cube(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    z52_zpl_header_t        *out_hdr,
    z52_mipu_grade_t         out_grades[4]) {
    if (!item || slot < 1u || slot > 16u) return Z52_CUBE_ERR_ARG;

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) return Z52_CUBE_ERR_BUSY;

    uint8_t *rgb17 = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    char title[64];
    uint16_t cube_sz = 0u;
    int32_t rc = cf_stream_parse_cube("IMPORT\\PHOTO", item, src_drive, rgb17, title, sizeof(title), &cube_sz);
    if (rc != Z52_CUBE_OK) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return rc;
    }

    /* First 64 KiB hold the sixteen live grades. Stage one file in the
     * second half of the photo pool under the existing scratch lock. */
    uint8_t *file_buf = (uint8_t *)(uintptr_t)(Z52_LUT_PHOTO_POOL_VA + 16u * 4096u);
    z52_zpl_header_t *hdr = (z52_zpl_header_t *)file_buf;
    uint8_t *gbytes = file_buf + Z52_ZPL_HDR_SIZE;
    for (uint32_t i = 0u; i < Z52_ZPL_HDR_SIZE; i++) file_buf[i] = 0u;
    z52_cube_fit_mipu_grades(rgb17, (z52_mipu_grade_t *)gbytes);
    hdr->magic         = Z52_ZPL_MAGIC;
    hdr->version       = Z52_ZPL_VERSION;
    hdr->grade_count   = Z52_ZPL_GRADE_COUNT;
    hdr->base_profile  = Z52_ZLUT_BASE_NEUTRAL;
    hdr->payload_crc32 = cf_crc32(gbytes, Z52_ZPL_PAYLOAD_SIZE);
    hdr->cube_size     = cube_sz;
    cf_choose_name(title, item->name, hdr->name, sizeof(hdr->name), hdr->short_name, sizeof(hdr->short_name));

    char dst_path[48];
    z52_zpl_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\PHOTO", src_drive);
    int32_t wrc = z52_fs_replace_file(dst_path, file_buf, Z52_ZPL_FILE_SIZE, src_drive);

    if (wrc == Z52_FS_OK) {
        if (!out_grades) out_grades = (z52_mipu_grade_t *)(uintptr_t)(
            Z52_LUT_PHOTO_POOL_VA + (uint64_t)(slot - 1u) * 4096u);
        cf_copy_bytes(out_grades, gbytes, Z52_ZPL_PAYLOAD_SIZE);
        if (out_hdr) cf_copy_bytes(out_hdr, hdr, sizeof(*hdr));
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return (wrc == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}

int32_t z52_zpl_load_slot(uint32_t slot, z52_zpl_header_t *out_hdr, z52_mipu_grade_t out_grades[4]) {
    if (slot < 1u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zpl_slot_path(slot, path, sizeof(path));

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) return Z52_CUBE_ERR_BUSY;

    uint8_t *buf = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    uint32_t rd = 0u;
    int32_t rc = z52_fs_read_file(path, buf, Z52_ZPL_FILE_SIZE, &rd, NULL);
    if (rc != Z52_FS_OK || rd != Z52_ZPL_FILE_SIZE) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_CUBE_ERR_OPEN;
    }
    const z52_zpl_header_t *h = (const z52_zpl_header_t *)buf;
    if (h->magic != Z52_ZPL_MAGIC || h->version != Z52_ZPL_VERSION ||
        h->grade_count != Z52_ZPL_GRADE_COUNT) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_CUBE_ERR_FORMAT;
    }
    const uint8_t *pay = buf + Z52_ZPL_HDR_SIZE;
    if (cf_crc32(pay, Z52_ZPL_PAYLOAD_SIZE) != h->payload_crc32) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_CUBE_ERR_CRC;
    }
    if (out_grades) {
        uint8_t *dst = (uint8_t *)out_grades;
        for (uint32_t i = 0u; i < Z52_ZPL_PAYLOAD_SIZE; i++) dst[i] = pay[i];
    }
    if (out_hdr) {
        cf_copy_bytes(out_hdr, h, sizeof(*h));
        out_hdr->name[Z52_CUBE_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_CUBE_SHORT_MAX - 1u] = '\0';
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return Z52_CUBE_OK;
}

int32_t z52_zpl_delete_slot(uint32_t slot) {
    if (slot < 1u || slot > 16u) return Z52_CUBE_ERR_ARG;
    char path[48];
    z52_zpl_slot_path(slot, path, sizeof(path));
    return (z52_fs_unlink(path, 0) == Z52_FS_OK) ? Z52_CUBE_OK : Z52_CUBE_ERR_WRITE;
}
