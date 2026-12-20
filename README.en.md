<div align="center">

# Nikon Z5 II C1.20 Custom Firmware Toolchain

[简体中文](README.md) · English

**An open-source toolkit for firmware research and AArch64 patch development on the Nikon Z5 II C1.20**

Build **a standalone static firmware image** or pair **resident Loader v2 (ABI v2)** with **a dynamic patch on an SD card**.

[![Target](https://img.shields.io/badge/Target-Nikon%20Z5%20II%20C1.20-007ACC?style=flat-square)](#)
[![Arch](https://img.shields.io/badge/Arch-AArch64%20EXPEED%207-4B5563?style=flat-square)](#)
[![Runtime](https://img.shields.io/badge/Patch-Pure--RO%20(data%3D0%2C%20bss%3D0)-16A34A?style=flat-square)](#)
[![Project](https://img.shields.io/badge/Nature-Non--Profit%20%2F%20Research-EA580C?style=flat-square)](#nonprofit-status-and-disclaimer)

[Features](#features) · [Quick start](#quick-start) · [Build modes](#build-modes) · [Camera menus](#camera-menus) · [Feature status](docs/FEATURE_STATUS.md) · [Documentation](docs/README.md) · [Development guidelines](AGENTS.md)

</div>

---

> [!WARNING]
> **For research and education only. Use at your own risk.**
> - The repository excludes Nikon firmware, keys, private dumps and copyrighted assets. You must obtain all original materials legally.
> - Keep the default `.DO_NOT_FLASH` suffix on firmware packages. QEMU can boot the EXPEED 7 MAIN image (`.bi`) directly. Package verification checks the file structure only. **It cannot guarantee that flashing is safe.**
> - In dynamic mode, the camera's Loader and `WL.PATCH` must have identical `loader_id` values. If the Loader ABI or slot table changes, you must reflash the matching `eg2270_loader.bi`.

---

## Features

The `full` preset includes all ten modules below. See [feature status](docs/FEATURE_STATUS.md) for verification results and hardware limits.

| Area | Feature | How it works |
| --- | --- | --- |
| Deployment | **Resident Loader v2 and SD patch** | Flash the Loader once, then load `SD:/Z52/WL.PATCH` with a matching `loader_id`. The camera retains stock behavior if the card or patch is missing, validation fails or `WL.SKIP` is present. |
| Core | **Startup and persistence (`gate`)** | Controls startup, clears state on warm wake, saves settings across power cycles using multi-word SNOR persistence (Words 1–3, including photo mist/grain and photo LUT strength), reports status on the firmware version page (`0x2ED`) and caches Live View frames. |
| Recording | **Multi-Log (`log`)** | Adds **S-Log3** and **Log3G10** alongside N-Log. Calibration used a 40-patch color chart and ΔE00. |
| Monitoring | **Eight video LUT slots (`log_lut`)** | Built-in Rec.709 plus SD slots `2–8` (`.ZLUT v3`). DISP uses Mode-1 for Log and Mode-0 for SDR with no in-camera fitting. |
| Video | **N-RAW OpenGate (`nraw_opengate`)** | Enables FX `6K` and `4K` in `3:2` OpenGate and `16:9` at `24p`, `25p` or `30p`. Includes four bitrate settings (`Normal`, `Basic`, `Low`, `Fine`), compatible settings storage and MP4 proxy sample aspect ratio (SAR) correction to `27:32`. |
| Photo color | **Eight photo 3D LUT slots (`photo_lut`)** | Built-in `Cine Teal`, `Kodak Warm` and `B&W High` in slots `1–3`; SD slots `1–8` use `17³` `.ZPLUT v4` files and can override the built-ins. Hardware `MIPU_LV` preview and still `MIPU 2A` grading (zero on-camera fitting) support `25%`/`50%`/`75%`/`100%` strength, automatic `Neutral`/`Flat` base handling and the HUD `[PC] LUT` icon. |
| Photo effects | **Mist and film grain (`photo_fx`)** | White/Black Mist (`1/4`, `1/2`, `1`) and Film Grain (Fuji 400 / HP5, `Low`/`Med`/`High`). Retained-frame Live View preview on slots 53/17, a 16-pixel NEON kernel and single-shot JPEG pre-encode. OSD badges `(MIST)`/`(GRN)`/`(M+G)` sit below Assist. HSFC+ C15/C30 automatically bypass preview, badge and JPEG, then resume in other release modes. |
| Bursts | **RAW pre-release capture (`raw_precapture`)** | Captures HE `RAW+NORMAL` or `RAW` without recompression in `C15` and `C30`. Uses the camera's image quality, release mode and `d3` timing controls. |
| Exposure | **Live View false color (`false_color`)** | Renders `ARRI IRE` or `SmallHD IRE` at 60 fps and pauses the video monitoring LUT while active. |
| Audio | **Electronic shutter sounds (`shutter_sound`)** | Three 48 kHz, 16-bit stereo presets include `Leica M`, `Mech DSLR` and `Film Click`. Silent mode disables the control. |
| Interface | **Chinese UI and Live View HUD (`ui_zh` / HUD)** | Static builds support Simplified Chinese and English ASCII font fixes through `ui_zh`. The HUD shows `6K`/`4K` OpenGate icons, `S·LOG3`/`LOG3G10` names, `(FC)`/`(LUT)` badges and the `[PC] LUT` Picture Control icon. |

> [!NOTE]
> **Known limits.** MP4 proxy correction changes only the SAR in the H.264 SPS. Encoded resolution stays at `1920×1080`. RAW pre-release capture requires HE compression. Long C30 RAW+JPEG bursts can outpace SD writes. Photo mist/film grain pause Live View preview and badges in HSFC+ C15/C30 (JPEG is bypassed as well) and resume in other release modes. FX 6K60 and 4K60 are unsupported. See [feature status](docs/FEATURE_STATUS.md) for hardware limits and planned work.

---

## Quick start

Run commands from the repository root. Install Python 3, `cryptography`, `clang` with `aarch64-none-elf` support, `llvm-objdump-21` and `llvm-readelf-21`. Keep the original materials locally as read-only inputs in `origin_bin/Z5_2_0120.bin`, `unpacked_z52/` and `keys_backup/`. Never commit or share keys, original images or private dumps.

```bash
python3 patch.py --list
python3 patch.py --preset full --dry-run
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

| Preset | Modules | Purpose |
| --- | --- | --- |
| `base` | `gate` | Startup controls, persistence, version page and Live View frame handling |
| `log` | `base` + `log` | Multi-Log recording with N-Log, S-Log3 and Log3G10 |
| `default` | `log` + `ui_zh` | Adds Simplified Chinese and font fixes in static builds only |
| `full` | All ten modules | `gate`, `log`, `false_color`, `log_lut`, `ui_zh`, `shutter_sound`, `photo_lut`, `photo_fx`, `nraw_opengate`, `raw_precapture` |

To check one module, run `python3 patch.py --features log_lut --dry-run`. The resolver adds `gate` and `log` and checks RAM allocations and image edit ranges.

---

## Build modes

| Scenario | Build | Archive together |
| --- | --- | --- |
| Debug in QEMU or modify stock read-only tables with `ui_zh` | Static (`--preset full`) | `eg2270_full.bi`, encrypted package with `.DO_NOT_FLASH` and `manifest.json` |
| Deploy Loader v2 for the first time or change its slot table or ABI | Run `--build-loader`, then `--build-patch` | `eg2270_loader.bi`, `loader_manifest.json` and `Z52/WL.PATCH` |
| Update dynamic features with a matching Loader already installed | Run `--build-patch` with the installed version's `--loader-manifest` | Original `loader_manifest.json`, new `Z52/WL.PATCH` and `gen/` |

> [!TIP]
> The `full` preset depends on the build mode. In dynamic mode, `gate` lives in the Loader. Installing `ui_zh` requires changes to read-only font and pointer tables, beyond what an SD patch can do. See the [build process](docs/ARCHITECTURE.md#从构建命令到相机启动).

**1. Static firmware** — QEMU can boot the resulting MAIN image at `build/full/eg2270_full.bi`.

```bash
python3 patch.py --preset full --out-dir build/full
```

**2. Loader v2 and dynamic patch** — The builder validates the Loader manifest before writing `WL.PATCH`.

```bash
python3 patch.py --build-loader --out-dir build/loader
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_card
```

- **Pairing and fallback.** The Loader rejects a mismatched `loader_id` or invalid CRC. A missing card or file, failed validation or the presence of `Z52/WL.SKIP` restores stock behavior. The Loader also recognizes FAT32 short names `WL~1.PAT` / `WL.PAT` and `WL~1.SKI` / `WL.SKI`.
- **Keep previous manifests.** Never overwrite the `loader_manifest.json` for the installed Loader. The builder can only verify the supplied manifest. It cannot read the camera directly.

### SD card layout

```text
Z52/
├── WL.PATCH                Dynamic patch matching the installed Loader v2 loader_id
├── WL.SKIP                 Optional. Bypass the patch while keeping the Loader installed
└── LUTS/
    ├── PHOTO/LUT01.ZPLUT   Photo slots 1–8 (.ZPLUT v4; override built-ins 1–3 or fill 4–8)
    └── VIDEO/LUT02.ZLUT    Video monitoring slots 2–8 (.ZLUT v3)
```

### Disable or roll back a patch

1. If you used 6K or OpenGate N-RAW, switch back to standard FX 4K 16:9 before shutdown. See [video startup behavior](docs/reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理).
2. Wait for the card access light to go out, then turn off the camera normally. Never remove the card or disconnect power during a write.
3. Place `Z52/WL.SKIP` (short name `WL~1.SKI`) on the card and power on. The firmware version page shows `Loader v2 (WL.SKIP)` when all dynamic features are disabled and stock behavior is active. To disable just one module, use a `WL.PATCH` that omits it and matches the installed `loader_id`.
4. Restoring an earlier resident Loader or stock firmware requires reflashing the corresponding package. Replacing `WL.PATCH` alone cannot restore it.

---

## Camera menus

| Menu path | Options and behavior |
| --- | --- |
| Photo shooting → `Photo LUT` | `OFF` or slots `1–8`. Slots `1–3` include `Cine Teal`, `Kodak Warm` and `B&W High`; external `.ZPLUT v4` files can override them. Slots `4–8` use SD card files. |
| Photo shooting → `LUT strength` | `25%`, `50%`, `75%`, `100%` (saved in SNOR Word 3). |
| Photo shooting → `Mist filter` | Two-row panel: `Type` cycles `OFF`/`White`/`Black`; `Strength` cycles `1/4`, `1/2`, `1`. Preview and JPEG share the strength values; C15/C30 hides the preview and badge. |
| Photo shooting → `Film grain` | Two-row panel: `Style` cycles `OFF`/`Fuji 400`/`HP5`; `Strength` cycles `Low`/`Med`/`High`. Dynamic grain preview changes seed per frame; C15/C30 hides the preview and badge. |
| Photo shooting → Image quality, release mode `C15`/`C30` and `d3` | Use the existing menus. Select `RAW+NORMAL`, `RAW` or `NORMAL` in C15/C30 and set the pre-release duration with d3. |
| Video recording → `Log settings` | `N-Log`, `S-Log3`, `Log3G10` |
| Video recording → `Video Log LUT` | `OFF`, built-in `Rec.709` in slot `1` or SD slots `2–8`. Works in Log and SDR. False color pauses the LUT. |
| Video recording → `False color` | `OFF`, `ARRI IRE`, `SmallHD IRE` |
| Video file type → `N-RAW` → Frame size/frame rate | FX `6K`/`4K`, `3:2` or `16:9`, at `30p`/`25p`/`24p` |
| Video recording → `Video quality (N-RAW)` | `Normal`, `Basic`, `Low`, `Fine`. See [estimated write rates](docs/reference/SENSOR_VIDEO.md#n-raw-四档写入量估算). |
| Setup → Camera sounds → `Shutter sound` | `Stock`, `Leica M`, `Mech DSLR`, `Film Click`. Unavailable in silent mode. |
| Setup → Firmware version | The fourth line from the bottom shows `WL` with status such as `Loader v2 + Patch OK (<T>T/<H>H)`, or `CF` for static builds. |

---

## Prepare LUTs and shutter sounds

Photo slots `1–8` use `17³` `.ZPLUT v4` files (3,264 bytes) with four host-fitted MIPU 2A hardware grades from the original `.cube`. Video slots `2–8` use `17³` `.ZLUT v3` files (15,251 bytes) with a 448-byte DISP hardware parameter block. The camera performs no fitting. Pass the SD card root or a staging directory to `-o`. The tool creates the subdirectories.

```bash
# Photo 3D LUT (slots 1–8)
python3 tools/cube2zlut.py film.cube --kind photo --slot 4 \
  --title "Portra 400" --short-name Prt400 -o build/sd_card

# Video monitoring LUT (slots 2–8)
python3 tools/cube2zlut.py cine.cube --kind video --slot 2 --input-log slog3 \
  --title "Film Look" --short-name FILM -o build/sd_card

# Inspect the LUT header, CRC and embedded parameters (photo or video)
python3 tools/cube2zlut.py --inspect build/sd_card/Z52/LUTS/PHOTO/LUT01.ZPLUT

# Convert a shutter sound to a 48 kHz, 16-bit stereo C header
python3 tools/prepare_wav.py input.wav --out-header custom_shutter.h
```

The LUT reader falls back to `.ZLT`, `~1.ZLU` and `.ZLU` short names. To regenerate built-in assets, use `python3 tools/prepare_wav.py --gen-builtin` and `python3 tools/cube2zlut.py --gen-builtin`. **These commands overwrite embedded source tables.** Write test LUTs to a separate temporary directory.

---

## Repository layout

On the host, Python reads the original image, resolves dependencies, generates C code and trampolines, then packages and verifies the output. On the camera, read-only AArch64 code (`data=0 B, bss=0 B`) handles startup, menus, hardware drivers and callbacks at stock call sites.

<details>
<summary>Show the directory tree</summary>

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                        Build static images, Loader v2 and dynamic WL.PATCH files
├── firmware/z52_c120/              Layer 1. Z5 II C1.20 constants and addresses
│   ├── package.json                Original package fingerprint, five members and segment offsets
│   ├── symbols.py / fw_api.h       Stock functions, data and hooks shared by Python and C
│   ├── loader_slots.py             Sparse Loader v2 logical slot table
│   ├── menu_catalog.py             Stock pages, row templates, event callbacks and subpages
│   ├── z52_og_addrs.h / .py        N-RAW plan, geometry and bitrate table addresses
│   └── z52_*_addrs.h               MMU, DISP, MIPU_LV and stills (z52_still_addrs.h) layouts
├── z52patch/                       Layer 2. Target-independent host builder
│   ├── image.py / builder.py       VA/offset conversion, original value checks, code caves and RamAllocator
│   ├── hooks.py / menu_gen.py      Static trampolines (including b_cond_skip), menus and event tables
│   ├── linker.py / wl_patch.py     Read-only AArch64 linking, Loader v2 ABI, H1 pairing and atomic publication
│   └── crypto.py / package.py / verify.py   Unpacking, repacking and independent verification
├── runtime/                        Layer 2. Read-only camera services without libc or libm
│   ├── z52_gate.c / z52_loader.c   Startup gate, warm wake reset, periodic scheduling and Loader v2
│   ├── z52_ram.h / z52_mem.h       64 KiB state layout, DMA write-back aliases and cache maintenance
│   ├── z52_menu_kit.c / z52_fwver.c   Native menus across domains and firmware version page (0x2ED)
│   ├── z52_persist.c / z52_fs.c / z52_lut_io.c   Multi-word SNOR persistence (Words 1–3) and SD/LUT reads
│   └── z52_disp_va.c / z52_isp_mipu.c / z52_lv_pipe.c / z52_still.c   Display, Live View and still capture drivers
├── features/                       Layer 3. Ten modules without raw addresses or cross-feature includes
│   ├── __init__.py                 ALL_FEATURES, PRESETS, conflict and dependency resolution
│   ├── core/                       gate, ui_zh
│   ├── video/                      log, log_lut, nraw_opengate
│   ├── photo/                      photo_lut, photo_fx, raw_precapture
│   ├── display/                    false_color
│   └── audio/                      shutter_sound
├── tests/                          Host unit tests, Unicorn code slices and C fault injection tests
├── tools/                          selftest, z52_ctl, color charts, color evaluation, audio and ZLUT tools
├── qemu/                           Emulator patches, synthetic SNOR, NAND setup and launch scripts
├── docs/                           Documentation index in docs/README.md
└── build/                          Local images, patches, manifests and intermediate files
```

</details>

Before changing a feature, read the [development guidelines](AGENTS.md) and [architecture](docs/ARCHITECTURE.md). For a short example, follow the [false color declaration](features/display/false_color/feature.py) through its [callback](features/display/false_color/false_color.c) to the [Live View driver](runtime/z52_lv_pipe.c). For troubleshooting, start with [common symptoms](docs/PITFALLS.md#按现象排查).

---

## Related projects

[WonderLantern](https://github.com/WonderLantern/wonder-lantern-z30) · [z63patch](https://github.com/RdWing/z63patch) · [NikonFirmwarePatch](https://github.com/XinmiaoZhao/NikonFirmwarePatch) · [Z63-Ultra](https://github.com/J-X-C-Z/Z63-Ultra)

---

## Nonprofit status and disclaimer

This personal, nonprofit open-source research project shares techniques for camera firmware reverse engineering and systems development.

- **Nonprofit.** All code and documentation are freely available. The project sells no firmware, flashing packages or paid unlock services.
- **No warranty or liability.** The project is provided **AS IS**. The author accepts no liability for direct or indirect losses arising from using, modifying, building or flashing these materials, including camera damage, bricking, data loss, failed shoots and loss of warranty. You assume all risks and consequences.
- **Trademarks.** This project is independent of Nikon Corporation. Nikon, EXPEED, N-Log, N-RAW and other trademarks belong to their respective owners.

---

## Voluntary donations

If this project has helped you, you can support ongoing development and maintenance by buying me a coffee. **Donations primarily cover everyday development expenses such as AI subscriptions.**

> Donations are entirely optional. They create no service commitment, commercial transaction or after-sales warranty. All open-source materials remain freely available to everyone.

<div align="center">
  <img src="docs/assets/donate_alipay.jpg" alt="Alipay donation QR code" width="260" />
  <br />
  <sub>Scan with Alipay to donate. Thank you for supporting open-source research.</sub>
</div>
