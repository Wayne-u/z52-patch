#ifndef Z52_LOADER_API_H
#define Z52_LOADER_API_H

#include <stddef.h>
#include <stdint.h>
#include "z52_osd.h"

/*
 * Nikon Z5 II (C1.20) Flash-Once Loader <-> SD:/Z52/WL.PATCH Binary ABI (v1).
 *
 * Dual-View W^X Memory Map (verified on live Z5 II C1.20 TTBR0_EL1=0x0A04E20000):
 *   - Resident Loader (flash): 0x408D4000..0x408FFFFF (176 KB ROX)
 *   - WL.PATCH .text+.rodata : VA_EXEC = 0x40900000..0x40B7FFFF (2.5 MB ROX)
 *                              VA_RW   = 0x0A16300000..0x0A1657FFFF (RW- alias)
 *   - WL.PATCH .data+.bss    : VA_DATA = 0x0A16580000..0x0A165DFFFF (384 KB RW-)
 *   - QEMU SD Staging Mailbox: 0x0A165E0000..0x0A165EFFFF (64 KB RW-)
 *   - Core State RAM         : 0x0A165F0000..0x0A165FFFFF (64 KB RW-)
 */

#define Z52_WL_MAGIC              0x32354C57u  /* "WL52" */
#define Z52_LOADER_ABI_VERSION    1u

#define Z52_WL_LOAD_VA            0x40900000u
#define Z52_WL_CODE_MAX           0x00280000u  /* 2.5 MB */
#define Z52_WL_FILE_MAX           Z52_WL_CODE_MAX /* Max total WL.PATCH file bytes (64 + code + data) */
#define Z52_WL_DATA_VA            0x0A16580000ULL
#define Z52_WL_DATA_MAX           0x00060000u  /* 384 KB loader ABI upper limit */
#define Z52_WL_DATA_SAFE_LIMIT    0x00020000u  /* 128 KB safe build limit (leaves 0x0A165A0000..0x0A165DFFFF for 256 KB LUT pool) */
#define Z52_WL_VA_TO_RW_OFFSET    0x09D5A00000ULL

#define Z52_WL_FLAG_AUTO_ARM      (1u << 0)

/* Fixed resident trampoline hook slot capacity & active slot IDs (must match loader_manifest.json) */
#define Z52_LOADER_MAX_SLOTS      64u  /* Reserved slot capacity in z52_loader_ram_t */

#define Z52_HOOK_JPEG_KICK_0      0u   /* 0x40C9C89C -> 0x40C0D800 [bl] */
#define Z52_HOOK_JPEG_KICK_1      1u   /* 0x40C9C8E4 -> 0x40C0D800 [bl] */
#define Z52_HOOK_NRAW_RATE_0      2u   /* 0x40D20214 -> 0x40D2167C [bl] */
#define Z52_HOOK_NRAW_RATE_1      3u   /* 0x40D215E0 -> 0x40D2167C [bl] */
#define Z52_HOOK_NRAW_RATE_2      4u   /* 0x40D2444C -> 0x40D2167C [bl] */
#define Z52_HOOK_LV_WINDOW_0      5u
#define Z52_HOOK_OG_ACTIVE_0      6u   /* 0x41034D24 -> 0x4103E994 [bl] */
#define Z52_HOOK_OG_ACTIVE_1      7u   /* 0x41034D4C -> 0x4103E994 [bl] */
#define Z52_HOOK_OG_CODED_0       8u   /* 0x410354FC -> 0x4103E934 [bl] */
#define Z52_HOOK_OG_CODED_1       9u   /* 0x41035700 -> 0x4103E934 [bl] */
#define Z52_HOOK_OG_ACTIVE_2      10u  /* 0x4103ECDC -> 0x4103E994 [bl] */
#define Z52_HOOK_OG_REDUCED_0     11u  /* 0x41034888 -> 0x4103E8C0 [bl] */
#define Z52_HOOK_OG_REDUCED_1     12u  /* 0x41034AB4 -> 0x4103E8C0 [bl] */
#define Z52_HOOK_OG_REDUCED_2     13u  /* 0x41035488 -> 0x4103E8C0 [bl] */
#define Z52_HOOK_OG_REDUCED_3     14u  /* 0x410356F0 -> 0x4103E8C0 [bl] */
#define Z52_HOOK_OG_REDUCED_4     15u  /* 0x410368B4 -> 0x4103E8C0 [bl] */
#define Z52_HOOK_OG_PLAN_0        16u  /* 0x4103B3BC -> 0x4103D000 [bl] */
#define Z52_HOOK_LV_DISP_SUBMIT   17u  /* 0x402D5C28 -> 0x402D9094 [bl] */
#define Z52_HOOK_OG_PLAN_1        18u  /* 0x4103AEB4 -> 0x4103D000 [b_call] */
#define Z52_HOOK_OG_PLAN_TYPE_MOV 19u  /* 0x4103BB48 -> 0x4103E540 [b_call] */
#define Z52_HOOK_OG_DIMS_0        20u  /* 0x4103B314 -> 0x4103B37C [bl] */
#define Z52_HOOK_OG_DIMS_1        21u  /* 0x4103B414 -> 0x4103B37C [bl] */
#define Z52_HOOK_OG_DIMS_2        22u  /* 0x4103B49C -> 0x4103B37C [bl] */
#define Z52_HOOK_OG_DIMS_3        23u  /* 0x4103B524 -> 0x4103B37C [bl] */
#define Z52_HOOK_OG_DIMS_4        24u  /* 0x4103B5AC -> 0x4103B37C [bl] */
#define Z52_HOOK_OG_SENS_COPY     25u  /* 0x4108ADC0 -> 0x4124E400 [bl] */
#define Z52_HOOK_OG_SIZE_6K       26u  /* 0x4103D638 -> 0x4103DB28 [b_tail_regs] */
#define Z52_HOOK_OG_SIZE_4K       27u  /* 0x4103D6C8 -> 0x4103E070 [b_tail_regs] */
#define Z52_HOOK_OG_CLS_0         28u  /* 0x41131808 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_1         29u  /* 0x41131C14 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_2         30u  /* 0x411370DC -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_3         31u  /* 0x4113A6D0 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_4         32u  /* 0x4113A7C4 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_5         33u  /* 0x4113A8D0 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_6         34u  /* 0x4113AD1C -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_7         35u  /* 0x41143DFC -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_8         36u  /* 0x4114417C -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_9         37u  /* 0x411443C4 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_10        38u  /* 0x411468D0 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_11        39u  /* 0x41146F0C -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_12        40u  /* 0x411470D4 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_13        41u  /* 0x411472C0 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_14        42u  /* 0x411476F0 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_15        43u  /* 0x41147918 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_CLS_16        44u  /* 0x41147D20 -> 0x41143EEC [bl] */
#define Z52_HOOK_OG_BUDGET_0      45u  /* 0x40E54C74 -> 0x40E550DC [bl] */
#define Z52_HOOK_OG_BUDGET_1      46u  /* 0x40E54DE8 -> 0x40E550DC [bl] */
#define Z52_HOOK_OG_NRAW_HDR_0    47u  /* 0x40E66FD8 -> 0x4107C468 [bl] */
#define Z52_HOOK_OG_NRAW_HDR_1    48u  /* 0x40E67040 -> 0x4107C468 [bl] */
#define Z52_HOOK_MIPU_LV_S1_SINGLE 49u /* 0x40E5F74C -> 0x4102B80C [bl] */
#define Z52_HOOK_MIPU_LV_S1_DUAL   50u /* 0x40E5F724 -> 0x4102B910 [bl] */
#define Z52_HOOK_MIPU_LV_S2_SINGLE 51u /* 0x40E5F8FC -> 0x4102BCFC [bl] */
#define Z52_HOOK_MIPU_LV_S2_DUAL   52u /* 0x40E5F8E0 -> 0x4102BE14 [bl] */
#define Z52_HOOK_LV_DISP_TASK_SUBMIT 53u /* 0x402BF514 -> 0x402D5978 [b_call] */
#define Z52_HOOK_LV_COMPARE       54u /* second state comparison */
#define Z52_HOOK_LV_APPLY         55u /* LiveView plan application */
#define Z52_HOOK_LV_WINDOW_1      56u
#define Z52_HOOK_LV_WINDOW_2      57u
#define Z52_HOOK_LV_WINDOW_3      58u
#define Z52_HOOK_LV_MASK_0        59u
#define Z52_HOOK_LV_MASK_1        60u
#define Z52_HOOK_AVCC_SPS         61u
#define Z52_HOOK_SETTINGS_SAVE    62u
#define Z52_HOOK_SLOT_COUNT       63u

_Static_assert(Z52_HOOK_SLOT_COUNT <= Z52_LOADER_MAX_SLOTS,
               "Z52_HOOK_SLOT_COUNT exceeds Z52_LOADER_MAX_SLOTS");

#define Z52_HOOK_STAGE_BEFORE     0u
#define Z52_HOOK_STAGE_AFTER      1u

/* Menu target IDs for register_menu_item() (matches z52_menu_kit.h) */
#ifndef Z52_MENU_TARGET_PHOTO
#define Z52_MENU_TARGET_PHOTO       0u /* Photo Shooting Menu    (0x01A) */
#define Z52_MENU_TARGET_VIDEO       1u /* Video Recording Menu   (0x105) */
#define Z52_MENU_TARGET_SETUP       2u /* Setup Menu             (0x297) */
#define Z52_MENU_TARGET_CUSTOM      3u /* Custom Settings a..g   (0x18A) */
#define Z52_MENU_TARGET_CAM_SOUNDS  4u /* Setup -> Camera sounds (0x2D5) */
#define Z52_MENU_TARGET_COUNT       5u
#endif

typedef void (*z52_tick_cb_t)(void);
typedef void (*z52_hook_cb_t)(uint64_t *regs);

/*
 * 64-byte header at offset 0 of SD:/Z52/WL.PATCH.
 * Immediately followed by:
 *   - code_size bytes of .text + .rodata (linked at load_va = 0x40900000)
 *   - data_size bytes of .data           (linked at data_va = 0x0A16580000)
 * CRC32 is IEEE 802.3 over [code_bytes || data_bytes].
 */
typedef struct z52_wl_header {
    uint32_t magic;         /* +0x00: Z52_WL_MAGIC ("WL52") */
    uint32_t abi_version;   /* +0x04: Z52_LOADER_ABI_VERSION (1) */
    uint32_t loader_id;     /* +0x08: 0 = universal, else CRC32 of resident loader ABI */
    uint32_t flags;         /* +0x0C: Z52_WL_FLAG_* */
    uint32_t load_va;       /* +0x10: Z52_WL_LOAD_VA (0x40900000) */
    uint32_t entry_va;      /* +0x14: entry point wl_patch_init inside [load_va, load_va+code_size) */
    uint64_t data_va;       /* +0x18: Z52_WL_DATA_VA (0x0A16580000) */
    uint32_t code_size;     /* +0x20: bytes of .text+.rodata (4B aligned, <= 2.5 MB) */
    uint32_t data_size;     /* +0x24: bytes of .data (4B aligned) */
    uint32_t bss_size;      /* +0x28: bytes of .bss (data_size + bss_size <= 384 KB) */
    uint32_t crc32;         /* +0x2C: IEEE CRC32 over code + data payload */
    uint32_t feature_mask;  /* +0x30: bitmask of compiled features */
    char     build_tag[12]; /* +0x34: NUL-terminated short build tag */
} z52_wl_header_t;

_Static_assert(sizeof(z52_wl_header_t) == 64u, "z52_wl_header_t must be exactly 64 bytes");

/*
 * Service table passed to wl_patch_init(const z52_loader_api_t *api).
 */
typedef struct z52_loader_api {
    uint32_t abi_version;        /* Z52_LOADER_ABI_VERSION (1) */
    uint32_t struct_size;        /* sizeof(z52_loader_api_t) */
    uint32_t loader_id;          /* Resident loader ABI/trampoline ID */
    uint32_t hook_slot_count;    /* Z52_HOOK_SLOT_COUNT */

    /* Dynamic registration into resident loader */
    int      (*register_tick)(z52_tick_cb_t fn);
    int      (*register_hook)(uint32_t slot_id, uint32_t stage, z52_hook_cb_t fn);
    int      (*register_menu_item)(uint32_t target, const void *item_ptr);

    /* SNOR persistence helpers */
    uint32_t (*persist_get)(uint32_t shift, uint32_t mask, uint32_t default_val);
    void     (*persist_set)(uint32_t shift, uint32_t mask, uint32_t val);

    /* OSD drawing primitives */
    int      (*osd_acquire)(z52_osd_surface_t *out, uint32_t min_w, uint32_t min_h);
    void     (*osd_fill_box)(
        const z52_osd_surface_t *s,
        uint32_t x0, uint32_t y0, uint32_t w, uint32_t h,
        z52_yuva_t fill, z52_yuva_t border);
    void     (*osd_clear_rect)(
        const z52_osd_surface_t *s, uint32_t x0, uint32_t y0, uint32_t w, uint32_t h);
    void     (*osd_draw_text_2x)(
        const z52_osd_surface_t *s,
        uint32_t x0, uint32_t y0, const char *text, z52_yuva_t color);

    /* SD card File I/O */
    int32_t  (*fs_read_file)(
        const char *rel_path, void *dst, uint32_t max_len, uint32_t *out_len, char *out_drive);
    int32_t  (*fs_write_file)(
        const char *rel_path, const void *src, uint32_t len, char preferred_drive);
    int      (*fs_exists)(const char *rel_path);

    /* Cache & shared state RAM */
    void     (*dcache_clean)(const void *buf, uint32_t len);
    uint64_t state_ram_va;       /* Z52_STATE_RAM_VA (0x0A165F0000) */
} z52_loader_api_t;

/* Entry point signature required in every Z52/WL.PATCH binary */
typedef int (*z52_wl_patch_init_fn)(const z52_loader_api_t *api);

#endif /* Z52_LOADER_API_H */
