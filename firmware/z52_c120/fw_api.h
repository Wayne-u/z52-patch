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

/* ---- SNOR-persisted RAM settings word (item 0x0F0B; bits 0..7 stock) ---- */
#define FW_PERSIST_WORD_VA        0x0A03EA2374ULL

/* ---- Video Recording Menu & Sub-page 0x114 descriptors ---- */
#define FW_VIDEO_PAGE_VA          0x0A028C35D0ULL
#define FW_SUB_PAGE_VA            0x0A028C3A80ULL
#define FW_SUB_ELEMENTS_VA        (FW_SUB_PAGE_VA + 0x08ULL)
#define FW_SUB_ITEMS_VA           (FW_SUB_PAGE_VA + 0x10ULL)
#define FW_SUB_EVENTS_VA          (FW_SUB_PAGE_VA + 0x18ULL)
#define FW_SUB_COUNT_VA           (FW_SUB_PAGE_VA + 0x20ULL)

#define FW_STOCK_SUB_ELEMENTS     0x43A998D0ULL
#define FW_STOCK_SUB_ITEMS        0x43A999E0ULL
#define FW_STOCK_SUB_EVENTS       0x43A99A38ULL

#define FW_STYLE_WORDS_VA         0x0A03423738ULL /* 24 B per text slot, style idx at +16 */
#define FW_FONT_CACHE_VA          0x0A03425358ULL /* 16 B per font record */

#define FW_MENU_TITLE_WIDGET      0x07FBu
#define FW_MENU_VALUE_WIDGET      0x4B19u
#define FW_MENU_REF_LABEL_ID      1268u           /* "Video file type" native font reference */

/* ---- ISP N-Log colour pipeline (.data) ---- */
#define FW_DATA_M1_NLOG_VA        0x0A029C68E2ULL /* 9 x int16_t (Q10), row 2 */
#define FW_DATA_RGB15_NLOG_VA     0x0A029C6E84ULL /* 3 x 229 x uint16_t (R/G/B) */
#define FW_DATA_NLG12_NLOG_VA     0x0A029C82C0ULL /* 229 x uint16_t */
#define FW_DATA_M2_NLOG_VA        0x0A029CB52EULL /* 9 x int16_t (Q9), row 1 */
#define FW_DATA_CPXS_VA           0x0A029CBF20ULL /* 32 x 6 x int16_t (Q8) */

/* ---- View Assist display pipeline (.data + cache invalidation word) ---- */
#define FW_DATA_VA_MAT_LCD_VA     0x0A02810BA0ULL /* 24 B */
#define FW_DATA_VA_MAT_EVF_VA     0x0A02810BB8ULL /* 24 B */
#define FW_DATA_VA_CURB_LCD_VA    0x0A02811938ULL /* 128 B */
#define FW_DATA_VA_CURB_EVF_VA    0x0A028119B8ULL /* 128 B */
#define FW_VA_CB_WORD_VA          0x0A02F8DFA0ULL /* Cache byte CB at byte 1 (0x0A02F8DFA1) */

/* ---- Display Unit 1 (LCD / LiveView OSD) MMIO & DRAM bounds ---- */
#define FW_DISP1_BASE             0x15484000ULL
#define FW_DRAM_BASE              0x0A00000000ULL
#define FW_DRAM_LIMIT             0x0A80000000ULL

/* ---- Firmware function prototypes (resolved via FW_FUNCS) ---- */

/* RTOS / Boot / Periodic / Persistence */
extern uint64_t fw_periodic_log(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern void fw_set_batt_temp(int temp_c);
extern void fw_save_settings(void);

/* NCTG metadata writers */
extern uint64_t fw_nctg_tone_tag(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern uint64_t fw_nctg_pc_name(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);

/* Native UI / Video Menu / Font engine */
extern uint64_t fw_video_entry(void *window);
extern uint64_t fw_video_refresh(void *window);
extern uint64_t fw_sub_entry(void *window);
extern void    *fw_row_value(void *window, uint32_t item, uint32_t widget);
extern void     fw_text_store(const char *text, uint32_t slot, uint32_t style);
extern void     fw_text_bind(void *widget, uint32_t slot);
extern void    *fw_widget_find(uint32_t id, void *list);
extern void     fw_widget_show(void *widget, uint32_t on);
extern void     fw_row_enable(void *row, uint32_t disabled);
extern uint32_t fw_entry_guard(void);
extern void     fw_set_cursor(void *window, uint32_t item);
extern uint64_t fw_set_mark(void *window, uint32_t item, uint32_t on);
extern uint32_t fw_parent_guard(void);
extern uint64_t fw_font_cache(void);
extern uint32_t fw_language(void);
extern uint32_t fw_font_face(uint32_t language, uint32_t label);
extern uint32_t fw_font_size(uint32_t language, uint32_t label);
extern void     fw_font_align(uint32_t language, uint32_t label, uint8_t *h, uint8_t *v);

#endif /* Z52_FW_API_H */
