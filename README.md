# Nikon Z5 II C1.20 自制固件工具链

为 Nikon Z5 II C1.20 构建 AArch64 补丁，支持**一体化静态固件**和**常驻 Loader v2（ABI v2）加 SD 卡动态补丁**两种模式。提供原生菜单扩展、Multi-Log 录制曲线、8 槽拍照与视频 LUT（`.ZLUT v1/v2/v3`）、实时取景伪色、自定义电子快门音，以及实验性 N-RAW OpenGate 与零重压缩 C15/C30 RAW 预拍。

> [!WARNING]
> **仅供研究。** 默认固件包保留 `.DO_NOT_FLASH` 后缀。`.bi` 为 EXPEED 7 MAIN 镜像，可直接用于无头/交互 QEMU 验证。打包校验通过仅表示文件结构与预期一致，不构成刷机安全保证。**当前主干已升级至 Loader v2（`abi_version=2`，`loader_id=0xf8804223`），与旧版 v1 及旧 ID 互拒，部署动态模式须重刷匹配的 `eg2270_loader.bi` 并同步替换 `SD:/Z52/WL.PATCH`。**

[功能清单与路线图](docs/FEATURE_STATUS.md) · [文档索引](docs/README.md) · [架构说明](docs/FEATURES_AND_ARCH.md) · [测试与排障](docs/DEV_TESTING_AND_PITFALLS.md) · [开发规范](AGENTS.md)

## 从哪里读起

仓库分为电脑端与相机端两部分。电脑端 Python 解析只读原厂镜像、解析功能依赖、生成 C 代码与跳板并打包校验；相机端纯只读 AArch64 代码（`data=0 B, bss=0 B`）负责启动门控、菜单交互、硬件驱动与原厂调用点回调。

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       构建入口：静态固件、Loader v2、动态 WL.PATCH
├── firmware/z52_c120/             第一层：Z5 II C1.20 目标数据（纯目标常量/地址）
│   ├── package.json               原包指纹、5 成员列表与段偏移
│   ├── symbols.py / fw_api.h      Python 与 C 共用的原厂函数、数据与 73 处挂点
│   ├── loader_slots.py            Loader v2 规范表（73 物理点 → 38 稀疏逻辑槽）
│   ├── menu_catalog.py            原厂菜单页、行模板、事件回调与子页配置
│   ├── z52_og_addrs.h / .py       N-RAW 计划、几何与码率表地址
│   └── z52_*_addrs.h              MMU、DISP、MIPU_LV 与静照（z52_still_addrs.h）布局
├── z52patch/                      第二层：电脑端构建器（目标无关）
│   ├── image.py / builder.py      VA↔偏移转换、原值校验、代码洞与 RamAllocator
│   ├── hooks.py / menu_gen.py     静态跳板（含 b_cond_skip）、菜单与事件表生成
│   ├── linker.py / wl_patch.py    AArch64 Pure-RO 链接、Loader v2 ABI、H1 配对与原子发布
│   └── crypto.py / package.py / verify.py   解包、重打包与独立校验
├── runtime/                       第二层：相机端公共服务（Pure-RO，零 libc/libm）
│   ├── z52_gate.c / z52_loader.c  开机门控、暖唤醒清零、周期调度与 Loader v2
│   ├── z52_ram.h / z52_mem.h      64 KiB 状态分区、DMA WB 别名转换与缓存维护
│   ├── z52_menu_kit.c / z52_fwver.c   多域原生菜单框架与固件版本页（0x2ED）
│   ├── z52_persist.c / z52_fs.c / z52_lut_io.c   双字 SNOR 持久化与 SD/ZLUT 读取
│   └── z52_disp_va.c / z52_isp_mipu.c / z52_lv_pipe.c / z52_still.c   显示、取景与静照驱动
├── features/                      第三层：9 个具体功能策略（禁止裸地址与跨功能包含）
│   ├── __init__.py                ALL_FEATURES、PRESETS 与冲突/依赖解析
│   ├── core/                      gate、ui_zh
│   ├── video/                     log、log_lut、nraw_opengate
│   ├── photo/                     photo_lut、raw_precapture（默认不进 full）
│   ├── display/                   false_color
│   └── audio/                     shutter_sound
├── tests/                         宿主单测、Unicorn 切片与 C 故障注入回归
├── tools/                         selftest、z52_ctl、色卡/色彩评估、音频与 ZLUT 工具
├── qemu/                          仿真器补丁、合成 SNOR、NAND 初始化与启动脚本
├── docs/                          分类技术文档、功能清单（FEATURE_STATUS.md）与研究档案
└── build/                         本地生成的镜像、补丁、manifest 与中间文件
```

- **第一次新增或修改功能**：从[伪色声明](features/display/false_color/feature.py) → [回调](features/display/false_color/false_color.c) → [取景驱动](runtime/z52_lv_pipe.c)读起，再看[架构与状态分配](docs/FEATURES_AND_ARCH.md)。
- **查看全部功能进度与待开发规划**：直接看[功能清单与路线图](docs/FEATURE_STATUS.md)。
- **排查取景、菜单或预拍问题**：先按[现象排查](docs/DEV_TESTING_AND_PITFALLS.md#按现象排查)，再对照[IMX410 与 N-RAW](docs/Z52_IMX410_SENSOR_MODES.md)或[RAW 预拍设计](docs/RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md)。

## 快速开始

从仓库根目录运行。需要 Python 3、`cryptography`、支持 `aarch64-none-elf` 的 `clang` / `llvm-objdump-21` / `llvm-readelf-21`，以及本地只读原厂材料 `origin_bin/Z5_2_0120.bin`、`unpacked_z52/`、`keys_backup/`（切勿提交或分享密钥、原厂镜像与私人转储）。

```bash
python3 patch.py --list
python3 patch.py --preset full --dry-run
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

| 预设 / 组合 | 包含模块 | 说明 |
| --- | --- | --- |
| `base` | `gate` | 核心门控、持久化、版本页与取景帧基础设施 |
| `log` | `base` + `log` | Multi-Log 录制曲线（N-Log / S-Log3 / Log3G10） |
| `default` | `log` + `ui_zh` | 加简体中文界面与字库修正（仅静态构建生效） |
| `full` | 8 个默认模块（除 `raw_precapture` 外全部模块） | 含 `gate`、`log`、`false_color`、`log_lut`、`ui_zh`、`shutter_sound`、`photo_lut`、`nraw_opengate` |
| 实验性 RAW 预拍 | `--preset full --features raw_precapture` | 显式附加第 9 模块 `raw_precapture`（默认排除出 `full`，[旧版实机卡死，修复版待复测](docs/DEV_TESTING_AND_PITFALLS.md#raw-预拍卡死与释放模式键)） |

单模块验证可用 `python3 patch.py --features log_lut --dry-run`，依赖解析器会自动补齐 `gate`、`log` 并校验 RAM 与镜像编辑范围。

## 构建模式

| 场景 | 构建模式 | 必须一起归档的配对文件 |
| --- | --- | --- |
| QEMU 集成调试、启用 `ui_zh` 改写原厂只读表 | 静态一体化（`--preset full`） | `eg2270_full.bi`、加密包（含 `.DO_NOT_FLASH`）、`manifest.json` |
| 首次部署 Loader v2 或变更常驻槽表/ABI | 先 `--build-loader`，再 `--build-patch` | `eg2270_loader.bi`、`loader_manifest.json`、`Z52/WL.PATCH` |
| 机身已是匹配 `loader_id` 的 Loader v2，仅更新动态策略 | 指定已刷入版本的 `--loader-manifest` 重新 `--build-patch` | 原 `loader_manifest.json`、新 `Z52/WL.PATCH` 与 `gen/` |

> 同一个 `full` 预设在动态与静态模式下分工不同：动态模式下 `gate` 常驻于 Loader，`ui_zh` 修改原厂只读字库/指针表，无法仅靠 SD 补丁安装。详见[构建流程](docs/FEATURES_AND_ARCH.md#从构建命令到相机启动)。

**1. 静态一体化固件**（适合 QEMU 直接启动，MAIN 输出至 `build/full/eg2270_full.bi`）：

```bash
python3 patch.py --preset full --out-dir build/full
```

**2. Loader v2 + 动态补丁**（构建前强制执行 H1 `verify_loader_manifest()`，先在临时目录验证再原子写入 `WL.PATCH`）：

```bash
python3 patch.py --build-loader --out-dir build/loader
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_card

# 如需包含实验性 raw_precapture（请用独立输出目录）：
python3 patch.py --build-patch --preset full --features raw_precapture --name full_precap \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_precap
```

- **强配对与安全透传**：Loader v2（`abi_version=2`，`loader_id=0xf8804223`）严格拒收 ABI v1、零 ID、错 ID 或坏 CRC 补丁，并在无卡、缺文件、校验失败或存在 `Z52/WL.SKIP`（兼容 FAT32 8.3 短名 `WL~1.SKI` / `WL.SKI`、`WL~1.PAT` / `WL.PAT`）时完全透传原厂行为。
- **保留历史 manifest**：切勿覆盖已刷入机身版本的 `loader_manifest.json`，构建器只能校验指定清单，无法直接读取机身。

### SD 卡目录结构

```text
Z52/
├── WL.PATCH                动态补丁（与机身 Loader v2 的 loader_id 严格配对）
├── WL.SKIP                 可选：存在时跳过补丁并透传原厂（常驻 Loader 仍保留）
└── LUTS/
    ├── PHOTO/LUT01.ZLUT    照片 3D LUT 槽 1–8（覆盖内置槽 1–3 或填充槽 4–8）
    └── VIDEO/LUT02.ZLUT    视频监看 LUT 槽 2–8（支持 .ZLUT v1/v2/v3，槽 2 回退 LOG_LUT.ZLUT）
```

## 机身菜单速查

| 机身路径 | 选项与行为 |
| --- | --- |
| 照片拍摄 → `Photo 3D LUT` | `OFF` 或槽 `1–8`；槽 `1–3` 内置 `Cine Teal`、`Kodak Warm`、`B&W High`（外部文件可覆盖） |
| 照片拍摄 → 图像品质 + 释放模式 `C15`/`C30` + `d3` | 启用 `raw_precapture` 模块时**无新增菜单**，直接联动原厂画质偏好（`RAW+JPEG` / `RAW` / `JPEG`）与 `d3` 预拍时长 |
| 视频录制 → `Log settings` | `N-Log`、`S-Log3`、`Log3G10`（已含 Z5 II 实机 40 色 ΔE00 校准 `M1`） |
| 视频录制 → `Video Log LUT` | `OFF`、槽 `1` 内置 `Rec.709`（自动联动 `g14`）或 SD 槽 `2–8`（支持 Log Mode-1 与 SDR Mode-0） |
| 视频文件类型 → `N-RAW` → 画面尺寸/帧频 | FX `6K`/`4K` 的 `3:2` 与 `16:9`（`30p`/`25p`/`24p`） |
| 视频录制 → `Video quality (N-RAW)` | `Normal`、`Basic`、`Low`、`Fine`，估算见[N-RAW 写入量](docs/Z52_IMX410_SENSOR_MODES.md#n-raw-四档写入量估算) |
| 自定义设定 → `g 视频` → 条纹图案下方 | `False color`：`OFF`、`ARRI IRE`、`SmallHD IRE` |
| 设定 → 照相机声音 | `Shutter sound`：`Stock`、`Leica M`、`Mech DSLR`、`Film Click`（静音模式时自动灰显） |
| 设定 → 固件版本 | 底部第 4 行显示 `WL`（`Loader v2 + Patch OK (<T>T/<H>H)` 等状态）或 `CF`（静态构建） |

## 准备 LUT 与快门音

照片槽 `1–8` 使用 `17³` `.ZLUT v2`；视频槽 `2–8` 推荐使用 `--v3` 生成 `.ZLUT v3`（电脑端直接基于原始 33³/65³ `.cube` 做 CIEDE2000 预拟合，嵌入 448 B LCD+EVF 硬件包实现机内零延迟加载，并 100% 向后兼容 v1/v2）。以 SD 根目录作为 `-o` 参数，工具会自动创建对应子目录：

```bash
# 照片 3D LUT（槽 1–8）
python3 tools/cube2zlut.py film.cube --kind photo --slot 4 \
  --title "Portra 400" --short-name Prt400 -o build/sd_card

# 视频监看 LUT（推荐 --v3 电脑端预拟合，槽 2–8）
python3 tools/cube2zlut.py cine.cube --kind video --slot 2 --v3 --input-log slog3 \
  --title "Film Look" --short-name FILM -o build/sd_card

# 检查 ZLUT 头、CRC 与嵌入拟合包
python3 tools/cube2zlut.py --inspect build/sd_card/Z52/LUTS/VIDEO/LUT02.ZLUT

# 转换自定义电子快门音（48 kHz 16-bit 立体声头文件）
python3 tools/prepare_wav.py input.wav --out-header custom_shutter.h
```

LUT 读取自动兼容 `.ZLT`、`~1.ZLU`、`.ZLU` 短名回退。重新生成内置资源请使用 `python3 tools/prepare_wav.py --gen-builtin` 与 `python3 tools/cube2zlut.py --gen-builtin`（会覆写源码内嵌表）；测试 LUT 包请输出到独立临时目录。

## 参考项目

[WonderLantern](https://github.com/WonderLantern/wonder-lantern-z30) · [z63patch](https://github.com/RdWing/z63patch) · [NikonFirmwarePatch](https://github.com/XinmiaoZhao/NikonFirmwarePatch) · [Z63-Ultra](https://github.com/J-X-C-Z/Z63-Ultra)
