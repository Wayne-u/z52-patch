#include "z52_menu.h"
#include "z52_log.h"
#include "z52_menu_stock_tables.h"

#ifndef Z52_MENU_STOCK_TABLES
#error "Missing z52_menu_stock_tables.h (generated at build time from stock eg2270_0120i0.bi)"
#endif

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;

struct z52_nav {
    void *window;
    u32   code;
    u32   next;
};

/* Stock Z5 II C1.20 UI / menu / font functions resolved by z52patch linker */
extern u64   original_4057dafc(void *window);                        /* stock_video_entry */
extern u64   original_4057de04(void *window);                        /* stock_video_refresh */
extern u64   original_40577910(void *window);                        /* stock_sub_entry */
extern void *original_40515c7c(void *window, u32 item, u32 widget);  /* stock_row_value */
extern void  original_403ff600(const char *text, u32 slot, u32 sty); /* stock_text_store */
extern void  original_40403228(void *widget, u32 slot);              /* stock_text_bind */
extern void *original_403a71ac(u32 id, void *list);                  /* stock_widget_find */
extern void  original_40402ff0(void *widget, u32 on);                /* stock_widget_show */
extern void  original_403fe3dc(void *row, u32 disabled);             /* stock_row_enable */
extern u32   original_403b89fc(void);                                /* stock_entry_guard */
extern void  original_403ba890(void *window, u32 item);              /* stock_set_cursor */
extern u64   original_403ba900(void *window, u32 item, u32 on);      /* stock_set_mark */
extern u32   original_403bc8f4(void);                                /* stock_parent_guard */
extern u64   original_40339478(void);                                /* stock_font_cache */
extern u32   original_40338f84(void);                                /* stock_language */
extern u32   original_403395d0(u32 language, u32 label);             /* stock_font_face */
extern u32   original_403396d4(u32 language, u32 label);             /* stock_font_size */
extern void  original_40339798(u32 language, u32 label, u8 *h, u8 *v); /* stock_font_align */

/* Forward declarations for exported callbacks referenced in read-only tables */
u64  z52_menu_video_entry(void *window);
u64  z52_menu_video_refresh(void *window);
u64  z52_menu_sub_entry(void *window);
void z52_menu_open_nraw(struct z52_nav *n);
void z52_menu_open_log(struct z52_nav *n);
u32  z52_menu_guard_log(void);
u32  z52_menu_guard_log_parent(void);
void z52_menu_pick_log(struct z52_nav *n);

#define FN(f) ((u64)(uintptr_t)(f))
#define ROW(a,b,c,d,e,f,g,h,i,j,k) {a,b,c,d,e,f,g,h,i,j,k},
#define INSERT_(label,value,item,a,b,c,d,e,f,g,h,i,j,k) {label,b,c,d,(e)|0x200u,value,item,h,i,j,k},
#define ROW_LG(...) INSERT_(Z52_SLOT_LG_LABEL, Z52_SLOT_LG_VALUE, Z52_MENU_ITEM_LOG, __VA_ARGS__)

/* 47-row Video Recording Menu table: stock rows 0..9, inserted Log type row, stock rows 10..45 */
const u32 z52_menu_rows[47][11] = {
    Z52_MENU_ROW_0(ROW)  Z52_MENU_ROW_1(ROW)  Z52_MENU_ROW_2(ROW)  Z52_MENU_ROW_3(ROW)  Z52_MENU_ROW_4(ROW)
    Z52_MENU_ROW_5(ROW)  Z52_MENU_ROW_6(ROW)  Z52_MENU_ROW_7(ROW)  Z52_MENU_ROW_8(ROW)  Z52_MENU_ROW_9(ROW)
    Z52_MENU_ROW_9(ROW_LG)
    Z52_MENU_ROW_10(ROW) Z52_MENU_ROW_11(ROW) Z52_MENU_ROW_12(ROW) Z52_MENU_ROW_13(ROW) Z52_MENU_ROW_14(ROW)
    Z52_MENU_ROW_15(ROW) Z52_MENU_ROW_16(ROW) Z52_MENU_ROW_17(ROW) Z52_MENU_ROW_18(ROW) Z52_MENU_ROW_19(ROW)
    Z52_MENU_ROW_20(ROW) Z52_MENU_ROW_21(ROW) Z52_MENU_ROW_22(ROW) Z52_MENU_ROW_23(ROW) Z52_MENU_ROW_24(ROW)
    Z52_MENU_ROW_25(ROW) Z52_MENU_ROW_26(ROW) Z52_MENU_ROW_27(ROW) Z52_MENU_ROW_28(ROW) Z52_MENU_ROW_29(ROW)
    Z52_MENU_ROW_30(ROW) Z52_MENU_ROW_31(ROW) Z52_MENU_ROW_32(ROW) Z52_MENU_ROW_33(ROW) Z52_MENU_ROW_34(ROW)
    Z52_MENU_ROW_35(ROW) Z52_MENU_ROW_36(ROW) Z52_MENU_ROW_37(ROW) Z52_MENU_ROW_38(ROW) Z52_MENU_ROW_39(ROW)
    Z52_MENU_ROW_40(ROW) Z52_MENU_ROW_41(ROW) Z52_MENU_ROW_42(ROW) Z52_MENU_ROW_43(ROW) Z52_MENU_ROW_44(ROW)
    Z52_MENU_ROW_45(ROW)
};
_Static_assert(sizeof(z52_menu_rows) == 47u * 44u, "47 rows of 44 bytes");

/* Parent transitions for row 9 (stock N-RAW) and row 10 (Log type) */
#define PARENT_TRANS(open,g0,gp,e,h,g,f) \
    {e, (f)==0x114u ? FN(open) : (h), (e)==0x2aeu ? 0x403bc8ecull : ((f)==0x114u ? ((g) ? (gp) : (g0)) : (g)), f},
#define T_NRAW(...) PARENT_TRANS(z52_menu_open_nraw, 0ull, 0x403bc8f4ull, __VA_ARGS__)
#define T_LG(...)   PARENT_TRANS(z52_menu_open_log, FN(z52_menu_guard_log), FN(z52_menu_guard_log_parent), __VA_ARGS__)

static const u64 z52_menu_trans_nraw[Z52_MENU_NRAW_ROWS][4] = { Z52_MENU_NRAW(T_NRAW) };
static const u64 z52_menu_trans_log[Z52_MENU_NRAW_ROWS][4]  = { Z52_MENU_NRAW(T_LG) };

/* 47-entry Video Recording Menu event-table pointer array */
const u64 z52_menu_events[47] = {
    Z52_MENU_EVENT_0,  Z52_MENU_EVENT_1,  Z52_MENU_EVENT_2,  Z52_MENU_EVENT_3,  Z52_MENU_EVENT_4,
    Z52_MENU_EVENT_5,  Z52_MENU_EVENT_6,  Z52_MENU_EVENT_7,  Z52_MENU_EVENT_8,  FN(z52_menu_trans_nraw),
    FN(z52_menu_trans_log),
    Z52_MENU_EVENT_10, Z52_MENU_EVENT_11, Z52_MENU_EVENT_12, Z52_MENU_EVENT_13, Z52_MENU_EVENT_14,
    Z52_MENU_EVENT_15, Z52_MENU_EVENT_16, Z52_MENU_EVENT_17, Z52_MENU_EVENT_18, Z52_MENU_EVENT_19,
    Z52_MENU_EVENT_20, Z52_MENU_EVENT_21, Z52_MENU_EVENT_22, Z52_MENU_EVENT_23, Z52_MENU_EVENT_24,
    Z52_MENU_EVENT_25, Z52_MENU_EVENT_26, Z52_MENU_EVENT_27, Z52_MENU_EVENT_28, Z52_MENU_EVENT_29,
    Z52_MENU_EVENT_30, Z52_MENU_EVENT_31, Z52_MENU_EVENT_32, Z52_MENU_EVENT_33, Z52_MENU_EVENT_34,
    Z52_MENU_EVENT_35, Z52_MENU_EVENT_36, Z52_MENU_EVENT_37, Z52_MENU_EVENT_38, Z52_MENU_EVENT_39,
    Z52_MENU_EVENT_40, Z52_MENU_EVENT_41, Z52_MENU_EVENT_42, Z52_MENU_EVENT_43, Z52_MENU_EVENT_44,
    Z52_MENU_EVENT_45,
};

/* Sub-page OK transition table: stock sub-page table with OK handler replaced by z52_menu_pick_log */
#define PICK_TRANS(pick,e,h,g,f) \
    {e, (h)==Z52_MENU_SUB_OK ? FN(pick) : (h), (e)==0x2aeu ? 0x403bc8ecull : (g), f},
#define P_LG(...) PICK_TRANS(z52_menu_pick_log, __VA_ARGS__)
static const u64 z52_menu_ok_log[Z52_MENU_SUB_ROWS][4] = { Z52_MENU_SUB_EVENTS(P_LG) };

/* Sub-page elements: stock elements with title element bound to text slot Z52_SLOT_LG_TITLE */
#define ELEMENT(a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q) \
    {(b)==1u ? Z52_SLOT_LG_TITLE : (a), (b)==1u ? 2u : (b), c,d,e,f,g,h,i,j,k,l,m,n,o,p,q},
static const u32 z52_menu_sub_elements[4][17] = { Z52_MENU_ELEMENTS(ELEMENT) };

/* Sub-page option rows: 3 options (N-Log, S-Log3, Log3G10) */
#define OPTION(slot,id,a,b,c,d,e,f,g,h,i,j,k) {slot,b,c,d,(e)|0x200u,f,id,h,i,j,k},
#define OPT(slot,id) Z52_MENU_SUB_ITEM(OPTION, slot, id)
static const u32 z52_menu_items_lg[3][11] = {
    OPT(Z52_SLOT_LG_0, Z52_MENU_ITEM_LG_0)
    OPT(Z52_SLOT_LG_1, Z52_MENU_ITEM_LG_1)
    OPT(Z52_SLOT_LG_2, Z52_MENU_ITEM_LG_2)
};
static const u64 z52_menu_events_lg[3] = {
    FN(z52_menu_ok_log),
    FN(z52_menu_ok_log),
    FN(z52_menu_ok_log),
};

static const u32 k_lg_item_ids[3] = {
    Z52_MENU_ITEM_LG_0,
    Z52_MENU_ITEM_LG_1,
    Z52_MENU_ITEM_LG_2,
};

static const char k_str_log_type[] = "Log type";
static const char k_str_nlog[]     = "N-Log";
static const char k_str_slog3[]    = "S-Log3";
static const char k_str_log3g10[]  = "Log3G10";

static const char *const k_lg_labels[3] = {
    k_str_nlog,
    k_str_slog3,
    k_str_log3g10,
};

static u32 current_log_mode(void) {
    z52_log_sync_from_persist();
    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC) {
        return Z52_LOG_MODE_NLOG;
    }
    u32 m = st->requested_mode;
    return (m <= Z52_LOG_MODE_LOG3G10) ? m : Z52_LOG_MODE_NLOG;
}

/* Match the native font face, size, and alignment of stock video menu labels */
__attribute__((noinline)) static void z52_menu_apply_font(u32 slot) {
    if (slot < Z52_SLOT_LG_LABEL || slot > Z52_SLOT_LG_2) {
        return;
    }
    u64 cache  = original_40339478();
    u64 record = Z52_MENU_FONT_RECORD_VA;
    if (cache != Z52_FONT_CACHE_VA || record < cache ||
        ((record - cache) & 15u) != 0u || ((record - cache) >> 4) > 0x7FFFFFFFull) {
        return;
    }
    u32 lang = original_40338f84();
    if (lang >= 32u) {
        return;
    }
    u32 face = original_403395d0(lang, Z52_MENU_REF_LABEL_ID);
    u32 size = original_403396d4(lang, Z52_MENU_REF_LABEL_ID);
    u8 horiz = 0, vert = 0;
    original_40339798(lang, Z52_MENU_REF_LABEL_ID, &horiz, &vert);
    if (face >= 24u || !size || size > 64u || !horiz || vert != 100u) {
        return;
    }
    volatile u64 *to = (volatile u64 *)(uintptr_t)record;
    const volatile u64 *from = (const volatile u64 *)(uintptr_t)(cache + 4u * 16u);
    u64 lo = from[0];
    u64 hi = from[1];
    lo = (lo & ~0xFFFFFFull) | (u64)face | ((u64)size << 8) | ((u64)horiz << 16);
    to[0] = lo;
    to[1] = hi;
    __asm__ volatile("dmb ishst" ::: "memory");
    *(volatile u32 *)(uintptr_t)(Z52_STYLE_WORDS_VA + (u64)slot * 24u + 16u) = (u32)((record - cache) >> 4);
}

static void set_menu_text(const char *text, u32 slot) {
    original_403ff600(text, slot, 4u);
    z52_menu_apply_font(slot);
}

static void refresh_row_texts(void) {
    u32 mode = current_log_mode();
    set_menu_text(k_str_log_type, Z52_SLOT_LG_LABEL);
    set_menu_text(k_lg_labels[mode], Z52_SLOT_LG_VALUE);
}

__attribute__((noinline)) static void set_sub_descriptor(u64 elements, u64 items, u64 events, u16 count) {
    *(volatile u64 *)(uintptr_t)Z52_SUB_ELEMENTS_VA = elements;
    *(volatile u64 *)(uintptr_t)Z52_SUB_ITEMS_VA    = items;
    *(volatile u64 *)(uintptr_t)Z52_SUB_EVENTS_VA   = events;
    *(volatile u16 *)(uintptr_t)Z52_SUB_COUNT_VA    = count;
    __asm__ volatile("dmb ishst" ::: "memory");
}

/* Video Recording Menu entry handler (replaces 0x4057DAFC at 0x0A028ECF78) */
u64 z52_menu_video_entry(void *window) {
    z52_menu_state()->video_entry_cnt++;
    refresh_row_texts();
    return original_4057dafc(window);
}

/* Video Recording Menu refresh handler (replaces 0x4057DE04 at 0x0A028ECF98) */
u64 z52_menu_video_refresh(void *window) {
    u64 ret = original_4057de04(window);
    z52_menu_state()->video_refresh_cnt++;
    refresh_row_texts();
    void *val_w = original_40515c7c(window, Z52_MENU_ITEM_LOG, Z52_MENU_VALUE_WIDGET);
    if (val_w) {
        original_40403228(val_w, Z52_SLOT_LG_VALUE);
    }
    void *row_w = original_403a71ac(Z52_MENU_ITEM_LOG, (u8 *)window + 0x18);
    if (row_w) {
        original_403fe3dc(row_w, 0u);
    }
    return ret;
}

/* Sub-page entry handler (replaces 0x40577910 at 0x0A028ED2C0) */
u64 z52_menu_sub_entry(void *window) {
    u64 cur_items = *(volatile const u64 *)(uintptr_t)Z52_SUB_ITEMS_VA;
    if (cur_items != (u64)(uintptr_t)z52_menu_items_lg) {
        return original_40577910(window);
    }
    z52_menu_state()->sub_entry_cnt++;
    original_403ff600(k_str_log_type, Z52_SLOT_LG_TITLE, 3u);
    void *title = original_403a71ac(Z52_MENU_TITLE_WIDGET, (u8 *)window + 0x18);
    if (title) {
        original_40403228(title, Z52_SLOT_LG_TITLE);
        original_40402ff0(title, 1u);
    }
    u32 id = k_lg_item_ids[current_log_mode()];
    if (original_403b89fc() != 1u) {
        original_403ba890(window, id);
    }
    return original_403ba900(window, id, 1u);
}

/* Stock row 9 open callback: restore stock sub-page descriptor */
void z52_menu_open_nraw(struct z52_nav *n) {
    (void)n;
    set_sub_descriptor(Z52_STOCK_SUB_ELEMENTS, Z52_STOCK_SUB_ITEMS, Z52_STOCK_SUB_EVENTS, 2u);
}

/* Log type row open callback: point sub-page descriptor at our 3-item Log type page */
void z52_menu_open_log(struct z52_nav *n) {
    (void)n;
    z52_menu_state()->open_log_cnt++;
    set_sub_descriptor(
        (u64)(uintptr_t)z52_menu_sub_elements,
        (u64)(uintptr_t)z52_menu_items_lg,
        (u64)(uintptr_t)z52_menu_events_lg,
        3u
    );
    set_menu_text(k_lg_labels[0], Z52_SLOT_LG_0);
    set_menu_text(k_lg_labels[1], Z52_SLOT_LG_1);
    set_menu_text(k_lg_labels[2], Z52_SLOT_LG_2);
}

u32 z52_menu_guard_log(void) {
    return 1u;
}

u32 z52_menu_guard_log_parent(void) {
    return original_403bc8f4();
}

/* OK handler on Log type sub-page: apply selected Log curve + gamut + View Assist */
void z52_menu_pick_log(struct z52_nav *n) {
    if (!n || !n->window) {
        return;
    }
    u64 w = (u64)(uintptr_t)n->window;
    if (*(volatile const u64 *)(uintptr_t)(w + 0x50u) != Z52_SUB_PAGE_VA ||
        *(volatile const u64 *)(uintptr_t)Z52_SUB_ITEMS_VA != (u64)(uintptr_t)z52_menu_items_lg ||
        *(volatile const u16 *)(uintptr_t)Z52_SUB_COUNT_VA != 3u) {
        return;
    }
    u32 row = (u32)*(volatile const u16 *)(uintptr_t)(w + 0x32u) +
              (u32)*(volatile const u16 *)(uintptr_t)(w + 0x58u);
    if (row >= 3u) {
        return;
    }
    if (z52_menu_items_lg[row][6] != k_lg_item_ids[row]) {
        return;
    }

    z52_menu_state()->pick_log_cnt++;
    z52_menu_state()->last_picked_row = row;

    volatile z52_log_state_t *st = z52_log_state();
    if (st->magic != Z52_LOG_MAGIC) {
        z52_log_tick();
    }
    st->requested_mode = row;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (row != Z52_LOG_MODE_NLOG) {
        z52_gate_arm_from_menu();
    }
    z52_log_persist_save(row);
    z52_log_tick();
    refresh_row_texts();
}
