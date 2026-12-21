#ifndef Z52_WAV_IO_H
#define Z52_WAV_IO_H

#include <stdint.h>
#include "z52_fs.h"

/*
 * Pure-RO In-Camera WAV -> .ZSM Shutter Sound Importer & Library Reader.
 *
 * Converts any standard PCM RIFF/WAVE file (8/16/24-bit, mono/stereo,
 * 8000..192000 Hz) from SD:/IMPORT/SOUND/ into a 7,776-byte managed .ZSM
 * binary (64 B header + 7,712 B 48 kHz 16-bit stereo PCM with tail fade-out)
 * saved to SD:/Z52/LIB/SOUND/Sxx.ZSM.
 *
 * Zero heap, zero writable .data/.bss, zero libc/libm.
 */

#define Z52_ZSM_MAGIC           0x314D535Au  /* "ZSM1" LE */
#define Z52_ZSM_VERSION         1u
#define Z52_ZSM_HDR_SIZE        64u
#define Z52_ZSM_PCM_BYTES       7712u        /* 1,928 stereo 48 kHz 16-bit frames */
#define Z52_ZSM_PCM_FRAMES      1928u
#define Z52_ZSM_FILE_SIZE       (Z52_ZSM_HDR_SIZE + Z52_ZSM_PCM_BYTES) /* 7,776 B */
#define Z52_ZSM_NAME_MAX        24u
#define Z52_ZSM_SHORT_MAX       8u

#define Z52_WAV_OK              0
#define Z52_WAV_ERR_ARG        (-1)
#define Z52_WAV_ERR_OPEN       (-2)
#define Z52_WAV_ERR_FORMAT     (-3)
#define Z52_WAV_ERR_WRITE      (-4)
#define Z52_WAV_ERR_CRC        (-5)

typedef struct z52_zsm_header {
    uint32_t magic;                      /* +0x00: Z52_ZSM_MAGIC */
    uint16_t version;                    /* +0x04: 1 */
    uint16_t flags;                      /* +0x06: 0 */
    uint32_t pcm_bytes;                  /* +0x08: 7712 */
    uint32_t pcm_crc32;                  /* +0x0C: IEEE CRC32 of PCM payload */
    char     name[Z52_ZSM_NAME_MAX];     /* +0x10..+0x27: sanitized <=23 char display name */
    char     short_name[Z52_ZSM_SHORT_MAX]; /* +0x28..+0x2F: <=6 char parent short badge */
    uint32_t src_rate;                   /* +0x30: original WAV sample rate */
    uint16_t src_channels;               /* +0x34: 1 or 2 */
    uint16_t src_bits;                   /* +0x36: 8, 16, or 24 */
    uint32_t reserved[2];                /* +0x38..+0x3F: 0 */
} z52_zsm_header_t;

_Static_assert(sizeof(z52_zsm_header_t) == Z52_ZSM_HDR_SIZE, "z52_zsm_header_t must be 64 B");

/* Format managed library path "Z52\\LIB\\SOUND\\Sxx.ZSM" for slot 4..16. */
void z52_zsm_slot_path(uint32_t slot, char *out, uint32_t cap);

/*
 * Stream-parse a .wav file from SD:/IMPORT/SOUND/<item->name>, resample to
 * 48 kHz 16-bit stereo (7,712 B), and write SD:/Z52/LIB/SOUND/Sxx.ZSM.
 * Never modifies or deletes the source WAV file.
 */
int32_t z52_wav_import_to_slot(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    char                    *out_name,
    uint32_t                 out_name_cap,
    char                    *out_short,
    uint32_t                 out_short_cap);

/* Read only the 64-byte header of a managed .ZSM slot (fast metadata scan). */
int32_t z52_zsm_read_header(uint32_t slot, z52_zsm_header_t *out_hdr);

/* Load and CRC-verify the full 7,712 B PCM payload of a managed .ZSM slot into dst_pcm. */
int32_t z52_zsm_load_slot(uint32_t slot, uint8_t *dst_pcm, z52_zsm_header_t *out_hdr);

/* Delete managed .ZSM file for `slot` (never touches SD:/IMPORT/SOUND/). */
int32_t z52_zsm_delete_slot(uint32_t slot);

#endif /* Z52_WAV_IO_H */
