#include "z52_loader.h"
#include "z52_fs.h"
#include "z52_gate.h"
#include "z52_persist.h"

/* Generated sparse logical slot table is MANDATORY for building the resident loader.
 * Never fall back to allowing all 64 IDs if the generated header is absent or malformed. */
#include "z52_loader_slots_gen.h"

#ifndef Z52_LOADER_SLOTS_GEN_H
#  error "gen/z52_loader_slots_gen.h is required to build runtime/z52_loader.c"
#endif
#ifndef Z52_LOADER_VALID_SLOT_MASK
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_VALID_SLOT_MASK"
#endif
#ifndef Z52_LOADER_BEFORE_ONLY_MASK
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_BEFORE_ONLY_MASK"
#endif
#ifndef Z52_LOADER_ACTIVE_SLOT_COUNT
#  error "gen/z52_loader_slots_gen.h must define Z52_LOADER_ACTIVE_SLOT_COUNT"
#endif

_Static_assert(Z52_LOADER_ACTIVE_SLOT_COUNT > 0u &&
               Z52_LOADER_ACTIVE_SLOT_COUNT <= Z52_LOADER_MAX_SLOTS,
               "Z52_LOADER_ACTIVE_SLOT_COUNT out of bounds");
_Static_assert(Z52_LOADER_VALID_SLOT_MASK != 0ULL,
               "Z52_LOADER_VALID_SLOT_MASK cannot be zero");
_Static_assert((Z52_LOADER_BEFORE_ONLY_MASK & ~Z52_LOADER_VALID_SLOT_MASK) == 0ULL,
               "Z52_LOADER_BEFORE_ONLY_MASK must be a subset of Z52_LOADER_VALID_SLOT_MASK");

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

/* Build-time patched .rodata loader_id (strictly non-zero in release eg2270_loader.bi).
 * Placed in read-only .rodata and patched by patch.py --build-loader so validate_header()
 * strictly enforces non-zero loader_id equality (Z52_LOADER_ST_BAD_ID on 0 or mismatch). */
#ifndef Z52_LOADER_ID_VALUE
#define Z52_LOADER_ID_VALUE 0u
#endif
__attribute__((used, aligned(4)))
const volatile uint32_t z52_loader_id_const = Z52_LOADER_ID_VALUE;

/* Probe timing (z52_gate_poll runs at ~140 Hz in LiveView on 0x41013668 only) */
#define Z52_LOADER_START_TICKS          210u  /* ~1.5 s after boot (let stock card-init & UI settle) */
#define Z52_LOADER_RETRY_TICKS          70u   /* retry every ~0.5 s */
#define Z52_LOADER_TIMEOUT_TICKS        4200u /* ~30 s timeout */
#define Z52_LOADER_NO_FILE_MAX_RETRIES  10u   /* ~5 s grace after mount (VFS lag / dual-slot race) */
#define Z52_LOADER_READ_ERR_MAX_RETRIES 6u    /* ~3 s grace for transient card-busy read errors */

static inline z52_loader_ram_t *loader_ram(void) {
    return (z52_loader_ram_t *)(uintptr_t)Z52_RAM_LOADER_VA;
}

static inline int loader_slot_is_valid(uint32_t slot_id) {
    if (slot_id >= Z52_LOADER_MAX_SLOTS) {
        return 0;
    }
    return ((Z52_LOADER_VALID_SLOT_MASK >> slot_id) & 1ULL) != 0ULL;
}

static inline int loader_slot_is_before_only(uint32_t slot_id) {
    if (slot_id >= Z52_LOADER_MAX_SLOTS) {
        return 0;
    }
    return ((Z52_LOADER_BEFORE_ONLY_MASK >> slot_id) & 1ULL) != 0ULL;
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

static void loader_clear_registrations(z52_loader_ram_t *ram) {
    ram->st.loaded       = 0u;
    ram->st.source       = Z52_LOADER_SRC_NONE;
    ram->st.patch_crc32  = 0u;
    ram->st.patch_size   = 0u;
    ram->st.feature_mask = 0u;
    ram->st.tick_count   = 0u;
    ram->st.hook_count   = 0u;
    ram->st.menu_count   = 0u;
    for (uint32_t i = 0u; i < Z52_LOADER_MAX_TICKS; i++) {
        ram->ticks[i] = NULL;
    }
    for (uint32_t s = 0u; s < Z52_LOADER_MAX_SLOTS; s++) {
        ram->hook_counts[s][0] = 0u;
        ram->hook_counts[s][1] = 0u;
        for (uint32_t k = 0u; k < Z52_LOADER_MAX_SUBS; k++) {
            ram->hooks[s][0][k] = NULL;
            ram->hooks[s][1][k] = NULL;
        }
    }
    __asm__ volatile("dmb ishst" ::: "memory");
}

static void loader_init_ram_if_needed(z52_loader_ram_t *ram) {
    if (ram->st.magic == Z52_LOADER_MAGIC) {
        return;
    }
    uint8_t *raw = (uint8_t *)ram;
    for (uint32_t i = 0u; i < sizeof(z52_loader_ram_t); i++) {
        raw[i] = 0u;
    }
    uint32_t lid = z52_loader_id_const;
    ram->st.abi_version  = Z52_LOADER_ABI_VERSION;
    ram->st.last_status  = Z52_LOADER_ST_IDLE;
    ram->st.loader_id    = lid;
    ram->st.active_slots = Z52_LOADER_ACTIVE_SLOT_COUNT;

    ram->api.abi_version        = Z52_LOADER_ABI_VERSION;
    ram->api.struct_size        = (uint32_t)sizeof(z52_loader_api_t);
    ram->api.loader_id          = lid;
    ram->api.hook_slot_count    = Z52_LOADER_ACTIVE_SLOT_COUNT;
    ram->api.slot_valid_mask    = Z52_LOADER_VALID_SLOT_MASK;
    ram->api.before_only_mask   = Z52_LOADER_BEFORE_ONLY_MASK;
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
    if (!fn || !loader_slot_is_valid(slot_id) || stage > Z52_HOOK_STAGE_AFTER) {
        return -1;
    }
    if (stage == Z52_HOOK_STAGE_AFTER && loader_slot_is_before_only(slot_id)) {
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
    if (!loader_slot_is_valid(slot_id) || stage > Z52_HOOK_STAGE_AFTER) {
        return;
    }
    if (stage == Z52_HOOK_STAGE_AFTER && loader_slot_is_before_only(slot_id)) {
        return;
    }
    uint32_t cnt = ram->hook_counts[slot_id][stage];
    if (cnt > Z52_LOADER_MAX_SUBS) {
        cnt = Z52_LOADER_MAX_SUBS;
    }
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
    if (hdr->loader_id == 0u || expected_id == 0u || hdr->loader_id != expected_id) {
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

static uint32_t loader_try_load_locked(z52_loader_ram_t *ram) {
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

    /* 2. Locate Z52\WL.PATCH (with FAT32 8.3 fallbacks WL~1.PAT / WL.PAT).
     *    Allow bounded retries after mount to ride out VFS initialization lag
     *    on single-card boot or dual-slot mount ordering races. */
    const char *patch_path = loader_find_patch_path();
    if (!patch_path) {
        ram->st.last_status = Z52_LOADER_ST_NO_FILE;
        ram->no_file_retries++;
        if (ram->no_file_retries >= Z52_LOADER_NO_FILE_MAX_RETRIES) {
            ram->st.done = 1u;
        }
        return Z52_LOADER_ST_NO_FILE;
    }
    ram->no_file_retries = 0u;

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
        if (rrc == Z52_FS_ERR_TOO_LARGE) {
            ram->st.last_status = Z52_LOADER_ST_BAD_HDR;
            ram->st.done = 1u;
            write_wl_log(drive, ram->st.last_status, NULL);
            return ram->st.last_status;
        }
        ram->st.last_status = Z52_LOADER_ST_READ_ERR;
        ram->read_err_retries++;
        if (ram->read_err_retries >= Z52_LOADER_READ_ERR_MAX_RETRIES) {
            ram->st.done = 1u;
            write_wl_log(drive, ram->st.last_status, NULL);
        }
        return ram->st.last_status;
    }
    ram->read_err_retries = 0u;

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

    /* 9. Clean registration tables, run wl_patch_init(&ram->api) while loaded=0,
     *    and atomically roll back EVERY partial registration if init fails. */
    loader_clear_registrations(ram);
    if (ram->api.struct_size != (uint32_t)sizeof(z52_loader_api_t)) {
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_INIT_FAIL;
        ram->st.done        = 1u;
        write_wl_log(drive, Z52_LOADER_ST_INIT_FAIL, &hdr);
        return Z52_LOADER_ST_INIT_FAIL;
    }

    z52_wl_patch_init_fn entry_fn = (z52_wl_patch_init_fn)(uintptr_t)hdr.entry_va;
    int init_rc = entry_fn(&ram->api);
    if (init_rc != 0) {
        loader_clear_registrations(ram);
        ram->st.load_errors++;
        ram->st.last_status = Z52_LOADER_ST_INIT_FAIL;
        ram->st.done        = 1u;
        write_wl_log(drive, Z52_LOADER_ST_INIT_FAIL, &hdr);
        return Z52_LOADER_ST_INIT_FAIL;
    }

    /* 10. Publish patch metadata and flip loaded=1 only after full init succeeds. */
    ram->st.source       = (drive == 'Q') ? Z52_LOADER_SRC_QEMU_MB
                         : (drive == 'A') ? Z52_LOADER_SRC_SD_A
                         : (drive == 'B') ? Z52_LOADER_SRC_SD_B : Z52_LOADER_SRC_NONE;
    ram->st.patch_crc32  = hdr.crc32;
    ram->st.patch_size   = file_len;
    ram->st.feature_mask = hdr.feature_mask;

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

uint32_t z52_loader_try_load(void) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    if (ram->st.done != 0u) {
        return ram->st.last_status;
    }
    if (__atomic_exchange_n(&ram->load_in_progress, 1u, __ATOMIC_ACQ_REL) != 0u) {
        return ram->st.last_status;
    }
    uint32_t st = loader_try_load_locked(ram);
    __atomic_store_n(&ram->load_in_progress, 0u, __ATOMIC_RELEASE);
    return st;
}

void z52_loader_tick(void) {
    z52_loader_ram_t *ram = loader_ram();
    loader_init_ram_if_needed(ram);
    ram->st.probe_ticks++;

    uint32_t t = ram->st.probe_ticks;
    if (t >= Z52_LOADER_START_TICKS && ((t - Z52_LOADER_START_TICKS) % Z52_LOADER_RETRY_TICKS) == 0u) {
        if (ram->st.done == 0u) {
            int mounted = z52_fs_is_mounted();
            ram->last_mounted = (uint32_t)(mounted != 0);
            if (mounted) {
                (void)z52_loader_try_load();
            }
            if (ram->st.done == 0u &&
                ram->st.last_status == Z52_LOADER_ST_IDLE &&
                t >= Z52_LOADER_TIMEOUT_TICKS) {
                ram->st.last_status = Z52_LOADER_ST_NO_FILE;
                ram->st.done = 1u;
            }
        } else if (ram->st.loaded == 0u &&
                   (ram->st.last_status == Z52_LOADER_ST_IDLE ||
                    ram->st.last_status == Z52_LOADER_ST_NO_FILE ||
                    ram->st.last_status == Z52_LOADER_ST_READ_ERR)) {
            int mounted = z52_fs_is_mounted();
            if (mounted == 0) {
                ram->last_mounted = 0u;
            } else if (ram->last_mounted == 0u) {
                ram->last_mounted     = 1u;
                ram->no_file_retries  = 0u;
                ram->read_err_retries = 0u;
                ram->st.done          = 0u;
                (void)z52_loader_try_load();
            }
        }
    }

    if (ram->st.loaded != 0u) {
        uint32_t cnt = ram->st.tick_count;
        if (cnt > Z52_LOADER_MAX_TICKS) {
            cnt = Z52_LOADER_MAX_TICKS;
        }
        for (uint32_t i = 0u; i < cnt; i++) {
            z52_tick_cb_t fn = ram->ticks[i];
            if (fn) {
                fn();
            }
        }
    }
}
