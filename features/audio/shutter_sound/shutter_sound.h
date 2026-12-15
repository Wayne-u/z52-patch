#ifndef Z52_FEAT_SHUTTER_SOUND_H
#define Z52_FEAT_SHUTTER_SOUND_H

#include <stddef.h>
#include <stdint.h>
#include "z52_gate.h"

#define Z52_SHUTTER_MAGIC         0x5A353253u  /* "Z52S" */
#define Z52_SHUTTER_VERSION       1u

/* Shutter sound preset modes */
#define Z52_SHUTTER_MODE_STOCK    0u  /* Stock Nikon Z5 II shutter sound */
#define Z52_SHUTTER_MODE_LEICA    1u  /* Leica M (soft damped cloth-curtain click) */
#define Z52_SHUTTER_MODE_DSLR     2u  /* Mech DSLR (crisp mirror-slap + dual-curtain) */
#define Z52_SHUTTER_MODE_FILM     3u  /* Film Click (sharp rangefinder click) */
#define Z52_SHUTTER_MODE_MAX      Z52_SHUTTER_MODE_FILM

/* Feature gate bitmask fallback (if not yet defined in runtime/z52_gate.h) */
#ifndef Z52_FEAT_SHUTTER_SOUND
#define Z52_FEAT_SHUTTER_SOUND    (1u << 9)
#endif

/* SNOR persistence bitfield fallbacks (if not yet defined in runtime/z52_persist.h) */
#ifndef Z52_PERSIST_SHUTTER_SHIFT
#define Z52_PERSIST_SHUTTER_SHIFT 2u
#endif
#ifndef Z52_PERSIST_SHUTTER_MASK
#define Z52_PERSIST_SHUTTER_MASK  0x3u
#endif

/*
 * Verified Nikon Z5 II (C1.20) Audio Manager (AudApEv6 / SHTSND) layout:
 *   - Dynamic slots 0..7 at FW_AUDIO_SLOTS_VA (0x0A03A587B0..0x0A03A5882F):
 *     populated asynchronously by 0x40E31958 from SNOR_USER resource 0x54.
 *     Disassembly of 0x40E2E130 (bitmask 0x03FFFCFF) confirms ALL 8 slots 0..7
 *     use Shutter Sound Volume (0x40E2F798, levels 1..5), NOT Beep Volume
 *     (0x40E2F780, levels 1..3 used by sound_id 8 & 9). Note: 0x40E31BA4 maps
 *     sound_id 6 -> slot index 7 (+0x70) and sound_id 7 -> slot index 6 (+0x60).
 *   - sound_id 26 (0x0A1C31B680, 0x4280 = 17,024 B from 0x43E7C128) is a flat
 *     89 ms warning/test tone routed via a separate non-shutter path (0x40E2FCC8)
 *     and is intentionally left untouched.
 */
#ifndef FW_AUDIO_SLOTS_VA
#define FW_AUDIO_SLOTS_VA         0x0A03A587B0ULL /* 8 x 16B dynamic shutter slot descriptors */
#endif
#ifndef FW_AUDIO_SLOT_COUNT
#define FW_AUDIO_SLOT_COUNT       8u
#endif
#ifndef FW_DRAM_SHUTTER1_VA
#define FW_DRAM_SHUTTER1_VA       0x0A1C317980ULL /* Slot 8 DRAM PCM buffer (7,712 B) */
#endif
#ifndef FW_DRAM_SHUTTER2_VA
#define FW_DRAM_SHUTTER2_VA       0x0A1C319800ULL /* Slot 9 DRAM PCM buffer (7,744 B) */
#endif
#ifndef FW_RODATA_SHUTTER1_VA
#define FW_RODATA_SHUTTER1_VA     0x43E784C8ULL   /* Slot 8 stock .rodata (7,712 B) */
#endif
#ifndef FW_RODATA_SHUTTER2_VA
#define FW_RODATA_SHUTTER2_VA     0x43E7A2E8ULL   /* Slot 9 stock .rodata (7,744 B) */
#endif
#ifndef FW_SHUTTER1_BYTES
#define FW_SHUTTER1_BYTES         0x1E20u         /* 7,712 B (1,928 stereo frames @ 48 kHz) */
#endif
#ifndef FW_SHUTTER2_BYTES
#define FW_SHUTTER2_BYTES         0x1E40u         /* 7,744 B (1,936 stereo frames @ 48 kHz) */
#endif

/* Periodic re-verify divider (~8-9 Hz at ~140 Hz tick) to survive late Audio Manager init */
#define Z52_SHUTTER_VERIFY_DIV    16u

/* Dynamic audio slot descriptor (stride 0x10 at FW_AUDIO_SLOTS_VA) */
typedef struct z52_shutter_slot_desc {
    uint64_t ptr;       /* +0x00: PCM buffer pointer */
    uint32_t byte_len;  /* +0x08: PCM buffer byte length */
    uint32_t reserved;  /* +0x0C: padding / stock flags */
} z52_shutter_slot_desc_t;

_Static_assert(sizeof(z52_shutter_slot_desc_t) == 16u, "slot descriptor must be 16 bytes");

/* Runtime state header at Z52_RAM_SHUTTER_SOUND_VA (+0x00..+0x2F, 48 bytes) */
typedef struct z52_shutter_sound_state {
    uint32_t magic;            /* +0x00: Z52_SHUTTER_MAGIC (0x5A353253) */
    uint32_t version;          /* +0x04: Z52_SHUTTER_VERSION (1) */
    uint32_t mode;             /* +0x08: requested mode (0=Stock, 1=Leica M, 2=Mech DSLR, 3=Film Click) */
    uint32_t applied_mode;     /* +0x0C: currently applied mode in DRAM */
    uint32_t apply_count;      /* +0x10: number of custom PCM swaps applied */
    uint32_t restore_count;    /* +0x14: number of restorations back to stock */
    uint32_t active_pcm_crc32; /* +0x18: IEEE CRC32 of Slot 8 DRAM PCM buffer (7,712 B) */
    uint32_t persist_loaded;   /* +0x1C: 1 once SNOR-persisted setting has been synced */
    uint32_t persist_saves;    /* +0x20: number of SNOR save requests issued */
    uint32_t slots_backed_up;  /* +0x24: per-slot backup bitmask (bits 0..7; nonzero if >=1 backed up) */
    uint32_t slots_redirected; /* +0x28: bitmask (bits 0..7) of redirected dynamic slots */
    uint32_t verify_div;       /* +0x2C: periodic integrity check divider counter */
} z52_shutter_sound_state_t;

/* Complete feature state RAM block (176 B <= 256 B slot) */
typedef struct z52_shutter_sound_ram {
    z52_shutter_sound_state_t state;                        /* +0x00..+0x2F (48 B) */
    z52_shutter_slot_desc_t   orig_slots[FW_AUDIO_SLOT_COUNT]; /* +0x30..+0xAF (128 B) */
} z52_shutter_sound_ram_t;

_Static_assert(offsetof(z52_shutter_sound_ram_t, state) == 0x00u, "state offset");
_Static_assert(offsetof(z52_shutter_sound_ram_t, orig_slots) == 0x30u, "orig_slots offset");
_Static_assert(sizeof(z52_shutter_sound_ram_t) == 0xB0u, "z52_shutter_sound_ram_t size must be 176 B");
_Static_assert(sizeof(z52_shutter_sound_ram_t) <= 256u, "z52_shutter_sound_ram_t exceeds 256 B budget");

#ifdef Z52_RAM_SHUTTER_SOUND_SIZE
_Static_assert(
    sizeof(z52_shutter_sound_ram_t) <= Z52_RAM_SHUTTER_SOUND_SIZE,
    "z52_shutter_sound_ram_t exceeds allocated RAM slot"
);
#endif

static inline volatile z52_shutter_sound_ram_t *z52_shutter_sound_ram(void) {
    return (volatile z52_shutter_sound_ram_t *)(uintptr_t)Z52_RAM_SHUTTER_SOUND_VA;
}

static inline volatile z52_shutter_sound_state_t *z52_shutter_sound_state(void) {
    return &z52_shutter_sound_ram()->state;
}

void     z52_shutter_sound_tick(void);
void     z52_shutter_sound_sync_from_persist(void);
uint32_t z52_shutter_sound_menu_get(void);
void     z52_shutter_sound_menu_pick(uint32_t mode);

#endif /* Z52_FEAT_SHUTTER_SOUND_H */
