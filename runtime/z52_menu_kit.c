#include "z52_menu_kit.h"

#define Z52_FN(f) ((uint64_t)(uintptr_t)(f))

/* Internal generic dispatchers invoked by generated trampolines in z52_menu_gen.h */
static uint64_t z52_menu_parent_entry(
    void *window, uint32_t target, uint64_t (*stock_entry)(void *), uint32_t unhide_custom);
static uint64_t z52_menu_parent_refresh(
    void *window, uint32_t target, uint64_t (*stock_refresh)(void *));
static uint64_t z52_menu_sub_entry_domain(
    void *window, uint32_t sub_domain, uint64_t (*stock_entry)(void *));
static void     z52_menu_open_custom(uint32_t item_idx);
void            z52_menu_restore_stock_sub(struct z52_nav *n);
uint32_t        z52_menu_guard_custom(void);
uint32_t        z52_menu_guard_parent(void);
void            z52_menu_pick_custom(struct z52_nav *n);

#include "z52_ui_kit.h"
void z52_menu_back_custom(struct z52_nav *n);
#include "z52_menu_gen.h"

static const uint64_t k_sub_page_va[Z52_SUB_DOMAIN_COUNT] = {
    FW_SUB_PHOTO_PAGE_VA,   /* Z52_SUB_DOMAIN_PHOTO  (0x0BC) */
    FW_SUB_PAGE_VA,         /* Z52_SUB_DOMAIN_VIDEO  (0x114) */
    FW_SUB_CUSTOM_PAGE_VA,  /* Z52_SUB_DOMAIN_CUSTOM (0x23F) */
    FW_SUB_SETUP_PAGE_VA,   /* Z52_SUB_DOMAIN_SETUP  (0x2D7) */
};

/* Match the native font face, size, and alignment of stock left-column menu labels */
__attribute__((noinline)) void z52_menu_apply_font_slot(uint32_t slot) {
    if (slot < Z52_MENU_SLOT_FONT_FIRST || slot > Z52_MENU_SLOT_FONT_LAST) {
        return;
    }
    uint64_t cache  = fw_font_cache();
    uint64_t record = (uint64_t)(uintptr_t)&z52_core_ram()->menu_font_rec[0];
    if (cache != FW_FONT_CACHE_VA || record < cache ||
        ((record - cache) & 15u) != 0u || ((record - cache) >> 4) > 0x7FFFFFFFull) {
        return;
    }
    /* Always query the English (Latin) menu label font so ASCII labels
     * (e.g. 'q' in "Video quality") never hit CJK icon glyph collisions
     * when the camera UI language is Chinese/Japanese. */
    uint32_t lang = FW_LANG_EN;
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
    if (lo == 0ULL && hi == 0ULL) {
        return;
    }
    lo = (lo & ~0xFFFFFFull) | (uint64_t)face | ((uint64_t)size << 8) | ((uint64_t)horiz << 16);
    to[0] = lo;
    to[1] = hi;
    __asm__ volatile("dmb ishst" ::: "memory");
    *(volatile uint32_t *)(uintptr_t)(FW_STYLE_WORDS_VA + (uint64_t)slot * 24u + 16u) =
        (uint32_t)((record - cache) >> 4);
}

void z52_menu_set_label(const char *text, uint32_t slot) {
    fw_text_store(text, slot, FW_TEXT_STYLE_LABEL);
    z52_menu_apply_font_slot(slot);
}

/* Right-column parent row summary value: use Nikon native style 0x46 (compact right-aligned) */
void z52_menu_set_value(const char *short_text, uint32_t slot) {
    fw_text_store(short_text, slot, FW_TEXT_STYLE_VALUE);
}

static uint32_t clamped_value(const z52_menu_item_desc_t *desc) {
    uint32_t v = desc->get_value ? desc->get_value() : 0u;
    return (v < desc->option_count) ? v : 0u;
}

void z52_menu_refresh_all_texts(void) {
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        const z52_menu_item_desc_t *desc = &k_z52_menu_items[i];
        uint32_t cur = clamped_value(desc);
        const char *short_txt = desc->get_short_label ? desc->get_short_label(cur) : NULL;
        if (!short_txt || short_txt[0] == '\0') {
            short_txt = desc->short_options ? desc->short_options[cur] : desc->options[cur];
        }
        z52_menu_set_label(desc->title, desc->label_slot);
        z52_menu_set_value(short_txt, desc->value_slot);
    }
}

/* Runtime dynamic registration API for WL.PATCH modules */
int z52_menu_register_dynamic(uint32_t target, const z52_menu_item_t *item) {
    if (target >= Z52_MENU_TARGET_COUNT || !item || !item->title || !item->options) {
        return -1;
    }
    if (item->option_count == 0u || item->option_count > 9u) {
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

__attribute__((noinline)) static void set_sub_descriptor_for(
    uint32_t sub_domain, uint64_t elements, uint64_t items, uint64_t events, uint16_t count, uint32_t clean_hdr) {
    if (sub_domain >= Z52_SUB_DOMAIN_COUNT) {
        return;
    }
    uint64_t page_va = k_sub_page_va[sub_domain];
    if (clean_hdr) {
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x00ULL) = FW_SUB_HDR_CLEAN_LIST;
    }
    *(volatile uint64_t *)(uintptr_t)(page_va + 0x08ULL) = elements;
    *(volatile uint64_t *)(uintptr_t)(page_va + 0x10ULL) = items;
    *(volatile uint64_t *)(uintptr_t)(page_va + 0x18ULL) = events;
    if (clean_hdr) {
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x20ULL) = FW_SUB_GEOM_CLEAN_20 | (uint64_t)count;
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x28ULL) = FW_SUB_GEOM_CLEAN_28;
        *(volatile uint64_t *)(uintptr_t)(page_va + 0x30ULL) = FW_SUB_GEOM_CLEAN_30;
    } else {
        *(volatile uint16_t *)(uintptr_t)(page_va + 0x20ULL) = count;
    }
    __asm__ volatile("dmb ishst" ::: "memory");
}

static int find_active_custom_item_in_domain(uint32_t sub_domain) {
    if (sub_domain >= Z52_SUB_DOMAIN_COUNT) {
        return -1;
    }
    uint64_t page_va   = k_sub_page_va[sub_domain];
    uint64_t cur_items = *(volatile const uint64_t *)(uintptr_t)(page_va + 0x10ULL);
    for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
        if (k_z52_menu_items[i].sub_domain == sub_domain &&
            cur_items == (uint64_t)(uintptr_t)k_z52_menu_items[i].sub_items) {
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
        if (target == Z52_MENU_TARGET_CUSTOM) {
            void *badge_w = fw_row_value(window, desc->parent_item_id, FW_MENU_BADGE_WIDGET);
            if (badge_w) {
                fw_widget_show(badge_w, 0u);
            }
        }
        void *row_w = fw_widget_find(desc->parent_item_id, (uint8_t *)window + 0x18);
        if (row_w) {
            fw_text_bind(row_w, 0u);
            fw_text_bind(row_w, desc->label_slot);
            fw_row_enable(row_w, 0u);
        }
        if (desc->on_parent_refresh) {
            desc->on_parent_refresh(window);
        }
    }
}

static uint64_t z52_menu_parent_entry(
    void *window, uint32_t target, uint64_t (*stock_entry)(void *), uint32_t unhide_custom) {
    z52_menu_state()->video_entry_cnt++;
    z52_menu_refresh_all_texts();
    uint64_t ret = stock_entry ? stock_entry(window) : 0ULL;
    if (unhide_custom) {
        for (uint32_t i = 0u; i < Z52_MENU_ITEM_COUNT; i++) {
            const z52_menu_item_desc_t *desc = &k_z52_menu_items[i];
            if (desc->target != target) {
                continue;
            }
            int32_t ridx = fw_row_index(window, desc->parent_item_id);
            if (ridx >= 0) {
                fw_hide_row(window, (uint32_t)ridx, 0u);
            }
        }
    }
    bind_target_rows(window, target);
    return ret;
}

static uint64_t z52_menu_parent_refresh(
    void *window, uint32_t target, uint64_t (*stock_refresh)(void *)) {
    uint64_t ret = stock_refresh ? stock_refresh(window) : 0ULL;
    z52_menu_state()->video_refresh_cnt++;
    bind_target_rows(window, target);
    return ret;
}

static uint32_t leaf_count(const z52_menu_item_desc_t *desc) {
    if (desc->kind == Z52_MENU_KIND_MANAGER) return Z52_UI_MAX_DIR_FILES;
    if (desc->kind == Z52_MENU_KIND_LIST) return z52_ui_ram()->count;
    return desc->option_count;
}

#if Z52_HAS_MANAGER
static void manager_render(void *window, const z52_menu_item_desc_t *desc) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    uint64_t page = k_sub_page_va[desc->sub_domain];
    const uint64_t *events = r->am_view == Z52_AM_VIEW_HOME ? desc->sub_events : z52_nested_events;
    *(volatile uint64_t *)(uintptr_t)(page + 0x18u) = (uintptr_t)events;
    const char *title = r->am_status[0] ? r->am_status :
        r->am_view == Z52_AM_VIEW_IMPORT_OPTIONS ? r->am_owner->option_title :
        r->am_view == Z52_AM_VIEW_IMPORT_FILES ? "Select file" :
        r->am_view == Z52_AM_VIEW_IMPORT_SLOTS ? "Save to slot" :
        r->am_view == Z52_AM_VIEW_DELETE_SLOTS ? "Delete from library" : desc->title;
    fw_text_store(title, Z52_SLOT_SUB_TITLE, FW_TEXT_STYLE_TITLE);
    void *tw = fw_widget_find(FW_MENU_TITLE_WIDGET, (uint8_t *)window + 0x18);
    if (tw) {
        fw_text_bind(tw, 0);
        fw_text_bind(tw, Z52_SLOT_SUB_TITLE);
    }
    void *sub = fw_widget_find(Z52_LIST_SUBTITLE_WIDGET, (uint8_t *)window + 0x18);
    if (sub) {
        const char *context = r->count <= 6u ? z52_asset_mgr_context() : NULL;
        if (context) {
            z52_menu_set_label(context, Z52_LIST_SUBTITLE);
            fw_text_bind(sub, 0);
            fw_text_bind(sub, Z52_LIST_SUBTITLE);
        }
        fw_widget_show(sub, context != NULL);
    }
    /* Widgets are created once on entry. Hide the unused tail from both
     * drawing and native navigation, including wrap-around. */
    for (uint32_t i = 0; i < Z52_UI_MAX_DIR_FILES; ++i) {
        fw_hide_row(window, i, i >= r->count);
        if (i >= r->count) continue;
        void *arrow = fw_row_value(window, desc->opt_item_base + i, FW_MENU_CHEVRON_WIDGET);
        uint32_t branch = r->am_view == Z52_AM_VIEW_HOME ||
                          r->am_view == Z52_AM_VIEW_IMPORT_FILES ||
                          r->am_view == Z52_AM_VIEW_IMPORT_OPTIONS;
        if (arrow) fw_widget_show(arrow, branch);
        z52_menu_set_label(desc->get_option_label(i), Z52_LIST_BASE + i);
        void *w = fw_widget_find(desc->opt_item_base + i, (uint8_t *)window + 0x18);
        if (w) {
            fw_text_bind(w, 0);
            fw_text_bind(w, Z52_LIST_BASE + i);
        }
    }
    *(volatile uint16_t *)(uintptr_t)(page + 0x20u) = (uint16_t)r->count;
    fw_set_cursor(window, desc->opt_item_base + r->cursor);
}

/* Repeat the clean-list layout sequence at the end of native entry. */
static void manager_redraw(void *window, const z52_menu_item_desc_t *desc) {
    uint8_t *w = window;
    uint32_t old = *(volatile uint16_t *)(w + 0x32) + *(volatile uint16_t *)(w + 0x58);
    if (old < Z52_UI_MAX_DIR_FILES) fw_menu_highlight(window, old, 0u);
    manager_render(window, desc);
    fw_menu_highlight(window, z52_ui_ram()->cursor, 1u);
    fw_menu_layout_rows(window);
    fw_menu_layout_view(window);
    fw_menu_scroll_cursor(window);
    fw_menu_scrollbar(window);
    fw_menu_draw_list((uint8_t *)window + 0x18, fw_menu_list_predicate);
    fw_menu_present(fw_menu_frame_predicate, 3u, 7u);
}

void z52_menu_back_custom(struct z52_nav *n) {
    if (!n || !n->window) return;
    uint8_t *w = n->window;
    uint32_t idx = z52_menu_state()->active_custom_idx;
    if (idx >= Z52_MENU_ITEM_COUNT) return;
    const z52_menu_item_desc_t *desc = &k_z52_menu_items[idx];
    if (desc->kind != Z52_MENU_KIND_MANAGER ||
        find_active_custom_item_in_domain(desc->sub_domain) != (int)idx) return;
    z52_asset_mgr_back(*(volatile uint16_t *)(w + 0x32) + *(volatile uint16_t *)(w + 0x58));
    manager_redraw(w, desc);
}
#endif

static uint64_t z52_menu_sub_entry_domain(
    void *window, uint32_t sub_domain, uint64_t (*stock_entry)(void *)) {
    int idx = find_active_custom_item_in_domain(sub_domain);
    if (idx < 0) {
        return stock_entry ? stock_entry(window) : 0ULL;
    }
    const z52_menu_item_desc_t *desc = &k_z52_menu_items[(uint32_t)idx];
    z52_menu_state()->sub_entry_cnt++;

    fw_text_store(desc->title, Z52_SLOT_SUB_TITLE, FW_TEXT_STYLE_TITLE);
    void *title = fw_widget_find(FW_MENU_TITLE_WIDGET, (uint8_t *)window + 0x18);
    if (title) {
        fw_text_bind(title, Z52_SLOT_SUB_TITLE);
        fw_widget_show(title, 1u);
    }
#if Z52_HAS_MANAGER
    if (desc->kind == Z52_MENU_KIND_MANAGER) {
        manager_render(window, desc);
        return 0ULL;
    }
#endif
    if (desc->kind == Z52_MENU_KIND_PANEL) {
        if (fw_entry_guard() != 1u) {
            uint64_t w = (uint64_t)(uintptr_t)window;
            *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = 0u;
            *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = 0u;
            fw_set_cursor(window, desc->opt_item_base);
        }
        return 0ULL;
    }
    uint32_t active_id = desc->opt_item_base + (desc->kind == Z52_MENU_KIND_LIST ? z52_ui_ram()->cursor : clamped_value(desc));
    if (fw_entry_guard() != 1u) {
        uint64_t w = (uint64_t)(uintptr_t)window;
        *(volatile uint16_t *)(uintptr_t)(w + 0x32u) = 0u;
        *(volatile uint16_t *)(uintptr_t)(w + 0x58u) = 0u;
        fw_set_cursor(window, active_id);
    }
    return fw_set_mark(window, active_id, 1u);
}

/* Restore stock Video sub-page 0x114 descriptor if the stock row is ever opened */
void z52_menu_restore_stock_sub(struct z52_nav *n) {
    (void)n;
    z52_menu_state()->active_custom_idx = 0xFFFFFFFFu;
    set_sub_descriptor_for(
        Z52_SUB_DOMAIN_VIDEO,
        FW_STOCK_SUB_ELEMENTS,
        FW_STOCK_SUB_ITEMS,
        FW_STOCK_SUB_EVENTS,
        2u,
        0u
    );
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

    if (desc->on_open) {
        desc->on_open();
    }

    const void *elements = z52_menu_sub_elements;
#if Z52_HAS_MANAGER
    if (desc->kind == Z52_MENU_KIND_MANAGER) elements = z52_manager_elements;
#endif
    set_sub_descriptor_for(
        desc->sub_domain,
        (uint64_t)(uintptr_t)elements,
        (uint64_t)(uintptr_t)desc->sub_items,
        (uint64_t)(uintptr_t)desc->sub_events,
        (uint16_t)leaf_count(desc),
        1u
    );
    if (desc->kind == Z52_MENU_KIND_MANAGER) return;
    uint32_t base = desc->kind == Z52_MENU_KIND_LIST ? Z52_LIST_BASE : Z52_SLOT_SUB_OPT_BASE;
    for (uint32_t i = 0u; i < leaf_count(desc); i++) {
        const char *lbl = desc->get_option_label ? desc->get_option_label(i) : NULL;
        if (!lbl || lbl[0] == '\0') {
            lbl = desc->options[i];
        }
        z52_menu_set_label(lbl, base + i);
    }
}

uint32_t z52_menu_guard_custom(void) {
    return 1u;
}

uint32_t z52_menu_guard_parent(void) {
    return fw_parent_guard();
}

/* Shared OK handler for all domain-isolated custom leaf sub-pages */
void z52_menu_pick_custom(struct z52_nav *n) {
    if (!n || !n->window) {
        return;
    }
    uint64_t w = (uint64_t)(uintptr_t)n->window;
    uint64_t page_va = *(volatile const uint64_t *)(uintptr_t)(w + 0x50u);

    int sub_domain = -1;
    for (uint32_t d = 0u; d < Z52_SUB_DOMAIN_COUNT; d++) {
        if (page_va == k_sub_page_va[d]) {
            sub_domain = (int)d;
            break;
        }
    }
    if (sub_domain < 0) {
        return;
    }
    int idx = find_active_custom_item_in_domain((uint32_t)sub_domain);
    if (idx < 0) {
        return;
    }
    const z52_menu_item_desc_t *desc = &k_z52_menu_items[(uint32_t)idx];
    uint32_t visible = desc->kind == Z52_MENU_KIND_MANAGER ? z52_ui_ram()->count : leaf_count(desc);
    if (*(volatile const uint16_t *)(uintptr_t)(page_va + 0x20ULL) != visible) {
        return;
    }
    uint32_t row = (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x32u) +
                   (uint32_t)*(volatile const uint16_t *)(uintptr_t)(w + 0x58u);
    if (row >= visible || row >= leaf_count(desc)) {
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
#if Z52_HAS_MANAGER
    if (desc->kind == Z52_MENU_KIND_MANAGER) {
        manager_redraw(n->window, desc);
    }
#endif
    if (desc->kind == Z52_MENU_KIND_PANEL) {
        for (uint32_t i = 0u; i < desc->option_count; i++) {
            const char *lbl = desc->get_option_label ? desc->get_option_label(i) : NULL;
            if (!lbl || lbl[0] == '\0') {
                lbl = desc->options[i];
            }
            z52_menu_set_label(lbl, Z52_SLOT_SUB_OPT_BASE + i);
            void *row_w = fw_widget_find(desc->opt_item_base + i, (uint8_t *)n->window + 0x18);
            if (row_w) {
                fw_text_bind(row_w, 0u);
                fw_text_bind(row_w, Z52_SLOT_SUB_OPT_BASE + i);
            }
        }
        /* Same redraw sequence as cursor movement, without moving the cursor. */
        fw_menu_draw_list((uint8_t *)n->window + 0x18, fw_menu_list_predicate);
        fw_menu_present(fw_menu_frame_predicate, 3u, 7u);
    }
    z52_menu_refresh_all_texts();
}
