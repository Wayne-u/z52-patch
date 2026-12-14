#ifndef Z52_MENU_KIT_H
#define Z52_MENU_KIT_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Reusable native Nikon Z5 II Video Recording Menu & Sub-page 0x114 framework.
 *
 * Features register menu rows declaratively via MenuItemSpec in feature.py.
 * PatchBuilder generates gen/z52_menu_gen.h at build time; z52_menu_kit.c
 * drives all registered rows, native multi-language font matching, and
 * sub-page selection/callbacks with zero per-feature menu boilerplate.
 */

struct z52_nav {
    void    *window;
    uint32_t code;
    uint32_t next;
};

#define Z52_MENU_KIND_CHOICE 0u
#define Z52_MENU_KIND_TOGGLE 1u

typedef struct z52_menu_item_desc {
    const char        *title;
    const char *const *options;
    uint32_t           option_count;
    uint32_t           kind;
    uint32_t           parent_item_id;
    uint32_t           opt_item_base;
    uint32_t           label_slot;
    uint32_t           value_slot;
    const uint32_t   (*sub_items)[11];
    const uint64_t    *sub_events;
    uint32_t         (*get_value)(void);
    void             (*on_pick)(uint32_t idx);
} z52_menu_item_desc_t;

static inline volatile z52_menu_state_t *z52_menu_state(void) {
    return &z52_core_ram()->menu;
}

void z52_menu_refresh_all_texts(void);

#endif /* Z52_MENU_KIT_H */
