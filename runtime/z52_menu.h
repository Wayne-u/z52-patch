#ifndef Z52_MENU_H
#define Z52_MENU_H

#include <stdint.h>
#include "z52_gate.h"

/* Z5 II C1.20 verified Video Recording Menu & Sub-page addresses (.data / .rodata) */
#define Z52_VIDEO_PAGE_VA        0x0A028C35D0ULL
#define Z52_VIDEO_ROWS_PTR_VA    (Z52_VIDEO_PAGE_VA + 0x10ULL) /* 0x0A028C35E0 */
#define Z52_VIDEO_EVENTS_PTR_VA  (Z52_VIDEO_PAGE_VA + 0x18ULL) /* 0x0A028C35E8 */
#define Z52_VIDEO_COUNT_VA       (Z52_VIDEO_PAGE_VA + 0x20ULL) /* 0x0A028C35F0 (u16: 46 -> 47) */

#define Z52_VIDEO_ENTRY_PTR_VA   0x0A028ECF78ULL /* stock: 0x4057DAFC */
#define Z52_VIDEO_REFRESH_PTR_VA 0x0A028ECF98ULL /* stock: 0x4057DE04 */

/* Stock hidden N-RAW quality sub-page descriptor (screen target 0x114) */
#define Z52_SUB_PAGE_VA          0x0A028C3A80ULL
#define Z52_SUB_ELEMENTS_VA      (Z52_SUB_PAGE_VA + 0x08ULL)   /* stock: 0x43A998D0 */
#define Z52_SUB_ITEMS_VA         (Z52_SUB_PAGE_VA + 0x10ULL)   /* stock: 0x43A999E0 */
#define Z52_SUB_EVENTS_VA        (Z52_SUB_PAGE_VA + 0x18ULL)   /* stock: 0x43A99A38 */
#define Z52_SUB_COUNT_VA         (Z52_SUB_PAGE_VA + 0x20ULL)   /* stock: 2 */
#define Z52_SUB_ENTRY_PTR_VA     0x0A028ED2C0ULL               /* stock: 0x40577910 */

#define Z52_STOCK_SUB_ELEMENTS   0x43A998D0ULL
#define Z52_STOCK_SUB_ITEMS      0x43A999E0ULL
#define Z52_STOCK_SUB_EVENTS     0x43A99A38ULL

/* UI text / font tables */
#define Z52_STYLE_WORDS_VA       0x0A03423738ULL /* 24 B per text slot, style index at +16 */
#define Z52_FONT_CACHE_VA        0x0A03425358ULL /* 16 B per font record */

/* Private 16-byte font record in state RAM (aligned to Z52_FONT_CACHE_VA mod 16 = 8) */
#define Z52_MENU_FONT_RECORD_VA  (Z52_STATE_RAM_VA + 0x01C8ULL)
#define Z52_MENU_STATE_VA        (Z52_STATE_RAM_VA + 0x01E0ULL)

/* Widget IDs */
#define Z52_MENU_TITLE_WIDGET    0x07FBu
#define Z52_MENU_VALUE_WIDGET    0x4B19u
#define Z52_MENU_REF_LABEL_ID    1268u /* "Video file type" stock label for font matching */

/* Guaranteed unused menu item IDs on Z5 II C1.20 */
#define Z52_MENU_ITEM_LOG        12181u /* 0x2F95 */
#define Z52_MENU_ITEM_LG_0       12182u /* 0x2F96: N-Log */
#define Z52_MENU_ITEM_LG_1       12183u /* 0x2F97: S-Log3 */
#define Z52_MENU_ITEM_LG_2       12184u /* 0x2F98: Log3G10 */

/* Dynamic text slots (within 0..299 supported by stock_text_bind) */
#define Z52_SLOT_LG_TITLE        275u
#define Z52_SLOT_LG_LABEL        276u
#define Z52_SLOT_LG_VALUE        277u
#define Z52_SLOT_LG_0            278u
#define Z52_SLOT_LG_1            279u
#define Z52_SLOT_LG_2            280u

typedef struct z52_menu_state {
    uint32_t video_entry_cnt;
    uint32_t video_refresh_cnt;
    uint32_t open_log_cnt;
    uint32_t sub_entry_cnt;
    uint32_t pick_log_cnt;
    uint32_t last_picked_row;
} z52_menu_state_t;

static inline volatile z52_menu_state_t *z52_menu_state(void) {
    return (volatile z52_menu_state_t *)(uintptr_t)Z52_MENU_STATE_VA;
}

#endif /* Z52_MENU_H */
