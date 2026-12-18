#include "z52_fs.h"
#include "fw_api.h"

#define Z52_FS_READ_CHUNK         0x10000u  /* 64 KiB DMA read chunks */
#define Z52_FS_PATH_MAX           128u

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

static const char *fs_strip_drive_prefix(const char *rel_path) {
    if (rel_path[0] != '\0' && rel_path[1] == ':') {
        rel_path += 2;
    }
    while (*rel_path == '\\' || *rel_path == '/') {
        rel_path++;
    }
    return rel_path;
}

static int fs_dram_range_ok(uint64_t va, uint32_t size) {
    uint64_t end = va + (uint64_t)size;
    if (end < va) {
        return 0;
    }
    if (va >= FW_DRAM_BASE && end <= FW_DRAM_LIMIT) {
        return 1;
    }
    if (va >= FW_IMG_DRAM_BASE && end <= FW_IMG_DRAM_LIMIT) {
        return 1;
    }
    return 0;
}

static int fs_build_path(char *out, uint32_t out_cap, char drive, const char *rel_path) {
    if (!out || !rel_path || out_cap < 5u) return 0;
    /* If caller already supplied a drive prefix like "A:\...", copy verbatim. */
    if (rel_path[0] != '\0' && rel_path[1] == ':') {
        uint32_t i = 0u;
        while (rel_path[i] != '\0') {
            if (i + 1u >= out_cap) return 0;
            char c = rel_path[i];
            out[i] = (c == '/') ? '\\' : c;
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

static int qemu_vfs_matches(const char *rel_path, uint32_t *out_size, uintptr_t *out_src_va) {
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs->magic != Z52_QEMU_VFS_MAGIC) {
        return 0;
    }
    uint32_t count = vfs->count;
    if (count == 0u || count > Z52_QEMU_VFS_MAX_FILES) {
        return 0;
    }
    const char *norm = fs_strip_drive_prefix(rel_path);
    for (uint32_t i = 0u; i < count; i++) {
        volatile const z52_qemu_vfs_entry_t *e = &vfs->entries[i];
        if ((e->flags & Z52_QEMU_VFS_FLAG_DISABLED) != 0u) {
            continue;
        }
        uint64_t va = e->payload_va;
        uint32_t sz = e->payload_size;
        if (va == 0ULL || !fs_dram_range_ok(va, sz)) {
            continue;
        }
        char entry_path[Z52_QEMU_VFS_PATH_MAX];
        for (uint32_t k = 0u; k < Z52_QEMU_VFS_PATH_MAX - 1u; k++) {
            entry_path[k] = e->rel_path[k];
        }
        entry_path[Z52_QEMU_VFS_PATH_MAX - 1u] = '\0';
        if (entry_path[0] == '\0') {
            continue;
        }
        if (fs_streq_nocase(norm, fs_strip_drive_prefix(entry_path))) {
            if (out_size) *out_size = sz;
            if (out_src_va) *out_src_va = (uintptr_t)va;
            return 1;
        }
    }
    return 0;
}

static int qemu_mailbox_matches(const char *rel_path, uint32_t *out_size, uintptr_t *out_src_va) {
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    if (mb->magic != Z52_QEMU_SD_MAGIC) {
        return 0;
    }
    rel_path = fs_strip_drive_prefix(rel_path);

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
    const char *target = (expected[0] != '\0') ? fs_strip_drive_prefix(expected) : "Z52\\WL.PATCH";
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
    fw_dcache_clean(buf, len);
}

void z52_fs_dcache_inv(void *buf, uint32_t len) {
    if (!buf || len == 0u) return;
    fw_dcache_inv(buf, len);
}

static int fs_slot_is_ready(uint32_t slot) {
    if (slot > 1u) {
        return 0;
    }
    /* Non-blocking check of stock boot card-init-complete flag (0x40878E60 / 0x4087D914)
     * before querying mount state, so we never poke a slot mid-initialization. */
    if (*(const volatile uint8_t *)(uintptr_t)(FW_SD_SLOT_INIT_DONE_VA + (uint64_t)slot) == 0u) {
        return 0;
    }
    uint8_t mounted = 0u;
    if (fw_sd_slot_is_mounted(slot, 0u, &mounted) == FW_SD_STATUS_OK && mounted != 0u) {
        return 1;
    }
    return 0;
}

int z52_fs_is_mounted(void) {
    volatile z52_qemu_vfs_t *vfs = z52_qemu_vfs();
    if (vfs->magic == Z52_QEMU_VFS_MAGIC &&
        vfs->count > 0u && vfs->count <= Z52_QEMU_VFS_MAX_FILES) {
        return 1;
    }
    volatile z52_qemu_sd_mailbox_t *mb = z52_qemu_sd_mailbox();
    if (mb->magic == Z52_QEMU_SD_MAGIC &&
        (mb->flags & (Z52_QEMU_SD_FLAG_READY | Z52_QEMU_SD_FLAG_SKIP)) != 0u) {
        return 1;
    }
    /* Check both Slot 1 (0) and Slot 2 (1) non-blockingly once boot init has completed */
    return (fs_slot_is_ready(0u) || fs_slot_is_ready(1u)) ? 1 : 0;
}

int z52_fs_exists(const char *rel_path) {
    if (!rel_path || rel_path[0] == '\0') return 0;
    if (qemu_vfs_matches(rel_path, NULL, NULL)) {
        return 1;
    }
    if (qemu_mailbox_matches(rel_path, NULL, NULL)) {
        return 1;
    }
    char full[Z52_FS_PATH_MAX];
    int has_prefix = (rel_path[0] != '\0' && rel_path[1] == ':');
    for (uint32_t i = 0u; i < 2u; i++) {
        if (has_prefix) {
            uint32_t slot = (rel_path[0] == 'B' || rel_path[0] == 'b') ? 1u : 0u;
            if (!fs_slot_is_ready(slot)) return 0;
            if (!fs_build_path(full, sizeof(full), (slot == 0u) ? 'A' : 'B', rel_path)) return 0;
            return (fw_fs_file_exists(full) >= 0) ? 1 : 0;
        }
        if (!fs_slot_is_ready(i)) continue;
        if (!fs_build_path(full, sizeof(full), (i == 0u) ? 'A' : 'B', rel_path)) continue;
        if (fw_fs_file_exists(full) >= 0) {
            return 1;
        }
    }
    return 0;
}

static int32_t fs_stat_one(const char *full_path, uint32_t *out_size) {
    uint8_t stat_buf[FW_FS_STAT_BUF_SIZE];
    for (uint32_t i = 0u; i < sizeof(stat_buf); i++) {
        stat_buf[i] = 0u;
    }
    int32_t rc = fw_fs_stat(full_path, stat_buf);
    if (rc != 0) {
        return Z52_FS_ERR_STAT;
    }
    /* Verified Z5 II stat layout: u64 file size at +0x218 (lo32) and +0x21C (hi32). */
    uint32_t lo = (uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 0u]
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 1u] << 8)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 2u] << 16)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_LO_OFF + 3u] << 24);
    uint32_t hi = (uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 0u]
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 1u] << 8)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 2u] << 16)
                | ((uint32_t)stat_buf[FW_FS_STAT_SIZE_HI_OFF + 3u] << 24);
    if (hi != 0u) {
        return Z52_FS_ERR_TOO_LARGE;
    }
    if (out_size) *out_size = lo;
    return Z52_FS_OK;
}

int32_t z52_fs_stat_size(const char *rel_path, uint32_t *out_size) {
    if (!rel_path || !out_size) return Z52_FS_ERR_ARG;
    uint32_t qsz = 0u;
    if (qemu_vfs_matches(rel_path, &qsz, NULL)) {
        *out_size = qsz;
        return Z52_FS_OK;
    }
    if (qemu_mailbox_matches(rel_path, &qsz, NULL)) {
        *out_size = qsz;
        return Z52_FS_OK;
    }
    char full[Z52_FS_PATH_MAX];
    for (uint32_t i = 0u; i < 2u; i++) {
        if (!fs_slot_is_ready(i)) continue;
        if (!fs_build_path(full, sizeof(full), (i == 0u) ? 'A' : 'B', rel_path)) continue;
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

    /* 1. QEMU Multi-File VFS ("QSD2") fast path */
    uint32_t qsz = 0u;
    uintptr_t qsrc = 0u;
    if (qemu_vfs_matches(rel_path, &qsz, &qsrc)) {
        if (qsz > max_len) return Z52_FS_ERR_TOO_LARGE;
        const volatile uint8_t *s = (const volatile uint8_t *)qsrc;
        uint8_t *d = (uint8_t *)dst;
        for (uint32_t i = 0u; i < qsz; i++) {
            d[i] = s[i];
        }
        *out_len = qsz;
        if (out_drive) *out_drive = 'Q';
        return Z52_FS_OK;
    }

    /* 2. QEMU Single-File SD-RAM-Staging Mailbox ("QSD1") fast path */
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

    /* 3. Native SD Card Slots: try mounted & init-complete A:\ first, then B:\ */
    char full[Z52_FS_PATH_MAX];
    for (uint32_t d_idx = 0u; d_idx < 2u; d_idx++) {
        char drv = (d_idx == 0u) ? 'A' : 'B';
        if (!fs_slot_is_ready(d_idx)) continue;
        if (!fs_build_path(full, sizeof(full), drv, rel_path)) continue;
        uint32_t file_sz = 0u;
        int32_t st = fs_stat_one(full, &file_sz);
        if (st == Z52_FS_ERR_TOO_LARGE) return Z52_FS_ERR_TOO_LARGE;
        if (st != Z52_FS_OK) continue;
        if (file_sz > max_len) return Z52_FS_ERR_TOO_LARGE;

        int32_t fd = fw_fs_open(full, FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
        if (fd < 0) continue;

        uint8_t *out = (uint8_t *)dst;
        uint32_t total = 0u;
        int32_t err = Z52_FS_OK;
        while (total < file_sz) {
            uint32_t want = file_sz - total;
            if (want > Z52_FS_READ_CHUNK) want = Z52_FS_READ_CHUNK;
            /* Clean dirty lines before DMA RX, then invalidate after fw_fs_read completes */
            z52_fs_dcache_clean(out + total, want);
            uint32_t got = 0u;
            int32_t rrc = fw_fs_read(fd, out + total, want, &got);
            if (rrc != 0 || got == 0u) {
                err = Z52_FS_ERR_READ;
                break;
            }
            z52_fs_dcache_inv(out + total, got);
            total += got;
        }
        (void)fw_fs_close(fd);
        if (err != Z52_FS_OK || total != file_sz) {
            return Z52_FS_ERR_READ;
        }
        *out_len = total;
        if (out_drive) *out_drive = drv;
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
        uint32_t slot = (drives[i] == 'B') ? 1u : 0u;
        if (!fs_slot_is_ready(slot)) continue;
        if (!fs_build_path(full, sizeof(full), drives[i], rel_path)) continue;
        int32_t fd = fw_fs_open(full, FW_FS_O_CREAT_WRONLY, FW_FS_ATTR_ARCHIVE);
        if (fd < 0) continue;

        if (len > 0u) {
            z52_fs_dcache_clean(src, len);
        }
        uint32_t written = 0u;
        int32_t wrc = (len > 0u) ? fw_fs_write(fd, src, len, &written) : 0;
        (void)fw_fs_close(fd);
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
    return fw_fs_mkdir(full);
}
