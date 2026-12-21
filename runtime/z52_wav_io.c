#include "z52_wav_io.h"
#include "z52_ui_kit.h"
#include "z52_lut_io.h"

static uint32_t wav_crc32(const uint8_t *data, uint32_t len) {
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

static uint16_t rd_u16_le(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8u);
}

static uint32_t rd_u32_le(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8u) |
           ((uint32_t)p[2] << 16u) | ((uint32_t)p[3] << 24u);
}

static void wr_i16_le(uint8_t *p, int16_t v) {
    uint16_t u = (uint16_t)v;
    p[0] = (uint8_t)(u & 0xFFu);
    p[1] = (uint8_t)((u >> 8u) & 0xFFu);
}

void z52_zsm_slot_path(uint32_t slot, char *out, uint32_t cap) {
    char num[8];
    z52_ui_strlcpy(out, "Z52\\LIB\\SOUND\\S", cap);
    z52_ui_fmt_u32(num, sizeof(num), slot, 2u);
    z52_ui_strlcat(out, num, cap);
    z52_ui_strlcat(out, ".ZSM", cap);
}

static int16_t decode_sample(const uint8_t *p, uint16_t bits) {
    if (bits == 8u) {
        return (int16_t)(((int32_t)p[0] - 128) << 8);
    }
    if (bits == 16u) {
        return (int16_t)rd_u16_le(p);
    }
    /* 24-bit signed LE: take top 16 bits */
    return (int16_t)((uint16_t)p[1] | ((uint16_t)p[2] << 8u));
}

int32_t z52_wav_import_to_slot(
    const z52_fs_dir_item_t *item,
    char                     src_drive,
    uint32_t                 slot,
    char                    *out_name,
    uint32_t                 out_name_cap,
    char                    *out_short,
    uint32_t                 out_short_cap) {
    if (!item || slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;

    /* Use the 16 KB shared scratch buffer (lock-protected) to read the WAV head + PCM.
     * 16 KB holds >40 ms of 48 kHz stereo 16-bit (or >80 ms mono) directly in one read,
     * and for higher rates (96 kHz 24-bit stereo, ~24 KB for 40 ms) we read via fw_fs_open
     * if needed, or read up to 16,320 B cleanly via z52_fs_read_file for typical shutter clicks. */
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return Z52_WAV_ERR_OPEN;
    }

    uint8_t *scratch = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    /* Reserve first 16,320 B (0x3FC0) for file read; stack holds 7,776 B? Too big for stack!
     * Split scratch: [0..8191] (8 KB) = WAV read chunk, [8192..15967] (7,776 B) = output .ZSM! */
    uint8_t *wav_buf = scratch;
    uint32_t wav_cap = 8192u;
    uint8_t *zsm_buf = scratch + 8192u;

    /* Build relative path "IMPORT\\SOUND\\<name>" (fallback to short_name if needed) */
    char rel[96];
    z52_ui_strlcpy(rel, "IMPORT\\SOUND\\", sizeof(rel));
    z52_ui_strlcat(rel, item->name, sizeof(rel));

    uint32_t rd_len = 0u;
    char used_drv = src_drive;
    int32_t rc = z52_fs_read_file(rel, wav_buf, wav_cap, &rd_len, &used_drv);
    if (rc != Z52_FS_OK && item->short_name[0] != '\0') {
        z52_ui_strlcpy(rel, "IMPORT\\SOUND\\", sizeof(rel));
        z52_ui_strlcat(rel, item->short_name, sizeof(rel));
        rc = z52_fs_read_file(rel, wav_buf, wav_cap, &rd_len, &used_drv);
    }
    if (rc == Z52_FS_ERR_TOO_LARGE) {
        /* Large WAV (> 8 KB): stream first 8 KB via direct fw_fs_open/read for header + data */
        char full[112];
        char drv = (src_drive == 'B') ? 'B' : 'A';
        full[0] = drv; full[1] = ':'; full[2] = '\\'; full[3] = '\0';
        z52_ui_strlcat(full, rel, sizeof(full));
        int32_t fd = fw_fs_open(full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
        if (fd >= 0) {
            uint32_t got = 0u;
            z52_fs_dcache_clean(wav_buf, wav_cap);
            int32_t rrc = fw_fs_read(fd, wav_buf, wav_cap, &got);
            z52_fs_dcache_inv(wav_buf, got);
            (void)fw_fs_close(fd);
            if (rrc == 0 && got >= 44u) {
                rd_len = got;
                used_drv = drv;
                rc = Z52_FS_OK;
            }
        }
    }
    if (rc != Z52_FS_OK || rd_len < 44u) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_OPEN;
    }

    /* Validate RIFF/WAVE header */
    if (rd_u32_le(wav_buf + 0u) != 0x46464952u || /* "RIFF" */
        rd_u32_le(wav_buf + 8u) != 0x45564157u) { /* "WAVE" */
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_FORMAT;
    }

    uint16_t audio_fmt = 0u, channels = 0u, bits = 0u;
    uint32_t sample_rate = 0u;
    uint32_t data_off = 0u, data_bytes = 0u;
    uint32_t pos = 12u;
    while (pos + 8u <= rd_len) {
        uint32_t cid = rd_u32_le(wav_buf + pos);
        uint32_t csz = rd_u32_le(wav_buf + pos + 4u);
        uint32_t cbody = pos + 8u;
        if (cid == 0x20746D66u && csz >= 16u && cbody + 16u <= rd_len) { /* "fmt " */
            audio_fmt   = rd_u16_le(wav_buf + cbody + 0u);
            channels    = rd_u16_le(wav_buf + cbody + 2u);
            sample_rate = rd_u32_le(wav_buf + cbody + 4u);
            bits        = rd_u16_le(wav_buf + cbody + 14u);
        } else if (cid == 0x61746164u) { /* "data" */
            data_off = cbody;
            data_bytes = csz;
            break;
        }
        uint32_t step = 8u + csz + (csz & 1u);
        if (step < 8u || pos + step <= pos) break;
        pos += step;
    }

    if (audio_fmt != 1u || (channels != 1u && channels != 2u) ||
        (bits != 8u && bits != 16u && bits != 24u) ||
        sample_rate < 8000u || sample_rate > 192000u ||
        data_off == 0u || data_off >= rd_len) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_FORMAT;
    }

    uint32_t avail_bytes = rd_len - data_off;
    if (data_bytes > avail_bytes) data_bytes = avail_bytes;
    uint32_t bps = (uint32_t)(bits / 8u);
    uint32_t frame_bytes = bps * (uint32_t)channels;
    uint32_t src_frames = data_bytes / frame_bytes;
    if (src_frames == 0u) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_FORMAT;
    }

    /* Resample into zsm_buf + 64 (48,000 Hz 16-bit stereo, 1,928 frames = 7,712 B) */
    uint8_t *dst_pcm = zsm_buf + Z52_ZSM_HDR_SIZE;
    const uint8_t *src_pcm = wav_buf + data_off;
    /* Q16.16 phase step = (sample_rate << 16) / 48000 */
    uint64_t step_q16 = (((uint64_t)sample_rate) << 16u) / 48000ULL;

    for (uint32_t i = 0u; i < Z52_ZSM_PCM_FRAMES; i++) {
        uint64_t pos_q16 = (uint64_t)i * step_q16;
        uint32_t idx = (uint32_t)(pos_q16 >> 16u);
        uint32_t frac = (uint32_t)(pos_q16 & 0xFFFFu);
        int32_t l = 0, r = 0;

        if (idx < src_frames) {
            const uint8_t *f0 = src_pcm + idx * frame_bytes;
            int32_t l0 = decode_sample(f0, bits);
            int32_t r0 = (channels == 2u) ? decode_sample(f0 + bps, bits) : l0;
            if (idx + 1u < src_frames) {
                const uint8_t *f1 = f0 + frame_bytes;
                int32_t l1 = decode_sample(f1, bits);
                int32_t r1 = (channels == 2u) ? decode_sample(f1 + bps, bits) : l1;
                l = l0 + (int32_t)(((int64_t)(l1 - l0) * (int64_t)frac) >> 16u);
                r = r0 + (int32_t)(((int64_t)(r1 - r0) * (int64_t)frac) >> 16u);
            } else {
                l = l0;
                r = r0;
            }
        }

        /* Gentle 64-frame tail fade-out to eliminate click/pop */
        if (i >= Z52_ZSM_PCM_FRAMES - 64u) {
            int32_t rem = (int32_t)(Z52_ZSM_PCM_FRAMES - 1u - i);
            l = (l * rem) / 64;
            r = (r * rem) / 64;
        }
        if (l < -32768) l = -32768;
        if (l > 32767)  l = 32767;
        if (r < -32768) r = -32768;
        if (r > 32767)  r = 32767;
        wr_i16_le(dst_pcm + i * 4u, (int16_t)l);
        wr_i16_le(dst_pcm + i * 4u + 2u, (int16_t)r);
    }

    /* Populate 64-byte .ZSM header */
    z52_zsm_header_t *hdr = (z52_zsm_header_t *)zsm_buf;
    for (uint32_t k = 0u; k < Z52_ZSM_HDR_SIZE; k++) zsm_buf[k] = 0u;
    hdr->magic        = Z52_ZSM_MAGIC;
    hdr->version      = Z52_ZSM_VERSION;
    hdr->flags        = 0u;
    hdr->pcm_bytes    = Z52_ZSM_PCM_BYTES;
    hdr->pcm_crc32    = wav_crc32(dst_pcm, Z52_ZSM_PCM_BYTES);
    hdr->src_rate     = sample_rate;
    hdr->src_channels = channels;
    hdr->src_bits     = bits;
    z52_ui_format_name(item->name, hdr->name, sizeof(hdr->name), Z52_UI_DISPLAY_NAME_MAX, 1);
    z52_ui_make_short_name(hdr->name, hdr->short_name, sizeof(hdr->short_name));

    if (out_name && out_name_cap > 0u) z52_ui_strlcpy(out_name, hdr->name, out_name_cap);
    if (out_short && out_short_cap > 0u) z52_ui_strlcpy(out_short, hdr->short_name, out_short_cap);

    /* Ensure SD:/Z52/LIB/SOUND exists and write Sxx.ZSM */
    char dst_path[48];
    z52_zsm_slot_path(slot, dst_path, sizeof(dst_path));
    (void)z52_fs_mkdir_p("Z52\\LIB\\SOUND", used_drv);
    int32_t wrc = z52_fs_replace_file(dst_path, zsm_buf, Z52_ZSM_FILE_SIZE, used_drv);

    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return (wrc == Z52_FS_OK) ? Z52_WAV_OK : Z52_WAV_ERR_WRITE;
}

int32_t z52_zsm_read_header(uint32_t slot, z52_zsm_header_t *out_hdr) {
    if (!out_hdr || slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;
    char path[48];
    z52_zsm_slot_path(slot, path, sizeof(path));

    uint8_t buf[Z52_ZSM_HDR_SIZE];
    uint32_t rd = 0u;
    /* z52_fs_read_file rejects files > max_len; read via scratch lock if full file is 7,776 B */
    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return Z52_WAV_ERR_OPEN;
    }
    uint8_t *scratch = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    int32_t rc = z52_fs_read_file(path, scratch, Z52_ZSM_FILE_SIZE, &rd, NULL);
    if (rc == Z52_FS_OK && rd == Z52_ZSM_FILE_SIZE) {
        for (uint32_t i = 0u; i < Z52_ZSM_HDR_SIZE; i++) buf[i] = scratch[i];
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);

    if (rc != Z52_FS_OK || rd != Z52_ZSM_FILE_SIZE) return Z52_WAV_ERR_OPEN;
    const z52_zsm_header_t *h = (const z52_zsm_header_t *)buf;
    if (h->magic != Z52_ZSM_MAGIC || h->version != Z52_ZSM_VERSION ||
        h->pcm_bytes != Z52_ZSM_PCM_BYTES) {
        return Z52_WAV_ERR_FORMAT;
    }
    *out_hdr = *h;
    out_hdr->name[Z52_ZSM_NAME_MAX - 1u] = '\0';
    out_hdr->short_name[Z52_ZSM_SHORT_MAX - 1u] = '\0';
    return Z52_WAV_OK;
}

int32_t z52_zsm_load_slot(uint32_t slot, uint8_t *dst_pcm, z52_zsm_header_t *out_hdr) {
    if (!dst_pcm || slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;
    char path[48];
    z52_zsm_slot_path(slot, path, sizeof(path));

    volatile uint32_t *lock = (volatile uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return Z52_WAV_ERR_OPEN;
    }
    uint8_t *scratch = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    uint32_t rd = 0u;
    int32_t rc = z52_fs_read_file(path, scratch, Z52_ZSM_FILE_SIZE, &rd, NULL);
    if (rc != Z52_FS_OK || rd != Z52_ZSM_FILE_SIZE) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_OPEN;
    }
    const z52_zsm_header_t *h = (const z52_zsm_header_t *)scratch;
    if (h->magic != Z52_ZSM_MAGIC || h->version != Z52_ZSM_VERSION ||
        h->pcm_bytes != Z52_ZSM_PCM_BYTES) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_FORMAT;
    }
    const uint8_t *pcm = scratch + Z52_ZSM_HDR_SIZE;
    if (wav_crc32(pcm, Z52_ZSM_PCM_BYTES) != h->pcm_crc32) {
        __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
        return Z52_WAV_ERR_CRC;
    }
    for (uint32_t i = 0u; i < Z52_ZSM_PCM_BYTES; i++) {
        dst_pcm[i] = pcm[i];
    }
    if (out_hdr) {
        *out_hdr = *h;
        out_hdr->name[Z52_ZSM_NAME_MAX - 1u] = '\0';
        out_hdr->short_name[Z52_ZSM_SHORT_MAX - 1u] = '\0';
    }
    __atomic_store_n(lock, 0u, __ATOMIC_RELEASE);
    return Z52_WAV_OK;
}

int32_t z52_zsm_delete_slot(uint32_t slot) {
    if (slot < 1u || slot > 16u) return Z52_WAV_ERR_ARG;
    char path[48];
    z52_zsm_slot_path(slot, path, sizeof(path));
    int32_t rc = z52_fs_unlink(path, 0);
    return (rc == Z52_FS_OK) ? Z52_WAV_OK : Z52_WAV_ERR_WRITE;
}
