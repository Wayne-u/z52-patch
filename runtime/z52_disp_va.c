#include "z52_disp_va.h"

/*
 * Layer 2 — Reusable EXPEED 7 DISP Direct Input View Assist Driver (Pure-RO).
 * ZERO writable .data/.bss/.data.rel.ro, ZERO heap, ZERO libc/libm, ZERO feature policy.
 */

#define VA_FIT_MAX_SAMPLES 129u
#define VA_CRA_PROFILES      4u
#define VA_CURVE_NODES      33u

/* Exact stock Z5 II C1.20 Mode-0 (m1=0, m0=0, IX=0) .data restore tables */
static const uint8_t k_z52_va_mat_m0_lcd_stock[24] = {
    0x00u, 0x00u, 0x00u, 0x04u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x04u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x00u, 0x00u, 0x00u, 0x04u, 0x01u, 0x00u, 0x00u, 0x00u,
};

static const uint8_t k_z52_va_mat_m0_evf_stock[24] = {
    0x01u, 0x01u, 0x7Cu, 0x03u, 0x7Bu, 0x00u, 0x09u, 0x00u,
    0x06u, 0x00u, 0x11u, 0x04u, 0xE9u, 0xFFu, 0x06u, 0x00u,
    0xEDu, 0xFFu, 0x0Du, 0x04u, 0x01u, 0x00u, 0x00u, 0x00u,
};

/* Exact stock Z5 II C1.20 EVF OLED panel gamut matrix (MAT_M0[1] / 1024.0) */
static const float k_z52_evf_panel_mat[3][3] = {
    {  892.0f / 1024.0f,  123.0f / 1024.0f,    9.0f / 1024.0f },
    {    6.0f / 1024.0f, 1041.0f / 1024.0f,  -23.0f / 1024.0f },
    {    6.0f / 1024.0f,  -19.0f / 1024.0f, 1037.0f / 1024.0f },
};

/* Four precomputed Curve A 33-node Y tables [0..8192] (uniform 10-bit X knots 32..992) */
static const uint16_t k_z52_va_cra_profiles[VA_CRA_PROFILES][VA_CURVE_NODES] = {
    /* 0: Linear identity (ideal for SDR creative, B&W, SwapRB, Invert LUTs) */
    {
           0u,  256u,  512u,  768u, 1024u, 1280u, 1536u, 1792u,
        2048u, 2304u, 2560u, 2816u, 3072u, 3328u, 3584u, 3840u,
        4096u, 4352u, 4608u, 4864u, 5120u, 5376u, 5632u, 5888u,
        6144u, 6400u, 6656u, 6912u, 7168u, 7424u, 7680u, 7936u,
        8192u,
    },
    /* 1: Stock Z5 II sRGB EOTF (exact FW_DATA_VA_CURA_LCD_VA / FW_DATA_VA_CURA_M0_LCD_VA) */
    {
           0u,   20u,   42u,   74u,  118u,  172u,  240u,  322u,
         416u,  526u,  652u,  792u,  950u, 1124u, 1316u, 1526u,
        1754u, 2000u, 2266u, 2550u, 2854u, 3180u, 3526u, 3892u,
        4280u, 4690u, 5122u, 5576u, 6052u, 6552u, 7076u, 7622u,
        8192u,
    },
    /* 2: Exponential Log EOTF (10^(2*u) - 1) / 99 */
    {
           0u,   13u,   28u,   45u,   64u,   87u,  113u,  144u,
         179u,  219u,  266u,  320u,  383u,  455u,  538u,  634u,
         745u,  873u, 1021u, 1192u, 1389u, 1616u, 1880u, 2183u,
        2534u, 2939u, 3407u, 3947u, 4570u, 5291u, 6122u, 7083u,
        8192u,
    },
    /* 3: Steep Exponential Log EOTF (10^(3*u) - 1) / 999 */
    {
           0u,    2u,    4u,    7u,   11u,   16u,   22u,   29u,
          38u,   49u,   63u,   80u,  101u,  127u,  160u,  201u,
         251u,  314u,  391u,  487u,  607u,  755u,  939u, 1167u,
        1450u, 1801u, 2237u, 2778u, 3450u, 4283u, 5317u, 6600u,
        8192u,
    },
};

static const uint16_t k_z52_va_cra_x_stock[31] = {
      32u,  64u,  96u, 128u, 160u, 192u, 224u, 256u,
     288u, 320u, 352u, 384u, 416u, 448u, 480u, 512u,
     544u, 576u, 608u, 640u, 672u, 704u, 736u, 768u,
     800u, 832u, 864u, 896u, 928u, 960u, 992u,
};

static const uint16_t k_z52_va_crb_x_stock[31] = {
       2u,    4u,    6u,    8u,   12u,   16u,   24u,   32u,
      48u,   64u,   96u,  128u,  192u,  256u,  384u,  512u,
     768u, 1024u, 1536u, 2048u, 2560u, 3072u, 3584u, 4096u,
    4608u, 5120u, 5632u, 6144u, 6656u, 7168u, 7680u,
};

static const float k_z52_va_crb_knots[VA_CURVE_NODES] = {
       0.0f / 8192.0f,    2.0f / 8192.0f,    4.0f / 8192.0f,    6.0f / 8192.0f,
       8.0f / 8192.0f,   12.0f / 8192.0f,   16.0f / 8192.0f,   24.0f / 8192.0f,
      32.0f / 8192.0f,   48.0f / 8192.0f,   64.0f / 8192.0f,   96.0f / 8192.0f,
     128.0f / 8192.0f,  192.0f / 8192.0f,  256.0f / 8192.0f,  384.0f / 8192.0f,
     512.0f / 8192.0f,  768.0f / 8192.0f, 1024.0f / 8192.0f, 1536.0f / 8192.0f,
    2048.0f / 8192.0f, 2560.0f / 8192.0f, 3072.0f / 8192.0f, 3584.0f / 8192.0f,
    4096.0f / 8192.0f, 4608.0f / 8192.0f, 5120.0f / 8192.0f, 5632.0f / 8192.0f,
    6144.0f / 8192.0f, 6656.0f / 8192.0f, 7168.0f / 8192.0f, 7680.0f / 8192.0f,
    8192.0f / 8192.0f,
};

static const uint16_t k_z52_va_crb_m0_lcd_y[VA_CURVE_NODES] = {
       0u,   26u,   52u,   78u,  104u,  156u,  206u,  310u,
     406u,  564u,  694u,  904u, 1078u, 1358u, 1588u, 1964u,
    2272u, 2772u, 3184u, 3852u, 4400u, 4872u, 5292u, 5674u,
    6024u, 6350u, 6654u, 6942u, 7216u, 7476u, 7724u, 7962u,
    8190u,
};

static const uint16_t k_z52_va_crb_m0_evf_y[VA_CURVE_NODES] = {
       0u,  256u,  342u,  404u,  456u,  540u,  608u,  720u,
     812u,  962u, 1084u, 1284u, 1448u, 1714u, 1934u, 2288u,
    2580u, 3056u, 3444u, 4078u, 4598u, 5046u, 5444u, 5804u,
    6138u, 6446u, 6736u, 7008u, 7266u, 7514u, 7748u, 7974u,
    8190u,
};

/* ---- Self-contained math & byte-copy helpers ---- */

static inline float flt_abs(float x) {
    return (x < 0.0f) ? -x : x;
}

static inline float flt_clamp(float x, float lo, float hi) {
    if (x < lo) return lo;
    if (x > hi) return hi;
    return x;
}

static inline float flt_sqrt(float x) {
    if (x <= 0.0f) return 0.0f;
    float g = (x > 1.0f) ? (x * 0.5f) : 0.5f;
    for (uint32_t i = 0u; i < 8u; i++) {
        g = 0.5f * (g + x / g);
    }
    return g;
}

static inline int32_t flt_round_i32(float x) {
    return (x >= 0.0f) ? (int32_t)(x + 0.5f) : (int32_t)(x - 0.5f);
}

static inline uint8_t flt_to_u8(float x) {
    int32_t v = flt_round_i32(x * 255.0f);
    if (v < 0) return 0u;
    if (v > 255) return 255u;
    return (uint8_t)v;
}

static void copy_u8_to_vol(volatile uint8_t *dst, const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

static void copy_vol_to_vol(volatile uint8_t *dst, volatile const uint8_t *src, uint32_t n) {
    for (uint32_t i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

static void pack_curve128(uint8_t out[128], const uint16_t ys[33], const uint16_t xs[31]) {
    for (uint32_t i = 0u; i < 33u; i++) {
        uint16_t v = ys[i];
        out[i * 2u]      = (uint8_t)(v & 0xFFu);
        out[i * 2u + 1u] = (uint8_t)((v >> 8) & 0xFFu);
    }
    for (uint32_t i = 0u; i < 31u; i++) {
        uint16_t v = xs[i];
        out[66u + i * 2u]      = (uint8_t)(v & 0xFFu);
        out[66u + i * 2u + 1u] = (uint8_t)((v >> 8) & 0xFFu);
    }
}

static void pack_va_mat24(uint8_t out[24], const int16_t q10[9]) {
    out[0] = 1u; /* enB = 1 */
    out[1] = 1u; /* enA = 1 */
    for (uint32_t i = 0u; i < 9u; i++) {
        int32_t v = (int32_t)q10[i];
        if (v < FW_VA_MAT_Q10_MIN) v = FW_VA_MAT_Q10_MIN;
        if (v > FW_VA_MAT_Q10_MAX) v = FW_VA_MAT_Q10_MAX;
        uint16_t u = (uint16_t)(int16_t)v;
        out[2u + i * 2u]      = (uint8_t)(u & 0xFFu);
        out[2u + i * 2u + 1u] = (uint8_t)((u >> 8) & 0xFFu);
    }
    out[20] = 1u;
    out[21] = 0u;
    out[22] = 0u;
    out[23] = 0u;
}

/* ---- State Initialization, Backup & Hardware Table Writes ---- */

static volatile z52_disp_va_state_t *disp_va_init_if_needed(void) {
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    if (st->magic == Z52_DISP_VA_MAGIC && st->version == Z52_DISP_VA_VERSION) {
        return st;
    }
    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_disp_va_state_t); i++) {
        raw[i] = 0u;
    }
    st->version = Z52_DISP_VA_VERSION;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_DISP_VA_MAGIC;
    return st;
}

void z52_disp_va_invalidate_cb(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_VA_CB_WORD_VA;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t new_w = old_w | 0xFF00u;
        if (new_w == old_w) {
            break;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            break;
        }
    }
    st->cb_inv_count++;
}

void z52_disp_va_ensure_backup(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    if (st->backup_ready != 0u) {
        return;
    }
    copy_vol_to_vol(st->stock_m1_mat_lcd,   (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   24u);
    copy_vol_to_vol(st->stock_m1_mat_evf,   (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   24u);
    copy_vol_to_vol(st->stock_m1_mat_lcd1,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  24u);
    copy_vol_to_vol(st->stock_m1_mat_evf1,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  24u);
    copy_vol_to_vol(st->stock_m1_curb_lcd,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  128u);
    copy_vol_to_vol(st->stock_m1_curb_evf,  (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  128u);
    copy_vol_to_vol(st->stock_m1_curb_lcd1, (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, 128u);
    copy_vol_to_vol(st->stock_m1_curb_evf1, (volatile const uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, 128u);
    __asm__ volatile("dmb ishst" ::: "memory");
    st->backup_ready = 1u;
}

static void disp_va_write_m1_stock_cura(void) {
    uint8_t cra_stock[128];
    pack_curve128(cra_stock, k_z52_va_cra_profiles[1], k_z52_va_cra_x_stock);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_LCD_VA,  cra_stock, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_EVF_VA,  cra_stock, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_LCD1_VA, cra_stock, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_EVF1_VA, cra_stock, 128u);
}

static void disp_va_apply_m1_baseline_hw(volatile z52_disp_va_state_t *st) {
    disp_va_write_m1_stock_cura();
    if (st->base_mat_lcd_va != 0ULL && st->base_mat_evf_va != 0ULL &&
        st->base_curb_lcd_va != 0ULL && st->base_curb_evf_va != 0ULL) {
        const uint8_t *ml = (const uint8_t *)(uintptr_t)st->base_mat_lcd_va;
        const uint8_t *me = (const uint8_t *)(uintptr_t)st->base_mat_evf_va;
        const uint8_t *bl = (const uint8_t *)(uintptr_t)st->base_curb_lcd_va;
        const uint8_t *be = (const uint8_t *)(uintptr_t)st->base_curb_evf_va;
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   ml, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   me, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  ml, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  me, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  bl, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  be, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, bl, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, be, 128u);
    } else if (st->backup_ready != 0u) {
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   st->stock_m1_mat_lcd,   24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   st->stock_m1_mat_evf,   24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  st->stock_m1_mat_lcd1,  24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  st->stock_m1_mat_evf1,  24u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  st->stock_m1_curb_lcd,  128u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  st->stock_m1_curb_evf,  128u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, st->stock_m1_curb_lcd1, 128u);
        copy_vol_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, st->stock_m1_curb_evf1, 128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_set_m1_baseline(
    uint32_t       tag,
    const uint8_t *mat_lcd_24,
    const uint8_t *mat_evf_24,
    const uint8_t *curb_lcd_128,
    const uint8_t *curb_evf_128) {
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    st->baseline_tag     = tag;
    st->base_mat_lcd_va  = (uint64_t)(uintptr_t)mat_lcd_24;
    st->base_mat_evf_va  = (uint64_t)(uintptr_t)mat_evf_24;
    st->base_curb_lcd_va = (uint64_t)(uintptr_t)curb_lcd_128;
    st->base_curb_evf_va = (uint64_t)(uintptr_t)curb_evf_128;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (st->m1_override_active == 0u) {
        disp_va_apply_m1_baseline_hw(st);
    }
}

uint32_t z52_disp_va_get_baseline_tag(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    return st->baseline_tag;
}

uint32_t z52_disp_va_get_m1_override(void) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    return st->m1_override_active;
}

void z52_disp_va_set_m1_custom(const z52_va_bundle_t *fit) {
    if (!fit) {
        return;
    }
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    st->m1_override_active = 1u;

    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_LCD_VA,  fit->cra,      128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_EVF_VA,  fit->cra,      128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_LCD1_VA, fit->cra,      128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_EVF1_VA, fit->cra,      128u);

    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD_VA,   fit->mat_lcd,   24u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF_VA,   fit->mat_evf,   24u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_LCD1_VA,  fit->mat_lcd,   24u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_EVF1_VA,  fit->mat_evf,   24u);

    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD_VA,  fit->curb_lcd, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF_VA,  fit->curb_evf, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_LCD1_VA, fit->curb_lcd, 128u);
    copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_EVF1_VA, fit->curb_evf, 128u);
    __asm__ volatile("dmb ishst" ::: "memory");

    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_clear_m1_custom(void) {
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    st->m1_override_active = 0u;
    disp_va_apply_m1_baseline_hw(st);
}

static const uint64_t k_z52_va_m0_mat_vas[8] = {
    FW_DATA_VA_MAT_M0_LCD_VA,
    FW_DATA_VA_MAT_M0_EVF_VA,
    FW_DATA_VA_MAT_M0_1_LCD_VA,
    FW_DATA_VA_MAT_M0_1_EVF_VA,
    FW_DATA_VA_MAT_M0_IX1_LCD_VA,
    FW_DATA_VA_MAT_M0_IX1_EVF_VA,
    FW_DATA_VA_MAT_M0_1_IX1_LCD_VA,
    FW_DATA_VA_MAT_M0_1_IX1_EVF_VA,
};

static const uint64_t k_z52_va_m0_cura_vas[8] = {
    FW_DATA_VA_CURA_M0_LCD_VA,
    FW_DATA_VA_CURA_M0_EVF_VA,
    FW_DATA_VA_CURA_M0_1_LCD_VA,
    FW_DATA_VA_CURA_M0_1_EVF_VA,
    FW_DATA_VA_CURA_M0_IX1_LCD_VA,
    FW_DATA_VA_CURA_M0_IX1_EVF_VA,
    FW_DATA_VA_CURA_M0_1_IX1_LCD_VA,
    FW_DATA_VA_CURA_M0_1_IX1_EVF_VA,
};

static const uint64_t k_z52_va_m0_curb_vas[8] = {
    FW_DATA_VA_CURB_M0_LCD_VA,
    FW_DATA_VA_CURB_M0_EVF_VA,
    FW_DATA_VA_CURB_M0_1_LCD_VA,
    FW_DATA_VA_CURB_M0_1_EVF_VA,
    FW_DATA_VA_CURB_M0_IX1_LCD_VA,
    FW_DATA_VA_CURB_M0_IX1_EVF_VA,
    FW_DATA_VA_CURB_M0_1_IX1_LCD_VA,
    FW_DATA_VA_CURB_M0_1_IX1_EVF_VA,
};

static void disp_va_ensure_m0_backup(volatile z52_disp_va_state_t *st) {
    if (st->m0_backup_ready != 0u) {
        return;
    }
    for (uint32_t i = 0u; i < 8u; i++) {
        copy_vol_to_vol(st->stock_m0_mat[i],  (volatile const uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  24u);
        copy_vol_to_vol(st->stock_m0_curb[i], (volatile const uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], 128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    st->m0_backup_ready = 1u;
}

void z52_disp_va_set_m0_custom(uint32_t owner, const z52_va_bundle_t *fit) {
    if (!fit || owner == Z52_DISP_VA_M0_OWNER_NONE) {
        return;
    }
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    disp_va_ensure_m0_backup(st);
    st->m0_owner = owner;

    for (uint32_t i = 0u; i < 8u; i++) {
        const uint8_t *mat  = ((i & 1u) == 0u) ? fit->mat_lcd  : fit->mat_evf;
        const uint8_t *curb = ((i & 1u) == 0u) ? fit->curb_lcd : fit->curb_evf;
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_cura_vas[i], fit->cra, 128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  mat,       24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], curb,     128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");

    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_set_m0_from_m1_baseline(uint32_t owner) {
    if (owner == Z52_DISP_VA_M0_OWNER_NONE) {
        return;
    }
    z52_disp_va_ensure_backup();
    volatile z52_disp_va_state_t *st = z52_disp_va_state();
    disp_va_ensure_m0_backup(st);
    st->m0_owner = owner;

    uint8_t cra_stock[128];
    pack_curve128(cra_stock, k_z52_va_cra_profiles[1], k_z52_va_cra_x_stock);

    int has_custom_base = (st->base_mat_lcd_va != 0ULL && st->base_mat_evf_va != 0ULL &&
                           st->base_curb_lcd_va != 0ULL && st->base_curb_evf_va != 0ULL);

    for (uint32_t i = 0u; i < 8u; i++) {
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_cura_vas[i], cra_stock, 128u);
        if (has_custom_base) {
            const uint8_t *ml = (const uint8_t *)(uintptr_t)(((i & 1u) == 0u) ? st->base_mat_lcd_va  : st->base_mat_evf_va);
            const uint8_t *bl = (const uint8_t *)(uintptr_t)(((i & 1u) == 0u) ? st->base_curb_lcd_va : st->base_curb_evf_va);
            copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  ml,  24u);
            copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], bl, 128u);
        } else {
            volatile const uint8_t *ml = ((i & 1u) == 0u) ? st->stock_m1_mat_lcd  : st->stock_m1_mat_evf;
            volatile const uint8_t *bl = ((i & 1u) == 0u) ? st->stock_m1_curb_lcd : st->stock_m1_curb_evf;
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  ml,  24u);
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], bl, 128u);
        }
    }
    __asm__ volatile("dmb ishst" ::: "memory");

    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

void z52_disp_va_clear_m0_custom(uint32_t owner) {
    volatile z52_disp_va_state_t *st = disp_va_init_if_needed();
    if (st->m0_owner != owner && owner != Z52_DISP_VA_M0_OWNER_NONE) {
        return;
    }
    uint8_t cra_stock[128];
    pack_curve128(cra_stock, k_z52_va_cra_profiles[1], k_z52_va_cra_x_stock);

    if (st->m0_backup_ready != 0u) {
        for (uint32_t i = 0u; i < 8u; i++) {
            copy_u8_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_cura_vas[i], cra_stock,          128u);
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_mat_vas[i],  st->stock_m0_mat[i],  24u);
            copy_vol_to_vol((volatile uint8_t *)(uintptr_t)k_z52_va_m0_curb_vas[i], st->stock_m0_curb[i], 128u);
        }
    } else {
        uint8_t crb_lcd_stock[128];
        uint8_t crb_evf_stock[128];
        pack_curve128(crb_lcd_stock, k_z52_va_crb_m0_lcd_y, k_z52_va_crb_x_stock);
        pack_curve128(crb_evf_stock, k_z52_va_crb_m0_evf_y, k_z52_va_crb_x_stock);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_M0_LCD_VA, cra_stock,                128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURA_M0_EVF_VA, cra_stock,                128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_M0_LCD_VA,  k_z52_va_mat_m0_lcd_stock, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_MAT_M0_EVF_VA,  k_z52_va_mat_m0_evf_stock, 24u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_M0_LCD_VA, crb_lcd_stock,            128u);
        copy_u8_to_vol((volatile uint8_t *)(uintptr_t)FW_DATA_VA_CURB_M0_EVF_VA, crb_evf_stock,            128u);
    }
    __asm__ volatile("dmb ishst" ::: "memory");

    st->m0_owner = Z52_DISP_VA_M0_OWNER_NONE;
    st->upload_count++;
    z52_disp_va_invalidate_cb();
}

uint32_t z52_disp_va_is_video_nlog_tone(void) {
    uint32_t vft = *(volatile const uint32_t *)(uintptr_t)FW_VIDEO_FILE_TYPE_VA;
    uint64_t tone_va = 0ULL;
    switch (vft) {
    case 3u: tone_va = FW_TONE_H265_MOV_VA; break;
    case 4u: tone_va = FW_TONE_H265_MP4_VA; break;
    case 5u: tone_va = FW_TONE_RAW2_VA;     break;
    case 6u: tone_va = FW_TONE_NRAW_VA;     break;
    default:
        return 0u;
    }
    uint32_t tone_mode = *(volatile const uint32_t *)(uintptr_t)tone_va;
    return (tone_mode == FW_TONE_MODE_NLOG) ? 1u : 0u;
}

/* ---- BT.601 Full-Range RGB <-> YCbCr & PWL Evaluators for Fitter ---- */

static void eval_zlut_rgb_u8(
    const uint8_t *lut,
    uint8_t r8, uint8_t g8, uint8_t b8,
    uint8_t *or8, uint8_t *og8, uint8_t *ob8) {
    float r = (float)r8 * (1.0f / 255.0f);
    float g = (float)g8 * (1.0f / 255.0f);
    float b = (float)b8 * (1.0f / 255.0f);

    uint8_t yi  = flt_to_u8(0.299f * r + 0.587f * g + 0.114f * b);
    uint8_t cbi = flt_to_u8(0.5019608f + (-0.168736f * r - 0.331264f * g + 0.500000f * b));
    uint8_t cri = flt_to_u8(0.5019608f + ( 0.500000f * r - 0.418688f * g - 0.081312f * b));

    uint8_t yo = 0u, cbo = 128u, cro = 128u;
    z52_lut_trilinear_17(lut, yi, cbi, cri, &yo, &cbo, &cro);

    float yf  = (float)yo * (1.0f / 255.0f);
    float cbf = ((float)cbo - 128.0f) * (1.0f / 255.0f);
    float crf = ((float)cro - 128.0f) * (1.0f / 255.0f);

    *or8 = flt_to_u8(yf + 1.402f * crf);
    *og8 = flt_to_u8(yf - 0.344136f * cbf - 0.714136f * crf);
    *ob8 = flt_to_u8(yf + 1.772f * cbf);
}

static inline float eval_cra_u8(const uint16_t cra_y[33], uint8_t u) {
    float pos = (float)u * (32.0f / 255.0f);
    uint32_t i = (uint32_t)pos;
    if (i >= 32u) {
        return (float)cra_y[32] * (1.0f / 8192.0f);
    }
    float t = pos - (float)i;
    float y0 = (float)cra_y[i];
    float y1 = (float)cra_y[i + 1u];
    return (y0 + t * (y1 - y0)) * (1.0f / 8192.0f);
}

static inline float eval_cra_f(const uint16_t cra_y[33], float u) {
    if (u <= 0.0f) return (float)cra_y[0] * (1.0f / 8192.0f);
    if (u >= 1.0f) return (float)cra_y[32] * (1.0f / 8192.0f);
    float pos = u * 32.0f;
    uint32_t i = (uint32_t)pos;
    if (i >= 32u) i = 31u;
    float t = pos - (float)i;
    return ((float)cra_y[i] + t * ((float)cra_y[i + 1u] - (float)cra_y[i])) * (1.0f / 8192.0f);
}

static void eval_crb_and_deriv(float v, const float ys[33], float *out_val, float *out_deriv) {
    if (v <= 0.0f) {
        *out_val   = ys[0];
        *out_deriv = 0.0f;
        return;
    }
    if (v >= 1.0f) {
        *out_val   = ys[32];
        *out_deriv = 0.0f;
        return;
    }
    uint32_t lo = 0u, hi = 32u;
    while (lo + 1u < hi) {
        uint32_t mid = (lo + hi) >> 1;
        if (v < k_z52_va_crb_knots[mid]) {
            hi = mid;
        } else {
            lo = mid;
        }
    }
    float dx = k_z52_va_crb_knots[lo + 1u] - k_z52_va_crb_knots[lo];
    float t  = (v - k_z52_va_crb_knots[lo]) / dx;
    *out_val   = ys[lo] + t * (ys[lo + 1u] - ys[lo]);
    *out_deriv = (ys[lo + 1u] - ys[lo]) / dx;
}

static float eval_crb_u16(float v, const uint16_t ys[33]) {
    if (v <= 0.0f) return (float)ys[0];
    if (v >= 1.0f) return (float)ys[32];
    uint32_t lo = 0u, hi = 32u;
    while (lo + 1u < hi) {
        uint32_t mid = (lo + hi) >> 1;
        if (v < k_z52_va_crb_knots[mid]) {
            hi = mid;
        } else {
            lo = mid;
        }
    }
    float dx = k_z52_va_crb_knots[lo + 1u] - k_z52_va_crb_knots[lo];
    float t  = (v - k_z52_va_crb_knots[lo]) / dx;
    return (float)ys[lo] + t * ((float)ys[lo + 1u] - (float)ys[lo]);
}

/* ---- Linear Solvers (3x3 Gaussian Elimination + 33-Node Tridiagonal Thomas) ---- */

static void solve_3x3(const float H[3][3], const float rhs[3], float out[3]) {
    float A[3][4];
    for (uint32_t r = 0u; r < 3u; r++) {
        A[r][0] = H[r][0];
        A[r][1] = H[r][1];
        A[r][2] = H[r][2];
        A[r][3] = rhs[r];
    }
    for (uint32_t col = 0u; col < 3u; col++) {
        uint32_t piv = col;
        float best = flt_abs(A[col][col]);
        for (uint32_t r = col + 1u; r < 3u; r++) {
            float v = flt_abs(A[r][col]);
            if (v > best) {
                best = v;
                piv = r;
            }
        }
        if (best < 1e-10f) {
            out[0] = 0.0f;
            out[1] = 0.0f;
            out[2] = 0.0f;
            return;
        }
        if (piv != col) {
            for (uint32_t j = col; j < 4u; j++) {
                float tmp = A[col][j];
                A[col][j] = A[piv][j];
                A[piv][j] = tmp;
            }
        }
        float inv = 1.0f / A[col][col];
        for (uint32_t j = col; j < 4u; j++) {
            A[col][j] *= inv;
        }
        for (uint32_t r = 0u; r < 3u; r++) {
            if (r == col) continue;
            float f = A[r][col];
            for (uint32_t j = col; j < 4u; j++) {
                A[r][j] -= f * A[col][j];
            }
        }
    }
    out[0] = A[0][3];
    out[1] = A[1][3];
    out[2] = A[2][3];
}

static void solve_tridiag33(
    const float sub[33],
    const float diag[33],
    const float sup[33],
    const float rhs[33],
    float out[33]) {
    float cp[33];
    float dp[33];
    float b0 = (flt_abs(diag[0]) < 1e-10f) ? 1e-10f : diag[0];
    cp[0] = sup[0] / b0;
    dp[0] = rhs[0] / b0;
    for (uint32_t i = 1u; i < 33u; i++) {
        float denom = diag[i] - sub[i] * cp[i - 1u];
        if (flt_abs(denom) < 1e-10f) {
            denom = 1e-10f;
        }
        cp[i] = (i < 32u) ? (sup[i] / denom) : 0.0f;
        dp[i] = (rhs[i] - sub[i] * dp[i - 1u]) / denom;
    }
    out[32] = dp[32];
    for (int32_t i = 31; i >= 0; i--) {
        out[i] = dp[i] - cp[i] * out[i + 1];
    }
}

/* ---- Generic 17^3 .ZLUT -> EXPEED 7 (Curve A + 3x3 + Curve B) Fitter ---- */

typedef struct va_sample_set {
    uint8_t  in_rgb[VA_FIT_MAX_SAMPLES][3];
    uint8_t  out_rgb[VA_FIT_MAX_SAMPLES][3];
    uint8_t  weight_q2[VA_FIT_MAX_SAMPLES];
    uint32_t count;
    float    neut_y[33];
    uint32_t achromatic;
} va_sample_set_t;

static void build_sample_set(const uint8_t *lut, va_sample_set_t *ss) {
    static const float k_lumas[6] = { 0.18f, 0.30f, 0.42f, 0.54f, 0.66f, 0.78f };
    static const float k_amps[2]  = { 0.10f, 0.22f };
    static const float k_dirs[6][3] = {
        {  1.0f, -0.5f, -0.5f },
        { -0.5f,  1.0f, -0.5f },
        { -0.5f, -0.5f,  1.0f },
        { -1.0f,  0.5f,  0.5f },
        {  0.5f, -1.0f,  0.5f },
        {  0.5f,  0.5f, -1.0f },
    };
    static const uint8_t k_cube3[3] = { 26u, 128u, 230u };

    uint32_t n = 0u;
    float max_neut_chroma = 0.0f;

    for (uint32_t k = 0u; k < 33u; k++) {
        uint8_t u = (uint8_t)((k * 255u + 16u) / 32u);
        uint8_t or8 = 0u, og8 = 0u, ob8 = 0u;
        eval_zlut_rgb_u8(lut, u, u, u, &or8, &og8, &ob8);

        ss->in_rgb[n][0]  = u;
        ss->in_rgb[n][1]  = u;
        ss->in_rgb[n][2]  = u;
        ss->out_rgb[n][0] = or8;
        ss->out_rgb[n][1] = og8;
        ss->out_rgb[n][2] = ob8;
        ss->weight_q2[n]  = 12u;
        n++;

        float ro = (float)or8 * (1.0f / 255.0f);
        float go = (float)og8 * (1.0f / 255.0f);
        float bo = (float)ob8 * (1.0f / 255.0f);
        ss->neut_y[k] = 0.299f * ro + 0.587f * go + 0.114f * bo;

        if (k >= 4u && k <= 28u) {
            float c0 = flt_abs(ro - go);
            float c1 = flt_abs(go - bo);
            float c2 = flt_abs(ro - bo);
            if (c0 > max_neut_chroma) max_neut_chroma = c0;
            if (c1 > max_neut_chroma) max_neut_chroma = c1;
            if (c2 > max_neut_chroma) max_neut_chroma = c2;
        }
    }

    for (uint32_t li = 0u; li < 6u; li++) {
        float L = k_lumas[li];
        for (uint32_t ai = 0u; ai < 2u; ai++) {
            float amp = k_amps[ai];
            for (uint32_t di = 0u; di < 6u; di++) {
                uint8_t r8 = flt_to_u8(L + amp * k_dirs[di][0]);
                uint8_t g8 = flt_to_u8(L + amp * k_dirs[di][1]);
                uint8_t b8 = flt_to_u8(L + amp * k_dirs[di][2]);
                uint8_t or8 = 0u, og8 = 0u, ob8 = 0u;
                eval_zlut_rgb_u8(lut, r8, g8, b8, &or8, &og8, &ob8);
                ss->in_rgb[n][0]  = r8;
                ss->in_rgb[n][1]  = g8;
                ss->in_rgb[n][2]  = b8;
                ss->out_rgb[n][0] = or8;
                ss->out_rgb[n][1] = og8;
                ss->out_rgb[n][2] = ob8;
                ss->weight_q2[n]  = 8u;
                n++;
            }
        }
    }

    for (uint32_t ri = 0u; ri < 3u; ri++) {
        for (uint32_t gi = 0u; gi < 3u; gi++) {
            for (uint32_t bi = 0u; bi < 3u; bi++) {
                if (ri == gi && gi == bi) continue;
                uint8_t r8 = k_cube3[ri], g8 = k_cube3[gi], b8 = k_cube3[bi];
                uint8_t or8 = 0u, og8 = 0u, ob8 = 0u;
                eval_zlut_rgb_u8(lut, r8, g8, b8, &or8, &og8, &ob8);
                ss->in_rgb[n][0]  = r8;
                ss->in_rgb[n][1]  = g8;
                ss->in_rgb[n][2]  = b8;
                ss->out_rgb[n][0] = or8;
                ss->out_rgb[n][1] = og8;
                ss->out_rgb[n][2] = ob8;
                ss->weight_q2[n]  = 2u;
                n++;
            }
        }
    }

    ss->count      = n;
    ss->achromatic = (max_neut_chroma < 0.025f) ? 1u : 0u;
}

static float eval_fit_loss(
    const va_sample_set_t *ss,
    const uint16_t cra_y[33],
    const float M[3][3],
    const float ys[33]) {
    float tot = 0.0f;
    float wtot = 0.0f;
    for (uint32_t n = 0u; n < ss->count; n++) {
        float w = (float)ss->weight_q2[n] * 0.25f;
        float ar = eval_cra_u8(cra_y, ss->in_rgb[n][0]);
        float ag = eval_cra_u8(cra_y, ss->in_rgb[n][1]);
        float ab = eval_cra_u8(cra_y, ss->in_rgb[n][2]);
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            float v = M[ch][0] * ar + M[ch][1] * ag + M[ch][2] * ab;
            float pred = 0.0f, dp = 0.0f;
            eval_crb_and_deriv(v, ys, &pred, &dp);
            float tgt = (float)ss->out_rgb[n][ch] * (1.0f / 255.0f);
            float d = pred - tgt;
            tot  += w * d * d;
            wtot += w;
        }
    }
    return (wtot > 0.0f) ? (tot / wtot) : 1.0f;
}

static void rescale_matrix_and_crb(float M[3][3], float ys[33]) {
    float max_abs = 0.0f;
    float max_rsum = 0.0f;
    for (uint32_t i = 0u; i < 3u; i++) {
        float rsum = M[i][0] + M[i][1] + M[i][2];
        if (rsum > max_rsum) max_rsum = rsum;
        for (uint32_t j = 0u; j < 3u; j++) {
            float a = flt_abs(M[i][j]);
            if (a > max_abs) max_abs = a;
        }
    }
    float alpha = 1.0f;
    if (max_abs > 1.80f) {
        float s = 1.80f / max_abs;
        if (s < alpha) alpha = s;
    }
    if (max_rsum > 1.0f) {
        float s = 1.0f / max_rsum;
        if (s < alpha) alpha = s;
    }
    if (alpha < 0.999f) {
        for (uint32_t i = 0u; i < 3u; i++) {
            for (uint32_t j = 0u; j < 3u; j++) {
                M[i][j] *= alpha;
            }
        }
        float new_ys[33];
        for (uint32_t k = 0u; k < 33u; k++) {
            float xv = k_z52_va_crb_knots[k] / alpha;
            if (xv > 1.0f) xv = 1.0f;
            float val = 0.0f, dp = 0.0f;
            eval_crb_and_deriv(xv, ys, &val, &dp);
            new_ys[k] = val;
        }
        for (uint32_t k = 0u; k < 33u; k++) {
            ys[k] = new_ys[k];
        }
    }
}

static float inv_crb_scalar(float val, const float ys[33], int inverted) {
    if (!inverted) {
        if (val <= ys[0])  return 0.0f;
        if (val >= ys[32]) return 1.0f;
        for (uint32_t j = 0u; j < 32u; j++) {
            if (ys[j] <= val && val <= ys[j + 1u] && ys[j + 1u] > ys[j] + 1e-6f) {
                float t = (val - ys[j]) / (ys[j + 1u] - ys[j]);
                return k_z52_va_crb_knots[j] + t * (k_z52_va_crb_knots[j + 1u] - k_z52_va_crb_knots[j]);
            }
        }
        return val;
    } else {
        if (val >= ys[0])  return 0.0f;
        if (val <= ys[32]) return 1.0f;
        for (uint32_t j = 0u; j < 32u; j++) {
            if (ys[j + 1u] <= val && val <= ys[j] && ys[j] > ys[j + 1u] + 1e-6f) {
                float t = (ys[j] - val) / (ys[j] - ys[j + 1u]);
                return k_z52_va_crb_knots[j] + t * (k_z52_va_crb_knots[j + 1u] - k_z52_va_crb_knots[j]);
            }
        }
        return 1.0f - val;
    }
}

static float fit_for_cra_profile(
    const va_sample_set_t *ss,
    const uint16_t cra_y[33],
    float out_M[3][3],
    float out_ys[33]) {
    for (uint32_t k = 0u; k < 33u; k++) {
        float x = k_z52_va_crb_knots[k];
        float a0 = (float)cra_y[0] * (1.0f / 8192.0f);
        float a32 = (float)cra_y[32] * (1.0f / 8192.0f);
        if (x <= a0) {
            out_ys[k] = ss->neut_y[0];
        } else if (x >= a32) {
            out_ys[k] = ss->neut_y[32];
        } else {
            out_ys[k] = ss->neut_y[32];
            for (uint32_t j = 0u; j < 32u; j++) {
                float aj  = (float)cra_y[j]      * (1.0f / 8192.0f);
                float aj1 = (float)cra_y[j + 1u] * (1.0f / 8192.0f);
                if (x <= aj1) {
                    float d = aj1 - aj;
                    float frac = (d > 1e-7f) ? ((x - aj) / d) : 0.0f;
                    out_ys[k] = ss->neut_y[j] + frac * (ss->neut_y[j + 1u] - ss->neut_y[j]);
                    break;
                }
            }
        }
    }

    int inverted = (ss->neut_y[28] < ss->neut_y[4]) ? 1 : 0;

    for (uint32_t ch = 0u; ch < 3u; ch++) {
        out_M[ch][0] = (ch == 0u) ? 1.0f : 0.0f;
        out_M[ch][1] = (ch == 1u) ? 1.0f : 0.0f;
        out_M[ch][2] = (ch == 2u) ? 1.0f : 0.0f;

        float H[3][3];
        float rhs[3];
        for (uint32_t i = 0u; i < 3u; i++) {
            rhs[i] = 0.0f;
            for (uint32_t j = 0u; j < 3u; j++) {
                H[i][j] = (i == j) ? 1e-4f : 0.0f;
            }
        }
        for (uint32_t n = 0u; n < ss->count; n++) {
            float yc = (float)ss->out_rgb[n][ch] * (1.0f / 255.0f);
            if (yc < 0.03f || yc > 0.94f) continue;
            float a[3];
            a[0] = eval_cra_u8(cra_y, ss->in_rgb[n][0]);
            a[1] = eval_cra_u8(cra_y, ss->in_rgb[n][1]);
            a[2] = eval_cra_u8(cra_y, ss->in_rgb[n][2]);
            float vt = inv_crb_scalar(yc, out_ys, inverted);
            float norm = (a[0] + a[1] + a[2]) * (1.0f / 3.0f);
            if (norm < 0.02f) norm = 0.02f;
            float wn = ((float)ss->weight_q2[n] * 0.25f) / (norm * norm);
            for (uint32_t i = 0u; i < 3u; i++) {
                rhs[i] += wn * a[i] * vt;
                for (uint32_t j = 0u; j < 3u; j++) {
                    H[i][j] += wn * a[i] * a[j];
                }
            }
        }
        float row[3];
        solve_3x3(H, rhs, row);
        if (flt_abs(row[0]) + flt_abs(row[1]) + flt_abs(row[2]) > 0.05f) {
            out_M[ch][0] = row[0];
            out_M[ch][1] = row[1];
            out_M[ch][2] = row[2];
        }
    }

    if (ss->achromatic != 0u) {
        for (uint32_t ch = 0u; ch < 3u; ch++) {
            float s = out_M[ch][0] + out_M[ch][1] + out_M[ch][2];
            if (flt_abs(s) > 0.1f) {
                float inv_s = 1.0f / s;
                out_M[ch][0] *= inv_s;
                out_M[ch][1] *= inv_s;
                out_M[ch][2] *= inv_s;
            }
        }
    }

    rescale_matrix_and_crb(out_M, out_ys);

    static const float k_mus[5] = { 1e-4f, 1e-3f, 1e-2f, 1e-1f, 1.0f };

    for (uint32_t it = 0u; it < 8u; it++) {
        float sub[33], diag[33], sup[33], rhs[33], cand_ys[33];
        for (uint32_t i = 0u; i < 33u; i++) {
            sub[i] = 0.0f;
            diag[i] = 0.0f;
            sup[i] = 0.0f;
            rhs[i] = 0.0f;
        }
        for (uint32_t n = 0u; n < ss->count; n++) {
            float w = (float)ss->weight_q2[n] * 0.25f;
            float ar = eval_cra_u8(cra_y, ss->in_rgb[n][0]);
            float ag = eval_cra_u8(cra_y, ss->in_rgb[n][1]);
            float ab = eval_cra_u8(cra_y, ss->in_rgb[n][2]);
            for (uint32_t ch = 0u; ch < 3u; ch++) {
                float v = out_M[ch][0] * ar + out_M[ch][1] * ag + out_M[ch][2] * ab;
                float y = (float)ss->out_rgb[n][ch] * (1.0f / 255.0f);
                if (v <= 0.0f) {
                    diag[0] += w;
                    rhs[0]  += w * y;
                } else if (v >= 1.0f) {
                    diag[32] += w;
                    rhs[32]  += w * y;
                } else {
                    uint32_t lo = 0u, hi = 32u;
                    while (lo + 1u < hi) {
                        uint32_t mid = (lo + hi) >> 1;
                        if (v < k_z52_va_crb_knots[mid]) hi = mid;
                        else lo = mid;
                    }
                    float t  = (v - k_z52_va_crb_knots[lo]) /
                               (k_z52_va_crb_knots[lo + 1u] - k_z52_va_crb_knots[lo]);
                    float w0 = 1.0f - t;
                    float w1 = t;
                    diag[lo]      += w * w0 * w0;
                    diag[lo + 1u] += w * w1 * w1;
                    sup[lo]       += w * w0 * w1;
                    sub[lo + 1u]  += w * w0 * w1;
                    rhs[lo]       += w * w0 * y;
                    rhs[lo + 1u]  += w * w1 * y;
                }
            }
        }
        for (uint32_t i = 0u; i < 32u; i++) {
            float lam = 1e-3f;
            diag[i]      += lam;
            diag[i + 1u] += lam;
            sup[i]       -= lam;
            sub[i + 1u]  -= lam;
        }
        solve_tridiag33(sub, diag, sup, rhs, cand_ys);
        for (uint32_t i = 0u; i < 33u; i++) {
            cand_ys[i] = flt_clamp(cand_ys[i], 0.0f, 1.0f);
        }
        if (eval_fit_loss(ss, cra_y, out_M, cand_ys) <= eval_fit_loss(ss, cra_y, out_M, out_ys)) {
            for (uint32_t i = 0u; i < 33u; i++) {
                out_ys[i] = cand_ys[i];
            }
        }

        float rsum_target = ((out_M[0][0] + out_M[0][1] + out_M[0][2]) +
                             (out_M[1][0] + out_M[1][1] + out_M[1][2]) +
                             (out_M[2][0] + out_M[2][1] + out_M[2][2])) * (1.0f / 3.0f);

        for (uint32_t gn = 0u; gn < 2u; gn++) {
            for (uint32_t ch = 0u; ch < 3u; ch++) {
                float H[3][3];
                float g[3];
                float cur_loss = 0.0f;
                for (uint32_t i = 0u; i < 3u; i++) {
                    g[i] = 0.0f;
                    for (uint32_t j = 0u; j < 3u; j++) {
                        H[i][j] = 0.0f;
                    }
                }
                for (uint32_t n = 0u; n < ss->count; n++) {
                    float w = (float)ss->weight_q2[n] * 0.25f;
                    float a[3];
                    a[0] = eval_cra_u8(cra_y, ss->in_rgb[n][0]);
                    a[1] = eval_cra_u8(cra_y, ss->in_rgb[n][1]);
                    a[2] = eval_cra_u8(cra_y, ss->in_rgb[n][2]);
                    float v = out_M[ch][0] * a[0] + out_M[ch][1] * a[1] + out_M[ch][2] * a[2];
                    float pred = 0.0f, dp = 0.0f;
                    eval_crb_and_deriv(v, out_ys, &pred, &dp);
                    float err = pred - (float)ss->out_rgb[n][ch] * (1.0f / 255.0f);
                    cur_loss += w * err * err;
                    if (flt_abs(dp) > 1e-6f) {
                        for (uint32_t i = 0u; i < 3u; i++) {
                            float ji = dp * a[i];
                            g[i] += w * ji * err;
                            for (uint32_t j = 0u; j < 3u; j++) {
                                H[i][j] += w * ji * dp * a[j];
                            }
                        }
                    }
                }
                for (uint32_t mi = 0u; mi < 5u; mi++) {
                    float mu = k_mus[mi];
                    float Hm[3][3];
                    float ng[3];
                    for (uint32_t i = 0u; i < 3u; i++) {
                        ng[i] = -g[i];
                        for (uint32_t j = 0u; j < 3u; j++) {
                            Hm[i][j] = H[i][j] + ((i == j) ? mu : 0.0f);
                        }
                    }
                    float step[3];
                    solve_3x3(Hm, ng, step);
                    float cand[3];
                    for (uint32_t j = 0u; j < 3u; j++) {
                        cand[j] = flt_clamp(out_M[ch][j] + step[j], -1.85f, 1.85f);
                    }
                    if (ss->achromatic != 0u) {
                        float cs = cand[0] + cand[1] + cand[2];
                        if (flt_abs(cs) > 0.1f) {
                            float sc = rsum_target / cs;
                            for (uint32_t j = 0u; j < 3u; j++) {
                                cand[j] = flt_clamp(cand[j] * sc, -1.85f, 1.85f);
                            }
                        }
                    }
                    float cand_loss = 0.0f;
                    for (uint32_t n = 0u; n < ss->count; n++) {
                        float w = (float)ss->weight_q2[n] * 0.25f;
                        float ar = eval_cra_u8(cra_y, ss->in_rgb[n][0]);
                        float ag = eval_cra_u8(cra_y, ss->in_rgb[n][1]);
                        float ab = eval_cra_u8(cra_y, ss->in_rgb[n][2]);
                        float v = cand[0] * ar + cand[1] * ag + cand[2] * ab;
                        float pred = 0.0f, dp = 0.0f;
                        eval_crb_and_deriv(v, out_ys, &pred, &dp);
                        float err = pred - (float)ss->out_rgb[n][ch] * (1.0f / 255.0f);
                        cand_loss += w * err * err;
                    }
                    if (cand_loss < cur_loss) {
                        out_M[ch][0] = cand[0];
                        out_M[ch][1] = cand[1];
                        out_M[ch][2] = cand[2];
                        break;
                    }
                }
            }
        }
        rescale_matrix_and_crb(out_M, out_ys);
    }

    if (ss->achromatic != 0u) {
        float s = ((out_M[0][0] + out_M[0][1] + out_M[0][2]) +
                   (out_M[1][0] + out_M[1][1] + out_M[1][2]) +
                   (out_M[2][0] + out_M[2][1] + out_M[2][2])) * (1.0f / 3.0f);
        if (s > 1e-4f) {
            for (uint32_t k = 0u; k < 33u; k++) {
                float a_req = k_z52_va_crb_knots[k] / s;
                if (a_req <= 1.0f) {
                    for (uint32_t j = 0u; j < 32u; j++) {
                        float aj  = (float)cra_y[j]      * (1.0f / 8192.0f);
                        float aj1 = (float)cra_y[j + 1u] * (1.0f / 8192.0f);
                        if (aj <= a_req && a_req <= aj1) {
                            float d = aj1 - aj;
                            float frac = (d > 1e-7f) ? ((a_req - aj) / d) : 0.0f;
                            float y_ex = ss->neut_y[j] + frac * (ss->neut_y[j + 1u] - ss->neut_y[j]);
                            out_ys[k] = 0.85f * y_ex + 0.15f * out_ys[k];
                            break;
                        }
                    }
                }
            }
        }
    }

    return eval_fit_loss(ss, cra_y, out_M, out_ys);
}

void z52_disp_va_fit_zlut(const uint8_t *lut_table, uint32_t lut_crc, z52_va_bundle_t *out) {
    if (!lut_table || !out) {
        return;
    }

    va_sample_set_t ss;
    build_sample_set(lut_table, &ss);

    float best_loss = 1e9f;
    uint32_t best_prof = 0u;
    float best_M[3][3];
    float best_ys[33];

    for (uint32_t i = 0u; i < 3u; i++) {
        for (uint32_t j = 0u; j < 3u; j++) {
            best_M[i][j] = (i == j) ? 1.0f : 0.0f;
        }
    }
    for (uint32_t k = 0u; k < 33u; k++) {
        best_ys[k] = k_z52_va_crb_knots[k];
    }

    for (uint32_t p = 0u; p < VA_CRA_PROFILES; p++) {
        float cand_M[3][3];
        float cand_ys[33];
        float loss = fit_for_cra_profile(&ss, k_z52_va_cra_profiles[p], cand_M, cand_ys);
        if (loss < best_loss) {
            best_loss = loss;
            best_prof = p;
            for (uint32_t i = 0u; i < 3u; i++) {
                for (uint32_t j = 0u; j < 3u; j++) {
                    best_M[i][j] = cand_M[i][j];
                }
            }
            for (uint32_t k = 0u; k < 33u; k++) {
                best_ys[k] = cand_ys[k];
            }
        }
    }

    pack_curve128(out->cra, k_z52_va_cra_profiles[best_prof], k_z52_va_cra_x_stock);

    int16_t m_lcd_q10[9];
    for (uint32_t i = 0u; i < 3u; i++) {
        for (uint32_t j = 0u; j < 3u; j++) {
            int32_t q = flt_round_i32(best_M[i][j] * 1024.0f);
            if (q < FW_VA_MAT_Q10_MIN) q = FW_VA_MAT_Q10_MIN;
            if (q > FW_VA_MAT_Q10_MAX) q = FW_VA_MAT_Q10_MAX;
            m_lcd_q10[i * 3u + j] = (int16_t)q;
        }
    }
    pack_va_mat24(out->mat_lcd, m_lcd_q10);

    int16_t m_evf_q10[9];
    for (uint32_t i = 0u; i < 3u; i++) {
        for (uint32_t j = 0u; j < 3u; j++) {
            float v = k_z52_evf_panel_mat[i][0] * best_M[0][j] +
                      k_z52_evf_panel_mat[i][1] * best_M[1][j] +
                      k_z52_evf_panel_mat[i][2] * best_M[2][j];
            int32_t q = flt_round_i32(v * 1024.0f);
            if (q < FW_VA_MAT_Q10_MIN) q = FW_VA_MAT_Q10_MIN;
            if (q > FW_VA_MAT_Q10_MAX) q = FW_VA_MAT_Q10_MAX;
            m_evf_q10[i * 3u + j] = (int16_t)q;
        }
    }
    pack_va_mat24(out->mat_evf, m_evf_q10);

    uint16_t crb_lcd_u13[33];
    uint16_t crb_evf_u13[33];
    for (uint32_t k = 0u; k < 33u; k++) {
        float yl = flt_clamp(best_ys[k], 0.0f, 1.0f);
        int32_t q_lcd = flt_round_i32(yl * (float)FW_VA_CURB_Y_MAX);
        if (q_lcd < 0) q_lcd = 0;
        if (q_lcd > (int32_t)FW_VA_CURB_Y_MAX) q_lcd = (int32_t)FW_VA_CURB_Y_MAX;
        crb_lcd_u13[k] = (uint16_t)q_lcd;

        float lin = eval_cra_f(k_z52_va_cra_profiles[1], yl);
        int32_t q_evf = flt_round_i32(eval_crb_u16(lin, k_z52_va_crb_m0_evf_y));
        if (q_evf < 0) q_evf = 0;
        if (q_evf > (int32_t)FW_VA_CURB_Y_MAX) q_evf = (int32_t)FW_VA_CURB_Y_MAX;
        crb_evf_u13[k] = (uint16_t)q_evf;
    }
    pack_curve128(out->curb_lcd, crb_lcd_u13, k_z52_va_crb_x_stock);
    pack_curve128(out->curb_evf, crb_evf_u13, k_z52_va_crb_x_stock);

    float rmse_255 = flt_sqrt(best_loss) * 255.0f;
    int32_t rmse_q8 = flt_round_i32(rmse_255 * 256.0f);
    if (rmse_q8 < 0) rmse_q8 = 0;

    out->cra_profile = best_prof;
    out->rmse_q8     = (uint32_t)rmse_q8;
    out->crc32       = lut_crc;
    __asm__ volatile("dmb ishst" ::: "memory");
    out->magic       = Z52_VA_SLOT_CACHE_MAGIC;
}
