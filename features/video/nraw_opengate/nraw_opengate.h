#ifndef Z52_FEAT_NRAW_OPENGATE_H
#define Z52_FEAT_NRAW_OPENGATE_H

#include <stdint.h>
#include "z52_gate.h"
#include "z52_persist.h"

#define Z52_NRAW_OG_MAGIC          0x5A35324Eu  /* "Z52N" */
#define Z52_NRAW_OG_VERSION        1u

/* Quality tiers (TENC compression factor = bpp * 10) */
#define Z52_NRAW_QUAL_NORMAL_15    0u  /* Stock 1.5 bpp (factor 15) */
#define Z52_NRAW_QUAL_BASIC_10     1u  /* Basic 1.0 bpp (factor 10, V60 safe 4K/4K OG) */
#define Z52_NRAW_QUAL_LOW_08       2u  /* Low   0.8 bpp (factor  8, V60 safe 4K OG & 6K 16:9 24p) */
#define Z52_NRAW_QUAL_FINE_20      3u  /* Fine  2.0 bpp (factor 20, fast V60/V90) */

/* N-RAW frame format modes */
#define Z52_NRAW_FMT_4K_16_9       0u  /* Stock FX 4032x2268 */
#define Z52_NRAW_FMT_4K_3_2_OG     1u  /* 4K 3:2 OpenGate 4032x2688 */
#define Z52_NRAW_FMT_6K_16_9       2u  /* 6K 16:9 6048x3402 */
#define Z52_NRAW_FMT_6K_3_2_OG     3u  /* 6K 3:2 OpenGate 6048x4032 */

/* Persist bitfield fallbacks (canonical definitions in runtime/z52_persist.h) */
#ifndef Z52_PERSIST_NRAW_TIER_SHIFT
#define Z52_PERSIST_NRAW_TIER_SHIFT  6u
#define Z52_PERSIST_NRAW_TIER_MASK   0x3u
#endif
#ifndef Z52_PERSIST_OPENGATE_SHIFT
#define Z52_PERSIST_OPENGATE_SHIFT   10u
#define Z52_PERSIST_OPENGATE_MASK    0x3u
#endif

/* Verified Z5 II C1.20 .data addresses (fallbacks if not yet in fw_api.h) */
#ifndef FW_TENC_FACTOR_TBL0_VA
#define FW_TENC_FACTOR_TBL0_VA     0x0A02AF52C0ULL
#endif
#ifndef FW_TENC_FACTOR_TBL1_VA
#define FW_TENC_FACTOR_TBL1_VA     0x0A02AF5310ULL
#endif
#ifndef FW_VIDEO_FILE_TYPE_VA
#define FW_VIDEO_FILE_TYPE_VA      0x0A03EA2360ULL
#endif

#define Z52_TENC_NORMAL_IDX        7u
#define Z52_VIDEO_FILE_TYPE_NRAW   6u

/* FX 4K N-RAW .data mode dimension entries: 3 x {u16 pad, u16 fps, u16 h, u16 w} */
#define Z52_DATA_NRAW_FX_DIMS_VA   0x0A02996190ULL
#define Z52_DATA_NRAW_FX_COUNT     3u  /* 30p, 25p, 24p */

/* Verified NCTG .data function pointer slots */
#define Z52_NCTG_WIDTH_PTR_VA      0x0A02987CB0ULL  /* stock 0x406DB514 -> writes [a1 + 0xA4] */
#define Z52_NCTG_HEIGHT_PTR_VA     0x0A02987CF0ULL  /* stock 0x406DB594 -> writes [a1 + 0xA6] */
#define Z52_NCTG_PROXY_PTR_VA      0x0A02988070ULL  /* stock 0x406DB9D4 -> writes [a1 + 0x102..0x104] */
#define Z52_NCTG_CROP_PTR_VA       0x0A02988670ULL  /* stock 0x406DC2AC -> writes [a1 + 0x336..0x344] */

/* 24-byte N-RAW rate row in .rodata (0x42984980..0x42984AD0) */
typedef struct z52_nraw_rate_row {
    uint16_t width;
    uint16_t height;
    uint32_t fps_num;
    uint32_t fps_den;
    uint32_t flags;
    uint64_t bits_per_second;
} z52_nraw_rate_row_t;

_Static_assert(sizeof(z52_nraw_rate_row_t) == 24u, "z52_nraw_rate_row_t must be 24 bytes");

typedef struct z52_nraw_opengate_state {
    uint32_t magic;                /* +0x00: Z52_NRAW_OG_MAGIC (0x5A35324E) */
    uint32_t version;              /* +0x04: Z52_NRAW_OG_VERSION (1) */
    uint32_t quality_mode;         /* +0x08: 0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0 */
    uint32_t format_mode;          /* +0x0C: 0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG */
    uint32_t applied_tenc_factor;  /* +0x10: active TENC factor at idx 7 (15/10/8/20) */
    uint32_t applied_format;       /* +0x14: currently applied format_mode in .data */
    uint32_t active_w;             /* +0x18: active width (4032 or 6048) */
    uint32_t active_h;             /* +0x1C: active height (2268, 2688, 3402, or 4032) */
    uint32_t est_mbps;             /* +0x20: estimated 24p bitrate in Mbps */
    uint32_t est_mb_per_s;         /* +0x24: estimated 24p write rate in MB/s */
    uint32_t v60_safe;             /* +0x28: 1 if est_mb_per_s <= 60 MB/s, else 0 */
    uint32_t force_apply;          /* +0x2C: 1 = bypass N-RAW file-type check (for QEMU/ctl testing) */
    uint32_t backup_ready;         /* +0x30: 1 once stock .data values are saved */
    uint32_t apply_count;          /* +0x34: number of .data apply transitions */
    uint32_t restore_count;        /* +0x38: number of stock restorations */
    uint32_t persist_loaded;       /* +0x3C: 1 once SNOR-persisted values synced */
    uint32_t hook_hits;            /* +0x40: rate-row / geometry / NCTG hook hit counter */
    uint32_t stock_tenc0_idx7;     /* +0x44: saved stock TENC0[7] (15) */
    uint32_t stock_tenc1_idx7;     /* +0x48: saved stock TENC1[7] (15) */
    uint32_t nctg_swapped;         /* +0x4C: 1 when NCTG .data pointers point to our wrappers */
    uint64_t stock_nctg_height_fn; /* +0x50: saved 0x406DB594 */
    uint64_t stock_nctg_proxy_fn;  /* +0x58: saved 0x406DB9D4 */
    uint64_t stock_nctg_crop_fn;   /* +0x60: saved 0x406DC2AC */
    uint16_t stock_mode_dims[6];   /* +0x68: saved 3x (h, w) from 0x0A02996190..0x0A029961A0 */
    uint32_t cached_nraw_tone;     /* +0x74: synced tone mode between 0x04000F4C and 0x04000F4D */
    uint32_t vft_entry_cnt;        /* +0x78: Video file type (0x111) entry counter */
    uint32_t fsfr_entry_cnt;       /* +0x7C: Frame size/frame rate (0x113) entry counter */
    uint64_t stock_nctg_width_fn;  /* +0x80: saved 0x406DB514 */
    uint64_t saved_rate_row_ptr;   /* +0x88: pre-call x1 (out_row) captured by rate_row before-hook */
    uint64_t saved_active_geom_ptr;/* +0x90: pre-call x1 (out_wh[2]) captured by active_geom before-hook */
    uint64_t saved_coded_geom_ptr; /* +0x98: pre-call x1 (out_wh[2]) captured by coded_geom before-hook */
    uint64_t _reserved[4];         /* +0xA0..+0xBF: padded to 192 bytes (64-byte aligned) */
} z52_nraw_opengate_state_t;

_Static_assert(sizeof(z52_nraw_opengate_state_t) == 192u, "z52_nraw_opengate_state_t must be 192 bytes");
#ifdef Z52_RAM_NRAW_OPENGATE_SIZE
_Static_assert(sizeof(z52_nraw_opengate_state_t) <= Z52_RAM_NRAW_OPENGATE_SIZE,
               "z52_nraw_opengate_state_t exceeds allocated RAM slot");
#endif

static inline volatile z52_nraw_opengate_state_t *z52_nraw_og_state(void) {
#ifdef Z52_RAM_NRAW_OPENGATE_VA
    return (volatile z52_nraw_opengate_state_t *)(uintptr_t)Z52_RAM_NRAW_OPENGATE_VA;
#else
    return (volatile z52_nraw_opengate_state_t *)(uintptr_t)(Z52_STATE_RAM_VA + 0x1000ULL);
#endif
}

void     z52_nraw_opengate_tick(void);
uint32_t z52_nraw_quality_menu_get(void);
void     z52_nraw_quality_menu_pick(uint32_t mode);
uint32_t z52_nraw_format_menu_get(void);
void     z52_nraw_format_menu_pick(uint32_t mode);

/* Native Video file type (0x111) & Frame size/frame rate (0x113) integration */
uint64_t z52_vft_entry(void *window);
uint64_t z52_vft_refresh(void *window);
void     z52_vft_pick_nraw_16_9(void *nav);
void     z52_vft_pick_nraw_3_2(void *nav);
uint64_t z52_fsfr_entry(void *window);
void     z52_fsfr_pick_nraw(void *nav);

/* Shared HookSpec callbacks (stage="before" captures x1 out-ptr; stage="after" patches output) */
void     z52_nraw_rate_row_before(uint64_t *regs);
void     z52_nraw_rate_row_after(uint64_t *regs);
void     z52_og_active_geom_before(uint64_t *regs);
void     z52_og_active_geom_after(uint64_t *regs);
void     z52_og_coded_geom_before(uint64_t *regs);
void     z52_og_coded_geom_after(uint64_t *regs);

#endif /* Z52_FEAT_NRAW_OPENGATE_H */
