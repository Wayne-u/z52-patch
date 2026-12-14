#ifndef Z52_OSD_H
#define Z52_OSD_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Reusable LiveView OSD drawing primitives for Display Unit 1 (0x15484000) Slot 0
 * (Format 6: 4:2:2 Y0 Y1 U V + A8 alpha plane).
 */

typedef struct z52_osd_surface {
    volatile uint8_t *color;
    volatile uint8_t *alpha;
    uint32_t          stride;
    uint32_t          astride;
} z52_osd_surface_t;

typedef struct z52_yuva {
    uint8_t y;
    uint8_t u;
    uint8_t v;
    uint8_t a;
} z52_yuva_t;

/* Acquire active Display Unit 1 OSD surface covering at least (min_w x min_h). Returns 1 on success. */
int  z52_osd_acquire(z52_osd_surface_t *out, uint32_t min_w, uint32_t min_h);

/* Clear alpha channel to 0 across rectangle [x0..x0+w, y0..y0+h]. */
void z52_osd_clear_rect(const z52_osd_surface_t *s, uint32_t x0, uint32_t y0, uint32_t w, uint32_t h);

/* Fill a solid rectangle with optional 2px border (x0 and w must be even). */
void z52_osd_fill_box(
    const z52_osd_surface_t *s,
    uint32_t x0, uint32_t y0, uint32_t w, uint32_t h,
    z52_yuva_t fill, z52_yuva_t border);

/* Render an uppercase ASCII string at 2x scale using the built-in 5x7 bitmap font. */
void z52_osd_draw_text_2x(
    const z52_osd_surface_t *s,
    uint32_t x0, uint32_t y0, const char *text, z52_yuva_t color);

#endif /* Z52_OSD_H */
