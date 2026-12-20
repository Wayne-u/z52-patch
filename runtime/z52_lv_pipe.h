#ifndef Z52_LV_PIPE_H
#define Z52_LV_PIPE_H

#include <stdint.h>
#include "z52_ram.h"

/*
 * 60-FPS Frame-Synchronized LiveView NV12/NV16 Display Pipeline (Pure-RO).
 *
 * Hooks Nikon Z5 II's LiveView Display Driver frame-submit call site
 * (0x402D5C28 -> bl 0x402D9094, stage="before") and applies AArch64 NEON
 * False Color grading in-place on the display-only Y/UV planes through the
 * Write-Back Cacheable MMU alias (0x0C40..0x0CFF / 0x0E00..0x0E3F via z52_mem.h)
 * BEFORE DISP0/DISP1 hardware scanout.
 *
 * Key properties:
 *   - Cacheable DRAM access + dc ivac / dc cvac (~1.0-1.5 ms/frame on Cortex-A53)
 *   - Hand-tuned AArch64 NEON vqtbl4q_u8/vqtbx4q_u8 planar 256-byte LUT kernel
 *   - Strict 8-bit format gating (fmt==3 NV16, fmt==4 NV12; 10-bit/packed skipped)
 *   - Exact active crop-box bounds (crop_x0/y0/x1/y1 from 0x0A02F8E144..E14A)
 *   - 4-slot double-apply ring guard (zero flicker on EVF+LCD / RSZ ring re-submits)
 *   - Zero recording / Still JPEG contamination (strictly display-out buffer)
 *
 * Note: Video Log LUT and Photo LiveView LUT run in 0%-CPU hardware (DISP View Assist
 * / ISP color pipeline); legacy Z52_LV_OWNER_* constants are preserved for ABI stability.
 */

#define Z52_LV_OWNER_NONE       0u
#define Z52_LV_OWNER_FC         1u
#define Z52_LV_OWNER_LOG_LUT    2u
#define Z52_LV_OWNER_PHOTO_LUT  3u
#define Z52_LV_OWNER_PHOTO_FX   4u

#define Z52_LV_CACHE_MAGIC      0x5A354C56u  /* "Z5LV" */
#define Z52_LV_GUARD_SLOTS      8u

/* Per-buffer double-grade guard slot (48 B x 8 = 384 B, covers 6-buffer RSZ rings). */
typedef struct z52_lv_guard_entry {
    uint64_t y_pa;       /* +0x00: canonical physical Y plane address (at crop_y0) */
    uint64_t uv_pa;      /* +0x08: canonical physical UV plane address (at crop_y0) */
    uint64_t active_va;  /* +0x10: active False Color LUT VA */
    uint32_t owner;      /* +0x18: Z52_LV_OWNER_* */
    uint32_t gen;        /* +0x1C: lv->lut_gen */
    uint32_t pre_fp;     /* +0x20: 8-point FNV-1a pixel fingerprint BEFORE grading */
    uint32_t post_fp;    /* +0x24: 8-point FNV-1a pixel fingerprint AFTER grading */
    uint32_t crop_xy;    /* +0x28: crop_x0 | (crop_w << 16) */
    uint32_t crop_wh;    /* +0x2C: crop_h | (is_nv12 << 16) */
} z52_lv_guard_entry_t;

_Static_assert(sizeof(z52_lv_guard_entry_t) == 48u, "z52_lv_guard_entry_t must be 48 bytes");

/* 1,280 B RAM block allocated via GateFeature.ram_bytes (Z52_RAM_GATE_VA).
 * Houses the 8-slot ring guard and 64-byte-aligned split 256-byte NEON Y/Cb/Cr
 * False Color LUTs in L1D-hot cacheable RAM. */
typedef struct z52_lv_pipe_cache {
    uint32_t magic;                             /* +0x000: Z52_LV_CACHE_MAGIC */
    uint32_t guard_next;                        /* +0x004: next eviction index in guard[0..7] */
    uint64_t fc_cache_va;                       /* +0x008: unpacked source fc_lut_va */
    uint32_t fc_cache_gen;                      /* +0x010: lv->lut_gen when unpacked */
    uint32_t busy;                              /* +0x014: atomic in-progress lock (prevents overlap) */
    uint32_t task_active;                       /* +0x018: 1 once unlocked hook (0x402BF514) ran */
    uint32_t _hdr_pad[9];                       /* +0x01C..+0x03F: pad header to 64 B */
    z52_lv_guard_entry_t guard[Z52_LV_GUARD_SLOTS]; /* +0x040..+0x1BF: 384 B (8 x 48 B) */
    uint8_t  fc_y[256];                         /* +0x1C0..+0x2BF: 64B-aligned Y LUT */
    uint8_t  fc_cb[256];                        /* +0x2C0..+0x3BF: 64B-aligned Cb LUT */
    uint8_t  fc_cr[256];                        /* +0x3C0..+0x4BF: 64B-aligned Cr LUT */
    uint8_t  _reserved[64];                     /* +0x4C0..+0x4FF: pad to 1,280 B (0x500) */
} z52_lv_pipe_cache_t;

_Static_assert(sizeof(z52_lv_pipe_cache_t) == 1280u, "z52_lv_pipe_cache_t must be 1280 bytes");
#ifdef Z52_RAM_GATE_SIZE
_Static_assert(sizeof(z52_lv_pipe_cache_t) <= Z52_RAM_GATE_SIZE, "z52_lv_pipe_cache_t exceeds gate RAM");
#endif

static inline z52_lv_pipe_cache_t *z52_lv_pipe_cache(void) {
#ifdef Z52_RAM_GATE_VA
    return (z52_lv_pipe_cache_t *)(uintptr_t)Z52_RAM_GATE_VA;
#else
    return (z52_lv_pipe_cache_t *)(uintptr_t)(Z52_STATE_RAM_VA + 0x7000ULL);
#endif
}

/* HookSpec callback installed at 0x402BF514 -> b 0x402D5978 (unlocked, BEFORE 0x402D5A14). */
void z52_lv_pipe_task_submit_before(uint64_t *regs);

/* HookSpec callback installed at 0x402D5C28 -> bl 0x402D9094 (legacy fallback; skipped if task_active). */
void z52_lv_pipe_submit_before(uint64_t *regs);

#endif /* Z52_LV_PIPE_H */
