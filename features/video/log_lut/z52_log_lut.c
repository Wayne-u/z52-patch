#include "z52_log_lut.h"
#include "z52_log_lut_tables.h"
#include "z52_disp_va.h"
#include "z52_gate.h"
#include "z52_osd.h"
#include "z52_persist.h"

/*
 * Layer 3 — Video Log LUT Feature Policy (Pure-RO, ZERO feature-to-feature coupling).
 *
 * All EXPEED 7 DISP hardware writes, stock backup/restore, owner/priority arbitration,
 * atomic CB cache invalidation, and one-shot 17^3 .ZLUT fitting live in Layer-2
 * runtime/z52_disp_va.{h,c}. All target addresses live in Layer-1 z52_disp_va_addrs.h.
 *
 * 100% Hardware DISP View Assist architecture (0% CPU, 60 FPS, 10-bit, 0 flicker):
 *   - NEVER sets lv->log_lut_va (no CPU pixel loop in z52_lv_pipe).
 *   - Slot 1 (Rec.709): engages EXPEED 7 Mode-1 View Assist using the active baseline
 *     registered with runtime/z52_disp_va (Stock N-Log / Multi-Log S-Log3 / Log3G10).
 *   - Slots 2..8 (Custom .ZLUT): fitted ONCE per load/select via z52_disp_va_fit_zlut()
 *     into slot tail cache (+0x3C00), applied to Mode-1 in Video Log or Mode-0 in Video SDR.
 */

static void copy_cstr_to_vol(volatile char *dst, const char *src, uint32_t cap) {
    if (cap == 0u) {
        return;
    }
    uint32_t i = 0u;
    if (src) {
        while (src[i] != '\0' && i < cap - 1u) {
            dst[i] = src[i];
            i++;
        }
    }
    while (i < cap) {
        dst[i++] = '\0';
    }
}

static void log_lut_set_empty_slot(volatile z52_log_lut_state_t *st, uint32_t slot) {
    if (slot < Z52_LUT_VIDEO_SLOT_MIN || slot > Z52_LUT_VIDEO_SLOT_MAX) {
        return;
    }
    uint32_t idx = slot - 1u;
    uint32_t bit = 1u << idx;
    st->loaded_mask   &= ~bit;
    st->imported_mask &= ~bit;
    st->slot_crc[idx]  = 0u;
    st->slot_src[idx]  = Z52_LUT_SRC_NONE;

    z52_va_bundle_t *cache = z52_disp_va_slot_cache(Z52_LUT_KIND_VIDEO, slot);
    if (cache) {
        cache->magic = 0u;
        cache->crc32 = 0u;
    }

    char lbl[Z52_ZLUT_NAME_MAX];
    char shrt[Z52_ZLUT_SHORT_MAX];
    lbl[0] = (char)('0' + slot);
    lbl[1] = ':';
    lbl[2] = ' ';
    lbl[3] = 'E';
    lbl[4] = 'm';
    lbl[5] = 'p';
    lbl[6] = 't';
    lbl[7] = 'y';
    lbl[8] = '\0';

    shrt[0] = 'S';
    shrt[1] = (char)('0' + slot);
    shrt[2] = '\0';

    copy_cstr_to_vol(st->slot_names[idx], lbl, Z52_ZLUT_NAME_MAX);
    copy_cstr_to_vol(st->slot_shorts[idx], shrt, Z52_ZLUT_SHORT_MAX);
}

static void log_lut_init_if_needed(volatile z52_log_lut_state_t *st) {
    if (st->magic == Z52_LOG_LUT_MAGIC && st->version == Z52_LOG_LUT_VERSION) {
        return;
    }

    volatile uint8_t *raw = (volatile uint8_t *)st;
    for (uint32_t i = 0u; i < sizeof(z52_log_lut_state_t); i++) {
        raw[i] = 0u;
    }

    st->version     = Z52_LOG_LUT_VERSION;
    st->mode        = Z52_LOG_LUT_MODE_OFF;
    st->active_disp = 0xFFFFFFFFu;
    st->last_mode   = Z52_LOG_LUT_MODE_OFF;
    st->hw_va_mode  = Z52_LOG_LUT_HW_VA_NONE;

    /* Slot 1: built-in Rec.709 (always available, never overwritten by SD) */
    st->loaded_mask = 1u;
    st->slot_src[0] = Z52_LUT_SRC_BUILTIN;
    st->slot_crc[0] = z52_lut_crc32(k_z52_log_lut_slot1_rec709, Z52_ZLUT_TABLE_BYTES);
    copy_cstr_to_vol(st->slot_names[0], "1: Rec.709", Z52_ZLUT_NAME_MAX);
    copy_cstr_to_vol(st->slot_shorts[0], "709", Z52_ZLUT_SHORT_MAX);

    /* Slots 2..8: empty until user imports Z52/LUTS/VIDEO/LUT02..08.ZLUT or QSD2 */
    for (uint32_t slot = Z52_LUT_VIDEO_SLOT_MIN; slot <= Z52_LUT_VIDEO_SLOT_MAX; slot++) {
        log_lut_set_empty_slot(st, slot);
    }

    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_LOG_LUT_MAGIC;
}

static void log_lut_sync_from_persist(volatile z52_log_lut_state_t *st) {
    if (st->persist_loaded != 0u) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist2_read_raw(&raw)) {
        uint32_t saved = ((uint32_t)raw >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK;
        if (saved > Z52_LOG_LUT_MODE_MAX) {
            saved = Z52_LOG_LUT_MODE_OFF;
        }
        st->persist_loaded = 1u;
        st->mode           = saved;
        __asm__ volatile("dmb ishst" ::: "memory");
        if (saved != Z52_LOG_LUT_MODE_OFF) {
            z52_gate_arm_from_menu();
        }
    }
}

/* Query active Mode-1 baseline tag (0=N-Log, 1=S-Log3, 2=Log3G10) via Layer-2 DISP VA driver */
static uint32_t log_lut_active_log_curve(void) {
    uint32_t tag = z52_disp_va_get_baseline_tag();
    return (tag < Z52_LOG_LUT_CURVE_CNT) ? tag : 0u;
}

static const uint8_t *log_lut_slot1_table(uint32_t curve) {
    return k_z52_log_lut_slot1_curves[(curve < Z52_LOG_LUT_CURVE_CNT) ? curve : 0u];
}

static void log_lut_update_active_va(volatile z52_log_lut_state_t *st) {
    uint32_t mode = st->mode;
    if (mode == Z52_LOG_LUT_MODE_REC709) {
        const uint8_t *tbl = log_lut_slot1_table(log_lut_active_log_curve());
        st->sd_lut_va = (uint64_t)(uintptr_t)tbl;
    } else if (mode >= Z52_LUT_VIDEO_SLOT_MIN && mode <= Z52_LUT_VIDEO_SLOT_MAX &&
               (st->loaded_mask & (1u << (mode - 1u))) != 0u) {
        st->sd_lut_va = (uint64_t)(uintptr_t)z52_lut_video_slot_ptr(mode);
    } else {
        st->sd_lut_va = 0ULL;
    }
}

/* Scan user Slots 2..8 via shared runtime/z52_lut_io.h (QSD2 -> QSD1 -> A:\ -> B:\). */
static void log_lut_scan_slots(volatile z52_log_lut_state_t *st) {
    uint32_t vfs_gen = z52_lut_vfs_generation();
    uint32_t retry_busy = 0u;

    st->rescan_req   = 0u;
    st->last_vfs_gen = vfs_gen;

    for (uint32_t slot = Z52_LUT_VIDEO_SLOT_MIN; slot <= Z52_LUT_VIDEO_SLOT_MAX; slot++) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        z52_lut_meta_t meta;
        int32_t rc = z52_lut_load_slot(Z52_LUT_KIND_VIDEO, slot, &meta);

        if (rc == Z52_LUT_OK) {
            char lbl[Z52_ZLUT_NAME_MAX];
            char shrt[Z52_ZLUT_SHORT_MAX];
            z52_lut_format_slot_label(
                slot,
                meta.has_name ? meta.name : NULL,
                meta.short_name,
                lbl,
                shrt
            );
            st->loaded_mask   |= bit;
            st->imported_mask |= bit;
            st->slot_crc[idx]  = meta.crc32;
            st->slot_src[idx]  = meta.source;
            copy_cstr_to_vol(st->slot_names[idx], lbl, Z52_ZLUT_NAME_MAX);
            copy_cstr_to_vol(st->slot_shorts[idx], shrt, Z52_ZLUT_SHORT_MAX);
        } else if (rc == Z52_LUT_ERR_NOT_FOUND) {
            log_lut_set_empty_slot(st, slot);
        } else if (rc == Z52_LUT_ERR_BUSY) {
            retry_busy = 1u;
        } else {
            st->load_errors++;
            if ((st->imported_mask & bit) == 0u) {
                log_lut_set_empty_slot(st, slot);
            }
        }
    }

    st->scan_done      = 1u;
    st->sd_probe_done  = 1u;
    st->sd_slot_loaded = (st->imported_mask != 0u) ? 1u : 0u;
    if (retry_busy) {
        st->rescan_req = 1u;
    }
    log_lut_update_active_va(st);
    __asm__ volatile("dmb ishst" ::: "memory");
}

/* Ensure custom slot 2..8 has a current fitted EXPEED 7 hardware View Assist bundle. */
static const z52_va_bundle_t *log_lut_ensure_fitted(volatile z52_log_lut_state_t *st, uint32_t slot) {
    if (slot < Z52_LUT_VIDEO_SLOT_MIN || slot > Z52_LUT_VIDEO_SLOT_MAX) {
        return NULL;
    }
    const uint8_t *tbl = z52_lut_video_slot_ptr(slot);
    z52_va_bundle_t *cache = z52_disp_va_slot_cache(Z52_LUT_KIND_VIDEO, slot);
    if (!tbl || !cache) {
        return NULL;
    }
    uint32_t crc = st->slot_crc[slot - 1u];
    if (cache->magic != Z52_VA_SLOT_CACHE_MAGIC || cache->crc32 != crc) {
        z52_disp_va_fit_zlut(tbl, crc, cache);
        st->fit_count++;
    }
    return cache;
}

/* Tear down any active hardware View Assist override cleanly via Layer-2 driver. */
static void log_lut_hw_va_teardown(volatile z52_log_lut_state_t *st, int release_g14) {
    uint32_t prev = st->hw_va_mode;
    if (prev == Z52_LOG_LUT_HW_VA_M1_CUSTOM) {
        z52_disp_va_clear_m1_custom();
        st->hw_va_uploads++;
    } else if (prev == Z52_LOG_LUT_HW_VA_M0_CUSTOM) {
        z52_disp_va_clear_m0_custom(Z52_DISP_VA_M0_OWNER_VIDEO_SDR);
        st->hw_va_uploads++;
    }

    if (release_g14 && st->g14_auto_on != 0u) {
        if (st->force_preview == 0u &&
            *(volatile const uint8_t *)(uintptr_t)FW_VA_G14_ITEM_VA != 0u) {
            fw_prop_set(FW_PROP_VIEW_ASSIST_G14, 0u);
        }
        st->g14_auto_on = 0u;
    }

    st->hw_va_mode  = Z52_LOG_LUT_HW_VA_NONE;
    st->hw_va_slot  = 0u;
    st->hw_va_crc   = 0u;
    st->osd_painted = 0u;
}

static uint32_t compute_target_hw_va(
    volatile z52_log_lut_state_t *st,
    uint32_t mode,
    uint32_t fc_active,
    int *out_release_g14) {
    *out_release_g14 = 0;

    if (!z52_feature_enabled(Z52_FEAT_LOG_LUT) || mode == Z52_LOG_LUT_MODE_OFF) {
        *out_release_g14 = 1;
        return Z52_LOG_LUT_HW_VA_NONE;
    }

    if (fc_active != 0u) {
        *out_release_g14 = 1;
        return Z52_LOG_LUT_HW_VA_NONE;
    }

    int slot_usable = (mode == Z52_LOG_LUT_MODE_REC709) ||
                      (mode >= Z52_LUT_VIDEO_SLOT_MIN && mode <= Z52_LUT_VIDEO_SLOT_MAX &&
                       (st->loaded_mask & (1u << (mode - 1u))) != 0u);
    if (!slot_usable) {
        *out_release_g14 = 1;
        return Z52_LOG_LUT_HW_VA_NONE;
    }

    if (st->force_preview != 0u) {
        return (mode == Z52_LOG_LUT_MODE_REC709)
            ? Z52_LOG_LUT_HW_VA_M1_SLOT1
            : Z52_LOG_LUT_HW_VA_M1_CUSTOM;
    }

    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    uint8_t  hdr_flag   = *(volatile const uint8_t  *)(uintptr_t)FW_DISP_VA_HDR_VA;
    if (shoot_mode != 1u || disp_state > 1u || hdr_flag != 0u) {
        return Z52_LOG_LUT_HW_VA_NONE;
    }

    uint32_t va_mode = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_MODE_VA;
    if (z52_disp_va_is_video_nlog_tone() != 0u || va_mode == 1u) {
        return (mode == Z52_LOG_LUT_MODE_REC709)
            ? Z52_LOG_LUT_HW_VA_M1_SLOT1
            : Z52_LOG_LUT_HW_VA_M1_CUSTOM;
    }

    if (mode >= Z52_LUT_VIDEO_SLOT_MIN && va_mode == 0u) {
        return Z52_LOG_LUT_HW_VA_M0_CUSTOM;
    }

    return Z52_LOG_LUT_HW_VA_NONE;
}

void z52_log_lut_tick(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);

    /* Strictly 0% CPU LiveView: NEVER engage CPU pixel grading or OSD overlay */
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    lv->log_lut_va = 0ULL;
    z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_LOG_LUT;
    st->lv_frames = 0u;
    st->tick_div  = 0u;

    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (st->rescan_req != 0u || vfs_gen != st->last_vfs_gen ||
        (st->scan_done == 0u && (z52_is_armed() || st->mode >= Z52_LUT_VIDEO_SLOT_MIN))) {
        log_lut_scan_slots(st);
    }

    uint32_t mode = st->mode;
    if (mode > Z52_LOG_LUT_MODE_MAX) {
        mode = Z52_LOG_LUT_MODE_OFF;
        st->mode = mode;
    }
    if (mode != st->last_mode) {
        st->last_mode = mode;
        log_lut_update_active_va(st);
    }

    uint32_t cur_curve = log_lut_active_log_curve();
    int curve_changed = 0;
    if (cur_curve != st->last_log_curve) {
        st->last_log_curve = cur_curve;
        st->slot_crc[0]    = z52_lut_crc32(log_lut_slot1_table(cur_curve), Z52_ZLUT_TABLE_BYTES);
        log_lut_update_active_va(st);
        curve_changed = 1;
    }

    uint32_t fc_active = ((z52_core_ram()->osd.active_mask & Z52_OSD_OWNER_FC) != 0u ||
                          lv->fc_lut_va != 0ULL) ? 1u : 0u;
    int release_g14 = 0;
    uint32_t target = compute_target_hw_va(st, mode, fc_active, &release_g14);

    if (target == Z52_LOG_LUT_HW_VA_NONE) {
        if (st->hw_va_mode != Z52_LOG_LUT_HW_VA_NONE || (release_g14 && st->g14_auto_on != 0u)) {
            log_lut_hw_va_teardown(st, release_g14);
        }
        st->menu_paused = fc_active;
        st->osd_painted = 0u;
        return;
    }

    uint32_t desired_crc = (mode >= 1u && mode <= Z52_LOG_LUT_SLOT_COUNT)
        ? st->slot_crc[mode - 1u] : 0u;

    /* Steady-state fast path: zero DRAM writes, zero fitting, zero CB churn */
    if (target == st->hw_va_mode &&
        mode == st->hw_va_slot &&
        desired_crc == st->hw_va_crc &&
        !(target == Z52_LOG_LUT_HW_VA_M1_SLOT1 && curve_changed)) {
        st->menu_paused = 0u;
        st->osd_painted = 1u;
        return;
    }

    /* Cleanly release previous domain when switching between Mode-1 and Mode-0 */
    if (st->hw_va_mode == Z52_LOG_LUT_HW_VA_M1_CUSTOM && target != Z52_LOG_LUT_HW_VA_M1_CUSTOM) {
        z52_disp_va_clear_m1_custom();
        st->hw_va_uploads++;
    } else if (st->hw_va_mode == Z52_LOG_LUT_HW_VA_M0_CUSTOM && target != Z52_LOG_LUT_HW_VA_M0_CUSTOM) {
        z52_disp_va_clear_m0_custom(Z52_DISP_VA_M0_OWNER_VIDEO_SDR);
        st->hw_va_uploads++;
    }

    if (target == Z52_LOG_LUT_HW_VA_M1_SLOT1) {
        z52_disp_va_clear_m1_custom();
        st->hw_va_uploads++;
        if (st->force_preview == 0u &&
            *(volatile const uint8_t *)(uintptr_t)FW_VA_G14_ITEM_VA == 0u) {
            fw_prop_set(FW_PROP_VIEW_ASSIST_G14, 1u);
            st->g14_auto_on = 1u;
        }
    } else if (target == Z52_LOG_LUT_HW_VA_M1_CUSTOM) {
        const z52_va_bundle_t *fit = log_lut_ensure_fitted(st, mode);
        if (!fit) {
            log_lut_hw_va_teardown(st, 1);
            return;
        }
        z52_disp_va_set_m1_custom(fit);
        st->hw_va_uploads++;
        if (st->force_preview == 0u &&
            *(volatile const uint8_t *)(uintptr_t)FW_VA_G14_ITEM_VA == 0u) {
            fw_prop_set(FW_PROP_VIEW_ASSIST_G14, 1u);
            st->g14_auto_on = 1u;
        }
    } else if (target == Z52_LOG_LUT_HW_VA_M0_CUSTOM) {
        const z52_va_bundle_t *fit = log_lut_ensure_fitted(st, mode);
        if (!fit) {
            log_lut_hw_va_teardown(st, 0);
            return;
        }
        z52_disp_va_set_m0_custom(Z52_DISP_VA_M0_OWNER_VIDEO_SDR, fit);
        st->hw_va_uploads++;
    }

    st->hw_va_mode  = target;
    st->hw_va_slot  = mode;
    st->hw_va_crc   = desired_crc;
    st->menu_paused = 0u;
    st->osd_painted = 1u;
    st->active_disp = 1u;
}

/* ---- Native Video Recording Menu callbacks (registered via MenuItemSpec) ---- */

uint32_t z52_log_lut_menu_get(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    uint32_t m = st->mode;
    return (m <= Z52_LOG_LUT_MODE_MAX) ? m : Z52_LOG_LUT_MODE_OFF;
}

void z52_log_lut_menu_pick(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (idx > Z52_LOG_LUT_MODE_MAX) {
        idx = Z52_LOG_LUT_MODE_OFF;
    }
    st->persist_loaded = 1u;
    st->mode           = idx;
    log_lut_update_active_va(st);
    z52_core_ram()->lv.log_lut_va = 0ULL;
    z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_LOG_LUT;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (idx != Z52_LOG_LUT_MODE_OFF) {
        z52_gate_arm_from_menu();
    } else {
        log_lut_hw_va_teardown(st, 1);
    }

    z52_persist2_set_field(Z52_PERSIST2_LOG_LUT_SHIFT, Z52_PERSIST2_LOG_LUT_MASK, idx);
    st->persist_saves++;
}

void z52_log_lut_menu_open(void) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    log_lut_scan_slots(st);
}

const char *z52_log_lut_menu_option_label(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    if (idx == 0u) {
        return "OFF";
    }
    if (idx >= 1u && idx <= Z52_LOG_LUT_SLOT_COUNT) {
        return (const char *)(uintptr_t)&st->slot_names[idx - 1u][0];
    }
    return "OFF";
}

const char *z52_log_lut_menu_short_label(uint32_t idx) {
    volatile z52_log_lut_state_t *st = z52_log_lut_state();
    log_lut_init_if_needed(st);
    log_lut_sync_from_persist(st);
    if (st->scan_done == 0u && idx >= Z52_LUT_VIDEO_SLOT_MIN && idx <= Z52_LUT_VIDEO_SLOT_MAX) {
        log_lut_scan_slots(st);
    }
    if (idx == 0u) {
        return "OFF";
    }
    if (idx >= 1u && idx <= Z52_LOG_LUT_SLOT_COUNT) {
        return (const char *)(uintptr_t)&st->slot_shorts[idx - 1u][0];
    }
    return "OFF";
}
