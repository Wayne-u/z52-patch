#include "photo_lut.h"
#include "photo_lut_tables.h"
#include "photo_lut_neutral.h"
#include "z52_pc_lut_icon.h"
#include "z52_disp_va.h"
#include "z52_isp_mipu.h"
#include "z52_mem.h"
#include "z52_osd.h"

/* Pure-RO Layer-3 Photo 3D LUT feature module: ZERO writable .data/.bss globals.
 *
 * Pure 2A Hardware Architecture (legacy v3 CPU JPEG tetrahedral bake removed):
 *   - Path A (Photo LiveView Preview, 0% CPU):
 *       Delegates to Layer-2 EXPEED 7 ISP MIPU_LV hardware driver (runtime/z52_isp_mipu.c),
 *       which fits the active 3D LUT once on slot change into M1 linear CMAT +
 *       3x65 post-gamma RGB65 + 32-sector CPXS HSL on MIPU_LV (0x15140000).
 *       NEVER touches lv->photo_lut_va (0% CPU pixel work).
 *   - Path B (Still Capture MIPU Main, 0% CPU):
 *       Applies the same fitted M1 + RGB65 + CPXS hardware grade on MIPU (0x15100000)
 *       via Still Frontend/Backend Stage 1 & Stage 2 hooks (0x40E62114/22B4 &
 *       0x40E7538C/5544), preserving full burst/C15/C30 speed and stock RAW/NEF.
 */

_Static_assert(Z52_PHOTO_LUT_COUNT == Z52_PHOTO_LUT_BUILTIN_COUNT, "Regenerate photo LUT tables");

static const char *const k_builtin_slot_names[Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "1: Slide 50",
    "2: Neg 400",
};

static const char *const k_builtin_slot_shorts[Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "Slide",
    "Neg",
};

static const char *const k_empty_slot_names[Z52_PHOTO_LUT_SLOTS - Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "3: (Empty)",
    "4: (Empty)",
    "5: (Empty)",
    "6: (Empty)",
    "7: (Empty)",
    "8: (Empty)",
};

static const char *const k_empty_slot_shorts[Z52_PHOTO_LUT_SLOTS - Z52_PHOTO_LUT_BUILTIN_COUNT] = {
    "S3",
    "S4",
    "S5",
    "S6",
    "S7",
    "S8",
};

static inline void photo_lut_dmb_ishst(void) {
#ifdef __aarch64__
    __asm__ volatile("dmb ishst" ::: "memory");
#else
    __atomic_thread_fence(__ATOMIC_RELEASE);
#endif
}

static void copy_str_vol(volatile char *dst, uint32_t cap, const char *src) {
    uint32_t i = 0u;
    if (src) {
        while (i + 1u < cap && src[i] != '\0') {
            dst[i] = src[i];
            i++;
        }
    }
    while (i < cap) {
        dst[i++] = '\0';
    }
}

static inline void photo_lut_reset_jpeg_dedup(volatile z52_photo_lut_state_t *st) {
    st->last_graded_y   = 0ULL;
    st->last_graded_uv  = 0ULL;
    st->jpeg_dedup_ttl  = 0u;
    st->jpeg_dedup_mode = 0u;
}

static void photo_lut_apply_slot_default(
    volatile z52_photo_lut_state_t *st, uint32_t slot, int compute_crc) {
    if (slot < 1u || slot > Z52_PHOTO_LUT_SLOTS) {
        return;
    }
    uint32_t idx = slot - 1u;
    uint32_t bit = 1u << idx;
    st->imported_mask &= ~bit;
    if (idx < Z52_PHOTO_LUT_BUILTIN_COUNT) {
        st->loaded_mask  |= bit;
        st->slot_src[idx] = Z52_LUT_SRC_BUILTIN;
        st->slot_crc[idx] = compute_crc
            ? z52_lut_crc32(k_z52_photo_v4_packs[idx] + Z52_ZLUT_V4_HDR_SIZE, Z52_ZLUT_V4_PAYLOAD_SIZE)
            : 0u;
        copy_str_vol(st->slot_names[idx], Z52_ZLUT_NAME_MAX, k_builtin_slot_names[idx]);
        copy_str_vol(st->slot_shorts[idx], Z52_ZLUT_SHORT_MAX, k_builtin_slot_shorts[idx]);
    } else {
        uint32_t eidx = idx - Z52_PHOTO_LUT_BUILTIN_COUNT;
        st->loaded_mask  &= ~bit;
        st->slot_src[idx] = Z52_LUT_SRC_NONE;
        st->slot_crc[idx] = 0u;
        copy_str_vol(st->slot_names[idx], Z52_ZLUT_NAME_MAX, k_empty_slot_names[eidx]);
        copy_str_vol(st->slot_shorts[idx], Z52_ZLUT_SHORT_MAX, k_empty_slot_shorts[eidx]);
    }
}

static void photo_lut_init_if_needed(volatile z52_photo_lut_state_t *st) {
    if (st->magic == Z52_PHOTO_LUT_MAGIC && st->version == Z52_PHOTO_LUT_VERSION) {
        return;
    }
    st->version           = Z52_PHOTO_LUT_VERSION;
    st->mode              = Z52_PHOTO_LUT_MODE_OFF;
    st->lv_frames         = 0u;
    st->jpeg_bakes        = 0u;
    st->last_w            = 0u;
    st->last_h            = 0u;
    st->menu_paused       = 0u;
    st->persist_loaded    = 0u;
    st->persist_saves     = 0u;
    st->osd_painted       = 0u;
    st->tick_div          = 0u;
    st->last_graded_y     = 0ULL;
    st->last_graded_uv    = 0ULL;
    st->jpeg_skips        = 0u;
    st->loaded_mask       = 0u;
    st->imported_mask     = 0u;
    st->scan_done         = 0u;
    st->rescan_req        = 0u;
    st->last_vfs_gen      = 0u;
    st->load_errors       = 0u;
    st->active_disp       = 0xFFFFFFFFu;
    st->last_mode         = Z52_PHOTO_LUT_MODE_OFF;
    st->jpeg_dedup_ttl    = 0u;
    st->jpeg_dedup_mode   = 0u;
    st->strength          = Z52_PHOTO_LUT_STRENGTH_100;
    st->last_strength     = Z52_PHOTO_LUT_STRENGTH_100;
    for (uint32_t s = 1u; s <= Z52_PHOTO_LUT_SLOTS; s++) {
        photo_lut_apply_slot_default(st, s, 0);
    }
    photo_lut_dmb_ishst();
    st->magic = Z52_PHOTO_LUT_MAGIC;
}

static inline uint32_t photo_lut_strength_to_persist(uint32_t s) {
    return (s <= Z52_PHOTO_LUT_STRENGTH_MAX) ? ((s + 1u) & 3u) : 0u;
}

static inline uint32_t photo_lut_strength_from_persist(uint32_t enc) {
    return (enc + 3u) & 3u;
}

static void photo_lut_sync_from_persist(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }

    int any_ok = 0;

    /* Primary persistence: SNOR Word 2 (0x0F20, 4-bit photo_lut 0..8) */
    uint16_t raw2 = 0u;
    if (z52_persist2_read_raw(&raw2)) {
        uint32_t m = ((uint32_t)raw2 >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK;
        if (m > Z52_PHOTO_LUT_MODE_MAX) {
            m = Z52_PHOTO_LUT_MODE_OFF;
        }
        st->mode     = m;
        st->tick_div = 0u;
        any_ok       = 1;
        if (m != Z52_PHOTO_LUT_MODE_OFF) {
            z52_gate_arm_from_menu();
        }
    }

    /* Strength persistence: SNOR Word 3 (0x0F2C, 2-bit: 0=100%, 1=25%, 2=50%, 3=75%) */
    uint16_t raw3 = 0u;
    if (z52_persist3_read_raw(&raw3)) {
        uint32_t enc = ((uint32_t)raw3 >> Z52_PERSIST3_LUT_STR_SHIFT) & Z52_PERSIST3_LUT_STR_MASK;
        uint32_t s   = photo_lut_strength_from_persist(enc);
        st->strength      = s;
        st->last_strength = s;
        st->tick_div      = 0u;
        any_ok            = 1;
    }

    if (any_ok) {
        st->persist_loaded = 1u;
        photo_lut_dmb_ishst();
    }
}

/* Scan all 8 Photo LUT slots from QSD2 / QSD1 / A:\ / B:\ into the fixed DRAM pool.
 * Corrupt/bad-CRC files increment load_errors and never overwrite a live slot. */
static void photo_lut_scan_slots(volatile z52_photo_lut_state_t *st) {
    uint32_t vfs_gen  = z52_lut_vfs_generation();
    int      any_busy = 0;

    for (uint32_t slot = 1u; slot <= Z52_PHOTO_LUT_SLOTS; slot++) {
        uint32_t idx = slot - 1u;
        uint32_t bit = 1u << idx;
        z52_lut_meta_t meta;
        int32_t rc = z52_lut_load_slot(Z52_LUT_KIND_PHOTO, slot, &meta);

        if (rc == Z52_LUT_OK) {
            char fmt_lbl[Z52_ZLUT_NAME_MAX];
            char fmt_short[Z52_ZLUT_SHORT_MAX];
            z52_lut_format_slot_label(
                slot,
                meta.has_name ? meta.name : NULL,
                meta.short_name,
                fmt_lbl,
                fmt_short);
            st->loaded_mask   |= bit;
            st->imported_mask |= bit;
            st->slot_crc[idx]  = meta.crc32;
            st->slot_src[idx]  = meta.source;
            copy_str_vol(st->slot_names[idx], Z52_ZLUT_NAME_MAX, fmt_lbl);
            copy_str_vol(st->slot_shorts[idx], Z52_ZLUT_SHORT_MAX, fmt_short);
        } else if (rc == Z52_LUT_ERR_BUSY) {
            any_busy = 1;
        } else if (rc == Z52_LUT_ERR_NOT_FOUND) {
            photo_lut_apply_slot_default(st, slot, 1);
        } else {
            /* Corrupt header, CRC mismatch, or read error: preserve any live slot */
            st->load_errors++;
            if ((st->loaded_mask & bit) == 0u) {
                photo_lut_apply_slot_default(st, slot, 1);
            } else if ((st->imported_mask & bit) == 0u &&
                       idx < Z52_PHOTO_LUT_BUILTIN_COUNT &&
                       st->slot_crc[idx] == 0u) {
                st->slot_crc[idx] = z52_lut_crc32(
                    k_z52_photo_v4_packs[idx] + Z52_ZLUT_V4_HDR_SIZE, Z52_ZLUT_V4_PAYLOAD_SIZE);
            }
        }
    }

    if (!any_busy) {
        st->last_vfs_gen = vfs_gen;
        st->scan_done    = 1u;
        st->rescan_req   = 0u;
    }
    st->tick_div = 0u;
    photo_lut_reset_jpeg_dedup(st);
    photo_lut_dmb_ishst();
}

static const uint8_t *photo_lut_get_v4_pack(volatile const z52_photo_lut_state_t *st, uint32_t mode) {
    if (mode < 1u || mode > Z52_PHOTO_LUT_SLOTS) {
        return NULL;
    }
    uint32_t idx = mode - 1u;
    uint32_t bit = 1u << idx;
    if ((st->loaded_mask & bit) == 0u) {
        return NULL;
    }
    if ((st->imported_mask & bit) != 0u) {
        return z52_lut_photo_slot_ptr(mode);
    }
    if (idx < Z52_PHOTO_LUT_BUILTIN_COUNT) {
        return k_z52_photo_v4_packs[idx];
    }
    return NULL;
}

static const z52_mipu_grade_t *photo_lut_get_grade(
    volatile const z52_photo_lut_state_t *st, uint32_t mode, uint32_t strength, uint32_t *out_base) {
    const uint8_t *pack = photo_lut_get_v4_pack(st, mode);
    if (!pack) {
        if (out_base) {
            *out_base = Z52_MIPU_BASE_STOCK;
        }
        return NULL;
    }
    if (out_base) {
        /* .ZPLUT v4 header offset +9: base_profile (1=Neutral native injection, 0/other=stock passthrough) */
        uint8_t bp = pack[Z52_ZLUT_V4_BASE_PROFILE_OFF];
        *out_base = (bp == Z52_ZLUT_BASE_NEUTRAL) ? Z52_MIPU_BASE_NEUTRAL : Z52_MIPU_BASE_STOCK;
    }
    uint32_t s = (strength <= Z52_PHOTO_LUT_STRENGTH_MAX) ? strength : Z52_PHOTO_LUT_STRENGTH_100;
    return (const z52_mipu_grade_t *)(uintptr_t)(pack + Z52_ZLUT_V4_HDR_SIZE + s * Z52_ZLUT_V4_GRADE_SIZE);
}

/* ---- Path A: 0%-CPU EXPEED 7 ISP MIPU_LV LiveView Control ---- */

void z52_photo_lut_tick(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();

    /* Expire same-shot JPEG PA dedup window on real tick boundary */
    if (st->jpeg_dedup_ttl > 0u) {
        uint32_t next_ttl = st->jpeg_dedup_ttl - 1u;
        st->jpeg_dedup_ttl = next_ttl;
        if (next_ttl == 0u) {
            photo_lut_reset_jpeg_dedup(st);
        }
    }

    /* Burst / C15 / C30 Pre-Capture batch consistency guard:
     * While BE_RECPC has in-flight still jobs (FW_STILL_BE_ACTIVE_CNT_VA > 0),
     * freeze slot rescan and grade/base-profile transitions so every frame in
     * the burst/pre-capture batch receives the exact same hardware grade. */
    volatile z52_lv_pipe_ctrl_t *lv = &z52_core_ram()->lv;
    /* 0%-CPU hardware architecture: NEVER engage CPU NV12 LiveView LUT path */
    lv->photo_lut_va = 0ULL;
    uint32_t be_active = *(volatile const uint32_t *)(uintptr_t)FW_STILL_BE_ACTIVE_CNT_VA;
    if (be_active > 0u) {
        st->lv_frames  = z52_isp_mipu_apply_count();
        st->jpeg_bakes = z52_isp_mipu_still_apply_count();
        return;
    }

    /* Defer boot SD probes while OFF, even after the loader arms the gate,
     * explicit rescan_req, or QSD2 VFS hot-reload */
    int did_rescan = 0;
    uint32_t vfs_gen = z52_lut_vfs_generation();
    if (st->rescan_req != 0u || vfs_gen != st->last_vfs_gen ||
        (!st->scan_done && st->mode >= 1u)) {
        photo_lut_scan_slots(st);
        did_rescan = 1;
    }

    uint32_t mode = st->mode;
    if (mode > Z52_PHOTO_LUT_MODE_MAX) {
        mode = Z52_PHOTO_LUT_MODE_OFF;
    }

    uint32_t strength = st->strength;
    if (strength > Z52_PHOTO_LUT_STRENGTH_MAX) {
        strength = Z52_PHOTO_LUT_STRENGTH_100;
    }

    if (mode != st->last_mode || strength != st->last_strength || did_rescan) {
        st->last_mode     = mode;
        st->last_strength = strength;
        st->tick_div      = 0u;
        lv->lut_gen++;
        photo_lut_reset_jpeg_dedup(st);
    }

    /* Gate EXPEED 7 ISP MIPU_LV + Still MIPU hardware grading to Photo mode (item 0x0003 == 0)
     * and non-Playback (disp_state != 2 && disp_state != 3) so Still Capture blackout stays
     * armed across BE_RECPC while Playback/Retouch & Video mode always restore stock. */
    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    uint32_t disp_state = *(volatile const uint32_t *)(uintptr_t)FW_DISP_VA_STATE_VA;
    uint32_t base_prof = Z52_MIPU_BASE_STOCK;
    const z52_mipu_grade_t *grade = photo_lut_get_grade(st, mode, strength, &base_prof);
    int active = z52_feature_enabled(Z52_FEAT_PHOTO_LUT) && (grade != NULL) &&
                 (shoot_mode == 0u) && (disp_state != 2u && disp_state != 3u);

    if (!active) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->menu_paused = 0u;
        st->osd_painted = 0u;
        return;
    }

    /* Publish host pre-fitted 800 B MIPU 2A grade + non-destructive base profile (0% CPU/frame) */
    uint32_t grade_key = (lv->lut_gen << 2) | (strength & 3u);
    if (base_prof == Z52_MIPU_BASE_NEUTRAL) {
        z52_isp_mipu_set_native_pc(k_z52_neutral_recipe, NULL);
    } else {
        z52_isp_mipu_set_native_pc(NULL, NULL);
    }
    z52_isp_mipu_set_base_profile(base_prof);
    z52_isp_mipu_set_grade(grade, grade_key, Z52_MIPU_SHOOT_PHOTO_ONLY);
    z52_core_ram()->osd.active_mask |= Z52_OSD_OWNER_PHOTO_LUT;
    st->menu_paused = 0u;
    st->osd_painted = 1u;
    st->active_disp = 1u;
    st->lv_frames   = z52_isp_mipu_apply_count();
    st->jpeg_bakes  = z52_isp_mipu_still_apply_count();
}

/* ---- Native Menu callbacks ---- */

uint32_t z52_photo_lut_menu_get(void) {
    photo_lut_sync_from_persist();
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    if (st->magic != Z52_PHOTO_LUT_MAGIC) {
        return Z52_PHOTO_LUT_MODE_OFF;
    }
    uint32_t m = st->mode;
    return (m <= Z52_PHOTO_LUT_MODE_MAX) ? m : Z52_PHOTO_LUT_MODE_OFF;
}

void z52_photo_lut_menu_pick(uint32_t mode) {
    if (mode > Z52_PHOTO_LUT_MODE_MAX) {
        mode = Z52_PHOTO_LUT_MODE_OFF;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    st->persist_loaded = 1u;
    st->mode           = mode;
    st->last_mode      = mode;
    st->tick_div       = 0u;
    z52_core_ram()->lv.lut_gen++;
    z52_core_ram()->lv.photo_lut_va = 0ULL;

    if (mode == Z52_PHOTO_LUT_MODE_OFF) {
        z52_isp_mipu_clear();
        z52_core_ram()->osd.active_mask &= ~Z52_OSD_OWNER_PHOTO_LUT;
        st->osd_painted = 0u;
    } else {
        z52_gate_arm_from_menu();
        uint32_t strength = st->strength;
        if (strength > Z52_PHOTO_LUT_STRENGTH_MAX) {
            strength = Z52_PHOTO_LUT_STRENGTH_100;
        }
        uint32_t base_prof = Z52_MIPU_BASE_STOCK;
        const z52_mipu_grade_t *grade = photo_lut_get_grade(st, mode, strength, &base_prof);
        if (grade != NULL) {
            /* Publish pre-fitted grade immediately while in menu so LiveView exit applies on frame 0 */
            uint32_t grade_key = (z52_core_ram()->lv.lut_gen << 2) | (strength & 3u);
            if (base_prof == Z52_MIPU_BASE_NEUTRAL) {
                z52_isp_mipu_set_native_pc(k_z52_neutral_recipe, NULL);
            } else {
                z52_isp_mipu_set_native_pc(NULL, NULL);
            }
            z52_isp_mipu_set_base_profile(base_prof);
            z52_isp_mipu_set_grade(grade, grade_key, Z52_MIPU_SHOOT_PHOTO_ONLY);
        } else {
            z52_isp_mipu_clear();
        }
    }
    photo_lut_reset_jpeg_dedup(st);
    photo_lut_dmb_ishst();

    z52_persist2_set_field(Z52_PERSIST2_PHOTO_LUT_SHIFT, Z52_PERSIST2_PHOTO_LUT_MASK, mode);
    st->persist_saves++;
}

void z52_photo_lut_menu_on_open(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    photo_lut_scan_slots(st);
}

const char *z52_photo_lut_menu_option_label(uint32_t idx) {
    if (idx == 0u) {
        return "OFF";
    }
    if (idx > Z52_PHOTO_LUT_SLOTS) {
        return NULL;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    const char *p = (const char *)(uintptr_t)&st->slot_names[idx - 1u][0];
    return (p[0] != '\0') ? p : NULL;
}

const char *z52_photo_lut_menu_short_label(uint32_t idx) {
    if (idx == 0u) {
        return "OFF";
    }
    if (idx > Z52_PHOTO_LUT_SLOTS) {
        return NULL;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    if (!st->scan_done || st->rescan_req != 0u || z52_lut_vfs_generation() != st->last_vfs_gen) {
        photo_lut_scan_slots(st);
    }
    const char *p = (const char *)(uintptr_t)&st->slot_shorts[idx - 1u][0];
    return (p[0] != '\0') ? p : NULL;
}

uint32_t z52_photo_lut_strength_menu_get(void) {
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    uint32_t s = st->strength;
    return (s <= Z52_PHOTO_LUT_STRENGTH_MAX) ? s : Z52_PHOTO_LUT_STRENGTH_100;
}

void z52_photo_lut_strength_menu_pick(uint32_t idx) {
    if (idx > Z52_PHOTO_LUT_STRENGTH_MAX) {
        idx = Z52_PHOTO_LUT_STRENGTH_100;
    }
    volatile z52_photo_lut_state_t *st = z52_photo_lut_state();
    photo_lut_init_if_needed(st);
    photo_lut_sync_from_persist();
    st->persist_loaded = 1u;
    st->strength       = idx;
    st->last_strength  = idx;
    st->tick_div       = 0u;
    z52_core_ram()->lv.lut_gen++;
    if (st->mode != Z52_PHOTO_LUT_MODE_OFF) {
        uint32_t base_prof = Z52_MIPU_BASE_STOCK;
        const z52_mipu_grade_t *grade = photo_lut_get_grade(st, st->mode, idx, &base_prof);
        if (grade != NULL) {
            uint32_t grade_key = (z52_core_ram()->lv.lut_gen << 2) | (idx & 3u);
            if (base_prof == Z52_MIPU_BASE_NEUTRAL) {
                z52_isp_mipu_set_native_pc(k_z52_neutral_recipe, NULL);
            } else {
                z52_isp_mipu_set_native_pc(NULL, NULL);
            }
            z52_isp_mipu_set_base_profile(base_prof);
            z52_isp_mipu_set_grade(grade, grade_key, Z52_MIPU_SHOOT_PHOTO_ONLY);
        }
    }
    photo_lut_dmb_ishst();
    z52_persist3_set_field(
        Z52_PERSIST3_LUT_STR_SHIFT,
        Z52_PERSIST3_LUT_STR_MASK,
        photo_lut_strength_to_persist(idx));
    st->persist_saves++;
}

/* The native picker also lists unpopulated card slots. Keep the last valid
 * selection when OK is pressed on an empty slot. */
void z52_photo_lut_select_slot(uint32_t row) {
    if (row > Z52_PHOTO_LUT_SLOTS) return;
    if (row && !(z52_photo_lut_state()->loaded_mask & (1u << (row - 1u)))) return;
    z52_photo_lut_menu_pick(row);
}

/* ---- LiveView HUD Picture Control -> [PC] LUT Icon Replacement (Slot 43) ---- */

void z52_photo_lut_png_asset_after(uint64_t *regs) {
    (void)regs;
    int32_t  idx    = -1;
    uint64_t idx_va = 0ULL;
    uint64_t out_va = 0ULL;
    z52_disp_va_png_get_captured(&idx, &idx_va, &out_va);
    if (!out_va || idx < 0 || idx > 0xFFFF) {
        return;
    }

    uint16_t uid = (uint16_t)idx;
    const uint16_t *sol_tbl = (const uint16_t *)(uintptr_t)FW_HUD_PC_SOLID_TBL_VA;
    const uint16_t *out_tbl = (const uint16_t *)(uintptr_t)FW_HUD_PC_OUTLINE_TBL_VA;
    int is_solid = 0;
    int is_outline = 0;
    for (uint32_t i = 0u; i < FW_HUD_PC_ICON_COUNT; i++) {
        if (sol_tbl[i] == uid) {
            is_solid = 1;
            break;
        }
        if (out_tbl[i] == uid) {
            is_outline = 1;
            break;
        }
    }
    if (!is_solid && !is_outline) {
        return;
    }

    /* Always bypass Nikon's decoded-PNG cache for Picture Control HUD icons so
     * toggling Photo LUT ON/OFF immediately swaps [PC] LUT <-> stock [PC] SD/NL. */
    if (idx_va) {
        *(volatile int32_t *)(uintptr_t)idx_va = -1;
    }

    uint32_t shoot_mode = *(volatile const uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA;
    if (shoot_mode != 0u) {
        return;
    }
    volatile z52_isp_mipu_ram_t *mipu = z52_isp_mipu_ram();
    if (mipu->magic != Z52_ISP_MIPU_MAGIC || mipu->active == 0u) {
        return;
    }

    const uint8_t *png = is_solid ? k_z52_png_pc_lut_solid : k_z52_png_pc_lut_outline;
    uint32_t       sz  = is_solid ? (uint32_t)sizeof(k_z52_png_pc_lut_solid)
                                  : (uint32_t)sizeof(k_z52_png_pc_lut_outline);
    *(volatile uint16_t *)(uintptr_t)(out_va + 0x00u) = FW_PNG_ASSET_FLAGS_GRAY8;
    *(volatile uint32_t *)(uintptr_t)(out_va + 0x04u) = sz;
    *(volatile uint64_t *)(uintptr_t)(out_va + 0x10u) = (uint64_t)(uintptr_t)png;
}
