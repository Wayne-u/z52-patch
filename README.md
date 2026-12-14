# Nikon Z5 II (C1.20) Custom Firmware Toolchain

面向 **Nikon Z5 II C1.20** 的模块化自制固件开发、编译链接、加密校验与 QEMU 仿真工具链。

> 原理说明、安全注意事项、Z5 II 关键地址/寄存器/MCU 引脚映射详见 [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md)。

---

## 1. 目录结构

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                     # 统一构建入口（按 --features / --preset 组合编译+校验）
├── z52patch/                    # 纯底层补丁框架（crypto / package / image / linker / builder / verify）
├── firmware/
│   └── z52_c120/                # 目标固件单一数据源（package.json / symbols.py / fw_api.h）
├── runtime/                     # 可复用的运行时底座（无具体业务逻辑）
│   ├── z52_ram.h                # 统一 64 KB 状态 RAM 布局 + 编译期对齐断言
│   ├── z52_gate.c / .h          # 默认 INERT 安全门控 + 心跳入口
│   ├── z52_persist.c / .h       # 共享 SNOR 持久化服务（item 0x0F0B 位域 + CRC8）
│   ├── z52_menu_kit.c / .h      # 通用原生 Video 菜单注入框架（动态插行 + 0x114 子页 + 字体匹配）
│   └── z52_osd.c / .h           # 通用 LiveView OSD 绘图原语
├── features/                    # 自包含的功能模块（增删功能只需增删文件夹）
│   ├── gate/                    # 运行时门控与持久化底座接入
│   ├── log/                     # Multi-Log（S-Log3 / Log3G10 / View Assist / NCTG / 菜单）
│   └── ui_zh/                   # 默认回退语言切至简体中文（纯 .rodata）
├── tools/
│   ├── selftest.py              # 工具链与全预设自检
│   ├── z52_ctl.py               # QEMU QMP/GDB 实时状态观测与控制
│   ├── make_sensor_raw.py       # 真实图片 / 24 色卡转 NZ9RAW1 传感器输入
│   ├── color_eval.py            # 离线 EXPEED 7 色彩管线评估与 16-bit PNG 导出
│   └── archive/                 # 已完成留档的实机抓 Key / PTP / 解包工具
├── qemu/                        # QEMU 仿真启动与配置脚本
├── docs/                        # 技术原理与逆向参考文档
├── origin_bin/ keys_backup/ unpacked_z52/  # [只读] 原始固件与密钥材料（.gitignore 忽略）
└── build/                       # 编译输出与自动生成头文件（.gitignore 忽略）
```

---

## 2. 常用命令速查

所有命令均在工程根目录（`~/Z52_CUSTOM_FIRMWARE`）下执行：

### 2.1 补丁构建与校验

```bash
# 列出所有可用功能模块与预设组合
python3 patch.py --list

# 工具链与全预设自检
python3 tools/selftest.py

# 构建默认完整预设（gate + log + ui_zh），产物位于 build/default/
python3 patch.py --preset default

# 自由组合功能模块（自动解析依赖）
python3 patch.py --features gate                 # 仅门控底座
python3 patch.py --features log                  # 仅 Multi-Log（原厂默认语言）
python3 patch.py --features log,ui_zh --dry-run  # 仅编译链接与检查冲突，不重打包
```

### 2.2 QEMU 仿真与实时控制

```bash
# 1. 启动交互式 GUI 窗口（运行自定义补丁固件）
./qemu/run_z52.sh --fw build/default/eg2270_default.bi

# 2. 使用真实图片或 Macbeth 24 色卡作为传感器输入，并启用实时色彩管线（auto / log / va）
python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw
# 或导入任意实拍图：python3 tools/make_sensor_raw.py --input photo.jpg -o build/photo.raw
# auto 模式：照相模式及视频 SDR/HLG 保持正常 sRGB；切至视频模式并选用 10-bit/RAW + N-Log 后，
# 实时跟随当前 Log 曲线（N-Log / S-Log3 / Log3G10）及菜单 g14「查看辅助 ON/OFF」自动切换平坦 Log / 监看还原
# （交互窗口按 V 键可随时切换照相/视频拨杆，QMP 可发送 mcu-keys "lever=video" / "lever=photo"）
./qemu/run_z52.sh --fw build/default/eg2270_default.bi --raw build/colorchecker.raw --color-pipe auto
# 强制预览平坦 Log 或 View Assist（不限模式，适合快速测色）：
# ./qemu/run_z52.sh --fw build/default/eg2270_default.bi --raw build/colorchecker.raw --color-pipe log
# ./qemu/run_z52.sh --fw build/default/eg2270_default.bi --raw build/colorchecker.raw --color-pipe va

# 3. 离线色卡 ΔE 评估 & 导出 16-bit Log PNG（可直接拖进达芬奇套官方 LUT）
python3 tools/color_eval.py --raw build/colorchecker.raw --out-dir build/color_eval

# 4. 无头启动 + 唤醒 HUD + 导出 1024x682 截图
./qemu/run_z52.sh --fw build/default/eg2270_default.bi --headless --wake-hud --out-png build/hud.png

# 5. 运行时观测/控制（配合 QEMU 启动）
python3 tools/z52_ctl.py status
python3 tools/z52_ctl.py menu-status
python3 tools/z52_ctl.py log-status
python3 tools/z52_ctl.py persist-status
python3 tools/z52_ctl.py log-tables
```

---

## 3. 新增功能开发指南

1. 在 `firmware/z52_c120/symbols.py` 与 `fw_api.h` 中登记新逆向确认的固件符号（全项目共享，无需写 `original_<hex>`）。
2. 新建 `features/<name>/feature.py`（继承 `Feature`）及配套 `.c/.h`：
   - 需要周期心跳：设置 `tick_fn = "z52_<name>_tick"`，构建期自动汇入 `z52_dispatch.c`；
   - 需要运行时 RAM：设置 `ram_bytes = ...`，构建期自动分配不重叠槽位 `Z52_RAM_<NAME>_VA`；
   - 需要原生 Video 菜单项：重写 `menu_items()` 返回 `MenuItemSpec`，底层自动完成插行、字体匹配与子页复用；
   - 需要断电记忆：在 `runtime/z52_persist.h` 分配位域并调用 `z52_persist_get_field()` / `z52_persist_set_field()`。
3. 在 `features/__init__.py` 的 `ALL_FEATURES` 中注册新类，运行 `python3 patch.py --features <name>` 并在 QEMU 中验证。
4. **安全红线**：绝不跳过 `verify_package_pair` 与 QEMU 启动验证直接刷机。

---

## 4. 参考链接
https://github.com/RdWing/z63patch

https://github.com/XinmiaoZhao/NikonFirmwarePatch

https://github.com/J-X-C-Z/Z63-Ultra
