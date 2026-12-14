#ifndef Z52_PERSIST_H
#define Z52_PERSIST_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * Shared SNOR persistence service using the upper 24 bits of Nikon settings item 0x0F0B
 * (RAM word at FW_PERSIST_WORD_VA = 0x0A03EA2374).
 *
 * Word layout:
 *   bits  0.. 7 : Nikon stock setting byte (NEVER modified)
 *   bits  8..23 : 16-bit patch payload:
 *                   bits 13..15 = magic 0xA000 (101b)
 *                   bits  8.. 9 = Multi-Log mode (0=N-Log, 1=S-Log3, 2=Log3G10)
 *                   bits 10..12 = reserved (3 bits, e.g. desqueeze)
 *                   bits  0.. 7 = reserved (8 bits, e.g. bitrate / crop flags)
 *   bits 24..31 : CRC-8 (poly 0x07) over the 16-bit payload
 */

#define Z52_PERSIST_MAGIC_MASK  0xE000u
#define Z52_PERSIST_MAGIC_VAL   0xA000u

/* Allocated field slices within the 13-bit payload (bits 0..12; 13..15 = magic) */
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

/* Returns 1 if a valid Z52 persisted payload is present and writes it to *out_payload. */
int      z52_persist_read_raw(uint16_t *out_payload);

/* Read a bit-field from persisted payload, returning default_val if factory-empty/invalid. */
uint32_t z52_persist_get_field(uint32_t shift, uint32_t mask, uint32_t default_val);

/* Atomically update a bit-field (preserving stock bits 0..7 and all other fields) and flush to SNOR. */
void     z52_persist_set_field(uint32_t shift, uint32_t mask, uint32_t val);

#endif /* Z52_PERSIST_H */
