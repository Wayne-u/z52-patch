# Nikon Z5 II C1.20 自制固件工具链

为 Z5 II C1.20 构建 AArch64 补丁，支持一体化固件和常驻 Loader 加 SD 卡补丁两种模式。包含原生菜单扩展、拍照与视频 LUT、伪色、快门音和实验性 N-RAW OpenGate。

**仅供研究。** 保留默认的 `.DO_NOT_FLASH` 后缀。`.bi` 是 MAIN 镜像，可用于 QEMU。打包校验通过只说明文件符合预期。此前实机报告 OpenGate 和 6K 退出菜单时卡死，新版已在 QEMU 恢复取景，仍需实机验证。

[文档索引](docs/README.md) · [测试与排障](docs/DEV_TESTING_AND_PITFALLS.md) · [开发规范](AGENTS.md)

**后续开发方向**见[传感器、编码与连拍](docs/Z52_IMX410_SENSOR_MODES.md#后续可开发功能)和[色彩、测光与监看](docs/Z52_ISP_DISP_COLOR_RE.md#后续可开发功能)。候选功能与当前可构建模块分开列出。

## 从哪里读起

这个仓库有两部分程序。电脑上的 Python 读取原厂镜像、选择功能、生成 C 文件并构建产物。相机上的 AArch64 代码负责启动、处理菜单选择，并在原厂函数运行到指定位置时执行回调。两端通过功能声明、固件符号表和构建时分配的内存地址衔接。

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       构建入口，选择预设、静态固件或动态补丁
├── firmware/z52_c120/             第一层，Z5 II C1.20 的目标数据
│   ├── package.json               原包指纹、成员列表与大小
│   ├── symbols.py / fw_api.h      Python 与 C 使用的原厂函数、数据和挂点
│   ├── menu_catalog.py            原厂页面、行模板、回调和子页配置
│   ├── z52_og_addrs.h / .py       N-RAW 计划与几何表地址
│   └── z52_*_addrs.h              MMU、DISP、MIPU_LV 寄存器与参数布局
├── z52patch/                      第二层，电脑端构建器
│   ├── image.py / builder.py      地址映射、镜像编辑、代码洞与 RAM 分配
│   ├── hooks.py / menu_gen.py     生成跳板、菜单表与事件表
│   ├── linker.py / wl_patch.py    AArch64 链接、Loader 接口和 SD 补丁格式
│   └── crypto.py / package.py / verify.py   解包、重打包和独立校验
├── runtime/                       第二层，相机端公共服务
│   ├── z52_gate.c / z52_loader.c  启动门控、周期调度和动态加载
│   ├── z52_ram.h / z52_mem.h      状态分区、DMA 地址转换与缓存维护
│   ├── z52_menu_kit.c / z52_fwver.c   菜单交互与固件版本页
│   ├── z52_persist.c / z52_fs.c / z52_lut_io.c   设置与文件读取
│   └── z52_disp_va.c / z52_isp_mipu.c / z52_lv_pipe.c   显示与取景处理
├── features/                      第三层，具体功能策略
│   ├── __init__.py                模块注册、依赖、预设和链接顺序
│   ├── core/                      gate、ui_zh
│   ├── video/                     log、log_lut、nraw_opengate
│   ├── photo/                     photo_lut
│   ├── display/                   false_color
│   └── audio/                     shutter_sound
├── tests/                         宿主单测和 N-RAW 状态切换测试
├── tools/                         自检、仿真控制、色卡、色彩评估、音频和 LUT 转换
├── qemu/                          仿真器构建、NAND 初始化、合成 SNOR 与启动脚本
├── docs/                          专题说明和验证记录
└── build/                         本地生成的镜像、补丁、清单和中间文件
```

**第一次改功能**可以从[伪色的声明](features/display/false_color/feature.py)开始。它把菜单选项、回调和状态大小放在一起。再读[选择回调](features/display/false_color/false_color.c)和[取景驱动](runtime/z52_lv_pipe.c)，就能看到一个菜单选择如何改变画面。[架构说明](docs/FEATURES_AND_ARCH.md)按这个顺序解释各层如何配合。

**排查取景卡死**可直接从 [N-RAW 调用流程](docs/Z52_IMX410_SENSOR_MODES.md)进入，再对照[测试记录](docs/DEV_TESTING_AND_PITFALLS.md)区分菜单选择、计划切换和实际录制。

## 快速开始

从仓库根目录运行。需要 Python 3、`cryptography`、支持 `aarch64-none-elf` 的 Clang，以及本地原厂包 `origin_bin/Z5_2_0120.bin`、`unpacked_z52/` 和 `keys_backup/`。勿提交或分享密钥、原厂镜像和私人转储。

```bash
python3 patch.py --list
python3 patch.py --preset full --dry-run
python3 tools/selftest.py
```

| 预设 | 内容 |
| --- | --- |
| `base` | `gate` 基础服务 |
| `log` | `base` 加多种 Log 曲线 |
| `default` | `log` 加简体中文界面 |
| `full` | 全部八个模块，见[功能与架构](docs/FEATURES_AND_ARCH.md) |

需要单独验证一个模块时，可用 `python3 patch.py --features log_lut --dry-run`。依赖解析会补上 `gate` 和 `log`。检查日志中的功能列表、RAM 和镜像编辑范围后再生成产物。

## 构建

| 使用场景 | 选择 | 需要一起保存 |
| --- | --- | --- |
| 调试启动、改原厂只读表或完整集成测试 | 静态 full | MAIN、带安全后缀的固件包、manifest.json |
| 新增常驻挂点或变更 Loader 接口 | 构建 Loader，再构建匹配的补丁 | Loader 镜像、loader_manifest.json、WL.PATCH |
| 现有 Loader 已提供所需挂点，仅更新动态功能 | 使用已有 Loader 清单生成补丁 | 原清单、本次 WL.PATCH 和生成目录 |

同一个 `full` 预设在两种模式下分工不同。动态模式的 `gate` 在 Loader 内，`ui_zh` 修改原厂只读字库和指针表，无法仅靠 SD 补丁安装。具体流程见[构建与启动](docs/FEATURES_AND_ARCH.md)。

**一体化固件**适合在 QEMU 直接启动。生成的 MAIN 为 `build/full/eg2270_full.bi`。

```bash
python3 patch.py --preset full --out-dir build/full
```

**动态补丁**与构建它的 Loader 绑定。先保存已刷入版本的 manifest，避免重建覆盖唯一记录。

```bash
python3 patch.py --build-loader --out-dir build/loader
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_card
```

- 配对文件为 `build/loader/eg2270_loader.bi` 和 `build/sd_card/Z52/WL.PATCH`。只有机身 Loader 与目标 ID 匹配时，才能只替换补丁。
- **本次取景重建新增两个槽位。使用旧 Loader 的机身需重刷匹配的新 Loader。** 构建器只比对指定的 manifest，无法读取机身。详见[构建核验记录](docs/DEV_TESTING_AND_PITFALLS.md)。
- SD 卡上的 `Z52/WL.SKIP` 可跳过动态补丁。Loader 仍留在机身。

### SD 卡目录

从卡根目录开始放置。使用 `WL.SKIP` 跳过补丁时，重新启动后检查版本页。下面的槽号仅作示例。

```text
Z52/
├── WL.PATCH
├── WL.SKIP                 可选，正常加载时移走
└── LUTS/
    ├── PHOTO/LUT01.ZLUT    照片槽 1–8
    └── VIDEO/LUT02.ZLUT    视频槽 2–8
```

## 机身菜单速查

| 位置 | 选项 |
| --- | --- |
| 照片拍摄 → Photo 3D LUT | OFF 或 1–8。槽 1–3 默认 Cine Teal、Kodak Warm、B&W High，外部文件可覆盖 |
| 视频录制 → Log settings | N-Log、S-Log3、Log3G10 |
| 视频录制 → Video Log LUT | OFF、内置 Rec.709 或 SD 槽 2–8 |
| 视频文件类型 → N-RAW，再进画面尺寸/帧频 | FX 6K/4K 的 3:2 和 16:9，30p、25p、24p |
| 视频录制 → Video quality (N-RAW) | Normal、Basic、Low、Fine，见[写入量估算](docs/Z52_IMX410_SENSOR_MODES.md#n-raw-四档写入量估算) |
| 自定义设定 → g 视频 → 条纹图案下方 | False color，OFF、ARRI IRE、SmallHD IRE |
| 设定 → 照相机声音 | Shutter sound，Stock、Leica M、Mech DSLR、Film Click。静音时灰显 |
| 设定 → 固件版本 | 第 4 行显示 WL 或 CF 及加载状态 |

## 准备 LUT 和快门音

照片可用槽 1–8。视频槽 1 为内置 Rec.709，SD LUT 使用槽 2–8。以 SD 根目录作为输出目录，工具会生成相应的 `Z52/LUTS/PHOTO` 或 `VIDEO` 子目录。

```bash
python3 tools/cube2zlut.py film.cube --kind photo --slot 4 --title "Portra 400" --short-name Prt400 -o build/sd_card
python3 tools/cube2zlut.py cine.cube --kind video --slot 2 --input-log slog3 --title "Film Look" --short-name FILM -o build/sd_card
python3 tools/cube2zlut.py --inspect build/sd_card/Z52/LUTS/PHOTO/LUT04.ZLUT
python3 tools/prepare_wav.py input.wav --out-header custom_shutter.h
```

LUT 读取兼容 .ZLT、~1.ZLU 和 .ZLU 短名，视频槽 2 还会查找旧路径 `Z52/LUTS/LOG_LUT.ZLUT`。快门音工具将输入转成 48 kHz、16-bit 立体声，生成编译用头文件。内置资源可分别通过 `python3 tools/prepare_wav.py --gen-builtin` 和 `python3 tools/cube2zlut.py --gen-builtin` 重新生成，运行前注意目标文件会被改写。测试用 LUT 包请生成到单独目录，避免覆盖自己的 LUT。

## 参考项目

[WonderLantern](https://github.com/WonderLantern/wonder-lantern-z30) · [z63patch](https://github.com/RdWing/z63patch) · [NikonFirmwarePatch](https://github.com/XinmiaoZhao/NikonFirmwarePatch) · [Z63-Ultra](https://github.com/J-X-C-Z/Z63-Ultra)
