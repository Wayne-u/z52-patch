# Nikon Z5 II (C1.20) Custom Firmware Toolchain

面向 **Nikon Z5 II C1.20 (AArch64 EXPEED 7)** 的模块化自制固件开发、编译链接、加密校验与 QEMU 仿真工具链。架构借鉴 [WonderLantern/wonder-lantern-z30](https://github.com/WonderLantern/wonder-lantern-z30) 的声明式功能单元与共享挂点总线，同时保留 EXPEED 7 原生单遍 C 编译、独立加密校验与全系统 QEMU 仿真闭环。

> 原理说明、架构细节与各功能实测参数见 [docs/FEATURES_AND_ARCH.md](docs/FEATURES_AND_ARCH.md) 及 [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md)。

---

## 1. 目录结构

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       # 统一构建入口（--preset / --features / --build-loader / --build-patch）
├── z52patch/                      # 底层补丁框架
│   ├── crypto.py / package.py / verify.py   # AES-256-CTR、加盐 SHA-1、CRC16 与独立双包校验
│   ├── image.py / linker.py       # 零洞检查、expected 校验、AArch64 ELF 链接重定位
│   ├── builder.py                 # PatchBuilder + Feature 基类 + Cave/RAM 分配器
│   ├── hooks.py                   # 构建期共享 BL 挂点总线（before/after + 优先级链）
│   ├── menu_gen.py                # 声明式三菜单（Photo/Video/Setup）表与动态文本槽生成器
│   └── wl_patch.py                # Flash-Once Loader 与 SD:/Z52/WL.PATCH 打包/重刷检测
├── firmware/z52_c120/             # 目标固件单一数据源（package.json / symbols.py / fw_api.h）
├── runtime/                       # 可复用的运行时底座（无具体业务逻辑）
│   ├── z52_ram.h                  # 统一 64 KB RW 状态 RAM 布局 + 编译期对齐断言
│   ├── z52_gate.c / .h            # 默认 INERT 安全门控 + 心跳分发入口
│   ├── z52_persist.c / .h         # 共享 SNOR 持久化服务（item 0x0F0B 位域 + CRC8）
│   ├── z52_fs.c / .h              # 原生双卡槽 SD FS 封装 + QEMU QSD1 邮箱
│   ├── z52_loader*.c / .h         # 刷一次加载器 + WL52 ABI + 10 固定跳板 + Dual-View W^X
│   ├── z52_menu_kit.c / .h        # 原生三菜单（Photo/Video/Setup）注入框架 + 动态注册
│   └── z52_osd.c / .h             # Display Unit 1 (LCD) YUVA422 OSD 绘图原语
├── features/                      # 按领域分组的自包含功能模块
│   ├── __init__.py                # 确定性 FEATURE_ORDER、互斥冲突校验与预设表
│   ├── core/gate/                 # 运行时门控与 SNOR 持久化底座
│   ├── core/ui_zh/                # 默认回退语言切至简体中文（纯 .rodata）
│   ├── video/log/                 # Multi-Log（S-Log3 / Log3G10 / View Assist / NCTG）
│   ├── video/log_lut/             # ZR 风格视频 Log 多槽位 LUT 监看（内置 3 槽 + SD 槽 4）
│   ├── video/nraw_opengate/       # 4K/6K OpenGate (3:2) & 6K 16:9 N-RAW + V60 低码率档位
│   ├── display/false_color/       # 实时取景伪色监看（ARRI IRE / SmallHD IRE）
│   ├── photo/photo_lut/           # 真 .cube 17³ 3D 照片 LUT（LiveView 预览 + JPEG 直出）
│   └── audio/shutter_sound/       # 自定义电子快门音（Leica M / Mech DSLR / Film Click）
├── tests/                         # 宿主机单元测试（工具链 + 全部功能模块）
├── tools/                         # selftest / z52_ctl / prepare_wav / cube2zlut / color_eval
├── qemu/                          # QEMU 仿真启动与配置脚本
├── docs/                          # 架构设计、功能说明与逆向文档
├── origin_bin/ keys_backup/ unpacked_z52/   # [只读] 原始固件与密钥材料（.gitignore）
└── build/                         # 编译输出与自动生成头文件（.gitignore）
```

---

## 2. 已实现功能与预设

| 预设 | 包含模块 | 说明 |
| --- | --- | --- |
| `base` | `gate` | 仅安全门控与 SNOR 持久化底座 |
| `log` | `gate`, `log` | Multi-Log（原厂默认语言） |
| `default` | `gate`, `log`, `ui_zh` | 稳定主力预设（Multi-Log + 默认简体中文） |
| `full` | `gate`, `log`, `log_lut`, `ui_zh`, `false_color`, `shutter_sound`, `photo_lut`, `nraw_opengate` | 完整功能预设（全部 8 个模块，按 Photo / Video / Setup 三大原生菜单合理分区） |

### 2.1 三大原生菜单分区（已实测零乱码、零裁切）
- **照片拍摄菜单 (`0x01A`)**：
  - `Photo 3D LUT`：`OFF / Cine Teal / Kodak Warm / B&W High`（LiveView 实时 17³ 3D LUT 预览 + 静态 JPEG 编码前原位烘焙）
- **视频录制菜单 (`0x105`)**：
  - `Log type`：`N-Log / S-Log3 / Log3G10`
  - `Video Log LUT`：`OFF / Rec709 / Film / HiCon / Custom`（仅视频 Log 监看预览，不烘焙进视频；`Custom` 槽位支持读取 `SD:/Z52/LUTS/LOG_LUT.ZLUT`）
  - `N-RAW bitrate`：`Normal / Basic / Low / Fine`（对应 1.5 / 1.0 / 0.8 / 2.0 bpp，保 V60 60 MB/s 写入）
  - `N-RAW format`：`4K / 4K OG / 6K / 6K OG`（4K/6K 16:9 与 3:2 OpenGate）
- **设定菜单 (`0x297`)**：
  - `False color`：`OFF / ARRI IRE / SmallHD`（自动避让原生 HUD 与菜单）
  - `Shutter sound`：`Stock / Leica M / Mech DSLR / Film Click`（保持原厂 `固件版本` 原位不受影响）

### 2.2 刷一次加载器与 SD 卡目录约定 (`SD:/Z52/WL.PATCH`)
只需刷一次 `build/loader/eg2270_loader.bi`（176 KB 常驻加载器）；之后增删或更新功能，仅需替换 SD 卡上的 `Z52/WL.PATCH`（无需反复刷机；仅当加载器 ABI/跳板变动时，打包工具才会明确提示重刷加载器）：

```text
SD 卡根目录 (A:\ 或 B:\)
└── Z52/
    ├── WL.PATCH                   # 动态加载的功能补丁包（删掉即恢复 100% 原厂行为）
    ├── WL.SKIP                    # [可选] 存在此空文件时跳过加载 WL.PATCH（紧急安全模式）
    └── LUTS/
        └── LOG_LUT.ZLUT           # [可选] Video Log LUT「Custom」槽位自定义 17³ LUT（cube2zlut.py 生成）
```

> **关于 Custom-DISP**：Nikon Z5 II (EXPEED 7) 原厂已内置完整的自定义显示屏循环（菜单 `d16`/`d17`/`g15`/`g16`：Display 1–5、波形图、直方图、虚拟水平仪、网格），因此本项目不重复实现。

### 2.3 验证状态说明
- **已在 QEMU 完整实测通过**：单次加载器 + `WL.PATCH` 双视图 W^X 动态加载执行、三菜单真按键浏览与勾选、False Color 实时预览与菜单遮挡保护、Photo 3D LUT 实时预览、Video Log LUT 菜单与门控、Custom Shutter Sound DRAM PCM 切换、N-RAW 码率/片门 TENC 表与 NCTG 替换、SNOR 断电重启持久性，以及 51/51 宿主机单元测试。
- **需实机插卡最终确认**：由于当前 `qemu-z63` 虚拟 SD 槽为空槽桩（`[-E-]`），实体 SD 卡文件读写与照片模式硬件 JPEG 编码前烘焙（`0x40C9C89C`/`0x40C9C8E4`）已通过反汇编、单元测试与 QEMU 内存投递验证，实拍成片需在真机上确认。

---

## 3. 常用命令速查

### 3.1 自检与构建

```bash
# 列出所有功能模块（按领域标注）与预设组合
python3 patch.py --list

# 全套宿主机单元测试 + AArch64 链接 + 加密重打包 + 全预设 dry-run 自检
python3 tools/selftest.py

# 构建默认预设 / 完整预设（产物位于 build/default/ 或 build/full/）
python3 patch.py --preset default
python3 patch.py --preset full

# 刷一次加载器 + 动态 SD 补丁（无需反复刷机；自动检测是否需要重刷加载器）
python3 patch.py --build-loader
python3 patch.py --build-patch
python3 patch.py --build-patch --features log,log_lut,photo_lut

# 自由组合功能模块（自动解析依赖并按 FEATURE_ORDER 确定性链接）
python3 patch.py --features log,false_color,photo_lut --dry-run
```

### 3.2 音频 / 3D LUT 素材转换工具

```bash
# 将任意 WAV 转为 Z5 II 48 kHz 16-bit 立体声快门音（<= 7,712 B）或重新生成内置预设
python3 tools/prepare_wav.py input.wav --out-h custom_shutter.h
python3 tools/prepare_wav.py --gen-builtin

# 将任意标准 Adobe .cube (17³/33³/65³) 转为紧凑 17³ YCbCr 3D LUT（14.7 KB）或重新生成内置 LUT
python3 tools/cube2zlut.py film.cube --out-h custom_lut.h --name "My Film"
python3 tools/cube2zlut.py --gen-builtin
```

### 3.3 QEMU 仿真与实时控制

```bash
# 1. 生成 24 色卡传感器输入并启动 full 固件
python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw
./qemu/run_z52.sh --fw build/full/eg2270_full.bi --raw build/colorchecker.raw --color-pipe auto

# 2. 无头启动 + 唤醒 HUD + 导出截图
./qemu/run_z52.sh --fw build/full/eg2270_full.bi --headless --wake-hud --timeout 40 --out-png build/hud.png

# 3. 运行时观测与控制（自动读取 build/full 或 build/default 的 manifest.json）
python3 tools/z52_ctl.py status
python3 tools/z52_ctl.py arm                                   # 激活门控
python3 tools/z52_ctl.py fc-set arri && python3 tools/z52_ctl.py fc-status
python3 tools/z52_ctl.py lut-set cine_teal && python3 tools/z52_ctl.py lut-status
python3 tools/z52_ctl.py log-lut-set rec709 force=1 && python3 tools/z52_ctl.py log-lut-status
python3 tools/z52_ctl.py shutter-set leica && python3 tools/z52_ctl.py shutter-status
python3 tools/z52_ctl.py nraw-set low 4k3x2 force=1 && python3 tools/z52_ctl.py nraw-status
python3 tools/z52_ctl.py loader-inject build/sd_card/Z52/WL.PATCH && python3 tools/z52_ctl.py loader-status
python3 tools/z52_ctl.py log-status && python3 tools/z52_ctl.py persist-status
```

---

## 4. 新增功能开发指南

1. 在 `firmware/z52_c120/symbols.py` 与 `fw_api.h` 中登记逆向确认的固件符号（全项目共享，禁止硬编码 `original_<hex>`）。
2. 在对应领域目录新建 `features/<domain>/<name>/feature.py`（继承 `Feature`）及配套 `.c/.h`：
   - 周期心跳：设置 `tick_fn = "z52_<name>_tick"`，构建期自动汇入 `z52_dispatch.c`；
   - 共享 BL 挂点：重写 `hooks()` 返回 `HookSpec(target_va, orig_callee, fn, stage="before"|"after", priority=50)`，构建期自动合成优先级链 `z52_hooks.c`；
   - 运行时 RAM：设置 `ram_bytes = ...`，构建期自动分配不重叠槽位 `Z52_RAM_<NAME>_VA`；
   - 原生菜单项：重写 `menu_items()` 返回 `MenuItemSpec(kind="choice"|"toggle", ...)`，自动完成插行、字体匹配、光标复位与子页复用；
   - 断电记忆：在 `runtime/z52_persist.h` 分配不重叠位域并调用 `z52_persist_get_field()` / `z52_persist_set_field()`。
3. 在 `features/__init__.py` 的 `ALL_FEATURES`（及 `PRESETS`）中注册，补充 `tests/test_<name>.py`，运行 `python3 tools/selftest.py` 并在 QEMU 中实测验证。
4. **安全红线**：绝不跳过 `verify_package_pair` 与 QEMU 启动验证直接刷机；默认输出均带 `.DO_NOT_FLASH` 后缀。

---

## 5. 参考项目

- https://github.com/WonderLantern/wonder-lantern-z30
- https://github.com/RdWing/z63patch
- https://github.com/XinmiaoZhao/NikonFirmwarePatch
- https://github.com/J-X-C-Z/Z63-Ultra
