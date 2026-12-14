# Z5 II C1.20 Architecture & Feature Reference

Concise technical overview of the WonderLantern-inspired modular architecture and implemented features for **Nikon Z5 II (C1.20, AArch64 EXPEED 7)**.

---

## 1. Architecture Overview

- **Dual Build Modes (Static Preset OR Flash-Once Loader + `SD:/Z52/WL.PATCH`)**:
  - **Static Preset (`--preset default|full`)**: Single-pass AArch64 C build linked into `cave_primary` (`0x408D4000..0x40BEFFFF`, 3.1 MB).
  - **Flash-Once Loader (`--build-loader` + `--build-patch`)**: Uses Z5 II C1.20's stock **Dual-View W^X MMU alias** (`VA_EXEC=0x40900000..0x40B7FFFF` ROX ↔ `VA_RW=0x0A16300000..0x0A1657FFFF` RW-, zero MMU hacks, zero relocations). Resident loader (`0x408D4000..0x408FFFFF`, 176 KB, boundary `0x41158498 -> 0x40900000`) provides `z52_fs`, 10 fixed trampolines, `WL52` 64B header + IEEE CRC32 check, `dc cvau` + `ic ialluis` SMP cache sync, and `z52_loader_api_t`. Removing `Z52/WL.PATCH` or placing `Z52/WL.SKIP` boots 100% stock. `loader_manifest.json` warns if loader reflash is required vs SD-only copy.
- **Domain-Grouped Feature Registry (`features/__init__.py`)**:
  - Domains: `core/`, `video/`, `display/`, `photo/`, `audio/`.
  - `resolve_features()` enforces canonical `FEATURE_ORDER` (output independent of CLI order/duplicates), transitive `requires`, and symmetric `conflicts`.
- **Build-Time Shared Hook Bus (`z52patch/hooks.py`)**:
  - Features declare `HookSpec(target_va, orig_callee, fn, stage="before"|"after", priority=50)`.
  - Multiple subscribers on the same BL call site compile into one AArch64 trampoline saving `x0..x7`, running `before` chains, calling the stock callee, and running `after` chains.
- **Native 3-Menu Framework (`z52patch/menu_gen.py` + `runtime/z52_menu_kit.c`)**:
  - Declarative `MenuItemSpec(target="photo"|"video"|"setup", kind="choice"|"toggle")` places items in **Photo Shooting (`0x01A`)**, **Video Recording (`0x105`)**, and **Setup (`0x297`, preserving `Firmware version`)**, sharing sub-page `0x114`, plus `z52_menu_register_dynamic()` for `WL.PATCH`.
- **Safety Invariants**: `z52patch/crypto.py`, `package.py`, and `verify.py` (`verify_package_pair`, `.DO_NOT_FLASH` default) are strictly isolated; `z52_gate` boots `INERT` by default and restores stock state cleanly on `disarm`.

---

## 2. Shared SNOR Persistence Map (`runtime/z52_persist.h`)

Stored in the upper 24 bits of Nikon settings item `0x0F0B` (`0x0A03EA2374`, bits `0..7` stock untouched, bits `24..31` CRC-8 poly `0x07`, bits `13..15` magic `0xA000`):

| Payload Bits | Macro Prefix | Feature | Values |
| --- | --- | --- | --- |
| `0..1` | `Z52_PERSIST_FC_*` | `false_color` | `0=OFF, 1=ARRI IRE, 2=SmallHD` |
| `2..3` | `Z52_PERSIST_SHUTTER_*` | `shutter_sound` | `0=Stock, 1=Leica M, 2=Mech DSLR, 3=Film Click` |
| `4..5` | `Z52_PERSIST_LUT_*` | `photo_lut` | `0=OFF, 1=Cine Teal, 2=Kodak Warm, 3=B&W High` |
| `6..7` | `Z52_PERSIST_NRAW_TIER_*` | `nraw_opengate` | `0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0` |
| `8..9` | `Z52_PERSIST_LOG_*` | `log` | `0=N-Log, 1=S-Log3, 2=Log3G10` |
| `10..11` | `Z52_PERSIST_OPENGATE_*` | `nraw_opengate` | `0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG` |
| `12` | *(reserved)* | — | Spare |

---

## 3. Feature Technical Summary

### 3.1 Multi-Log (`features/video/log/`) & ZR-Style Video Log Multi-Slot LUT Monitor (`features/video/log_lut/`)
- **Multi-Log**: Swaps writable `.data` ISP N-Log pipeline (`M1`, `RGB15`, `NLG12`, `M2`, `CPXS`), LCD/EVF View Assist matrices/curves + cache invalidation byte (`0x0A02F8DFA1`), and NCTG metadata tags (`0x0A02987DB0` / `0x0A02988770`) for **N-Log / S-Log3 / Log3G10**.
- **Video Log Multi-Slot LUT Monitor (`log_lut`)**: Placed in Video Recording Menu (`OFF`, `Slot1 Rec709`, `Slot2 Film`, `Slot3 HiCon`, `Slot4 Custom`). Strictly **monitoring-only**: reads LiveView NV12 `Y+UV` from `DISP1`/`DISP0`, evaluates 17³ trilinear YCbCr→YCbCr viewing LUTs (3 built-in + Slot 4 loaded at runtime from `A:\Z52\LUTS\LOG_LUT.ZLUT` / `B:\...`), paints YUVA422 OSD with sentinel alpha `0xD2` + 4×4 center menu-open guard (never alters recorded video or HUD `0xFF`).

### 3.2 4K/6K OpenGate & Low-Bitrate N-RAW (`features/video/nraw_opengate/`)
- **TENC Factor Tables**: Modifies index `7` (stock Normal `15` = 1.5 bpp) in writable `.data` tables `0x0A02AF52C0` & `0x0A02AF5310` (`[10,20,30,40,50,60,70,15,25]`), gated on `FW_VIDEO_FILE_TYPE_VA (0x0A03EA2360) == 6` (N-RAW, leaving still HE-RAW untouched).
- **Geometry & Metadata**: Updates FX 4K `.data` mode dims (`0x0A02996190`, `3 x {pad, fps, h, w}`), swaps NCTG height/proxy/crop `.data` pointers (`0x0A02987CF0`, `0x0A02988070`, `0x0A02988670`), and hooks rate-row/geometry helpers via `HookSpec`.
- **V60 SD Card (60 MB/s = 480 Mbps) Bitrate Matrix (24p nominal)**:

| Format (Active) | Low (0.8 bpp) | Basic (1.0 bpp) | Normal (1.5 bpp) | Fine (2.0 bpp) | Strict V60 (≤60 MB/s) |
| --- | ---: | ---: | ---: | ---: | --- |
| **4K 16:9** (`4032×2268`) | ~25 MB/s | ~31 MB/s | ~45 MB/s | ~59 MB/s | All 4 tiers ✅ |
| **4K 3:2 OG** (`4032×2688`) | **~28 MB/s** | **~36 MB/s** | **~53 MB/s** | ~69 MB/s | Low / Basic / Normal ✅ |
| **6K 16:9** (`6048×3402`) | **~53 MB/s** | ~66 MB/s | ~97 MB/s | ~128 MB/s | Low ✅ (Basic needs fast V60/V90) |
| **6K 3:2 OG** (`6048×4032`) | **~60 MB/s** | ~76 MB/s | ~111 MB/s | ~148 MB/s | Low borderline ✅ (V90 recommended) |

### 3.3 True `.cube` 3D Photo LUT (`features/photo/photo_lut/` + `tools/cube2zlut.py`)
- **Compact Format**: `cube2zlut.py` converts any Adobe `.cube` (`17³`/`33³`/`65³`) to a 17³ **YCbCr→YCbCr** table (`14,739 B`), avoiding Z30's 64 MiB `.YF4` overhead. Built-ins: `Cine Teal`, `Kodak Warm`, `B&W High`.
- **Dual-Path Execution**:
  - **Path A (LiveView Preview)**: Reads `DISP1`/`DISP0` NV12 `Y` (`+0x210/+0x214`) + `UV` (`+0x230/+0x234`), evaluates fixed-point trilinear 17³ LUT (2×2 downsampled), paints YUVA422 OSD with sentinel alpha `0xD1` + 4×4 center menu-open guard.
  - **Path B (Still JPEG Pre-Encode Bake)**: `HookSpec(stage="before")` on `0x40C9C89C` & `0x40C9C8E4` (`BL 0x40C0D800`). Inspects `JPEG_0` (`0x15E20000`) / `JPEG_1` (`0x15E21000`), validates Image Bank DRAM bounds, deduplicates `(y_pa, uv_pa)` against preflight passes, grades NV16 in-place, and cleans D-cache (`dc cvac` + `dsb sy`).

### 3.4 False Color (`features/display/false_color/`)
- Samples LiveView NV12 luma (`Y`) from `DISP1` (`0x15484000`) / `DISP0` (`0x15480000`) at ~10 Hz (2×2 downsampled), maps through 256-entry **ARRI IRE** or **SmallHD IRE** YUV422 LUTs in `.rodata`, and paints via `z52_osd`.
- **3-Layer HUD/Menu Safety**: (1) LiveView direct-input active check (`+0x100 & 3 == 3`), (2) sentinel alpha `0xD0` (never touches Nikon HUD `0xFF`), (3) 4×4 center OSD alpha coverage check (`>= 6` hits `>= 0xF0` pauses overlay and clears `0xD0`).

### 3.5 Custom Shutter Sound (`features/audio/shutter_sound/` + `tools/prepare_wav.py`)
- Overwrites boot-copied 48 kHz 16-bit stereo DRAM buffers `0x0A1C317980` (7,712 B) & `0x0A1C319800` (7,744 B) and redirects non-null runtime slots `0..7` at `0x0A03A587B0` (saving originals in state RAM for exact restore on `Stock` from `.rodata` `0x43E784C8`/`0x43E7A2E8`).
- Executes mandatory per-line D-cache clean (`dc cvac` + `dsb sy`) for `AUDIO_IF` DMA coherency. Built-in presets: `Leica M`, `Mech DSLR`, `Film Click`.

### 3.6 Custom-DISP
- **Native in Z5 II EXPEED 7** (`d16`/`d17`/`g15`/`g16`: Display 1–5, Waveform, Histogram, Virtual Horizon, Grid) — not duplicated.
