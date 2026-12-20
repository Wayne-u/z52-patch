#ifndef Z52_PHOTO_FX_H
#define Z52_PHOTO_FX_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_gate.h"
#include "z52_ram.h"
#include "z52_ram_slots.h"

#define Z52_PHOTO_FX_MAGIC          0x5A354658u /* "Z5FX" */
#define Z52_PHOTO_FX_VERSION        1u

/* Mist filter menu options (0..6) */
#define Z52_PHOTO_FX_MIST_OFF       0u
#define Z52_PHOTO_FX_MIST_WHITE_20  1u
#define Z52_PHOTO_FX_MIST_WHITE_35  2u
#define Z52_PHOTO_FX_MIST_WHITE_50  3u
#define Z52_PHOTO_FX_MIST_BLACK_20  4u
#define Z52_PHOTO_FX_MIST_BLACK_35  5u
#define Z52_PHOTO_FX_MIST_BLACK_50  6u
#define Z52_PHOTO_FX_MIST_MAX       6u

/* Film grain menu options (0..6) */
#define Z52_PHOTO_FX_GRAIN_OFF      0u
#define Z52_PHOTO_FX_GRAIN_FUJI_LO  1u
#define Z52_PHOTO_FX_GRAIN_FUJI_MD  2u
#define Z52_PHOTO_FX_GRAIN_FUJI_HI  3u
#define Z52_PHOTO_FX_GRAIN_HP5_LO   4u
#define Z52_PHOTO_FX_GRAIN_HP5_MD   5u
#define Z52_PHOTO_FX_GRAIN_HP5_HI   6u
#define Z52_PHOTO_FX_GRAIN_MAX      6u

/* LiveView preview modes for Mist & Grain */
#define Z52_PHOTO_FX_LV_OFF         0u
#define Z52_PHOTO_FX_LV_STATIC      1u /* Mist: ON; Grain: Static texture */
#define Z52_PHOTO_FX_LV_DYNAMIC     2u /* Grain: Dynamic film shimmer */

/* Periodic-tick TTL for same-shot JPEG preflight/encode PA deduplication */
#define Z52_PHOTO_FX_DEDUP_TICKS    4u

/* Layer-1 hardware bases sourced from firmware/z52_c120/fw_api.h */
#define Z52_PHOTO_FX_JPEG0_MMIO     FW_JPEG0_MMIO
#define Z52_PHOTO_FX_JPEG1_MMIO     FW_JPEG1_MMIO

typedef struct z52_photo_fx_state {
    uint32_t magic;            /* +0x00: Z52_PHOTO_FX_MAGIC */
    uint32_t version;          /* +0x04: Z52_PHOTO_FX_VERSION */
    uint32_t mist_mode;        /* +0x08: 0=OFF, 1..3=White 20/35/50%, 4..6=Black 20/35/50% */
    uint32_t grain_mode;       /* +0x0C: 0=OFF, 1..3=Fuji400 L/M/H, 4..6=HP5 L/M/H */
    uint32_t processed_frames; /* +0x10: Total still JPEG Y buffers processed */
    uint32_t skipped_frames;   /* +0x14: Skipped (invalid geom/bounds/dedup) */
    uint32_t hsfc_bypasses;    /* +0x18: Auto-bypassed during HSFC+ C15/C30 bursts */
    uint32_t frame_seq;        /* +0x1C: Monotonic shot sequence for organic grain seed */
    uint64_t last_y_pa;        /* +0x20: Last processed JPEG Y plane PA (same-shot dedup) */
    uint32_t dedup_ttl;        /* +0x28: Ticks remaining before PA dedup expires */
    uint32_t dedup_cfg;        /* +0x2C: Packed (mist_mode | (grain_mode << 8)) */
    uint32_t last_w;           /* +0x30: Last processed JPEG width */
    uint32_t last_h;           /* +0x34: Last processed JPEG height */
    uint32_t mist_lv_preview;  /* +0x38: 0=OFF, 1=ON (default 1) */
    uint32_t grain_lv_preview; /* +0x3C: 0=OFF, 2=Dynamic (always) */
    uint32_t lv_frames;        /* +0x40: LiveView preview frames processed */
    uint32_t mist_strength;    /* +0x44: Remembered Mist strength 0=1/4, 1=1/2, 2=1 */
    uint32_t grain_strength;   /* +0x48: Remembered Grain strength 0=Low, 1=Med, 2=High */
    uint32_t badge_busy;       /* +0x4C: nonblocking tick/submit exclusion */
    uint64_t last_lv_y_pa;     /* +0x50: Last processed LiveView Y PA (dedup) */
    uint64_t badge_planes[3];  /* +0x58: OSD alpha VAs last painted */
    uint32_t lv_task_active;   /* +0x70: 1 once Slot 53 task submit has run */
    uint32_t lv_busy;          /* +0x74: nonblocking LiveView atomic lock */
    uint32_t reserved[2];      /* +0x78..+0x7F */
} z52_photo_fx_state_t;

_Static_assert(sizeof(z52_photo_fx_state_t) == 128u, "z52_photo_fx_state_t must be 128 bytes");
#ifdef Z52_RAM_PHOTO_FX_SIZE
_Static_assert(sizeof(z52_photo_fx_state_t) <= Z52_RAM_PHOTO_FX_SIZE,
               "z52_photo_fx_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_photo_fx_state_t *z52_photo_fx_state(void) {
    return (volatile z52_photo_fx_state_t *)(uintptr_t)Z52_RAM_PHOTO_FX_VA;
}

void        z52_photo_fx_tick(void);
void        z52_photo_fx_pre_jpeg(uint64_t *regs);
void        z52_photo_fx_lv_submit_before(uint64_t *regs);
void        z52_photo_fx_lv_disp_before(uint64_t *regs);

/* Direct Y-plane DSP entry point (also used by host unit tests) */
void     z52_photo_fx_apply_y_plane(
    uint8_t *y_buf, uint32_t w, uint32_t h, uint32_t stride,
    uint32_t mist_mode, uint32_t grain_mode, uint32_t seed);

uint32_t    z52_photo_fx_mist_menu_get(void);
void        z52_photo_fx_mist_menu_pick(uint32_t mode);
uint32_t    z52_photo_fx_grain_menu_get(void);
void        z52_photo_fx_grain_menu_pick(uint32_t mode);

/* 2-row cyclic detail panel callbacks (Mist filter & Film grain) */
void        z52_photo_fx_mist_panel_pick(uint32_t row);
const char *z52_photo_fx_mist_panel_option_label(uint32_t row);
const char *z52_photo_fx_mist_panel_short_label(uint32_t unused);

void        z52_photo_fx_grain_panel_pick(uint32_t row);
const char *z52_photo_fx_grain_panel_option_label(uint32_t row);
const char *z52_photo_fx_grain_panel_short_label(uint32_t unused);

#endif /* Z52_PHOTO_FX_H */
