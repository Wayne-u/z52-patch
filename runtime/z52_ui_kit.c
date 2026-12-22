#include "z52_ui_kit.h"

/* ---- 1. String & Name Optimization Helpers ---- */

uint32_t z52_ui_strlcpy(char *dst, const char *src, uint32_t cap) {
    if (!dst || cap == 0u) return 0u;
    if (!src) {
        dst[0] = '\0';
        return 0u;
    }
    uint32_t i = 0u;
    while (i + 1u < cap && src[i] != '\0') {
        dst[i] = src[i];
        i++;
    }
    dst[i] = '\0';
    return i;
}

uint32_t z52_ui_strlcat(char *dst, const char *src, uint32_t cap) {
    if (!dst || cap == 0u) return 0u;
    uint32_t len = 0u;
    while (len + 1u < cap && dst[len] != '\0') len++;
    if (!src) return len;
    uint32_t i = 0u;
    while (len + 1u < cap && src[i] != '\0') {
        dst[len++] = src[i++];
    }
    dst[len] = '\0';
    return len;
}

uint32_t z52_ui_fmt_u32(char *dst, uint32_t cap, uint32_t val, uint32_t min_digits) {
    if (!dst || cap == 0u) return 0u;
    char tmp[12];
    uint32_t n = 0u;
    do {
        tmp[n++] = (char)('0' + (val % 10u));
        val /= 10u;
    } while (val > 0u && n < sizeof(tmp));
    while (n < min_digits && n < sizeof(tmp)) {
        tmp[n++] = '0';
    }
    uint32_t out = 0u;
    while (n > 0u && out + 1u < cap) {
        dst[out++] = tmp[--n];
    }
    dst[out] = '\0';
    return out;
}

void z52_ui_format_name(const char *raw, char *out, uint32_t out_cap, uint32_t max_len, int strip_ext) {
    if (!out || out_cap == 0u) return;
    out[0] = '\0';
    if (!raw) return;

    char clean[64];
    uint32_t len = 0u;
    /* Skip leading whitespace / quotes */
    uint32_t s = 0u;
    while (raw[s] == ' ' || raw[s] == '\t' || raw[s] == '"' || raw[s] == '\'') s++;
    while (raw[s] != '\0' && len + 1u < sizeof(clean)) {
        unsigned char c = (unsigned char)raw[s++];
        if (c == '\r' || c == '\n') break;
        if (c == '"' || c == '\'') continue;
        if (c >= 0x20u && c <= 0x7Eu) {
            clean[len++] = (char)c;
        } else {
            clean[len++] = '_';
        }
    }
    /* Trim trailing whitespace */
    while (len > 0u && (clean[len - 1u] == ' ' || clean[len - 1u] == '\t')) {
        len--;
    }
    clean[len] = '\0';

    /* Optionally strip trailing file extension (last '.' within last 6 chars) */
    if (strip_ext && len > 1u) {
        int32_t dot = -1;
        for (int32_t i = (int32_t)len - 1; i > 0 && (int32_t)len - i <= 6; i--) {
            if (clean[i] == '.') {
                dot = i;
                break;
            }
        }
        if (dot > 0) {
            len = (uint32_t)dot;
            clean[len] = '\0';
        }
    }

    uint32_t limit = max_len;
    if (limit == 0u || limit >= out_cap) limit = out_cap - 1u;

    if (len <= limit) {
        z52_ui_strlcpy(out, clean, out_cap);
        return;
    }

    /* Middle-ellipsis truncation: keep informative prefix + "..." + suffix */
    if (limit <= 5u) {
        for (uint32_t i = 0u; i < limit; i++) out[i] = clean[i];
        out[limit] = '\0';
        return;
    }
    uint32_t tail = (limit - 3u) / 3u;
    if (tail < 4u && limit >= 12u) tail = 4u;
    if (tail + 3u >= limit) tail = 2u;
    uint32_t head = limit - 3u - tail;

    uint32_t p = 0u;
    for (uint32_t i = 0u; i < head; i++) out[p++] = clean[i];
    out[p++] = '.';
    out[p++] = '.';
    out[p++] = '.';
    for (uint32_t i = 0u; i < tail; i++) out[p++] = clean[len - tail + i];
    out[p] = '\0';
}

void z52_ui_make_short_name(const char *display_name, char *out, uint32_t out_cap) {
    if (!out || out_cap == 0u) return;
    out[0] = '\0';
    if (!display_name) return;
    uint32_t limit = Z52_UI_SHORT_NAME_MAX;
    if (limit >= out_cap) limit = out_cap - 1u;
    uint32_t o = 0u;
    for (uint32_t i = 0u; display_name[i] != '\0' && o < limit; i++) {
        char c = display_name[i];
        if (c == ' ' || c == '_' || c == '-') continue;
        if ((unsigned char)c >= 0x21u && (unsigned char)c <= 0x7Eu) {
            out[o++] = c;
        }
    }
    out[o] = '\0';
}

/* The formatter returns an empty string for unavailable slots. Freeze the
 * mapping until the next open so a rescan cannot redirect a pending pick. */
void z52_ui_pager_open(const z52_ui_pager_desc_t *desc) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    r->pager_owner = desc;
    r->count = r->cursor = 0u;
    uint32_t active = desc->get_active();
    for (uint32_t i = 0; i < desc->total_items && i < sizeof(r->slots); ++i) {
        desc->format_item(i, r->row_buf, sizeof(r->row_buf));
        if (!r->row_buf[0]) continue;
        if (i == active) r->cursor = r->count;
        r->slots[r->count++] = (uint8_t)i;
    }
}

void z52_ui_pager_pick(const z52_ui_pager_desc_t *desc, uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->pager_owner == desc && row < r->count)
        desc->on_select(r->slots[row]);
}

const char *z52_ui_pager_row_label(const z52_ui_pager_desc_t *desc, uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->pager_owner != desc || row >= r->count) return NULL;
    desc->format_item(r->slots[row], r->row_buf, sizeof(r->row_buf));
    return r->row_buf;
}

static uint32_t am_slot_count(const z52_asset_mgr_desc_t *desc) {
    if (!desc || desc->slot_max < desc->slot_min) return 0u;
    return (desc->slot_max - desc->slot_min) + 1u;
}

static uint32_t am_count_occupied(const z52_asset_mgr_desc_t *desc) {
    uint32_t occ = 0u;
    if (!desc || !desc->get_slot_info) return 0u;
    char tmp[32];
    for (uint32_t s = desc->slot_min; s <= desc->slot_max; s++) {
        if (desc->get_slot_info(s, tmp, sizeof(tmp))) occ++;
    }
    return occ;
}

static void am_rescan_files(const z52_asset_mgr_desc_t *desc) {
    z52_ui_shared_ram_t *ram = z52_ui_ram();
    ram->am_file_count = 0u;
    ram->am_drive = '\0';
    if (!desc || !desc->import_dir) return;
    uint32_t cnt = 0u;
    char drv = '\0';
    int32_t rc = z52_fs_list_dir(
        desc->import_dir, desc->ext_filter,
        ram->dir_items, Z52_UI_MAX_DIR_FILES, &cnt, &drv);
    if (rc == Z52_FS_OK) {
        ram->am_file_count = cnt;
        ram->am_drive = drv;
    }
}

static void am_home(z52_ui_shared_ram_t *r) {
    r->am_view = Z52_AM_VIEW_HOME;
    r->count = am_count_occupied(r->am_owner) ? 2u : 1u;
    r->cursor = r->home_row < r->count ? r->home_row : 0u;
    r->am_confirm_slot = 0;
}

void z52_asset_mgr_open(const z52_asset_mgr_desc_t *desc) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->am_owner != desc) {
        r->am_owner = desc;
        r->home_row = r->am_selected_file = 0;
    }
    r->option_row = 0;
    r->pager_owner = NULL;
    r->am_status[0] = 0;
    am_home(r);
}

static void am_files(z52_ui_shared_ram_t *r) {
    r->am_view = Z52_AM_VIEW_IMPORT_FILES;
    r->count = r->am_file_count;
    r->cursor = r->am_selected_file < r->count ? r->am_selected_file : 0u;
}

static void am_options(z52_ui_shared_ram_t *r) {
    r->am_view = Z52_AM_VIEW_IMPORT_OPTIONS;
    r->count = r->am_owner->option_count;
    r->cursor = r->option_row;
}

static void am_slots(z52_ui_shared_ram_t *r, uint32_t view) {
    const z52_asset_mgr_desc_t *d = r->am_owner;
    r->count = r->cursor = r->new_slot = 0;
    r->am_view = view;
    for (uint32_t s = d->slot_min; s <= d->slot_max && s <= 16; ++s) {
        if (d->get_slot_info(s, NULL, 0)) {
            r->slots[r->count++] = (uint8_t)s;
        } else if (!r->new_slot && view == Z52_AM_VIEW_IMPORT_SLOTS) {
            r->new_slot = s;
        }
    }
    if (r->new_slot) {
        for (uint32_t i = r->count; i; --i) r->slots[i] = r->slots[i-1];
        r->slots[0] = (uint8_t)r->new_slot;
        ++r->count;
    }
    if (!r->count) am_home(r);
}

void z52_asset_mgr_back(uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (row >= r->count) return;
    if (r->am_confirm_slot) {
        r->am_confirm_slot = 0;
        r->cursor = row;
    } else if (r->am_view == Z52_AM_VIEW_IMPORT_SLOTS) {
        if (r->am_owner->option_count) am_options(r);
        else am_files(r);
    } else if (r->am_view == Z52_AM_VIEW_IMPORT_OPTIONS) {
        am_files(r);
    } else {
        if (r->am_view == Z52_AM_VIEW_IMPORT_FILES) r->am_selected_file = row;
        am_home(r);
    }
}

void z52_asset_mgr_pick(const z52_asset_mgr_desc_t *d, uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->am_owner != d || row >= r->count) return;
    r->am_status[0] = 0;
    if (r->am_view == Z52_AM_VIEW_HOME) {
        r->home_row = r->cursor = row;
        if (row) {
            am_slots(r, Z52_AM_VIEW_DELETE_SLOTS);
        } else {
            am_rescan_files(d);
            if (r->am_file_count) am_files(r);
            else {
                z52_ui_strlcpy(r->am_status, "No files in ", sizeof(r->am_status));
                z52_ui_strlcat(r->am_status, d->import_dir, sizeof(r->am_status));
            }
        }
        return;
    }
    if (r->am_view == Z52_AM_VIEW_IMPORT_FILES) {
        if (r->am_selected_file != row) r->option_row = 0;
        r->am_selected_file = row;
        if (d->option_count) am_options(r);
        else am_slots(r, Z52_AM_VIEW_IMPORT_SLOTS);
        return;
    }
    if (r->am_view == Z52_AM_VIEW_IMPORT_OPTIONS) {
        r->option_row = row;
        am_slots(r, Z52_AM_VIEW_IMPORT_SLOTS);
        return;
    }
    uint32_t slot = r->slots[row];
    int deleting = r->am_view == Z52_AM_VIEW_DELETE_SLOTS;
    if (slot != r->new_slot && r->am_confirm_slot != slot) {
        r->am_confirm_slot = slot;
        r->cursor = row;
        return;
    }
    int32_t rc = deleting ? d->delete_slot(slot) :
        d->import_file(&r->dir_items[r->am_selected_file], r->am_drive, slot,
                       d->option_count ? d->options[r->option_row].value : 0u);
    char num[12];
    z52_ui_strlcpy(r->am_status, rc ? "Error " : deleting ? "Deleted S" : "Saved S", sizeof(r->am_status));
    if (rc < 0) z52_ui_strlcat(r->am_status, "-", sizeof(r->am_status));
    z52_ui_fmt_u32(num, sizeof(num), rc ? (rc < 0 ? 0u-(uint32_t)rc : (uint32_t)rc) : slot, 2);
    z52_ui_strlcat(r->am_status, num, sizeof(r->am_status));
    am_home(r);
}

/* Approximate the proportional Latin menu face. Budget in 1024-wide LCD
 * pixels, leaving the trailing native chevron and scrollbar clear. */
static uint32_t label_width(const char *s) {
    uint32_t width = 0;
    for (; *s; ++s) {
        char c = *s;
        if (c == 'i' || c == 'l' || c == 'I' || c == '.' || c == ' ' || c == '!')
            width += 14;
        else if (c == 'm' || c == 'W' || c == 'M' || c == 'w' || c == '@')
            width += 42;
        else if (c >= 'A' && c <= 'Z') width += 32;
        else width += 27;
    }
    return width;
}

static void file_label(const char *name, char *buf, uint32_t cap) {
    uint32_t limit = cap - 1;
    do {
        z52_ui_format_name(name, buf, cap, limit, 1);
        if (label_width(buf) <= 820u) break;
        uint32_t len = 0;
        while (buf[len]) ++len;
        limit = len - 1;
    } while (limit > 0);
}

const char *z52_asset_mgr_context(void) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->am_view == Z52_AM_VIEW_DELETE_SLOTS) return "Select slot to delete";
    if (r->am_view == Z52_AM_VIEW_IMPORT_OPTIONS || r->am_view == Z52_AM_VIEW_IMPORT_SLOTS) {
        file_label(r->dir_items[r->am_selected_file].name, r->row_buf, sizeof(r->row_buf));
        return r->row_buf;
    }
    z52_ui_strlcpy(r->row_buf, "SD:/", sizeof(r->row_buf));
    z52_ui_strlcat(r->row_buf, r->am_owner->import_dir, sizeof(r->row_buf));
    for (char *p = r->row_buf; *p; ++p) if (*p == '\\') *p = '/';
    return r->row_buf;
}

const char *z52_asset_mgr_row_label(const z52_asset_mgr_desc_t *d, uint32_t row) {
    z52_ui_shared_ram_t *r = z52_ui_ram();
    if (r->am_owner != d || row >= r->count) return NULL;
    if (r->am_view == Z52_AM_VIEW_HOME) return row ? "Delete" : "Import from SD";
    if (r->am_view == Z52_AM_VIEW_IMPORT_OPTIONS) return d->options[row].label;
    char *buf = r->row_buf;
    uint32_t cap = sizeof(r->row_buf);
    if (r->am_view == Z52_AM_VIEW_IMPORT_FILES) {
        file_label(r->dir_items[row].name, buf, cap);
        return buf[0] ? buf : "(Unnamed)";
    }
    uint32_t slot = r->slots[row];
    int confirm = slot == r->am_confirm_slot;
    char name[32] = {0};
    uint32_t prefix = z52_ui_strlcpy(buf, confirm ? (r->am_view == Z52_AM_VIEW_DELETE_SLOTS ?
        "Confirm delete S" : "Confirm replace S") : "S", cap);
    z52_ui_fmt_u32(buf + prefix, cap - prefix, slot, 2);
    if (confirm) z52_ui_strlcat(buf, "?", cap);
    else if (slot == r->new_slot) z52_ui_strlcat(buf, "    + New", cap);
    else {
        d->get_slot_info(slot, name, sizeof(name));
        z52_ui_strlcat(buf, "    ", cap);
        z52_ui_strlcat(buf, name, cap);
    }
    return buf;
}

const char *z52_asset_mgr_short_label(const z52_asset_mgr_desc_t *desc) {
    z52_ui_shared_ram_t *ram = z52_ui_ram();
    char num[8];
    z52_ui_fmt_u32(num, sizeof(num), am_count_occupied(desc), 1u);
    z52_ui_strlcpy(ram->am_short, num, sizeof(ram->am_short));
    z52_ui_strlcat(ram->am_short, "/", sizeof(ram->am_short));
    z52_ui_fmt_u32(num, sizeof(num), am_slot_count(desc), 1u);
    z52_ui_strlcat(ram->am_short, num, sizeof(ram->am_short));
    return ram->am_short;
}

void z52_ui_ensure_asset_dirs(uint32_t bit, const char *import_dir, const char *lib_dir) {
    z52_ui_shared_ram_t *ram = z52_ui_ram();
    if ((ram->dirs_init_mask & bit) != 0u) return;
    if (z52_fs_is_recording_active() || !z52_fs_is_mounted()) return;
    int32_t r1 = import_dir ? z52_fs_mkdir_p(import_dir, 0) : Z52_FS_OK;
    int32_t r2 = lib_dir    ? z52_fs_mkdir_p(lib_dir, 0)    : Z52_FS_OK;
    if (r1 == Z52_FS_OK && r2 == Z52_FS_OK) {
        ram->dirs_init_mask |= bit;
    }
}
