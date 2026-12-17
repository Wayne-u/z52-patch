#include "z52_loader.h"
#include "z52_fs.h"
#include "z52_gate.h"
#include "z52_persist.h"

/*
 * Weak hook into multi-menu dynamic registration (implemented in z52_menu_kit.c).
 * When compiled standalone without z52_menu_kit.c, falls back cleanly.
 */
__attribute__((weak))
int z52_menu_register_dynamic(uint32_t target, const void *item) {
    (void)target;
    (void)item;
    return 0;
}

/* Build-time patched .rodata loader_id (non-zero in eg2270_loader.bi; 0 = universal if unpatched).
 * Placed in read-only .rodata and patched by patch.py --build-loader so validate_header() enforces
 * Z52_LOADER_ST_BAD_ID whenever resident loader symbols shift. */
#ifndef Z52_LOADER_ID_VALUE
#define Z52_LOADER_ID_VALUE 0u
#endif
__attribute__((used, aligned(4)))
const volatile uint32_t z52_loader_id_const = Z52_LOADER_ID_VALUE;

/* Probe timing (z52_gate_poll runs at ~140 Hz in LiveView) */
#define Z52_LOADER_START_TICKS   70u    /* ~0.5 s after boot */
#define Z52_LOADER_RETRY_TICKS   70u    /* retry every ~0.5 s */
#define Z52_LOADER_TIMEOUT_TICKS 4200u  /* ~30 s timeout */

static inline z52_loader_ram_t *loader_ram(void) {
    return (z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
}

/* IEEE 802.3 CRC32 (compact nibble-free bitwise loop: zero 1 KB LUT bloat in loader) */
static uint32_t crc32_update(uint32_t crc, const uint8_t *buf, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)buf[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return crc;
}

/*
 * ARMv8-A SMP dual-view W^X cache coherency:
 *   Clean D-cache to PoU over [va_rw, va_rw + len), then broadcast
 *   Inner-Shareable I-cache invalidation across all 4 Cortex-A53 cores.
 */
static void z52_sync_icache_alias(uintptr_t va_rw, uint32_t len) {
    uint64_t ctr = 0ULL;
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    uintptr_t dline = (uintptr_t)4u << ((ctr >> 16) & 0xFu);
    if (dline == 0u) dline = 64u;

    uintptr_t p   = va_rw & ~(dline - 1u);
    uintptr_t end = va_rw + (uintptr_t)len;
    while (p < end) {
        __asm__ volatile("dc cvau, %0" :: "r"(p) : "memory");
        p += dline;
    }
    __asm__ volatile(
        "dsb ish\n"
        "ic ialluis\n"
        "dsb ish\n"
        "isb\n"
        ::: "memory"
    );
}

static void loader_init_ram_if_needed(z52_loader_ram_t *ram) {
    if (ram->st.magic == Z52_LOADER_MAGIC) {
        return;
    }
    uint8_t *raw = (uint8_t *)ram;
    for (uint32_t i = 0u; i < sizeof(z52_loader_ram_t); i++) {
        raw[i] = 0u;
    }
    ram->st.abi_version = Z52_LOADER_ABI_VERSION;
    ram->st.last_status = Z52_LOADER_ST_IDLE;

    ram->api.abi_version        = Z52_LOADER_ABI_VERSION;
    ram->api.struct_size        = (uint32_t)sizeof(z52_loader_api_t);
    ram->api.loader_id          = z52_loader_id_const;
    ram->api.hook_slot_count    = Z52_HOOK_SLOT_COUNT;
    ram->api.register_tick      = z52_loader_register_tick;
    ram->api.register_hook      = z52_loader_register_hook;
    ram->api.register_menu_item = z52_loader_register_menu_item;
    ram->api.persist_get        = z52_persist_get_field;
    ram->api.persist_set        = z52_persist_set_field;
    ram->api.osd_acquire        = z52_osd_acquire;
    ram->api.osd_fill_box       = z52_osd_fill_box;
    ram->api.osd_clear_rect     = z52_osd_clear_rect;
    ram->api.osd_draw_text_2x   = z52_osd_draw_text_2x;
    ram->api.fs_read_file       = z52_fs_read_file;
    ram->api.fs_write_file      = z52_fs_write_file;
    ram->api.fs_exists          = z52_fs_exists;
    ram->api.dcache_clean       = z52_fs_dcache_clean;
    ram->api.state_ram_va       = Z52_STATE_RAM_VA;

    __asm__ volatile("dmb ishst" ::: "memory");
    ram->st.magic = Z52_LOADER_MAGIC;
}

static char hex_nibble(uint32_t v) {
    v &= 0xFu;
    return (char)(v < 10u ? ('0' + v) : ('A' + (v - 10u)));
}

static uint32_t append_str(char *dst, uint32_t pos, uint32_t cap, const char *s) {
    while (*s != '\0' && pos + 1u < cap) {
        dst[pos++] = *s++;
    }
    return pos;
}

static uint32_t append_hex32(char *dst, uint32_t pos, uint32_t cap, uint32_t val, uint32_t digits) {
    for (uint32_t i = digits; i > 0u && pos + 1u < cap; i--) {
        dst[pos++] = hex_nibble(val >> ((i - 1u) * 4u));
    }
    return pos;
}

static void write_wl_log(char drive, uint32_t status, const z52_wl_header_t *hdr) {
    if (drive != 'A' && drive != 'B') {
        return;
    }
    char line[96];
    uint32_t p = 0u;
    p = append_str(line, p, sizeof(line), "WL52 S=");
    p = append_hex32(line, p, sizeof(line), status, 2u);
    p = append_str(line, p, sizeof(line), " ABI=");
    p = append_hex32(line, p, sizeof(line), Z52_LOADER_ABI_VERSION, 4u);
    p = append_str(line, p, sizeof(line), " CODE=");
    p = append_hex32(line, p, sizeof(line), hdr ? hdr->code_size : 0u, 8u);
    p = append_str(line, p, sizeof(line), " DATA=");
    p = append_hex32(line, p, sizeof(line), hdr ? hdr->data_size : 0u, 8u);
    p = append_str(line, p, sizeof(line), " CRC=");
    p = append_hex32(line, p, sizeof(line), hdr ? hdr->crc32 : 0u, 8u);
    p = append_str(line, p, sizeof(line), "\r\n");
    line[p] = '\0';
    (void)z52_fs_write_file("Z52\\WL.LOG", line, p, drive);
}

int z52_loader_register_tick(z52_tick_cb_t fn) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (!fn || ram->st.tick_count >= Z52_LOADER_MAX_TICKS) {
        return -1;
    }
    ram->ticks[ram->st.tick_count] = fn;
    __asm__ volatile("dmb ishst" ::: "memory");
    ram->st.tick_count++;
    return 0;
}

int z52_loader_register_hook(uint32_t slot_id, uint32_t stage, z52_hook_cb_t fn) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (!fn || slot_id >= Z52_HOOK_SLOT_COUNT || stage > Z52_HOOK_STAGE_AFTER) {
        return -1;
    }
    uint32_t cnt = (uint32_t)ram->hook_counts[slot_id][stage];
    if (cnt >= Z52_LOADER_MAX_SUBS) {
        return -1;
    }
    ram->hooks[slot_id][stage][cnt] = fn;
    __asm__ volatile("dmb ishst" ::: "memory");
    ram->hook_counts[slot_id][stage] = (uint8_t)(cnt + 1u);
    ram->st.hook_count++;
    return 0;
}

int z52_loader_register_menu_item(uint32_t target, const void *item_ptr) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (!item_ptr || target >= Z52_MENU_TARGET_COUNT) {
        return -1;
    }
    int rc = z52_menu_register_dynamic(target, item_ptr);
    if (rc >= 0) {
        ram->st.menu_count++;
    }
    return rc;
}

void z52_loader_dispatch_hook(uint32_t slot_id, uint32_t stage, uint64_t *regs) {
    z52_loader_ram_t *ram = loader_ram();
    if (ram->st.magic != Z52_LOADER_MAGIC || ram->st.loaded == 0u) {
        return;
    }
    if (slot_id >= Z52_HOOK_SLOT_COUNT || stage > Z52_HOOK_STAGE_AFTER) {
        return;
    }
    uint32_t cnt = ram->hook_counts[slot_id][stage];
    for (uint32_t i = 0u; i < cnt; i++) {
        z52_hook_cb_t cb = ram->hooks[slot_id][stage][i];
        if (cb) {
            cb(regs);
        }
    }
}

static uint32_t validate_header(const z52_wl_header_t *hdr, uint32_t total_file_size) {
    if (hdr->magic != Z52_WL_MAGIC) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->abi_version != Z52_LOADER_ABI_VERSION) {
        return Z52_LOADER_ST_BAD_ABI;
    }
    uint32_t expected_id = z52_loader_id_const;
    if (hdr->loader_id != 0u && expected_id != 0u && hdr->loader_id != expected_id) {
        return Z52_LOADER_ST_BAD_ID;
    }
    if (hdr->load_va != Z52_WL_LOAD_VA || hdr->data_va != Z52_WL_DATA_VA) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->code_size == 0u || hdr->code_size > Z52_WL_CODE_MAX || (hdr->code_size & 3u) != 0u) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if ((hdr->data_size & 3u) != 0u || hdr->data_size > Z52_WL_DATA_MAX) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->bss_size > Z52_WL_DATA_MAX - hdr->data_size) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    if (hdr->entry_va < hdr->load_va ||
        hdr->entry_va >= hdr->load_va + hdr->code_size ||
        (hdr->entry_va & 3u) != 0u) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    uint64_t expected_sz = (uint64_t)sizeof(z52_wl_header_t)
                         + (uint64_t)hdr->code_size
                         + (uint64_t)hdr->data_size;
    if (expected_sz > (uint64_t)Z52_WL_FILE_MAX || (uint64_t)total_file_size != expected_sz) {
        return Z52_LOADER_ST_BAD_HDR;
    }
    return Z52_LOADER_ST_OK;
}

static int loader_skip_requested(void) {
    if (z52_fs_exists("Z52\\WL.SKIP")) return 1;
    if (z52_fs_exists("Z52\\WL~1.SKI")) return 1;
    if (z52_fs_exists("Z52\\WL.SKI")) return 1;
    return 0;
}

static const char *loader_find_patch_path(void) {
    /* Try exFAT long filename first, then FAT32 8.3 short-filename fallbacks */
    if (z52_fs_exists("Z52\\WL.PATCH")) return "Z52\\WL.PATCH";
    if (z52_fs_exists("Z52\\WL~1.PAT")) return "Z52\\WL~1.PAT";
    if (z52_fs_exists("Z52\\WL.PAT")) return "Z52\\WL.PAT";
    return NULL;
}

uint32_t z52_loader_try_load(void) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (ram->st.done != 0u) {
        return ram->st.last_status;
    }

    /* 1. Safe-mode skip check: Z52\WL.SKIP (or FAT32 8.3 fallback) -> 100% clean stock */
    if (loader_skip_requested()) {
        ram->st.source      = Z52_LOADER_SRC_SKIPPED;
        ram->st.last_status = Z52_LOADER_ST_SKIPPED;
        ram->st.done        = 1u;
        return Z52_LOADER_ST_SKIPPED;
    }

    /* 2. Locate Z52\WL.PATCH (with FAT32 8.3 fallbacks WL~1.PAT / WL.PAT) */
    const char *patch_path = loader_find_patch_path();
    if (!patch_path) {
        ram->st.last_status = Z52_LOADER_ST_NO_FILE;
        ram->st.done        = 1u;
        return Z52_LOADER_ST_NO_FILE;
    }

    /*
     * 3. Read entire WL.PATCH into the RW alias of cave_primary (0x0A16300000).
     *    Bounded to Z52_WL_FILE_MAX (2.5 MB) so 64 + code_size + data_size never
     *    reaches Z52_WL_DATA_VA (0x0A16580000) before step 6 copies .data cleanly.
     */
    uintptr_t code_rw = (uintptr_t)Z52_WL_LOAD_VA + (uintptr_t)Z52_WL_VA_TO_RW_OFFSET;
    uint32_t file_len = 0u;
    char drive = 0;
    int32_t rrc = z52_fs_read_file(
        patch_path, (void *)code_rw, Z52_WL_FILE_MAX, &file_len, &drive);
    if (rrc != Z52_FS_OK || file_len < sizeof(z52_wl_header_t)) {
        ram->st.load_errors++;
        ram->st.last_status = (rrc == Z52_FS_ERR_TOO_LARGE)
            ? Z52_LOADER_ST_BAD_HDR : Z52_LOADER_ST_READ_ERR;
        ram->st.done = 1u;
        write_wl_log(drive, ram->st.last_status, NULL);
        return ram->st.last_status;
    }

    /* 4. Copy & validate 64-byte WL52 header BEFORE relocating payload */
    z52_wl_header_t hdr;
    const uint8_t *raw_src = (const uint8_t *)code_rw;
    uint8_t *hdr_dst = (uint8_t *)&hdr;
    for (uint32_t i = 0u; i < sizeof(z52_wl_header_t); i++) {
        hdr_dst[i] = raw_src[i];
    }

    uint32_t vst = validate_header(&hdr, file_len);
    if (vst != Z52_LOADER_ST_OK) {
        ram->st.load_errors++;
        ram->st.last_status = vst;
        ram->st.done = 1u;
        write_wl_log(drive, vst, &hdr);
        return vst;
    }

    /* 5. Verify IEEE CRC32 over [code || data] BEFORE moving/executing */
    uint32_t payload_bytes = hdr.code_size + hdr.data_size;
    uint32_t crc = ~crc32_update(0xFFFFFFFFu, raw_src + sizeof(z52_wl_header_t), payload_bytes);
    if (crc != hdr.crc32) {
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_BAD_CRC;
        ram->st.done = 1u;
        write_wl_log(drive, Z52_LOADER_ST_BAD_CRC, &hdr);
        return Z52_LOADER_ST_BAD_CRC;
    }

    /* 6. Copy .data to data_va (0x0A16580000) and zero .bss */
    uint8_t *data_dst = (uint8_t *)(uintptr_t)hdr.data_va;
    const uint8_t *data_src = raw_src + sizeof(z52_wl_header_t) + hdr.code_size;
    for (uint32_t i = 0u; i < hdr.data_size; i++) {
        data_dst[i] = data_src[i];
    }
    for (uint32_t i = 0u; i < hdr.bss_size; i++) {
        data_dst[hdr.data_size + i] = 0u;
    }

    /* 7. Shift .text+.rodata down by 64 bytes so offset 0 lands at exact VA_RW (0x0A16300000) */
    uint8_t *code_dst = (uint8_t *)code_rw;
    for (uint32_t i = 0u; i < hdr.code_size; i++) {
        code_dst[i] = code_dst[i + sizeof(z52_wl_header_t)];
    }

    /* 8. SMP D-cache clean + broadcast I-cache invalidate across all 4 Cortex-A53 cores */
    z52_sync_icache_alias(code_rw, hdr.code_size);

    /* 8b. Defense-in-depth: confirm 0x40200000..0x40C00000 has already been remapped from
     *     NOR Flash to DRAM (0x40D6DE48) before branching to hdr.entry_va. If still mapped
     *     to Flash, load_va reads 0x00000000 != first instruction at code_rw -> retry later. */
    uint32_t rw_word   = *(volatile const uint32_t *)code_rw;
    uint32_t exec_word = *(volatile const uint32_t *)(uintptr_t)hdr.load_va;
    if (exec_word != rw_word) {
        return Z52_LOADER_ST_IDLE;
    }

    /* 9. Record metadata & invoke wl_patch_init(&ram->api) at VA_EXEC */
    ram->st.source       = (drive == 'Q') ? Z52_LOADER_SRC_QEMU_MB
                         : (drive == 'A') ? Z52_LOADER_SRC_SD_A
                         : (drive == 'B') ? Z52_LOADER_SRC_SD_B : Z52_LOADER_SRC_NONE;
    ram->st.patch_crc32  = hdr.crc32;
    ram->st.patch_size   = file_len;
    ram->st.feature_mask = hdr.feature_mask;

    z52_wl_patch_init_fn entry_fn = (z52_wl_patch_init_fn)(uintptr_t)hdr.entry_va;
    int init_rc = entry_fn(&ram->api);
    if (init_rc != 0) {
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_INIT_FAIL;
        ram->st.done        = 1u;
        write_wl_log(drive, Z52_LOADER_ST_INIT_FAIL, &hdr);
        return Z52_LOADER_ST_INIT_FAIL;
    }

    __asm__ volatile("dmb ishst" ::: "memory");
    ram->st.loaded      = 1u;
    ram->st.last_status = Z52_LOADER_ST_OK;
    ram->st.done        = 1u;

    if ((hdr.flags & Z52_WL_FLAG_AUTO_ARM) != 0u) {
        volatile z52_gate_state_t *gst = z52_gate_state();
        if (gst->magic == Z52_GATE_MAGIC) {
            gst->feature_mask = hdr.feature_mask;
            gst->state        = Z52_STATE_ARMED;
            gst->arm_source   = Z52_ARM_SRC_SD_FILE;
            gst->ever_armed   = 1u;
            __asm__ volatile("dmb ishst" ::: "memory");
        }
    }

    write_wl_log(drive, Z52_LOADER_ST_OK, &hdr);
    return Z52_LOADER_ST_OK;
}

void z52_loader_tick(void) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    ram->st.probe_ticks++;

    if (ram->st.done == 0u) {
        uint32_t t = ram->st.probe_ticks;
        if (t >= Z52_LOADER_START_TICKS && ((t - Z52_LOADER_START_TICKS) % Z52_LOADER_RETRY_TICKS) == 0u) {
            if (z52_fs_is_mounted()) {
                (void)z52_loader_try_load();
            } else if (t >= Z52_LOADER_TIMEOUT_TICKS) {
                ram->st.last_status = Z52_LOADER_ST_NO_FILE;
                ram->st.done = 1u;
            }
        }
    }

    if (ram->st.loaded != 0u) {
        uint32_t cnt = ram->st.tick_count;
        for (uint32_t i = 0u; i < cnt; i++) {
            z52_tick_cb_t fn = ram->ticks[i];
            if (fn) {
                fn();
            }
        }
    }
}

/*
 * Fixed resident AArch64 trampolines (up to Z52_LOADER_MAX_SLOTS = 64).
 *
 * 1) Z52_DEFINE_TRAMPOLINE ("bl" and "b_call"):
 *    Saves x29/x30 and x0..x7, dispatches stage=0 (before), reloads x0..x7,
 *    calls the original stock callee via BL, saves x0..x1, dispatches stage=1
 *    (after), reloads x0..x1, restores x29/x30, and returns cleanly.
 *    Works identically for stock BL call sites and stock B tail-call sites.
 *
 * 2) Z52_DEFINE_TRAMPOLINE_TAIL_REGS ("b_tail_regs"):
 *    For intra-function straight-line block-tail B sites where arbitrary GPRs
 *    (x0..x28) and FP/SIMD regs (q0..q8) are live across the jump. Saves x29/x30,
 *    x0..x28, and q0..q8, dispatches stage=0 with regs=&x0..x28, reloads all
 *    registers (including any modifications to regs[0..28]), and leaves via B.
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

Z52_DEFINE_TRAMPOLINE(z52_tramp_jpeg_kick_0,          "0",  "fw_jpeg_kick")
Z52_DEFINE_TRAMPOLINE(z52_tramp_jpeg_kick_1,          "1",  "fw_jpeg_kick")
Z52_DEFINE_TRAMPOLINE(z52_tramp_nraw_rate_0,          "2",  "fw_nraw_rate_row")
Z52_DEFINE_TRAMPOLINE(z52_tramp_nraw_rate_1,          "3",  "fw_nraw_rate_row")
Z52_DEFINE_TRAMPOLINE(z52_tramp_nraw_rate_2,          "4",  "fw_nraw_rate_row")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_window_0,          "5",  "fw_lv_window")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_active_0,          "6",  "fw_og_active_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_active_1,          "7",  "fw_og_active_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_coded_0,           "8",  "fw_og_coded_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_coded_1,           "9",  "fw_og_coded_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_active_2,          "10", "fw_og_active_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_reduced_0,         "11", "fw_og_reduced_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_reduced_1,         "12", "fw_og_reduced_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_reduced_2,         "13", "fw_og_reduced_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_reduced_3,         "14", "fw_og_reduced_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_reduced_4,         "15", "fw_og_reduced_geom")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_plan_0,            "16", "fw_og_plan")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_disp_submit,       "17", "fw_disp_lv_submit")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_plan_1,            "18", "fw_og_plan")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_plan_type_mov,     "19", "fw_og_plan_type_mov")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_dims_0,            "20", "fw_og_dims")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_dims_1,            "21", "fw_og_dims")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_dims_2,            "22", "fw_og_dims")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_dims_3,            "23", "fw_og_dims")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_dims_4,            "24", "fw_og_dims")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_sens_copy,         "25", "fw_memcpy")
Z52_DEFINE_TRAMPOLINE_TAIL_REGS(z52_tramp_og_size_6k, "26", "fw_og_size_6k_target")
Z52_DEFINE_TRAMPOLINE_TAIL_REGS(z52_tramp_og_size_4k, "27", "fw_og_size_4k_target")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_0,             "28", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_1,             "29", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_2,             "30", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_3,             "31", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_4,             "32", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_5,             "33", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_6,             "34", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_7,             "35", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_8,             "36", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_9,             "37", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_10,            "38", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_11,            "39", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_12,            "40", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_13,            "41", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_14,            "42", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_15,            "43", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_cls_16,            "44", "fw_og_classify")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_budget_0,          "45", "fw_og_nraw_budget")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_budget_1,          "46", "fw_og_nraw_budget")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_nraw_hdr_0,        "47", "fw_og_nraw_header")
Z52_DEFINE_TRAMPOLINE(z52_tramp_og_nraw_hdr_1,        "48", "fw_og_nraw_header")
Z52_DEFINE_TRAMPOLINE(z52_tramp_mipu_lv_s1_single,    "49", "fw_mipu_lv_s1_single")
Z52_DEFINE_TRAMPOLINE(z52_tramp_mipu_lv_s1_dual,      "50", "fw_mipu_lv_s1_dual")
Z52_DEFINE_TRAMPOLINE(z52_tramp_mipu_lv_s2_single,    "51", "fw_mipu_lv_s2_single")
Z52_DEFINE_TRAMPOLINE(z52_tramp_mipu_lv_s2_dual,      "52", "fw_mipu_lv_s2_dual")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_disp_task_submit,  "53", "fw_disp_lv_task_submit")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_compare,           "54", "fw_lv_compare")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_apply,             "55", "fw_lv_apply")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_window_1,          "56", "fw_lv_window")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_window_2,          "57", "fw_lv_window")
Z52_DEFINE_TRAMPOLINE(z52_tramp_lv_window_3,          "58", "fw_lv_window")
Z52_DEFINE_TRAMPOLINE_TAIL_REGS(z52_tramp_lv_mask_0,  "59", "fw_lv_mask_join")
Z52_DEFINE_TRAMPOLINE_TAIL_REGS(z52_tramp_lv_mask_1,  "60", "fw_lv_mask_join")
Z52_DEFINE_TRAMPOLINE(z52_tramp_avcc_sps,             "61", "fw_avcc_copy")
Z52_DEFINE_TRAMPOLINE(z52_tramp_settings_save,        "62", "fw_settings_save")
