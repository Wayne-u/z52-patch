#ifndef Z52_LOG_LUT_H
#define Z52_LOG_LUT_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * ZR-Style Video Log Multi-Slot LUT Monitor (monitoring-only).
 *
 * Reads active LiveView NV12 Y+UV from DISP1 (0x15484000) / DISP0 (0x15480000)
 * when in Video mode (or force_preview in QEMU), renders a 17^3 trilinear
 * YCbCr->YCbCr viewing LUT onto the YUVA422 OSD with sentinel alpha 0xD2,
 * and pauses automatically whenever a Nikon menu is open.
 * Never modifies recorded video frames or Nikon HUD (alpha 0xFF).
 */

#define Z52_LOG_LUT_MAGIC       0x5A353256u /* "Z52V" */
#define Z52_LOG_LUT_VERSION     1u
#define Z52_LOG_LUT_ALPHA       0xD2u       /* Sentinel alpha owned by Video Log LUT */

#define Z52_LOG_LUT_MODE_OFF    0u
#define Z52_LOG_LUT_MODE_REC709 1u
#define Z52_LOG_LUT_MODE_FILM   2u
#define Z52_LOG_LUT_MODE_HICON  3u
#define Z52_LOG_LUT_MODE_CUSTOM 4u
#define Z52_LOG_LUT_MODE_MAX    4u

#define Z52_LOG_LUT_ZLUT_MAGIC  0x54554C5Au /* "ZLUT" LE */
#define Z52_LOG_LUT_ZLUT_HDR_SZ 16u

#define Z52_LOG_IMG_DRAM_BASE   0x0800000000ULL
#define Z52_LOG_IMG_DRAM_LIMIT  0x0A00000000ULL

typedef struct z52_log_lut_state {
    uint32_t magic;            /* +0x00: Z52_LOG_LUT_MAGIC ("Z52V") */
    uint32_t version;          /* +0x04: Z52_LOG_LUT_VERSION */
    uint32_t mode;             /* +0x08: 0=OFF, 1..3=built-in, 4=SD Custom */
    uint32_t lv_frames;        /* +0x0C: rendered LiveView monitor frames */
    uint32_t sd_slot_loaded;   /* +0x10: 1 if SD Z52/LUTS/LOG_LUT.ZLUT loaded */
    uint32_t last_w;           /* +0x14: last LiveView render width */
    uint32_t last_h;           /* +0x18: last LiveView render height */
    uint32_t menu_paused;      /* +0x1C: 1 while Nikon menu is open */
    uint32_t force_preview;    /* +0x20: QEMU/host test override for video mode */
    uint32_t osd_painted;      /* +0x24: 1 if 0xD2 pixels currently on OSD */
    uint32_t tick_div;         /* +0x28: frame throttle divider */
    uint32_t sd_probe_done;    /* +0x2C: 1 once SD slot 4 probe attempted */
    uint64_t sd_lut_va;        /* +0x30: heap pointer to 14,739B SD LUT table */
    uint32_t reserved[18];     /* +0x38..+0x7F: padded to 128 bytes */
} z52_log_lut_state_t;

_Static_assert(sizeof(z52_log_lut_state_t) == 128u, "z52_log_lut_state_t must be 128 bytes");

#ifndef Z52_RAM_LOG_LUT_VA
#define Z52_RAM_LOG_LUT_VA (Z52_STATE_RAM_VA + 0x0500ULL)
#endif

static inline volatile z52_log_lut_state_t *z52_log_lut_state(void) {
    return (volatile z52_log_lut_state_t *)(uintptr_t)Z52_RAM_LOG_LUT_VA;
}

void     z52_log_lut_tick(void);
uint32_t z52_log_lut_menu_get(void);
void     z52_log_lut_menu_pick(uint32_t idx);

#endif /* Z52_LOG_LUT_H */
