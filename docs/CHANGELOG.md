# 变更记录

按时间倒序，只记录关键版本里程碑与结论。具体 CRC 与产物见同版 `manifest.json` / `loader_manifest.json`，故障细节见 [PITFALLS](PITFALLS.md)。

`loader_id` 改变时须重刷匹配的 `eg2270_loader.bi`，并同步替换 `SD:/Z52/WL.PATCH`。

## 当前版本

| 项 | 值 |
| --- | --- |
| 日期 / 提交 | 2026-12-22（`b09cf0b`） |
| 常驻 Loader | ABI v2，`loader_id = 0x2b168337`，53 / 64 逻辑槽，98 个物理调用点（29,144 B） |
| 动态补丁 | `full` 预设 10 模块，`data = 0 B, bss = 0 B`，8 个周期任务，87 个动态回调，12 项原生菜单 |
| 验证 | 宿主 `tools/selftest.py` 114 项通过；`check_docs` 0 问题；实机已通过 H.265 24/30/60/120p、N-RAW、`g11` 视图辅助开关、SDR/HLG 跳过、伪色与菜单切换 |

- **视频监看升级为单模式 17³ NEON 3D LUT 并修复槽 17 双重处理（仅 WL.PATCH，实机通过）**：[z52_cube_fit_video.c](../runtime/z52_cube_fit_video.c) 与 [z52_lv_pipe.c](../runtime/z52_lv_pipe.c) 将视频自定义槽 `S02..S16` 升级为 `.ZVL` v3（`20,036 B`：256 B 中性轴 `y1d` + 17³ `{dy+128, Cb', Cr', 0}` 固定 Log `[64..192]` 色度窗，10 份 S-Log3 `.cube` 均值 ΔE00 由 DISP 3.57 降至 0.75，彻底移除 `LUT input curve` 二级导入菜单与旧 `.ZVL` 兼容）；`lv_v3d_eval_tetra` 采用 Q4 SWAR 双通道插值 + 4×2 色度子网格（约 1.2–1.5 ms/帧）且 `cache->busy` 冲突返回 `0` 避免重置帧配对，解决 H.265 60/120p 帧序跳动；槽 17 在 `cache->task_active != 0` 时严格只做保留帧重定向、禁止二次处理像素（同时根治 3D LUT 双套过饱和高反差与伪色闪烁，见 [P-LV-08](PITFALLS.md#p-lv-08-槽-53-与槽-17-双重处理与-mode-1-直通)）；[z52_disp_va.c](../runtime/z52_disp_va.c) 新增 `z52_disp_va_is_video_log_tone()`（经 `fw_prop_get_u32` 对齐原厂 `0x403A9A70`，仅 Log 色调生效，H.264 / H.265 8-bit / SDR / HLG 自动暂停），Mode-1 LCD 直通改用 `enB=1, enA=1` + 单位阵 + `sRGB EOTF/OETF` 恒等曲线；内置 `01: Rec.709` 走 0% CPU 硬件 DISP View Assist，自定义槽 `S02..S16` 在取景与 Log/代理视频回放中同步生效（实机已确认，回放旧 SDR 素材时关闭 `Video Log LUT` 或切照片档即可还原）。沿用常驻 Loader `0x2b168337`，无需重刷。

- **修复 H.265 30/60p 伪色块状闪烁花屏与清理旧 `.ZLUT` 死代码（仅 WL.PATCH）**：[z52_lv_pipe.c](../runtime/z52_lv_pipe.c) 与 `photo_fx` 统一采用原厂队列 `+0xA60` 保留帧（`z52_lv_retained`）的 1 帧安全延迟、`DISP0/DISP1` 正在扫描缓冲保护及菜单/EVF 切换首帧预热跳过（[P-LV-02](PITFALLS.md#p-lv-02-disp-格式裁剪与重复帧)）；`false_color.c` 在 `disp_state > 1` 时保持 `lv->fc_lut_va` 就绪以消除切回取景延迟；`z52_lv_pipe_cache_t` 扩至 `1,600 B` 将 `direct_desc` 与伪色 NEON 表分离，新增槽 17 after 回调 `z52_lv_pipe_submit_after`；删除 [z52_isp_mipu.c](../runtime/z52_isp_mipu.c) 零调用的旧版 17³ `.ZLUT` 实时拟合死代码（约 530 行）、[z52_lut_io.h](../runtime/z52_lut_io.h) 冗余常量/内联函数与旧 `tests/test_zlut_v3.py`，无需重刷常驻 Loader。

- **视频/照片 LUT 机内导入改进（仅 WL.PATCH）**：删除视频 LUT 导入 `LUT input curve` 菜单中的 `Auto (filename)` 项以及 `Z52_INPUT_AUTO` / 文件名推断回退逻辑，导入视频 `.cube` 须显式选择输入曲线；补齐照片黑白 LUT 机内拟合的 Q10 三原色通道配比优化（非负、行和 1024，复用 136 点 OKLab 评估集，零额外栈开销，`kodak_tri-x_400.cube` 宿主均值 ΔE00 由 5.08 降至 2.34、肤色 0.34）；修复首次开机进视频/照片/声音父菜单时资产数量显示 `0/N` 的问题（在 `*_mgr_menu_short_label` 首次渲染且 SD 已挂载非录制态时按需扫描槽位）；新增 `z52_ui_ensure_asset_dirs`，在 SD 卡挂载且非录制态时自动创建缺失的 `IMPORT/{PHOTO,VIDEO,SOUND}` 与 `Z52/LIB/{PHOTO,VIDEO,SOUND}` 目录（每次开机仅执行一次）。

- **修复 N-RAW 录制中断与 H.265 预览花屏及关联隐患（仅 WL.PATCH）**：Word 4/5 曾写入 u32 视频设置项 `0x0F2D`/`0x0F2E`（[P-PER-01](PITFALLS.md#p-per-01-持久化字写入-u32-视频设置项)）。Word 4 迁至 u8 项 `0x0F4B`，快门音迁至 Word 3 位 `8..12`，回收旧 Word 1/2 兼容位（Group `0x0F` 释放至 16 bit 空闲），实机修复完成后已移除一次性迁移代码；将 `z52_cube_fit.c` 拆分为公共/视频/照片 3 个只读模块并把拟合大数组迁至照片池后半闲置区（`0x0A165B1000`），最大单函数栈帧由 13,968 B / 9,904 B 降至 3,168 B / 1,648 B 并加 `-fstack-usage` 4 KiB 宿主断言；视频/照片 LUT 与自定义快门音后台 SD 读取增加 `FW_MOVIE_REC_STATE_VA` 录制门控；清理 `z52_lut_io.c` 已废弃的 8 槽 `.ZLUT` 加载死代码（约 450 行）与零引用的 `tools/archive/`。宿主测试通过，实机已确认 N-RAW/H.265 恢复正常。

- **文件选择与覆盖**。原厂滚动列表、右侧箭头、逐级返回和稀疏槽映射。视频增加输入曲线选择。库文件覆盖后回读校验，照片先暂存再发布，视频当前槽强制刷新。沿用本工作区 Loader `0x2b168337`。QEMU 通过照片长列表返回、视频曲线返回和 S02 同文件改曲线覆盖。物理卡重启回读与实际色彩待验。

- **基础设施扩容（需重刷常驻 Loader）**：启用 +128 KiB 扩展 RAM（`0x0A16580000..0x0A1659FFFF`，顶 8 KiB 专供 `z52_ui_kit`，其余 120 KiB 供 `RamAllocator` 溢出，冷启动与暖唤醒统一清零）；新增 SNOR Word 4（`0x0F2D`）/ Word 5（`0x0F2E`，已废弃，见上条修复）；扩充 `TextSlotAllocator` 至 `180..267`（88 槽 / 44 菜单项）；封装 `fw_fs_enum_dir`（`0x402E44E4`）、`z52_fs_list_dir`、`z52_fs_mkdir_p`、`z52_fs_unlink`。
- **通用 UI 与机内导入引擎**：新增纯只读 `runtime/z52_ui_kit.{h,c}`（滚动选择器、资产管理器、文件名省略与简名）、`runtime/z52_wav_io.{h,c}`（WAV→48 kHz 16-bit 立体声 `.ZSM`）与 `runtime/z52_cube_fit.{h,c}`（流式 `.cube` 解析、`TITLE` 优先、OKLab 拟合 DISP `.ZVL` 与 MIPU 2A 4 档 `.ZPL`）。
- **16 槽资产管理升级**：`Photo LUT`（16 槽纯导入）、`Video Log LUT`（内置 `01: Rec.709` + 槽 `02–16` 导入）、`Shutter sound`（3 内置 + 槽 `04–16` 导入）全部升级为滚动 16 槽与独立导入/删除菜单；删除仅删 `SD:/Z52/LIB/` 库文件，不动 `SD:/IMPORT/` 源文件；移除旧 `.ZLUT`/`.ZPLUT` SD 扫描。

## Loader v2

| 日期 | 提交 | `loader_id` | 结论 |
| --- | --- | --- | --- |
| 2026-12-21 | 工作区 | `0xccee8139` | 新增 Stage-0 槽 12/13（53 槽 / 98 点）。照片 LUT 切换为原生 Neutral（`0x03C2`）完整 `0x158` B 配方 Stage-0 临时注入与 Stage-2 曲线隔离（实机验证切云创滤镜零串色）；纳入 [nx-jpeg](../tools/nx-jpeg/README.md)；取消 WL Flat 试验方案。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 完成照片柔光与胶片颗粒（`photo_fx`）：新增独立菜单与 Assist 下方 OSD 徽标；采用原厂 6 缓冲保留帧 `+0xA60` 路径 + 16 像素 NEON 叠加内核，实机 LCD/EVF 无闪烁；HSFC+ C15/C30 下自动旁路预览/徽标/JPEG；新增 SNOR Word 3（`0x0F2C`）持久化。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 新增 Still MIPU 槽 3/4/7/9（51 槽 / 95 点）。`z52_isp_mipu` 支持静照 `MIPU`（`0x15100000`）2A 硬件调色与 4 档强度菜单，移除旧 JPEG CPU 查表，实机单拍/连拍/预拍通过。 |
| 2026-12-19 | `5922707` | `0x4aef27e1` | 新增 HUD 槽 43/44/63；`False color` 与 `Video Log LUT` 移至视频菜单首屏；HUD 统一显示 `6.0K`/`4.0K` OpenGate 图标、`S·LOG3`/`LOG3G10` 与 `(FC)`/`(LUT)` 徽标；修复首次进菜单标题空白（[P-UI-04](PITFALLS.md#p-ui-04-首次进入菜单时标题空白)）。 |
| 2026-12-18 | `0df1cbc` | `0x4aef27e1` | `raw_precapture` 并入 `full` 预设。 |
| 2026-12-18 | `1d5e951` | `0x04154f3f` | Loader 改为等待原厂 SD 初始化完成标志（[P-LDR-04](PITFALLS.md#p-ldr-04-首次加载时的-sd-探测)）；修复快速关开机释放模式栏不弹与视频预设回退（[P-PWR-02](PITFALLS.md#p-pwr-02-快速关开机后释放模式栏不弹)、[P-PWR-03](PITFALLS.md#p-pwr-03-关机后视频预设回退)）。 |
| 2026-12-18 | `ea8cc92` | `0x14610660` | 新增 UI/HUD 槽 37–42（44 槽 / 82 点），C15/C30 下解锁 `0x01A` 画质行与 `0x02D` 三项选择。 |
| 2026-12-18 | `e1cbf83` | `0xf8804223` | 修复 RAW 预拍拍后卡死（[P-STILL-01](PITFALLS.md#p-still-01-raw-预拍拍后卡死且无文件)）；增加 `NO_FILE`/`READ_ERR` 有界重试，LUT 关闭时启动不探测 SD。 |
| 2026-12-18 | `6f59a03..937519c` | `0x325d8374` | 确立 Loader v2（ABI v2、稀疏逻辑槽 38/73、`b_cond_skip`、结构化 manifest 与原子发布），实现 `runtime/z52_still` 与 `raw_precapture`，清除全部 v1 兼容代码；离线研究见[档案](archive/raw_precapture/D0.md)。 |

## v1 时代（已停用）

ABI v1 每物理点占一槽（上限 64），以下 ID 均不可用于现行 Loader：

| 日期 | `loader_id` | 里程碑 |
| --- | --- | --- |
| 2026-12-17 | `0x2bad793d` | 63/64 槽：确立常驻零策略边界（槽 19/62 回归通用），Multi-Log 实机 40 色 ΔE00 校准（见[ISP 专题](reference/ISP_COLOR.md#视频录制曲线)），修复 LUT 锁清零（[P-CLR-03](PITFALLS.md#p-clr-03-lut-槽全显示-empty)）与电子快门无声（[P-AUD-01](PITFALLS.md#p-aud-01-电子快门无声)），补发 N-RAW 同尺寸换画幅取景重建。 |
| 2026-12-17 | `0x66fbc9fa` | 53 槽版：确立三引擎分工（照片 `MIPU_LV`、视频监看 DISP、伪色 WB 别名）。 |
| 2026-12-16 | `0x1867c68e` | 18 槽初版：跑通“常驻 Loader + SD 卡 `WL.PATCH`”动态加载架构。 |
