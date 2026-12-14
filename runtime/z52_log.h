#ifndef Z52_LOG_H
#define Z52_LOG_H

#include <stdint.h>
#include "z52_gate.h"

/* Z5 II C1.20 disassembly-verified writable .data addresses for the N-Log colour pipeline */
#define Z52_DATA_M1_NLOG_VA      0x0A029C68E2ULL  /* 9 x int16_t (Q10), M1 row 2 (N-Log only; row 3 is HLG) */
#define Z52_DATA_RGB15_NLOG_VA   0x0A029C6E84ULL  /* 3 x 229 x uint16_t (0x55E B, R/G/B rows), stock 4096..32736 */
#define Z52_DATA_NLG12_NLOG_VA   0x0A029C82C0ULL  /* 229 x uint16_t (0x1CA B, row 1 of 0x0A029C80F6), stock 512..4092 */
#define Z52_DATA_M2_NLOG_VA      0x0A029CB52EULL  /* 9 x int16_t (Q9), M2 row 1 (N-Log only; row 2 is HLG) */
#define Z52_DATA_CPXS_VA         0x0A029CBF20ULL  /* 32 x 6 x int16_t (0x180 B, Q8) */

/* Z5 II C1.20 disassembly-verified N-Log View Assist .data tables & hardware cache word */
#define Z52_DATA_VA_MAT_LCD_VA   0x0A02810BA0ULL  /* 24 B, N-Log View Assist rear monitor matrix (0x4167EBD0[0]) */
#define Z52_DATA_VA_MAT_EVF_VA   0x0A02810BB8ULL  /* 24 B, N-Log View Assist EVF matrix (0x4167EBD0[1]) */
#define Z52_DATA_VA_CURB_LCD_VA  0x0A02811938ULL  /* 128 B, N-Log View Assist rear monitor Curve B (0x4167ECF0[0]) */
#define Z52_DATA_VA_CURB_EVF_VA  0x0A028119B8ULL  /* 128 B, N-Log View Assist EVF Curve B (0x4167ECF0[1]) */
#define Z52_VA_CB_WORD_VA        0x0A02F8DFA0ULL  /* Aligned u32 holding View Assist cache byte CB at byte 1 (0x0A02F8DFA1) */

/* Z5 II C1.20 verified SNOR-persisted settings word (item 0x0F0B; bits 0..7 stock, 8..31 patch) */
#define Z52_PERSIST_WORD_VA      0x0A03EA2374ULL

/* Z5 II C1.20 verified NCTG metadata descriptor table function pointer slots (.data) */
#define Z52_NCTG_TONE_TAG_PTR_VA 0x0A02987DB0ULL  /* desc[17]+0x18, stock 0x406DB6DC */
#define Z52_NCTG_PC_NAME_PTR_VA  0x0A02988770ULL  /* desc[56]+0x18, stock 0x406DC41C */

#define Z52_LOG_STATE_OFF        0x0100u  /* Inside Z52_STATE_RAM_VA */
#define Z52_LOG_BACKUP_OFF       0x0200u  /* Stock .data backup (~1.4 KB) */

#define Z52_LOG_MAGIC            0x5A35324Cu  /* "Z52L" */
#define Z52_LOG_VERSION          2u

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
    uint32_t persist_loaded;   /* +0x20: 1 once SNOR-persisted word has been synced */
    uint32_t persist_saves;    /* +0x24: number of SNOR save requests issued */
    uint32_t nctg_tag_count;   /* +0x28: number of NCTG tone-tag overrides applied */
    uint32_t nctg_name_count;  /* +0x2C: number of NCTG picture-control name overrides applied */
} z52_log_state_t;

typedef struct z52_log_backup {
    int16_t  m1_nlog[9];
    uint16_t rgb15[3 * 229];
    uint16_t nlg12[229];
    int16_t  m2_nlog[9];
    int16_t  cpxs[32 * 6];
    uint8_t  va_mat_lcd[24];
    uint8_t  va_mat_evf[24];
    uint8_t  va_curb_lcd[128];
    uint8_t  va_curb_evf[128];
} z52_log_backup_t;

static inline volatile z52_log_state_t *z52_log_state(void) {
    return (volatile z52_log_state_t *)(uintptr_t)(Z52_STATE_RAM_VA + Z52_LOG_STATE_OFF);
}

static inline z52_log_backup_t *z52_log_backup(void) {
    return (z52_log_backup_t *)(uintptr_t)(Z52_STATE_RAM_VA + Z52_LOG_BACKUP_OFF);
}

void z52_log_tick(void);
void z52_log_sync_from_persist(void);
void z52_log_persist_save(uint32_t mode);

#endif /* Z52_LOG_H */
