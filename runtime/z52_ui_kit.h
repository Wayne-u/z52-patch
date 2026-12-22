#ifndef Z52_UI_KIT_H
#define Z52_UI_KIT_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_fs.h"

/*
 * Reusable Model/View + View-Stack UI Kit & Generic Asset Manager for Z5 II C1.20.
 *
 * Pure read-only code module: ZERO writable .data/.bss sections, ZERO heap, ZERO libc.
 * Session RAM lives in the dedicated 8 KB Layer-2 page at Z52_UI_SHARED_RAM_VA
 * (0x0A1659E000..0x0A1659FFFF), zeroed automatically on cold boot & warm resume.
 *
 * Provides:
 *   1. Name optimization helpers:
 *        - z52_ui_format_name()     : sanitize, strip extension, middle-ellipsis <= 23 chars
 *        - z52_ui_make_short_name() : <= 6 char parent right-column badge
 *   2. Compact selector and manager lists with physical slot IDs.
 */
#define Z52_UI_ROW_TEXT_CAP         51u
#define Z52_UI_DISPLAY_NAME_MAX     23u
#define Z52_UI_SHORT_NAME_MAX       6u
#define Z52_UI_MAX_DIR_FILES        64u

/* Asset manager view stack IDs */
#define Z52_AM_VIEW_HOME            0u
#define Z52_AM_VIEW_IMPORT_FILES    1u
#define Z52_AM_VIEW_IMPORT_SLOTS    2u
#define Z52_AM_VIEW_DELETE_SLOTS    3u
#define Z52_AM_VIEW_IMPORT_OPTIONS  4u

/* ---- 1. Name Sanitization & Middle-Ellipsis Helpers ---- */

/* Copy string safely (always NUL-terminated). Returns length written. */
uint32_t z52_ui_strlcpy(char *dst, const char *src, uint32_t cap);

/* Append string safely (always NUL-terminated). Returns new length. */
uint32_t z52_ui_strlcat(char *dst, const char *src, uint32_t cap);

/* Format unsigned integer (0..9999) as decimal ASCII. Returns length written. */
uint32_t z52_ui_fmt_u32(char *dst, uint32_t cap, uint32_t val, uint32_t min_digits);

/*
 * Sanitize a raw title or filename into a clean ASCII display name:
 *   - trims quotes/whitespace
 *   - optionally strips trailing file extension (strip_ext != 0)
 *   - collapses non-printable/non-ASCII chars to '_'
 *   - if longer than max_len (e.g. 20), middle-ellipsizes: prefix + "..." + suffix
 */
void z52_ui_format_name(const char *raw, char *out, uint32_t out_cap, uint32_t max_len, int strip_ext);

/* Build a compact <=6-char right-column badge (strips spaces/underscores where helpful). */
void z52_ui_make_short_name(const char *display_name, char *out, uint32_t out_cap);

/* ---- 2. Scrolling Selector Model (for 16-slot Photo LUT / Video LUT / Shutter Sound) ---- */

typedef struct z52_ui_pager_desc {
    uint32_t    total_items; /* e.g. 17 for OFF + Slots 1..16 */
    uint32_t  (*get_active)(void);
    void      (*on_select)(uint32_t item_idx);
    void      (*format_item)(uint32_t item_idx, char *out, uint32_t cap);
} z52_ui_pager_desc_t;

void        z52_ui_pager_open(const z52_ui_pager_desc_t *desc);
void        z52_ui_pager_pick(const z52_ui_pager_desc_t *desc, uint32_t row);
const char *z52_ui_pager_row_label(const z52_ui_pager_desc_t *desc, uint32_t row);

/* ---- 3. Generic Import / Delete Asset Manager ---- */

typedef struct {
    const char *label;
    uint32_t value;
} z52_import_option_t;

typedef struct z52_asset_mgr_desc {
    const char *import_dir;          /* e.g. "IMPORT\\PHOTO" */
    const char *ext_filter;          /* e.g. ".cube" or ".wav" */
    uint32_t    slot_min;            /* First writable slot (Photo=1, Video=2, Sound=4) */
    uint32_t    slot_max;            /* Last writable slot (16) */
    /* Query slot occupancy (returns 1 if occupied, 0 if empty) and fill name buf. */
    int       (*get_slot_info)(uint32_t slot, char *name_out, uint32_t name_cap);
    /* Import file from `drive` ("A"/"B"/"Q") + `rel_path` into `slot`. Returns 0 on OK, < 0 on err. */
    int32_t   (*import_file)(const z52_fs_dir_item_t *item, char drive, uint32_t slot, uint32_t option);
    /* Delete managed library slot (NEVER touches source file). Returns 0 on OK, < 0 on err. */
    int32_t   (*delete_slot)(uint32_t slot);
    /* Optional per-file choice before the target slot. */
    const char *option_title;
    const z52_import_option_t *options;
    uint32_t option_count;
} z52_asset_mgr_desc_t;

const char *z52_asset_mgr_context(void);
void        z52_asset_mgr_back(uint32_t row);
void        z52_asset_mgr_open(const z52_asset_mgr_desc_t *desc);
void        z52_asset_mgr_pick(const z52_asset_mgr_desc_t *desc, uint32_t row);
const char *z52_asset_mgr_row_label(const z52_asset_mgr_desc_t *desc, uint32_t row);
const char *z52_asset_mgr_short_label(const z52_asset_mgr_desc_t *desc);
void        z52_ui_ensure_asset_dirs(uint32_t bit, const char *import_dir, const char *lib_dir);

/* ---- Shared Session RAM (8 KB at Z52_UI_SHARED_RAM_VA) ---- */

typedef struct z52_ui_shared_ram {
    const z52_ui_pager_desc_t *pager_owner;
    const z52_asset_mgr_desc_t *am_owner;
    uint32_t count, cursor;
    uint32_t am_view, am_selected_file, am_confirm_slot, am_file_count;
    uint32_t home_row, new_slot, option_row, dirs_init_mask;
    uint8_t slots[17];
    char am_drive;
    char am_status[Z52_UI_ROW_TEXT_CAP];
    char am_short[12];
    char row_buf[Z52_UI_ROW_TEXT_CAP]; /* consumed immediately by fw_text_store */
    /* Cached directory listing (64 x 88 B = 5,632 B) */
    z52_fs_dir_item_t dir_items[Z52_UI_MAX_DIR_FILES];
} z52_ui_shared_ram_t;

_Static_assert(sizeof(z52_ui_shared_ram_t) <= Z52_UI_SHARED_RAM_SIZE,
               "z52_ui_shared_ram_t must fit in 8 KB Z52_UI_SHARED_RAM_VA");

static inline z52_ui_shared_ram_t *z52_ui_ram(void) {
    return (z52_ui_shared_ram_t *)(uintptr_t)Z52_UI_SHARED_RAM_VA;
}

#endif /* Z52_UI_KIT_H */
