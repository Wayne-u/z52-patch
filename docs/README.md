# Z5 II C1.20 文档索引

[项目首页与构建](../README.md) · [功能清单与路线图](FEATURE_STATUS.md) · [代理开发规范](../AGENTS.md)

## 1. 总览与路线图

| 文档 | 内容 | 核对依据 |
| --- | --- | --- |
| [项目首页与构建](../README.md) | 仓库目录、快速开始、静态与 Loader v2 构建、SD 卡布局、机身菜单速查与资源制备 | `patch.py`、`features/__init__.py`、`tools/cube2zlut.py` |
| [功能清单与路线图](FEATURE_STATUS.md) | **单一事实源**：已实现 / 开发中 / 待开发 / 硬件边界总表、Host/QEMU/实机三端矩阵与全仓库资源预算 | `features/__init__.py`、`firmware/z52_c120/loader_slots.py` |
| [代理开发规范](../AGENTS.md) | 交接红线、Loader 功能边界、依赖方向、Pure-RO 检查、实现与实机/仿真边界 | 全仓库开发约束 |

## 2. 架构与测试排障

| 文档 | 内容 | 核对依据 |
| --- | --- | --- |
| [架构、Loader v2 与状态分配](FEATURES_AND_ARCH.md) | 三层架构、9 个模块入口、静态/动态 v2 构建流程、73→38 稀疏逻辑槽与 4 种挂点原语（含 `b_cond_skip`）、64 KiB 状态 RAM 与双字 SNOR | `firmware/z52_c120/loader_slots.py`、`runtime/z52_ram.h`、`z52patch/wl_patch.py` |
| [测试与排障](DEV_TESTING_AND_PITFALLS.md) | **唯一构建数字记录**：当前 v2 核验记录、QEMU 快速验证/菜单坐标与 QMP-GDB 自动化、ROM 调用点复核、27 条故障根因与历史归档回归 | 同版 manifest、`tools/selftest.py`、`tools/z52_ctl.py` |

## 3. 子系统深度参考

| 文档 | 内容 | 核对依据 |
| --- | --- | --- |
| [底层格式、代码洞、MMU 与 QEMU 适配](Z52_TECHNICAL_NOTES.md) | 原厂包与 5 成员、代码洞与冷启动拷贝、MMU 页表与 WB/NC 别名、RTOS/外设调试地址、`WL52` v2 头、合成 SNOR 与 QEMU 硬件差异 | `firmware/z52_c120/package.json`、`symbols.py`、`runtime/z52_mem.h` |
| [原生菜单与动态文本](Z52_UI_AND_MENU_RE.md) | 普通菜单声明与事件表、页号定位、动态文本槽、固件版本页（`0x2ED`）、N-RAW 原生行表、视口/字库/绑定排障 | `firmware/z52_c120/menu_catalog.py`、`z52patch/menu_gen.py`、`runtime/z52_menu_kit.c` |
| [ISP、DISP 与色彩管线](Z52_ISP_DISP_COLOR_RE.md) | `.ZLUT v1/v2/v3`、`MIPU_LV` 照片预览拟合、Multi-Log 录制曲线与 ΔE00 实机校准、DISP View Assist Mode-0/1、伪色 NEON 与 JPEG 四面体插值 | `runtime/z52_isp_mipu.c`、`z52_disp_va.c`、`z52_lv_pipe.c`、`z52_lut_io.c` |
| [IMX410 传感器、N-RAW 与 OpenGate](Z52_IMX410_SENSOR_MODES.md) | 菜单到传感器切换阶段、预览/NEV/兼容保存、MP4 代理限制与验收、Area/前端块/跳转表、帧率/码率/内存池与 Z6 III 移植边界 | `firmware/z52_c120/z52_og_addrs.h`、原厂 MAIN |

## 4. 专项设计与研究档案

| 文档 | 内容 | 核对依据 |
| --- | --- | --- |
| [RAW 预拍与 Loader v2 架构设计](RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md) | 原生画质联动交互、前后端/预拍环/HE 长度/描述符/生命周期证据、静照 P1–P6 槽与 `b_cond_skip` 设计论证、旧版卡死与修复复测 | `runtime/z52_still.{h,c}`、`features/photo/raw_precapture/`、Loader v2（按同版 manifest 配对） |
| [RAW 预拍验收计划与实机交接](RAW_PRECAPTURE_AND_LOADER_V2_HANDOFF.md) | 里程碑总览（B0→Q1+E2E 已完成，余 O1/T1/P1）、T1 六格实机取样矩阵、UI-1..UI-6 验收、三层对账、停止条件与回退流程 | [当前核验记录](DEV_TESTING_AND_PITFALLS.md#构建核验记录) |
| [RAW 预拍离线研究档案](research/raw_precapture/D0.md) | 历史离线逆向与静照闭环原始档案：[D0 架构决策](research/raw_precapture/D0.md) · [D0 静态闭环](research/raw_precapture/D0_STATIC_CLOSURE.md) · [R1](research/raw_precapture/R1.md) · [R2](research/raw_precapture/R2.md) · [R3](research/raw_precapture/R3.md) · [R4](research/raw_precapture/R4.md) · [R5](research/raw_precapture/R5.md) | `tools/research/` 只读复核脚本 |

## 阅读与维护约定

- **新手路径**：先看[项目首页](../README.md#从哪里读起)与[功能清单](FEATURE_STATUS.md)，再读[从构建命令到相机启动](FEATURES_AND_ARCH.md#从构建命令到相机启动)。排查机身问题先查[按现象排查](DEV_TESTING_AND_PITFALLS.md#按现象排查)。
- **单一数据源**：具体构建的 ID、体积与测试数字只在[测试与排障](DEV_TESTING_AND_PITFALLS.md)维护；功能完成度与待开发路线只在[功能清单](FEATURE_STATUS.md)汇总；专题页记录稳定结构、地址与推导依据。
- **验证边界**：ROM 存在表项不代表机身支持该模式，QEMU 取景与菜单结果不能替代实机持续录制、真 RAW 解码、物理写卡带宽或散热确认。
