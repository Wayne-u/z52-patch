#include "false_color.h"
#include "z52_persist.h"

/* Display Unit LiveView Direct Input (NV12) MMIO register offsets */
#define DISP_R_DI_CTRL       0x0100u  /* active iff (reg & 3) == 3 */
#define DISP_R_DI_FORMAT     0x0200u  /* NV12 iff (reg & 31) == 4 */
#define DISP_R_DI_DIM        0x0208u  /* vw = reg & 0xFFFF, vh = (reg >> 16) & 0x3FFF */
#define DISP_R_DI_Y_LO       0x0210u  /* Y (Luma) plane bus address low 32 bits */
#define DISP_R_DI_Y_HI       0x0214u  /* Y (Luma) plane bus address high 4 bits */
#define DISP_R_DI_Y_STRIDE   0x0250u  /* Y plane byte stride (low 16 bits) */

/* Display Unit OSD Overlay Plane (Format 6: YUVA422) MMIO register offsets */
#define DISP_R_OSD_CTRL      0x1200u  /* active iff (reg & 3) == 3 */
#define DISP_R_OSD_FORMAT    0x2200u  /* Format 6 iff (reg & 7) == 6 */
#define DISP_R_OSD_ADDR0_LO  0x2440u
#define DISP_R_OSD_ADDR0_HI  0x2444u
#define DISP_R_OSD_ALPHA_LO  0x2500u
#define DISP_R_OSD_ALPHA_HI  0x2504u
#define DISP_R_OSD_STRIDE    0x2580u
#define DISP_R_OSD_ASTRIDE   0x25C0u
#define DISP_R_OSD_ROIEN     0x2640u

typedef struct fc_lv_plane {
    const volatile uint8_t *y;
    uint32_t                w;
    uint32_t                h;
    uint32_t                ystride;
} fc_lv_plane_t;

typedef struct fc_osd_plane {
    volatile uint8_t *color;
    volatile uint8_t *alpha;
    uint32_t          w;
    uint32_t          h;
    uint32_t          cstride;
    uint32_t          astride;
} fc_osd_plane_t;

/*
 * Precomputed 256-entry YUV422 LUTs in .rodata (little-endian {Y0, Y1, U, V}
 * where Y0 == Y1 for 2x2 downsampled pixel pairs, BT.601 full-range YUV).
 *
 * ARRI IRE bands:
 *   0.0 -  2.5 IRE (  0..  6): Purple    RGB(130,   0, 210)  underexposure clip
 *   2.5 -  4.0 IRE (  7.. 10): Blue      RGB(  0,  60, 235)  deep shadow
 *   4.0 - 38.0 IRE ( 11.. 97): Grayscale RGB(  L,   L,   L)
 *  38.0 - 42.0 IRE ( 98..107): Green     RGB( 30, 215,  50)  18% middle gray
 *  42.0 - 52.0 IRE (108..132): Grayscale RGB(  L,   L,   L)
 *  52.0 - 56.0 IRE (133..143): Pink      RGB(245, 115, 185)  skin tone (+1 stop)
 *  56.0 - 97.0 IRE (144..247): Grayscale RGB(  L,   L,   L)
 *  97.0 - 99.0 IRE (248..252): Yellow    RGB(250, 230,   0)  near-clip warning
 *  99.0 -100.0 IRE (253..255): Red       RGB(240,  20,  20)  highlight clip
 */
const uint32_t k_z52_fc_lut_arri[256] = {
    0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0xB0D33F3Fu, 0x54E23E3Eu,
    0x54E23E3Eu, 0x54E23E3Eu, 0x54E23E3Eu, 0x80800B0Bu, 0x80800C0Cu, 0x80800D0Du, 0x80800E0Eu, 0x80800F0Fu,
    0x80801010u, 0x80801111u, 0x80801212u, 0x80801313u, 0x80801414u, 0x80801515u, 0x80801616u, 0x80801717u,
    0x80801818u, 0x80801919u, 0x80801A1Au, 0x80801B1Bu, 0x80801C1Cu, 0x80801D1Du, 0x80801E1Eu, 0x80801F1Fu,
    0x80802020u, 0x80802121u, 0x80802222u, 0x80802323u, 0x80802424u, 0x80802525u, 0x80802626u, 0x80802727u,
    0x80802828u, 0x80802929u, 0x80802A2Au, 0x80802B2Bu, 0x80802C2Cu, 0x80802D2Du, 0x80802E2Eu, 0x80802F2Fu,
    0x80803030u, 0x80803131u, 0x80803232u, 0x80803333u, 0x80803434u, 0x80803535u, 0x80803636u, 0x80803737u,
    0x80803838u, 0x80803939u, 0x80803A3Au, 0x80803B3Bu, 0x80803C3Cu, 0x80803D3Du, 0x80803E3Eu, 0x80803F3Fu,
    0x80804040u, 0x80804141u, 0x80804242u, 0x80804343u, 0x80804444u, 0x80804545u, 0x80804646u, 0x80804747u,
    0x80804848u, 0x80804949u, 0x80804A4Au, 0x80804B4Bu, 0x80804C4Cu, 0x80804D4Du, 0x80804E4Eu, 0x80804F4Fu,
    0x80805050u, 0x80805151u, 0x80805252u, 0x80805353u, 0x80805454u, 0x80805555u, 0x80805656u, 0x80805757u,
    0x80805858u, 0x80805959u, 0x80805A5Au, 0x80805B5Bu, 0x80805C5Cu, 0x80805D5Du, 0x80805E5Eu, 0x80805F5Fu,
    0x80806060u, 0x80806161u, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du,
    0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x314D8D8Du, 0x80806C6Cu, 0x80806D6Du, 0x80806E6Eu, 0x80806F6Fu,
    0x80807070u, 0x80807171u, 0x80807272u, 0x80807373u, 0x80807474u, 0x80807575u, 0x80807676u, 0x80807777u,
    0x80807878u, 0x80807979u, 0x80807A7Au, 0x80807B7Bu, 0x80807C7Cu, 0x80807D7Du, 0x80807E7Eu, 0x80807F7Fu,
    0x80808080u, 0x80808181u, 0x80808282u, 0x80808383u, 0x80808484u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u,
    0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u, 0xBB8DA2A2u,
    0x80809090u, 0x80809191u, 0x80809292u, 0x80809393u, 0x80809494u, 0x80809595u, 0x80809696u, 0x80809797u,
    0x80809898u, 0x80809999u, 0x80809A9Au, 0x80809B9Bu, 0x80809C9Cu, 0x80809D9Du, 0x80809E9Eu, 0x80809F9Fu,
    0x8080A0A0u, 0x8080A1A1u, 0x8080A2A2u, 0x8080A3A3u, 0x8080A4A4u, 0x8080A5A5u, 0x8080A6A6u, 0x8080A7A7u,
    0x8080A8A8u, 0x8080A9A9u, 0x8080AAAAu, 0x8080ABABu, 0x8080ACACu, 0x8080ADADu, 0x8080AEAEu, 0x8080AFAFu,
    0x8080B0B0u, 0x8080B1B1u, 0x8080B2B2u, 0x8080B3B3u, 0x8080B4B4u, 0x8080B5B5u, 0x8080B6B6u, 0x8080B7B7u,
    0x8080B8B8u, 0x8080B9B9u, 0x8080BABAu, 0x8080BBBBu, 0x8080BCBCu, 0x8080BDBDu, 0x8080BEBEu, 0x8080BFBFu,
    0x8080C0C0u, 0x8080C1C1u, 0x8080C2C2u, 0x8080C3C3u, 0x8080C4C4u, 0x8080C5C5u, 0x8080C6C6u, 0x8080C7C7u,
    0x8080C8C8u, 0x8080C9C9u, 0x8080CACAu, 0x8080CBCBu, 0x8080CCCCu, 0x8080CDCDu, 0x8080CECEu, 0x8080CFCFu,
    0x8080D0D0u, 0x8080D1D1u, 0x8080D2D2u, 0x8080D3D3u, 0x8080D4D4u, 0x8080D5D5u, 0x8080D6D6u, 0x8080D7D7u,
    0x8080D8D8u, 0x8080D9D9u, 0x8080DADAu, 0x8080DBDBu, 0x8080DCDCu, 0x8080DDDDu, 0x8080DEDEu, 0x8080DFDFu,
    0x8080E0E0u, 0x8080E1E1u, 0x8080E2E2u, 0x8080E3E3u, 0x8080E4E4u, 0x8080E5E5u, 0x8080E6E6u, 0x8080E7E7u,
    0x8080E8E8u, 0x8080E9E9u, 0x8080EAEAu, 0x8080EBEBu, 0x8080ECECu, 0x8080EDEDu, 0x8080EEEEu, 0x8080EFEFu,
    0x8080F0F0u, 0x8080F1F1u, 0x8080F2F2u, 0x8080F3F3u, 0x8080F4F4u, 0x8080F5F5u, 0x8080F6F6u, 0x8080F7F7u,
    0x9D0AD2D2u, 0x9D0AD2D2u, 0x9D0AD2D2u, 0x9D0AD2D2u, 0x9D0AD2D2u, 0xEE5B5656u, 0xEE5B5656u, 0xEE5B5656u,
};

/*
 * SmallHD IRE 12-band spectrum LUT:
 *    0 -  5 IRE (  0.. 12): Deep Purple RGB( 95,   0, 165)
 *    5 - 10 IRE ( 13.. 25): Dark Blue   RGB( 20,  35, 195)
 *   10 - 20 IRE ( 26.. 51): Blue        RGB( 25, 115, 240)
 *   20 - 30 IRE ( 52.. 76): Cyan        RGB(  0, 195, 220)
 *   30 - 40 IRE ( 77..102): Dark Green  RGB( 25, 155,  55)
 *   40 - 48 IRE (103..122): Green       RGB( 60, 225,  55)  18% middle gray
 *   48 - 56 IRE (123..143): Mid Gray    RGB(155, 155, 155)
 *   56 - 65 IRE (144..165): Pink        RGB(245, 125, 185)  skin tone
 *   65 - 75 IRE (166..191): Light Gray  RGB(195, 195, 195)
 *   75 - 85 IRE (192..216): Yellow      RGB(245, 230,  30)
 *   85 - 95 IRE (217..242): Orange      RGB(250, 130,  15)
 *   95 -100 IRE (243..255): Red         RGB(235,  20,  20)  highlight clip
 */
const uint32_t k_z52_fc_lut_smallhd[256] = {
    0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu,
    0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0xA2C22F2Fu, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u,
    0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u, 0x6BD33131u,
    0x6BD33131u, 0x6BD33131u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u,
    0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u,
    0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u,
    0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x49CE6666u, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu,
    0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu,
    0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu,
    0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x1CAD8C8Cu, 0x47646969u, 0x47646969u, 0x47646969u,
    0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u,
    0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u,
    0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x47646969u, 0x3B479C9Cu,
    0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu,
    0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu,
    0x3B479C9Cu, 0x3B479C9Cu, 0x3B479C9Cu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu,
    0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu,
    0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu, 0x80809B9Bu,
    0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u,
    0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u,
    0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0xB78AA8A8u, 0x8080C3C3u, 0x8080C3C3u,
    0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u,
    0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u,
    0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u, 0x8080C3C3u,
    0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u,
    0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u,
    0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u, 0x9819D4D4u,
    0x9819D4D4u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u,
    0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u,
    0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u, 0xC5329999u,
    0xC5329999u, 0xC5329999u, 0xC5329999u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u,
    0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u, 0xEC5C5454u,
};

static inline uint32_t fc_disp_rd(uint64_t base, uint32_t off) {
    return *(volatile const uint32_t *)(uintptr_t)(base + (uint64_t)off);
}

/*
 * AArch64 64-byte cache-line D-cache maintenance helpers for real Cortex-A53 HW.
 * Callers batch across rows and issue a single `dsb ish` after all lines so
 * inner-loop overhead stays minimal on both real hardware and QEMU.
 */
static inline void fc_dcache_inv_lines(const volatile void *addr, uint64_t len) {
    uintptr_t p   = (uintptr_t)addr & ~63ULL;
    uintptr_t end = (uintptr_t)addr + (uintptr_t)len;
    for (; p < end; p += 64u) {
        __asm__ volatile("dc ivac, %0" :: "r"(p) : "memory");
    }
}

static inline void fc_dcache_clean_lines(const volatile void *addr, uint64_t len) {
    uintptr_t p   = (uintptr_t)addr & ~63ULL;
    uintptr_t end = (uintptr_t)addr + (uintptr_t)len;
    for (; p < end; p += 64u) {
        __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
    }
}

static uint64_t fc_bus_to_dram(uint64_t bus, uint64_t len) {
    if ((bus >> 34) == 3ULL) {
        bus -= 0x400000000ULL;
    }
    if (len == 0ULL || bus < FW_DRAM_BASE || bus + len > FW_DRAM_LIMIT || bus + len < bus) {
        return 0ULL;
    }
    return bus;
}

static void fc_init_if_needed(volatile z52_false_color_state_t *st) {
    if (st->magic == Z52_FC_MAGIC) {
        return;
    }
    st->version        = Z52_FC_VERSION;
    st->mode           = Z52_FC_MODE_OFF;
    st->active_frames  = 0u;
    st->last_w         = 0u;
    st->last_h         = 0u;
    st->menu_paused    = 0u;
    st->persist_loaded = 0u;
    st->persist_saves  = 0u;
    st->tick_counter   = 0u;
    st->overlay_dirty  = 0u;
    st->active_disp    = 0xFFFFFFFFu;
    st->menu_hits      = 0u;
    st->clear_count    = 0u;
    st->_reserved[0]   = 0u;
    st->_reserved[1]   = 0u;
    __asm__ volatile("dmb ishst" ::: "memory");
    st->magic = Z52_FC_MAGIC;
}

void z52_false_color_sync_from_persist(void) {
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);
    if (st->persist_loaded) {
        return;
    }
    uint16_t raw = 0u;
    if (z52_persist_read_raw(&raw)) {
        uint32_t mode = ((uint32_t)raw >> Z52_PERSIST_FC_SHIFT) & Z52_PERSIST_FC_MASK;
        if (mode <= Z52_FC_MODE_MAX) {
            st->persist_loaded = 1u;
            st->mode           = mode;
            __asm__ volatile("dmb ishst" ::: "memory");
            if (mode != Z52_FC_MODE_OFF) {
                z52_gate_arm_from_menu();
            }
        }
    }
}

/* Layer 1: Acquire active LiveView NV12 Luma (Y) plane from DISP1 or DISP0 */
static int fc_acquire_liveview(uint64_t base, fc_lv_plane_t *out) {
    if ((fc_disp_rd(base, DISP_R_DI_CTRL) & 3u) != 3u) {
        return 0;
    }
    if ((fc_disp_rd(base, DISP_R_DI_FORMAT) & 31u) != 4u) {
        return 0;
    }
    uint32_t dim = fc_disp_rd(base, DISP_R_DI_DIM);
    uint32_t vw  = dim & 0xFFFFu;
    uint32_t vh  = (dim >> 16u) & 0x3FFFu;
    uint32_t ys  = fc_disp_rd(base, DISP_R_DI_Y_STRIDE) & 0xFFFFu;
    if (vw < 64u || vw > 2048u || vh < 64u || vh > 2048u || ys < vw) {
        return 0;
    }

    uint64_t ybus = (uint64_t)fc_disp_rd(base, DISP_R_DI_Y_LO) |
                    ((uint64_t)(fc_disp_rd(base, DISP_R_DI_Y_HI) & 0xFu) << 32u);
    uint64_t ypa = fc_bus_to_dram(ybus, (uint64_t)ys * (uint64_t)vh);
    if (!ypa) {
        return 0;
    }

    out->y       = (const volatile uint8_t *)(uintptr_t)ypa;
    out->w       = vw;
    out->h       = vh;
    out->ystride = ys;
    return 1;
}

/* Acquire active Display Unit OSD YUVA422 surface on the specified display unit */
static int fc_acquire_osd(uint64_t base, uint32_t req_w, uint32_t req_h, fc_osd_plane_t *out) {
    if ((fc_disp_rd(base, DISP_R_OSD_CTRL) & 3u) != 3u) {
        return 0;
    }
    if ((fc_disp_rd(base, DISP_R_OSD_FORMAT) & 7u) != 6u) {
        return 0;
    }
    if ((fc_disp_rd(base, DISP_R_OSD_ROIEN) & 1u) == 0u) {
        return 0;
    }

    uint32_t cstride = fc_disp_rd(base, DISP_R_OSD_STRIDE) & 0xFFFFu;
    uint32_t astride = fc_disp_rd(base, DISP_R_OSD_ASTRIDE) & 0xFFFFu;
    if ((cstride & 3u) != 0u || cstride < 128u || astride < 64u) {
        return 0;
    }

    uint32_t max_w = cstride >> 1u;
    if (max_w > astride) {
        max_w = astride;
    }
    uint32_t w = (req_w < max_w) ? req_w : max_w;
    uint32_t h = req_h;
    w &= ~1u;
    h &= ~1u;
    if (w < 64u || h < 64u || h > 2048u) {
        return 0;
    }

    uint64_t cbus = (uint64_t)fc_disp_rd(base, DISP_R_OSD_ADDR0_LO) |
                    ((uint64_t)(fc_disp_rd(base, DISP_R_OSD_ADDR0_HI) & 0xFu) << 32u);
    uint64_t abus = (uint64_t)fc_disp_rd(base, DISP_R_OSD_ALPHA_LO) |
                    ((uint64_t)(fc_disp_rd(base, DISP_R_OSD_ALPHA_HI) & 0xFu) << 32u);

    uint64_t cpa = fc_bus_to_dram(cbus, (uint64_t)cstride * (uint64_t)h);
    uint64_t apa = fc_bus_to_dram(abus, (uint64_t)astride * (uint64_t)h);
    if (!cpa || !apa || (cpa & 3ULL) != 0ULL) {
        return 0;
    }

    out->color   = (volatile uint8_t *)(uintptr_t)cpa;
    out->alpha   = (volatile uint8_t *)(uintptr_t)apa;
    out->w       = w;
    out->h       = h;
    out->cstride = cstride;
    out->astride = astride;
    return 1;
}

/* Layer 2 cleanup: erase ONLY our sentinel alpha 0xD0 pixels back to 0x00 */
static void fc_clear_sentinel(const fc_osd_plane_t *osd, uint32_t w, uint32_t h) {
    uint32_t any_dirty = 0u;
    for (uint32_t y = 0u; y < h; y++) {
        volatile uint8_t *arow = osd->alpha + (uint64_t)y * osd->astride;
        uint32_t row_dirty = 0u;
        for (uint32_t x = 0u; x < w; x++) {
            if (arow[x] == Z52_FC_ALPHA) {
                arow[x] = 0u;
                row_dirty = 1u;
            }
        }
        if (row_dirty) {
            fc_dcache_clean_lines(arow, (uint64_t)w);
            any_dirty = 1u;
        }
    }
    if (any_dirty) {
        __asm__ volatile("dsb ish" ::: "memory");
    } else {
        __asm__ volatile("dmb ishst" ::: "memory");
    }
}

static void fc_clear_active_osd(volatile z52_false_color_state_t *st) {
    uint32_t cw = (st->last_w >= 64u && st->last_w <= 2048u) ? st->last_w : 1024u;
    uint32_t ch = (st->last_h >= 64u && st->last_h <= 2048u) ? st->last_h : 682u;
    uint64_t first  = (st->active_disp == 0u) ? FW_DISP0_BASE : FW_DISP1_BASE;
    uint64_t second = (st->active_disp == 0u) ? FW_DISP1_BASE : FW_DISP0_BASE;
    fc_osd_plane_t osd;

    if (fc_acquire_osd(first, cw, ch, &osd) || fc_acquire_osd(second, cw, ch, &osd)) {
        fc_clear_sentinel(&osd, osd.w, osd.h);
        st->clear_count++;
    }
    st->overlay_dirty = 0u;
}

/* Layer 3: 4x4 center OSD alpha coverage check (>= 0xF0 hits >= 6 => menu open) */
static uint32_t fc_count_center_menu_hits(const fc_osd_plane_t *osd, uint32_t w, uint32_t h) {
    static const uint32_t k_x_num[4] = { 200u, 408u, 616u, 824u };
    static const uint32_t k_y_num[4] = { 140u, 273u, 406u, 539u };
    uint32_t hits = 0u;

    for (uint32_t r = 0u; r < 4u; r++) {
        uint32_t sy = (h * k_y_num[r]) / 682u;
        if (sy >= h) {
            sy = h - 1u;
        }
        const volatile uint8_t *arow = osd->alpha + (uint64_t)sy * osd->astride;
        for (uint32_t c = 0u; c < 4u; c++) {
            uint32_t sx = (w * k_x_num[c]) / 1024u;
            if (sx >= w) {
                sx = w - 1u;
            }
            if (arow[sx] >= Z52_FC_MENU_ALPHA_MIN) {
                hits++;
            }
        }
    }
    return hits;
}

/* Layer 2 render: 2x2 downsampled False Color, never touching native HUD pixels */
static void fc_render_2x2(
    const fc_lv_plane_t  *lv,
    const fc_osd_plane_t *osd,
    uint32_t w,
    uint32_t h,
    const uint32_t *lut) {
    /* Invalidate D-cache on DMA-written LiveView NV12 even luma rows before CPU reads */
    for (uint32_t y = 0u; y + 1u < h; y += 2u) {
        fc_dcache_inv_lines(lv->y + (uint64_t)y * lv->ystride, (uint64_t)w);
    }
    __asm__ volatile("dsb ish" ::: "memory");

    for (uint32_t y = 0u; y + 1u < h; y += 2u) {
        const volatile uint8_t *yrow = lv->y + (uint64_t)y * lv->ystride;
        volatile uint32_t *crow0 = (volatile uint32_t *)(osd->color + (uint64_t)y * osd->cstride);
        volatile uint32_t *crow1 = (volatile uint32_t *)(osd->color + (uint64_t)(y + 1u) * osd->cstride);
        volatile uint8_t  *arow0 = osd->alpha + (uint64_t)y * osd->astride;
        volatile uint8_t  *arow1 = osd->alpha + (uint64_t)(y + 1u) * osd->astride;

        for (uint32_t x = 0u; x + 1u < w; x += 2u) {
            uint32_t yuv422 = lut[yrow[x]];
            uint32_t pair_i = x >> 1u;

            uint8_t a00 = arow0[x];
            uint8_t a01 = arow0[x + 1u];
            if ((a00 == 0u || a00 == Z52_FC_ALPHA) && (a01 == 0u || a01 == Z52_FC_ALPHA)) {
                crow0[pair_i] = yuv422;
                arow0[x]      = Z52_FC_ALPHA;
                arow0[x + 1u] = Z52_FC_ALPHA;
            } else {
                if (a00 == Z52_FC_ALPHA) arow0[x]      = 0u;
                if (a01 == Z52_FC_ALPHA) arow0[x + 1u] = 0u;
            }

            uint8_t a10 = arow1[x];
            uint8_t a11 = arow1[x + 1u];
            if ((a10 == 0u || a10 == Z52_FC_ALPHA) && (a11 == 0u || a11 == Z52_FC_ALPHA)) {
                crow1[pair_i] = yuv422;
                arow1[x]      = Z52_FC_ALPHA;
                arow1[x + 1u] = Z52_FC_ALPHA;
            } else {
                if (a10 == Z52_FC_ALPHA) arow1[x]      = 0u;
                if (a11 == Z52_FC_ALPHA) arow1[x + 1u] = 0u;
            }
        }
    }

    /* Clean OSD color (YUVA422 = 2 B/px) & alpha (1 B/px) planes to PoC for Display Unit DMA */
    uint64_t cbytes = (uint64_t)w * 2ULL;
    uint64_t abytes = (uint64_t)w;
    for (uint32_t y = 0u; y + 1u < h; y += 2u) {
        fc_dcache_clean_lines(osd->color + (uint64_t)y * osd->cstride, cbytes);
        fc_dcache_clean_lines(osd->color + (uint64_t)(y + 1u) * osd->cstride, cbytes);
        fc_dcache_clean_lines(osd->alpha + (uint64_t)y * osd->astride, abytes);
        fc_dcache_clean_lines(osd->alpha + (uint64_t)(y + 1u) * osd->astride, abytes);
    }
    __asm__ volatile("dsb ish" ::: "memory");
}

void z52_false_color_tick(void) {
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);
    z52_false_color_sync_from_persist();

    uint32_t target = Z52_FC_MODE_OFF;
    if (z52_feature_enabled(Z52_FEAT_OSD_OVERLAY)) {
        uint32_t req = st->mode;
        if (req == Z52_FC_MODE_ARRI || req == Z52_FC_MODE_SMALLHD) {
            target = req;
        }
    }

    if (target == Z52_FC_MODE_OFF) {
        st->menu_paused = 0u;
        if (st->overlay_dirty) {
            fc_clear_active_osd(st);
        }
        return;
    }

    uint32_t cnt = st->tick_counter + 1u;
    if (cnt < Z52_FC_TICK_DIV) {
        st->tick_counter = cnt;
        return;
    }
    st->tick_counter = 0u;

    /* Layer 1: LiveView Direct Input active gate (DISP1 rear LCD, fallback DISP0 EVF) */
    fc_lv_plane_t lv;
    uint32_t disp_id   = 1u;
    uint64_t disp_base = FW_DISP1_BASE;
    if (!fc_acquire_liveview(FW_DISP1_BASE, &lv)) {
        if (!fc_acquire_liveview(FW_DISP0_BASE, &lv)) {
            st->active_disp = 0xFFFFFFFFu;
            if (st->overlay_dirty) {
                fc_clear_active_osd(st);
            }
            return;
        }
        disp_id   = 0u;
        disp_base = FW_DISP0_BASE;
    }
    st->active_disp = disp_id;

    fc_osd_plane_t osd;
    if (!fc_acquire_osd(disp_base, lv.w, lv.h, &osd)) {
        return;
    }

    uint32_t w = (lv.w < osd.w ? lv.w : osd.w) & ~1u;
    uint32_t h = (lv.h < osd.h ? lv.h : osd.h) & ~1u;
    if (w < 64u || h < 64u) {
        return;
    }

    /* Layer 3: 4x4 center OSD alpha coverage check */
    uint32_t hits = fc_count_center_menu_hits(&osd, w, h);
    st->menu_hits = hits;
    if (hits >= Z52_FC_MENU_HIT_THRESH) {
        st->menu_paused = 1u;
        if (st->overlay_dirty) {
            fc_clear_sentinel(&osd, w, h);
            st->overlay_dirty = 0u;
            st->clear_count++;
        }
        return;
    }
    st->menu_paused = 0u;

    /* Layer 2: 2x2 downsampled render with sentinel alpha 0xD0 */
    const uint32_t *lut = (target == Z52_FC_MODE_ARRI)
        ? k_z52_fc_lut_arri
        : k_z52_fc_lut_smallhd;

    fc_render_2x2(&lv, &osd, w, h, lut);
    st->last_w        = w;
    st->last_h        = h;
    st->overlay_dirty = 1u;
    st->active_frames++;
}

/* ---- Native Video Recording Menu callbacks (registered via MenuItemSpec) ---- */

uint32_t z52_false_color_menu_get(void) {
    z52_false_color_sync_from_persist();
    volatile z52_false_color_state_t *st = z52_false_color_state();
    if (st->magic != Z52_FC_MAGIC) {
        return Z52_FC_MODE_OFF;
    }
    uint32_t m = st->mode;
    return (m <= Z52_FC_MODE_MAX) ? m : Z52_FC_MODE_OFF;
}

void z52_false_color_menu_pick(uint32_t mode) {
    if (mode > Z52_FC_MODE_MAX) {
        mode = Z52_FC_MODE_OFF;
    }
    volatile z52_false_color_state_t *st = z52_false_color_state();
    fc_init_if_needed(st);

    st->persist_loaded = 1u;
    st->mode           = mode;
    st->tick_counter   = Z52_FC_TICK_DIV;
    __asm__ volatile("dmb ishst" ::: "memory");

    if (mode != Z52_FC_MODE_OFF) {
        z52_gate_arm_from_menu();
    }
    z52_persist_set_field(Z52_PERSIST_FC_SHIFT, Z52_PERSIST_FC_MASK, mode);
    st->persist_saves++;
    if (mode == Z52_FC_MODE_OFF) {
        z52_false_color_tick();
    }
}
