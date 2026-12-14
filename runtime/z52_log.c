#include "z52_log.h"
#include "z52_log_tables.h"

static void copy_i16(volatile int16_t *dst, const int16_t *src, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        dst[i] = src[i];
    }
}

static void copy_i16_from_vol(int16_t *dst, volatile const int16_t *src, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        dst[i] = src[i];
    }
}

static void copy_u16(volatile uint16_t *dst, const uint16_t *src, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        dst[i] = src[i];
    }
}

static void copy_u16_from_vol(uint16_t *dst, volatile const uint16_t *src, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        dst[i] = src[i];
    }
}

static void z52_log_backup_stock(void) {
    z52_log_backup_t *bk = z52_log_backup();
    copy_i16_from_vol(bk->m1_slot1, (volatile const int16_t *)(uintptr_t)Z52_DATA_M1_SLOT1_VA, 9u);
    copy_i16_from_vol(bk->m1_slot2, (volatile const int16_t *)(uintptr_t)Z52_DATA_M1_SLOT2_VA, 9u);
    copy_u16_from_vol(bk->rgb15,    (volatile const uint16_t *)(uintptr_t)Z52_DATA_RGB15_NLOG_VA, 229u);
    copy_u16_from_vol(bk->nlg12,    (volatile const uint16_t *)(uintptr_t)Z52_DATA_NLG12_NLOG_VA, 229u);
    copy_i16_from_vol(bk->m2_slot1, (volatile const int16_t *)(uintptr_t)Z52_DATA_M2_SLOT1_VA, 9u);
    copy_i16_from_vol(bk->m2_slot2, (volatile const int16_t *)(uintptr_t)Z52_DATA_M2_SLOT2_VA, 9u);
    copy_i16_from_vol(bk->cpxs,     (volatile const int16_t *)(uintptr_t)Z52_DATA_CPXS_VA, 32u * 6u);
}

static void z52_log_restore_stock(void) {
    const z52_log_backup_t *bk = z52_log_backup();
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M1_SLOT1_VA,   bk->m1_slot1, 9u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M1_SLOT2_VA,   bk->m1_slot2, 9u);
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_RGB15_NLOG_VA, bk->rgb15,    229u);
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_NLG12_NLOG_VA, bk->nlg12,    229u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M2_SLOT1_VA,   bk->m2_slot1, 9u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M2_SLOT2_VA,   bk->m2_slot2, 9u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_CPXS_VA,       bk->cpxs,     32u * 6u);
    __asm__ volatile("dmb ishst" ::: "memory");
}

static void z52_log_apply_custom(uint32_t mode) {
    const int16_t  *m1    = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_m1_slog3    : k_z52_m1_log3g10;
    const uint16_t *rgb15 = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_slog3_rgb15 : k_z52_log3g10_rgb15;
    const uint16_t *nlg12 = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_slog3_nlg12 : k_z52_log3g10_nlg12;

    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M1_SLOT1_VA,    m1,    9u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M1_SLOT2_VA,    m1,    9u);
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_RGB15_NLOG_VA, rgb15, 229u);
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_NLG12_NLOG_VA, nlg12, 229u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M2_SLOT1_VA,    k_z52_m2_bt709, 9u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M2_SLOT2_VA,    k_z52_m2_bt709, 9u);

    volatile int16_t *cpxs = (volatile int16_t *)(uintptr_t)Z52_DATA_CPXS_VA;
    for (uint32_t node = 0; node < 32u; node++) {
        for (uint32_t k = 0; k < 6u; k++) {
            cpxs[node * 6u + k] = k_z52_cpxs_const[k];
        }
    }
    __asm__ volatile("dmb ishst" ::: "memory");
}

void z52_log_tick(void) {
    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC) {
        st->version          = Z52_LOG_VERSION;
        st->requested_mode   = Z52_LOG_MODE_NLOG;
        st->applied_mode     = Z52_LOG_MODE_NLOG;
        st->view_assist_mode = Z52_LOG_MODE_NLOG;
        st->backup_ready     = 0u;
        st->apply_count      = 0u;
        st->restore_count    = 0u;
        __asm__ volatile("dmb ishst" ::: "memory");
        st->magic = Z52_LOG_MAGIC;
    }

    uint32_t target = Z52_LOG_MODE_NLOG;
    if (z52_feature_enabled(Z52_FEAT_LOG_CURVES)) {
        uint32_t req = st->requested_mode;
        if (req == Z52_LOG_MODE_SLOG3 || req == Z52_LOG_MODE_LOG3G10) {
            target = req;
        }
    }

    if (target == st->applied_mode) {
        return;
    }

    if (target == Z52_LOG_MODE_NLOG) {
        if (st->backup_ready) {
            z52_log_restore_stock();
            st->restore_count++;
        }
        st->applied_mode     = Z52_LOG_MODE_NLOG;
        st->view_assist_mode = Z52_LOG_MODE_NLOG;
        return;
    }

    if (!st->backup_ready) {
        z52_log_backup_stock();
        st->backup_ready = 1u;
    }
    z52_log_apply_custom(target);
    st->applied_mode     = target;
    st->view_assist_mode = target;
    st->apply_count++;
}

/* Override weak hook in z52_gate.c so z52_gate_poll() automatically drives z52_log_tick() */
void z52_modules_tick(void) {
    z52_log_tick();
}
