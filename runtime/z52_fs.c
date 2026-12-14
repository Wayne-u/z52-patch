#include "z52_fs.h"

/* Disassembly-verified Z5 II C1.20 SD card & cache addresses (from #41). */
#define Z52_FW_FS_OPEN_VA         0x402E3E94ULL
#define Z52_FW_FS_CLOSE_VA        0x402E3EF4ULL
#define Z52_FW_FS_READ_VA         0x402E3F94ULL
#define Z52_FW_FS_WRITE_VA        0x402E4000ULL
#define Z52_FW_FS_STAT_VA         0x402E423CULL
#define Z52_FW_FS_MKDIR_VA        0x402E4338ULL
#define Z52_FW_FS_FILE_EXISTS_VA  0x402E45F4ULL
#define Z52_FW_DCACHE_CLEAN_VA    0x40D30B3CULL
#define Z52_FW_DCACHE_INV_VA      0x40D30BC4ULL
#define Z52_FW_SD_IS_MOUNTED_VA   0x40883C50ULL

#define Z52_FW_SD_MOUNT_OK_RC     0x04320080u
#define Z52_FS_READ_CHUNK         0x10000u  /* 64 KiB DMA read chunks */
#define Z52_FS_PATH_MAX           128u

typedef int32_t  (*fw_fs_open_fn)(const char *path, uint32_t flags, uint32_t attr);
typedef int32_t  (*fw_fs_close_fn)(int32_t fd);
typedef int32_t  (*fw_fs_read_fn)(int32_t fd, void *buf, uint32_t len, uint32_t *out_read);
typedef int32_t  (*fw_fs_write_fn)(int32_t fd, const void *buf, uint32_t len, uint32_t *out_written);
typedef int32_t  (*fw_fs_stat_fn)(const char *path, void *stat_buf);
typedef int32_t  (*fw_fs_mkdir_fn)(const char *path);
typedef int32_t  (*fw_fs_file_exists_fn)(const char *path);
typedef void     (*fw_dcache_fn)(const void *buf, uint32_t len);
typedef void     (*fw_dcache_inv_fn)(void *buf, uint32_t len);
typedef uint32_t (*fw_sd_is_mounted_fn)(uint32_t flag, uint8_t *out_mounted);

static int fs_streq_nocase(const char *a, const char *b) {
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

static int fs_build_path(char *out, uint32_t out_cap, char drive, const char *rel_path) {
    if (!out || !rel_path || out_cap < 5u) return 0;
    /* If caller already supplied a drive prefix like "A:\...", copy verbatim. */
    if (rel_path[0] != '\0' && rel_path[1] == ':') {
        uint32_t i = 0u;
        while (rel_path[i] != '\0') {
            if (i + 1u >= out_cap) return 0;
            out[i] = rel_path[i];
            i++;
        }
        out[i] = '\0';
        return 1;
    }
    while (*rel_path == '\\' || *rel_path == '/') {
        rel_path++;
    }
    out[0] = drive;
    out[1] = ':';
    out[2] = '\\';
    uint32_t pos = 3u;
    while (*rel_path != '\0') {
        if (pos + 1u >= out_cap) return 0;
        char c = *rel_path++;
        out[pos++] = (c == '/') ? '\\' : c;
    }
    out[pos] = '\0';
    return 1;
}

static int qemu_mailbox_matches(const char *rel_path, uint32_t *out_size, uintptr_t *out_src_va) {
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    if (mb->magic != Z52_QEMU_SD_MAGIC) {
        return 0;
    }
    /* Strip optional "A:\" / "B:\" prefix for matching */
    if (rel_path[0] != '\0' && rel_path[1] == ':') {
        rel_path += 2;
        if (*rel_path == '\\' || *rel_path == '/') rel_path++;
    }

    if ((mb->flags & Z52_QEMU_SD_FLAG_SKIP) != 0u && fs_streq_nocase(rel_path, "Z52\\WL.SKIP")) {
        if (out_size) *out_size = 0u;
        if (out_src_va) *out_src_va = 0u;
        return 1;
    }
    if ((mb->flags & Z52_QEMU_SD_FLAG_READY) == 0u) {
        return 0;
    }

    char expected[32];
    for (uint32_t i = 0u; i < 31u; i++) {
        expected[i] = mb->rel_path[i];
    }
    expected[31] = '\0';
    const char *target = (expected[0] != '\0') ? expected : "Z52\\WL.PATCH";
    if (!fs_streq_nocase(rel_path, target)) {
        return 0;
    }

    uint32_t sz = mb->payload_size;
    uint64_t src = mb->payload_va;
    if (src == 0ULL) {
        if (sz > Z52_QEMU_STAGING_INLINE_MAX) return 0;
        src = Z52_QEMU_STAGING_VA + sizeof(z52_qemu_sd_mailbox_t);
    }
    if (out_size) *out_size = sz;
    if (out_src_va) *out_src_va = (uintptr_t)src;
    return 1;
}

void z52_fs_dcache_clean(const void *buf, uint32_t len) {
    if (!buf || len == 0u) return;
    ((fw_dcache_fn)(uintptr_t)Z52_FW_DCACHE_CLEAN_VA)(buf, len);
}

void z52_fs_dcache_inv(void *buf, uint32_t len) {
    if (!buf || len == 0u) return;
    ((fw_dcache_inv_fn)(uintptr_t)Z52_FW_DCACHE_INV_VA)(buf, len);
}

int z52_fs_is_mounted(void) {
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    if (mb->magic == Z52_QEMU_SD_MAGIC &&
        (mb->flags & (Z52_QEMU_SD_FLAG_READY | Z52_QEMU_SD_FLAG_SKIP)) != 0u) {
        return 1;
    }
    uint8_t mounted = 0u;
    uint32_t rc = ((fw_sd_is_mounted_fn)(uintptr_t)Z52_FW_SD_IS_MOUNTED_VA)(0u, &mounted);
    return (rc == Z52_FW_SD_MOUNT_OK_RC && mounted != 0u) ? 1 : 0;
}

int z52_fs_exists(const char *rel_path) {
    if (!rel_path || rel_path[0] == '\0') return 0;
    if (qemu_mailbox_matches(rel_path, NULL, NULL)) {
        return 1;
    }
    static const char drives[2] = { 'A', 'B' };
    char full[Z52_FS_PATH_MAX];
    for (uint32_t i = 0u; i < 2u; i++) {
        if (!fs_build_path(full, sizeof(full), drives[i], rel_path)) continue;
        if (((fw_fs_file_exists_fn)(uintptr_t)Z52_FW_FS_FILE_EXISTS_VA)(full) >= 0) {
            return 1;
        }
    }
    return 0;
}

static int32_t fs_stat_one(const char *full_path, uint32_t *out_size) {
    uint8_t stat_buf[0x240];
    for (uint32_t i = 0u; i < sizeof(stat_buf); i++) {
        stat_buf[i] = 0u;
    }
    int32_t rc = ((fw_fs_stat_fn)(uintptr_t)Z52_FW_FS_STAT_VA)(full_path, stat_buf);
    if (rc != 0) {
        return Z52_FS_ERR_STAT;
    }
    /* Verified Z5 II stat layout: u64 file size at +0x218 (lo32) and +0x21C (hi32). */
    uint32_t lo = (uint32_t)stat_buf[0x218]
                | ((uint32_t)stat_buf[0x219] << 8)
                | ((uint32_t)stat_buf[0x21A] << 16)
                | ((uint32_t)stat_buf[0x21B] << 24);
    uint32_t hi = (uint32_t)stat_buf[0x21C]
                | ((uint32_t)stat_buf[0x21D] << 8)
                | ((uint32_t)stat_buf[0x21E] << 16)
                | ((uint32_t)stat_buf[0x21F] << 24);
    if (hi != 0u) {
        return Z52_FS_ERR_TOO_LARGE;
    }
    if (out_size) *out_size = lo;
    return Z52_FS_OK;
}

int32_t z52_fs_stat_size(const char *rel_path, uint32_t *out_size) {
    if (!rel_path || !out_size) return Z52_FS_ERR_ARG;
    uint32_t qsz = 0u;
    if (qemu_mailbox_matches(rel_path, &qsz, NULL)) {
        *out_size = qsz;
        return Z52_FS_OK;
    }
    static const char drives[2] = { 'A', 'B' };
    char full[Z52_FS_PATH_MAX];
    for (uint32_t i = 0u; i < 2u; i++) {
        if (!fs_build_path(full, sizeof(full), drives[i], rel_path)) continue;
        if (fs_stat_one(full, out_size) == Z52_FS_OK) {
            return Z52_FS_OK;
        }
    }
    return Z52_FS_ERR_STAT;
}

int32_t z52_fs_read_file(
    const char *rel_path,
    void       *dst,
    uint32_t    max_len,
    uint32_t   *out_len,
    char       *out_drive) {
    if (!rel_path || !dst || max_len == 0u || !out_len) {
        return Z52_FS_ERR_ARG;
    }
    *out_len = 0u;

    /* 1. QEMU SD-RAM-Staging Mailbox fast path */
    uint32_t qsz = 0u;
    uintptr_t qsrc = 0u;
    if (qemu_mailbox_matches(rel_path, &qsz, &qsrc)) {
        if (qsz > max_len) return Z52_FS_ERR_TOO_LARGE;
        const volatile uint8_t *s = (const volatile uint8_t *)qsrc;
        uint8_t *d = (uint8_t *)dst;
        for (uint32_t i = 0u; i < qsz; i++) {
            d[i] = s[i];
        }
        *out_len = qsz;
        if (out_drive) *out_drive = 'Q';
        volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
        mb->flags |= Z52_QEMU_SD_FLAG_CONSUMED;
        return Z52_FS_OK;
    }

    /* 2. Native SD Card Slots: try A:\ first, then B:\ */
    static const char drives[2] = { 'A', 'B' };
    char full[Z52_FS_PATH_MAX];
    for (uint32_t d_idx = 0u; d_idx < 2u; d_idx++) {
        if (!fs_build_path(full, sizeof(full), drives[d_idx], rel_path)) continue;
        uint32_t file_sz = 0u;
        int32_t st = fs_stat_one(full, &file_sz);
        if (st == Z52_FS_ERR_TOO_LARGE) return Z52_FS_ERR_TOO_LARGE;
        if (st != Z52_FS_OK) continue;
        if (file_sz > max_len) return Z52_FS_ERR_TOO_LARGE;

        int32_t fd = ((fw_fs_open_fn)(uintptr_t)Z52_FW_FS_OPEN_VA)(
            full, Z52_FS_OPEN_READ, Z52_FS_ATTR_NONE);
        if (fd < 0) continue;

        uint8_t *out = (uint8_t *)dst;
        uint32_t total = 0u;
        int32_t err = Z52_FS_OK;
        while (total < file_sz) {
            uint32_t want = file_sz - total;
            if (want > Z52_FS_READ_CHUNK) want = Z52_FS_READ_CHUNK;
            z52_fs_dcache_inv(out + total, want);
            uint32_t got = 0u;
            int32_t rrc = ((fw_fs_read_fn)(uintptr_t)Z52_FW_FS_READ_VA)(
                fd, out + total, want, &got);
            if (rrc != 0 || got == 0u) {
                err = Z52_FS_ERR_READ;
                break;
            }
            total += got;
        }
        (void)((fw_fs_close_fn)(uintptr_t)Z52_FW_FS_CLOSE_VA)(fd);
        if (err != Z52_FS_OK || total != file_sz) {
            return Z52_FS_ERR_READ;
        }
        *out_len = total;
        if (out_drive) *out_drive = drives[d_idx];
        return Z52_FS_OK;
    }

    return Z52_FS_ERR_OPEN;
}

int32_t z52_fs_write_file(
    const char *rel_path,
    const void *src,
    uint32_t    len,
    char        preferred_drive) {
    if (!rel_path || (!src && len > 0u)) return Z52_FS_ERR_ARG;
    if (preferred_drive == 'Q') {
        /* QEMU staging mode has no writable FAT card; succeed quietly. */
        return Z52_FS_OK;
    }

    char drives[2];
    uint32_t count = 2u;
    if (preferred_drive == 'A' || preferred_drive == 'B') {
        drives[0] = preferred_drive;
        count = 1u;
    } else {
        drives[0] = 'A';
        drives[1] = 'B';
    }

    char full[Z52_FS_PATH_MAX];
    for (uint32_t i = 0u; i < count; i++) {
        if (!fs_build_path(full, sizeof(full), drives[i], rel_path)) continue;
        int32_t fd = ((fw_fs_open_fn)(uintptr_t)Z52_FW_FS_OPEN_VA)(
            full, Z52_FS_OPEN_WRITE_CREAT, Z52_FS_ATTR_ARCHIVE);
        if (fd < 0) continue;

        if (len > 0u) {
            z52_fs_dcache_clean(src, len);
        }
        uint32_t written = 0u;
        int32_t wrc = (len > 0u)
            ? ((fw_fs_write_fn)(uintptr_t)Z52_FW_FS_WRITE_VA)(fd, src, len, &written)
            : 0;
        (void)((fw_fs_close_fn)(uintptr_t)Z52_FW_FS_CLOSE_VA)(fd);
        if (wrc == 0 && written == len) {
            return Z52_FS_OK;
        }
        return Z52_FS_ERR_WRITE;
    }
    return Z52_FS_ERR_OPEN;
}

int32_t z52_fs_mkdir(const char *rel_path, char drive) {
    if (!rel_path) return Z52_FS_ERR_ARG;
    if (drive == 'Q') return Z52_FS_OK;
    char full[Z52_FS_PATH_MAX];
    if (!fs_build_path(full, sizeof(full), (drive == 'B') ? 'B' : 'A', rel_path)) {
        return Z52_FS_ERR_ARG;
    }
    return ((fw_fs_mkdir_fn)(uintptr_t)Z52_FW_FS_MKDIR_VA)(full);
}
