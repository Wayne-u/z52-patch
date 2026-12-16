# Z5 II C1.20 Architecture & Feature Reference

Concise technical overview of the WonderLantern-inspired modular architecture, memory map, persistence layout, and verified features for **Nikon Z5 II (C1.20, AArch64 EXPEED 7)**.

---

## 1. Architecture Overview

- **Strict 3-Layer Separation**:
  1. **Target Firmware Catalog (`firmware/z52_c120/`)**: Single source of truth (`package.json`, `symbols.py`, `menu_catalog.py`, `fw_api.h`) — zero feature logic.
  2. **Generic Framework & Pure-RO Runtime (`z52patch/`, `runtime/`)**: Reusable patch tooling (`image`, `linker`, `builder`, `hooks`, `menu_gen`, `wl_patch`) and zero-`.data`/zero-`.bss` runtime services (`z52_gate`, `z52_lv_pipe`, `z52_persist`, `z52_fs`, `z52_lut_io`, `z52_loader`, `z52_menu_kit`, `z52_osd`) — zero feature-specific constants.
  3. **Domain-Grouped Self-Contained Features (`features/`)**: `core/`, `video/`, `display/`, `photo/`, `audio/`, ordered deterministically by `FEATURE_ORDER` in `features/__init__.py` with transitive `requires` and symmetric `conflicts`.
- **Dual Build Modes (Static Preset OR Flash-Once Loader + `SD:/Z52/WL.PATCH`)**:
  - **Static Preset (`--preset default|full`)**: Single-pass AArch64 C build linked into `cave_primary` (`0x408D4000..0x40B7FFFF`, `CAVE_CODE_LIMIT = 0x40B80000`; cold-boot copy boundary `CAVE_COPY_END = 0x40BF0000` so the tail DRAM pool is zero-initialized on cold boot).
  - **Flash-Once Loader (`--build-loader` + `--build-patch`)**: Uses Z5 II C1.20's stock **Dual-View W^X MMU alias** (`VA_EXEC=0x40900000..0x40B7FFFF` ROX ↔ `VA_RW=0x0A16300000..0x0A1657FFFF` RW-, zero MMU hacks, zero relocations). Resident loader (`0x408D4000..0x408FFFFF`, 176 KB, boundary `0x41158498 -> 0x40900000`) provides pure-RO `z52_fs`, **18 fixed trampolines (`slots 0..17`)**, `runtime/z52_fwver.c` Firmware Version page (`0x2ED`) bottom status badge (`[WL]` / `[CF]`), `WL52` 64B header + IEEE CRC32 + `.rodata` `z52_loader_id_const` enforcement (`BAD_ID` guard, current `loader_id = 0x1867c68e`), `dc cvau` + `ic ialluis` SMP cache sync, and `z52_loader_api_t` (ABI v1). `WL.PATCH` carries `z52_lv_pipe.c` + Slot 10 (`lv_disp_submit`, total 32 dynamic hooks in `full`). Removing `Z52/WL.PATCH` or placing `Z52/WL.SKIP` boots 100% stock UI (only showing `[WL] Loader v1 (No Patch)` / `(WL.SKIP)` on `0x2ED`).
- **RW State & Zero-Heap Shared DRAM Memory Map (`0x0A16580000..0x0A165FFFFF`)**:
  - `0x0A16580000..0x0A1659FFFF` (128 KB): `WL.PATCH` `.data` + `.bss` safe arena (`WL_DATA_SAFE_LIMIT = 0x20000`, protecting the LUT pool while leaving loader ABI `Z52_WL_DATA_MAX = 0x60000` unchanged).
  - `0x0A165A0000..0x0A165DFFFF` (256 KB): **Shared Zero-Heap DRAM LUT Pool** (`runtime/z52_lut_io.h`):
    - `0x0A165A0000..0x0A165BFFFF` (128 KB): Photo 3D LUT Slots 1..8 (`stride 0x4000`, `14,739 B` each)
    - `0x0A165C0000..0x0A165DBFFF` (112 KB): Video Log LUT Slots 2..8 (`stride 0x4000`, `14,739 B` each)
    - `0x0A165DC000..0x0A165DFFFF` (16 KB): Shared `.ZLUT` read scratch + 4B atomic try-lock at `0x0A165DFFFC`
  - `0x0A165E0000..0x0A165EEFFF` (60 KB): QEMU single-file `"QSD1"` staging mailbox (`0x0A165E0000`, overflow payloads at `0x0A18000000`).
  - `0x0A165EF000..0x0A165EFFFF` (4 KB): QEMU multi-file `"QSD2"` VFS directory (`2,112 B`: 64B header + `32 x 64B` entries; payloads at `0x0A18200000+`).
  - `0x0A165F0000..0x0A165FEFFF` (60 KB): Core state RAM (`+0x00..+0xFF`, including 64B `lv` control block at `+0xC0..+0xFF`) + `RamAllocator` feature slots (including `core/gate` 33,024 B L1D-cached `fast_lut[16][16][32]` + guard; top 4 KB `0x0A165FF000..0x0A165FFFFF` strictly reserved for `LOADER_RAM_VA`).
- **Build-Time Shared Hook Bus (`z52patch/hooks.py`)**:
  - Features declare `HookSpec(target_va, orig_callee, fn, stage="before"|"after", priority=50)` (validated for `orig_callee`, `priority`, and `MAX_SUBS` in both static builds and `--build-patch`).
  - Multiple subscribers on the same BL call site compile into one AArch64 trampoline saving `x0..x7`, running `before` chains, calling the stock callee, and running `after` chains.
- **Native 5-Target / 4-Domain-Isolated Menu Framework (`z52patch/menu_gen.py` + `runtime/z52_menu_kit.c`)**:
  - Declarative `MenuItemSpec(target="photo"|"video"|"custom"|"camera_sounds"|"setup", kind="choice"|"toggle")` supports up to **`MENU_MAX_OPTIONS = 9`** options (dynamic text slots `271..279`; `TextSlotAllocator` pool `280..299`) plus optional `on_open_fn`, `get_option_label_fn`, and `get_short_label_fn` callbacks for live SD-imported labels.
  - Each parent domain uses its own isolated leaf sub-page (`Photo 0x01A -> 0x0BC`, `Video 0x105 -> 0x114`, `Custom 0x18A -> 0x23F`, `Setup/Camera sounds 0x297/0x2D5 -> 0x2D7`) so the left sidebar icon never cross-talks.
  - In `WL.PATCH` mode, `z52_menu_kit.c` and the generated menu tables compile directly into the patch and apply via `RuntimeDataPatcher`.
- **Safety Invariants**: `z52patch/crypto.py`, `package.py`, and `verify.py` (`verify_package_pair`, `.DO_NOT_FLASH` default) are strictly isolated; `z52_gate` boots `INERT` by default and restores stock state cleanly on `disarm`.

---

## 2. Shared Dual-Word SNOR Persistence Map (`runtime/z52_persist.h`)

Both words use Nikon 1-byte-in-4-byte settings items with identical protection: bits `0..7` stock untouched, bits `8..23` 16-bit patch payload (`bits 13..15` magic `0xA000`, `bits 0..12` 13-bit payload), bits `24..31` CRC-8 (poly `0x07`).

### Word 1: Item `0x0F0B` (`FW_PERSIST_WORD_VA = 0x0A03EA2374`)

| Payload Bits | Macro Prefix | Feature | Values |
| --- | --- | --- | --- |
| `0..1` | `Z52_PERSIST_FC_*` | `false_color` | `0=OFF, 1=ARRI IRE, 2=SmallHD` |
| `2..3` | `Z52_PERSIST_SHUTTER_*` | `shutter_sound` | `0=Stock, 1=Leica M, 2=Mech DSLR, 3=Film Click` |
| `4..5` | `Z52_PERSIST_LUT_*` | *(legacy Photo LUT)* | Retained read-only for 1-time migration into Word 2 |
| `6..7` | `Z52_PERSIST_NRAW_TIER_*` | `nraw_opengate` | `0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0` |
| `8..9` | `Z52_PERSIST_LOG_*` | `log` | `0=N-Log, 1=S-Log3, 2=Log3G10` |
| `10..11` | `Z52_PERSIST_OPENGATE_*` | `nraw_opengate` | `0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG` |
| `12` | *(reserved)* | — | Spare |

### Word 2: Item `0x0F20` (`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`, `static inline` — zero loader reflash)

| Payload Bits | Macro Prefix | Feature | Values |
| --- | --- | --- | --- |
| `0..3` | `Z52_PERSIST2_PHOTO_LUT_*` | `photo_lut` | `0=OFF, 1..8=Slot 1..8` |
| `4..7` | `Z52_PERSIST2_LOG_LUT_*` | `log_lut` | `0=OFF, 1=Rec.709, 2..8=Slot 2..8` |
| `8..12` | *(reserved)* | — | 5 spare bits |

---

## 3. Feature Technical Summary

### 3.1 Multi-Log (`features/video/log/`) & 8-Slot Video Log Monitor LUT (`features/video/log_lut/`)
- **Multi-Log (`Log settings`, Video `0x105 -> 0x114`)**: Swaps writable `.data` ISP N-Log pipeline (`M1`, `RGB15`, `NLG12`, `M2`, `CPXS`), **both `IX=0` and `IX=1`** LCD/EVF View Assist matrices/Curve B tables (`0x0A02810C78..CD7`, `0x0A02811D38..F37`) + cache invalidation byte (`0x0A02F8DFA1`), and NCTG metadata tags (`0x0A02987DB0` / `0x0A02988770`) for **N-Log / S-Log3 / Log3G10** (`ram_bytes = 3584`).
- **8-Slot Video Log Monitor LUT (`Video Log LUT`, Video `0x105 -> 0x114`)**:
  - **9 Options**: `OFF` + **Slot 1 built-in `1: Rec.709`** (auto-switches between `slot1_rec709.h` for N-Log, ACES 1.3 gamut-compressed `slot1_slog3_rec709.h` for S-Log3, and `slot1_log3g10_rec709.h` for Log3G10) + **Slots 2..8 user-importable** (`Z52/LUTS/VIDEO/LUT02..08.ZLUT`, FAT32 `.ZLT`/`~1.ZLU`/`.ZLU`, plus legacy `Z52/LUTS/LOG_LUT.ZLUT` fallback on Slot 2; works in any Video mode, Log or SDR). Empty Slots 2..8 display `<k>: Empty` and pass through cleanly.
  - **Fast NV12 LiveView Pipeline**: Runs frame-synchronously inside `runtime/z52_lv_pipe.c` on the Display Driver NV12/NV16 submit hook (`0x402D5C28 -> 0x402D9094`, zero Format 6 OSD conflicts, 32 KB L1D `fast_lut` cache), automatically disables Nikon `g14` View Assist (`fw_prop_set(0x040018C6u, 0u)`) on pick to prevent double-LUT stacking, persists active slot in **SNOR Word 2 (`0x0F20`)**, and yields cleanly to False Color when both are active.

### 3.2 4K/6K OpenGate & Low-Bitrate N-RAW (`features/video/nraw_opengate/`)
- **Native Menu Integration**: Extends stock `Video file type (0x111)` (unhiding/renaming `0x2FE1` to `N-RAW 12-bit 3:2 (NEV)`) and `Frame size/frame rate (0x113)` (exposing FX 6K `0x305E..0x3060` + FX 4K `0x3063..0x3065` with dynamic 16:9 / 3:2 labels and `0x06A2` subtitle), plus `Video quality (N-RAW)` (`0x114`).
- **TENC, Geometry, `.data` `og_sync` & Metadata Runtime Pipeline**:
  - Modifies index `7` (stock Normal `15` = 1.5 bpp) in writable `.data` tables `0x0A02AF52C0` & `0x0A02AF5310` (restoring each table from its own backup), swaps/restores `.data` `og_sync` tables (13 halfwords + 2×16 B blocks covering `FW_OG_REC6_VA`, `FW_OG_REC4_VA`, `FW_OG_BLOCK_OPEN_VA`, `FW_OG_RAW_ROWS_VA`, etc.), updates FX 4K `.data` mode dims (`0x0A02996190`), and gates all mutations strictly on `FW_VIDEO_FILE_TYPE_VA (0x0A03EA2360) == 6` (or `force_apply`).
  - **29 BL Hook Subscriptions (15 sites, loader slots `2..9` & `11..17`)**: Captures output buffer pointer `x1` in `before` and patches rate row (`0x40D218C0`), active sensor geometry (`0x4103E994`, 3 sites including `0x4103ECDC`), coded geometry (`0x4103E934`, 3 sites), reduced geometry (`0x4103E8C0`, 5 sites), and capture plan (`0x4103B3BC -> 0x4103D000`) in `after`.
  - **4 NCTG Metadata Wrappers**: Swaps `.data` pointers for width (`0x0A02987CB0` → `[a1 + 0xA4]`), height (`0x0A02987CF0` → `[a1 + 0xA6]`), proxy (`0x0A02988070` → `[a1 + 0x102/0x104]`), and crop (`0x0A02988670` → `[a1 + 0x336..0x344]`), writing exclusively to output record `a1` when `file_class == 6`.
- **V60 SD Card (60 MB/s = 480 Mbps) Bitrate Matrix (24p nominal)**:

| Format (Active) | Low (0.8 bpp) | Basic (1.0 bpp) | Normal (1.5 bpp) | Fine (2.0 bpp) | Strict V60 (≤60 MB/s) |
| --- | ---: | ---: | ---: | ---: | --- |
| **4K 16:9** (`4032×2268`) | ~25 MB/s | ~31 MB/s | ~45 MB/s | ~59 MB/s | All 4 tiers ✅ |
| **4K 3:2 OG** (`4032×2688`) | **~28 MB/s** | **~36 MB/s** | **~53 MB/s** | ~69 MB/s | Low / Basic / Normal ✅ |
| **6K 16:9** (`6048×3402`) | **~53 MB/s** | ~66 MB/s | ~97 MB/s | ~128 MB/s | Low ✅ (Basic needs fast V60/V90) |
| **6K 3:2 OG** (`6048×4032`) | **~60 MB/s** | ~76 MB/s | ~111 MB/s | ~148 MB/s | Low borderline ✅ (V90 recommended) |

### 3.3 8-Slot True `.cube` / `.ZLUT v2` 3D Photo LUT (`features/photo/photo_lut/` + `tools/cube2zlut.py`)
- **Compact `.ZLUT v2` Container**: `cube2zlut.py` converts any Adobe `.cube` (`17³`/`33³`/`65³`) into a 17³ **YCbCr→YCbCr** binary (`64 B` v2 header with IEEE CRC32 + `name[32]` + `short_name[8]` + `14,739 B` table = **`14,803 B`**, backward-compatible with v1 `14,755 B`).
- **8 Customizable Slots (`Photo 3D LUT`, Photo `0x01A -> 0x0BC`)**:
  - `OFF` + Slots 1..8 loaded from `Z52/LUTS/PHOTO/LUT01..08.ZLUT` (FAT32 `.ZLT`/`~1.ZLU` + QEMU `QSD2`) into the shared 256 KB DRAM pool.
  - Slots 1..3 keep `Cine Teal`, `Kodak Warm`, `B&W High` as **overridable fallbacks** when absent; Slots 4..8 default to `<k>: (Empty)` and pass through cleanly until imported. Corrupt/bad-CRC files increment `load_errors` without clobbering live slots.
  - Persists active slot (`0..8`) in **SNOR Word 2 (`0x0F20`)** with one-time legacy migration from Word 1 (`0x0F0B`).
- **Dual-Path Execution**:
  - **Path A (LiveView Preview — Native NV12/NV16 Display Pipeline)**: Runs frame-synchronously inside `runtime/z52_lv_pipe.c` at `0x402D5C28 -> 0x402D9094` using the 32 KB L1D-cached `16×16×32` `fast_lut` (rebuilt lazily on LUT/slot change) + inline Y lerp (~20 FPS in QEMU, zero Format 6 OSD overhead or HUD interference, 4-point pixel fingerprint prevents double-grading paused frames).
  - **Path B (Still JPEG Pre-Encode Bake)**: `HookSpec(stage="before")` on `0x40C9C89C` & `0x40C9C8E4` (`BL 0x40C0D800`). Inspects `JPEG_0` (`0x15E20000`) / `JPEG_1` (`0x15E21000`), validates non-overlapping Image Bank / OS DRAM planes, deduplicates same-shot preflight passes with TTL/LiveView/mode/rescan reset so consecutive shots reusing the same NV16 PA always bake, runs `z52_dcache_inv_range` before & `z52_dcache_clean_inv_range` after in-place NV16 17³ full trilinear grading.

### 3.4 False Color (`features/display/false_color/`)
- Placed in **Custom Settings `g Video` (`0x18A -> 0x23F`)** right below `g12 Zebra pattern` (relocating hidden stock `g`-category row `0x344E` and hiding left badge `0x4B1D`).
- Runs frame-synchronously inside `runtime/z52_lv_pipe.c` (`0x402D5C28 -> 0x402D9094`) directly on the LiveView NV12/NV16 `Y/UV` planes via 256-entry **ARRI IRE** or **SmallHD IRE** `{Y0, Y1, U, V}` tables in `.rodata` (~14 FPS in QEMU, zero Format 6 OSD writes, never touches Nikon HUD/menu overlays). Takes priority over Video Log LUT when both are enabled.

### 3.5 Custom Shutter Sound (`features/audio/shutter_sound/` + `tools/prepare_wav.py`)
- Placed in **Setup → Camera sounds (`0x2D5 -> 0x2D7`)** (preserving Setup `Firmware version` untouched).
- Overwrites boot-copied 48 kHz 16-bit stereo DRAM buffers `0x0A1C317980` (7,712 B, `sound_id 8`) & `0x0A1C319800` (7,744 B, `sound_id 9`) and redirects non-null runtime shutter slots `0..7` at `0x0A03A587B0` (disassembly-verified shutter volume group `0x40E2F798`; leaves non-shutter warning tone `sound_id 26` at `0x0A1C31B680` untouched).
- **Boot-Order Race & Integrity Protection**: Uses per-slot lazy backup bitmask (`bits 0..7`, latching each slot only once Audio Manager `0x40E31958` populates non-zero `ptr`/`byte_len`) plus periodic verification (`Z52_SHUTTER_VERIFY_DIV = 16`) that automatically re-applies if late Audio Manager init overwrites DRAM/slots. Cleans D-cache (`dc cvac` + `dsb sy`) for `AUDIO_IF` DMA coherency. Built-in presets: `Leica M`, `Mech DSLR`, `Film Click`.

### 3.6 Custom-DISP
- **Native in Z5 II EXPEED 7** (`d16`/`d17`/`g15`/`g16`: Display 1–5, Waveform, Histogram, Virtual Horizon, Grid) — not duplicated.
