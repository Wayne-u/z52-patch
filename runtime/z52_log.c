#include "z52_log.h"
#include "z52_log_tables.h"

/* Stock Z5 II C1.20 settings-save trigger & NCTG metadata writers */
extern void original_40fe721c(void); /* stock_save_request: sets bit 0x1000 -> calls 0x40fe6a64(0) SNOR flush */
extern uint64_t original_406db6dc(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7); /* NCTG desc[17] tone tag */
extern uint64_t original_406dc41c(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7); /* NCTG desc[56] picture-control name */

/* ---- SNOR persistence (upper 24 bits of item 0x0F0B at 0x0A03EA2374) ---- */
static uint32_t z52_crc8_16(uint32_t payload) {
    uint32_t crc = 0u;
    for (uint32_t i = 0u; i < 2u; i++) {
        crc ^= (payload >> (i * 8u)) & 0xFFu;
        for (uint32_t b = 0u; b < 8u; b++) {
            crc = ((crc << 1u) ^ ((crc & 0x80u) ? 0x07u : 0u)) & 0xFFu;
        }
    }
    return crc;
}

/* Decode bits 8..31 of Z52_PERSIST_WORD_VA. Returns 1 if a valid Z52 record is present. */
static int z52_persist_decode(uint32_t word, uint32_t *out_mode) {
    if ((word >> 8u) == 0u) {
        return 0; /* Factory empty */
    }
    uint32_t payload = (word >> 8u) & 0xFFFFu;
    uint32_t chk     = (word >> 24u) & 0xFFu;
    if ((payload & 0xE000u) != 0xA000u) {
        return 0;
    }
    if (z52_crc8_16(payload) != chk) {
        return 0;
    }
    uint32_t mode = (payload >> 8u) & 0x3u;
    if (mode > Z52_LOG_MODE_LOG3G10) {
        return 0;
    }
    *out_mode = mode;
    return 1;
}

static uint32_t z52_persist_encode(uint32_t old_word, uint32_t mode) {
    uint32_t payload = 0xA000u | ((mode & 0x3u) << 8u);
    uint32_t chk     = z52_crc8_16(payload);
    return (old_word & 0xFFu) | (payload << 8u) | (chk << 24u);
}

static void z52_log_init_if_needed(volatile z52_log_state_t *st) {
    if (st->magic == Z52_LOG_MAGIC) {
        return;
    }
    st->version          = Z52_LOG_VERSION;
    st->requested_mode   = Z52_LOG_MODE_NLOG;
    st->applied_mode     = Z52_LOG_MODE_NLOG;
    st->view_assist_mode = Z52_LOG_MODE_NLOG;
    st->backup_ready     = 0u;
    st->apply_count      = 0u;
    st->restore_count    = 0u;
    st->persist_loaded   = 0u;
    st->persist_saves    = 0u;
    st->nctg_tag_count   = 0u;
    st->nctg_name_count  = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_LOG_MAGIC;
}

void z52_log_sync_from_persist(void) {
    volatile z52_log_state_t *st = z52_log_state();
    z52_log_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }
    uint32_t word = *(volatile const uint32_t *)(uintptr_t)Z52_PERSIST_WORD_VA;
    uint32_t mode = Z52_LOG_MODE_NLOG;
    if (z52_persist_decode(word, &mode)) {
        st->persist_loaded = 1u;
        st->requested_mode = mode;
        __asm__ volatile("dmb ishst" ::: "memory");
        if (mode != Z52_LOG_MODE_NLOG) {
            z52_gate_arm_from_menu();
        }
    }
}

void z52_log_persist_save(uint32_t mode) {
    volatile z52_log_state_t *st = z52_log_state();
    z52_log_init_if_needed(st);
    if (mode > Z52_LOG_MODE_LOG3G10) {
        mode = Z52_LOG_MODE_NLOG;
    }
    st->persist_loaded = 1u;

    /* Atomically update bits 8..31 while preserving Nikon's stock low byte (bits 0..7) */
    uint32_t *slot = (uint32_t *)(uintptr_t)Z52_PERSIST_WORD_VA;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t new_w = z52_persist_encode(old_w, mode);
        if (new_w == old_w) {
            break;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            break;
        }
    }
    st->persist_saves++;
    original_40fe721c(); /* Flush RAM settings block to SNOR_USER */
}

/* ---- .data colour pipeline helpers ---- */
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

static void copy_u8(volatile uint8_t *dst, const uint8_t *src, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        dst[i] = src[i];
    }
}

static void copy_u8_from_vol(uint8_t *dst, volatile const uint8_t *src, uint32_t count) {
    for (uint32_t i = 0; i < count; i++) {
        dst[i] = src[i];
    }
}

/* Force display driver to re-upload View Assist Matrix & Curve B on next refresh
 * by setting cached index byte VA_CB (0x0A02F8DFA1, byte 1 of aligned word) to 0xFF. */
static void z52_va_invalidate_cache(void) {
    uint32_t *slot = (uint32_t *)(uintptr_t)Z52_VA_CB_WORD_VA;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t new_w = (old_w & ~0xFF00u) | 0xFF00u;
        if (new_w == old_w) {
            break;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            break;
        }
    }
}

static void z52_log_backup_stock(void) {
    z52_log_backup_t *bk = z52_log_backup();
    copy_i16_from_vol(bk->m1_nlog,    (volatile const int16_t *)(uintptr_t)Z52_DATA_M1_NLOG_VA,     9u);
    copy_u16_from_vol(bk->rgb15,      (volatile const uint16_t *)(uintptr_t)Z52_DATA_RGB15_NLOG_VA, 3u * 229u);
    copy_u16_from_vol(bk->nlg12,      (volatile const uint16_t *)(uintptr_t)Z52_DATA_NLG12_NLOG_VA, 229u);
    copy_i16_from_vol(bk->m2_nlog,    (volatile const int16_t *)(uintptr_t)Z52_DATA_M2_NLOG_VA,     9u);
    copy_i16_from_vol(bk->cpxs,       (volatile const int16_t *)(uintptr_t)Z52_DATA_CPXS_VA,        32u * 6u);
    copy_u8_from_vol(bk->va_mat_lcd,  (volatile const uint8_t *)(uintptr_t)Z52_DATA_VA_MAT_LCD_VA,  24u);
    copy_u8_from_vol(bk->va_mat_evf,  (volatile const uint8_t *)(uintptr_t)Z52_DATA_VA_MAT_EVF_VA,  24u);
    copy_u8_from_vol(bk->va_curb_lcd, (volatile const uint8_t *)(uintptr_t)Z52_DATA_VA_CURB_LCD_VA, 128u);
    copy_u8_from_vol(bk->va_curb_evf, (volatile const uint8_t *)(uintptr_t)Z52_DATA_VA_CURB_EVF_VA, 128u);
}

static void z52_log_restore_stock(void) {
    const z52_log_backup_t *bk = z52_log_backup();
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M1_NLOG_VA,     bk->m1_nlog,    9u);
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_RGB15_NLOG_VA, bk->rgb15,      3u * 229u);
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_NLG12_NLOG_VA, bk->nlg12,      229u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M2_NLOG_VA,     bk->m2_nlog,    9u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_CPXS_VA,        bk->cpxs,       32u * 6u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_MAT_LCD_VA,   bk->va_mat_lcd, 24u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_MAT_EVF_VA,   bk->va_mat_evf, 24u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_CURB_LCD_VA,  bk->va_curb_lcd, 128u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_CURB_EVF_VA,  bk->va_curb_evf, 128u);
    __asm__ volatile("dmb ishst" ::: "memory");
    z52_va_invalidate_cache();
}

static void z52_log_apply_custom(uint32_t mode) {
    const int16_t  *m1       = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_m1_slog3           : k_z52_m1_log3g10;
    const uint16_t *rgb15    = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_slog3_rgb15        : k_z52_log3g10_rgb15;
    const uint16_t *nlg12    = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_slog3_nlg12        : k_z52_log3g10_nlg12;
    const uint8_t  *va_mlcd  = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_mat_slog3_lcd   : k_z52_va_mat_log3g10_lcd;
    const uint8_t  *va_mevf  = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_mat_slog3_evf   : k_z52_va_mat_log3g10_evf;
    const uint8_t  *va_blcd  = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_curb_slog3_lcd  : k_z52_va_curb_log3g10_lcd;
    const uint8_t  *va_bevf  = (mode == Z52_LOG_MODE_SLOG3) ? k_z52_va_curb_slog3_evf  : k_z52_va_curb_log3g10_evf;

    /* 1. Recording ISP pipeline: M1, 3x RGB15 (R/G/B), NLG12, M2, CPXS */
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M1_NLOG_VA, m1, 9u);
    for (uint32_t ch = 0u; ch < 3u; ch++) {
        copy_u16((volatile uint16_t *)(uintptr_t)(Z52_DATA_RGB15_NLOG_VA + ch * 0x1CAu), rgb15, 229u);
    }
    copy_u16((volatile uint16_t *)(uintptr_t)Z52_DATA_NLG12_NLOG_VA, nlg12, 229u);
    copy_i16((volatile int16_t *)(uintptr_t)Z52_DATA_M2_NLOG_VA,     k_z52_m2_bt709, 9u);

    volatile int16_t *cpxs = (volatile int16_t *)(uintptr_t)Z52_DATA_CPXS_VA;
    for (uint32_t node = 0; node < 32u; node++) {
        for (uint32_t k = 0; k < 6u; k++) {
            cpxs[node * 6u + k] = k_z52_cpxs_const[k];
        }
    }

    /* 2. View Assist display pipeline: LCD & EVF 24-B matrices + 128-B Curve B tables */
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_MAT_LCD_VA,  va_mlcd, 24u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_MAT_EVF_VA,  va_mevf, 24u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_CURB_LCD_VA, va_blcd, 128u);
    copy_u8((volatile uint8_t *)(uintptr_t)Z52_DATA_VA_CURB_EVF_VA, va_bevf, 128u);
    __asm__ volatile("dmb ishst" ::: "memory");
    z52_va_invalidate_cache();
}

void z52_log_tick(void) {
    volatile z52_log_state_t *st = z52_log_state();
    z52_log_init_if_needed(st);
    z52_log_sync_from_persist();

    uint32_t target = Z52_LOG_MODE_NLOG;
    if (z52_feature_enabled(Z52_FEAT_LOG_CURVES)) {
        uint32_t req = st->requested_mode;
        if (req == Z52_LOG_MODE_SLOG3 || req == Z52_LOG_MODE_LOG3G10) {
            target = req;
        }
    }

    if (target != st->applied_mode) {
        if (target == Z52_LOG_MODE_NLOG) {
            if (st->backup_ready) {
                z52_log_restore_stock();
                st->restore_count++;
            }
            st->applied_mode     = Z52_LOG_MODE_NLOG;
            st->view_assist_mode = Z52_LOG_MODE_NLOG;
        } else {
            if (!st->backup_ready) {
                z52_log_backup_stock();
                st->backup_ready = 1u;
            }
            z52_log_apply_custom(target);
            st->applied_mode     = target;
            st->view_assist_mode = target;
            st->apply_count++;
        }
    }
}

/* ---- NCTG colour metadata hooks (.data function pointers) ---- */

static uint32_t z52_log_active_mode(void) {
    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC || !z52_feature_enabled(Z52_FEAT_LOG_CURVES)) {
        return Z52_LOG_MODE_NLOG;
    }
    uint32_t m = st->applied_mode;
    return (m == Z52_LOG_MODE_SLOG3 || m == Z52_LOG_MODE_LOG3G10) ? m : Z52_LOG_MODE_NLOG;
}

/* NCTG Descriptor 17 (+0x18 at 0x0A02987DB0, stock 0x406DB6DC):
 * For non-RAW video (file class [a0+0x20] < 5) with N-Log tone tag (2),
 * replace tag 2 -> 1 when S-Log3 or Log3G10 is active so NLEs don't force N-Log LUT. */
uint64_t z52_nctg_tone_tag(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    uint64_t r = original_406db6dc(a0, a1, a2, a3, a4, a5, a6, a7);
    if (!a0 || !a1) {
        return r;
    }
    uint32_t mode = z52_log_active_mode();
    if (mode != Z52_LOG_MODE_NLOG) {
        volatile uint32_t *tag = (volatile uint32_t *)(uintptr_t)(a1 + 0xB0u);
        uint32_t file_class    = *(volatile const uint32_t *)(uintptr_t)(a0 + 0x20u);
        if (*tag == 2u && file_class < 5u) {
            *tag = 1u;
            z52_log_state()->nctg_tag_count++;
        }
    }
    return r;
}

/* NCTG Descriptor 56 (+0x18 at 0x0A02988770, stock 0x406DC41C):
 * Tag 0x2000023 picture-control name at [a1+0x358+8] (20 bytes NUL-padded).
 * For N-Log tone ([a0+0x30] == 2), write "S-LOG3" or "LOG3G10". */
uint64_t z52_nctg_pc_name(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    static const char k_nctg_names[2][8] = { "S-LOG3", "LOG3G10" };
    uint64_t r = original_406dc41c(a0, a1, a2, a3, a4, a5, a6, a7);
    if (!a0 || !a1) {
        return r;
    }
    uint32_t mode = z52_log_active_mode();
    if (mode != Z52_LOG_MODE_NLOG) {
        const volatile uint8_t *dsc = (const volatile uint8_t *)(uintptr_t)(a0 + 0x30u);
        uint32_t tone = (uint32_t)dsc[0] | ((uint32_t)dsc[1] << 8u) |
                        ((uint32_t)dsc[2] << 16u) | ((uint32_t)dsc[3] << 24u);
        if (tone == 2u) {
            volatile uint8_t *name = (volatile uint8_t *)(uintptr_t)(a1 + 0x360u);
            for (uint32_t i = 0u; i < 20u; i++) {
                name[i] = (i < 8u) ? (uint8_t)k_nctg_names[mode - 1u][i] : 0u;
            }
            z52_log_state()->nctg_name_count++;
        }
    }
    return r;
}

/* Override weak hook in z52_gate.c so z52_gate_poll() automatically drives z52_log_tick() */
void z52_modules_tick(void) {
    z52_log_tick();
}
