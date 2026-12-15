#ifndef Z52_LOG_LUT_H
#define Z52_LOG_LUT_H

#include <stddef.h>
#include <stdint.h>
#include "z52_ram.h"
#include "z52_lut_io.h"

/*
 * ZR-Style 8-Slot Customizable Video Log Monitor LUT (strictly monitoring-only).
 *
 * Menu options (9 total):
 *   0: OFF
 *   1: 1: Rec.709       (built-in 17^3 YCbCr->YCbCr table in tables/slot1_rec709.h)
 *   2..8: 2..8: <name>  (user-importable from SD Z52/LUTS/VIDEO/LUT02..08.ZLUT
 *                        or QEMU QSD2 VFS via runtime/z52_lut_io.h; default "2: Empty".."8: Empty")
 *
 * Reads active LiveView NV12 Y+UV from DISP1 (LCD) or DISP0 (EVF) when in Video
 * Log mode (or force_preview == 1 in QEMU), applies 17^3 trilinear evaluation
 * onto the matching Display Unit's YUVA422 OSD with sentinel alpha 0xD2,
 * performs Cortex-A53 D-cache maintenance, and pauses/clears automatically on
 * menu open, playback, OFF, empty slot, or photo/non-Log exit.
 * Never modifies recorded video frames or Nikon HUD (alpha 0xFF).
 */

#define Z52_LOG_LUT_MAGIC       0x5A353256u /* "Z52V" */
#define Z52_LOG_LUT_VERSION     2u
#define Z52_LOG_LUT_ALPHA       0xD2u       /* Sentinel alpha owned by Video Log LUT */

#define Z52_LOG_LUT_MODE_OFF    0u
#define Z52_LOG_LUT_MODE_REC709 1u
#define Z52_LOG_LUT_MODE_MAX    8u
#define Z52_LOG_LUT_SLOT_COUNT  8u

/* Periodic tick runs at ~140 Hz in LiveView -> divider 14 yields ~10 Hz steady-state */
#define Z52_LOG_LUT_TICK_DIV    14u

/* Verified Z5 II C1.20 per-codec tone mode & g14 View Assist RAM addresses */
#ifndef Z52_TONE_H265_MP4_VA
#define Z52_TONE_H265_MP4_VA    0x0A03EA243CULL /* item 0x0f3d (u32): 0=SDR, 1=HLG, 2=N-Log */
#endif
#ifndef Z52_TONE_H265_MOV_VA
#define Z52_TONE_H265_MOV_VA    0x0A03EA2440ULL /* item 0x0f3e (u32): 0=SDR, 1=HLG, 2=N-Log */
#endif
#ifndef Z52_TONE_NRAW_VA
#define Z52_TONE_NRAW_VA        0x0A03EA2588ULL /* item 0x0f4c (u32): 0=SDR, 1=HLG, 2=N-Log */
#endif
#ifndef Z52_TONE_RAW2_VA
#define Z52_TONE_RAW2_VA        0x0A03EA258CULL /* item 0x0f4d (u32): 0=SDR, 1=HLG, 2=N-Log */
#endif
#ifndef Z52_VA_G14_ITEM_VA
#define Z52_VA_G14_ITEM_VA      0x0A03EA4F14ULL /* item 0x18c6 (u8): g14 View Assist (0=OFF, 1=ON) */
#endif
#define Z52_TONE_MODE_NLOG      2u

typedef struct z52_log_lut_state {
    uint32_t magic;                                                   /* +0x00: Z52_LOG_LUT_MAGIC ("Z52V") */
    uint32_t version;                                                 /* +0x04: Z52_LOG_LUT_VERSION (2) */
    uint32_t mode;                                                    /* +0x08: 0=OFF, 1=Rec.709, 2..8=User Slot */
    uint32_t lv_frames;                                               /* +0x0C: rendered LiveView monitor frames */
    uint32_t sd_slot_loaded;                                          /* +0x10: 1 if any user slot 2..8 imported */
    uint32_t last_w;                                                  /* +0x14: last LiveView render width */
    uint32_t last_h;                                                  /* +0x18: last LiveView render height */
    uint32_t menu_paused;                                             /* +0x1C: 1 while Nikon menu is open */
    uint32_t force_preview;                                           /* +0x20: QEMU/host override (default 0) */
    uint32_t osd_painted;                                             /* +0x24: 1 if 0xD2 pixels currently on OSD */
    uint32_t tick_div;                                                /* +0x28: frame throttle divider (~10 Hz) */
    uint32_t sd_probe_done;                                           /* +0x2C: mirrors scan_done (legacy ctl field) */
    uint64_t sd_lut_va;                                               /* +0x30: active LUT table VA (0 if OFF/empty) */
    uint32_t persist_loaded;                                          /* +0x38: 1 once SNOR Word 2 mode synced */
    uint32_t persist_saves;                                           /* +0x3C: SNOR Word 2 save counter */
    uint32_t loaded_mask;                                             /* +0x40: bit (k-1)=1 if slot k usable (bit0=1) */
    uint32_t imported_mask;                                           /* +0x44: bit (k-1)=1 if slot 2..8 imported */
    uint32_t scan_done;                                               /* +0x48: 1 once initial slot scan ran */
    uint32_t rescan_req;                                              /* +0x4C: write 1 to force immediate rescan */
    uint32_t last_vfs_gen;                                            /* +0x50: last observed QSD2 VFS generation */
    uint32_t load_errors;                                             /* +0x54: corrupt/bad-CRC/read error count */
    uint32_t slot_crc[Z52_LOG_LUT_SLOT_COUNT];                        /* +0x58: IEEE CRC32 per slot 1..8 (32 B) */
    uint8_t  slot_src[Z52_LOG_LUT_SLOT_COUNT];                        /* +0x78: Z52_LUT_SRC_* per slot 1..8 (8 B) */
    char     slot_names[Z52_LOG_LUT_SLOT_COUNT][Z52_ZLUT_NAME_MAX];   /* +0x80: dynamic sub-page labels (256 B) */
    char     slot_shorts[Z52_LOG_LUT_SLOT_COUNT][Z52_ZLUT_SHORT_MAX]; /* +0x180: dynamic short labels (64 B) */
    uint32_t active_disp;                                             /* +0x1C0: 0=EVF, 1=LCD, 0xFFFFFFFF=none */
    uint32_t last_mode;                                               /* +0x1C4: previous mode (immediate switch) */
    uint32_t reserved[14];                                            /* +0x1C8..+0x1FF: padded to 512 bytes */
} z52_log_lut_state_t;

_Static_assert(sizeof(z52_log_lut_state_t) == 512u, "z52_log_lut_state_t must be 512 bytes");
_Static_assert(offsetof(z52_log_lut_state_t, magic)          == 0x00u, "magic offset");
_Static_assert(offsetof(z52_log_lut_state_t, version)        == 0x04u, "version offset");
_Static_assert(offsetof(z52_log_lut_state_t, mode)           == 0x08u, "mode offset");
_Static_assert(offsetof(z52_log_lut_state_t, force_preview)  == 0x20u, "force_preview offset");
_Static_assert(offsetof(z52_log_lut_state_t, sd_lut_va)      == 0x30u, "sd_lut_va offset");
_Static_assert(offsetof(z52_log_lut_state_t, persist_loaded) == 0x38u, "persist_loaded offset");
_Static_assert(offsetof(z52_log_lut_state_t, persist_saves)  == 0x3Cu, "persist_saves offset");
_Static_assert(offsetof(z52_log_lut_state_t, loaded_mask)    == 0x40u, "loaded_mask offset");
_Static_assert(offsetof(z52_log_lut_state_t, imported_mask)  == 0x44u, "imported_mask offset");
_Static_assert(offsetof(z52_log_lut_state_t, scan_done)      == 0x48u, "scan_done offset");
_Static_assert(offsetof(z52_log_lut_state_t, rescan_req)     == 0x4Cu, "rescan_req offset");
_Static_assert(offsetof(z52_log_lut_state_t, last_vfs_gen)   == 0x50u, "last_vfs_gen offset");
_Static_assert(offsetof(z52_log_lut_state_t, load_errors)    == 0x54u, "load_errors offset");
_Static_assert(offsetof(z52_log_lut_state_t, slot_crc)       == 0x58u, "slot_crc offset");
_Static_assert(offsetof(z52_log_lut_state_t, slot_src)       == 0x78u, "slot_src offset");
_Static_assert(offsetof(z52_log_lut_state_t, slot_names)     == 0x80u, "slot_names offset");
_Static_assert(offsetof(z52_log_lut_state_t, slot_shorts)    == 0x180u, "slot_shorts offset");
_Static_assert(offsetof(z52_log_lut_state_t, active_disp)    == 0x1C0u, "active_disp offset");
_Static_assert(offsetof(z52_log_lut_state_t, last_mode)      == 0x1C4u, "last_mode offset");

#ifdef Z52_RAM_LOG_LUT_SIZE
_Static_assert(sizeof(z52_log_lut_state_t) <= Z52_RAM_LOG_LUT_SIZE,
               "z52_log_lut_state_t exceeds allocated RAM slot");
#endif

#ifndef Z52_RAM_LOG_LUT_VA
#define Z52_RAM_LOG_LUT_VA (Z52_STATE_RAM_VA + 0x0500ULL)
#endif

static inline volatile z52_log_lut_state_t *z52_log_lut_state(void) {
    return (volatile z52_log_lut_state_t *)(uintptr_t)Z52_RAM_LOG_LUT_VA;
}

void        z52_log_lut_tick(void);
uint32_t    z52_log_lut_menu_get(void);
void        z52_log_lut_menu_pick(uint32_t idx);
void        z52_log_lut_menu_open(void);
const char *z52_log_lut_menu_option_label(uint32_t idx);
const char *z52_log_lut_menu_short_label(uint32_t idx);

#endif /* Z52_LOG_LUT_H */
