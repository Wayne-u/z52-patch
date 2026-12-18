# Z5 II C1.20 功能清单与路线图

> **单一事实源**：集中记录本仓库全部功能模块、常驻基础设施与候选方向的当前状态、资源占用及 **宿主（Host）/ QEMU / 实机（Hardware）** 三端验证情况。具体构建 ID、SHA-256、CRC32 与回归日志见[构建核验记录](DEV_TESTING_AND_PITFALLS.md#构建核验记录)。
>
> [项目首页](../README.md) · [文档索引](README.md) · [架构与状态分配](FEATURES_AND_ARCH.md) · [测试与排障](DEV_TESTING_AND_PITFALLS.md) · [开发规范](../AGENTS.md)

## 状态图例

- **已实现（稳定）**：已纳入预设或常驻基础设施，宿主与无头 QEMU 闭环通过，无已知结构性阻断（实机状态按实测如实标注）。
- **开发中 / 实验性**：代码已实现并完成宿主与无头 QEMU 验证，但关键物理硬件行为（成片解码、写卡带宽、传感器实拍或扬声器/散热）仍待实机验收。
- **待开发（规划中）**：已有 C1.20 ROM 逆向线索或可行性评估，尚未编写固件代码。
- **硬件边界 / 排除**：受 IMX410 读出机制限制或原厂已完整内置，不列入开发目标。

---

## 一、已实现功能

| 功能 / 模块 | 所属域与预设 | RAM / 逻辑槽 / SNOR / 菜单 | 宿主（Host） | 无头 QEMU（桩+TCG） | 实机（Hardware） | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| **常驻 Loader v2**（`runtime/z52_loader.{h,c}`） | 常驻基础设施（独立 `--build-loader`） | Loader 页 `3,544 / 4,096 B`；代码洞 `22,168 / 180,224 B`；**73 物理点 → 38 稀疏逻辑槽**（余 26 槽）；0 新增 SNOR；复用版本页 `0x2ED` | **通过**：`abi_version=2`，`loader_id=0xf8804223`，H1 强配对校验 + 原子发布，`NO_FILE`（10 次/~5 s）与 `READ_ERR`（3 次/~1.5 s）有界重试，v1 兼容已彻底清除 | **通过（L3）**：`NO_FILE` / `WL.SKIP`（含 `WL~1.SKI`）/ `BAD_ABI` / `BAD_ID` / `BAD_CRC` 全透传；`WL~1.PAT` 与动态加载 `OK`（`7T/57H`） | **待复测**：升级或变更 `loader_id` 须重刷匹配的 `eg2270_loader.bi` 并同步替换 `WL.PATCH`（旧版 v1 `0x2bad793d` / v2 `0x325d8374` 已归档） | [架构](FEATURES_AND_ARCH.md#挂点与加载) · [底层参考](Z52_TECHNICAL_NOTES.md#启动挂点与动态加载) |
| **`gate`**（开机门控、暖唤醒清零、持久化、取景帧缓存） | `core`；全部预设（动态版位于 Loader 内） | 核心区 `256 B`（`+0x00..+0xFF`）+ 功能区 `1,280 B`（LV 去重环与 NEON 展开表）；2 逻辑槽（`17`, `53`）；管理 SNOR 双字；接管版本页 `0x2ED` | **通过**：Pure-RO、冷启动/暖唤醒清零、`lut_scratch_lock` 移至 `+0x98` 回归 | **通过**：门控 `ARMED`、版本页 `WL`/`CF` 显示、重启/唤醒状态重置 | **待复核（v2）**：核心框架沿用实机基线，`lut_scratch_lock` 新位置待 v2 实机确认 | [架构](FEATURES_AND_ARCH.md#状态-ram) |
| **`ui_zh`**（简体中文界面与字库修正） | `core`；`default`, `full`（**仅静态构建**，改写原厂只读表） | `0 B` RAM；0 逻辑槽；0 SNOR；修改 29 语言表与字体描述符 | **通过**：表偏移与原值校验、静态 `full`/`default` 打包校验 | **通过**：简中界面与英文 ASCII 标签渲染正常（无小写 `q` 异常） | **通过（静态）**：不支持仅靠 `WL.PATCH` 动态安装 | [原生菜单](Z52_UI_AND_MENU_RE.md#中日文界面下的-ascii-标签字库fw_lang_en--1) |
| **`log`**（Multi-Log：N-Log / S-Log3 / Log3G10） | `video`；`log`, `default`, `full` | `3,584 B` RAM；0 独立挂点（轮询 + 共享 `z52_disp_va` Mode-1 基线）；SNOR Word 1 `bits 8..9`；视频菜单 `0x105 → 0x114` | **通过**：表生成、NCTG 写回、ACES 1.3 色域压缩、离线 `color_eval.py` | **通过**：菜单切换、`color-pipe auto` 实时渲染、SNOR 持久化 | **已实机校准 `M1`**（2026-12-17）：40 色色卡 S-Log3 ΔE00 `3.42→1.66`、Log3G10 `3.34→1.53`；校准后新 `WL.PATCH` 闭环复拍待确认 | [ISP 与 DISP](Z52_ISP_DISP_COLOR_RE.md#视频录制曲线) |
| **`log_lut`**（8 槽 Video Log / SDR 监看 LUT） | `video`；`full`（依赖 `gate`, `log`） | `512 B` RAM + DISP 驱动页 `+0xE000`（`4 KiB`）+ LUT 池视频 7 槽；0 独立挂点；SNOR Word 2 `bits 4..7`；视频菜单 `0x105 → 0x114` | **通过**：`.ZLUT v1/v2/v3` 解析、`cube2zlut.py --v3` 电脑端 CIEDE2000 预拟合、机内拟合、Q10 限幅、EVF 校准 | **通过**：`QSD2` 7/7 槽加载、Mode-1 Rec.709（`g14` 联动）与自定义拟合、Mode-0 SDR、`cpu_lv_frames=0`、OFF 恢复 | **部分待复核**：旧版 v1 实机遇 `lut_scratch_lock` 未清零致显示 `Empty`（已修至 `+0x98`），新 `WL.PATCH` 含 `.ZLUT v3` 实机读取待确认 | [ISP 与 DISP](Z52_ISP_DISP_COLOR_RE.md#视频监看) |
| **`photo_lut`**（8 槽 Photo 3D LUT：硬件预览 + JPEG 烘焙） | `photo`；`full` | `512 B` RAM + MIPU 驱动页 `+0xD000`（`4 KiB`）+ LUT 池照片 8 槽；6 逻辑槽（`0`, `1`, `49..52`）；SNOR Word 2 `bits 0..3`（含旧位迁移）；照片菜单 `0x01A → 0x0BC` | **通过**：`MIPU_LV` 拟合、NV16 WB 四面体 17³ 插值、连拍同 PA 去重 TTL、D-cache 维护 C 行为测试 | **通过**：`QSD2` 8/8 `.ZLUT`、`MIPU_LV` S1/S2 回调命中、`lv->photo_lut_va=0`、视频模式自动隔离、JPEG 挂点接线 | **待确认成片**：QEMU JPEG 寄存器为只写桩；实机预览色彩与连拍主图/预览图一致性需实拍确认 | [ISP 与 DISP](Z52_ISP_DISP_COLOR_RE.md#照片预览) |
| **`false_color`**（ARRI IRE / SmallHD IRE 实时取景伪色） | `display`；`full` | `64 B` RAM（复用 `gate` 帧缓存与 8 槽去重环）；经 `gate` 挂点 `53`/`17`；SNOR Word 1 `bits 0..1`；自定义菜单 `0x18A → 0x23F`（斑马纹下方） | **通过**：WB 别名转换与越界拦截、fmt 3/4 白名单、裁剪边界检查 | **通过**：ARRI/SmallHD 命中 `0x0E..` WB 地址、无闪烁、截图色带清晰、`osd.draw_count=0` | **已实机验证（v1 基线）**：WB 别名 + NEON 达 ~1.0–1.5 ms/帧（60 FPS 满帧），修复 10-bit 花屏与 1 槽闪烁；v2 构建待复测 | [ISP 与 DISP](Z52_ISP_DISP_COLOR_RE.md#伪色与-jpeg) |
| **`shutter_sound`**（48 kHz 16-bit 立体声自定义电子快门音） | `audio`；`full` | `8,192 B` RAM（含 7,712 B 64B 对齐 WB PCM 缓冲）；0 挂点（轮询重定向槽 `0..7`）；SNOR Word 1 `bits 2..3`；设定 `0x2D5 → 0x2D7` | **通过**：`prepare_wav.py`、C 行为测试（`0x220A` 门控、槽 `0..7` 重定向、蜂鸣音槽 `8/9` 隔离、静音联动） | **通过**：动态注入 `Leica M` 激活（`slots_redirected=0xff`、`0x220A=1`、蜂鸣音未改）、静音切换与 `Stock` 还原 | **待确认发声**：实机物理扬声器响度与音色待新包确认 | [架构](FEATURES_AND_ARCH.md#功能之间的联动) · [坑 14](DEV_TESTING_AND_PITFALLS.md#14-shutter_sound-实机电子快门无声0x220a-门控空槽与蜂鸣音隔离) |

---

## 二、开发中 / 实验性待实机验证

| 功能 / 模块 | 所属域与构建方式 | RAM / 逻辑槽 / SNOR / 菜单 | 宿主（Host） | 无头 QEMU（桩+TCG） | 实机（Hardware）与阻塞项 | 专题文档 |
| --- | --- | --- | --- | --- | --- | --- |
| **`nraw_opengate`**（FX 4K/6K 16:9 & 3:2 OpenGate N-RAW、4 档码率、兼容保存、MP4 代理 SAR） | `video`；已纳入 `full` 预设 | `32,592 B` RAM（含 4 核兼容保存缓冲）；**23 逻辑槽**（9 共享槽 + 14 独立槽，覆盖 55 物理点，含槽 19/62）；SNOR Word 1 `bits 6..7, 10..11` + Word 2 `bits 8..12`；原生 `0x113` 行表 | **通过**：`test_nraw_opengate` + `nraw_transition.c` 状态切换、兼容保存/恢复、代理 SPS 模板校验 | **通过**：菜单切换 4K/6K 16:9 & 3:2 恢复 `1024×682` 取景、`window_og` 翻转、槽 62 SNOR 兼容保存与冷重启恢复、动态 `full` 46 hooks | **待实机验证**：① 退出菜单恢复取景稳定性（旧版曾报卡死）；② NEV 实拍四处几何标签与持续写入带宽/散热；③ MP4 代理仅修正 SPS SAR `27:32`（编码仍 `1920×1080`），上下视野是否完整未证实 | [IMX410 与 N-RAW](Z52_IMX410_SENSOR_MODES.md) · [代理限制](Z52_IMX410_SENSOR_MODES.md#mp4-代理的限制与验证方法) |
| **`raw_precapture`**（C15/C30 零重压缩 HE RAW 预拍，原生画质联动） | `photo`；**默认不进 `full`**，显式 `--preset full --features raw_precapture` 或 `--features raw_precapture` | `5,888 B` RAM（`+0xB7C0..+0xCEC0 <= +0xD000`）；**7 静照逻辑槽** `30..36`（覆盖 10 物理点 `P1..P6b`，含 2 处 `b_cond_skip`）；**0 新增 SNOR**；**0 新增菜单**（直接联动原厂 `0x06000502` + `d3`） | **通过**：R1–R5 + D0 静态闭环（SDHC DMA 同步、`PID 0x35/0x36` 重试、DX CropArea、P1–P6 审计）；R4 补丁与原厂 NEF 联测、14 组 C 场景；Pure-RO | **通过（Q1 + UI/DEMO E2E）**：动态加载 `57 hooks, 7 ticks`、`Z5RP` 初始化；**UI-1..UI-4 全通过**（`0x06000502` 严格保留、`d3` `0.5s` 精确给出 `C15=8 / C30=15`、Flag `0x1B` 锁定与单拍自动恢复）；DEMO C15 零崩溃/零泄漏；`WL.SKIP` 全透传。<br>**环境限制**：QEMU 无 Z5 II SDHCI 卡仿真（`CARD_INSERTED=0`），无法落盘真实 DCIM `.NEF`/`.JPG` | **旧版实机卡死，候选版待复测**。[卡死复盘与复测](DEV_TESTING_AND_PITFALLS.md#raw-预拍卡死与释放模式键)。待验收项目包括 ① IMX410 真机 TICO HE 有效字节边界（对照 `L_tenc(E)`）与 12b vs 14b 位深；② NX Studio / Lightroom / LibRaw 真解码；③ 物理 UHS-II 写速、GC 长尾停顿、50 ms 刷盘休眠与散热；④ T1 六格矩阵验收 | [设计评审](RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md) · [验收与交接](RAW_PRECAPTURE_AND_LOADER_V2_HANDOFF.md) |

---

## 三、待开发功能（规划与逆向候选）

以下方向均保留既有 ROM 逆向证据与移植风险评估，**尚未实现固件代码**。当前研究期遵守 [Loader 功能边界](../AGENTS.md#安全与兼容性)，未获明确授权前不新增常驻挂点。

| 候选方向 | 归属域 | 原评估难度 / 风险 | 候选目标与已知 C1.20 ROM 线索 | 主要待解边界与前置研究 | 详细依据 |
| --- | --- | --- | --- | --- | --- |
| **H.265 3:2 OpenGate** | `video` | 中等（高优先） | 候选 `3840×2560` / `4800×3200`（24/25/30p，8/10-bit），目标 200–320 Mbps（~25–40 MB/s）；前端对照 `BLOCK_OPEN` 与 FX 分类器 `9→8`；池 `0x49`（`0xFC0000`×42）与 `0x50`（`0x9F3400`×5） | 独立追踪缩放器、压缩帧面步长对齐、HEVC 编码描述符、NCTG 元数据与机内回放尺寸 | [IMX410 §后续可开发](Z52_IMX410_SENSOR_MODES.md#h265-32-opengate) |
| **原生 3:2 方形像素 MP4 代理** | `video` | 中等 | 替代当前仅改 H.264 SPS SAR `27:32` 的 `1920×1080` 代理，生成真正保留完整 3:2 视野的方形像素代理 | 先以实机 NEV/MP4 同帧比对确认当前裁剪行为，再追踪 ISP 裁剪、缩放与代理编码器输入 | [代理限制与验证方法](Z52_IMX410_SENSOR_MODES.md#mp4-代理的限制与验证方法) |
| **H.265 自定义码率** | `video` | 低至中等 | 追踪 H.264/H.265 码率表 `0x428D03C8`（61×36 B；4K 29.97p 8-bit `180 Mbps` / 10-bit `225 Mbps`），为 10-bit 增加 300–400 Mbps 等多档位 | 不改分辨率前提下核对录制预算、剩余时间、文件分段与回放标记一致性 | [IMX410 §后续可开发](Z52_IMX410_SENSOR_MODES.md#h265-自定义码率) |
| **变形宽银幕反挤压监看** | `display` | 中等 | 候选倍率 `1.33× / 1.5× / 1.8× / 2.0×`，保持录制几何不变 | 追踪 DISP Direct Input 窗口与遮罩；分别核对 16:9、3:2、LCD、EVF 及暂停回放一致性 | [IMX410](Z52_IMX410_SENSOR_MODES.md#变形宽银幕反挤压与高速视频) · [ISP/DISP](Z52_ISP_DISP_COLOR_RE.md#后续可开发功能) |
| **高级 Picture Control / 黑白滤镜与暗房调色** | `photo` | 中等 | 复用 `MIPU_LV`（`M1` + 独立 65 点 `RGB65` + 32 扇区 `CPXS`）；红滤镜候选 `M1=[820,180,24]` 配硒/金/棕褐/蓝晒 `RGB65` 曲线 | 保持与 Still ISP 隔离，为 JPEG 生成配套 `.ZLUT` 防止与 `photo_lut` 重复调色 | [ISP/DISP §后续可开发](Z52_ISP_DISP_COLOR_RE.md#后续可开发功能) |
| **HDR PQ / HLG 转 SDR 监看** | `display` | 中等 | 复用 DISP Curve A（输入 EOTF）+ 3×3 矩阵（BT.2020→显示色域）+ Curve B（输出 OETF） | 单通道曲线与 12-bit Q10（`-2048..2047`）限幅约束；需检查高光压缩、负分量与 EVF OLED 校准 | [ISP/DISP §后续可开发](Z52_ISP_DISP_COLOR_RE.md#后续可开发功能) |
| **矢量示波器 / RGB 波形 / 直方图 / 自定义斑马纹** | `display` | 中高 | 复用 WB 别名、取景帧提交与 `z52_osd` Alpha 叠加层，1/4 下采样统计 Y/Cb/Cr | 目标 60 fps / ≤0.4 ms 待实测；需核对 DISP 加锁时机、缓存同步与伪色/原厂 HUD 冲突 | [ISP/DISP §后续可开发](Z52_ISP_DISP_COLOR_RE.md#后续可开发功能) |
| **拍照实时伪色测光** | `photo` / `display` | 中等 | 复用现有 8-bit NEON 伪色映射至拍照实时取景 | 核对半按、释放、回放的 `disp_state` 与 DMA 缓冲归属，确保不污染拍照源、JPEG 与 RAW | [ISP/DISP §后续可开发](Z52_ISP_DISP_COLOR_RE.md#后续可开发功能) |
| **ProRes 422 HQ / 422 / LT / Proxy / RAW HQ** | `video` | **高风险** | ROM 保留 VFT 4/5、码率表 `0x42984860`（5.4K HQ ~2,013 Mbps）、MOV 模板（`apch`/`aprh`）与 `BProResCodecService`（`0x40D1F360`）；`fw_vft_entry` 主动隐藏 6 行 | 硬件编码器时钟/中断/实际响应未证实，超时可能卡死；双 SD 带宽亦受限，须先测硬件响应与超时退出 | [IMX410 §后续可开发](Z52_IMX410_SENSOR_MODES.md#prores-422-hq422ltproxy-与-raw-hq) |
| **1080p 200/240p 高速视频** | `video` | **高风险** | H.265 码率表含 `1920×1080 @ 240000/1001` 行（`0x428D07B8` / `0x428D0B18`） | 传感器 `Area 8` 读出 `2020×672` 仅 672 行，拉升至 1080 行画质损失严重；需核对高速时序与音视频同步 | [IMX410 §后续可开发](Z52_IMX410_SENSOR_MODES.md#变形宽银幕反挤压与高速视频) |

---

## 四、硬件边界与明确排除项

| 项目 | 结论 | 依据 |
| --- | --- | --- |
| **FX 6K60 / FX 超采或抽行 4K60** | 硬件读出不支持 | IMX410 非堆栈传感器 12-bit 全宽限幅 ~30 fps（33.3 ms），现有几何表无 FX 4K60 抽行路径（`6064×1138` 仅对应 FHD 60p）；DX 4K60 走 `4000×2256` 独立路径。见[移植边界](Z52_IMX410_SENSOR_MODES.md#z5-ii-与-z6-iii-移植边界) |
| **高速 14-bit（>16.6 fps） / <10 ms 全幅读出** | 硬件读出不支持 | `0x41146A1C/6B0C` 限幅全像素 14-bit ≤16.60 fps（60.2 ms 帧周期），不可套用 Z6 III 部分堆栈传感器参数 |
| **Custom-DISP 自定义取景显示** | 无需开发 | Z5 II 原厂已完整内置 `d16`/`d17`/`g15`/`g16`，直接沿用原厂功能 |

---

## 五、全仓库资源预算总览

基线：Loader v2（ABI v2，`loader_id = 0xf8804223`，含挂载重试宽限）。全部固件与动态补丁保持 **Pure-RO（`data = 0 B, bss = 0 B`）**。

| 资源类别 | 总容量 / 上限 | 当前占用 | 剩余余量 | 说明 |
| --- | ---: | ---: | ---: | --- |
| **常驻 Loader v2 代码洞**（`0x408D4000..0x408FFFFF`） | `180,224 B` | `22,168 B` | `158,056 B` | 含启动门控、文件系统、持久化、版本页、38 个逻辑槽跳板 |
| **常驻 Loader v2 状态页**（`+0xF000..+0xFFFF`） | `4,096 B` | `3,544 B` | `552 B` | `st(64) + ticks(128) + hooks(3072) + hook_counts(128) + api(144) + retry(8)` |
| **Loader v2 稀疏逻辑槽**（ID `0..63`） | `64 槽` | `38 槽`（73 物理点） | `26 槽` | 31 既有槽 + 7 静照槽 `30..36`；保留槽 `19`、`62` 原语义，槽 `63` 空闲 |
| **功能区 State RAM**（`+0x0100..+0xCFFF`） | `52,992 B` | `full`: `46,736 B`（止 `+0xB790`）<br>`full + raw_precapture`: 止 `+0xCEC0` | `full`: `6,256 B`<br>`+raw_precap`: **`320 B`** | 9 模块明细：`gate(1280)` + `log(3584)` + `fc(64)` + `log_lut(512)` + `ui_zh(0)` + `shutter(8192)` + `photo_lut(512)` + `nraw(32592)` + `raw_precap(5888)`（64B 对齐） |
| **驱动专属 State RAM**（`+0xD000..+0xEFFF`） | `8,192 B` | `MIPU_LV` `4 KiB` + `DISP_VA` `4 KiB` | `0 B` | 严禁功能区侵入 `+0xD000` 以上 |
| **共享 LUT 池**（`0x0A165A0000..0x0A165DFFFF`） | `256 KiB` | 照片 8 槽 `128 KiB` + 视频 7 槽 `112 KiB` + 临时区 `16 KiB` | 固定满配 | 原子锁已迁至核心区 `0x0A165F0098`（开机/唤醒自动清零） |
| **SNOR 持久化 Word 1**（`0x0F0B`） | `13 bits` | `12 bits`（`0..11`） | **`1 bit`**（`bit 12`） | `fc(0..1)`、`shutter(2..3)`、旧迁移(4..5)、`nraw_tier(6..7)`、`log(8..9)`、`opengate(10..11)` |
| **SNOR 持久化 Word 2**（`0x0F20`） | `13 bits` | `13 bits`（`0..12`） | **`0 bits`** | `photo_lut(0..3)`、`log_lut(4..7)`、`nraw_save(8..12)`；`raw_precapture` **0 新增位** |
