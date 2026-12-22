#ifndef Z52_LUT_IO_H
#define Z52_LUT_IO_H

#include <stddef.h>
#include <stdint.h>
#include "fw_api.h"
#include "z52_fs.h"

/*
 * Shared Fixed 256 KB DRAM LUT Pool Layout & IEEE CRC32 Helper (Pure-RO).
 *
 * Fixed 256 KB DRAM Pool (linear RW alias of unused cave_primary 0x40BA0000..0x40BDFFFF):
 *   - 0x0A165A0000..0x0A165AFFFF (64 KB) : Photo LUT Slots 1..16 (4 KB stride, .ZPL 3,264 B)
 *   - 0x0A165B0000..0x0A165B0FFF (4 KB)  : Photo .ZPL import staging buffer
 *   - 0x0A165B1000..0x0A165BFFFF (60 KB) : In-camera cube fitter scratch workspace (z52_cube_fit_internal.h)
 *   - 0x0A165C0000..0x0A165C1FFF (8 KB)  : Reserved (former DISP bundle slots)
 *   - 0x0A165C2000..0x0A165C7FFF (24 KB) : Active Video 17^3 YUV 3D LUT (z52_video_3dlut_t, 19,972 B)
 *   - 0x0A165C8000..0x0A165CDFFF (24 KB) : .ZVL v3 import/load staging buffer (under lut_scratch_lock)
 *   - 0x0A165DC000..0x0A165DFFFB (16380 B): Shared 17^3 RGB / WAV scratch buffer
 *   - 0x0A165F0098..0x0A165F009B (4 B)   : Atomic try-lock in z52_core_ram_t (zeroed on boot/resume)
 */

/* ---- Fixed 256 KB DRAM LUT Pool ---- */
#define Z52_LUT_POOL_VA             0x0A165A0000ULL
#define Z52_LUT_POOL_SIZE           0x00040000u  /* 256 KB */

#define Z52_LUT_PHOTO_POOL_VA       0x0A165A0000ULL
#define Z52_LUT_VIDEO_POOL_VA       0x0A165C0000ULL
#define Z52_LUT_VIDEO_3D_VA         0x0A165C2000ULL
#define Z52_LUT_VIDEO_3D_SIZE       0x00006000u  /* 24 KB */
#define Z52_LUT_VIDEO_3D_STAGE_VA   0x0A165C8000ULL
#define Z52_LUT_VIDEO_3D_STAGE_SIZE 0x00006000u  /* 24 KB */

#define Z52_LUT_SCRATCH_VA        0x0A165DC000ULL
#define Z52_LUT_SCRATCH_SIZE      0x00003FFCu  /* 16,380 B */
/* Placed in zeroed-on-boot/resume core state RAM (z52_core_ram_t.lut_scratch_lock at +0x98),
 * because Loader-mode cold boot only copies ROM up to 0x40900000 and leaves 0x0A165A0000..0x0A165DFFFF
 * uninitialized on real LPDDR4 hardware. */
#define Z52_LUT_SCRATCH_LOCK_VA   (Z52_STATE_RAM_VA + 0x98ULL)

/* ---- Shared LUT Metadata Constants ---- */
#define Z52_ZLUT_TABLE_BYTES      14739u       /* 17 * 17 * 17 * 3 */

#define Z52_ZLUT_BASE_ANY         0u
#define Z52_ZLUT_BASE_NEUTRAL     1u
#define Z52_ZLUT_BASE_FLAT        2u
#define Z52_ZLUT_BASE_STANDARD    3u
#define Z52_ZLUT_BASE_CUSTOM_LOG  4u

#define Z52_LUT_SRC_NONE          0u
#define Z52_LUT_SRC_BUILTIN       1u
#define Z52_LUT_SRC_SD_A          2u
#define Z52_LUT_SRC_SD_B          3u
#define Z52_LUT_SRC_QEMU_VFS      4u           /* QSD2 / QSD1 */

/* Read QSD2 VFS generation counter directly (0 if QSD2 is absent). */
static inline uint32_t z52_lut_vfs_generation(void) {
    return z52_qemu_vfs_generation();
}

/* ---- Compiled Pure-RO Helper (runtime/z52_lut_io.c) ---- */

/* Compute IEEE 802.3 CRC32 over `len` bytes. */
uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len);

#endif /* Z52_LUT_IO_H */
