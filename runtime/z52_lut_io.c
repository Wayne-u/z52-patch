#include "z52_lut_io.h"
#include "z52_ram.h"

_Static_assert(Z52_LUT_SCRATCH_LOCK_VA == Z52_STATE_RAM_VA + offsetof(z52_core_ram_t, lut_scratch_lock),
               "Z52_LUT_SCRATCH_LOCK_VA must match z52_core_ram_t.lut_scratch_lock");

/* Pure-RO module: zero writable .data/.bss sections. All mutable state lives in
 * the fixed 256 KB DRAM pool at Z52_LUT_POOL_VA (0x0A165A0000..0x0A165DFFFF). */

static inline uint16_t rd_le16(const uint8_t *p) {
    return (uint16_t)((uint32_t)p[0] | ((uint32_t)p[1] << 8));
}

static inline uint32_t rd_le32(const uint8_t *p) {
    return (uint32_t)p[0]
         | ((uint32_t)p[1] << 8)
         | ((uint32_t)p[2] << 16)
         | ((uint32_t)p[3] << 24);
}

static int lut_streq_nocase(const char *a, const char *b) {
    while (*a != '\0' && *b != '\0') {
        char ca = *a++;
        char cb = *b++;
        if (ca >= 'a' && ca <= 'z') ca = (char)(ca - ('a' - 'A'));
        if (cb >= 'a' && cb <= 'z') cb = (char)(cb - ('a' - 'A'));
        if (ca == '/') ca = '\\';
        if (cb == '/') cb = '\\';
        if (ca != cb) return 0;
    }
    return (*a == '\0' && *b == '\0') ? 1 : 0;
}

static const char *lut_strip_drive(const char *p) {
    if (p[0] != '\0' && p[1] == ':') {
        p += 2;
    }
    while (*p == '\\' || *p == '/') {
        p++;
    }
    return p;
}

static int lut_dram_range_ok(uint64_t va, uint32_t sz) {
    uint64_t end = va + (uint64_t)sz;
    if (end < va) return 0;
    if (va >= FW_DRAM_BASE && end <= FW_DRAM_LIMIT) return 1;
    if (va >= FW_IMG_DRAM_BASE && end <= FW_IMG_DRAM_LIMIT) return 1;
    return 0;
}

/* Direct QSD2 VFS lookup so even an unmodified resident loader supports QSD2 */
static int lut_qsd2_read(const char *rel_path, void *dst, uint32_t max_len, uint32_t *out_len) {
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs->magic != Z52_QEMU_VFS_MAGIC) {
        return Z52_LUT_ERR_NOT_FOUND;
    }
    uint32_t count = vfs->count;
    if (count == 0u || count > Z52_QEMU_VFS_MAX_FILES) {
        return Z52_LUT_ERR_NOT_FOUND;
    }
    const char *norm = lut_strip_drive(rel_path);
    for (uint32_t i = 0u; i < count; i++) {
        volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
        if ((e->flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u) {
            continue;
        }
        uint64_t va = e->payload_va;
        uint32_t sz = e->payload_size;
        if (va == 0ULL || !lut_dram_range_ok(va, sz)) {
            continue;
        }
        char epath[Z52_QEMU_VFS_PATH_MAX];
        for (uint32_t k = 0u; k < Z52_QEMU_VFS_PATH_MAX - 1u; k++) {
            epath[k] = e->rel_path[k];
        }
        epath[Z52_QEMU_VFS_PATH_MAX - 1u] = '\0';
        if (epath[0] == '\0') {
            continue;
        }
        if (lut_streq_nocase(norm, lut_strip_drive(epath))) {
            if (sz > max_len) {
                return Z52_LUT_ERR_BAD_HDR;
            }
            const volatile uint8_t *s = (const volatile uint8_t *)(uintptr_t)va;
            uint8_t *d = (uint8_t *)dst;
            for (uint32_t b = 0u; b < sz; b++) {
                d[b] = s[b];
            }
            *out_len = sz;
            return Z52_LUT_OK;
        }
    }
    return Z52_LUT_ERR_NOT_FOUND;
}

static int lut_storage_available(void) {
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    if (mb->magic == Z52_QEMU_SD_MAGIC &&
        (mb->flags & Z52_QEMU_SD_FLAG_READY) != 0u) {
        return 1;
    }
    uint8_t m0 = 0u;
    if (fw_sd_slot_is_mounted(0u, 0u, &m0) == FW_SD_STATUS_OK && m0 != 0u) {
        return 1;
    }
    uint8_t m1 = 0u;
    if (fw_sd_slot_is_mounted(1u, 0u, &m1) == FW_SD_STATUS_OK && m1 != 0u) {
        return 1;
    }
    return 0;
}

static uint32_t sanitize_ascii(const uint8_t *src, uint32_t src_len, char *dst, uint32_t max_chars) {
    uint32_t out = 0u;
    for (uint32_t i = 0u; i < src_len && out < max_chars; i++) {
        uint8_t c = src[i];
        if (c == 0u) {
            break;
        }
        if (c >= 0x20u && c <= 0x7Eu) {
            dst[out++] = (char)c;
        }
    }
    /* Trim trailing spaces */
    while (out > 0u && dst[out - 1u] == ' ') {
        out--;
    }
    dst[out] = '\0';
    return out;
}

uint32_t z52_lut_crc32(const uint8_t *buf, uint32_t len) {
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0u; i < len; i++) {
        crc ^= (uint32_t)buf[i];
        for (uint32_t b = 0u; b < 8u; b++) {
            uint32_t mask = -(crc & 1u);
            crc = (crc >> 1) ^ (0xEDB88320u & mask);
        }
    }
    return ~crc;
}

int32_t z52_lut_parse_zlut(
    const uint8_t  *raw,
    uint32_t        raw_len,
    const uint8_t **out_table,
    z52_lut_meta_t *out_meta) {
    if (!raw || !out_table || raw_len != Z52_ZLUT_V3_FILE_SIZE) {
        return Z52_LUT_ERR_BAD_HDR;
    }

    uint32_t magic    = rd_le32(raw + 0u);
    uint16_t version  = rd_le16(raw + 4u);
    uint16_t grid     = rd_le16(raw + 6u);
    uint16_t cs       = rd_le16(raw + 8u);
    uint16_t hdr_size = rd_le16(raw + 10u);
    uint32_t hdr_crc  = rd_le32(raw + 12u);

    if (magic != Z52_ZLUT_MAGIC || version != 3u || grid != Z52_ZLUT_GRID_SIZE ||
        cs != Z52_ZLUT_CS_YCBCR || hdr_size != Z52_ZLUT_V3_HDR_SIZE) {
        return Z52_LUT_ERR_BAD_HDR;
    }

    const uint8_t *payload = raw + Z52_ZLUT_V3_HDR_SIZE;
    uint32_t calc_crc = z52_lut_crc32(payload, Z52_ZLUT_TABLE_BYTES);
    if (calc_crc != hdr_crc) {
        return Z52_LUT_ERR_BAD_CRC;
    }

    const uint8_t *va = payload + Z52_ZLUT_TABLE_BYTES;
    uint32_t va_magic = rd_le32(va + 0u);
    uint32_t va_crc   = rd_le32(va + 4u);
    if (va_magic != Z52_ZLUT_VA_BUNDLE_MAGIC || va_crc != calc_crc) {
        return Z52_LUT_ERR_BAD_HDR;
    }
    /* Guard EXPEED 7 DISP 12-bit signed Q10 matrix range [-2048..+2047] for LCD & EVF */
    for (uint32_t m = 0u; m < 2u; m++) {
        const uint8_t *mp = va + (m == 0u ? 0x92u : 0xAAu);
        for (uint32_t k = 0u; k < 9u; k++) {
            int16_t q = (int16_t)rd_le16(mp + k * 2u);
            if (q < -2048 || q > 2047) {
                return Z52_LUT_ERR_BAD_HDR;
            }
        }
    }

    z52_lut_meta_t meta;
    uint8_t *mraw = (uint8_t *)&meta;
    for (uint32_t i = 0u; i < sizeof(meta); i++) {
        mraw[i] = 0u;
    }
    meta.version = 3u;
    meta.crc32   = calc_crc;
    meta.flags   = rd_le32(raw + 0x38u) | Z52_ZLUT_FLAG_VA_PREFIT;
    if (sanitize_ascii(raw + 0x10u, Z52_ZLUT_NAME_MAX, meta.name, Z52_ZLUT_NAME_MAX - 1u) > 0u) {
        meta.has_name = 1u;
    }
    (void)sanitize_ascii(raw + 0x30u, Z52_ZLUT_SHORT_MAX, meta.short_name, 6u);

    *out_table = payload;
    if (out_meta) {
        *out_meta = meta;
    }
    return Z52_LUT_OK;
}

int32_t z52_lut_parse_zlut_v4(
    const uint8_t  *raw,
    uint32_t        raw_len,
    const uint8_t **out_grades,
    z52_lut_meta_t *out_meta) {
    if (!raw || !out_grades || raw_len != Z52_ZLUT_V4_FILE_SIZE) {
        return Z52_LUT_ERR_BAD_HDR;
    }

    uint32_t magic       = rd_le32(raw + 0u);
    uint16_t version     = rd_le16(raw + 4u);
    uint16_t hdr_size    = rd_le16(raw + 6u);
    uint8_t  grade_count = raw[8u];
    uint32_t hdr_crc     = rd_le32(raw + 12u);
    uint32_t flags       = rd_le32(raw + 0x38u);

    if (magic != Z52_ZLUT_MAGIC || version != 4u || hdr_size != Z52_ZLUT_V4_HDR_SIZE ||
        grade_count != Z52_ZLUT_V4_GRADE_COUNT ||
        (flags & (Z52_ZLUT_FLAG_PHOTO | Z52_ZLUT_FLAG_MIPU_PREFIT)) !=
            (Z52_ZLUT_FLAG_PHOTO | Z52_ZLUT_FLAG_MIPU_PREFIT)) {
        return Z52_LUT_ERR_BAD_HDR;
    }

    const uint8_t *payload = raw + Z52_ZLUT_V4_HDR_SIZE;
    uint32_t calc_crc = z52_lut_crc32(payload, Z52_ZLUT_V4_PAYLOAD_SIZE);
    if (calc_crc != hdr_crc) {
        return Z52_LUT_ERR_BAD_CRC;
    }

    /* Bounds-check all 4 pre-fitted 800B z52_mipu_grade_t entries */
    for (uint32_t g = 0u; g < Z52_ZLUT_V4_GRADE_COUNT; g++) {
        const uint8_t *gp = payload + g * Z52_ZLUT_V4_GRADE_SIZE;
        uint32_t gflags = rd_le32(gp + 0x31Cu);
        if ((gflags & 1u) == 0u) {
            return Z52_LUT_ERR_BAD_HDR;
        }
        /* M1: 9 x int16_t at +0x000, [-4096..4096], exact row-sum = 1024 */
        for (uint32_t r = 0u; r < 3u; r++) {
            int32_t sum = 0;
            for (uint32_t c = 0u; c < 3u; c++) {
                int16_t q = (int16_t)rd_le16(gp + (r * 3u + c) * 2u);
                if (q < -4096 || q > 4096) {
                    return Z52_LUT_ERR_BAD_HDR;
                }
                sum += (int32_t)q;
            }
            if (sum != 1024) {
                return Z52_LUT_ERR_BAD_HDR;
            }
        }
        /* RGB65: 3 x 65 uint16_t at +0x014, [0..4095] */
        for (uint32_t k = 0u; k < 195u; k++) {
            uint16_t v = rd_le16(gp + 0x014u + k * 2u);
            if (v > 4095u) {
                return Z52_LUT_ERR_BAD_HDR;
            }
        }
        /* CPXS: 6 x 32 int16_t at +0x19C, rows 0..3 in [-1024..1024], rows 4..5 in [-512..512] */
        for (uint32_t k = 0u; k < 192u; k++) {
            int16_t v = (int16_t)rd_le16(gp + 0x19Cu + k * 2u);
            int32_t lim = (k < 128u) ? 1024 : 512;
            if ((int32_t)v < -lim || (int32_t)v > lim) {
                return Z52_LUT_ERR_BAD_HDR;
            }
        }
    }

    z52_lut_meta_t meta;
    uint8_t *mraw = (uint8_t *)&meta;
    for (uint32_t i = 0u; i < sizeof(meta); i++) {
        mraw[i] = 0u;
    }
    meta.version = 4u;
    meta.crc32   = calc_crc;
    meta.flags   = flags;
    if (sanitize_ascii(raw + 0x10u, Z52_ZLUT_NAME_MAX, meta.name, Z52_ZLUT_NAME_MAX - 1u) > 0u) {
        meta.has_name = 1u;
    }
    (void)sanitize_ascii(raw + 0x30u, Z52_ZLUT_SHORT_MAX, meta.short_name, 6u);

    *out_grades = payload;
    if (out_meta) {
        *out_meta = meta;
    }
    return Z52_LUT_OK;
}

static void build_slot_path(char *out, uint32_t kind, uint32_t slot, uint32_t variant) {
    /* Separated extensions to prevent Photo/Video LUT confusion:
     *   Photo (v4): Z52\LUTS\PHOTO\LUT0<k>.ZPLUT | .ZPL | ~1.ZPL | .ZPLU
     *   Video (v3): Z52\LUTS\VIDEO\LUT0<k>.ZLUT  | .ZLT | ~1.ZLU | .ZLU
     */
    const char *prefix = (kind == Z52_LUT_KIND_PHOTO)
        ? "Z52\\LUTS\\PHOTO\\LUT0"
        : "Z52\\LUTS\\VIDEO\\LUT0";
    static const char *const k_photo_suffix[4] = {
        ".ZPLUT",
        ".ZPL",
        "~1.ZPL",
        ".ZPLU",
    };
    static const char *const k_video_suffix[4] = {
        ".ZLUT",
        ".ZLT",
        "~1.ZLU",
        ".ZLU",
    };
    uint32_t p = 0u;
    while (prefix[p] != '\0') {
        out[p] = prefix[p];
        p++;
    }
    out[p++] = (char)('0' + slot);
    const char *suf = (kind == Z52_LUT_KIND_PHOTO)
        ? k_photo_suffix[variant & 3u]
        : k_video_suffix[variant & 3u];
    while (*suf != '\0') {
        out[p++] = *suf++;
    }
    out[p] = '\0';
}

int32_t z52_lut_load_slot(uint32_t kind, uint32_t slot, z52_lut_meta_t *out_meta) {
    uint8_t *dst = z52_lut_slot_ptr(kind, slot);
    if (!dst) {
        return Z52_LUT_ERR_ARG;
    }

    /* Atomic try-lock guarding shared 16 KB scratch buffer at Z52_LUT_SCRATCH_VA */
    uint32_t *lock_word = (uint32_t *)(uintptr_t)Z52_LUT_SCRATCH_LOCK_VA;
    if (__atomic_exchange_n(lock_word, 1u, __ATOMIC_ACQUIRE) != 0u) {
        return Z52_LUT_ERR_BUSY;
    }

    uint8_t *scratch = (uint8_t *)(uintptr_t)Z52_LUT_SCRATCH_VA;
    uint32_t got_len = 0u;
    uint8_t  src_code = Z52_LUT_SRC_NONE;
    int32_t  read_err = Z52_LUT_ERR_NOT_FOUND;

    char path_buf[40];

    /* 1. Probe QSD2 multi-file VFS directly first */
    for (uint32_t v = 0u; v < 4u; v++) {
        build_slot_path(path_buf, kind, slot, v);
        int32_t qrc = lut_qsd2_read(path_buf, scratch, Z52_LUT_SCRATCH_SIZE, &got_len);
        if (qrc == Z52_LUT_OK) {
            src_code = Z52_LUT_SRC_QEMU_VFS;
            read_err = Z52_LUT_OK;
            break;
        }
        if (qrc != Z52_LUT_ERR_NOT_FOUND) {
            read_err = qrc;
            break;
        }
    }

    /* 2. Fall back to QSD1 / SD Slot 1 (A:\) / SD Slot 2 (B:\) via z52_fs_read_file() */
    if (read_err == Z52_LUT_ERR_NOT_FOUND && lut_storage_available()) {
        for (uint32_t v = 0u; v < 4u; v++) {
            build_slot_path(path_buf, kind, slot, v);
            char drive = 0;
            int32_t frc = z52_fs_read_file(path_buf, scratch, Z52_LUT_SCRATCH_SIZE, &got_len, &drive);
            if (frc == Z52_FS_OK) {
                src_code = (drive == 'A') ? Z52_LUT_SRC_SD_A
                         : (drive == 'B') ? Z52_LUT_SRC_SD_B
                         : Z52_LUT_SRC_QEMU_VFS;
                read_err = Z52_LUT_OK;
                break;
            }
            if (frc == Z52_FS_ERR_TOO_LARGE) {
                read_err = Z52_LUT_ERR_BAD_HDR;
                break;
            }
            if (frc == Z52_FS_ERR_READ) {
                read_err = Z52_LUT_ERR_READ;
                break;
            }
        }
    }

    if (read_err != Z52_LUT_OK) {
        __atomic_store_n(lock_word, 0u, __ATOMIC_RELEASE);
        return read_err;
    }

    /* 3. Validate header + IEEE CRC32 in scratch BEFORE touching live slot memory */
    const uint8_t *payload_ptr = NULL;
    z52_lut_meta_t meta;
    int32_t prc = (kind == Z52_LUT_KIND_PHOTO)
        ? z52_lut_parse_zlut_v4(scratch, got_len, &payload_ptr, &meta)
        : z52_lut_parse_zlut(scratch, got_len, &payload_ptr, &meta);
    if (prc != Z52_LUT_OK) {
        __atomic_store_n(lock_word, 0u, __ATOMIC_RELEASE);
        return prc;
    }

    /* 4. Commit verified payload to fixed DRAM pool slot */
    if (kind == Z52_LUT_KIND_PHOTO) {
        /* Copy complete 3,264 B .ZPLUT v4 pack (64B header + 4x800B MIPU grades) */
        for (uint32_t i = 0u; i < Z52_ZLUT_V4_FILE_SIZE; i++) {
            dst[i] = scratch[i];
        }
    } else {
        /* Video v3: 14,739B 17^3 table + 448B host pre-fitted DISP VA bundle at +0x3C00 */
        for (uint32_t i = 0u; i < Z52_ZLUT_TABLE_BYTES; i++) {
            dst[i] = payload_ptr[i];
        }
        uint8_t *va_dst = dst + 0x3C00u;
        const uint8_t *va_src = payload_ptr + Z52_ZLUT_TABLE_BYTES;
        for (uint32_t i = 0u; i < Z52_ZLUT_VA_BUNDLE_SIZE; i++) {
            va_dst[i] = va_src[i];
        }
    }
    __asm__ volatile("dmb ishst" ::: "memory");
    __atomic_store_n(lock_word, 0u, __ATOMIC_RELEASE);

    meta.source = src_code;
    if (out_meta) {
        *out_meta = meta;
    }
    return Z52_LUT_OK;
}

void z52_lut_format_slot_label(
    uint32_t    slot,
    const char *raw_name,
    const char *raw_short,
    char        out_label[Z52_ZLUT_NAME_MAX],
    char        out_short[Z52_ZLUT_SHORT_MAX]) {
    if (out_label) {
        uint32_t p = 0u;
        out_label[p++] = (char)('0' + (slot % 10u));
        out_label[p++] = ':';
        out_label[p++] = ' ';
        if (raw_name && raw_name[0] != '\0') {
            for (uint32_t i = 0u; raw_name[i] != '\0' && p < Z52_ZLUT_NAME_MAX - 1u; i++) {
                char c = raw_name[i];
                if (c >= 0x20 && c <= 0x7E) {
                    out_label[p++] = c;
                }
            }
        } else {
            static const char k_slot[] = "Slot ";
            for (uint32_t i = 0u; k_slot[i] != '\0' && p < Z52_ZLUT_NAME_MAX - 1u; i++) {
                out_label[p++] = k_slot[i];
            }
            if (p < Z52_ZLUT_NAME_MAX - 1u) {
                out_label[p++] = (char)('0' + (slot % 10u));
            }
        }
        out_label[p] = '\0';
    }

    if (out_short) {
        uint32_t sp = 0u;
        if (raw_short && raw_short[0] != '\0') {
            for (uint32_t i = 0u; raw_short[i] != '\0' && sp < 6u; i++) {
                char c = raw_short[i];
                if (c >= 0x20 && c <= 0x7E) {
                    out_short[sp++] = c;
                }
            }
        } else if (raw_name && raw_name[0] != '\0') {
            for (uint32_t i = 0u; raw_name[i] != '\0' && sp < 6u; i++) {
                char c = raw_name[i];
                if (c > 0x20 && c <= 0x7E) {
                    out_short[sp++] = c;
                }
            }
        }
        if (sp == 0u) {
            out_short[0] = 'S';
            out_short[1] = (char)('0' + (slot % 10u));
            sp = 2u;
        }
        out_short[sp] = '\0';
    }
}
