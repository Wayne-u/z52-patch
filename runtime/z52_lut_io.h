#ifndef Z52_LUT_IO_H
#define Z52_LUT_IO_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_fs.h"

/*
 * Shared Zero-Heap 3D LUT Loader, Fixed 256 KB DRAM Pool & Trilinear Evaluator.
 *
 * Fixed 256 KB DRAM Pool (linear RW alias of unused cave_primary 0x40BA0000..0x40BDFFFF):
 *   - 0x0A165A0000..0x0A165BFFFF (128 KB) : Photo LUT Slots 1..8 (stride 16 KB, 14,739 B each)
 *   - 0x0A165C0000..0x0A165DBFFF (112 KB) : Video LUT Slots 2..8 (stride 16 KB, 14,739 B each)
 *   - 0x0A165DC000..0x0A165DFFFB (16380 B): Shared .ZLUT read/verify scratch buffer
 *   - 0x0A165F0098..0x0A165F009B (4 B)    : Atomic try-lock in z52_core_ram_t (zeroed on boot/resume)
 *
 * Pure read-only code module: ZERO writable .data/.bss sections.
 * Strictly requires .ZLUT v3 (15,251 B: 64B header + 14,739B 17^3 table + 448B host pre-fitted VA bundle).
 */

/* ---- Fixed 256 KB DRAM LUT Pool ---- */
#define Z52_LUT_POOL_VA           0x0A165A0000ULL
#define Z52_LUT_POOL_SIZE         0x00040000u  /* 256 KB */
#define Z52_LUT_SLOT_STRIDE       0x00004000u  /* 16 KB per slot (14,739 B table + headroom) */

#define Z52_LUT_PHOTO_POOL_VA     0x0A165A0000ULL /* 128 KB: Photo Slots 1..8 */
#define Z52_LUT_PHOTO_SLOT_MIN    1u
#define Z52_LUT_PHOTO_SLOT_MAX    8u

#define Z52_LUT_VIDEO_POOL_VA     0x0A165C0000ULL /* 112 KB: Video Slots 2..8 */
#define Z52_LUT_VIDEO_SLOT_MIN    2u
#define Z52_LUT_VIDEO_SLOT_MAX    8u

#define Z52_LUT_SCRATCH_VA        0x0A165DC000ULL
#define Z52_LUT_SCRATCH_SIZE      0x00003FFCu  /* 16,380 B (>= 15,251 B .ZLUT v3) */
/* Placed in zeroed-on-boot/resume core state RAM (z52_core_ram_t.lut_scratch_lock at +0x98),
 * because Loader-mode cold boot only copies ROM up to 0x40900000 and leaves 0x0A165A0000..0x0A165DFFFF
 * uninitialized on real LPDDR4 hardware. */
#define Z52_LUT_SCRATCH_LOCK_VA   (Z52_STATE_RAM_VA + 0x98ULL)

/* ---- .ZLUT v3 Binary Container Constants ---- */
#define Z52_ZLUT_MAGIC            0x54554C5Au  /* "ZLUT" LE */
#define Z52_ZLUT_GRID_SIZE        17u
#define Z52_ZLUT_CS_YCBCR         1u
#define Z52_ZLUT_TABLE_BYTES      14739u       /* 17 * 17 * 17 * 3 */
#define Z52_ZLUT_VA_BUNDLE_SIZE   448u         /* sizeof(z52_va_bundle_t), placed at slot +0x3C00 */
#define Z52_ZLUT_VA_BUNDLE_MAGIC  0x56414654u  /* "VAFT" */
#define Z52_ZLUT_V3_HDR_SIZE      64u
#define Z52_ZLUT_V3_FILE_SIZE     15251u       /* 64 + 14739 + 448 (Video .ZLUT v3) */
#define Z52_ZLUT_V4_HDR_SIZE      64u
#define Z52_ZLUT_V4_BASE_PROFILE_OFF 9u  /* u8 after grade_count, before mean dE00 */
#define Z52_ZLUT_V4_GRADE_SIZE    800u         /* sizeof(z52_mipu_grade_t) */
#define Z52_ZLUT_V4_GRADE_COUNT   4u           /* 25%, 50%, 75%, 100% */
#define Z52_ZLUT_V4_PAYLOAD_SIZE  (Z52_ZLUT_V4_GRADE_SIZE * Z52_ZLUT_V4_GRADE_COUNT) /* 3,200 B */
#define Z52_ZLUT_V4_FILE_SIZE     (Z52_ZLUT_V4_HDR_SIZE + Z52_ZLUT_V4_PAYLOAD_SIZE)  /* 3,264 B (Photo .ZPLUT v4) */
#define Z52_ZLUT_NAME_MAX         32u
#define Z52_ZLUT_SHORT_MAX        8u

#define Z52_ZLUT_FLAG_PHOTO       (1u << 0)
#define Z52_ZLUT_FLAG_VIDEO       (1u << 1)
#define Z52_ZLUT_FLAG_VA_PREFIT   (1u << 2)    /* v3: includes 448B host pre-fitted DISP VA bundle */
#define Z52_ZLUT_FLAG_MIPU_PREFIT (1u << 3)    /* v4: includes 4x800B host pre-fitted MIPU 2A grades */

#define Z52_ZLUT_BASE_ANY         0u
#define Z52_ZLUT_BASE_NEUTRAL     1u
#define Z52_ZLUT_BASE_FLAT        2u
#define Z52_ZLUT_BASE_STANDARD    3u
#define Z52_ZLUT_BASE_CUSTOM_LOG  4u

/* ---- LUT Kind, Source & Status Codes ---- */
#define Z52_LUT_KIND_PHOTO        0u
#define Z52_LUT_KIND_VIDEO        1u

#define Z52_LUT_SRC_NONE          0u
#define Z52_LUT_SRC_BUILTIN       1u
#define Z52_LUT_SRC_SD_A          2u
#define Z52_LUT_SRC_SD_B          3u
#define Z52_LUT_SRC_QEMU_VFS      4u           /* QSD2 / QSD1 */

/* ---- Fixed Pool Slot Pointer Helpers ---- */

static inline uint8_t *z52_lut_photo_slot_ptr(uint32_t slot) {
    if (slot < Z52_LUT_PHOTO_SLOT_MIN || slot > Z52_LUT_PHOTO_SLOT_MAX) {
        return NULL;
    }
    return (uint8_t *)(uintptr_t)(Z52_LUT_PHOTO_POOL_VA + (uint64_t)(slot - 1u) * Z52_LUT_SLOT_STRIDE);
}

static inline uint8_t *z52_lut_video_slot_ptr(uint32_t slot) {
    if (slot < Z52_LUT_VIDEO_SLOT_MIN || slot > Z52_LUT_VIDEO_SLOT_MAX) {
        return NULL;
    }
    return (uint8_t *)(uintptr_t)(Z52_LUT_VIDEO_POOL_VA + (uint64_t)(slot - 2u) * Z52_LUT_SLOT_STRIDE);
}

static inline uint8_t *z52_lut_slot_ptr(uint32_t kind, uint32_t slot) {
    return (kind == Z52_LUT_KIND_PHOTO)
        ? z52_lut_photo_slot_ptr(slot)
        : (kind == Z52_LUT_KIND_VIDEO ? z52_lut_video_slot_ptr(slot) : NULL);
}

/* Read QSD2 VFS generation counter directly (0 if QSD2 is absent). */
static inline uint32_t z52_lut_vfs_generation(void) {
    return z52_qemu_vfs_generation();
}

/* ---- Safe 64-Byte Cache-Line D-Cache Maintenance Helpers (AArch64 Cortex-A53) ---- */

/* Clean D-cache to PoC over [addr, addr + len) (safe for any alignment). */
static inline void z52_dcache_clean_range(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) return;
    uintptr_t start = ((uintptr_t)addr) & ~63ULL;
    uintptr_t end   = (uintptr_t)addr + (uintptr_t)len;
    if (end < (uintptr_t)addr) return;
    for (uintptr_t p = start; p < end; p += 64u) {
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

/* Clean & invalidate D-cache to PoC over [addr, addr + len) (safe for any alignment). */
static inline void z52_dcache_clean_inv_range(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) return;
    uintptr_t start = ((uintptr_t)addr) & ~63ULL;
    uintptr_t end   = (uintptr_t)addr + (uintptr_t)len;
    if (end < (uintptr_t)addr) return;
    for (uintptr_t p = start; p < end; p += 64u) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

/* Invalidate D-cache over [addr, addr + len) before CPU reads DMA-written RAM.
 * Uses dc civac on partial edge cache lines so adjacent dirty bytes are never lost,
 * and dc ivac on all fully-covered interior 64B cache lines. */
static inline void z52_dcache_inv_range(const void *addr, uint64_t len) {
    if (!addr || len == 0ULL) return;
    uintptr_t raw_start = (uintptr_t)addr;
    uintptr_t raw_end   = raw_start + (uintptr_t)len;
    if (raw_end < raw_start) return;

    uintptr_t p = raw_start & ~63ULL;
    if (p < raw_start) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
    uintptr_t full_end = raw_end & ~63ULL;
    while (p < full_end) {
        __asm__ volatile("dc ivac, %0" :: "r"(p) : "memory");
        p += 64u;
    }
    if (p < raw_end) {
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

/* ---- Shared Fixed-Point 17^3 Trilinear YCbCr -> YCbCr Evaluator ---- */

static inline void z52_lut_trilinear_17(
    const uint8_t *lut,
    uint8_t y, uint8_t cb, uint8_t cr,
    uint8_t *oy, uint8_t *ocb, uint8_t *ocr) {
    uint32_t yi  = (uint32_t)y >> 4;
    uint32_t yf  = (uint32_t)y & 15u;
    uint32_t cbi = (uint32_t)cb >> 4;
    uint32_t cbf = (uint32_t)cb & 15u;
    uint32_t cri = (uint32_t)cr >> 4;
    uint32_t crf = (uint32_t)cr & 15u;

    uint32_t y0w  = 16u - yf;
    uint32_t cb0w = 16u - cbf;
    uint32_t cr0w = 16u - crf;

    uint32_t w000 = y0w * cb0w * cr0w;
    uint32_t w001 = y0w * cb0w * crf;
    uint32_t w010 = y0w * cbf  * cr0w;
    uint32_t w011 = y0w * cbf  * crf;
    uint32_t w100 = yf  * cb0w * cr0w;
    uint32_t w101 = yf  * cb0w * crf;
    uint32_t w110 = yf  * cbf  * cr0w;
    uint32_t w111 = yf  * cbf  * crf;

    const uint32_t s_cr = 3u;
    const uint32_t s_cb = 17u * 3u;
    const uint32_t s_y  = 17u * 17u * 3u;
    const uint8_t *p = lut + ((yi * 17u + cbi) * 17u + cri) * 3u;

    uint32_t ry = (
        (uint32_t)p[0]                    * w000 +
        (uint32_t)p[s_cr]                 * w001 +
        (uint32_t)p[s_cb]                 * w010 +
        (uint32_t)p[s_cb + s_cr]          * w011 +
        (uint32_t)p[s_y]                  * w100 +
        (uint32_t)p[s_y + s_cr]           * w101 +
        (uint32_t)p[s_y + s_cb]           * w110 +
        (uint32_t)p[s_y + s_cb + s_cr]    * w111 + 2048u) >> 12;

    uint32_t rcb = (
        (uint32_t)p[1]                      * w000 +
        (uint32_t)p[1u + s_cr]              * w001 +
        (uint32_t)p[1u + s_cb]              * w010 +
        (uint32_t)p[1u + s_cb + s_cr]       * w011 +
        (uint32_t)p[1u + s_y]               * w100 +
        (uint32_t)p[1u + s_y + s_cr]        * w101 +
        (uint32_t)p[1u + s_y + s_cb]        * w110 +
        (uint32_t)p[1u + s_y + s_cb + s_cr] * w111 + 2048u) >> 12;

    uint32_t rcr = (
        (uint32_t)p[2]                      * w000 +
        (uint32_t)p[2u + s_cr]              * w001 +
        (uint32_t)p[2u + s_cb]              * w010 +
        (uint32_t)p[2u + s_cb + s_cr]       * w011 +
        (uint32_t)p[2u + s_y]               * w100 +
        (uint32_t)p[2u + s_y + s_cr]        * w101 +
        (uint32_t)p[2u + s_y + s_cb]        * w110 +
        (uint32_t)p[2u + s_y + s_cb + s_cr] * w111 + 2048u) >> 12;

    *oy  = (uint8_t)(ry  > 255u ? 255u : ry);
    *ocb = (uint8_t)(rcb > 255u ? 255u : rcb);
    *ocr = (uint8_t)(rcr > 255u ? 255u : rcr);
}

/* ---- Compiled Pure-RO Helper (runtime/z52_lut_io.c) ---- */

/* Compute IEEE 802.3 CRC32 over `len` bytes. */
uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len);

#endif /* Z52_LUT_IO_H */
