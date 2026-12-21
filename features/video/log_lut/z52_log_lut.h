#ifndef Z52_LOG_LUT_H
#define Z52_LOG_LUT_H

#include <stddef.h>
#include <stdint.h>
#include "z52_disp_va_addrs.h"
#include "z52_ram.h"
#include "z52_lut_io.h"
#include "z52_disp_va.h"

/*
 * 16-Slot Customizable Video Log Monitor LUT (monitoring-only, 0% CPU via EXPEED 7 DISP VA).
 *
 * Slots:
 *   0     : OFF
 *   1     : 01: Rec.709 (built-in exact stock N-Log / Multi-Log S-Log3 / Log3G10)
 *   2..16 : Managed .ZVL library imported in-camera from SD:/IMPORT/VIDEO (.cube)
 *           into SD:/Z52/LIB/VIDEO/S02.ZVL..S16.ZVL (512 B each, cached at
 *           Z52_LUT_VIDEO_POOL_VA + (slot-2)*512).
 */

#define Z52_LOG_LUT_MAGIC       0x5A353256u /* "Z52V" */
#define Z52_LOG_LUT_VERSION     3u
#define Z52_LOG_LUT_ALPHA       0xD2u

#define Z52_LOG_LUT_MODE_OFF    0u
#define Z52_LOG_LUT_MODE_REC709 1u
#define Z52_LOG_LUT_USER_MIN    2u
#define Z52_LOG_LUT_USER_MAX    16u
#define Z52_LOG_LUT_MODE_MAX    16u
#define Z52_LOG_LUT_SLOT_COUNT  16u
#define Z52_LOG_LUT_NAME_CAP    24u
#define Z52_LOG_LUT_SHORT_CAP   8u

#define Z52_LOG_LUT_VA_POOL_STRIDE 512u /* 15 slots x 512 B = 7.5 KB <= 112 KB video pool */

#define Z52_LOG_LUT_HW_VA_NONE      0u
#define Z52_LOG_LUT_HW_VA_M1_SLOT1  1u
#define Z52_LOG_LUT_HW_VA_M1_CUSTOM 2u
#define Z52_LOG_LUT_HW_VA_M0_CUSTOM 3u

typedef struct z52_log_lut_state {
    uint32_t magic;                                                    /* +0x00 */
    uint32_t version;                                                  /* +0x04 */
    uint32_t mode;                                                     /* +0x08: 0=OFF, 1=Rec.709, 2..16=User */
    uint32_t lv_frames;                                                /* +0x0C */
    uint32_t sd_slot_loaded;                                           /* +0x10 */
    uint32_t last_w;                                                   /* +0x14 */
    uint32_t last_h;                                                   /* +0x18 */
    uint32_t menu_paused;                                              /* +0x1C */
    uint32_t force_preview;                                            /* +0x20 */
    uint32_t osd_painted;                                              /* +0x24 */
    uint32_t tick_div;                                                 /* +0x28 */
    uint32_t sd_probe_done;                                            /* +0x2C */
    uint64_t sd_lut_va;                                                /* +0x30 */
    uint32_t persist_loaded;                                           /* +0x38 */
    uint32_t persist_saves;                                            /* +0x3C */
    uint32_t loaded_mask;                                              /* +0x40: bits 0..15 */
    uint32_t imported_mask;                                            /* +0x44: bits 1..15 */
    uint32_t scan_done;                                                /* +0x48 */
    uint32_t rescan_req;                                               /* +0x4C */
    uint32_t last_vfs_gen;                                             /* +0x50 */
    uint32_t load_errors;                                              /* +0x54 */
    uint32_t active_disp;                                              /* +0x58 */
    uint32_t last_mode;                                                /* +0x5C */
    uint32_t last_log_curve;                                           /* +0x60 */
    uint32_t hw_va_mode;                                               /* +0x64 */
    uint32_t hw_va_slot;                                               /* +0x68 */
    uint32_t hw_va_crc;                                                /* +0x6C */
    uint32_t hw_va_uploads;                                            /* +0x70 */
    uint32_t g14_auto_on;                                              /* +0x74 */
    uint32_t fit_count;                                                /* +0x78 */
    uint32_t pending_preview;                                                    /* +0x7C */
    uint32_t slot_crc[Z52_LOG_LUT_SLOT_COUNT];                         /* +0x80 (64 B) */
    uint8_t  slot_src[Z52_LOG_LUT_SLOT_COUNT];                         /* +0xC0 (16 B) */
    char     slot_names[Z52_LOG_LUT_SLOT_COUNT][Z52_LOG_LUT_NAME_CAP]; /* +0xD0 (384 B) */
    char     slot_shorts[Z52_LOG_LUT_SLOT_COUNT][Z52_LOG_LUT_SHORT_CAP];/* +0x250 (128 B) */
} z52_log_lut_state_t;

_Static_assert(sizeof(z52_log_lut_state_t) <= 1024u, "z52_log_lut_state_t must fit in 1024 B");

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

static inline z52_va_bundle_t *z52_log_lut_slot_bundle(uint32_t slot) {
    if (slot < Z52_LOG_LUT_USER_MIN || slot > Z52_LOG_LUT_USER_MAX) return NULL;
    return (z52_va_bundle_t *)(uintptr_t)(
        Z52_LUT_VIDEO_POOL_VA + (uint64_t)(slot - Z52_LOG_LUT_USER_MIN) * Z52_LOG_LUT_VA_POOL_STRIDE);
}

void        z52_log_lut_tick(void);
uint32_t    z52_log_lut_menu_get(void);
void        z52_log_lut_menu_pick(uint32_t row);
void        z52_log_lut_menu_open(void);
const char *z52_log_lut_menu_option_label(uint32_t row);
const char *z52_log_lut_menu_short_label(uint32_t idx);

uint32_t    z52_log_lut_mgr_menu_get(void);
void        z52_log_lut_mgr_menu_pick(uint32_t row);
void        z52_log_lut_mgr_menu_open(void);
const char *z52_log_lut_mgr_menu_option_label(uint32_t row);
const char *z52_log_lut_mgr_menu_short_label(uint32_t idx);

void        z52_log_lut_png_asset_after(uint64_t *regs);
void        z52_log_lut_assist_vis_set_before(uint64_t *regs);
void        z52_log_lut_slot45_commit_before(uint64_t *regs);

#endif /* Z52_LOG_LUT_H */
