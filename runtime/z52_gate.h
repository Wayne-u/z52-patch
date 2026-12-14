#ifndef Z52_GATE_H
#define Z52_GATE_H

#include <stdint.h>

/*
 * Z5 II C1.20 shared RW state RAM.
 * Physical DRAM alias of cave_primary tail (VA 0x40BF0000..0x40BFFFFF):
 *   PA = 0x0A15C00000 + (0x40BF0000 - 0x40200000) = 0x0A165F0000 (64 KB).
 * Identity-mapped RW in EXPEED 7 page tables and zero-initialized at cold boot.
 */
#define Z52_STATE_RAM_VA      0x0A165F0000ULL
#define Z52_STATE_RAM_SIZE    0x10000u

/* Sub-region offsets inside the 64 KB state RAM */
#define Z52_GATE_STATE_OFF    0x0000u  /* 256 B: core gate state */
#define Z52_MODULE_STATE_OFF  0x0100u  /* Remaining ~63.75 KB for feature modules */

#define Z52_GATE_MAGIC        0x5A353247u  /* "Z52G" */
#define Z52_GATE_VERSION      1u

/* Gate lifecycle states */
#define Z52_STATE_INERT       0u  /* Default: 100% stock behaviour */
#define Z52_STATE_ARMED       1u  /* Active: enabled features are live */
#define Z52_STATE_DISARMED    2u  /* Safely disarmed; stays inert until next arm */

/* Control commands (written by SD .arm probe or QMP/debugger during testing) */
#define Z52_CMD_NONE          0u
#define Z52_CMD_ARM           1u
#define Z52_CMD_DISARM        2u

/* Activation source */
#define Z52_ARM_SRC_NONE      0u
#define Z52_ARM_SRC_SD_FILE   1u
#define Z52_ARM_SRC_CMD       2u
#define Z52_ARM_SRC_MENU      3u

/* Feature bitmask (for modular enable/disable) */
#define Z52_FEAT_ALL            0xFFFFFFFFu
#define Z52_FEAT_H265_BITRATE   (1u << 0)
#define Z52_FEAT_NRAW_TIERS     (1u << 1)
#define Z52_FEAT_LOG_CURVES     (1u << 2)
#define Z52_FEAT_DESQUEEZE      (1u << 3)
#define Z52_FEAT_OSD_OVERLAY    (1u << 4)
#define Z52_FEAT_STILL_CROPS    (1u << 5)
#define Z52_FEAT_SDR_HEIF       (1u << 6)
#define Z52_FEAT_RAW_PRECAP     (1u << 7)
#define Z52_FEAT_OPENGATE_NRAW  (1u << 8)

typedef struct z52_gate_state {
    uint32_t magic;          /* +0x00: Z52_GATE_MAGIC once initialized */
    uint32_t version;        /* +0x04: Z52_GATE_VERSION */
    uint32_t state;          /* +0x08: Z52_STATE_* */
    uint32_t cmd;            /* +0x0C: Z52_CMD_* (consumed by z52_gate_poll) */
    uint32_t feature_mask;   /* +0x10: enabled feature bits when ARMED */
    uint32_t arm_source;     /* +0x14: Z52_ARM_SRC_* */
    uint32_t ever_armed;     /* +0x18: latched 1 once armed; blocks FW update */
    uint32_t poll_count;     /* +0x1C: heartbeat incremented by z52_gate_poll */
    uint32_t last_probe_rc;  /* +0x20: last SD .arm probe status */
    uint32_t reserved[7];    /* +0x24..+0x3F: padded to 64 bytes */
} z52_gate_state_t;

static inline volatile z52_gate_state_t *z52_gate_state(void) {
    return (volatile z52_gate_state_t *)(uintptr_t)(Z52_STATE_RAM_VA + Z52_GATE_STATE_OFF);
}

void z52_gate_poll(void);
void z52_gate_arm_from_menu(void);
int  z52_is_armed(void);
int  z52_feature_enabled(uint32_t feat_bit);
int  z52_update_should_refuse(void);

#endif /* Z52_GATE_H */
