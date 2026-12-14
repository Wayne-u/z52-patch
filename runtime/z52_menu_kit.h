#ifndef Z52_MENU_KIT_H
#define Z52_MENU_KIT_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Reusable native Nikon Z5 II Multi-Menu (Photo 0x01A / Video 0x105 / Setup 0x297)
 * & Sub-page 0x114 framework.
 *
 * Features register menu rows declaratively via MenuItemSpec(target="photo"|"video"|"setup")
 * in feature.py, or dynamically at boot from WL.PATCH via z52_menu_register_dynamic().
 */

struct z52_nav {
    void    *window;
    uint32_t code;
    uint32_t next;
};

#define Z52_MENU_KIND_CHOICE  0u
#define Z52_MENU_KIND_TOGGLE  1u

#define Z52_MENU_TARGET_PHOTO 0u
#define Z52_MENU_TARGET_VIDEO 1u
#define Z52_MENU_TARGET_SETUP 2u
#define Z52_MENU_TARGET_COUNT 3u

#define Z52_MENU_MAX_DYNAMIC  4u

typedef struct z52_menu_item {
    const char        *title;
    const char *const *options;
    uint32_t           option_count;
    uint32_t           kind;
    uint32_t         (*get_value)(void);
    void             (*on_pick)(uint32_t idx);
} z52_menu_item_t;

typedef struct z52_menu_item_desc {
    const char        *title;
    const char *const *options;
    uint32_t           option_count;
    uint32_t           kind;
    uint32_t           target;
    uint32_t           parent_item_id;
    uint32_t           opt_item_base;
    uint32_t           label_slot;
    uint32_t           value_slot;
    const uint32_t   (*sub_items)[11];
    const uint64_t    *sub_events;
    uint32_t         (*get_value)(void);
    void             (*on_pick)(uint32_t idx);
} z52_menu_item_desc_t;

/* Compact RW registry stored inside z52_core_ram()->_reserved (56 B <= 64 B) */
typedef struct z52_menu_dyn_reg {
    uint32_t magic;
    uint32_t count;
    uint32_t targets[Z52_MENU_MAX_DYNAMIC];
    uint64_t items[Z52_MENU_MAX_DYNAMIC];
} z52_menu_dyn_reg_t;

#define Z52_MENU_DYN_MAGIC 0x5A354D44u /* "Z5MD" */

_Static_assert(sizeof(z52_menu_dyn_reg_t) <= 0x40u, "dynamic menu registry must fit in core RAM reserved area");

static inline volatile z52_menu_state_t *z52_menu_state(void) {
    return &z52_core_ram()->menu;
}

static inline volatile z52_menu_dyn_reg_t *z52_menu_dyn_reg(void) {
    return (volatile z52_menu_dyn_reg_t *)(uintptr_t)(Z52_STATE_RAM_VA + 0xC0ULL);
}

void z52_menu_refresh_all_texts(void);

/* Runtime dynamic registration API for WL.PATCH modules (returns slot index 0..3 or < 0 on error) */
int  z52_menu_register_dynamic(uint32_t target, const z52_menu_item_t *item);

#endif /* Z52_MENU_KIT_H */
