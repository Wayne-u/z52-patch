#ifndef Z52_FW_API_H
#define Z52_FW_API_H

#include <stdint.h>

/*
 * Nikon Z5 II (C1.20) verified firmware SDK.
 *
 * Function declarations below are resolved automatically by z52patch/linker.py
 * via firmware/z52_c120/symbols.py (FW_FUNCS), eliminating raw `original_<hex>`
 * addresses in runtime and feature C code.
 */

/* ---- Shared RW State RAM (linear DRAM alias of cave_primary tail) ---- */
#define Z52_STATE_RAM_VA          0x0A165F0000ULL
#define Z52_STATE_RAM_SIZE        0x10000u
#define Z52_EXT_RAM_VA            0x0A16580000ULL
#define Z52_EXT_RAM_SIZE          0x20000u        /* 128 KB extended feature RAM (zeroed in early_reset) */
#define Z52_UI_SHARED_RAM_VA      0x0A1659E000ULL /* Top 8 KB of ext RAM: Layer-2 UI kit & asset manager */
#define Z52_UI_SHARED_RAM_SIZE    0x02000u

/* ---- SNOR-persisted RAM settings words (1-byte-in-4-byte; bits 0..7 stock) ---- */
#define FW_PERSIST_WORD_VA        0x0A03EA2374ULL /* item 0x0F0B */
#define FW_PERSIST_WORD2_VA       0x0A03EA23C8ULL /* item 0x0F20 (N-RAW restore) */
#define FW_PERSIST_WORD3_VA       0x0A03EA23F8ULL /* item 0x0F2C (Photo FX, LUT strength, Shutter sound) */
#define FW_PERSIST_WORD4_VA       0x0A03EA2584ULL /* item 0x0F4B (16-slot Photo/Video LUT) */
/* Persist words must be u8 items (descriptor type 0, ldrb at 0x40FE9C18).
 * Never use 0x0F2D (0x0A03EA23FC) or 0x0F2E (0x0A03EA2400) — they are u32 video items. */
#ifndef FW_MOVIE_REC_STATE_VA
#define FW_MOVIE_REC_STATE_VA     0x0A03D1C07CULL /* >= 2 while movie recording is active */
#endif

/* ---- Native Menus & Domain-Isolated Leaf Sub-pages ---- */
#define FW_PHOTO_PAGE_VA          0x0A028D0780ULL
#define FW_SUB_PHOTO_PAGE_VA      0x0A028D3A20ULL /* Photo leaf sub-page 0x0BC */
#define FW_VIDEO_PAGE_VA          0x0A028C35D0ULL
#define FW_VFT_PAGE_VA            0x0A028C3990ULL /* Video file type 0x111 */
#define FW_FSFR_PAGE_VA           0x0A028C3A30ULL /* Frame size/frame rate 0x113 */
#define FW_SUB_PAGE_VA            0x0A028C3A80ULL /* Video leaf sub-page 0x114 */
#define FW_CUSTOM_LIST_PAGE_VA    0x0A028BAC50ULL /* Custom Settings a..g 0x18A */
#define FW_SUB_CUSTOM_PAGE_VA     0x0A028BE4E0ULL /* Custom Settings leaf sub-page 0x23F */
#define FW_SETUP_PAGE_VA          0x0A028CDBC0ULL
#define FW_CAMERA_SOUNDS_PAGE_VA  0x0A028CEF20ULL /* Setup -> Camera sounds 0x2D5 */
#define FW_SUB_SETUP_PAGE_VA      0x0A028CEFC0ULL /* Setup leaf sub-page 0x2D7 */
#define FW_CUSTOM_PAGE_VA         0x0A028C6230ULL

#define FW_SUB_ELEMENTS_VA        (FW_SUB_PAGE_VA + 0x08ULL)
#define FW_SUB_ITEMS_VA           (FW_SUB_PAGE_VA + 0x10ULL)
#define FW_SUB_EVENTS_VA          (FW_SUB_PAGE_VA + 0x18ULL)
#define FW_SUB_COUNT_VA           (FW_SUB_PAGE_VA + 0x20ULL)

#define FW_STOCK_SUB_ELEMENTS     0x43A998D0ULL
#define FW_STOCK_SUB_ITEMS        0x43A999E0ULL
#define FW_STOCK_SUB_EVENTS       0x43A99A38ULL
#define FW_SUB_HDR_CLEAN_LIST     0x80001008ULL   /* Full-height sidebar list layout */

#define FW_STYLE_WORDS_VA         0x0A03423738ULL /* 24 B per text slot, style idx at +16 */
#define FW_FONT_CACHE_VA          0x0A03425358ULL /* 16 B per font record */

#define FW_MENU_TITLE_WIDGET      0x07FBu
#define FW_MENU_SUBTITLE_WIDGET   0x06A2u         /* Frame size/frame rate (0x113) subtitle */
#define FW_MENU_VALUE_WIDGET      0x4B19u
#define FW_MENU_CHEVRON_WIDGET    0x4B1Au         /* Standard menu row trailing '>' chevron widget */
#define FW_MENU_BADGE_WIDGET      0x4B1Du         /* Custom Settings (0x18A) row left badge widget */
#define FW_LANG_EN                1u              /* English language index in 29-lang table */
#define FW_MENU_REF_LABEL_ID      1268u           /* "Video file type" native font reference */
#define FW_TEXT_STYLE_TITLE       3u
#define FW_TEXT_STYLE_LABEL       4u
#define FW_TEXT_STYLE_VALUE       0x46u           /* Native compact right-aligned row value style */

/* Clean list-page descriptor geometry copied from Video leaf sub-page 0x114
 * (+0x20: count|x=76|y=58|w=708, +0x28: h=480|x2=76|y2=58|w2=708, +0x30: h2=480).
 * Required because stock 0x0BC has 0x0 viewport rects and 0x23F/0x2D7 use shifted rects. */
#define FW_SUB_GEOM_CLEAN_20      0x02C4003A004C0000ULL
#define FW_SUB_GEOM_CLEAN_28      0x02C4003A004C01E0ULL
#define FW_SUB_GEOM_CLEAN_30      0x00000000000001E0ULL
#define FW_PROP_VIDEO_FILE_TYPE   0x06000F06u
#define FW_PROP_TONE_H265_MP4     0x06000F3Du
#define FW_PROP_TONE_H265_MOV     0x06000F3Eu
#define FW_PROP_NRAW_TONE_MODE    0x04000F4Cu
#define FW_PROP_TONE_RAW2         0x04000F4Du

/* ---- ISP N-Log colour pipeline (.data) ---- */
#define FW_DATA_M1_NLOG_VA        0x0A029C68E2ULL /* 9 x int16_t (Q10), row 2 */
#define FW_DATA_RGB15_NLOG_VA     0x0A029C6E84ULL /* 3 x 229 x uint16_t (R/G/B) */
#define FW_DATA_NLG12_NLOG_VA     0x0A029C82C0ULL /* 229 x uint16_t */
#define FW_DATA_NLG12_NLOG2_VA    0x0A02A10212ULL /* 229 x uint16_t (2nd ISP N-Log 12-bit copy @ 0x41103228) */
#define FW_DATA_M2_NLOG_VA        0x0A029CB52EULL /* 9 x int16_t (Q9), row 1 */
#define FW_DATA_CPXS_VA           0x0A029CBF20ULL /* 32 x 6 x int16_t (Q8) */

/* ---- View Assist display pipeline (.data IX=0 & IX=1 + cache invalidation word) ---- */
#define FW_DATA_VA_MAT_LCD_VA     0x0A02810BA0ULL /* 24 B (IX=0 LCD) */
#define FW_DATA_VA_MAT_EVF_VA     0x0A02810BB8ULL /* 24 B (IX=0 EVF) */
#define FW_DATA_VA_MAT_LCD1_VA    0x0A02810CA8ULL /* 24 B (IX=1 LCD) */
#define FW_DATA_VA_MAT_EVF1_VA    0x0A02810CC0ULL /* 24 B (IX=1 EVF) */
#define FW_DATA_VA_CURB_LCD_VA    0x0A02811938ULL /* 128 B (IX=0 LCD) */
#define FW_DATA_VA_CURB_EVF_VA    0x0A028119B8ULL /* 128 B (IX=0 EVF) */
#define FW_DATA_VA_CURB_LCD1_VA   0x0A02811E38ULL /* 128 B (IX=1 LCD) */
#define FW_DATA_VA_CURB_EVF1_VA   0x0A02811EB8ULL /* 128 B (IX=1 EVF) */
#define FW_VA_CB_WORD_VA          0x0A02F8DFA0ULL /* Cache byte CB at byte 1 (0x0A02F8DFA1) */
#define FW_DISP_DRV_DIM_VA        0x0A02F8E13CULL /* u32: w | (h << 16) */
#define FW_DISP_DRV_Y_STRIDE_VA   0x0A02F8E140ULL /* u16: Y plane byte stride */
#define FW_DISP_DRV_UV_STRIDE_VA  0x0A02F8E142ULL /* u16: UV plane byte stride */
#define FW_DISP_DRV_Y_OFF_VA      0x0A02F8E146ULL /* int16_t: Y row offset */
#define FW_DISP_VA_STATE_VA       0x0A02F8E154ULL
#define FW_DISP_VA_MODE_VA        0x0A02F8E158ULL
#define FW_DISP_VA_HDR_VA         0x0A02F8E15CULL
#define FW_DISP_LV_SUBMIT_SITE       0x402D5C28ULL   /* bl 0x402D9094 (VSYNC ISR display submit) */
#define FW_DISP_LV_SUBMIT_FN         0x402D9094ULL
#define FW_DISP_LV_TASK_SUBMIT_SITE  0x402BF514ULL   /* b 0x402D5978 (unlocked display submit BEFORE 0x402D5A14) */
#define FW_DISP_LV_TASK_SUBMIT_FN    0x402D5978ULL
#define FW_SHOOT_MODE_VA          0x0A03EB4A24ULL /* item 0x0003 (u32): 0=Photo, 1=Video */
#define FW_PROP_VIEW_ASSIST_G14   0x040018C6u     /* Custom Setting g14 View Assist */

/* ---- Display Units (EVF=DISP0, LCD=DISP1) MMIO & DRAM bounds ---- */
#define FW_DISP0_BASE             0x15480000ULL
#define FW_DISP1_BASE             0x15484000ULL
/* Direct input active-plane check: 0x402B38A8 (Y). */
#define FW_DISP_DIRECT_CTRL       0x100u
#define FW_DISP_DIRECT_Y          0x210u
#define FW_DRAM_BASE              0x0A00000000ULL
#define FW_DRAM_LIMIT             0x0A80000000ULL
#define FW_IMG_DRAM_BASE          0x0800000000ULL
#define FW_IMG_DRAM_LIMIT         0x0A00000000ULL

/* ---- Electronic Shutter Sound PCM (.rodata, DRAM buffers, runtime slots & settings) ---- */
#define FW_SHUTTER_RODATA_0       0x43E784C8ULL
#define FW_SHUTTER_RODATA_0_LEN   0x1E20u         /* 7,712 B (1,928 stereo 48 kHz frames) */
#define FW_SHUTTER_RODATA_1       0x43E7A2E8ULL
#define FW_SHUTTER_RODATA_1_LEN   0x1E40u         /* 7,744 B */
#define FW_SHUTTER_DRAM_0         0x0A1C317980ULL
#define FW_SHUTTER_DRAM_1         0x0A1C319800ULL
#define FW_SHUTTER_SLOTS_VA       0x0A03A587B0ULL /* 8 runtime (u64 ptr, u32 len) slots, stride 0x10 */
#define FW_SHUTTER_SLOT_COUNT     8u
#define FW_SHUTTER_BEEP_VOL_VA    0x0A03A586A0ULL /* u32: Beep volume (0=OFF, 1..3) */
#define FW_SHUTTER_VOL_VA         0x0A03A586A4ULL /* u32: Shutter sound volume (0=OFF, 1..5; checked by 0x40E2E148) */
#define FW_SHUTTER_SND_EN_VA      0x0A03EB4EF0ULL /* u32: setting 0x220A (CaptureService.c electronic shutter sound enable) */
#define FW_SHUTTER_SND_TYPE_VA    0x0A03EA8E90ULL /* u32: setting 0x02001BBA (CaptureShutterSound.c type 0..4; 0->sound_id 6) */
#define FW_SILENT_MODE_VA         0x0A03EA8E70ULL /* u32: setting 0x06001BB2 (Silent mode: 0=OFF, 1=ON) */

/* ---- Hardware JPEG Encoder (Still Capture Pre-Encode 3D LUT Hook) ---- */
#define FW_JPEG0_OBJ_VA           0x0A02808638ULL
#define FW_JPEG1_OBJ_VA           0x0A02808660ULL
#define FW_JPEG0_MMIO             0x15E20000ULL
#define FW_JPEG1_MMIO             0x15E21000ULL
#define FW_JPEG_KICK_SITE_0       0x40C9C89CULL
#define FW_JPEG_KICK_SITE_1       0x40C9C8E4ULL
#define FW_JPEG_KICK_FN           0x40C0D800ULL

/* ---- EXPEED 7 TENC N-RAW Compression Factor Tables (.data) ---- */
#define FW_TENC_FACTOR_TBL0_VA    0x0A02AF52C0ULL
#define FW_TENC_FACTOR_TBL1_VA    0x0A02AF5310ULL
#define FW_VIDEO_FILE_TYPE_VA     0x0A03EA2360ULL /* 6 == N-RAW */

/* ---- Firmware function prototypes (resolved via FW_FUNCS) ---- */

/* RTOS / Boot / Periodic / Persistence */
extern uint64_t fw_periodic_log(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern void fw_early_boot_remap(uint32_t warm_resume);
extern void fw_set_batt_temp(int temp_c);
extern void fw_save_settings(void);

/* NCTG metadata writers */
extern uint64_t fw_nctg_tone_tag(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern uint64_t fw_nctg_pc_name(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

/* Native UI / Multi-Menu / Font engine */
extern uint64_t fw_photo_entry(void *window);
extern uint64_t fw_photo_refresh(void *window);
extern uint64_t fw_sub_photo_entry(void *window);
extern uint64_t fw_video_entry(void *window);
extern uint64_t fw_video_refresh(void *window);
extern uint64_t fw_vft_entry(void *window);
extern uint64_t fw_vft_refresh(void *window);
extern void     fw_vft_ok(void *nav);
extern uint64_t fw_fsfr_entry(void *window);
extern uint64_t fw_fsfr_refresh(void *window);
extern void     fw_fsfr_ok(void *nav);
extern uint64_t fw_sub_entry(void *window);
extern uint64_t fw_custom_list_entry(void *window);
extern uint64_t fw_custom_list_refresh(void *window);
extern uint64_t fw_sub_custom_entry(void *window);
extern uint64_t fw_setup_entry(void *window);
extern uint64_t fw_setup_refresh(void *window);
extern uint64_t fw_camera_sounds_entry(void *window);
extern uint64_t fw_camera_sounds_refresh(void *window);
extern uint64_t fw_sub_setup_entry(void *window);
extern uint64_t fw_custom_entry(void *window);
extern uint64_t fw_custom_refresh(void *window);
extern int32_t  fw_row_index(void *window, uint32_t item_id);
extern void     fw_hide_row(void *window, uint32_t row_idx, uint32_t hide);
extern uint32_t fw_prop_get(uint32_t prop_id);
extern void     fw_prop_set(uint32_t prop_id, uint32_t val);
extern uint32_t fw_list_is_empty(void *list);
extern int32_t  fw_list_count(void *list);
extern void    *fw_list_begin(void *list);
extern void    *fw_list_next(void *list, void **iter);
extern void    *fw_row_value(void *window, uint32_t item, uint32_t widget);
extern void     fw_text_store(const char *text, uint32_t slot, uint32_t style);
extern void     fw_widget_clear_text(void *widget);
extern void     fw_widget_init_dyn_text(void *widget);
extern void     fw_widget_set_text_mode(void *widget, uint32_t mode, uint32_t id);
extern void     fw_text_bind(void *widget, uint32_t slot);
extern void    *fw_widget_find(uint32_t id, void *list);
extern void     fw_widget_show(void *widget, uint32_t on);
extern void     fw_widget_set_fg(void *widget, uint32_t idx, uint32_t color);
extern void     fw_widget_set_bg(void *widget, uint32_t idx, uint32_t color);
extern uint64_t fw_fwver_entry(void *window);
extern uint32_t fw_fwver_is_update(uint32_t flag_id);

/* Firmware Version page (0x2ED) bottom-row widgets (Row 4, right above Done button;
 * never collides with top-left [C] 0x1037/0x1038 or top-right [LF] Lens 0x1039/0x103A). */
#define FW_FWVER_ENTRY_PTR_VA     0x0A028F1F50ULL
#define FW_FWVER_BADGE_WID        0x0CFEu  /* (143,254)-(183,290): aligned under [C] */
#define FW_FWVER_TEXT_WID         0x105Cu  /* (236,262)-(652,290): 416px wide status line */
#define FW_FWVER_STYLE_BADGE      0x0208u  /* Compact white-box badge font */
#define FW_FWVER_STYLE_TEXT       0x0228u  /* Compact status text font */
#define FW_FWVER_PROP_UPDATE      0x0111u  /* Non-zero only on SD update confirm screen */
#define FW_FWVER_COLOR_BLACK      0x00u
#define FW_FWVER_COLOR_WHITE      0x3Au
extern void     fw_row_enable(void *row, uint32_t disabled);
extern uint32_t fw_entry_guard(void);
extern void     fw_menu_highlight(void *window, uint32_t row, uint32_t selected);
extern void     fw_menu_layout_rows(void *window);
extern void     fw_menu_layout_view(void *window);
extern void     fw_menu_scroll_cursor(void *window);
extern void     fw_menu_scrollbar(void *window);
extern void     fw_set_cursor(void *window, uint32_t item);
extern uint32_t fw_menu_list_predicate(void);
extern uint32_t fw_menu_frame_predicate(void);
extern void     fw_menu_draw_list(void *list, uint32_t (*predicate)(void));
extern void     fw_menu_present(uint32_t (*predicate)(void), uint32_t layers, uint32_t outputs);
extern uint64_t fw_set_mark(void *window, uint32_t item, uint32_t on);
extern uint32_t fw_parent_guard(void);
extern uint64_t fw_font_cache(void);
extern uint32_t fw_language(void);
extern uint32_t fw_font_face(uint32_t language, uint32_t label);
extern uint32_t fw_font_size(uint32_t language, uint32_t label);
extern void     fw_font_align(uint32_t language, uint32_t label, uint8_t *h, uint8_t *v);

/* SD Card File I/O API (A:\ Slot 1, B:\ Slot 2) */
#define FW_FS_O_RDONLY            0x000u
/* C1.20 full-file write at 0x40C076C8, followed by write and close. */
#define FW_FS_O_REPLACE           0x301u
#define FW_FS_O_CREAT_WRONLY      0x101u
#define FW_FS_ATTR_NONE           0x00u
#define FW_FS_ATTR_ARCHIVE        0x20u
#define FW_FS_STAT_BUF_SIZE       0x240u
#define FW_FS_STAT_SIZE_LO_OFF    0x218u
#define FW_FS_STAT_SIZE_HI_OFF    0x21Cu
#define FW_SD_STATUS_OK           0x04320080u
#define FW_SD_SLOT_INIT_DONE_VA   0x0A04A7F980ULL /* u8[2]: per-slot boot card-init complete (0x40878E60 / 0x4087D914) */

extern int32_t  fw_fs_open(const char *path, uint32_t flags, uint32_t attr);
extern int32_t  fw_fs_close(int32_t fd);
extern int32_t  fw_fs_read(int32_t fd, void *buf, uint32_t len, uint32_t *out_read);
extern int32_t  fw_fs_write(int32_t fd, const void *buf, uint32_t len, uint32_t *out_written);
extern uint32_t fw_fs_seek(int32_t fd, uint32_t offset, uint32_t whence, uint32_t *out_pos);
extern int32_t  fw_fs_rename(const char *old_path, const char *new_path);
extern int32_t  fw_fs_unlink(const char *path);
extern int32_t  fw_fs_stat(const char *path, void *stat_buf_0x240);
extern int32_t  fw_fs_mkdir(const char *path);
extern int32_t  fw_fs_rmdir(const char *path);
extern int32_t  fw_fs_enum_dir(const char *dir_path, uint8_t attr_mask, int32_t (*cb)(const void *entry));
extern int32_t  fw_fs_dir_exists(const char *path);
extern int32_t  fw_fs_file_exists(const char *path);

/* Cache maintenance, RTOS heap & SD slot helpers */
extern void     fw_dcache_clean(const void *buf, uint32_t len);
extern void     fw_dcache_inv(void *buf, uint32_t len);
extern void    *fw_heap_alloc(uint32_t size, uint32_t flags);
extern void     fw_heap_free(void *ptr);
extern uint32_t fw_sd_active_slot(void);
extern uint32_t fw_sd_is_mounted(uint32_t flag, uint8_t *out_mounted);
extern uint32_t fw_sd_slot_is_mounted(uint32_t slot, uint32_t flag, uint8_t *out_mounted);

/* Resident trampoline original callee symbols (resolved via FW_FUNCS) */
extern void     fw_jpeg_kick(void);
extern void     fw_disp_lv_submit(void);
extern void     fw_disp_lv_task_submit(void);
extern void     fw_nraw_rate_row(void);
extern void     fw_og_active_geom(void);
extern void     fw_og_coded_geom(void);
extern void     fw_og_reduced_geom(void);
extern void     fw_og_plan(void);
extern void     fw_lv_compare(void);
extern void     fw_lv_apply(void);
extern void     fw_lv_window(void);
extern uint32_t fw_og_plan_type_mov(uint64_t ctx);
extern void     fw_lv_mask_join(void);
extern void     fw_avcc_copy(void);
extern void     fw_settings_save(void);
extern uint32_t fw_prop_set_batch(const uint32_t *keys, const uint32_t *values, uint32_t count);
extern void     fw_og_dims(void);
extern void     fw_memcpy(void);
extern void     fw_og_size_6k_target(void);
extern void     fw_og_size_4k_target(void);
extern void     fw_og_classify(void);
extern void     fw_og_nraw_budget(void);
extern void     fw_og_nraw_header(void);
extern void     fw_mipu_lv_s1_single(void);
extern void     fw_mipu_lv_s1_dual(void);
extern void     fw_mipu_lv_s2_single(void);
extern void     fw_mipu_lv_s2_dual(void);

/* Verified Still / Pre-Release Capture / IMB helpers (docs/archive/raw_precapture/D0_STATIC_CLOSURE.md §4) */
extern uint32_t fw_prop_get_u32(uint32_t prop_id);
extern uint32_t fw_he_strip_free(void *e_obj);
extern uint32_t fw_imb_pool_free_query(uint32_t pid, uint32_t req_sz);
extern uint32_t fw_imb_pool_total_query(uint32_t pid, uint32_t req_sz);
extern void     fw_calc_crop_area(const void *q_ptr, void *out_28b);
extern void     fw_still_reserve(void);
extern void     fw_file_prep(void);
extern void     fw_file_write(void);
extern void     fw_fe_be_handoff(void);
extern void     fw_precap_submit(void);
extern void     fw_tdec_e_rel_fallthrough(void);
extern void     fw_tdec_e_rel_skip(void);
extern void     fw_frame_dtor_e_fallthrough(void);
extern void     fw_frame_dtor_e_skip(void);

/* Verified UI Restriction / Quality Menu Hiding / LiveView HUD helpers (Slots 37..42) */
extern void     fw_menu_set_item_disabled(void *window, uint32_t item_id, uint32_t disabled);
extern uint32_t fw_qual_pref_idx(void);
extern void     fw_flag_pred_fallthrough(void);
extern void     fw_flag_pred_skip(void);
extern void     fw_imenu_qual_lcd_fallthrough(void);
extern void     fw_imenu_qual_lcd_skip(void);
extern void     fw_imenu_qual_evf_fallthrough(void);
extern void     fw_imenu_qual_evf_skip(void);

/* Layer-1 subsystem address headers (MMU, DISP View Assist, ISP MIPU_LV, OpenGate, Still, HUD/UI) */
#include "z52_mmu_addrs.h"
#include "z52_disp_va_addrs.h"
#include "z52_isp_mipu_addrs.h"
#include "z52_og_addrs.h"
#include "z52_still_addrs.h"
#include "z52_hud_addrs.h"

#endif /* Z52_FW_API_H */
