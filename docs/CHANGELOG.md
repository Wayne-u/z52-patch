# 变更记录

按时间倒序，每个版本只写日期、提交、`loader_id` 和结论。具体构建的 CRC 与产物以同版 `manifest.json` / `loader_manifest.json` 为准。故障细节见 [PITFALLS](PITFALLS.md)。

`loader_id` 改变时要重刷匹配的 `eg2270_loader.bi`，并同时替换 `SD:/Z52/WL.PATCH`。

## 当前版本

| 项 | 值 |
| --- | --- |
| 提交 | 工作区（2026-12-20，基于 `75dd137`） |
| 常驻 Loader | ABI v2，`loader_id = 0x89ac8530`，51 / 64 逻辑槽，95 个物理调用点 |
| 动态补丁 | `full` 预设含全部 10 个模块，`data = 0 B, bss = 0 B`，8 个周期任务，80 个动态钩子回调，9 项原生菜单 |
| 功能区 State RAM | `full` 用到 `+0xCF40`，距 `+0xD000` 余 192 B（Still MIPU 与自动底色复用 `+0xD000` 驱动专属页，0 功能区增量） |
| 验证 | 宿主 `selftest.py`（104 项，跳过 3 项）通过；无头 QEMU Loader v2 注入 `WL.PATCH`（`8T/80H`、`photo_lut` 自动 `Neutral` 底色 98 次无损覆写 + 强度切换 + OFF 恢复、照片 LUT 列表、柔光及颗粒实体 OK 原地刷新、照片双效果徽标和视频切换）通过；实机待测菜单面板、HUD 徽标、实时预览与成片 |

## Loader v2

| 日期 | 提交 | `loader_id` | 结论 |
| --- | --- | --- | --- |
| 2026-12-20 | 工作区 | `0x89ac8530` | QEMU 工具增加窗口栈、光标、子页事件、画面稳定和取景换帧检查。无头验证照片拍摄页 → 图像品质 → 父页 → 照片取景，全程未确认画质选项。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 照片菜单分为 LUT 直选、强度、柔光和颗粒。后两项随效果开启监看，颗粒固定动态。照片效果徽标独立绘制在 Assist 下方，照片 LUT 仍用槽 43 的 Picture Control 图标。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 新增 Still MIPU 槽 3 `mipu_still_fe_s1`、4 `mipu_still_fe_s2`、7 `mipu_still_be_s1`、9 `mipu_still_be_s2`（51 槽 / 95 点）。`z52_isp_mipu` 扩展支持静照 `MIPU`（`0x15100000`）2A 硬件调色（`M1` + `RGB65` + `CPXS`、HEIF 旁路与原厂恢复），实机已验证单拍、连拍、预拍正常。照片 LUT 切换至独立后缀 `.ZPLUT`（v4，3,264 B，与视频 `.ZLUT` v3 分离），电脑端从浮点 `.cube` 直接拟合 25/50/75/100% 四档硬件参数，新增 `Photo LUT strength` 菜单，机内零拟合切换，`WL.PATCH` 缩减至 225 KB |
| 2026-12-19 | `5922707` | `0x4aef27e1` | 新增槽 43 `png_asset_get`、44 `hud_assist_vis_set`、63 `hud_assist_slot45_commit`。False color 与 Video Log LUT 移到视频拍摄菜单 `0x105` 首屏。`0x113`、`0x105` 与 LiveView HUD 统一使用原生 `6.0K`/`4.0K` 图标（`P★` 为 3:2 OpenGate）。HUD 显示 `S·LOG3`/`LOG3G10` 与 `(FC)`/`(LUT)` 徽标。修复首次进菜单标题空白（[P-UI-04](PITFALLS.md#p-ui-04-首次进入菜单时标题空白)） |
| 2026-12-18 | `0df1cbc` | 同上一行 | `raw_precapture` 并入 `full` 预设 |
| 2026-12-18 | `1d5e951` | `0x04154f3f` | Loader 启动不再轮询 SD，等待原厂卡初始化标志（[P-LDR-04](PITFALLS.md#p-ldr-04-首次加载时的-sd-探测)）。退出 C15/C30 时 HUD 按原厂有效画质恢复。修复快速关开机后释放模式栏不弹和视频预设回退（[P-PWR-02](PITFALLS.md#p-pwr-02-快速关开机后释放模式栏不弹)、[P-PWR-03](PITFALLS.md#p-pwr-03-关机后视频预设回退)），中间候选 key_idle、key_bank 未单独发布 |
| 2026-12-18 | `ea8cc92` | `0x14610660` | 新增 UI/HUD 槽 37–42（44 槽 / 82 点）。C15/C30 下解锁 `0x01A` 画质行，`0x02D` 只保留三项，HUD 同步实际格式 |
| 2026-12-18 | `e1cbf83` | `0xf8804223` | 修复 RAW 预拍拍后卡死（[P-STILL-01](PITFALLS.md#p-still-01-raw-预拍拍后卡死且无文件)）。LUT 关闭时启动阶段不再探测 LUT 文件 |
| 2026-12-18 | `c6121a5` | `0xf8804223` | 增加 `NO_FILE`（10 次 / ~5 s）与 `READ_ERR` 有界重试 |
| 2026-12-18 | `937519c` | `0x325d8374` | 清除构建器、`z52_ctl.py` 和测试中全部 v1 兼容分支，重建的 `eg2270_loader.bi` 逐字节一致 |
| 2026-12-18 | `999e772` | `0x325d8374` | 精简重构，净删 513 行 |
| 2026-12-18 | `7b2a05c` | `0x325d8374` | 实现 `runtime/z52_still` 与 `raw_precapture`（当时不在 `full` 中） |
| 2026-12-18 | `6f59a03` | `0x325d8374` | Loader v2：ABI v2、稀疏逻辑槽（38 槽 / 73 点）、`b_cond_skip`、结构化 manifest |
| 2026-12-18 | `6c99f81` | — | 离线静态闭环：SDHC DMA 同步、`PID 0x35/0x36` 超时重试、DX CropArea、P1–P6 原指令审计 |
| 2026-12-18 | `5753bc8` | — | 构建 `WL.PATCH` 前强制校验 loader manifest，并原子发布 |
| 2026-12-18 | `a970e09` | — | RAW 预拍离线研究 R1–R5 与 D0 决策，见[档案](archive/raw_precapture/D0.md) |

## v1 时代（已停用）

ABI v1 每个物理调用点占一个槽，最多 64 个，需要手工同步四处槽表。以下 ID 都不能用于现行 Loader。

日期为文档中首次出现该 ID 的提交日期。

| 首次记录 | 版本 | `loader_id` | 结论 |
| --- | --- | --- | --- |
| 2026-12-17（`4e1aecb`） | `log-cal-fix` | `0x2bad793d` | LUT 锁迁到核心区（[P-CLR-03](PITFALLS.md#p-clr-03-lut-槽全显示-empty)）；Multi-Log 实机 ΔE00 校准（结果见 [ISP 专题](reference/ISP_COLOR.md#视频录制曲线)）；`.ZLUT v3` 电脑端预拟合；修复电子快门无声（[P-AUD-01](PITFALLS.md#p-aud-01-电子快门无声)） |
| 2026-12-17（`fddcd33`） | `architecture-cleanup` | `0x2bad793d` | 模块隔离审计，Word 2 首次初始化时迁移旧版照片 LUT 位，收紧 N-RAW 兼容保存 |
| 2026-12-17（`f28ca07`） | `nraw-replan` | `0x2bad793d` | 槽 54/55 补发同尺寸换画幅的取景重建，6K/4K 的 16:9 与 3:2 返回取景正常 |
| 2026-12-17（`f28ca07`） | `nraw-safe` | `0x2bad793d` | 63 / 64 槽。确立常驻边界：槽 19 恢复原厂选择器，槽 62 为通用保存入口，常驻层不放 6K 特判 |
| 2026-12-17（`f28ca07`） | `nraw-boot` | `0xafcb152b` | 已废止：曾在槽 19 内做常驻 6K 兼容，违反常驻边界 |
| 2026-12-17（`1a60de7`） | RAW 预拍研究前基线 | `0x019df2e6` | 离线研究使用的本地 Loader |
| 2026-12-17（`93341d4`） | 53 槽版 | `0x66fbc9fa` | Photo LUT 走 `MIPU_LV`，Video Log LUT 走 DISP，伪色走 WB 别名 |
| 2026-12-16（`3326509`） | 18 槽版 | `0x1867c68e` | 早期“刷一次 Loader + SD 卡 `WL.PATCH`”版本 |
