#include "z52_osd.h"
#include "z52_gate.h"

/* Display Unit 1 (LCD / LiveView OSD) MMIO registers */
#define DISP1_BASE       0x15484000ULL
#define DISP_R_CONTROL   0x1200u
#define DISP_R_FORMAT    0x2200u
#define DISP_R_ADDR0_LO  0x2440u
#define DISP_R_ADDR0_HI  0x2444u
#define DISP_R_ALPHA_LO  0x2500u
#define DISP_R_ALPHA_HI  0x2504u
#define DISP_R_STRIDE    0x2580u
#define DISP_R_ASTRIDE   0x25C0u
#define DISP_R_ROIEN     0x2640u

#define DRAM_BASE        0x0A00000000ULL
#define DRAM_LIMIT       0x0A80000000ULL

/* Badge rectangle in 1024x682 OSD (top-center, clear of stock HUD icons) */
#define BADGE_X0         412u  /* even-aligned for 4:2:2 Y0 Y1 U V */
#define BADGE_Y0         16u
#define BADGE_W          200u  /* even */
#define BADGE_H          34u

/* State slot for OSD badge tracking (inside Z52_STATE_RAM_VA + 0x180) */
#define Z52_OSD_STATE_VA (Z52_STATE_RAM_VA + 0x180ULL)

typedef struct z52_osd_state {
    uint32_t badge_drawn;
    uint32_t last_mode;
    uint32_t draw_count;
} z52_osd_state_t;

static inline uint32_t disp_rd(uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(DISP1_BASE + off);
}

static uint64_t bus_to_dram(uint64_t bus, uint64_t len) {
    if ((bus >> 34) == 3ULL) {
        bus -= 0x400000000ULL;
    }
    if (bus < DRAM_BASE || bus + len > DRAM_LIMIT) {
        return 0ULL;
    }
    return bus;
}

/* Minimal 5x7 bitmap font (LSB = left pixel, 7 rows per glyph) */
static const uint8_t *glyph_5x7(char c) {
    static const uint8_t g_S[7]     = {0x1E,0x01,0x01,0x0E,0x10,0x10,0x0F};
    static const uint8_t g_L[7]     = {0x01,0x01,0x01,0x01,0x01,0x01,0x1F};
    static const uint8_t g_O[7]     = {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E};
    static const uint8_t g_G[7]     = {0x0E,0x11,0x01,0x1D,0x11,0x11,0x0E};
    static const uint8_t g_V[7]     = {0x11,0x11,0x11,0x11,0x11,0x0A,0x04};
    static const uint8_t g_A[7]     = {0x04,0x0A,0x11,0x11,0x1F,0x11,0x11};
    static const uint8_t g_3[7]     = {0x0E,0x11,0x10,0x0C,0x10,0x11,0x0E};
    static const uint8_t g_1[7]     = {0x04,0x06,0x04,0x04,0x04,0x04,0x0E};
    static const uint8_t g_0[7]     = {0x0E,0x11,0x19,0x15,0x13,0x11,0x0E};
    static const uint8_t g_dash[7]  = {0x00,0x00,0x00,0x1F,0x00,0x00,0x00};
    static const uint8_t g_space[7] = {0x00,0x00,0x00,0x00,0x00,0x00,0x00};
    switch (c) {
        case 'S': return g_S;
        case 'L': return g_L;
        case 'O': return g_O;
        case 'G': return g_G;
        case 'V': return g_V;
        case 'A': return g_A;
        case '3': return g_3;
        case '1': return g_1;
        case '0': return g_0;
        case '-': return g_dash;
        default:  return g_space;
    }
}

/* Write a single pixel in format 6 (4:2:2 Y0 Y1 U V + A8) */
static inline void put_px(
    volatile uint8_t *color_base, uint32_t stride,
    volatile uint8_t *alpha_base, uint32_t astride,
    uint32_t x, uint32_t y,
    uint8_t Y, uint8_t U, uint8_t V, uint8_t A) {
    volatile uint8_t *pair = color_base + y * stride + (x & ~1u) * 2u;
    pair[x & 1u] = Y;
    pair[2]      = U;
    pair[3]      = V;
    alpha_base[y * astride + x] = A;
}

static void draw_string_2x(
    volatile uint8_t *color_base, uint32_t stride,
    volatile uint8_t *alpha_base, uint32_t astride,
    uint32_t x0, uint32_t y0, const char *s,
    uint8_t Y, uint8_t U, uint8_t V) {
    uint32_t cx = x0;
    for (; *s; s++) {
        const uint8_t *g = glyph_5x7(*s);
        for (uint32_t row = 0; row < 7u; row++) {
            uint8_t bits = g[row];
            for (uint32_t col = 0; col < 5u; col++) {
                if ((bits >> col) & 1u) {
                    uint32_t px = cx + col * 2u;
                    uint32_t py = y0 + row * 2u;
                    put_px(color_base, stride, alpha_base, astride, px,     py,     Y, U, V, 0xFFu);
                    put_px(color_base, stride, alpha_base, astride, px + 1, py,     Y, U, V, 0xFFu);
                    put_px(color_base, stride, alpha_base, astride, px,     py + 1, Y, U, V, 0xFFu);
                    put_px(color_base, stride, alpha_base, astride, px + 1, py + 1, Y, U, V, 0xFFu);
                }
            }
        }
        cx += 14u; /* 10px glyph + 4px spacing */
    }
}

void z52_osd_update_log_badge(uint32_t mode) {
    volatile z52_osd_state_t *ost = (volatile z52_osd_state_t *)(uintptr_t)Z52_OSD_STATE_VA;

    /* Fast exit when stock N-Log and nothing was drawn */
    if (mode == 0u && !ost->badge_drawn) {
        return;
    }

    /* Check Display Unit 1 is active, Format 6 (YUVA), Slot 0 enabled */
    if ((disp_rd(DISP_R_CONTROL) & 3u) != 3u) return;
    if ((disp_rd(DISP_R_FORMAT) & 7u) != 6u)  return;
    if ((disp_rd(DISP_R_ROIEN) & 1u) == 0u)   return;

    uint32_t stride  = disp_rd(DISP_R_STRIDE) & 0xFFFFu;
    uint32_t astride = disp_rd(DISP_R_ASTRIDE) & 0xFFFFu;
    if (stride < (BADGE_X0 + BADGE_W) * 2u || astride < (BADGE_X0 + BADGE_W)) {
        return;
    }

    uint64_t cbus = (uint64_t)disp_rd(DISP_R_ADDR0_LO) |
                    ((uint64_t)(disp_rd(DISP_R_ADDR0_HI) & 0xFu) << 32);
    uint64_t abus = (uint64_t)disp_rd(DISP_R_ALPHA_LO) |
                    ((uint64_t)(disp_rd(DISP_R_ALPHA_HI) & 0xFu) << 32);

    uint64_t cpa = bus_to_dram(cbus, (uint64_t)stride * (BADGE_Y0 + BADGE_H));
    uint64_t apa = bus_to_dram(abus, (uint64_t)astride * (BADGE_Y0 + BADGE_H));
    if (!cpa || !apa) {
        return;
    }

    volatile uint8_t *cbase = (volatile uint8_t *)(uintptr_t)cpa;
    volatile uint8_t *abase = (volatile uint8_t *)(uintptr_t)apa;

    if (mode == 0u) {
        /* Clear badge alpha so stock LiveView shows through cleanly */
        for (uint32_t y = BADGE_Y0; y < BADGE_Y0 + BADGE_H; y++) {
            volatile uint8_t *arow = abase + y * astride;
            for (uint32_t x = BADGE_X0; x < BADGE_X0 + BADGE_W; x++) {
                arow[x] = 0u;
            }
        }
        ost->badge_drawn = 0u;
        ost->last_mode   = 0u;
        return;
    }

    /* Border accent colour: Amber-Orange for S-Log3, RED Crimson for Log3G10 */
    uint8_t bY = (mode == 1u) ? 196u : 118u;
    uint8_t bU = (mode == 1u) ?  64u :  96u;
    uint8_t bV = (mode == 1u) ? 196u : 236u;

    /* Fill dark semi-transparent background + 2px coloured border */
    for (uint32_t y = BADGE_Y0; y < BADGE_Y0 + BADGE_H; y++) {
        int is_border_y = (y < BADGE_Y0 + 2u || y >= BADGE_Y0 + BADGE_H - 2u);
        for (uint32_t x = BADGE_X0; x < BADGE_X0 + BADGE_W; x += 2u) {
            int is_border_x = (x < BADGE_X0 + 2u || x + 1u >= BADGE_X0 + BADGE_W - 2u);
            if (is_border_y || is_border_x) {
                put_px(cbase, stride, abase, astride, x,     y, bY, bU, bV, 0xFFu);
                put_px(cbase, stride, abase, astride, x + 1, y, bY, bU, bV, 0xFFu);
            } else {
                put_px(cbase, stride, abase, astride, x,     y, 18u, 128u, 128u, 0xD8u);
                put_px(cbase, stride, abase, astride, x + 1, y, 18u, 128u, 128u, 0xD8u);
            }
        }
    }

    /* Draw centered 2x text */
    if (mode == 1u) {
        /* "S-LOG3 VA" = 9 chars * 14 - 4 = 122px -> x = 412 + (200-122)/2 = 451 -> 450 */
        draw_string_2x(cbase, stride, abase, astride, BADGE_X0 + 38u, BADGE_Y0 + 10u, "S-LOG3 VA", 248u, 128u, 128u);
    } else {
        /* "LOG3G10 VA" = 10 chars * 14 - 4 = 136px -> x = 412 + (200-136)/2 = 444 */
        draw_string_2x(cbase, stride, abase, astride, BADGE_X0 + 32u, BADGE_Y0 + 10u, "LOG3G10 VA", 248u, 128u, 128u);
    }

    ost->badge_drawn = 1u;
    ost->last_mode   = mode;
    ost->draw_count++;
}
