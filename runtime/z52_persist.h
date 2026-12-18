#ifndef Z52_PERSIST_H
#define Z52_PERSIST_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Shared SNOR persistence service using the upper 24 bits of two Nikon
 * 1-byte-in-4-byte settings items:
 *   - Word 1: item 0x0F0B at FW_PERSIST_WORD_VA  (0x0A03EA2374)
 *   - Word 2: item 0x0F20 at FW_PERSIST_WORD2_VA (0x0A03EA23C8)
 *
 * Common 32-bit word layout (both words):
 *   bits  0.. 7 : Nikon stock setting byte (NEVER modified)
 *   bits  8..23 : 16-bit patch payload:
 *                   bits 13..15 = magic 0xA000 (101b)
 *                   bits  0..12 = 13-bit feature payload
 *   bits 24..31 : CRC-8 (poly 0x07) over the 16-bit payload
 *
 * Word 1 (0x0F0B) 13-bit payload allocation:
 *   bits  0.. 1 : False color mode     (Z52_PERSIST_FC_*)
 *   bits  2.. 3 : Shutter sound preset (Z52_PERSIST_SHUTTER_*)
 *   bits  4.. 5 : Legacy 2-bit LUT     (Z52_PERSIST_LUT_*, retained for migration)
 *   bits  6.. 7 : N-RAW bitrate tier   (Z52_PERSIST_NRAW_TIER_*)
 *   bits  8.. 9 : Multi-Log mode       (Z52_PERSIST_LOG_*)
 *   bits 10..11 : N-RAW OpenGate mode  (Z52_PERSIST_OPENGATE_*)
 *   bit  12     : Reserved (1 bit)
 *
 * Word 2 (0x0F20) 13-bit payload allocation:
 *   bits  0.. 3 : Photo 3D LUT slot    (0=OFF, 1..8=Slot 1..8)
 *   bits  4.. 7 : Video Log LUT slot   (0=OFF, 1=Rec.709, 2..8=Slot 2..8)
 *   bits  8..12 : N-RAW restore (format, rate index, valid)
 */

#define Z52_PERSIST_MAGIC_MASK  0xE000u
#define Z52_PERSIST_MAGIC_VAL   0xA000u

/* Word 1 (0x0F0B) field slices within the 13-bit payload (bits 0..12; 13..15 = magic) */
#define Z52_PERSIST_FC_SHIFT        0u
#define Z52_PERSIST_FC_MASK         0x3u
#define Z52_PERSIST_SHUTTER_SHIFT   2u
#define Z52_PERSIST_SHUTTER_MASK    0x3u
#define Z52_PERSIST_LUT_SHIFT       4u
#define Z52_PERSIST_LUT_MASK        0x3u
#define Z52_PERSIST_NRAW_TIER_SHIFT 6u
#define Z52_PERSIST_NRAW_TIER_MASK  0x3u
#define Z52_PERSIST_LOG_SHIFT       8u
#define Z52_PERSIST_LOG_MASK        0x3u
#define Z52_PERSIST_OPENGATE_SHIFT  10u
#define Z52_PERSIST_OPENGATE_MASK   0x3u

/* Word 2 (0x0F20) field slices within the 13-bit payload (bits 0..12; 13..15 = magic) */
#define Z52_PERSIST2_PHOTO_LUT_SHIFT 0u
#define Z52_PERSIST2_PHOTO_LUT_MASK  0xFu
#define Z52_PERSIST2_LOG_LUT_SHIFT   4u
#define Z52_PERSIST2_LOG_LUT_MASK    0xFu
#define Z52_PERSIST2_NRAW_SHIFT      8u
#define Z52_PERSIST2_NRAW_MASK       0x1Fu

/* Shared CRC-8 and word encode/decode helpers (inline so Word 2 needs no loader reflash) */
static inline uint32_t z52_persist_crc8_16(uint32_t payload) {
    uint32_t crc = 0u;
    for (uint32_t i = 0u; i < 2u; i++) {
        crc ^= (payload >> (i * 8u)) & 0xFFu;
        for (uint32_t b = 0u; b < 8u; b++) {
            crc = ((crc << 1u) ^ ((crc & 0x80u) ? 0x07u : 0u)) & 0xFFu;
        }
    }
    return crc;
}

static inline int z52_persist_decode_word(uint32_t word, uint16_t *out_payload) {
    if ((word >> 8u) == 0u) {
        return 0; /* Factory empty */
    }
    uint32_t payload = (word >> 8u) & 0xFFFFu;
    uint32_t chk     = (word >> 24u) & 0xFFu;
    if ((payload & Z52_PERSIST_MAGIC_MASK) != Z52_PERSIST_MAGIC_VAL) {
        return 0;
    }
    if (z52_persist_crc8_16(payload) != chk) {
        return 0;
    }
    if (out_payload) {
        *out_payload = (uint16_t)payload;
    }
    return 1;
}

static inline uint32_t z52_persist_encode_word(uint32_t old_word, uint16_t payload) {
    uint32_t p   = ((uint32_t)payload & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL;
    uint32_t chk = z52_persist_crc8_16(p);
    return (old_word & 0xFFu) | (p << 8u) | (chk << 24u);
}

/* ---- Word 1 (0x0F0B) API (resident in z52_persist.c) ---- */

/* Returns 1 if a valid Z52 persisted payload is present and writes it to *out_payload. */
int      z52_persist_read_raw(uint16_t *out_payload);

/* Read a bit-field from persisted payload, returning default_val if factory-empty/invalid. */
uint32_t z52_persist_get_field(uint32_t shift, uint32_t mask, uint32_t default_val);

/* Atomically update a bit-field (preserving stock bits 0..7 and all other fields) and flush to SNOR. */
void     z52_persist_set_field(uint32_t shift, uint32_t mask, uint32_t val);

/* Patch-side bounded update for menu callbacks. A strong CAS may retry
 * STXR indefinitely inside one attempt. Weak CAS lets the caller fall
 * back to RAM-only settings when the exclusive store cannot complete. */
static inline int z52_persist_try_flush_field(
    uint32_t shift, uint32_t mask, uint32_t val, int other_dirty) {
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
    uint32_t old = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    for (unsigned tries = 0; tries < 8; ++tries) {
        uint16_t payload = Z52_PERSIST_MAGIC_VAL;
        z52_persist_decode_word(old, &payload);
        payload = (uint16_t)((payload & ~(mask << shift)) | ((val & mask) << shift));
        payload = (uint16_t)((payload & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL);
        uint32_t next = z52_persist_encode_word(old, payload);
        if (next == old && !other_dirty) return 1;
        if (next == old || __atomic_compare_exchange_n(slot, &old, next, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            (void)z52_persist_read_raw((uint16_t *)0);
            z52_core_ram()->persist.save_count++;
            fw_save_settings();
            return 1;
        }
    }
    return 0;
}

static inline int z52_persist_try_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    return z52_persist_try_flush_field(shift, mask, val, 0);
}

/* Word classification states (distinguish factory-empty, valid, and corrupt CRC/magic) */
#define Z52_PERSIST_WORD_CORRUPT (-1)
#define Z52_PERSIST_WORD_EMPTY    0
#define Z52_PERSIST_WORD_VALID    1

/* Classify a persisted SNOR word without altering stock low byte semantics. */
static inline int z52_persist_classify_word(uint32_t word, uint16_t *out_payload) {
    if ((word >> 8u) == 0u) {
        return Z52_PERSIST_WORD_EMPTY;
    }
    uint32_t payload = (word >> 8u) & 0xFFFFu;
    uint32_t chk     = (word >> 24u) & 0xFFu;
    if ((payload & Z52_PERSIST_MAGIC_MASK) != Z52_PERSIST_MAGIC_VAL ||
        z52_persist_crc8_16(payload) != chk) {
        return Z52_PERSIST_WORD_CORRUPT;
    }
    if (out_payload) {
        *out_payload = (uint16_t)payload;
    }
    return Z52_PERSIST_WORD_VALID;
}

/* Seed a newly initialized Word 2 payload from Word 1's legacy 2-bit Photo LUT
 * (bits 4..5, values 1..3) ONLY when Word 2 is not yet valid (factory-empty or
 * corrupt). Once Word 2 is valid (including explicit Photo LUT == 0 / OFF),
 * Word 1 is never consulted again. */
static inline uint16_t z52_persist2_seed_payload(uint32_t word2, uint32_t word1) {
    uint16_t payload2 = Z52_PERSIST_MAGIC_VAL;
    if (z52_persist_classify_word(word2, &payload2) == Z52_PERSIST_WORD_VALID) {
        return payload2;
    }
    uint16_t payload1 = 0u;
    if (z52_persist_classify_word(word1, &payload1) == Z52_PERSIST_WORD_VALID) {
        uint32_t legacy_lut = ((uint32_t)payload1 >> Z52_PERSIST_LUT_SHIFT) & Z52_PERSIST_LUT_MASK;
        if (legacy_lut >= 1u && legacy_lut <= 3u) {
            payload2 = (uint16_t)(payload2 |
                ((legacy_lut & Z52_PERSIST2_PHOTO_LUT_MASK) << Z52_PERSIST2_PHOTO_LUT_SHIFT));
        }
    }
    return payload2;
}

/* Compute an updated Word 2 preserving stock low 8 bits, other fields, magic,
 * CRC-8, and any unmigrated legacy Photo LUT from the paired Word 1. */
static inline uint32_t z52_persist2_update_word(
    uint32_t old_word2, uint32_t word1, uint32_t shift, uint32_t mask, uint32_t val) {
    uint16_t base_payload = z52_persist2_seed_payload(old_word2, word1);
    uint32_t updated = ((uint32_t)base_payload & ~(mask << shift)) | ((val & mask) << shift);
    uint16_t final_payload = (uint16_t)((updated & ~Z52_PERSIST_MAGIC_MASK) | Z52_PERSIST_MAGIC_VAL);
    return z52_persist_encode_word(old_word2, final_payload);
}

/* ---- Word 2 (0x0F20) API (static inline: works in both static builds and WL.PATCH without reflash) ---- */

/* Returns 1 if Word 2 (0x0F20) contains a valid magic+CRC-8 payload. */
static inline int z52_persist2_read_raw(uint16_t *out_payload) {
    uint32_t word = *(volatile const uint32_t *)(uintptr_t)FW_PERSIST_WORD2_VA;
    return z52_persist_decode_word(word, out_payload);
}

/* Read a bit-field from Word 2, returning default_val if factory-empty/invalid. */
static inline uint32_t z52_persist2_get_field(uint32_t shift, uint32_t mask, uint32_t default_val) {
    uint16_t payload = 0u;
    if (!z52_persist2_read_raw(&payload)) {
        return default_val;
    }
    return ((uint32_t)payload >> shift) & mask;
}

/* Stage a companion field before a single settings flush. Preserve the original
 * word when clearing an absent field. Each CAS is bounded independently. */
static inline int z52_persist2_try_stage_field(
    uint32_t shift, uint32_t mask, uint32_t val, int *dirty) {
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_PERSIST_WORD2_VA;
    uint32_t old = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    *dirty = 0;
    for (unsigned i = 0; i < 8; ++i) {
        uint32_t first = *(volatile const uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
        uint16_t payload = z52_persist2_seed_payload(old, first);
        if (((payload >> shift) & mask) == (val & mask)) return 1;
        uint32_t next = z52_persist2_update_word(old, first, shift, mask, val);
        if (__atomic_compare_exchange_n(slot, &old, next, 1, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            *dirty = 1;
            return 1;
        }
    }
    return 0;
}

/* Atomically update a bit-field in Word 2 (preserving stock bits 0..7, other fields,
 * and unmigrated legacy Photo LUT from Word 1 on first init) and flush SNOR. */
static inline void z52_persist2_set_field(uint32_t shift, uint32_t mask, uint32_t val) {
    uint32_t *slot = (uint32_t *)(uintptr_t)FW_PERSIST_WORD2_VA;
    uint32_t old_w = __atomic_load_n(slot, __ATOMIC_ACQUIRE);

    for (uint32_t tries = 0u; tries < 8u; tries++) {
        uint32_t word1 = *(volatile const uint32_t *)(uintptr_t)FW_PERSIST_WORD_VA;
        uint32_t new_w = z52_persist2_update_word(old_w, word1, shift, mask, val);
        if (new_w == old_w) {
            break;
        }
        if (__atomic_compare_exchange_n(slot, &old_w, new_w, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE)) {
            break;
        }
    }

    z52_core_ram()->persist.save_count++;
    fw_save_settings();
}

/* Load both 4-bit LUT slots (0..8) from Word 2. Returns 1 if Word 2 was valid, 0 if empty/invalid. */
static inline int z52_persist2_load(uint32_t *out_photo_lut, uint32_t *out_log_lut) {
    uint16_t payload = 0u;
    if (!z52_persist2_read_raw(&payload)) {
        return 0;
    }
    if (out_photo_lut) {
        *out_photo_lut = ((uint32_t)payload >> Z52_PERSIST2_PHOTO_LUT_SHIFT) & Z52_PERSIST2_PHOTO_LUT_MASK;
    }
    if (out_log_lut) {
        *out_log_lut = ((uint32_t)payload >> Z52_PERSIST2_LOG_LUT_SHIFT) & Z52_PERSIST2_LOG_LUT_MASK;
    }
    return 1;
}

/* Atomically save both 4-bit LUT slots (photo_lut 0..8, log_lut 0..8) to Word 2 and flush SNOR. */
static inline void z52_persist2_save(uint32_t photo_lut, uint32_t log_lut) {
    uint32_t combined = ((photo_lut & Z52_PERSIST2_PHOTO_LUT_MASK) << Z52_PERSIST2_PHOTO_LUT_SHIFT)
                      | ((log_lut   & Z52_PERSIST2_LOG_LUT_MASK)   << Z52_PERSIST2_LOG_LUT_SHIFT);
    z52_persist2_set_field(0u, 0xFFu, combined);
}

#endif /* Z52_PERSIST_H */
