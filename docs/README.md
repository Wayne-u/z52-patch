# 文档索引

| 文档 | 内容 |
| --- | --- |
| [项目首页](../README.md) | 简介、快速开始、构建、SD 卡布局、回退、机身菜单速查、LUT 与快门音制备 |
| [开发规范](../AGENTS.md) | 常驻 Loader 边界、依赖方向、纯只读检查、实机与仿真边界 |
| [功能清单](FEATURE_STATUS.md) | 各模块在宿主、QEMU、实机的状态，待开发方向，硬件边界，资源预算 |
| [架构](ARCHITECTURE.md) | 三层代码、模块入口、构建流程、Loader v2 槽模型与跳板、状态 RAM、SNOR 持久化、功能联动 |
| [框架升级计划](FRAMEWORK_UPGRADE_PLAN.md) | Loader v3 单入口分发、构建与移植、设置、[加强版 ViewStack 与双语菜单](FRAMEWORK_UPGRADE_PLAN.md#六加强版-viewstack-与双语菜单)、取景管线、分批验收与工期 |
| [测试指南](TESTING.md) | selftest、QEMU 启动与注入、`z52_ctl`、按键与菜单坐标、RAM 轮询、QMP/GDB 规范、ROM 调用点复核 |
| [故障根因](PITFALLS.md) | 按现象排查，按子系统分组的根因条目（`P-XXX-NN`） |
| [变更记录](CHANGELOG.md) | 各版本的提交、`loader_id` 和结论，含 v1 时代 |

**参考专题**（原厂逆向结果）

| 文档 | 内容 |
| --- | --- |
| [包格式与地址](reference/FIRMWARE_FORMAT.md) | 原厂包与 5 个成员、代码洞与冷启动拷贝、MMU 与 WB/NC 别名、调试地址、`WL52` 头、QEMU 合成 SNOR 与硬件差异 |
| [原生菜单与 HUD](reference/UI_MENU.md) | 菜单声明与事件表、页号、动态文本槽、版本页、N-RAW 行表、视口与字库、LiveView HUD 与 PNG 图标 |
| [ISP 与色彩](reference/ISP_COLOR.md) | `.ZPL`/`.ZVL` 机内拟合、`MIPU_LV`/2A 照片调色、Multi-Log 曲线与 ΔE00 校准、DISP Mode-0/1、伪色与柔光/颗粒 |
| [传感器与视频](reference/SENSOR_VIDEO.md) | 菜单到传感器的切换阶段、预览与 NEV、MP4 代理、Area 与几何表、帧率码率与内存池、Z6 III 移植边界 |
| [静照与 RAW 预拍](reference/STILL_CAPTURE.md) | 交互与文件结果、IMB 内存池与带宽、前后端交接、文件预约、HE 长度、写入与回收、实现要点 |

[archive/raw_precapture/](archive/raw_precapture/D0.md) 是 RAW 预拍实现前的离线研究原文（R1–R5、D0），已冻结，结论以静照专题为准。

## 信息写在哪里

每类信息只在一处维护，其他地方用链接引用。

| 信息 | 位置 |
| --- | --- |
| 功能完成度、三端验证状态、待开发方向、资源预算与模块表 | FEATURE_STATUS |
| 构建快照（提交、`loader_id`、总槽数、物理点数、RAM 汇总） | CHANGELOG「当前版本」，其他文档只放链接 |
| 某个版本做了什么 | CHANGELOG，每版一行 |
| 故障现象、根因、修法 | PITFALLS，新条目按子系统追加 ID，已有 ID 不改 |
| 测试步骤与工具用法 | TESTING |
| 原厂地址、结构、调用关系 | reference/ 下对应专题 |
| 开发约束与红线 | AGENTS.md，其他文档不重复 |

## 维护约定

- 修改代码后同步更新受影响的文档：状态变化改 FEATURE_STATUS，新问题写 PITFALLS，发布版本写 CHANGELOG。
- 已解决问题的多轮尝试不写流水账，在 PITFALLS 中写最终根因，失败的方案各写一句。
- 不写外部通识（SD 速度等级、色彩学基础、厂商手册复述等），只写本项目的参数和结论。
- 大段代码放进 `tools/`，文档只写用法。
- 宿主、QEMU、实机结果分开写。ROM 中存在表项不代表机身支持，QEMU 结果不能替代实机录制、真实 RAW 解码、写卡带宽和散热。
- 提交前运行 `python3 tools/check_docs.py`（`selftest.py` 已包含），检查死链、锚点，以及 CHANGELOG 与 `build/loader/loader_manifest.json` 是否一致（并防止其他活跃文档重复硬编码当前 `loader_id`）。
