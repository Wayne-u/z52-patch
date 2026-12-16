# Nikon Z5 II (C1.20) 自制固件工具链

面向 **Nikon Z5 II C1.20 (AArch64 EXPEED 7)** 的三层解耦模块化自制固件开发、编译链接、加密校验与 QEMU 仿真工具链。架构借鉴 [WonderLantern/wonder-lantern-z30](https://github.com/WonderLantern/wonder-lantern-z30) 的声明式功能单元、共享挂点总线与多槽位 SD 3D LUT 导入体验，并在 EXPEED 7 上实现了 **0% CPU 硬件取景色彩管线（`MIPU_LV` + `DISP View Assist`）**、**WB 缓存 NEON 60 FPS 伪色**、**原生 6K/4K 3:2 OpenGate N-RAW**、**64 槽刷一次加载器** 与全系统 QEMU 仿真闭环。

---

## 文档导航索引

完整文档索引与阅读路径见 **[docs/README.md](docs/README.md)**：

| 文档 | 核心内容 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | AI 编程代理（Coding Agent）权威开发规范、安全红线、三层解耦约束与标准工作流速查 |
| [docs/README.md](docs/README.md) | 文档总索引、角色阅读路径与维护规范 |
| [docs/FEATURES_AND_ARCH.md](docs/FEATURES_AND_ARCH.md) | 严格三层解耦架构、64 槽 Loader（`loader_id=0x66fbc9fa`）、State RAM 分区与 8 个功能模块设计总览 |
| [docs/Z52_IMX410_SENSOR_MODES.md](docs/Z52_IMX410_SENSOR_MODES.md) | IMX410 传感器全部 ROM 读出模式清点、硬件物理天花板与软件限制可挖掘矩阵 |
| [docs/Z52_ISP_DISP_COLOR_RE.md](docs/Z52_ISP_DISP_COLOR_RE.md) | EXPEED 7 `MIPU_LV` (`0x15140000`)、DISP View Assist 四级管线、机内 `.ZLUT` 拟合与 MMU `0x0C/0x0E` NEON/JPEG 逆向全纪录 |
| [docs/Z52_UI_AND_MENU_RE.md](docs/Z52_UI_AND_MENU_RE.md) | 原生菜单引擎、四域隔离叶级子页、`0x111`/`0x113`/`0x2ED` 与动态文本槽逆向参考 |
| [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md) | SoC 内存映射、实机 MMU 页表铁证（`MAIR_EL1` + `dumps/pt_head.bin`）、加密打包与硬件引擎速查 |
| [docs/DEV_TESTING_AND_PITFALLS.md](docs/DEV_TESTING_AND_PITFALLS.md) | 构建命令、Selftest、最小 ELF64 反汇编方法、QEMU 自动化测试与实机踩坑录 |

---

## 1. 目录结构（严格三层解耦）

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       # 统一构建入口（--preset / --features / --build-loader / --build-patch）
├── firmware/z52_c120/             # [Layer 1] 目标固件单一数据源（零业务逻辑）
│   ├── package.json / symbols.py / menu_catalog.py / fw_api.h
│   ├── z52_mmu_addrs.h            # MMU 可缓存别名区间（0x08->0x0C, 0x0A->0x0E）
│   ├── z52_disp_va_addrs.h        # EXPEED 7 DISP View Assist Mode-1 / Mode-0 与视频色调地址
│   ├── z52_isp_mipu_addrs.h       # EXPEED 7 LiveView ISP MIPU_LV (0x15140000) 挂点与偏移
│   └── z52_og_addrs.{h,py}        # OpenGate 6K/4K 3:2 传感器计划、分类器与尺寸表地址
├── z52patch/                      # [Layer 2] 通用补丁工具链（零业务常量）
│   ├── crypto.py / package.py / verify.py   # AES-256-CTR、加盐 SHA-1、CRC16 与独立双包校验
│   ├── image.py / linker.py       # 零洞检查、expected 校验、AArch64 ELF 链接重定位（强制纯 RO）
│   ├── builder.py                 # PatchBuilder + Feature 基类 + RamAllocator（严格 < +0xD000）
│   ├── hooks.py                   # 构建期共享挂点总线（bl / b_call / b_tail_regs + 优先级链）
│   ├── menu_gen.py                # 声明式五目标/四域隔离原生菜单生成器（最多 9 选项 + 动态标签回调）
│   └── wl_patch.py                # 64 槽 Flash-Once Loader 与 SD:/Z52/WL.PATCH 打包及 loader_id 校验
├── runtime/                       # [Layer 2] 可复用纯 RO 硬件驱动与运行时底座（零具体功能策略）
│   ├── z52_ram.h                  # 64 KB RW State RAM 严格分区（Feature <+0xD000 / MIPU +0xD000 / DISP_VA +0xE000 / Loader +0xF000）
│   ├── z52_mem.h                  # MMU WB 可缓存 DRAM 别名转换（0x0C40.. / 0x0E00..）与 D-cache 维护原语
│   ├── z52_disp_va.{c,h}          # EXPEED 7 DISP View Assist 驱动（Mode-1/Mode-0 仲裁、备份恢复、CB 刷新、17³ .ZLUT 拟合器）
│   ├── z52_isp_mipu.{c,h}         # EXPEED 7 LiveView ISP MIPU_LV 驱动（M1/RGB65/CPXS 快照恢复与 17³ .ZLUT 拟合器）
│   ├── z52_lv_pipe.{c,h}          # LiveView 帧提交挂点 + WB 缓存 AArch64 NEON 伪色内核 + 4 槽去重环
│   ├── z52_loader*.{c,h}          # 64 槽常驻加载器（53 活跃跳板、WL52 ABI v1、Dual-View W^X、loader_id=0x66fbc9fa）
│   ├── z52_fwver.{c,h}            # 设定 -> 固件版本页 (0x2ED) 第 4 行状态标识（[WL] / [CF]）
│   ├── z52_gate.{c,h} / z52_persist.{c,h} / z52_fs.{c,h} / z52_lut_io.{c,h} / z52_menu_kit.{c,h} / z52_osd.{c,h}
├── features/                      # [Layer 3] 按领域分组的薄策略功能模块（零跨功能 #include）
│   ├── __init__.py                # 确定性 FEATURE_ORDER、互斥冲突校验与预设表
│   ├── core/gate/ & core/ui_zh/   # 安全门控底座 & 简体中文默认回退（纯 .rodata）
│   ├── video/log/                 # Multi-Log（S-Log3 / Log3G10 ISP 录影曲线 + NCTG + 注册 DISP VA 基线）
│   ├── video/log_lut/             # 8 槽位 0%-CPU 硬件 Video Log LUT（DISP View Assist Mode-1 / Mode-0）
│   ├── video/nraw_opengate/       # 6K/4K 3:2 OpenGate & 6K 16:9 N-RAW（46 挂点 + V60 低码率 + 原生 0x111/0x113）
│   ├── display/false_color/       # 60 FPS WB 缓存 NEON 实时伪色（ARRI / SmallHD IRE，自定义设定 g 区）
│   ├── photo/photo_lut/           # 8 槽位 Photo 3D LUT（0%-CPU MIPU_LV 硬件取景 + WB 缓存四面体静态 JPEG 烘焙）
│   └── audio/shutter_sound/       # 自定义电子快门音（Leica M / Mech DSLR / Film Click，设定->照相机声音）
├── tests/                         # 宿主机单元测试（64/64，覆盖工具链 + 全部功能模块）
├── tools/                         # selftest / z52_ctl / prepare_wav / cube2zlut / color_eval / make_sensor_raw
├── qemu/                          # QEMU 仿真启动与配置脚本
├── docs/                          # 架构、传感器模式、ISP/DISP 逆向、UI 逆向、技术速查与测试避坑文档
├── origin_bin/ keys_backup/ unpacked_z52/   # [只读] 原始固件与密钥材料（.gitignore）
└── build/                         # 精简保留可追溯验证产物（loader / sd_card / full / color_eval）
```

---

## 2. 已实现功能与预设

| 预设 | 包含模块 | 说明 |
| --- | --- | --- |
| `base` | `gate` | 仅安全门控与 SNOR 持久化底座 |
| `log` | `gate`, `log` | Multi-Log（原厂默认语言） |
| `default` | `gate`, `log`, `ui_zh` | 稳定主力预设（Multi-Log + 默认简体中文） |
| `full` | `gate`, `log`, `log_lut`, `ui_zh`, `false_color`, `shutter_sound`, `photo_lut`, `nraw_opengate` | 完整功能预设（全部 8 个模块，按四大原生菜单域隔离分区） |

### 2.1 四大原生菜单域分区（独立叶级子页，零串台、零乱码）

- **照片拍摄菜单 (`0x01A` → 子页 `0x0BC`，绿色相机图标)**：
  - `Photo 3D LUT`：`OFF` + **Slots 1..8**（Slots 1..3 默认内置可覆盖回退 `Cine Teal / Kodak Warm / B&W High`，放置 `LUT01..03.ZLUT` 即完整覆盖 LUT 与菜单名；Slots 4..8 为空透传，导入 `LUT04..08.ZLUT` 立即生效）。
  - **0% CPU 硬件取景 + 极速缓存成片**：LiveView 预览走 EXPEED 7 独立硬件 **`MIPU_LV` (`0x15140000`)**（Stage 1 `M1` 线性 3×3 矩阵 + Stage 2 `RGB65` 3×65 曲线 + 32 扇区 `CPXS` HSL，与拍照 `MIPU 0x15100000` 物理隔离，零叠算，`lv->photo_lut_va = 0`）；静态拍照在硬件 JPEG 编码前通过 `runtime/z52_mem.h` 映射至 **WB 可缓存 `0x0C/0x0E` DRAM 别名**，以 4 顶点四面体 17³ 精确插值原位烘焙 NV16；SNOR Word 2 断电记忆。
- **视频录制菜单 (`0x105` → 子页 `0x114` 与原生 `0x111`/`0x113`，绿色摄像机图标)**：
  - `视频文件类型` (`0x111` 原生扩展)：新增 `N-RAW 12-bit 3:2 (NEV)`（与原厂 16:9 共用原生 N-RAW 管线与 `0x112` 色调模式）。
  - `Log settings` (`0x114`)：`N-Log / S-Log3 / Log3G10`（同步切换 ISP 录影管线与 NCTG 元数据，并通过 Layer-2 `runtime/z52_disp_va` 注册 Mode-1 View Assist 基线，与 Video Log LUT 零冲突）。
  - `画面尺寸/帧频` (`0x113` 原生扩展)：原生展示 FX `6K 30p/25p/24p` 与 `4K 30p/25p/24p`（16:9 显示 `6048×3402` / `4032×2268`，3:2 显示 `6048×4032` / `4032×2688`）。
  - `Video quality (N-RAW)` (`0x114`)：`Normal (1.5 bpp) / Basic (1.0) / Low (0.8) / Fine (2.0)`，配合 **46 个 ROM 挂点 / 88 条 HookSpec**（含 `0x4103BB48` 解锁原生 6K 计划、`0x41143EEC` Z5 II 专属 `9 -> 8` 传感器分类、`0x4108ADC0` 传感器表拷贝、6K/4K 尺寸函数 `b_tail_regs`、`0x40E550DC` 环形缓冲预算、`0x4107C468` NRAW 头重写、`.data` `og_sync` 与 NCTG 元数据）。
  - `Video Log LUT` (`0x114`)：`OFF` + **Slot 1 `1: Rec.709`** + **Slots 2..8 自定义 `.ZLUT` (`LUT02..08.ZLUT`)**，**100% 运行在 EXPEED 7 硬件 DISP View Assist（0% CPU、60 FPS、10-bit、零闪烁、`lv->log_lut_va = 0`）**：Slot 1 精确复用原厂/Multi-Log Mode-1 硬件表并自动联动 `g14`；Slots 2..8 在加载/切换时单次机内拟合为 Curve A + 12-bit 有符号 Q10 3×3 矩阵 + Curve B（含 LCD & EVF OLED 独立校准，缓存于槽位尾部 `+0x3C00`），视频 Log 走 Mode-1、视频 SDR 走 Mode-0，原子 `CB (0x0A02F8DFA1) -> 0xFF` 刷新，关闭或切换时无损恢复基线与 `g14`；SNOR Word 2 断电记忆。
- **自定义设定菜单 `g 视频` (`0x18A` → 子页 `0x23F`，铅笔图标)**：
  - `False color`（位于 `g12 条纹图案` 正下方，复用原厂隐藏 `g` 类占位行 `0x344E`）：`OFF / ARRI IRE / SmallHD`。通过 `runtime/z52_mem.h` 将取景帧映射至 **WB 可缓存 `0x0C/0x0E` DRAM**，采用 **AArch64 NEON (`vqtbl4q_u8` / `vqtbx4q_u8`) 60 FPS** 实时着色，具备严格 8-bit 格式门控（仅 `fmt=3` NV16 / `fmt=4` NV12）、精确裁剪框边界保护（`0x0A02F8E144..E14A`）与 **4 槽位双写去重环**，零 OSD 冲突，开启时自动暂停 Video Log LUT 硬件覆盖。
- **设定菜单 → 照相机声音 (`0x2D5` → 子页 `0x2D7`，橙色扳手图标)**：
  - `Shutter sound`：`Stock / Leica M / Mech DSLR / Film Click`（不影响原厂 `固件版本`；支持音频管理器晚启动后的按槽懒备份与完整性自愈）。
- **设定菜单 → 固件版本 (`0x2ED`)**：
  - 底部第 4 行（`完成` 按钮正上方，左对齐 `[C]` 下方，不占用右上镜头 `[LF]`）自动显示状态：纯加载器显示 `[WL] Loader v1 (No Patch)` / `(WL.SKIP)` / 错误码，加载完整补丁后显示 `[WL] Loader v1 + Patch OK (6T/99H)`，一体化静态固件显示 `[CF] Z52 CFW Full (8F)`；进入官方 SD 升级确认画面时自动隐藏。

### 2.2 64 槽刷一次加载器与 SD 卡目录约定 (`SD:/Z52/`)

只需刷一次 `build/loader/eg2270_loader.bi`（**`22,296 B`** 常驻加载器，**64 槽容量 / 53 活跃规范跳板**，支持 `bl` / `b_call` / `b_tail_regs`，含 `0x2ED` 底部状态标识及 `.rodata` 强绑定 **`loader_id = 0x66fbc9fa`** 防错配校验）；之后在 53 槽范围内增删或升级功能仅需替换 SD 卡上的纯 RO 补丁 **`Z52/WL.PATCH`**（`full` 预设 **`243,264 B`**：`code=243,200 B, data=0 B, bss=0 B`, `6 ticks / 99 hooks / 6 menus / 32 .data patches`）。

> **升级提示**：若机身此前刷的是旧版 10 槽或 18 槽加载器（`0x1867c68e`），需先重刷一次新版 64 槽 `eg2270_loader.bi`（`loader_id = 0x66fbc9fa`），此后即可持续仅替换 `WL.PATCH`。

```text
SD 卡根目录 (A:\ 或 B:\)
└── Z52/
    ├── WL.PATCH                   # 动态加载的纯 RO 功能补丁包（FAT32 回退 WL~1.PAT / WL.PAT；删掉即 100% 原厂）
    ├── WL.SKIP                    # [可选] 存在时跳过加载 WL.PATCH（紧急安全模式；FAT32 回退 WL~1.SKI / WL.SKI）
    └── LUTS/
        ├── PHOTO/
        │   └── LUT01.ZLUT..LUT08.ZLUT   # [可选] Photo 3D LUT 8 槽自定义 .ZLUT v2（FAT32 回退 .ZLT / ~1.ZLU）
        ├── VIDEO/
        │   └── LUT02.ZLUT..LUT08.ZLUT   # [可选] Video Log LUT Slot 2..8 自定义 .ZLUT v2（Slot 1 固定内置 Rec.709）
        └── LOG_LUT.ZLUT                 # [兼容] 旧路径回退至 Video Log LUT Slot 2
```

> **关于 Custom-DISP**：Nikon Z5 II (EXPEED 7) 原厂已内置完整的自定义显示屏循环（菜单 `d16`/`d17`/`g15`/`g16`：Display 1–5、波形图、直方图、虚拟水平仪、网格），本项目不重复实现。

### 2.3 当前验证状态

- **已完整通过宿主机测试与无头 QEMU 验证**：
  - `python3 tools/selftest.py` **5/5 阶段通过**（**64/64** 宿主机单元测试 + AArch64 ELF 重定位链接 + AES-256-CTR/加盐 SHA-1/CRC16 重打包独立双校验 + 全 4 预设 dry-run）；
  - 严格三层解耦与纯 RO 审计通过：`WL.PATCH` 为 `data=0 B, bss=0 B`，`build/loader`（`loader_id=0x66fbc9fa`）、`build/sd_card/Z52/WL.PATCH` 与 `build/full` 全部构建校验通过；
  - **Photo LUT**：QEMU `QSD2` 导入 8/8 `.ZLUT v2`，`MIPU_LV` (`0x0A165FD000`) Stage 1/2 硬件实时生效且 `lv->photo_lut_va = 0`（0% CPU）、视频模式自动隔离；JPEG 编码前挂钩在客体 RX 空间接线通过，WB 缓存 `0x0C/0x0E` 四面体 NV16 烘焙与缓存维护经宿主机 C 行为测试验证通过；
  - **Video Log LUT**：QEMU `QSD2` 导入 7/7 视频 `.ZLUT v2`，Mode-0 SDR 自定义拟合、Mode-1 N-Log Slot 1 Rec.709（`g14=1`）与 Mode-1 自定义拟合全部经 `z52_disp_va` (`0x0A165FE000`) 实测通过，`cpu_lv_frames = 0`，OFF 无损恢复原厂表；
  - **False Color**：QEMU 实测 ARRI / SmallHD 实时取景伪色均命中 `0x0E..` WB 可缓存地址（零非缓存 `0x08`/`0x0A` 访问），4/4 去重环槽位命中，LiveView 截图实测清晰呈现 IRE 色带且 `osd.draw_count = 0`；
  - **OpenGate 4K/6K 3:2**：QEMU 实测通过原生 `0x111` 菜单进入 4K 3:2 OpenGate LiveView（满高 3:2 无黑边、`hits=658, cls=167, size=324, sens=1, foreign=0`）并验证 6K 3:2 `.data` 同步与 16:9/Photo 无损恢复；
  - **53 槽 Resident Loader + `WL.PATCH`**：QEMU 实测空卡透明原厂启动、`QSD1` 动态加载 `WL.PATCH`（`status=OK, ticks=6, hooks=99, loader_id=0x66fbc9fa`）并同步驱动全部 4 大硬件管线。
- **需实机插卡最终确认**：由于当前 `qemu-z63` 虚拟 SD 槽为空槽桩，物理 SD 卡读写、实拍 JPEG 成片、真实 `NEV` 录像写入及真机音频槽位映射需在实机上做最终确认。

---

## 3. 常用命令速查

### 3.1 自检与构建

```bash
# 列出所有功能模块（按领域标注）与预设组合
python3 patch.py --list

# 全套 5 阶段自检（64 项单元测试 + AArch64 链接 + 加密重打包校验 + 全预设 dry-run）
python3 tools/selftest.py

# 构建完整一体化固件（产物位于 build/full/）
python3 patch.py --preset full

# 构建 64 槽刷一次加载器 + 纯 RO 动态 SD 补丁（自动校验 loader_id 与 ABI）
python3 patch.py --build-loader --out-dir build/loader
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json \
  --out-dir build/sd_card

# 按需裁剪功能模块组合（自动解析依赖并按 FEATURE_ORDER 确定性链接）
python3 patch.py --build-patch --features log,log_lut,photo_lut
python3 patch.py --features log,false_color,photo_lut --dry-run
```

### 3.2 音频与 `.ZLUT v2` 3D LUT 转换工具

```bash
# 将任意 WAV 转为 Z5 II 48 kHz 16-bit 立体声快门音（<= 7,712 B）或重新生成内置预设
python3 tools/prepare_wav.py input.wav --out-h custom_shutter.h
python3 tools/prepare_wav.py --gen-builtin

# 将标准 Adobe .cube (17³/33³/65³) 转为 .ZLUT v2（14,803 B，含 CRC32 与中/短自定义名）
python3 tools/cube2zlut.py film.cube --kind photo --slot 4 --title "Portra 400" --short-name "Prt400" -o LUT04.ZLUT
python3 tools/cube2zlut.py cine.cube --kind video --slot 2 --title "Kodak 2383" --short-name "2383"   -o LUT02.ZLUT

# 校验 .ZLUT v1/v2 头部与 CRC32；生成 15 份自动化 QA 测试 LUT 包（8 照片 + 7 视频）
python3 tools/cube2zlut.py --inspect LUT04.ZLUT
python3 tools/cube2zlut.py --gen-test-pack /tmp/z52_zlut_qa
python3 tools/cube2zlut.py --gen-builtin
```

### 3.3 QEMU 仿真启动流程（一体化固件 & Loader + `WL.PATCH`）

#### A. 一体化固件直接启动

```bash
# 1. 生成 24 色卡传感器输入并启动 full 固件（交互 GUI 窗口）
python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw
./qemu/run_z52.sh --fw build/full/eg2270_full.bi --raw build/colorchecker.raw --color-pipe auto

# 2. 无头启动 + 唤醒 HUD + 导出截图（如需恢复出厂设置可加 --reset-settings）
./qemu/run_z52.sh --fw build/full/eg2270_full.bi --headless --wake-hud --timeout 40 --out-png /tmp/z52_hud.png
```

#### B. 64 槽刷一次加载器 (`eg2270_loader.bi`) + 动态补丁 (`WL.PATCH`)

仿真测试加载器时通过 **GDB Stub (`-s`, TCP `:1234`) + QMP 邮箱 (`QSD1` / `QSD2`)** 投递 `WL.PATCH` 与 `.ZLUT v2`：

```bash
# 终端 1：用 64 槽加载器固件启动 QEMU
./qemu/run_z52.sh --fw build/loader/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto --reset-settings -s

# 终端 2：等窗口出现 LiveView 后注入 WL.PATCH 并检查加载状态
python3 tools/z52_ctl.py loader-inject build/sd_card/Z52/WL.PATCH
python3 tools/z52_ctl.py loader-status
# 期望输出：loaded=true, last_status=OK (1), tick_count=6, hook_count=99, loader_id=0x66fbc9fa

# 可选：投递 8 槽 Photo/Video .ZLUT v2 测试包至 QSD2 虚拟 SD（自动热重载）
python3 tools/cube2zlut.py --gen-test-pack /tmp/z52_zlut_qa
python3 tools/z52_ctl.py vfs-stage --dir /tmp/z52_zlut_qa
python3 tools/z52_ctl.py vfs-status
```

#### C. 运行时观测与 CLI 控制

```bash
python3 tools/z52_ctl.py status
python3 tools/z52_ctl.py arm                                      # 激活门控
python3 tools/z52_ctl.py persist-status                           # 查看 SNOR Word 1 (0x0F0B) & Word 2 (0x0F20)
python3 tools/z52_ctl.py lut-set 4 rescan && python3 tools/z52_ctl.py lut-status
python3 tools/z52_ctl.py log-lut-set 2 force=1 rescan && python3 tools/z52_ctl.py log-lut-status
python3 tools/z52_ctl.py fc-set arri && python3 tools/z52_ctl.py fc-status
python3 tools/z52_ctl.py shutter-set leica && python3 tools/z52_ctl.py shutter-status
python3 tools/z52_ctl.py nraw-set low 4k3x2 force=1 && python3 tools/z52_ctl.py nraw-status
```

### 3.4 QEMU 按键与机身控制映射

对应 `qemu-z63/hw/arm/nikon-z63-mcukeys.h`（Z5 II 5×6 `GPIOF` 矩阵与 GPIO 接线）：

| GUI 键盘快捷键 | 机身按键 / 功能 | `mcu-keys` Token |
| --- | --- | --- |
| `↑` / `↓` / `←` / `→` | 十字方向键（菜单导航） | `up` / `down` / `left` / `right` |
| `Enter` / 小键盘 `Enter` | `OK` 确认键 | `ok` |
| `M` / `I` / `D` / `P` | `MENU` / `i` 菜单 / `DISP` / `Playback` | `menu` / `i` / `disp` / `play` |
| `Backspace` / `Delete` | 删除键 (`Delete`) | `delete` |
| `V` | 照片 / 视频拨杆翻转 | `lever=photo` / `lever=video` |
| `H` / `Space` / `R` | 半按快门 / 全按快门 / 视频录制键 | `half` / `full` / `movie` |
| `A` / `F1` / `F2` | `AF-ON` / `Fn1` / `Fn2` | `af-on` / `fn` / `fn2` |
| `=` / `-` | 放大 / 缩小 | `zoom-in` / `zoom-out` |
| `W` / `S` / `Q` / `E` | 副选择器（摇杆）上 / 下 / 左 / 右 | `ss-up` / `ss-down` / `ss-left` / `ss-right` |

通过 QMP `qom-set /machine mcu-keys "<token>"` 另支持：`iso`、`exp-comp`、`picture-ctrl`、`release-mode`、`ss-center`、`dial-main=±N`、`dial-sub=±N`（`1..127`）、`mode=AUTO|P|S|A|M|U1|U2|U3`、`power=on|off`。

---

## 4. 新增功能开发规范（三层解耦原则）

1. **Layer 1（目标常量）**：在 `firmware/z52_c120/z52_<domain>_addrs.h`、`symbols.py`、`menu_catalog.py` 与 `fw_api.h` 中登记逆向确认的固件地址与符号；**严禁在 `runtime/` 或 `features/` 中硬编码裸十六进制目标地址或 `original_<hex>`**。
2. **Layer 2（通用驱动）**：若功能涉及新的可复用硬件引擎（如 ISP/DISP/MMU/音频 DMA），先在 `runtime/z52_<drv>.{c,h}` 实现纯 RO（零 `.data`/`.bss`）、无业务策略的通用驱动。
3. **Layer 3（薄策略功能）**：在 `features/<domain>/<name>/` 实现菜单、持久化与策略，严禁跨 feature `#include` 另一功能的头文件：
   - 周期心跳：`tick_fn = "z52_<name>_tick"`，自动汇入 `z52_dispatch.c`；
   - 共享挂点：`hooks()` 返回 `HookSpec(target_va, orig_callee, fn, stage="before"|"after", priority=50, kind="bl"|"b_call"|"b_tail_regs")`；
   - 运行时 RAM：`ram_bytes = ...` 由 `RamAllocator` 严格分配在 `+0x0100..+0xCFFF`（绝不触碰 `+0xD000..+0xFFFF` 保留驱动区）；
   - 原生菜单：`menu_items()` 返回 `MenuItemSpec`（支持最多 9 选项及动态标签回调）；
   - 断电记忆：在 `runtime/z52_persist.h` 分配位域并调用 `z52_persist_*`（`0x0F0B`）或 `z52_persist2_*`（`0x0F20`）。
4. 注册至 `features/__init__.py`，补充 `tests/test_<name>.py`，运行 `python3 tools/selftest.py` 并在 QEMU 实测通过。
5. **安全红线**：绝不跳过 `verify_package_pair` 与 QEMU 验证直接刷机；默认输出均带 `.DO_NOT_FLASH` 后缀。

---

## 5. 参考项目

- https://github.com/WonderLantern/wonder-lantern-z30
- https://github.com/RdWing/z63patch
- https://github.com/XinmiaoZhao/NikonFirmwarePatch
- https://github.com/J-X-C-Z/Z63-Ultra
