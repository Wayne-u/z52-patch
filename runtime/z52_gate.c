#include "z52_gate.h"

/*
 * Stock Z5 II C1.20 call sites hooked by the base gate:
 *   - 0x41013668: BL 0x40F11720 steady-state periodic RTOS log wrapper (heartbeat)
 *   - 0x40E86A04: BL 0x40C8F574 battery temperature setter (early boot init)
 */
extern uint64_t original_40f11720(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7);
extern void original_40c8f574(int temp_c);

static void z52_gate_init_if_needed(volatile z52_gate_state_t *st) {
    if (st->magic == Z52_GATE_MAGIC) {
        return;
    }
    st->version       = Z52_GATE_VERSION;
    st->state         = Z52_STATE_INERT;
    st->cmd           = Z52_CMD_NONE;
    st->feature_mask  = Z52_FEAT_ALL;
    st->arm_source    = Z52_ARM_SRC_NONE;
    st->ever_armed    = 0u;
    st->poll_count    = 0u;
    st->last_probe_rc = 0u;
    /* Barrier before publishing magic so readers never observe half-initialized state */
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_GATE_MAGIC;
}

/* Weak module tick hook overridden when feature modules (e.g. z52_log.c) are linked in */
__attribute__((weak)) void z52_modules_tick(void) {}

void z52_gate_poll(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    z52_gate_init_if_needed(st);

    st->poll_count++;

    uint32_t cmd = st->cmd;
    if (cmd != Z52_CMD_NONE) {
        st->cmd = Z52_CMD_NONE;
        if (cmd == Z52_CMD_ARM) {
            if (st->state != Z52_STATE_ARMED) {
                st->state = Z52_STATE_ARMED;
                st->arm_source = Z52_ARM_SRC_CMD;
                st->ever_armed = 1u;
            }
        } else if (cmd == Z52_CMD_DISARM) {
            if (st->state == Z52_STATE_ARMED) {
                st->state = Z52_STATE_DISARMED;
                st->arm_source = Z52_ARM_SRC_NONE;
            }
        }
    }

    z52_modules_tick();
}

void z52_gate_arm_from_menu(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    z52_gate_init_if_needed(st);
    if (st->state != Z52_STATE_ARMED) {
        st->state      = Z52_STATE_ARMED;
        st->arm_source = Z52_ARM_SRC_MENU;
        st->ever_armed = 1u;
        __asm__ volatile("dmb ishst" ::: "memory");
    }
}

int z52_is_armed(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    if (st->magic != Z52_GATE_MAGIC) {
        return 0;
    }
    return st->state == Z52_STATE_ARMED ? 1 : 0;
}

int z52_feature_enabled(uint32_t feat_bit) {
    volatile z52_gate_state_t *st = z52_gate_state();
    if (st->magic != Z52_GATE_MAGIC || st->state != Z52_STATE_ARMED) {
        return 0;
    }
    return (st->feature_mask & feat_bit) != 0u ? 1 : 0;
}

int z52_update_should_refuse(void) {
    volatile z52_gate_state_t *st = z52_gate_state();
    if (st->magic != Z52_GATE_MAGIC) {
        return 0;
    }
    return st->ever_armed != 0u ? 1 : 0;
}

/* Steady-state periodic RTOS trampoline: polls gate then forwards transparently */
__attribute__((section(".text.entry")))
uint64_t z52_gate_periodic_trampoline(
    uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
    uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    z52_gate_poll();
    return original_40f11720(a0, a1, a2, a3, a4, a5, a6, a7);
}

/* Early boot trampoline: ensures state block is initialized early */
void z52_gate_boot_trampoline(int temp_c) {
    z52_gate_poll();
    original_40c8f574(temp_c);
}
