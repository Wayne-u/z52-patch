/* Patch-only full file replacement. The resident log writer stays unchanged. */
#include "z52_fs.h"
#include "fw_api.h"

int32_t z52_fs_replace_file(const char *path, const void *src, uint32_t len, char drive) {
    if (!path || !src || !len) return Z52_FS_ERR_ARG;
    if (drive == 'Q') return Z52_FS_OK; /* QSD2 has no writable FAT. */
    if (drive != 'A' && drive != 'B') return Z52_FS_ERR_ARG;

    /* Match the reader's A-before-B order. An existing slot may live on
     * the other card. Never create a shadow copy on the source card. */
    char full[128];
    full[1] = ':';
    full[2] = '\\';
    uint32_t n = 3;
    while (*path && n + 1 < sizeof(full)) full[n++] = *path++;
    if (*path) return Z52_FS_ERR_ARG;
    full[n] = 0;
    uint32_t size;
    for (uint32_t i = 0; i < 2; ++i) {
        full[0] = i ? 'B' : 'A';
        if (z52_fs_exists(full) && z52_fs_stat_size(full, &size) == Z52_FS_OK) {
            drive = full[0];
            break;
        }
    }
    full[0] = drive;
    int32_t fd = fw_fs_open(full, FW_FS_O_REPLACE, FW_FS_ATTR_ARCHIVE);
    if (fd < 0) return Z52_FS_ERR_OPEN;
    z52_fs_dcache_clean(src, len);
    uint32_t written = 0;
    int32_t rc = fw_fs_write(fd, src, len, &written);
    if (fw_fs_close(fd) != 0 || rc || written != len ||
        z52_fs_stat_size(full, &size) != Z52_FS_OK || size != len) return Z52_FS_ERR_WRITE;

    fd = fw_fs_open(full, FW_FS_O_RDONLY, FW_FS_ATTR_NONE);
    if (fd < 0) return Z52_FS_ERR_READ;
    _Alignas(64) uint8_t block[512];
    for (uint32_t off = 0; off < len && !rc;) {
        uint32_t want = len - off, got = 0;
        if (want > sizeof(block)) want = sizeof(block);
        z52_fs_dcache_clean(block, want);
        if (fw_fs_read(fd, block, want, &got) || !got || got > want) {
            rc = Z52_FS_ERR_READ;
            break;
        }
        z52_fs_dcache_inv(block, got);
        for (uint32_t j = 0; j < got; ++j) {
            if (block[j] != ((const uint8_t *)src)[off+j]) rc = Z52_FS_ERR_WRITE;
        }
        off += got;
    }
    return fw_fs_close(fd) == 0 ? rc : Z52_FS_ERR_READ;
}
