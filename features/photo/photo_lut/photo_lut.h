#ifndef Z52_FEAT_PHOTO_LUT_H
#define Z52_FEAT_PHOTO_LUT_H

#include <stddef.h>
#include <stdint.h>
#include "z52_gate.h"
#include "z52_persist.h"

#define Z52_PHOTO_LUT_MAGIC       0x5A353250u  /* "Z52P" */
#define Z52_PHOTO_LUT_VERSION     1u

#define Z52_PHOTO_LUT_MODE_OFF    0u
#define Z52_PHOTO_LUT_MODE_CINE   1u  /* Cine Teal */
#define Z52_PHOTO_LUT_MODE_KODAK  2u  /* Kodak Warm */
#define Z52_PHOTO_LUT_MODE_BW     3u  /* B&W High */
#define Z52_PHOTO_LUT_MODE_MAX    3u

/* Sentinel OSD alpha (distinct from False Color 0xD0 and Nikon HUD 0xFF) */
#define Z52_PHOTO_LUT_ALPHA       0xD1u

/* Persistence bit-field fallbacks (wired into runtime/z52_persist.h by integrator) */
#ifndef Z52_PERSIST_LUT_SHIFT
#define Z52_PERSIST_LUT_SHIFT     4u
#endif
#ifndef Z52_PERSIST_LUT_MASK
#define Z52_PERSIST_LUT_MASK      0x3u
#endif

/* Display Unit 0 (EVF) and Image Bank DRAM bounds */
#define Z52_DISP0_BASE            0x15480000ULL
#define Z52_JPEG0_MMIO_BASE       0x15E20000ULL
#define Z52_JPEG1_MMIO_BASE       0x15E21000ULL
#define Z52_IMG_DRAM_BASE         0x0800000000ULL
#define Z52_IMG_DRAM_LIMIT        0x0900000000ULL

typedef struct z52_photo_lut_state {
    uint32_t magic;           /* +0x00: Z52_PHOTO_LUT_MAGIC (0x5A353250) */
    uint32_t version;         /* +0x04: Z52_PHOTO_LUT_VERSION (1) */
    uint32_t mode;            /* +0x08: 0=OFF, 1=Cine Teal, 2=Kodak Warm, 3=B&W High */
    uint32_t lv_frames;       /* +0x0C: LiveView preview frames rendered */
    uint32_t jpeg_bakes;      /* +0x10: Still JPEG pre-encode buffers graded */
    uint32_t last_w;          /* +0x14: Last graded frame width */
    uint32_t last_h;          /* +0x18: Last graded frame height */
    uint32_t menu_paused;     /* +0x1C: 1 while paused for Nikon menu overlay */
    uint32_t persist_loaded;  /* +0x20: 1 once SNOR-persisted mode has been synced */
    uint32_t persist_saves;   /* +0x24: number of SNOR save requests issued */
    uint32_t osd_painted;     /* +0x28: 1 if sentinel alpha 0xD1 pixels exist on OSD */
    uint32_t tick_div;        /* +0x2C: periodic tick divider for ~10 Hz preview */
    uint64_t last_graded_y;   /* +0x30: last JPEG Y plane PA (preflight deduplication) */
    uint64_t last_graded_uv;  /* +0x38: last JPEG UV plane PA (preflight deduplication) */
    uint32_t jpeg_skips;      /* +0x40: count of deduped/skipped JPEG passes */
    uint32_t reserved[15];    /* +0x44..+0x7F: padded to 128 bytes */
} z52_photo_lut_state_t;

_Static_assert(sizeof(z52_photo_lut_state_t) == 128u, "z52_photo_lut_state_t must be 128 bytes");
_Static_assert(offsetof(z52_photo_lut_state_t, magic)       == 0x00u, "magic offset");
_Static_assert(offsetof(z52_photo_lut_state_t, version)     == 0x04u, "version offset");
_Static_assert(offsetof(z52_photo_lut_state_t, mode)        == 0x08u, "mode offset");
_Static_assert(offsetof(z52_photo_lut_state_t, lv_frames)   == 0x0Cu, "lv_frames offset");
_Static_assert(offsetof(z52_photo_lut_state_t, jpeg_bakes)  == 0x10u, "jpeg_bakes offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_w)      == 0x14u, "last_w offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_h)      == 0x18u, "last_h offset");
_Static_assert(offsetof(z52_photo_lut_state_t, menu_paused) == 0x1Cu, "menu_paused offset");

#ifdef Z52_RAM_PHOTO_LUT_SIZE
_Static_assert(sizeof(z52_photo_lut_state_t) <= Z52_RAM_PHOTO_LUT_SIZE,
               "z52_photo_lut_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_photo_lut_state_t *z52_photo_lut_state(void) {
    return (volatile z52_photo_lut_state_t *)(uintptr_t)Z52_RAM_PHOTO_LUT_VA;
}

void     z52_photo_lut_tick(void);
void     z52_photo_lut_pre_jpeg(uint64_t *regs);
uint32_t z52_photo_lut_menu_get(void);
void     z52_photo_lut_menu_pick(uint32_t mode);

#endif /* Z52_FEAT_PHOTO_LUT_H */
