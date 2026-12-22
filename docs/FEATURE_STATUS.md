# Z5 II C1.20 功能清单与路线图

本页是功能状态的唯一事实源。各版本的验证记录见 [CHANGELOG](CHANGELOG.md)，实现细节见对应专题。

状态说明：**通过**表示已在该环境验证；**—**表示该环境无法验证或不适用。QEMU 使用 SD 桩、JPEG 寄存器桩和 TCG 计时，无法落盘真实 DCIM 文件。

## 一、已实现功能

全部模块都在 `full` 预设中。`ui_zh` 改写原厂只读表，只能静态构建。

| 模块 | 功能 | 宿主 | QEMU | 实机 | 专题 |
| --- | --- | :---: | :---: | :---: | --- |
| 常驻 Loader v2 | 刷一次的常驻加载器，按 `loader_id` 配对加载 `SD:/Z52/WL.PATCH`，异常时全部透传原厂 | 通过 | 通过 | 通过 | [架构](ARCHITECTURE.md#挂点与加载) |
| `gate` | 开机门控、暖唤醒清零、持久化、版本页 `0x2ED`、取景帧缓存 | 通过 | 通过 | 通过 | [架构](ARCHITECTURE.md#状态-ram) |
| `ui_zh` | 简体中文界面与英文 ASCII 字库修正 | 通过 | 通过 | 通过 | [菜单](reference/UI_MENU.md#中日文界面下的-ascii-标签字库fw_lang_en--1) |
| `log` | Multi-Log 录制曲线：N-Log / S-Log3 / Log3G10，已用 40 色色卡做 ΔE00 校准 | 通过 | 通过 | 通过 | [ISP](reference/ISP_COLOR.md#视频录制曲线) |
| `log_lut` | 16 槽视频监看 LUT（内置 `01: Rec.709` 走 0% CPU 硬件 DISP View Assist；槽 `02..16` 机内 `.cube` 直接烘焙 `.ZVL` v3 17³ 四面体 3D LUT，固定 Log `[64..192]` 色度窗、SWAR 4×2 色度子网格 + 全分辨率 NEON 亮度，仅 Log 色调生效、SDR/H.264/HLG 自动跳过，取景与 Log/代理回放同步生效） | 通过 | 未测（用户实机验证） | 通过（H.265 24/30/60/120p、N-RAW、`g11` 开关、SDR/HLG 跳过、代理与回放） | [ISP](reference/ISP_COLOR.md#视频监看) |
| `photo_lut` | 16 槽照片 2A LUT（纯导入库，无内置预设，机内 `.cube` 流式 OKLab 拟合 4 档强度 `.ZPL` 导入/删除，优先取文件名 并中段省略优化名称，默认原生 Stage-0 Neutral `0x03C2` 注入与 Stage-2 曲线隔离、HUD `[PC] LUT`） | 通过 | 通过（列表与返回） | 待实机验证 | [ISP](reference/ISP_COLOR.md#照片预览) |
| `photo_fx` | 白柔/黑柔光滤镜（`1/4`、`1/2`、`1`）与胶片颗粒（Fuji 400 / HP5 三档）：支持实时取景监看（槽 53 处理队列保留帧、16 像素 NEON 叠加内核、槽 17 复核并提交、动态颗粒）与单拍 JPEG 预编码（槽 0/1，HSFC+ 自动旁路），Assist 下方独立 OSD 徽标 `(MIST)`/`(GRN)`/`(M+G)`；HSFC+ C15/C30 下同时旁路取景预览与徽标，切回其他模式自动恢复 | 通过（含 C15/C30 禁用与恢复） | 通过（含 C15/C30 帧计数冻结、状态清零及徽标清除/恢复） | 通过（柔光、HP5 高及叠加均稳定无闪烁，保留约一帧延迟；C15/C30 取景旁路待实机确认） | [ISP](reference/ISP_COLOR.md#伪色与-jpeg) |
| `false_color` | ARRI IRE / SmallHD IRE 实时取景伪色，60 FPS | 通过 | 通过 | 通过 | [ISP](reference/ISP_COLOR.md#伪色与-jpeg) |
| `shutter_sound` | 16 槽电子快门音（`OFF` + 3 个内置预设 + 槽 `4..16` 机内 `.wav` 重采样 `.ZSM` 导入/删除，不动源文件） | 通过 | 未测（用户实机验证） | 待实机验证 | [PITFALLS](PITFALLS.md#p-aud-01-电子快门无声) |
| `nraw_opengate` | FX 4K/6K 的 16:9 与 3:2 OpenGate N-RAW、4 档码率、兼容保存、MP4 代理 SAR | 通过 | 通过 | 通过 | [传感器](reference/SENSOR_VIDEO.md) |
| `raw_precapture` | C15/C30 零重压缩 HE RAW 预拍，联动原生画质、释放模式与 d3 | 通过 | 通过（无法写卡） | 通过 | [静照](reference/STILL_CAPTURE.md) |
| LiveView HUD | 6K/4K OpenGate 原生图标、`S·LOG3`/`LOG3G10` 曲线名、`(FC)`/`(LUT)` 徽标 | 通过 | 通过 | 通过 | [菜单](reference/UI_MENU.md#liveview-hud-与原生菜单解锁隐藏开发指南可复用接口) |

已知限制：

- MP4 代理只修正 H.264 SPS 的 SAR（`27:32`），编码仍为 `1920×1080`，见[代理限制](reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法)。
- RAW 预拍只用 HE 压缩。C30 RAW+JPEG 的生成率高于 SD 卡写速，长时间连拍会积压，见[带宽估算](reference/STILL_CAPTURE.md#内存池与带宽)。

## 二、待开发功能

以下方向只有 ROM 线索，尚未编写代码。研究期遵守 [Loader 功能边界](../AGENTS.md#安全与兼容性)，未经同意不新增常驻挂点。

| 候选方向 | 域 | 难度 | 已知线索 | 主要待解问题 | 依据 |
| --- | --- | --- | --- | --- | --- |
| H.265 3:2 OpenGate | `video` | 中（高优先） | 候选 `3840×2560` / `4800×3200`，24/25/30p，8/10-bit，目标 200–320 Mbps；前端对照 `BLOCK_OPEN` 与分类器 `9→8`；池 `0x49`、`0x50` | 缩放器、压缩帧面步长、HEVC 编码描述符、NCTG 元数据与机内回放尺寸 | [传感器](reference/SENSOR_VIDEO.md#h265-32-opengate) |
| 原生 3:2 方形像素 MP4 代理 | `video` | 中 | 替代仅改 SAR 的 `1920×1080` 代理 | 先用实机 NEV/MP4 同帧比对确认裁剪，再追踪 ISP 裁剪、缩放与编码器输入 | [代理限制](reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法) |
| H.265 自定义码率 | `video` | 低–中 | 码率表 `0x428D03C8`（61×36 B；4K 29.97p 8-bit 180 Mbps / 10-bit 225 Mbps） | 录制预算、剩余时间、文件分段与回放标记一致性 | [传感器](reference/SENSOR_VIDEO.md#h265-自定义码率) |
| 变形宽银幕反挤压监看 | `display` | 中 | 倍率 1.33× / 1.5× / 1.8× / 2.0×，录制几何不变 | DISP Direct Input 窗口与遮罩；16:9、3:2、LCD、EVF 与回放一致性 | [传感器](reference/SENSOR_VIDEO.md#变形宽银幕反挤压与高速视频) · [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| 高级 Picture Control / 黑白滤镜 | `photo` | 中 | 复用 `MIPU_LV`（`M1` + 65 点 `RGB65` + 32 扇区 `CPXS`） | 与 Still ISP 隔离，避免与 `photo_lut` 重复调色 | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| HDR PQ / HLG 转 SDR 监看 | `display` | 中 | DISP Curve A + 3×3 矩阵 + Curve B | Q10 限幅、高光压缩、负分量与 EVF 校准 | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| 矢量示波器 / 波形 / 直方图 / 斑马纹 | `display` | 中高 | WB 别名、取景帧提交、`z52_osd` 叠加层，1/4 下采样 | 60 fps / ≤0.4 ms 预算，与伪色和原厂 HUD 的冲突 | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| 拍照实时伪色 | `photo` / `display` | 中 | 复用 8-bit NEON 伪色 | 半按、释放、回放时的 `disp_state` 与 DMA 缓冲归属，不污染 JPEG 与 RAW | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| ProRes 422 HQ / 422 / LT / Proxy / RAW HQ | `video` | **高风险** | VFT 4/5、码率表 `0x42984860`、MOV 模板（`apch`/`aprh`）、`BProResCodecService`（`0x40D1F360`） | 硬件编码器是否响应未证实，超时可能卡死；SD 带宽受限 | [传感器](reference/SENSOR_VIDEO.md#prores-422-hq422ltproxy-与-raw-hq) |
| 1080p 200/240p 高速视频 | `video` | **高风险** | H.265 码率表含 `1920×1080 @ 240000/1001`（`0x428D07B8` / `0x428D0B18`） | Area 8 读出仅 672 行，拉到 1080 行画质损失大；音视频同步 | [传感器](reference/SENSOR_VIDEO.md#变形宽银幕反挤压与高速视频) |

## 三、硬件边界与排除项

| 项目 | 结论 | 依据 |
| --- | --- | --- |
| FX 6K60 / FX 4K60 | 硬件读出不支持 | IMX410 非堆栈，12-bit 全宽约 30 fps；几何表无 FX 4K60 抽行路径（`6064×1138` 仅用于 FHD 60p），DX 4K60 走 `4000×2256`。见[移植边界](reference/SENSOR_VIDEO.md#z5-ii-与-z6-iii-移植边界) |
| 高速 14-bit（>16.6 fps）/ <10 ms 全幅读出 | 硬件读出不支持 | `0x41146A1C/6B0C` 限制全像素 14-bit ≤16.60 fps |
| Custom-DISP | 无需开发 | 原厂已内置 `d16`/`d17`/`g15`/`g16` |

## 四、资源预算

基线见 [CHANGELOG「当前版本」](CHANGELOG.md#当前版本)。全部代码保持 `data = 0 B, bss = 0 B`。更换版本后用同版 manifest 重新核对下表。

| 资源 | 容量 | 当前占用 | 余量 | 说明 |
| --- | ---: | ---: | ---: | --- |
| Loader 逻辑槽 | 64 槽 | 53 槽（98 个物理点） | 11 槽 | 槽 19、62 保留原厂语义；槽 3/4/7/9 为 Still MIPU；槽 12/13 为 PC Stage-0 |
| Loader 代码洞（`0x408D4000..0x408FFFFF`） | 180,224 B | 29,144 B | 151,080 B | 门控（含 128 KiB 扩展 RAM 清零）、FS（含目录枚举/unlink）、持久化、版本页、跳板 |
| Loader 状态页（`+0xF000`） | 4,096 B | 3,552 B | 544 B | `st`/`ticks`/`hooks`/`api`/守卫 |
| 主功能区 State RAM（`+0x0100..+0xCFFF`） | 52,992 B | ~48,960 B | ~4,032 B | 绝不侵入 `+0xD000` |
| 扩展功能区 RAM（`0x0A16580000..0x0A1659DFFF`） | 122,880 B | ~5,888 B | ~116,992 B | `early_reset` 清零；顶 8 KiB（`0x0A1659E000`）专供 Layer-2 `z52_ui_kit` |
| 驱动专属 RAM（`+0xD000..+0xEFFF`） | 8,192 B | `MIPU_LV` + `DISP_VA` 各 4 KiB | 0 | 功能区禁入 |
| LUT 池（`0x0A165A0000..0x0A165DFFFF`） | 256 KiB | 照片 16 槽 64 KiB + 暂存 4 KiB + 拟合工作区 60 KiB + 视频当前槽 24 KiB + `.ZVL` v3 暂存 24 KiB + 临时 16 KiB | 64 KiB | 锁在核心区 `0x0A165F0098`；空洞为 `0x0A165C0000`（8 KiB）与 `0x0A165CE000`（56 KiB） |
| SNOR Word 1..4（`0x0F0B/20/2C/4B`，均为 u8 属性项） | 52 bit | 36 bit | 16 bit | Word 3 高 5 位存 16 槽快门音，Word 4 存 16 槽照片/视频 LUT；旧 Word 1/2 兼容位已回收，见[持久化](ARCHITECTURE.md#断电持久化) |

| 模块 | `ram_bytes` | 逻辑槽 | SNOR 位 | 菜单入口 |
| --- | ---: | --- | --- | --- |
| `gate` | 1,600 | 17、53 | 管理四字 | 版本页 `0x2ED` |
| `log` | 3,584 | 43 | W1 8–9 | 视频 `0x105 → 0x114` |
| `false_color` | 64 | 经 `gate` | W1 0–1 | 视频 `0x105` 首屏 |
| `log_lut` | 1,024 | 43、44、63 | W4 5–9 | 视频 `0x105 → 0x114` |
| `ui_zh` | 0 | — | — | — |
| `shutter_sound` | 8,192 | — | W3 8–12 | 设定 `0x2D5 → 0x2D7` |
| `photo_lut` | 512 | 3、4、7、9、12、13、43、49–52 | W4 0–4；W3 6–7 | 照片 `0x01A → 0x0BC`（`Photo LUT` 直选列表、`LUT strength` 四档） |
| `photo_fx` | 192 | 0、1、17、53 | W3 0–2、3–5 | 照片 `0x01A → 0x0BC`（`Mist filter` / `Film grain` 两行循环面板） |
| `nraw_opengate` | 32,592 | 24 个：2、5、6、8、11、16、19、20、25–28、37、45、47、54–62 | W1 6–7、10–11；W2 8–12 | 原生 `0x111`、`0x113` |
| `raw_precapture` | 5,888 | 30–42 | — | 原生 `0x01A`、`0x02D` |

槽号取自同版 `gen/z52_wl_entry.c`，`full` 共注册 87 个回调。槽 37 由 `nraw_opengate` 与 `raw_precapture` 共享。
