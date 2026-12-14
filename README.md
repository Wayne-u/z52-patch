# Nikon Z5 II (C1.20) Custom Firmware Toolchain

面向 **Nikon Z5 II C1.20 (AArch64 EXPEED 7)** 的模块化自制固件开发、编译链接、加密校验与 QEMU 仿真工具链。架构借鉴 [WonderLantern/wonder-lantern-z30](https://github.com/WonderLantern/wonder-lantern-z30) 的声明式功能单元与共享挂点总线，同时保留 EXPEED 7 原生单遍 C 编译、独立加密校验与全系统 QEMU 仿真闭环。

> 原理说明、架构细节与各功能实测参数见 [docs/FEATURES_AND_ARCH.md](docs/FEATURES_AND_ARCH.md) 及 [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md)。

---

## 1. 目录结构

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       # 统一构建入口（按 --features / --preset 组合编译+校验）
├── z52patch/                      # 底层补丁框架
│   ├── crypto.py / package.py / verify.py   # AES-256-CTR、加盐 SHA-1、CRC16 与独立双包校验
│   ├── image.py / linker.py       # 零洞检查、expected 校验、AArch64 ELF 链接重定位
│   ├── builder.py                 # PatchBuilder + Feature 基类 + Cave/RAM 分配器
│   ├── hooks.py                   # 构建期共享 BL 挂点总线（before/after + 优先级链）
│   └── menu_gen.py                # 声明式原生 Video 菜单表与动态文本槽生成器
├── firmware/z52_c120/             # 目标固件单一数据源（package.json / symbols.py / fw_api.h）
├── runtime/                       # 可复用的运行时底座（无具体业务逻辑）
│   ├── z52_ram.h                  # 统一 64 KB RW 状态 RAM 布局 + 编译期对齐断言
│   ├── z52_gate.c / .h            # 默认 INERT 安全门控 + 心跳分发入口
│   ├── z52_persist.c / .h         # 共享 SNOR 持久化服务（item 0x0F0B 位域 + CRC8）
│   ├── z52_menu_kit.c / .h        # 原生 Video 菜单注入框架（Choice/Toggle + 光标复位）
│   └── z52_osd.c / .h             # Display Unit 1 (LCD) YUVA422 OSD 绘图原语
├── features/                      # 按领域分组的自包含功能模块
│   ├── __init__.py                # 确定性 FEATURE_ORDER、互斥冲突校验与预设表
│   ├── core/gate/                 # 运行时门控与 SNOR 持久化底座
│   ├── core/ui_zh/                # 默认回退语言切至简体中文（纯 .rodata）
│   ├── video/log/                 # Multi-Log（S-Log3 / Log3G10 / View Assist / NCTG / 菜单）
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
| `full` | `gate`, `log`, `ui_zh`, `false_color`, `shutter_sound`, `photo_lut`, `nraw_opengate` | 完整功能预设（全部 7 个模块，6 项原生 Video 菜单项） |

> **关于 Custom-DISP**：Nikon Z5 II (EXPEED 7) 原厂已内置完整的自定义显示屏循环（菜单 `d16`/`d17`/`g15`/`g16`：Display 1–5、波形图、直方图、虚拟水平仪、网格），因此本项目不重复实现。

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
python3 tools/z52_ctl.py shutter-set leica && python3 tools/z52_ctl.py shutter-status
python3 tools/z52_ctl.py nraw-set low 4k3x2 force=1 && python3 tools/z52_ctl.py nraw-status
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
