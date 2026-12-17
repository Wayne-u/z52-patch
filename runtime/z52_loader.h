#ifndef Z52_LOADER_H
#define Z52_LOADER_H

#include <stdint.h>
#include "z52_loader_api.h"

/*
 * Resident Flash-Once Loader runtime state & trampoline declarations.
 *
 * Lives in the top 4 KB of STATE_RAM_VA (0x0A165FF000..0x0A165FFFFF),
 * guaranteed disjoint from z52_core_ram_t (+0x0000..+0x00FF) and
 * RamAllocator feature slots (+0x0100 upward).
 */

#ifndef Z52_RAM_LOADER_VA
#define Z52_RAM_LOADER_VA         0x0A165FF000ULL
#endif
#define Z52_LOADER_MAGIC          0x5A353244u  /* "Z52D" */

#define Z52_LOADER_MAX_TICKS      16u
#define Z52_LOADER_MAX_SUBS       3u           /* Per hook slot per stage (64 slots x 2 x 3 fits in 4 KB) */

/* Loader source codes */
#define Z52_LOADER_SRC_NONE       0u
#define Z52_LOADER_SRC_SD_A       1u
#define Z52_LOADER_SRC_SD_B       2u
#define Z52_LOADER_SRC_QEMU_MB    3u
#define Z52_LOADER_SRC_SKIPPED    4u

/* Loader diagnostic status codes (mirrors wonder-lantern-z30 WL.LOG convention) */
#define Z52_LOADER_ST_IDLE        0x00u
#define Z52_LOADER_ST_OK          0x01u
#define Z52_LOADER_ST_NO_FILE     0x02u
#define Z52_LOADER_ST_READ_ERR    0x03u
#define Z52_LOADER_ST_BAD_HDR     0x04u
#define Z52_LOADER_ST_BAD_ABI     0x05u
#define Z52_LOADER_ST_BAD_ID      0x06u
#define Z52_LOADER_ST_BAD_CRC     0x07u
#define Z52_LOADER_ST_INIT_FAIL   0x0Eu
#define Z52_LOADER_ST_SKIPPED     0x0Fu

typedef struct z52_loader_state {
    uint32_t magic;          /* +0x00: Z52_LOADER_MAGIC ("Z52D") */
    uint32_t abi_version;    /* +0x04: Z52_LOADER_ABI_VERSION (1) */
    uint32_t loaded;         /* +0x08: 1 once WL.PATCH verified & initialized */
    uint32_t source;         /* +0x0C: Z52_LOADER_SRC_* */
    uint32_t patch_crc32;    /* +0x10: verified CRC32 of loaded WL.PATCH */
    uint32_t patch_size;     /* +0x14: total byte size of loaded WL.PATCH */
    uint32_t feature_mask;   /* +0x18: feature_mask from WL52 header */
    uint32_t tick_count;     /* +0x1C: number of registered tick callbacks */
    uint32_t hook_count;     /* +0x20: number of registered hook callbacks */
    uint32_t menu_count;     /* +0x24: number of registered dynamic menu items */
    uint32_t load_errors;    /* +0x28: cumulative load/validation error count */
    uint32_t last_status;    /* +0x2C: Z52_LOADER_ST_* */
    uint32_t probe_ticks;    /* +0x30: heartbeat ticks observed */
    uint32_t done;           /* +0x34: 1 once probing finished (loaded/skipped/timeout) */
    uint32_t reserved[2];    /* +0x38..+0x3F: padded to 64 bytes */
} z52_loader_state_t;

_Static_assert(sizeof(z52_loader_state_t) == 64u, "z52_loader_state_t must be 64 bytes");

typedef struct z52_loader_ram {
    z52_loader_state_t st;
    z52_tick_cb_t      ticks[Z52_LOADER_MAX_TICKS];
    z52_hook_cb_t      hooks[Z52_LOADER_MAX_SLOTS][2][Z52_LOADER_MAX_SUBS];
    uint8_t            hook_counts[Z52_LOADER_MAX_SLOTS][2];
    z52_loader_api_t   api;
} z52_loader_ram_t;

_Static_assert(sizeof(z52_loader_ram_t) <= 0x1000u, "z52_loader_ram_t must fit within 4 KB");

static inline volatile z52_loader_state_t *z52_loader_state(void) {
    return &((volatile z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA)->st;
}

/* Periodic tick called by z52_gate_poll(): probes/loads WL.PATCH and runs registered ticks. */
void z52_loader_tick(void);

/* Immediate load attempt (returns Z52_LOADER_ST_*). Safe to call once SD/mailbox is ready. */
uint32_t z52_loader_try_load(void);

/* Registration functions exposed in z52_loader_api_t */
int z52_loader_register_tick(z52_tick_cb_t fn);
int z52_loader_register_hook(uint32_t slot_id, uint32_t stage, z52_hook_cb_t fn);
int z52_loader_register_menu_item(uint32_t target, const void *item_ptr);

/* Trampoline dispatcher helper called by all fixed resident AArch64 trampolines */
void z52_loader_dispatch_hook(uint32_t slot_id, uint32_t stage, uint64_t *regs);

/* Fixed resident trampoline entry points (installed ONCE in eg2270_loader.bi) */
void z52_tramp_jpeg_kick_0(void);
void z52_tramp_jpeg_kick_1(void);
void z52_tramp_nraw_rate_0(void);
void z52_tramp_nraw_rate_1(void);
void z52_tramp_nraw_rate_2(void);
void z52_tramp_lv_window_0(void);
void z52_tramp_lv_window_1(void);
void z52_tramp_lv_window_2(void);
void z52_tramp_lv_window_3(void);
void z52_tramp_lv_mask_0(void);
void z52_tramp_lv_mask_1(void);
void z52_tramp_avcc_sps(void);
void z52_tramp_settings_save(void);
void z52_tramp_og_active_0(void);
void z52_tramp_og_active_1(void);
void z52_tramp_og_coded_0(void);
void z52_tramp_og_coded_1(void);
void z52_tramp_og_active_2(void);
void z52_tramp_og_reduced_0(void);
void z52_tramp_og_reduced_1(void);
void z52_tramp_og_reduced_2(void);
void z52_tramp_og_reduced_3(void);
void z52_tramp_og_reduced_4(void);
void z52_tramp_og_plan_0(void);
void z52_tramp_lv_disp_submit(void);
void z52_tramp_og_plan_1(void);
void z52_tramp_og_plan_type_mov(void);
void z52_tramp_og_dims_0(void);
void z52_tramp_og_dims_1(void);
void z52_tramp_og_dims_2(void);
void z52_tramp_og_dims_3(void);
void z52_tramp_og_dims_4(void);
void z52_tramp_og_sens_copy(void);
void z52_tramp_og_size_6k(void);
void z52_tramp_og_size_4k(void);
void z52_tramp_og_cls_0(void);
void z52_tramp_og_cls_1(void);
void z52_tramp_og_cls_2(void);
void z52_tramp_og_cls_3(void);
void z52_tramp_og_cls_4(void);
void z52_tramp_og_cls_5(void);
void z52_tramp_og_cls_6(void);
void z52_tramp_og_cls_7(void);
void z52_tramp_og_cls_8(void);
void z52_tramp_og_cls_9(void);
void z52_tramp_og_cls_10(void);
void z52_tramp_og_cls_11(void);
void z52_tramp_og_cls_12(void);
void z52_tramp_og_cls_13(void);
void z52_tramp_og_cls_14(void);
void z52_tramp_og_cls_15(void);
void z52_tramp_og_cls_16(void);
void z52_tramp_og_budget_0(void);
void z52_tramp_og_budget_1(void);
void z52_tramp_og_nraw_hdr_0(void);
void z52_tramp_og_nraw_hdr_1(void);
void z52_tramp_mipu_lv_s1_single(void);
void z52_tramp_mipu_lv_s1_dual(void);
void z52_tramp_mipu_lv_s2_single(void);
void z52_tramp_mipu_lv_s2_dual(void);

#endif /* Z52_LOADER_H */
