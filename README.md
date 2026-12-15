# Nikon Z5 II (C1.20) Custom Firmware Toolchain

面向 **Nikon Z5 II C1.20 (AArch64 EXPEED 7)** 的模块化自制固件开发、编译链接、加密校验与 QEMU 仿真工具链。架构借鉴 [WonderLantern/wonder-lantern-z30](https://github.com/WonderLantern/wonder-lantern-z30) 的声明式功能单元、共享挂点总线与多槽位 SD 3D LUT 导入体验，同时保留 EXPEED 7 原生单遍 C 编译、独立加密校验与全系统 QEMU 仿真闭环。

> 架构与功能详解见 [docs/FEATURES_AND_ARCH.md](docs/FEATURES_AND_ARCH.md)，底层硬件与固件原理见 [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md)，原生 UI 与菜单逆向见 [docs/Z52_UI_AND_MENU_RE.md](docs/Z52_UI_AND_MENU_RE.md)，自动化测试工作流与开发避坑见 [docs/DEV_TESTING_AND_PITFALLS.md](docs/DEV_TESTING_AND_PITFALLS.md)。

---

## 1. 目录结构

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       # 统一构建入口（--preset / --features / --build-loader / --build-patch）
├── z52patch/                      # 底层补丁框架（零业务常量）
│   ├── crypto.py / package.py / verify.py   # AES-256-CTR、加盐 SHA-1、CRC16 与独立双包校验
│   ├── image.py / linker.py       # 零洞检查、expected 校验、AArch64 ELF 链接重定位（纯 RO 校验）
│   ├── builder.py                 # PatchBuilder + Feature 基类 + Cave/RAM 分配器（保留顶端 4 KB 加载器区）
│   ├── hooks.py                   # 构建期共享 BL 挂点总线（before/after + 优先级链）
│   ├── menu_gen.py                # 声明式五目标/四域隔离原生菜单生成器（支持最多 9 选项 + 动态标签回调）
│   └── wl_patch.py                # Flash-Once Loader 与 SD:/Z52/WL.PATCH 打包、loader_id 校验与重刷检测
├── firmware/z52_c120/             # 目标固件单一数据源（package.json / symbols.py / menu_catalog.py / fw_api.h）
├── runtime/                       # 可复用的运行时底座（纯 RO、无具体业务逻辑）
│   ├── z52_ram.h                  # 统一 64 KB RW 状态 RAM 布局（顶 4 KB 归属 loader_state）+ 编译期对齐断言
│   ├── z52_gate.c / .h            # 默认 INERT 安全门控 + 心跳分发入口
│   ├── z52_persist.c / .h         # 共享双字 SNOR 持久化（Word 1 0x0F0B + Word 2 0x0F20，CRC-8 保护）
│   ├── z52_fs.c / .h              # 原生双卡槽 SD FS 封装 + QEMU QSD1/QSD2 虚拟文件系统
│   ├── z52_lut_io.c / .h          # 256 KB 零堆共享 DRAM LUT 池 + .ZLUT v1/v2 CRC32 加载器 + 三线性插值
│   ├── z52_loader*.c / .h         # 刷一次加载器 + WL52 ABI v1 + 10 固定跳板 + Dual-View W^X + loader_id 校验
│   ├── z52_menu_kit.c / .h        # 四域隔离原生菜单注入框架 + 9 选项动态标签刷新
│   └── z52_osd.c / .h             # 双屏（LCD DISP1 / EVF DISP0）YUVA422 OSD 绘图与 D-cache 刷新原语
├── features/                      # 按领域分组的自包含功能模块
│   ├── __init__.py                # 确定性 FEATURE_ORDER、互斥冲突校验与预设表
│   ├── core/gate/                 # 运行时门控与 SNOR 持久化底座
│   ├── core/ui_zh/                # 默认回退语言切至简体中文（纯 .rodata）
│   ├── video/log/                 # Multi-Log（S-Log3 / Log3G10 / View Assist / NCTG）
│   ├── video/log_lut/             # 8 槽位视频 Log 监看 LUT（Slot 1 内置 Rec.709 + Slot 2..8 SD 可导入）
│   ├── video/nraw_opengate/       # 4K/6K OpenGate (3:2) & 6K 16:9 N-RAW（原生 0x111/0x113 + V60 低码率 + NCTG/几何挂钩）
│   ├── display/false_color/       # 实时取景伪色监看（ARRI IRE / SmallHD IRE，自定义设定 g 区原生接入）
│   ├── photo/photo_lut/           # 8 槽位真 .cube/.ZLUT 3D 照片 LUT（LiveView 预览 + JPEG 编码前原位烘焙）
│   └── audio/shutter_sound/       # 自定义电子快门音（Leica M / Mech DSLR / Film Click，设定->照相机声音）
├── tests/                         # 宿主机单元测试（63/63，覆盖工具链 + 全部功能模块）
├── tools/                         # selftest / z52_ctl / prepare_wav / cube2zlut / color_eval / make_sensor_raw
├── qemu/                          # QEMU 仿真启动与配置脚本
├── docs/                          # 架构设计、固件原理、UI 逆向与测试避坑文档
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
  - `Photo 3D LUT`：`OFF` + **Slots 1..8**（Slots 1..3 默认内置可覆盖回退 `Cine Teal / Kodak Warm / B&W High`，放置 `LUT01..03.ZLUT` 即完整覆盖 LUT 与菜单名；Slots 4..8 为空透传，导入 `LUT04..08.ZLUT` 后立即生效；支持 EVF/LCD 实时预览 + 静态 JPEG 编码前原位烘焙；SNOR Word 2 断电记忆）。
- **视频录制菜单 (`0x105` → 子页 `0x114` 与原生 `0x111`/`0x113`，绿色摄像机图标)**：
  - `视频文件类型` (`0x111` 原生扩展)：新增 `N-RAW 12-bit 3:2 (NEV)`（与原厂 16:9 共用原生 N-RAW 管线与 `0x112` 色调模式）。
  - `Log settings` (`0x114`)：`N-Log / S-Log3 / Log3G10`（同步切换 ISP 管线、LCD/EVF View Assist 与 NCTG 元数据）。
  - `画面尺寸/帧频` (`0x113` 原生扩展)：在 N-RAW 下原生展示 FX `6K 30p/25p/24p` 与 `4K 30p/25p/24p`（16:9 显示 `6048x3402` / `4032x2268`，3:2 显示 `6048x4032` / `4032x2688`）。
  - `Video quality (N-RAW)` (`0x114`)：`Normal (1.5 bpp) / Basic (1.0) / Low (0.8) / Fine (2.0)`，配合 TENC 系数表与 16 项 `before+after` 码率/几何挂钩及 NCTG 宽高/裁切元数据处理。
  - `Video Log LUT` (`0x114`)：`OFF` + **Slot 1 内置 `1: Rec.709`** + **Slots 2..8 全部用户自定义导入**（`LUT02..08.ZLUT`，仅监看预览不烘焙进录制视频，按 Video+Log 自动门控避让内置 View Assist，SNOR Word 2 断电记忆）。
- **自定义设定菜单 `g 视频` (`0x18A` → 子页 `0x23F`，铅笔图标)**：
  - `False color`（位于 `g12 条纹图案` 正下方，复用原厂隐藏 `g` 类占位行 `0x344E` 保留原生 `g 视频` 顶栏）：`OFF / ARRI IRE / SmallHD`（实时取景伪色监看，自动避让原生 HUD 与菜单，带 D-cache 维护）。
- **设定菜单 → 照相机声音 (`0x2D5` → 子页 `0x2D7`，橙色扳手图标)**：
  - `Shutter sound`：`Stock / Leica M / Mech DSLR / Film Click`（不影响原厂 `固件版本`；支持音频管理器晚启动后的按槽懒备份与完整性自愈）。

### 2.2 刷一次加载器与 SD 卡目录约定 (`SD:/Z52/`)

只需刷一次 `build/loader/eg2270_loader.bi`（~16.7 KB 常驻加载器，含 `.rodata` 强绑定 `loader_id` 防错配校验）；之后增删或升级功能仅需替换 SD 卡上的 `Z52/WL.PATCH`（ABI v1 不变无需重刷）：

```text
SD 卡根目录 (A:\ 或 B:\)
└── Z52/
    ├── WL.PATCH                   # 动态加载的功能补丁包（FAT32 回退 WL~1.PAT / WL.PAT；删掉即 100% 原厂）
    ├── WL.SKIP                    # [可选] 存在时跳过加载 WL.PATCH（紧急安全模式；FAT32 回退 WL~1.SKI / WL.SKI）
    └── LUTS/
        ├── PHOTO/
        │   └── LUT01.ZLUT..LUT08.ZLUT   # [可选] Photo 3D LUT 8 槽自定义 .ZLUT v2（FAT32 回退 .ZLT / ~1.ZLU）
        ├── VIDEO/
        │   └── LUT02.ZLUT..LUT08.ZLUT   # [可选] Video Log LUT Slot 2..8 自定义 .ZLUT v2（Slot 1 固定内置 Rec.709）
        └── LOG_LUT.ZLUT                 # [兼容] 旧路径回退至 Video Log LUT Slot 2
```

> **关于 Custom-DISP**：Nikon Z5 II (EXPEED 7) 原厂已内置完整的自定义显示屏循环（菜单 `d16`/`d17`/`g15`/`g16`：Display 1–5、波形图、直方图、虚拟水平仪、网格），因此本项目不重复实现。

### 2.3 验证状态说明

- **已在 QEMU 完整实测通过**：
  - `tools/selftest.py` 全量通过（**63/63** 宿主机单元测试 + AArch64 编译链接 + 重打包独立校验 + 全 4 预设 dry-run）；
  - Flash-Once 加载器 5 重安全门控（`NO_FILE` / `BAD_CRC` / `BAD_ID` / `WL.SKIP` / `OK`）与 `eg2270_loader.bi + WL.PATCH`、`eg2270_full.bi` 双构建形态实机启动；
  - 8 槽 Photo 3D LUT 与 8 槽 Video Log LUT 通过 `QSD2` 虚拟文件系统加载 15 份 `.ZLUT v2`（含自定义名称、CRC32 拒收损坏文件、8 槽全部 LiveView 实时调色像素差异两两可区分、OFF 哨兵像素清零、SNOR Word 2 断电持久与重启重同步、空槽安全透传）；
  - Photo 3D LUT 静态 JPEG 编码前挂钩在客体 RX BL 站位与加载器跳板已验证接线，NV16 烘焙与连续同 PA 去重复位已通过宿主机 C 行为测试验证（注：`qemu-z63` `z9lab` 的硬件 JPEG 寄存器 `0x15E20410..0x15E20434` 为只写模型）；
  - N-RAW OpenGate `0x111` 3:2 + `0x113` 6K/4K 菜单、TENC 系数表、`4032x2688` / `6048x4032` 维度与 NCTG 替换；False Color `0x18A` 与实时 OSD 渲染；Shutter Sound `0x2D5 -> 0x2D7` 切换。
- **需实机插卡最终确认**：由于当前 `qemu-z63` 虚拟 SD 槽为空槽桩，物理 SD 卡读写与硬件 JPEG 编码器实拍成片、真实录像 `NEV` 文件写入及真机 `SNOR_USER 0x54` 音频槽位映射需在实机上做最终确认。

---

## 3. 常用命令速查

### 3.1 自检与构建

```bash
# 列出所有功能模块（按领域标注）与预设组合
python3 patch.py --list

# 全套 5 阶段自检（63 项单元测试 + AArch64 链接 + 加密重打包校验 + 全预设 dry-run）
python3 tools/selftest.py

# 构建完整一体化固件（产物位于 build/full/）
python3 patch.py --preset full

# 构建刷一次加载器 + 动态 SD 补丁（自动校验 loader_id 与 ABI，提示是否需要重刷加载器）
python3 patch.py --build-loader
python3 patch.py --build-patch
python3 patch.py --build-patch --features log,log_lut,photo_lut

# 自由组合功能模块（自动解析依赖并按 FEATURE_ORDER 确定性链接）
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

### 3.3 QEMU 仿真与实时控制

```bash
# 1. 生成 24 色卡传感器输入并启动 full 固件
python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw
./qemu/run_z52.sh --fw build/full/eg2270_full.bi --raw build/colorchecker.raw --color-pipe auto

# 2. 无头启动 + 唤醒 HUD + 导出截图
./qemu/run_z52.sh --fw build/full/eg2270_full.bi --headless --wake-hud --timeout 40 --out-png /tmp/z52_hud.png

# 3. 运行时观测、QSD2 虚拟 SD 投递与控制（自动读取 build/full 或 build/sd_card 的 manifest）
python3 tools/z52_ctl.py status
python3 tools/z52_ctl.py arm                                      # 激活门控
python3 tools/z52_ctl.py persist-status                           # 查看 SNOR Word 1 (0x0F0B) & Word 2 (0x0F20)
python3 tools/z52_ctl.py vfs-stage --dir /tmp/z52_zlut_qa         # 批量写入 QSD2 多文件虚拟 SD
python3 tools/z52_ctl.py vfs-status                               # 查看 QSD2 目录与 generation
python3 tools/z52_ctl.py lut-set 4 rescan && python3 tools/z52_ctl.py lut-status
python3 tools/z52_ctl.py log-lut-set 2 force=1 rescan && python3 tools/z52_ctl.py log-lut-status
python3 tools/z52_ctl.py fc-set arri && python3 tools/z52_ctl.py fc-status
python3 tools/z52_ctl.py shutter-set leica && python3 tools/z52_ctl.py shutter-status
python3 tools/z52_ctl.py nraw-set low 4k3x2 force=1 && python3 tools/z52_ctl.py nraw-status
python3 tools/z52_ctl.py loader-inject build/sd_card/Z52/WL.PATCH && python3 tools/z52_ctl.py loader-status
```

---

## 4. 新增功能开发指南

1. 在 `firmware/z52_c120/symbols.py`、`menu_catalog.py` 与 `fw_api.h` 中登记逆向确认的固件符号与原生菜单目录（单一数据源，严禁在 `runtime/` 或 `z52patch/` 硬编码业务常量或 `original_<hex>`）。
2. 在对应领域目录新建 `features/<domain>/<name>/feature.py`（继承 `Feature`）及配套 `.c/.h`：
   - 周期心跳：设置 `tick_fn = "z52_<name>_tick"`，构建期自动汇入 `z52_dispatch.c`；
   - 共享 BL 挂点：重写 `hooks()` 返回 `HookSpec(target_va, orig_callee, fn, stage="before"|"after", priority=50)`，构建期自动合成优先级链 `z52_hooks.c`；
   - 运行时 RAM：设置 `ram_bytes = ...`，构建期由 `RamAllocator` 自动分配不重叠槽位 `Z52_RAM_<NAME>_VA`（自动避让顶端 4 KB `LOADER_RAM_VA`）；
   - 原生菜单项：重写 `menu_items()` 返回 `MenuItemSpec(target=..., kind="choice"|"toggle", ...)`（支持最多 9 项及 `on_open_fn`/`get_option_label_fn`/`get_short_label_fn` 动态标签）；
   - 断电记忆：在 `runtime/z52_persist.h` 分配不重叠位域并调用 `z52_persist_*`（Word 1 `0x0F0B`）或 `z52_persist2_*`（Word 2 `0x0F20`）。
3. 在 `features/__init__.py` 的 `ALL_FEATURES`（及 `PRESETS`）中注册，补充 `tests/test_<name>.py`，运行 `python3 tools/selftest.py` 并在 QEMU 中实测验证。
4. **安全红线**：绝不跳过 `verify_package_pair` 与 QEMU 启动验证直接刷机；默认输出均带 `.DO_NOT_FLASH` 后缀。

---

## 5. 参考项目

- https://github.com/WonderLantern/wonder-lantern-z30
- https://github.com/RdWing/z63patch
- https://github.com/XinmiaoZhao/NikonFirmwarePatch
- https://github.com/J-X-C-Z/Z63-Ultra
