#ifndef Z52_LOG_H
#define Z52_LOG_H

#include <stdint.h>
#include "z52_gate.h"

/* Z5 II C1.20 verified writable .data addresses for the N-Log colour pipeline */
#define Z52_DATA_M1_SLOT1_VA     0x0A029C68E2ULL  /* 9 x int16_t (Q10), stock identity 1024 */
#define Z52_DATA_M1_SLOT2_VA     0x0A029C68F4ULL  /* 9 x int16_t (Q10), stock identity 1024 */
#define Z52_DATA_RGB15_NLOG_VA   0x0A029C6CBAULL  /* 229 x uint16_t (0x1CA B), stock peak 0x780E */
#define Z52_DATA_NLG12_NLOG_VA   0x0A029C8654ULL  /* 229 x uint16_t (0x1CA B), stock peak 0x0F02 */
#define Z52_DATA_M2_SLOT1_VA     0x0A029CB52EULL  /* 9 x int16_t (Q9), stock [118,439,-45,...] */
#define Z52_DATA_M2_SLOT2_VA     0x0A029CB540ULL  /* 9 x int16_t (Q9), stock [118,439,-45,...] */
#define Z52_DATA_CPXS_VA         0x0A029CBF20ULL  /* 32 x 6 x int16_t (0x180 B, Q8) */

#define Z52_LOG_STATE_OFF        0x0100u  /* Inside Z52_STATE_RAM_VA */
#define Z52_LOG_BACKUP_OFF       0x0200u  /* Stock .data backup (~1.4 KB) */

#define Z52_LOG_MAGIC            0x5A35324Cu  /* "Z52L" */
#define Z52_LOG_VERSION          1u

#define Z52_LOG_MODE_NLOG        0u  /* Stock Nikon N-Log / BT.2020 */
#define Z52_LOG_MODE_SLOG3       1u  /* Sony S-Log3 / S-Gamut3.Cine */
#define Z52_LOG_MODE_LOG3G10     2u  /* RED Log3G10 / REDWideGamutRGB */

typedef struct z52_log_state {
    uint32_t magic;            /* +0x00: Z52_LOG_MAGIC */
    uint32_t version;          /* +0x04: Z52_LOG_VERSION */
    uint32_t requested_mode;   /* +0x08: 0=N-Log, 1=S-Log3, 2=Log3G10 */
    uint32_t applied_mode;     /* +0x0C: currently active mode in .data */
    uint32_t view_assist_mode; /* +0x10: active View Assist LUT mode */
    uint32_t backup_ready;     /* +0x14: 1 once stock .data tables are backed up */
    uint32_t apply_count;      /* +0x18: number of custom Log swaps applied */
    uint32_t restore_count;    /* +0x1C: number of restorations back to stock */
} z52_log_state_t;

typedef struct z52_log_backup {
    int16_t  m1_slot1[9];
    int16_t  m1_slot2[9];
    uint16_t rgb15[229];
    uint16_t nlg12[229];
    int16_t  m2_slot1[9];
    int16_t  m2_slot2[9];
    int16_t  cpxs[32 * 6];
} z52_log_backup_t;

static inline volatile z52_log_state_t *z52_log_state(void) {
    return (volatile z52_log_state_t *)(uintptr_t)(Z52_STATE_RAM_VA + Z52_LOG_STATE_OFF);
}

static inline z52_log_backup_t *z52_log_backup(void) {
    return (z52_log_backup_t *)(uintptr_t)(Z52_STATE_RAM_VA + Z52_LOG_BACKUP_OFF);
}

void z52_log_tick(void);

#endif /* Z52_LOG_H */
