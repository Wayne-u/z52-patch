#include "z52_menu_kit.h"

#define Z52_FN(f) ((uint64_t)(uintptr_t)(f))

/* Forward declarations needed by generated z52_menu_gen.h */
uint64_t    z52_menu_photo_entry(void *window);
uint64_t    z52_menu_photo_refresh(void *window);
uint64_t    z52_menu_video_entry(void *window);
uint64_t    z52_menu_video_refresh(void *window);
uint64_t    z52_menu_setup_entry(void *window);
uint64_t    z52_menu_setup_refresh(void *window);
uint64_t    z52_menu_sub_entry(void *window);
void        z52_menu_open_nraw(struct z52_nav *n);
static void z52_menu_open_custom(uint32_t item_idx);
uint32_t    z52_menu_guard_custom(void);
uint32_t    z52_menu_guard_parent(void);
void        z52_menu_pick_custom(struct z52_nav *n);

#include "z52_menu_gen.h"

/* Match the native font face, size, and alignment of stock menu labels */
__attribute__((noinline)) static void z52_menu_apply_font(uint32_t slot) {
    if (slot < Z52_MENU_SLOT_FONT_FIRST || slot > Z52_MENU_SLOT_FONT_LAST) {
        return;
    }
    uint64_t cache  = fw_font_cache();
    uint64_t record = (uint64_t)(uintptr_t)&z52_core_ram()->menu_font_rec[0];
    if (cache != FW_FONT_CACHE_VA || record < cache ||
        ((record - cache) & 15u) != 0u || ((record - cache) >> 4) > 0x7FFFFFFFull) {
        return;
    }
    uint32_t lang = fw_language();
    if (lang >= 32u) {
        return;
    }
    uint32_t face = fw_font_face(lang, FW_MENU_REF_LABEL_ID);
    uint32_t size = fw_font_size(lang, FW_MENU_REF_LABEL_ID);
    uint8_t horiz = 0u, vert = 0u;
    fw_font_align(lang, FW_MENU_REF_LABEL_ID, &horiz, &vert);
    if (face >= 24u || !size || size > 64u || !horiz || vert != 100u) {
        return;
    }
    volatile uint64_t *to = (volatile uint64_t *)(uintptr_t)record;
    const volatile uint64_t *from = (const volatile uint64_t *)(uintptr_t)(cache + 4u * 16u);
    uint64_t lo = from[0];
    uint64_t hi = from[1];
    lo = (lo & ~0xFFFFFFull) | (uint64_t)face | ((uint64_t)size << 8) | ((uint64_t)horiz << 16);
    to[0] = lo;
    to[1] = hi;
    __asm__ volatile("dmb ishst" ::: "memory");
    *(volatile uint32_t *)(uintptr_t)(FW_STYLE_WORDS_VA + (uint64_t)slot * 24u + 16u) =
        (uint32_t)((record - cache) >> 4);
}

static void set_menu_text(const char *text, uint32_t slot) {
    fw_text_store(text, slot, 4u);
    z52_menu_apply_font(slot);
}

static uint32_t clamped_value(const z52_menu_item_desc_t *desc) {
    uint32_t v = desc->get_value ? desc->get_value() : 0u;
    return (v < desc->option_count) ? v : 0u;
}

void z52_menu_refresh_all_texts(void) {
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        const z52_menu_item_desc_t *desc = &k_z52_menu_items[i];
        uint32_t cur = clamped_value(desc);
        set_menu_text(desc->title, desc->label_slot);
        set_menu_text(desc->options[cur], desc->value_slot);
    }
}

/* Runtime dynamic registration API for WL.PATCH modules */
int z52_menu_register_dynamic(uint32_t target, const z52_menu_item_t *item) {
    if (target >= Z52_MENU_TARGET_COUNT || !item || !item->title || !item->options) {
        return -1;
    }
    if (item->option_count == 0u || item->option_count > 8u) {
        return -2;
    }
    volatile z52_menu_dyn_reg_t *reg = z52_menu_dyn_reg();
    if (reg->magic != Z52_MENU_DYN_MAGIC) {
        reg->count = 0u;
        for (uint32_t i = 0u; i < Z52_MENU_MAX_DYNAMIC; i++) {
            reg->targets[i] = 0u;
            reg->items[i]   = 0ULL;
        }
        __asm__ volatile("dmb ishst" ::: "memory");
        reg->magic = Z52_MENU_DYN_MAGIC;
    }
    uint32_t idx = reg->count;
    if (idx >= Z52_MENU_MAX_DYNAMIC) {
        return -3;
    }
    reg->targets[idx] = target;
    reg->items[idx]   = (uint64_t)(uintptr_t)item;
    __asm__ volatile("dmb ishst" ::: "memory");
    reg->count = idx + 1u;
    return (int)idx;
}

__attribute__((noinline)) static void set_sub_descriptor(
    uint64_t elements, uint64_t items, uint64_t events, uint16_t count) {
    *(volatile uint64_t *)(uintptr_t)FW_SUB_ELEMENTS_VA = elements;
    *(volatile uint64_t *)(uintptr_t)FW_SUB_ITEMS_VA    = items;
    *(volatile uint64_t *)(uintptr_t)FW_SUB_EVENTS_VA   = events;
    *(volatile uint16_t *)(uintptr_t)FW_SUB_COUNT_VA    = count;
    __asm__ volatile("dmb ishst" ::: "memory");
}

static int find_active_custom_item(void) {
    uint64_t cur_items = *(volatile const uint64_t *)(uintptr_t)FW_SUB_ITEMS_VA;
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        if (cur_items == (uint64_t)(uintptr_t)k_z52_menu_items[i].sub_items) {
            return (int)i;
        }
    }
    return -1;
}

static void bind_target_rows(void *window, uint32_t target) {
    z52_menu_refresh_all_texts();
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        const z52_menu_item_desc_t *desc = &k_z52_menu_items[i];
        if (desc->target != target) {
            continue;
        }
        void *val_w = fw_row_value(window, desc->parent_item_id, FW_MENU_VALUE_WIDGET);
        if (val_w) {
            fw_text_bind(val_w, desc->value_slot);
        }
        void *row_w = fw_widget_find(desc->parent_item_id, (uint8_t *)window + 0x18);
        if (row_w) {
            fw_row_enable(row_w, 0u);
        }
    }
}

/* Photo Shooting Menu (0x01A) entry & refresh handlers */
uint64_t z52_menu_photo_entry(void *window) {
    z52_menu_state()->video_entry_cnt++;
    z52_menu_refresh_all_texts();
    return fw_photo_entry(window);
}

uint64_t z52_menu_photo_refresh(void *window) {
    uint64_t ret = fw_photo_refresh(window);
    z52_menu_state()->video_refresh_cnt++;
    bind_target_rows(window, Z52_MENU_TARGET_PHOTO);
    return ret;
}

/* Video Recording Menu (0x105) entry & refresh handlers */
uint64_t z52_menu_video_entry(void *window) {
    z52_menu_state()->video_entry_cnt++;
    z52_menu_refresh_all_texts();
    return fw_video_entry(window);
}

uint64_t z52_menu_video_refresh(void *window) {
    uint64_t ret = fw_video_refresh(window);
    z52_menu_state()->video_refresh_cnt++;
    bind_target_rows(window, Z52_MENU_TARGET_VIDEO);
    return ret;
}

/* Setup Menu (0x297) entry & refresh handlers */
uint64_t z52_menu_setup_entry(void *window) {
    z52_menu_state()->video_entry_cnt++;
    z52_menu_refresh_all_texts();
    return fw_setup_entry(window);
}

uint64_t z52_menu_setup_refresh(void *window) {
    uint64_t ret = fw_setup_refresh(window);
    z52_menu_state()->video_refresh_cnt++;
    bind_target_rows(window, Z52_MENU_TARGET_SETUP);
    return ret;
}

/* Sub-page 0x114 entry handler (replaces fw_sub_entry at 0x0A028ED2C0) */
uint64_t z52_menu_sub_entry(void *window) {
    int idx = find_active_custom_item();
    if (idx < 0) {
        return fw_sub_entry(window);
    }
    const z52_menu_item_desc_t *desc = &k_z52_menu_items[(uint32_t)idx];
    z52_menu_state()->sub_entry_cnt++;

    fw_text_store(desc->title, Z52_SLOT_SUB_TITLE, 3u);
    void *title = fw_widget_find(FW_MENU_TITLE_WIDGET, (uint8_t *)window + 0x18);
    if (title) {
        fw_text_bind(title, Z52_SLOT_SUB_TITLE);
        fw_widget_show(title, 1u);
    }
    uint32_t active_id = desc->opt_item_base + clamped_value(desc);
    if (fw_entry_guard() != 1u) {
        /* Reset cached list cursor & scroll top so switching between custom sub-pages
         * of differing option counts never leaves highlight/selection out of sync. */
        uint64_t w = (uint64_t)(uintptr_t)window;
        *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = 0u;
        *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = 0u;
        fw_set_cursor(window, active_id);
    }
    return fw_set_mark(window, active_id, 1u);
}

/* Stock row 9 (N-RAW) open callback: restore stock sub-page 0x114 descriptor */
void z52_menu_open_nraw(struct z52_nav *n) {
    (void)n;
    z52_menu_state()->active_custom_idx = 0xFFFFFFFFu;
    set_sub_descriptor(FW_STOCK_SUB_ELEMENTS, FW_STOCK_SUB_ITEMS, FW_STOCK_SUB_EVENTS, 2u);
}

/* Generic open callback invoked by generated z52_menu_open_item_<k> trampolines */
static void z52_menu_open_custom(uint32_t item_idx) {
    if (item_idx >= Z52_MENU_ITEM_COUNT) {
        return;
    }
    const z52_menu_item_desc_t *desc = &k_z52_menu_items[item_idx];
    volatile z52_menu_state_t *mst = z52_menu_state();
    mst->open_custom_cnt++;
    mst->active_custom_idx = item_idx;

    set_sub_descriptor(
        (uint64_t)(uintptr_t)z52_menu_sub_elements,
        (uint64_t)(uintptr_t)desc->sub_items,
        (uint64_t)(uintptr_t)desc->sub_events,
        (uint16_t)desc->option_count
    );
    for (uint32_t i = 0u; i < desc->option_count; i++) {
        set_menu_text(desc->options[i], Z52_SLOT_SUB_OPT_BASE + i);
    }
}

uint32_t z52_menu_guard_custom(void) {
    return 1u;
}

uint32_t z52_menu_guard_parent(void) {
    return fw_parent_guard();
}

/* Shared OK handler for all custom sub-pages */
void z52_menu_pick_custom(struct z52_nav *n) {
    if (!n || !n->window) {
        return;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    if (*(volatile const uint64_t *)(uintptr_t)(w + 0x50u) != FW_SUB_PAGE_VA) {
        return;
    }
    int idx = find_active_custom_item();
    if (idx < 0) {
        return;
    }
    const z52_menu_item_desc_t *desc = &k_z52_menu_items[(uint32_t)idx];
    if (*(volatile const uint16_t *)(uintptr_t)FW_SUB_COUNT_VA != (uint16_t)desc->option_count) {
        return;
    }
    uint32_t row = (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x32u) +
                   (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x58u);
    if (row >= desc->option_count) {
        return;
    }
    if (desc->sub_items[row][6] != desc->opt_item_base + row) {
        return;
    }

    volatile z52_menu_state_t *mst = z52_menu_state();
    mst->pick_cnt++;
    mst->last_picked_item = (uint32_t)idx;
    mst->last_picked_row  = row;

    if (desc->on_pick) {
        desc->on_pick(row);
    }
    z52_menu_refresh_all_texts();
}
