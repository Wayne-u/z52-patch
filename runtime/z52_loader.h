#ifndef Z52_LOADER_H
#define Z52_LOADER_H

#include <stddef.h>
#include <stdint.h>
#include "z52_loader_api.h"

/*
 * Resident Flash-Once Loader (v2) runtime state & generic trampoline macros.
 *
 * Lives in the top 4 KB of STATE_RAM_VA (0x0A165FF000..0x0A165FFFFF),
 * guaranteed disjoint from z52_core_ram_t (+0x0000..+0x00FF), feature arena
 * (+0x0100..+0xCFFF), ISP MIPU_LV (+0xD000), and DISP VA (+0xE000).
 */

#ifndef Z52_RAM_LOADER_VA
#define Z52_RAM_LOADER_VA         0x0A165FF000ULL
#endif
#define Z52_LOADER_MAGIC          0x5A353244u  /* "Z52D" */

#define Z52_LOADER_MAX_TICKS      16u
#define Z52_LOADER_MAX_SUBS       3u           /* Per hook slot per stage (64 slots x 2 x 3 fits in 4 KB) */

/* Fixed offsets verified by _Static_assert below (used by b_cond_skip fast-path asm) */
#define Z52_LOADER_ST_LOADED_OFF       0x008u
#define Z52_LOADER_RAM_HOOK_COUNTS_OFF 0xCC0u
#define Z52_LOADER_RAM_API_OFF         0xD40u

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

/* First 64 bytes remain layout-compatible with tools/z52_ctl.py across v1/v2 */
typedef struct z52_loader_state {
    uint32_t magic;          /* +0x00: Z52_LOADER_MAGIC ("Z52D") */
    uint32_t abi_version;    /* +0x04: Z52_LOADER_ABI_VERSION (2) */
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
    uint32_t loader_id;      /* +0x38: resident loader_id (v2; previously reserved[0]) */
    uint32_t active_slots;   /* +0x3C: active logical slot count (v2; previously reserved[1]) */
} z52_loader_state_t;

_Static_assert(sizeof(z52_loader_state_t) == 64u, "z52_loader_state_t must be 64 bytes");

typedef struct z52_loader_ram {
    z52_loader_state_t st;
    z52_tick_cb_t      ticks[Z52_LOADER_MAX_TICKS];
    z52_hook_cb_t      hooks[Z52_LOADER_MAX_SLOTS][2][Z52_LOADER_MAX_SUBS];
    uint8_t            hook_counts[Z52_LOADER_MAX_SLOTS][2];
    z52_loader_api_t   api;
    uint32_t           no_file_retries;  /* consecutive mounted-but-NO_FILE probes */
    uint32_t           read_err_retries; /* consecutive transient FS read errors */
    uint32_t           load_in_progress; /* atomic re-entrancy guard for try_load() */
    uint32_t           last_mounted;     /* previous mount state for hot-plug retry */
} z52_loader_ram_t;

#if defined(__aarch64__) || defined(__LP64__)
_Static_assert(offsetof(z52_loader_ram_t, st.loaded) == Z52_LOADER_ST_LOADED_OFF,
               "st.loaded offset changed (update b_cond_skip fast-path asm)");
_Static_assert(offsetof(z52_loader_ram_t, hook_counts) == Z52_LOADER_RAM_HOOK_COUNTS_OFF,
               "hook_counts offset changed (update b_cond_skip fast-path asm)");
_Static_assert(offsetof(z52_loader_ram_t, api) == Z52_LOADER_RAM_API_OFF,
               "api offset changed (update z52_ctl.py)");
#endif
_Static_assert(sizeof(z52_loader_ram_t) <= 0x1000u, "z52_loader_ram_t must fit within 4 KB");
_Static_assert(Z52_RAM_LOADER_VA == 0x0A165FF000ULL,
               "Z52_RAM_LOADER_VA changed (update b_cond_skip fast-path movz/movk)");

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

/*
 * Generic Layer-2 AArch64 trampoline templates (instantiated in gen/z52_loader_tramps_gen.c).
 * Zero business policy, zero target-specific knowledge.
 *
 * 1) Z52_DEFINE_TRAMPOLINE ("bl" and "b_call"):
 *    Saves x29/x30 and x0..x7, dispatches stage=0 (before), reloads x0..x7,
 *    calls the original stock callee via BL, saves x0..x1, dispatches stage=1
 *    (after), reloads x0..x1, restores x29/x30, and returns cleanly.
 *
 * 2) Z52_DEFINE_TRAMPOLINE_TAIL_REGS ("b_tail_regs"):
 *    For intra-function straight-line block-tail B sites where arbitrary GPRs
 *    (x0..x28) and FP/SIMD regs (q0..q8) are live across the jump. Saves x29/x30,
 *    x0..x28, and q0..q8, dispatches stage=0 with regs=&x0..x28, reloads all
 *    registers (including modifications to regs[0..28]), and leaves via B.
 *
 * 3) Z52_DEFINE_COND_SKIP_TRAMPOLINE ("b_cond_skip"):
 *    Replaces a single position-independent stock instruction with `B tramp`.
 *    - Fast-path (loaded == 0 OR before_count == 0): executes `.inst orig_insn`
 *      directly and branches to fallthrough_sym with ZERO register or NZCV clobber.
 *    - Active path: saves x29/x30, x0..x28, PSTATE.NZCV (regs[29]), skip=0 (regs[30]),
 *      and q0..q8; dispatches stage=0 (before) with regs=&x0; restores q0..q8, NZCV,
 *      x0..x28, x29/x30, and SP; if skip != 0 branches to skip_sym, else executes
 *      `.inst orig_insn` and branches to fallthrough_sym.
 */
#define Z52_DEFINE_TRAMPOLINE(fn_name, slot_id_str, orig_sym)               \
    __attribute__((naked)) void fn_name(void) {                             \
        __asm__ volatile(                                                   \
            "sub sp, sp, #80\n"                                             \
            "stp x29, x30, [sp, #0]\n"                                      \
            "mov x29, sp\n"                                                 \
            "stp x0, x1, [sp, #16]\n"                                       \
            "stp x2, x3, [sp, #32]\n"                                       \
            "stp x4, x5, [sp, #48]\n"                                       \
            "stp x6, x7, [sp, #64]\n"                                       \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #0\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x2, x3, [sp, #32]\n"                                       \
            "ldp x4, x5, [sp, #48]\n"                                       \
            "ldp x6, x7, [sp, #64]\n"                                       \
            "bl " orig_sym "\n"                                             \
            "stp x0, x1, [sp, #16]\n"                                       \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #1\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #80\n"                                             \
            "ret\n"                                                         \
        );                                                                  \
    }

#define Z52_DEFINE_TRAMPOLINE_TAIL_REGS(fn_name, slot_id_str, orig_sym)     \
    __attribute__((naked)) void fn_name(void) {                             \
        __asm__ volatile(                                                   \
            "sub sp, sp, #400\n"                                            \
            "stp x29, x30, [sp, #0]\n"                                      \
            "mov x29, sp\n"                                                 \
            "stp x0, x1, [sp, #16]\n"                                       \
            "stp x2, x3, [sp, #32]\n"                                       \
            "stp x4, x5, [sp, #48]\n"                                       \
            "stp x6, x7, [sp, #64]\n"                                       \
            "stp x8, x9, [sp, #80]\n"                                       \
            "stp x10, x11, [sp, #96]\n"                                     \
            "stp x12, x13, [sp, #112]\n"                                    \
            "stp x14, x15, [sp, #128]\n"                                    \
            "stp x16, x17, [sp, #144]\n"                                    \
            "stp x18, x19, [sp, #160]\n"                                    \
            "stp x20, x21, [sp, #176]\n"                                    \
            "stp x22, x23, [sp, #192]\n"                                    \
            "stp x24, x25, [sp, #208]\n"                                    \
            "stp x26, x27, [sp, #224]\n"                                    \
            "str x28, [sp, #240]\n"                                         \
            "stp q0, q1, [sp, #256]\n"                                      \
            "stp q2, q3, [sp, #288]\n"                                      \
            "stp q4, q5, [sp, #320]\n"                                      \
            "stp q6, q7, [sp, #352]\n"                                      \
            "str q8, [sp, #384]\n"                                          \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #0\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldr q8, [sp, #384]\n"                                          \
            "ldp q6, q7, [sp, #352]\n"                                      \
            "ldp q4, q5, [sp, #320]\n"                                      \
            "ldp q2, q3, [sp, #288]\n"                                      \
            "ldp q0, q1, [sp, #256]\n"                                      \
            "ldr x28, [sp, #240]\n"                                         \
            "ldp x26, x27, [sp, #224]\n"                                    \
            "ldp x24, x25, [sp, #208]\n"                                    \
            "ldp x22, x23, [sp, #192]\n"                                    \
            "ldp x20, x21, [sp, #176]\n"                                    \
            "ldp x18, x19, [sp, #160]\n"                                    \
            "ldp x16, x17, [sp, #144]\n"                                    \
            "ldp x14, x15, [sp, #128]\n"                                    \
            "ldp x12, x13, [sp, #112]\n"                                    \
            "ldp x10, x11, [sp, #96]\n"                                     \
            "ldp x8, x9, [sp, #80]\n"                                       \
            "ldp x6, x7, [sp, #64]\n"                                       \
            "ldp x4, x5, [sp, #48]\n"                                       \
            "ldp x2, x3, [sp, #32]\n"                                       \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #400\n"                                            \
            "b " orig_sym "\n"                                              \
        );                                                                  \
    }

#define Z52_DEFINE_COND_SKIP_TRAMPOLINE(fn_name, slot_id_str, orig_insn_hex, fallthrough_sym, skip_sym) \
    __attribute__((naked)) void fn_name(void) {                             \
        __asm__ volatile(                                                   \
            /* Fast-path check: zero register & zero NZCV clobber */        \
            "stp x16, x17, [sp, #-16]!\n"                                   \
            "movz x16, #0xF000\n"                                           \
            "movk x16, #0x165F, lsl #16\n"                                  \
            "movk x16, #0x000A, lsl #32\n"                                  \
            "ldr w17, [x16, #8]\n"                                          \
            "cbz w17, 1f\n"                                                 \
            "ldrb w17, [x16, #(0xCC0 + (" slot_id_str " * 2))]\n"           \
            "cbz w17, 1f\n"                                                 \
            "ldp x16, x17, [sp], #16\n"                                     \
            /* Active path: save full GPR/NZCV/skip/FP frame (416 B) */     \
            "sub sp, sp, #416\n"                                            \
            "stp x29, x30, [sp, #0]\n"                                      \
            "mov x29, sp\n"                                                 \
            "stp x0, x1, [sp, #16]\n"                                       \
            "stp x2, x3, [sp, #32]\n"                                       \
            "stp x4, x5, [sp, #48]\n"                                       \
            "stp x6, x7, [sp, #64]\n"                                       \
            "stp x8, x9, [sp, #80]\n"                                       \
            "stp x10, x11, [sp, #96]\n"                                     \
            "stp x12, x13, [sp, #112]\n"                                    \
            "stp x14, x15, [sp, #128]\n"                                    \
            "stp x16, x17, [sp, #144]\n"                                    \
            "stp x18, x19, [sp, #160]\n"                                    \
            "stp x20, x21, [sp, #176]\n"                                    \
            "stp x22, x23, [sp, #192]\n"                                    \
            "stp x24, x25, [sp, #208]\n"                                    \
            "stp x26, x27, [sp, #224]\n"                                    \
            "mrs x0, nzcv\n"                                                \
            "stp x28, x0, [sp, #240]\n"                                     \
            "stp xzr, xzr, [sp, #256]\n"                                    \
            "stp q0, q1, [sp, #272]\n"                                      \
            "stp q2, q3, [sp, #304]\n"                                      \
            "stp q4, q5, [sp, #336]\n"                                      \
            "stp q6, q7, [sp, #368]\n"                                      \
            "str q8, [sp, #400]\n"                                          \
            "mov w0, #" slot_id_str "\n"                                    \
            "mov w1, #0\n"                                                  \
            "add x2, sp, #16\n"                                             \
            "bl z52_loader_dispatch_hook\n"                                 \
            "ldr q8, [sp, #400]\n"                                          \
            "ldp q6, q7, [sp, #368]\n"                                      \
            "ldp q4, q5, [sp, #336]\n"                                      \
            "ldp q2, q3, [sp, #304]\n"                                      \
            "ldp q0, q1, [sp, #272]\n"                                      \
            "ldr x0, [sp, #248]\n"                                          \
            "msr nzcv, x0\n"                                                \
            "ldr x28, [sp, #240]\n"                                         \
            "ldp x26, x27, [sp, #224]\n"                                    \
            "ldp x24, x25, [sp, #208]\n"                                    \
            "ldp x22, x23, [sp, #192]\n"                                    \
            "ldp x20, x21, [sp, #176]\n"                                    \
            "ldp x18, x19, [sp, #160]\n"                                    \
            "ldp x16, x17, [sp, #144]\n"                                    \
            "ldp x14, x15, [sp, #128]\n"                                    \
            "ldp x12, x13, [sp, #112]\n"                                    \
            "ldp x10, x11, [sp, #96]\n"                                     \
            "ldp x8, x9, [sp, #80]\n"                                       \
            "ldp x6, x7, [sp, #64]\n"                                       \
            "ldp x4, x5, [sp, #48]\n"                                       \
            "ldp x2, x3, [sp, #32]\n"                                       \
            "ldr x0, [sp, #256]\n"                                          \
            "cbnz x0, 2f\n"                                                 \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #416\n"                                            \
            ".inst " orig_insn_hex "\n"                                     \
            "b " fallthrough_sym "\n"                                       \
            "1:\n"                                                          \
            "ldp x16, x17, [sp], #16\n"                                     \
            ".inst " orig_insn_hex "\n"                                     \
            "b " fallthrough_sym "\n"                                       \
            "2:\n"                                                          \
            "ldp x0, x1, [sp, #16]\n"                                       \
            "ldp x29, x30, [sp, #0]\n"                                      \
            "add sp, sp, #416\n"                                            \
            "b " skip_sym "\n"                                              \
        );                                                                  \
    }

#endif /* Z52_LOADER_H */
