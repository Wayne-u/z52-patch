#ifndef Z52_RAM_H
#define Z52_RAM_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"

/*
 * Unified 64 KB RW state RAM layout at Z52_STATE_RAM_VA (0x0A165F0000).
 *
 *   +0x0000 .. +0x00FF (256 B)    : Fixed core runtime services (z52_core_ram_t)
 *   +0x0100 .. +0xFFFF (63.75 KB) : Feature state arena allocated by PatchBuilder
 *                                   (emitted into build/<name>/gen/z52_ram_slots.h)
 */

typedef struct z52_gate_state {
    uint32_t magic;          /* +0x00: Z52_GATE_MAGIC once initialized */
    uint32_t version;        /* +0x04: Z52_GATE_VERSION */
    uint32_t state;          /* +0x08: Z52_STATE_* */
    uint32_t cmd;            /* +0x0C: Z52_CMD_* (consumed by z52_gate_poll) */
    uint32_t feature_mask;   /* +0x10: enabled feature bits when ARMED */
    uint32_t arm_source;     /* +0x14: Z52_ARM_SRC_* */
    uint32_t ever_armed;     /* +0x18: latched 1 once armed; blocks FW update */
    uint32_t poll_count;     /* +0x1C: heartbeat incremented by z52_gate_poll */
    uint32_t last_probe_rc;  /* +0x20: last SD .arm probe status */
    uint32_t reserved[7];    /* +0x24..+0x3F: padded to 64 bytes */
} z52_gate_state_t;

typedef struct z52_persist_state {
    uint32_t valid;          /* +0x00: 1 if valid persisted word decoded */
    uint32_t last_payload;   /* +0x04: last 16-bit payload read/written */
    uint32_t save_count;     /* +0x08: number of SNOR flush requests */
    uint32_t reserved[5];    /* +0x0C..+0x1F: padded to 32 bytes */
} z52_persist_state_t;

typedef struct z52_menu_state {
    uint32_t video_entry_cnt;    /* +0x00 */
    uint32_t video_refresh_cnt;  /* +0x04 */
    uint32_t open_custom_cnt;    /* +0x08 */
    uint32_t sub_entry_cnt;      /* +0x0C */
    uint32_t pick_cnt;           /* +0x10 */
    uint32_t active_custom_idx;  /* +0x14: 0..N-1 or 0xFFFFFFFFu (stock) */
    uint32_t last_picked_item;   /* +0x18 */
    uint32_t last_picked_row;    /* +0x1C */
} z52_menu_state_t;

typedef struct z52_osd_state {
    uint32_t active_mask;    /* +0x00: bitmask of currently drawn overlays */
    uint32_t draw_count;     /* +0x04 */
    uint32_t reserved[6];    /* +0x08..+0x1F: padded to 32 bytes */
} z52_osd_state_t;

typedef struct z52_core_ram {
    z52_gate_state_t    gate;             /* +0x00 (64 B) */
    z52_persist_state_t persist;          /* +0x40 (32 B) */
    z52_menu_state_t    menu;             /* +0x60 (32 B) */
    uint64_t            _pad_font_pre;    /* +0x80 (8 B) -> aligns menu_font_rec to +0x88 */
    uint64_t            menu_font_rec[2]; /* +0x88 (16 B): ((va - FW_FONT_CACHE_VA) & 15) == 0 */
    uint64_t            _pad_font_post;   /* +0x98 (8 B) */
    z52_osd_state_t     osd;              /* +0xA0 (32 B) */
    uint8_t             _reserved[0x40];  /* +0xC0..+0xFF (64 B) */
} z52_core_ram_t;

_Static_assert(offsetof(z52_core_ram_t, gate) == 0x00u, "gate offset");
_Static_assert(offsetof(z52_core_ram_t, persist) == 0x40u, "persist offset");
_Static_assert(offsetof(z52_core_ram_t, menu) == 0x60u, "menu offset");
_Static_assert((offsetof(z52_core_ram_t, menu_font_rec) & 15u) == 8u, "font record must match FW_FONT_CACHE_VA mod 16 == 8");
_Static_assert(offsetof(z52_core_ram_t, osd) == 0xA0u, "osd offset");
_Static_assert(sizeof(z52_core_ram_t) == 0x100u, "core RAM block must be 256 bytes");

static inline volatile z52_core_ram_t *z52_core_ram(void) {
    return (volatile z52_core_ram_t *)(uintptr_t)Z52_STATE_RAM_VA;
}

#if defined(__has_include)
#  if __has_include("z52_ram_slots.h")
#    include "z52_ram_slots.h"
#  endif
#endif

#endif /* Z52_RAM_H */
