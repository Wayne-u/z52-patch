#include "shutter_sound.h"
#include "z52_persist.h"
#include "shutter_pcm.h"

_Static_assert(Z52_SHUTTER_PCM_BYTES <= FW_SHUTTER1_BYTES, "Preset PCM exceeds Slot 8 buffer");
_Static_assert(Z52_SHUTTER_PCM_BYTES <= FW_SHUTTER2_BYTES, "Preset PCM exceeds Slot 9 buffer");

/*
 * Mandatory AArch64 D-cache clean for AUDIO_IF HDMAC DMA coherency.
 * Cleans every 64-byte cache line covering [addr, addr + len) to Point of Coherency
 * and completes with a full-system data synchronization barrier.
 */
static void z52_dcache_clean(const void *addr, uint32_t len) {
    uintptr_t p   = (uintptr_t)addr & ~63ULL;
    uintptr_t end = (uintptr_t)addr + (uintptr_t)len;
    for (; p < end; p += 64u) {
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

/* Volatile byte copy/zero helpers (prevents compiler emitting external memcpy/memset calls) */
static void copy_u8_to_vol(volatile uint8_t *dst, const uint8_t *src, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        dst[i] = src[i];
    }
}

static void zero_u8_vol(volatile uint8_t *dst, uint32_t len) {
    for (uint32_t i = 0u; i < len; i++) {
        dst[i] = 0u;
    }
}

/* Standard IEEE 802.3 CRC-32 (polynomial 0xEDB88320, matches Python zlib.crc32) */
static uint32_t z52_shutter_crc32_vol(volatile const uint8_t *data, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)data[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = (uint32_t)(-(int32_t)(crc & 1u));
            crc = (crc >> 1u) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

static void z52_shutter_sound_init_if_needed(volatile z52_shutter_sound_state_t *st) {
    if (st->magic == Z52_SHUTTER_MAGIC) {
        return;
    }
    st->version          = Z52_SHUTTER_VERSION;
    st->mode             = Z52_SHUTTER_MODE_STOCK;
    st->applied_mode     = Z52_SHUTTER_MODE_STOCK;
    st->apply_count      = 0u;
    st->restore_count    = 0u;
    st->active_pcm_crc32 = 0u;
    st->persist_loaded   = 0u;
    st->persist_saves    = 0u;
    st->slots_backed_up  = 0u;
    st->slots_redirected = 0u;
    st->verify_div       = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_SHUTTER_MAGIC;
}

void z52_shutter_sound_sync_from_persist(void) {
    volatile z52_shutter_sound_state_t *st = z52_shutter_sound_state();
    z52_shutter_sound_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist_read_raw(&raw)) {
        uint32_t mode = ((uint32_t)raw >> Z52_PERSIST_SHUTTER_SHIFT) & Z52_PERSIST_SHUTTER_MASK;
        if (mode <= Z52_SHUTTER_MODE_MAX) {
            st->persist_loaded = 1u;
            st->mode           = mode;
            __asm__ volatile("dmb ishst" ::: "memory");
            if (mode != Z52_SHUTTER_MODE_STOCK) {
                z52_gate_arm_from_menu();
            }
        }
    }
}

/*
 * Lazy per-slot backup: only latches slot i once Audio Manager (0x40E31958) has
 * populated hw_slots[i] with a non-null pointer & non-zero byte_len that is not
 * already our redirected DRAM buffer. Prevents latching all-zero orig_slots[]
 * during early boot before Audio Manager finishes loading SNOR_USER resource 0x54.
 */
static void z52_shutter_sync_slot_backups(volatile z52_shutter_sound_ram_t *ram) {
    volatile const z52_shutter_slot_desc_t *hw_slots =
        (volatile const z52_shutter_slot_desc_t *)(uintptr_t)FW_AUDIO_SLOTS_VA;
    uint32_t mask = ram->state.slots_backed_up;
    for (uint32_t i = 0u; i < FW_AUDIO_SLOT_COUNT; i++) {
        uint64_t cur_ptr = hw_slots[i].ptr;
        uint32_t cur_len = hw_slots[i].byte_len;
        if (cur_ptr != 0ULL && cur_len > 0u && cur_ptr != FW_DRAM_SHUTTER1_VA) {
            ram->orig_slots[i].ptr      = cur_ptr;
            ram->orig_slots[i].byte_len = cur_len;
            ram->orig_slots[i].reserved = hw_slots[i].reserved;
            mask |= (1u << i);
        }
    }
    if (mask != ram->state.slots_backed_up) {
        __asm__ volatile("dmb ishst" ::: "memory");
        ram->state.slots_backed_up = mask;
    }
}

static void z52_shutter_redirect_dynamic_slots(volatile z52_shutter_sound_ram_t *ram) {
    volatile z52_shutter_slot_desc_t *hw_slots =
        (volatile z52_shutter_slot_desc_t *)(uintptr_t)FW_AUDIO_SLOTS_VA;
    uint32_t backed_mask = ram->state.slots_backed_up;
    uint32_t redir_mask  = 0u;
    for (uint32_t i = 0u; i < FW_AUDIO_SLOT_COUNT; i++) {
        if (((backed_mask >> i) & 1u) == 0u) {
            continue;
        }
        uint64_t orig_ptr = ram->orig_slots[i].ptr;
        uint32_t orig_len = ram->orig_slots[i].byte_len;
        if (orig_ptr != 0ULL && orig_len > 0u) {
            /* Point populated shutter slots 0..7 to DMA-clean DRAM Slot 8 buffer */
            hw_slots[i].ptr      = FW_DRAM_SHUTTER1_VA;
            hw_slots[i].byte_len = Z52_SHUTTER_PCM_BYTES;
            redir_mask |= (1u << i);
        }
    }
    ram->state.slots_redirected = redir_mask;
    __asm__ volatile("dmb ishst" ::: "memory");
    z52_dcache_clean((const void *)(uintptr_t)FW_AUDIO_SLOTS_VA,
                     FW_AUDIO_SLOT_COUNT * (uint32_t)sizeof(z52_shutter_slot_desc_t));
}

static void z52_shutter_restore_dynamic_slots(volatile z52_shutter_sound_ram_t *ram) {
    uint32_t backed_mask = ram->state.slots_backed_up;
    uint32_t redir_mask  = ram->state.slots_redirected;
    if ((backed_mask & redir_mask) == 0u) {
        ram->state.slots_redirected = 0u;
        return;
    }
    volatile z52_shutter_slot_desc_t *hw_slots =
        (volatile z52_shutter_slot_desc_t *)(uintptr_t)FW_AUDIO_SLOTS_VA;
    for (uint32_t i = 0u; i < FW_AUDIO_SLOT_COUNT; i++) {
        if (((backed_mask >> i) & 1u) && ((redir_mask >> i) & 1u)) {
            uint64_t orig_ptr = ram->orig_slots[i].ptr;
            uint32_t orig_len = ram->orig_slots[i].byte_len;
            if (orig_ptr != 0ULL && orig_len > 0u) {
                hw_slots[i].ptr      = orig_ptr;
                hw_slots[i].byte_len = orig_len;
            }
        }
    }
    ram->state.slots_redirected = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    z52_dcache_clean((const void *)(uintptr_t)FW_AUDIO_SLOTS_VA,
                     FW_AUDIO_SLOT_COUNT * (uint32_t)sizeof(z52_shutter_slot_desc_t));
}

/*
 * Fast integrity check: returns 1 if DRAM buffers (slot 8 / slot 9) were
 * overwritten back to stock by late Audio Manager init (0x40E31B24) OR if any
 * dynamic shutter slot 0..7 was newly populated / reverted by 0x40E31958.
 */
static int z52_shutter_needs_reapply(volatile const z52_shutter_sound_ram_t *ram, uint32_t mode) {
    static const uint32_t k_probe_offs[8] = {
        0u, 64u, 512u, 1536u, 3072u, 4608u, 6144u, 7680u,
    };
    const uint8_t *pcm = k_z52_shutter_presets[mode - 1u];
    volatile const uint8_t *slot8 = (volatile const uint8_t *)(uintptr_t)FW_DRAM_SHUTTER1_VA;
    volatile const uint8_t *slot9 = (volatile const uint8_t *)(uintptr_t)FW_DRAM_SHUTTER2_VA;

    for (uint32_t k = 0u; k < 8u; k++) {
        uint32_t off = k_probe_offs[k];
        uint32_t exp = (uint32_t)pcm[off] |
                       ((uint32_t)pcm[off + 1u] << 8u) |
                       ((uint32_t)pcm[off + 2u] << 16u) |
                       ((uint32_t)pcm[off + 3u] << 24u);
        uint32_t got8 = *(volatile const uint32_t *)(uintptr_t)(slot8 + off);
        uint32_t got9 = *(volatile const uint32_t *)(uintptr_t)(slot9 + off);
        if (got8 != exp || got9 != exp) {
            return 1;
        }
    }

    volatile const z52_shutter_slot_desc_t *hw_slots =
        (volatile const z52_shutter_slot_desc_t *)(uintptr_t)FW_AUDIO_SLOTS_VA;
    uint32_t redir_mask = ram->state.slots_redirected;
    for (uint32_t i = 0u; i < FW_AUDIO_SLOT_COUNT; i++) {
        uint64_t cur_ptr = hw_slots[i].ptr;
        uint32_t cur_len = hw_slots[i].byte_len;
        if (cur_ptr != 0ULL && cur_len > 0u) {
            if (cur_ptr != FW_DRAM_SHUTTER1_VA || cur_len != Z52_SHUTTER_PCM_BYTES ||
                ((redir_mask >> i) & 1u) == 0u) {
                return 1;
            }
        }
    }
    return 0;
}

static void z52_shutter_apply_preset(volatile z52_shutter_sound_ram_t *ram, uint32_t mode) {
    const uint8_t *pcm = k_z52_shutter_presets[mode - 1u];
    volatile uint8_t *slot8 = (volatile uint8_t *)(uintptr_t)FW_DRAM_SHUTTER1_VA;
    volatile uint8_t *slot9 = (volatile uint8_t *)(uintptr_t)FW_DRAM_SHUTTER2_VA;

    /* 1. Overwrite DRAM Slot 8 (7,712 B) + mandatory D-cache clean */
    copy_u8_to_vol(slot8, pcm, Z52_SHUTTER_PCM_BYTES);
    if (FW_SHUTTER1_BYTES > Z52_SHUTTER_PCM_BYTES) {
        zero_u8_vol(slot8 + Z52_SHUTTER_PCM_BYTES, FW_SHUTTER1_BYTES - Z52_SHUTTER_PCM_BYTES);
    }
    z52_dcache_clean((const void *)(uintptr_t)FW_DRAM_SHUTTER1_VA, FW_SHUTTER1_BYTES);

    /* 2. Overwrite DRAM Slot 9 (7,744 B, trailing 32 B zero-filled) + mandatory D-cache clean */
    copy_u8_to_vol(slot9, pcm, Z52_SHUTTER_PCM_BYTES);
    if (FW_SHUTTER2_BYTES > Z52_SHUTTER_PCM_BYTES) {
        zero_u8_vol(slot9 + Z52_SHUTTER_PCM_BYTES, FW_SHUTTER2_BYTES - Z52_SHUTTER_PCM_BYTES);
    }
    z52_dcache_clean((const void *)(uintptr_t)FW_DRAM_SHUTTER2_VA, FW_SHUTTER2_BYTES);

    /* 3. Lazily back up & redirect populated shutter slots 0..7 (real HW SNOR_USER 0x54).
     *    Note: sound_id 26 (0x0A1C31B680, 17,024 B) is a warning/test tone, never touched. */
    z52_shutter_sync_slot_backups(ram);
    z52_shutter_redirect_dynamic_slots(ram);

    ram->state.active_pcm_crc32 = z52_shutter_crc32_vol(slot8, FW_SHUTTER1_BYTES);
}

static void z52_shutter_restore_stock(volatile z52_shutter_sound_ram_t *ram) {
    volatile uint8_t *slot8 = (volatile uint8_t *)(uintptr_t)FW_DRAM_SHUTTER1_VA;
    volatile uint8_t *slot9 = (volatile uint8_t *)(uintptr_t)FW_DRAM_SHUTTER2_VA;
    const uint8_t *ro1 = (const uint8_t *)(uintptr_t)FW_RODATA_SHUTTER1_VA;
    const uint8_t *ro2 = (const uint8_t *)(uintptr_t)FW_RODATA_SHUTTER2_VA;

    /* 1. Restore stock .rodata -> DRAM Slot 8 & Slot 9 + mandatory D-cache clean */
    copy_u8_to_vol(slot8, ro1, FW_SHUTTER1_BYTES);
    z52_dcache_clean((const void *)(uintptr_t)FW_DRAM_SHUTTER1_VA, FW_SHUTTER1_BYTES);

    copy_u8_to_vol(slot9, ro2, FW_SHUTTER2_BYTES);
    z52_dcache_clean((const void *)(uintptr_t)FW_DRAM_SHUTTER2_VA, FW_SHUTTER2_BYTES);

    /* 2. Restore original dynamic slots 0..7 pointers & lengths */
    z52_shutter_restore_dynamic_slots(ram);

    ram->state.active_pcm_crc32 = z52_shutter_crc32_vol(slot8, FW_SHUTTER1_BYTES);
}

void z52_shutter_sound_tick(void) {
    volatile z52_shutter_sound_ram_t *ram = z52_shutter_sound_ram();
    volatile z52_shutter_sound_state_t *st = &ram->state;

    z52_shutter_sound_init_if_needed(st);
    z52_shutter_sound_sync_from_persist();

    uint32_t target = Z52_SHUTTER_MODE_STOCK;
    if (z52_feature_enabled(Z52_FEAT_SHUTTER_SOUND)) {
        uint32_t req = st->mode;
        if (req >= Z52_SHUTTER_MODE_LEICA && req <= Z52_SHUTTER_MODE_FILM) {
            target = req;
        }
    }

    if (target != st->applied_mode) {
        if (target == Z52_SHUTTER_MODE_STOCK) {
            z52_shutter_restore_stock(ram);
            st->applied_mode = Z52_SHUTTER_MODE_STOCK;
            st->restore_count++;
        } else {
            z52_shutter_apply_preset(ram, target);
            st->applied_mode = target;
            st->apply_count++;
        }
        st->verify_div = 0u;
        __asm__ volatile("dmb ishst" ::: "memory");
    } else if (target != Z52_SHUTTER_MODE_STOCK) {
        /* Periodically check whether Audio Manager initialized/reverted DRAM or dynamic slots */
        uint32_t div = st->verify_div + 1u;
        if (div >= Z52_SHUTTER_VERIFY_DIV) {
            st->verify_div = 0u;
            if (z52_shutter_needs_reapply(ram, target)) {
                z52_shutter_apply_preset(ram, target);
                st->apply_count++;
                __asm__ volatile("dmb ishst" ::: "memory");
            }
        } else {
            st->verify_div = div;
        }
    }
}

/* ---- Native Menu callbacks (registered via MenuItemSpec) ---- */

uint32_t z52_shutter_sound_menu_get(void) {
    z52_shutter_sound_sync_from_persist();
    volatile z52_shutter_sound_state_t *st = z52_shutter_sound_state();
    if (st->magic != Z52_SHUTTER_MAGIC) {
        return Z52_SHUTTER_MODE_STOCK;
    }
    uint32_t m = st->mode;
    return (m <= Z52_SHUTTER_MODE_MAX) ? m : Z52_SHUTTER_MODE_STOCK;
}

void z52_shutter_sound_menu_pick(uint32_t mode) {
    if (mode > Z52_SHUTTER_MODE_MAX) {
        mode = Z52_SHUTTER_MODE_STOCK;
    }
    volatile z52_shutter_sound_state_t *st = z52_shutter_sound_state();
    if (st->magic != Z52_SHUTTER_MAGIC) {
        z52_shutter_sound_tick();
    }
    st->persist_loaded = 1u;
    st->mode           = mode;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (mode != Z52_SHUTTER_MODE_STOCK) {
        z52_gate_arm_from_menu();
    }
    z52_persist_set_field(Z52_PERSIST_SHUTTER_SHIFT, Z52_PERSIST_SHUTTER_MASK, mode);
    st->persist_saves++;
    z52_shutter_sound_tick();
}
