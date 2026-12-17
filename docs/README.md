# Z5 II C1.20 文档索引

[快速开始与构建](../README.md) · [代理开发规范](../AGENTS.md)

| 要做的事 | 查阅 | 核对依据 |
| --- | --- | --- |
| 选择模块、分配 RAM、注册挂点 | [功能与架构](FEATURES_AND_ARCH.md) | `features/__init__.py`、`runtime/z52_ram.h`、`firmware/z52_c120/loader_slots.py`、`z52patch/wl_patch.py` |
| 核对 Loader、运行 QEMU、排查卡死 | [测试与排障](DEV_TESTING_AND_PITFALLS.md) | 同一构建的 manifest、`tools/selftest.py`、`tools/z52_ctl.py` |
| 查传感器计划、读出尺寸和码率表 | [IMX410 与 N-RAW](Z52_IMX410_SENSOR_MODES.md) | `firmware/z52_c120/z52_og_addrs.h`、原厂 MAIN |
| 核对 RAW 预拍与 Loader v2 设计 | [正式版交互与架构](RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md#01-正式版交互与文件结果) | `runtime/z52_still.{h,c}`、`features/photo/raw_precapture/`、Loader v2（`0x325d8374`） |
| 接手 RAW 预拍研究与后续开发 | [Agent 交接与任务卡](RAW_PRECAPTURE_AND_LOADER_V2_HANDOFF.md) | 任务依赖、验收与回退、[当前核验记录](DEV_TESTING_AND_PITFALLS.md#构建核验记录) |
| 查 RAW 预拍 D0 决策、静态闭环与 R1–R5 证据 | [D0 架构决策与综合评审](research/raw_precapture/D0.md) · [D0 静态闭环](research/raw_precapture/D0_STATIC_CLOSURE.md) | 独立分报告：[R1](research/raw_precapture/R1.md) · [R2](research/raw_precapture/R2.md) · [R3](research/raw_precapture/R3.md) · [R4](research/raw_precapture/R4.md) · [R5](research/raw_precapture/R5.md) |
| 调整拍照或视频色彩、伪色和 JPEG | [ISP 与 DISP](Z52_ISP_DISP_COLOR_RE.md) | `runtime/z52_isp_mipu.c`、`z52_disp_va.c`、`z52_lv_pipe.c` |
| 修改菜单、事件、文本或版本页 | [原生菜单](Z52_UI_AND_MENU_RE.md) | `firmware/z52_c120/menu_catalog.py`、`z52patch/menu_gen.py`、`runtime/z52_menu_kit.c` |
| 查包格式、代码洞、MMU 和外设 | [底层技术参考](Z52_TECHNICAL_NOTES.md) | `firmware/z52_c120/package.json`、`symbols.py`、`runtime/z52_mem.h` |

只在[测试记录](DEV_TESTING_AND_PITFALLS.md)维护具体构建的 ID、体积和测试结果。专题页记录稳定的结构和推导依据。ROM 中存在表项不代表机身支持该模式，QEMU 取景结果也不能证明实机能持续录制。

## 后续可开发功能

- [传感器与编码](Z52_IMX410_SENSOR_MODES.md#后续可开发功能) 保留 H.265 3:2 OpenGate、自定义码率、C15/C30 预拍 RAW、ProRes、反挤压和 200/240p 的候选规格、ROM 依据与移植限制。
- [色彩与监看](Z52_ISP_DISP_COLOR_RE.md#后续可开发功能) 保留 Picture Control、黑白滤镜、暗房调色、HDR 转 SDR、示波器、波形图、斑马纹和拍照伪色方案。

## 阅读与维护

第一次看代码先读[项目目录](../README.md#从哪里读起)，再看[从构建命令到相机启动](FEATURES_AND_ARCH.md#从构建命令到相机启动)。排查机身问题先按[现象定位](DEV_TESTING_AND_PITFALLS.md#按现象排查)，原编号、根因和自动化脚本仍在同页。

地址以目标固件和源码为准。重复参数表只维护一份，其他页面链接到对应专题。保留各专题独有的推导、候选方案、负面结果和历史测试条件。实现变化时区分旧记录与现行行为，构建数字以匹配的 manifest 和自检日志更新。
