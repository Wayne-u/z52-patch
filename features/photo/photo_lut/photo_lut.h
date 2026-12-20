#ifndef Z52_FEAT_PHOTO_LUT_H
#define Z52_FEAT_PHOTO_LUT_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_gate.h"
#include "z52_lut_io.h"
#include "z52_persist.h"

#define Z52_PHOTO_LUT_MAGIC         0x5A353250u  /* "Z52P" */
#define Z52_PHOTO_LUT_VERSION       2u

#define Z52_PHOTO_LUT_SLOTS         8u
#define Z52_PHOTO_LUT_BUILTIN_COUNT 3u

#define Z52_PHOTO_LUT_MODE_OFF      0u
#define Z52_PHOTO_LUT_MODE_CINE     1u  /* Slot 1 (built-in fallback: Cine Teal) */
#define Z52_PHOTO_LUT_MODE_KODAK    2u  /* Slot 2 (built-in fallback: Kodak Warm) */
#define Z52_PHOTO_LUT_MODE_BW       3u  /* Slot 3 (built-in fallback: B&W High) */
#define Z52_PHOTO_LUT_MODE_MAX      8u

#define Z52_PHOTO_LUT_STRENGTH_25   0u
#define Z52_PHOTO_LUT_STRENGTH_50   1u
#define Z52_PHOTO_LUT_STRENGTH_75   2u
#define Z52_PHOTO_LUT_STRENGTH_100  3u
#define Z52_PHOTO_LUT_STRENGTH_MAX  3u

/* Sentinel OSD alpha (distinct from False Color 0xD0, Video Log LUT 0xD2, and Nikon HUD 0xFF) */
#define Z52_PHOTO_LUT_ALPHA         0xD1u

/* Steady-state LiveView preview throttle (~140 Hz periodic tick / 14 ~= 10 Hz) */
#define Z52_PHOTO_LUT_TICK_DIV      14u

/* Periodic-tick TTL for same-shot JPEG preflight/encode PA deduplication */
#define Z52_PHOTO_LUT_DEDUP_TICKS   4u

/* Layer 1 hardware bases sourced from firmware/z52_c120/fw_api.h */
#define Z52_DISP0_BASE              FW_DISP0_BASE
#define Z52_JPEG0_MMIO_BASE         FW_JPEG0_MMIO
#define Z52_JPEG1_MMIO_BASE         FW_JPEG1_MMIO
#define Z52_IMG_DRAM_BASE           FW_IMG_DRAM_BASE
#define Z52_IMG_DRAM_LIMIT          FW_IMG_DRAM_LIMIT

typedef struct z52_photo_lut_state {
    uint32_t magic;                                                /* +0x00: Z52_PHOTO_LUT_MAGIC (0x5A353250) */
    uint32_t version;                                              /* +0x04: Z52_PHOTO_LUT_VERSION (2) */
    uint32_t mode;                                                 /* +0x08: 0=OFF, 1..8=Slot 1..8 */
    uint32_t lv_frames;                                            /* +0x0C: LiveView preview frames rendered */
    uint32_t jpeg_bakes;                                           /* +0x10: Still JPEG pre-encode buffers graded */
    uint32_t last_w;                                               /* +0x14: Last graded frame width */
    uint32_t last_h;                                               /* +0x18: Last graded frame height */
    uint32_t menu_paused;                                          /* +0x1C: 1 while paused for Nikon menu overlay */
    uint32_t persist_loaded;                                       /* +0x20: 1 once SNOR-persisted mode has been synced */
    uint32_t persist_saves;                                        /* +0x24: number of SNOR save requests issued */
    uint32_t osd_painted;                                          /* +0x28: 1 if sentinel alpha 0xD1 pixels exist on OSD */
    uint32_t tick_div;                                             /* +0x2C: periodic tick countdown (~10 Hz steady-state) */
    uint64_t last_graded_y;                                        /* +0x30: last JPEG Y plane PA (same-shot dedup) */
    uint64_t last_graded_uv;                                       /* +0x38: last JPEG UV plane PA (same-shot dedup) */
    uint32_t jpeg_skips;                                           /* +0x40: count of deduped/skipped JPEG passes */
    uint32_t loaded_mask;                                          /* +0x44: bit i=1 if Slot i+1 has active table */
    uint32_t imported_mask;                                        /* +0x48: bit i=1 if Slot i+1 imported from SD/VFS */
    uint32_t scan_done;                                            /* +0x4C: 1 once initial 8-slot scan completed */
    uint32_t rescan_req;                                           /* +0x50: write 1 to request immediate 8-slot rescan */
    uint32_t last_vfs_gen;                                         /* +0x54: last seen QSD2 VFS generation counter */
    uint32_t load_errors;                                          /* +0x58: corrupt/bad-CRC/read error counter */
    uint32_t slot_crc[Z52_PHOTO_LUT_SLOTS];                        /* +0x5C..+0x7B: IEEE CRC32 per slot */
    uint8_t  slot_src[Z52_PHOTO_LUT_SLOTS];                        /* +0x7C..+0x83: Z52_LUT_SRC_* per slot */
    char     slot_names[Z52_PHOTO_LUT_SLOTS][Z52_ZLUT_NAME_MAX];   /* +0x84..+0x183: formatted sub-page labels */
    char     slot_shorts[Z52_PHOTO_LUT_SLOTS][Z52_ZLUT_SHORT_MAX]; /* +0x184..+0x1C3: formatted parent short labels */
    uint32_t active_disp;                                          /* +0x1C4: 0=EVF(DISP0), 1=LCD(DISP1), 0xFFFFFFFF=none */
    uint32_t last_mode;                                            /* +0x1C8: last observed mode (detects external switches) */
    uint32_t jpeg_dedup_ttl;                                       /* +0x1CC: ticks remaining before JPEG PA dedup resets */
    uint32_t jpeg_dedup_mode;                                      /* +0x1D0: mode active when last_graded_{y,uv} baked */
    uint8_t  reserved_labels[36];                                  /* Preserve strength offsets */
    uint32_t strength;                                             /* +0x1F8: 0=25%, 1=50%, 2=75%, 3=100% */
    uint32_t last_strength;                                        /* +0x1FC: last observed strength */
} z52_photo_lut_state_t;

_Static_assert(sizeof(z52_photo_lut_state_t) == 512u, "z52_photo_lut_state_t must be 512 bytes");
_Static_assert(offsetof(z52_photo_lut_state_t, magic)           == 0x00u,  "magic offset");
_Static_assert(offsetof(z52_photo_lut_state_t, version)         == 0x04u,  "version offset");
_Static_assert(offsetof(z52_photo_lut_state_t, mode)            == 0x08u,  "mode offset");
_Static_assert(offsetof(z52_photo_lut_state_t, lv_frames)       == 0x0Cu,  "lv_frames offset");
_Static_assert(offsetof(z52_photo_lut_state_t, jpeg_bakes)      == 0x10u,  "jpeg_bakes offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_w)          == 0x14u,  "last_w offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_h)          == 0x18u,  "last_h offset");
_Static_assert(offsetof(z52_photo_lut_state_t, menu_paused)     == 0x1Cu,  "menu_paused offset");
_Static_assert(offsetof(z52_photo_lut_state_t, persist_loaded)  == 0x20u,  "persist_loaded offset");
_Static_assert(offsetof(z52_photo_lut_state_t, persist_saves)   == 0x24u,  "persist_saves offset");
_Static_assert(offsetof(z52_photo_lut_state_t, osd_painted)     == 0x28u,  "osd_painted offset");
_Static_assert(offsetof(z52_photo_lut_state_t, tick_div)        == 0x2Cu,  "tick_div offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_graded_y)   == 0x30u,  "last_graded_y offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_graded_uv)  == 0x38u,  "last_graded_uv offset");
_Static_assert(offsetof(z52_photo_lut_state_t, jpeg_skips)      == 0x40u,  "jpeg_skips offset");
_Static_assert(offsetof(z52_photo_lut_state_t, loaded_mask)     == 0x44u,  "loaded_mask offset");
_Static_assert(offsetof(z52_photo_lut_state_t, imported_mask)   == 0x48u,  "imported_mask offset");
_Static_assert(offsetof(z52_photo_lut_state_t, scan_done)       == 0x4Cu,  "scan_done offset");
_Static_assert(offsetof(z52_photo_lut_state_t, rescan_req)      == 0x50u,  "rescan_req offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_vfs_gen)    == 0x54u,  "last_vfs_gen offset");
_Static_assert(offsetof(z52_photo_lut_state_t, load_errors)     == 0x58u,  "load_errors offset");
_Static_assert(offsetof(z52_photo_lut_state_t, slot_crc)        == 0x5Cu,  "slot_crc offset");
_Static_assert(offsetof(z52_photo_lut_state_t, slot_src)        == 0x7Cu,  "slot_src offset");
_Static_assert(offsetof(z52_photo_lut_state_t, slot_names)      == 0x84u,  "slot_names offset");
_Static_assert(offsetof(z52_photo_lut_state_t, slot_shorts)     == 0x184u, "slot_shorts offset");
_Static_assert(offsetof(z52_photo_lut_state_t, active_disp)     == 0x1C4u, "active_disp offset");
_Static_assert(offsetof(z52_photo_lut_state_t, last_mode)       == 0x1C8u, "last_mode offset");
_Static_assert(offsetof(z52_photo_lut_state_t, jpeg_dedup_ttl)  == 0x1CCu, "jpeg_dedup_ttl offset");
_Static_assert(offsetof(z52_photo_lut_state_t, jpeg_dedup_mode) == 0x1D0u, "jpeg_dedup_mode offset");

#ifdef Z52_RAM_PHOTO_LUT_SIZE
_Static_assert(sizeof(z52_photo_lut_state_t) <= Z52_RAM_PHOTO_LUT_SIZE,
               "z52_photo_lut_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_photo_lut_state_t *z52_photo_lut_state(void) {
    return (volatile z52_photo_lut_state_t *)(uintptr_t)Z52_RAM_PHOTO_LUT_VA;
}

void        z52_photo_lut_tick(void);
uint32_t    z52_photo_lut_menu_get(void);
void        z52_photo_lut_menu_pick(uint32_t mode);
void        z52_photo_lut_menu_on_open(void);
const char *z52_photo_lut_menu_option_label(uint32_t idx);
const char *z52_photo_lut_menu_short_label(uint32_t idx);
uint32_t    z52_photo_lut_strength_menu_get(void);
void        z52_photo_lut_strength_menu_pick(uint32_t idx);
void        z52_photo_lut_select_slot(uint32_t row);

/* Slot 43 (png_asset_get) after-hook: replaces Picture Control HUD icon with [PC] LUT */
void        z52_photo_lut_png_asset_after(uint64_t *regs);

#endif /* Z52_FEAT_PHOTO_LUT_H */
