#ifndef Z52_MENU_KIT_H
#define Z52_MENU_KIT_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Reusable native Nikon Z5 II Multi-Domain Menu Framework:
 *   - Photo Shooting Menu (0x01A)         -> Photo leaf sub-page 0x0BC (green camera icon)
 *   - Video Recording Menu (0x105)        -> Video leaf sub-page 0x114 (green camcorder icon)
 *   - Custom Settings a..g (0x18A)        -> Custom leaf sub-page 0x23F (pencil icon)
 *   - Setup -> Camera sounds (0x2D5)      -> Setup leaf sub-page 0x2D7 (orange wrench icon)
 *   - Setup Menu (0x297)                  -> Setup leaf sub-page 0x2D7 (orange wrench icon)
 *
 * Each menu target uses its own stock event table and its own domain-isolated
 * leaf sub-page so the left sidebar icon never jumps across menus.
 *
 * Parent rows display short_options (3..5 chars) using Nikon's native right-column
 * value style (0x46), preventing overlap with the trailing '>' chevron.
 */

struct z52_nav {
    void    *window;
    uint32_t code;
    uint32_t next;
};

#define Z52_MENU_KIND_CHOICE        0u
#define Z52_MENU_KIND_TOGGLE        1u
#define Z52_MENU_KIND_LIST          3u
#define Z52_MENU_KIND_MANAGER       4u
#define Z52_MENU_KIND_PANEL         2u /* Multi-row in-place cyclic parameter panel */

#define Z52_MENU_TARGET_PHOTO       0u
#define Z52_MENU_TARGET_VIDEO       1u
#define Z52_MENU_TARGET_SETUP       2u
#define Z52_MENU_TARGET_CUSTOM      3u
#define Z52_MENU_TARGET_CAM_SOUNDS  4u
#define Z52_MENU_TARGET_COUNT       5u

/* 4 domain-isolated leaf sub-pages */
#define Z52_SUB_DOMAIN_PHOTO        0u /* 0x0BC */
#define Z52_SUB_DOMAIN_VIDEO        1u /* 0x114 */
#define Z52_SUB_DOMAIN_CUSTOM       2u /* 0x23F */
#define Z52_SUB_DOMAIN_SETUP        3u /* 0x2D7 */
#define Z52_SUB_DOMAIN_COUNT        4u

#define Z52_MENU_MAX_DYNAMIC        4u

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
    const char *const *short_options;
    uint32_t           option_count;
    uint32_t           kind;
    uint32_t           target;
    uint32_t           sub_domain;
    uint32_t           parent_item_id;
    uint32_t           opt_item_base;
    uint32_t           label_slot;
    uint32_t           value_slot;
    const uint32_t   (*sub_items)[11];
    const uint64_t    *sub_events;
    uint32_t         (*get_value)(void);
    void             (*on_pick)(uint32_t idx);
    void             (*on_open)(void);
    const char      *(*get_option_label)(uint32_t idx);
    const char      *(*get_short_label)(uint32_t idx);
    void             (*on_parent_refresh)(void *window);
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
void z52_menu_apply_font_slot(uint32_t slot);
void z52_menu_set_label(const char *text, uint32_t slot);
void z52_menu_set_value(const char *short_text, uint32_t slot);

/* Runtime dynamic registration API for WL.PATCH modules (returns slot index 0..3 or < 0 on error) */
int  z52_menu_register_dynamic(uint32_t target, const z52_menu_item_t *item);

#endif /* Z52_MENU_KIT_H */
