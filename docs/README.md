# Nikon Z5 II (C1.20) 自定义固件文档总索引

本目录收录 **Nikon Z5 II C1.20 (AArch64 EXPEED 7)** 自制固件项目的全部架构设计、逆向工程记录与开发测试手册。返回项目主页与快速开始命令请见 [../README.md](../README.md)；**AI 编程代理（Coding Agent）开发规范与红线速查**请见 [../AGENTS.md](../AGENTS.md)。

---

## 1. 文档导航与职责边界

本项目按 **“架构总览 → 专题逆向 → 工程速查 → 测试避坑”** 严格划分 6 份核心文档，避免底层地址表或原理说明在多处重复维护：

| 文档 | 定位与职责范围 | 适用读者 |
| --- | --- | --- |
| [FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md) | **架构与功能总览**：三层解耦规范、64 槽 Flash-Once Loader 与 `WL.PATCH`、State RAM 严格分区（`+0xD000` / `+0xE000` / `+0xF000`）、共享 Hook 总线（`bl`/`b_call`/`b_tail_regs`）、双字 SNOR 持久化与全部 8 个功能模块设计摘要 | 所有开发者、架构评审 |
| [Z52_IMX410_SENSOR_MODES.md](Z52_IMX410_SENSOR_MODES.md) | **传感器读出与限制分析**：Z5 II C1.20 ROM 中全部 IMX410 传感器读出模式清点、硬件物理天花板（非堆栈读出 / 双 UHS-II SD / EXPEED 7 带宽）与 Nikon 软件限制可挖掘矩阵 | OpenGate、高帧率/高码率视频研究者 |
| [Z52_ISP_DISP_COLOR_RE.md](Z52_ISP_DISP_COLOR_RE.md) | **ISP / DISP 色彩管线逆向全纪录**：EXPEED 7 `MIPU_LV` (`0x15140000`) 与拍照 `MIPU` (`0x15100000`) 物理隔离、`M1`/`RGB65`/`CPXS` 结构、DISP View Assist 四级硬件管线（Mode-1/Mode-0 & EVF OLED 校准）、机内 `.ZLUT` 拟合算法、MMU `0x0C/0x0E` 缓存别名与 60-FPS NEON / 四面体 JPEG 烘焙 | Photo LUT、Video Log LUT、Multi-Log、False Color 开发者 |
| [Z52_UI_AND_MENU_RE.md](Z52_UI_AND_MENU_RE.md) | **原生 UI 与菜单引擎逆向参考**：四域隔离叶级子页（`0x0BC`/`0x114`/`0x23F`/`0x2D7`）、原生 `0x111` 视频文件类型与 `0x113` 画面尺寸/帧频扩展、`0x2ED` 固件版本页第 4 行状态栏及动态文本槽（`271..299`） | 新增菜单项、UI 扩展开发者 |
| [Z52_TECHNICAL_NOTES.md](Z52_TECHNICAL_NOTES.md) | **SoC 与固件底层速查**：内存映射、实机 MMU 页表铁证（`MAIR_EL1` + `dumps/pt_head.bin`）、固件加密/打包/启动链路、Dual-View W^X 机制与硬件外设基址速查 | 工具链维护者、底层逆向人员 |
| [DEV_TESTING_AND_PITFALLS.md](DEV_TESTING_AND_PITFALLS.md) | **开发测试与实机踩坑录**：单遍构建、`tools/selftest.py` 5 阶段验证、最小 ELF64 反汇编方法、QEMU 自动化测试（QMP / GDB / `QSD1` / `QSD2`）及已解决的实机陷阱（`0x08` 非缓存延迟、DISP 格式/裁剪、Z5 II vs Z6III 差异等） | 日常开发、QA、实机排障 |

---

## 2. 推荐阅读路径

- **首次接手 / 快速上手**：[../README.md](../README.md) → [FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md) → [DEV_TESTING_AND_PITFALLS.md](DEV_TESTING_AND_PITFALLS.md)
- **开发 0% CPU 硬件色彩 / 监看功能**：[FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md) → [Z52_ISP_DISP_COLOR_RE.md](Z52_ISP_DISP_COLOR_RE.md)
- **研究 OpenGate / N-RAW / IMX410 传感器模式**：[FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md) → [Z52_IMX410_SENSOR_MODES.md](Z52_IMX410_SENSOR_MODES.md)
- **扩展原生相机菜单与 HUD 状态显示**：[Z52_UI_AND_MENU_RE.md](Z52_UI_AND_MENU_RE.md)
- **排查底层 MMU、缓存一致性、Loader 或固件封装问题**：[Z52_TECHNICAL_NOTES.md](Z52_TECHNICAL_NOTES.md) → [DEV_TESTING_AND_PITFALLS.md](DEV_TESTING_AND_PITFALLS.md)

---

## 3. 文档维护原则

1. **单一数据源（Single Source of Truth）**：所有 Z5 II C1.20 虚拟地址与常量以 `firmware/z52_c120/`（`fw_api.h`、`symbols.py`、`z52_*_addrs.h`）及 `runtime/z52_ram.h`、`runtime/z52_loader_api.h` 为唯一真相源；文档引用必须与代码完全一致。
2. **禁止跨文档堆砌重复大表**：`README.md` 与 `FEATURES_AND_ARCH.md` 聚焦结构、接口与关键指标，详细反汇编字节与寄存器位域下沉至对应的专题文档（`Z52_IMX410_SENSOR_MODES.md`、`Z52_ISP_DISP_COLOR_RE.md`、`Z52_UI_AND_MENU_RE.md`、`Z52_TECHNICAL_NOTES.md`）。
3. **验证驱动更新**：凡修改 Loader ABI（`loader_id`）、Hook 槽位数量、State RAM 分区或测试数量时，需同步核对 `build/loader/loader_manifest.json` 与 `python3 tools/selftest.py` 实测结果后再更新文档。
