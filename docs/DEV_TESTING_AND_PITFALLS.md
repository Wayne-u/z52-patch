# 测试与排障

[构建步骤](../README.md) · [功能清单](FEATURE_STATUS.md) · [状态分区](FEATURES_AND_ARCH.md) · [专题索引](README.md)

## 视频菜单与 LiveView HUD 显示优化（6K 图标、Log 曲线名、LUT 徽标、伪色迁移）

- **改动概要（2026-12-19）**：
  1. **菜单迁移**：`False color` 从 `g 视频` (`0x18A`) 移入 `视频拍摄菜单 (0x105)` 首屏；`Video Log LUT` 同步上移至首屏（`after_stock_row=7`/`9`）。
  2. **6K/4K OpenGate 图标同步**：`0x113` 子页、`0x105` 外层行 `0x2D41` 与 LiveView HUD（`prop 0x243E`）统一使用原生 `6.0K`/`4.0K` 图标，以 `P★` 区分 3:2 OpenGate、`P` 区分 16:9（原 `3024` 替换为原生 `6188..6193` / `6198..6203`）。
  3. **LiveView HUD `N·LOG` 实时曲线名与 `(ASSIST)`→`(LUT)`/`(FC)` 徽标**：新增 3 个 Loader v2 规范槽（Slot 43 `png_asset_get` @ `0x4033626C/0x40336404`、Slot 44 `hud_assist_vis_set` @ `0x40434ED4/3C2C/47D8/4485A4/620/6E8`、Slot 63 `hud_assist_slot45_commit` @ `0x40448F10`）。`N·LOG`（`2681`/`2682`）随 `Log settings` 动态切换为 `.rodata` 的 `S·LOG3` / `LOG3G10`（通过回写 `*idx_ptr = -1` 绕过 `0x402fa424` PNG 位图缓存，确保反复切曲线实时刷新）；`A` 下方槽 `0x45` 严格按 **`伪色 (FC)` > `Video Log LUT (LUT)` > `原厂 g11 (ASSIST)`** 优先级显示（开启伪色显示 `(FC)` 并暂停 LUT；关闭伪色且开启 709/自定义 LUT 显示 `(LUT)`，不受 `g11` 开关限制；两者均关闭时透传原厂 `g11`）。
  4. **首次进菜单左侧标题空白修复**：在 `runtime/z52_menu_kit.c` 的 `bind_target_rows()` 中对 `row_w` 先绑 `0` 再绑 `desc->label_slot` 并在 `z52_menu_parent_entry()` 末尾调用，已由用户在 GUI QEMU 确认修复。
- **Loader v2 变更提醒**：规范槽增至 `47/64`（`91` 个物理挂点），`loader_id` 变更为 **`0x4aef27e1`**（ABI v2，功能区 State RAM 不变仍为 `52928 / 65536 B`，`WL.PATCH` `data=0 B, bss=0 B`）。实机升级须**重刷匹配的 `eg2270_loader.bi`** 并同步更新 `SD:/Z52/WL.PATCH`。
- **宿主测试**：`PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py` 全部通过（含 Loader v2 47 槽/91 挂点、菜单代码生成与纯只读 ELF 检查）。
- **QEMU 验证**：
  - 菜单首屏迁移与 6K/4K OpenGate 菜单+HUD 图标已由用户在 GUI QEMU 实测确认正常。
  - 新版 `build/full/eg2270_full.bi`（含 `S·LOG3`/`LOG3G10`/`(LUT)` 挂点）已通过无头 QEMU 启动与视频模式 LiveView 截屏冒烟（无崩溃、关闭态原厂图标正常）；GUI 交互验证 `S·LOG3`/`LOG3G10`/`(LUT)` 切换与伪色联动待用户复核。
- **实机状态**：尚未实机验证（含 LCD/EVF 切换、休眠唤醒与持久化复测）。

## RAW 预拍卡死与释放模式键

**实机反馈（2026-12-18）**　旧版 C15、C30 在 RAW 和 RAW+JPEG 下拍完卡死，偶尔短暂可回看，卡上无文件，原厂 JPEG 正常。首次刷写并加载后只有释放模式键不弹连拍栏，MENU 和 i 正常，重新插卡后恢复。机身加载的具体 CRC、卡槽配置及卡死现场栈未知。**新版尚未在机身验证，旧版停止 RAW 预拍测试。**

**实机单帧样本复核**　收到一张机主标注为预拍的 C1.20 FX 高速连拍 NEF。RAW 段起点 6,749,184，TIFF、C7D5、TICO 头长度均为 9,186,816 字节，64 个切片共 1010 个编码块，末尾 FF11 正好到文件尾。14 位 RGGB 标记，6064 × 4040，裁剪 (8, 4, 6048, 4032)。四张 JPEG 可读。[ticoraw 2cb2ba3](https://github.com/lukaj99/ticoraw/tree/2cb2ba30bec452e6940103223f0a3157b08a80c8) 与 [LibRaw HE 补丁 499bfd4](https://github.com/LibRaw/LibRaw/pull/826) 均解出完整 Bayer 阵列，逐点平均绝对差 0.133，最大差 23。未打补丁的 rawpy 0.28.0 / LibRaw 0.22.2 直接解此 NEF 失败。ticoraw 输出的 DNG 回读逐点一致且可显影。仅确认此样本，未确认构建 CRC、C15/C30、快门前后归属、整批稳定性或 NX Studio / Lightroom 兼容性。

### 写卡前的缺陷与回归

C1.20 的 NEF 模式在 `0x406CC300..30C` 将头长按 512 B 对齐后写入 `entry+0x2AC`，在 `0x406CCD70` 通过 `w0` 返回。G1 调用者 `0x40E7EAE4` 直接覆盖 `w0`。旧版 P3 after 把正常的非零头长判成失败，归还 HE 条带并清掉 `entry[0]` 指向的帧内描述符。原厂写程序 `0x406D6830..34` 再取地址时读到零，但先前缓存的长度仍非零。预览正常不能证明 NEF 可写。

- **宿主**　`python3 tools/selftest.py` 90 项通过，含 RAW 预拍 14 组 C 场景，包括两档速度、两种 RAW 组合、门控撤销、异常头长、双卡完成顺序及提前析构。Unicorn 测试在同一执行地址更换模拟补丁前清除旧翻译块，避免上一个失败入口污染重试。未改常驻 Loader、ABI、槽表或 SNOR。
- **Unicorn**　对已配对的动态构建运行下列命令。R4 用模拟的 TDEC 完成状态、编码输出及释放桩，运行真实补丁槽 33、34 和原厂 NEF 头与分块代码，写入结果由桩提供。本地旧版 `CRC=CB9B498A` 在 `w0=0xD600` 后提前释放一次，RAW 块为 `(0, 9186816)`。候选版 12/14 位样本均为 `(0x10280000, 9186816)`，写入前零释放，成功后一次释放。地址为测试缓冲区。D0 复核 P1/P5 跳板等原厂路径。
- **回收边界**　P3 只记录头长。两张 SD 卡的 NEF 分别持有 G1 引用，最后一个写调用返回才允许回收。`0x40E70CA4..0D18` 对返回值 2 也消耗该成员，只有不准入的 G2 联机路径重试。已重定向后若写回调始终缺席，仍有占用条带的风险，不能按超时盲目释放。

```bash
python3 tools/research/r4_nef_desc.py --patch-manifest build/rp_fix/patch_manifest.json
python3 tools/research/d0_static_closure.py --emulate
```

**构建和无头 QEMU 结果**　沿用 `build/v2_loader/loader_manifest.json`，ABI v2、`loader_id=0xF8804223`。按 README 的动态构建命令分别指定下表的名字与输出目录，使用同一 manifest 查询 `loader-status`。文件配对成功不代表已核对机身 ID。

| 输出目录 | 配置 | WL.LOG CRC | 动态加载 |
| --- | --- | --- | --- |
| `build/rp_control` | `--preset full` | `9BBEA8F5` | 46 hooks、6 ticks |
| `build/rp_fix` | `--preset full --features raw_precapture` | `F0A45864` | 57 hooks、7 ticks，Z5RP v2 |

两个补丁均为 `data=0 B, bss=0 B`，无头注入后 `loaded=true`、`manifest_match=true`，i 菜单可打开。两组关闭 LUT 时照片、视频 `scan_done` 均为 0。修复版进入 Photo 3D LUT 后照片 `scan_done=1`，标题与三项内置选项正常，半按可回取景。曾尝试延后初始化菜单文字，首次打开出现空标题，已撤回。静态构建保留 `.DO_NOT_FLASH`，配对验证与 `--wake-hud` 冒烟通过，未做实机休眠唤醒和持久化复测。

### 首次加载与释放模式键

- **启动改动**　Loader 成功后 `done=1`，同一会话的插拔卡不会主动重载。原先即使关闭 LUT，门控开启也会触发照片 8 槽和视频 7 槽的文件探测。现在关闭时延迟到打开 LUT 页，视频内置 Rec.709 也免探测。保留已启用外部 LUT 的恢复、显式重扫和 QSD2 更新。首次菜单文字初始化见下文。仅缓解启动时的文件访问，释放键失效的具体原因仍未证实。
- **无头 QEMU**　修正 overlay 的 `release-mode` 为 GPIOF 矩阵 (0,4)，MCU 报告 `+0x10` 使 `0x0A03FB48CC` 出现 `ID_SW1_RELEASE_MODE=0x08000000`。旧映射 (1,4) 的报告 `+0x33` 属于 `ss-center`。既有模拟器需更新该映射并重编，旧二进制可用 `ss-center` 发送释放模式键。此改动不涉及机身。原厂和补丁在无卡仿真下按住均未弹栏，既有 UI 测试借助 f1 绑定 i 菜单。SD 邮箱、JPEG 桩和 TCG 不能复现物理卡挂载或证明文件已落盘。
- **实机隔离**　先在普通单拍下只测按钮。等待写入结束并正常关机后换卡或替换补丁，依次比较 `Z52/WL.SKIP`、`rp_control` 和 `rp_fix`。记录首次启动与正常重启、版本页状态、当次 `Z52/WL.LOG` 中的 `S` 与 `CRC`、按住释放键和 i 菜单入口有无差异。若跳过补丁仍复现，优先检查原厂卡状态与常驻路径。若仅加载后复现，再排查加载阶段。无需为复现重刷或带电拔卡。
- **2026-12-18 常驻 Loader 与 HUD 复现修复（`loader_id=0x04154f3f`）**　① `z52_raw_precap_tick()` 退出 `C15/C30` 时改由 `z52_hud_map_eff_qual_prop(prop[0x201A], prop[0x2019])` 同步回原厂有效画质，消除切回 `CH/CL/CH+`（`0x2100` 仍为 `1`）时 HUD 被误写回 `NORM` 的问题；② 常驻 Loader 移除 `z52_gate_boot_trampoline`（`0x40E86A04`）中的周期/SD 轮询并增加原子 `load_in_progress` 守卫，`z52_fs.c` 访问 SD 前先非阻塞核验原厂卡初始化完成标志 `FW_SD_SLOT_INIT_DONE_VA`（`0x0A04A7F980[slot]`，来自 `0x40878E60 / 0x4087D914`）且绝不盲探未就绪槽位，首次探测延后至 `210 ticks`（~1.5 s），`READ_ERR` 重试扩至 6 次并在版本页区分显示 `(ERR: READ)`，支持未加载成功时拔插卡 `0->1` 热插拔重试。宿主 `tools/selftest.py`（90 项）与 Pure-RO ELF 检查通过；无头 QEMU 注入 `build/loader_latest/eg2270_loader.bi` + `build/sd_precap_latest/Z52/WL.PATCH`（`crc32=0x9124f7f8`）验证 `loaded=true`、`last_status=OK`、`7 ticks / 64 hooks`。实机冷启与释放模式键稳定性待重刷 `eg2270_loader.bi` 后确认。
- **快速关开机复测（2026-12-18）**　实机反馈上一版在关机数秒后再开可弹栏，立即重开则不弹，自动息屏后唤醒恢复。未确认机身 CRC 或是否经过早期复位。候选版仅去掉动态入口对 `z52_menu_refresh_all_texts()` 的提前调用，见[文本与版本页](Z52_UI_AND_MENU_RE.md#文本与版本页)。不改变 Loader、槽表、SD 探测或画质逻辑。原厂 `0x410135C4` 在从 MAIN 基址起 0x1300000 字节内找到 20 处直接分支引用，`0x41013668` 位于其中的日志路径，仿真 `probe_ticks` 曾停在 97，退出菜单回到取景后继续增长。不能将 210 次调用当成固定的 1.5 秒或 UI 就绪信号。
- **宿主**　启用 Unicorn 2.1.4 后运行 `python3 tools/selftest.py`，90 项通过。修正旧测试仍把槽 37 当空洞的问题，覆盖 37/39/40 仅允许 before。R4 以未启用门控的桩执行首次 tick，按槽 37 注册区分旧版与 HUD 版帧表偏移（504/512，Clang 核对当前布局）。两版补丁均为 `data=0 B, bss=0 B`。
- **无头 QEMU**　沿用 `build/loader_latest/loader_manifest.json`（`0x04154f3f`），按下文动态注入步骤分别加载 `build/release_key_full`（CRC `0xf3363989`，6T/46H）与 `build/release_key_rp`（CRC `0x41f45698`，7T/64H），均为 OK。通过 QMP 读 `0x0A03423738 + 24 × slot`，观察到槽 280/281 长度从 0/0 在进入照片菜单时变为 12/5，退出回到取景。旧模拟器用 `ss-center` 观察到 SW1 位，原厂和候选版无卡环境下均未见横栏。SD 邮箱和 TCG 无法验证机身快速关开、息屏唤醒或物理卡时序，本轮未验证设置持久化。
- **实机对照**　使用同一张卡、同一档位和普通单拍，等写入结束后分别测试快速关开与间隔数秒重开。开机后先按住释放键并转主拨轮，再试 MENU 或 i 菜单，记录是否切换模式、是否显示横栏。分别比较一直亮屏等待与自动息屏后唤醒，另用同卡 `Z52/WL.SKIP` 重复。若跳过时也复现，则本次动态入口改动无法覆盖该路径。无需进行 RAW 预拍拍摄。

### 照片档延后恢复 6K 视频设置

- **实机反馈**　仅延迟菜单文字的候选版仍复现。按住释放键转主拨轮能切换模式，横栏不可见。自动息屏后唤醒恢复，跳过补丁正常。视频配置为 6K N-RAW，照片 LUT 关闭。尚未确认本次改动能否消除实机症状。
- **修改**　`og_restore_once` 只在视频档提交从兼容尺寸码 4 回到 6 的原厂批量属性请求。照片档不消耗恢复机会，手选帧率时在原厂 OK 前取消待恢复请求。已处于旧版尺寸码 6 的一次性兼容保存仍保留。沿用 Loader `0x04154f3f`，没有新增挂点。动态入口在公开回调前初始化 N-RAW 私有状态，恢复请求用原子交换保证只提交一次。候选补丁为 `build/key_fix_rp`（CRC `0xd5c15ff5`，7T/64H）和 `build/key_fix_full`（CRC `0x88014a5d`，6T/46H）。
- **宿主**　新增照片档回归在旧代码触发 `restore_calls == before && saves == saved` 断言。修改后测试覆盖照片档多次 tick、切换视频、错误校验、帧率不匹配、录制延后及旧版迁移。使用 Unicorn 2.1.4 运行 `python3 tools/selftest.py`，90 项通过。
- **无头 QEMU 对照**　在下方启动命令加 `--trace 0x403f8d74`，取景启动后、注入前用 GDB 写入下文 6K 3:2 25p 的 Word 1/2（`0x4dac0001`、`0x0cb70001`），视频文件类型、尺寸、帧率分别设为 6、4、7，保持照片档。旧 `release_key_rp` 同次加载记录 CPU2、CPU1 从 `0x4090f610` 分别调用批量设置，宿主日志时间相差 7 µs，`restore_requests=2`。延后恢复的中间版 `photo_boot_rp` 照片档请求为 0，切视频后为 1，尺寸码变为 6，未确认实际 6K 取景计划。宿主测试还在门控检查内插入第二次调用，验证外层不重复提交或触发兼容保存。最终 `key_fix_rp` 加载 OK，照片档从计数 648 到 2684 经过半按、释放键加拨轮和松开，恢复请求始终为 0，跟踪未见批量设置。无卡仿真中 SW1 位正常，但原厂和补丁均不弹栏，也未切换释放模式，与实机能切换的情况不同。模拟属性、SD 邮箱和 TCG 无法验证实机弹栏。
- **等长空补丁**　若仍复现，运行 `python3 tools/research/release_key_control.py build/loader_latest/loader_manifest.json build/release_key_rp/Z52/WL.PATCH build/release_key_control`（输出使用新目录）。以第一轮候选为基准，245088 B，CRC `0xdd1d24c5`，QEMU 确认 `Patch OK (0T/0H)`。保留加载、校验、成功返回以及实机写 WL.LOG，排除动态回调和菜单写入。与 `WL.SKIP` 分别测试，勿同时放置。

### 释放模式弹栏复测（key_idle）

- **实机反馈**　上一版直接在照片档快速关开机基本正常。视频切回照片后快速关开机、视频档快速关开机仍可复现。按住释放模式键转拨轮可切换，缺少弹栏。以下候选尚未实机验证。
- **调整**　尺寸码 6 且 6K 标记匹配时跳过兼容保存。其余迁移和视频档自动恢复等待连续 2 秒稳定取景，采样间隔超过 250 ms 或按住释放模式键等均重新计时。C1.20 的 0x40FF5258 附近取按键报告基址，0x40FF5940–0x40FF5960 检查 SW1 位 27。计时参考 0x401606E0。阈值为试验值，未确认设置写入与弹栏消失的因果关系。沿用 Loader 0x04154f3f，key_idle_rp CRC 0x636b5461，key_idle_full CRC 0x245b6d04，均无 data/bss。
- **宿主**　Unicorn 2.1.4 下 selftest 90 项通过，r5_pool_audit.py 通过。覆盖按键、切档、采样中断、计时回绕、已匹配及旧版尺寸码 6。
- **无头 QEMU**　沿用上一节 6K 3:2 25p 属性，跟踪 0x40FE721C 和 0x403F8D74。key_idle_rp 照片切视频，按住释放模式键期间未提交，松开约 2.1 秒后仅提交一次，尺寸码由 4 变 6，返回照片未重复。另在视频档注入 key_idle_rp，约 2 秒时已提交一次，随后按键未重复提交。key_idle_full 另测照片档预置尺寸码 6 且标记匹配，恢复检查完成，未见保存或批量设置。仅验证注入属性后的调用路径，不能模拟实机快速断电、确认弹栏或实际录制尺寸。

### 新增视频格式的快速重启与预设回退（key_bank）

- **实机反馈**　key_idle 在 6K 或 3:2 下快速关开仍缺释放模式栏，普通模式正常。关机数秒后再开还出现预设回退。无法仅凭菜单分辨保存失败、恢复未执行或取景计划未应用。停止使用 key_idle，以下候选待实机验证。
- **修正**　取消 2 秒与 250 ms 的回调间隔要求。手选时把帧率和画幅标记同步到当前 Word 2，修正只有兼容副本有标记的问题。只改帧率也触发一次保存，重选同一设置不重复保存。保留槽 62 的尺寸码 6 → 4 兼容副本。按住释放模式键期间不额外强制重建取景或置窗口变化位。动态补丁 key_bank_rp CRC `0x23d6b468`、key_bank_full CRC `0x16d0509d`，均为 data/bss 0 B，仍配 Loader `0x04154f3f`。
- **宿主**　旧代码未通过选中格式后读取当前 Word 2 的新断言。修改后 selftest 90 项通过，追加测试覆盖按键期间保留原厂变化掩码及帧率暂不匹配后重新恢复，test_nraw_opengate 7 项通过。
- **无头 QEMU**　同上节跟踪两处调用。视频档加载 key_bank_rp，模拟 6K 3:2 25p 的兼容设置，尺寸码 4 → 6 只提交一次，切照片后仍为一次。另以同标记及尺寸码 6 在照片档加载，按键并切视频再切回照片，无保存或批量设置。视频档另注入 4K 3:2 25p（0x75a40001、0x02b50001），format_mode=1，未提交保存或批量设置。仿真仅注入设置，未验证实际取景画幅、真实断电重启或弹栏结果。
- **实机复测步骤**　换补丁后重新选定格式。分别测 4K 3:2、6K 16:9、6K 3:2，普通 4K 16:9 作对照。每次先核对关机数秒后再开时画面尺寸菜单的勾选和帧率，再测视频档快速关开及视频转照片后快速关开。记录首次按键、转拨轮及松开后再次按键的弹栏表现。

### 6K 关机原位归一化与 UI 线程恢复（key_ui）

- **实机反馈**　`key_bank` 下 **4K 3:2** 快速关开机已正常弹栏；**6K 视频** 以及 **6K 视频切回照片档** 后快速关开机仍缺释放模式弹栏（按住释放键转拨轮可切换，自动息屏唤醒恢复）。
- **C1.20 定位与修正**
  1. 反汇编 `0x40D64354 → 0x40D64B88`（关机状态机）与 `0x40D64A3C`（关机中止热恢复）确认：快速关开机（未切断 PMIC 供电）会中止关机并由 `0x40D64A3C` 直接在原 DRAM 上恢复（不重走 `0x40D6C344` 冷启或重读 SNOR）。外层电源状态位于 `0x0A035B1458`（唯一写入点 `0x40D643BC → 0x40D645AC`：`1=RUNNING, 2=SHUTTING_DOWN, 3=RESUMING`）。在 `0x40D6B118 / 0x40D64D40` 调用 `0x40D6F958`（槽 62）前，`0x40D64034(1, 5)` 已停止 UI（`0x40385D84(4)`）与属性系统（`0x410B266C(4)`）。
  2. 旧版槽 62 在关机时仅修改影子副本，导致 `0x40D6F958` 改走 `0x0A165F3B50` 影子表且实时 RAM 残留 `FW_OG_NRAW_SIZE_VA == 6` 进入热恢复。新版 `z52_og_settings_before` 在检测到 `power_state == 2`（关机阶段）时改为原位将需转换的设置槽归一回 `size = 4`（及合法帧率/Word 2 标记）并清零 `restore_checked`，保持 `regs[2]` 100% 透传原厂 `hdr`；正常运行期 `fw_save_settings()` 仍走影子副本，不打扰实时 6K 拍摄。
  3. 反汇编 `fw_prop_set_batch`（`0x403F8D74 → 0x410B18BC`）确认全部 125 处原厂调用均位于 UI 线程，且释放属性锁后会同步触发 `0x403EC5E8 → 0x4038B794(1)` 改写无锁 UI 全局区。新版将 `og_restore_once()` 从非 UI 周期挂点 `0x41013668` 迁至常驻 Loader 已有 UI 线程槽 37（`flag_pred_eval`，`0x403A8D98`，`b_cond_skip` before 阶段，不修改 `regs[]`），并在 `power_state >= 2` 时禁止提交。
  4. **沿用常驻 Loader `0x04154f3f`（ABI v2，无需重刷）**。动态候选补丁：`build/key_ui_rp/Z52/WL.PATCH`（`246,816 B`，CRC `0x1a9fef52`，`7 ticks / 65 hooks`，`data=0 B, bss=0 B`）与 `build/key_ui_full/Z52/WL.PATCH`（`234,736 B`，CRC `0x2031d71b`，`6 ticks / 47 hooks`，`data=0 B, bss=0 B`）。
- **宿主（Host）**　`PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py` 90 项全部通过；`tests/nraw_transition.c` 新增覆盖关机原位归一化（`args[2] == hdr` 透传、实时槽 `6 → 4`、`restore_checked` 复位、中止恢复照片档保持 `4`、切回视频经槽 37 UI 恢复 `4 → 6`）、`power_state >= 2` 门控以及非 UI `z52_nraw_opengate_tick()` 零批量属性/保存调用。`nraw_opengate.o` AArch64 ELF 检查确认零 `.data/.bss/.data.rel.ro`、零 libc/libm 未定义符号。
- **无头 QEMU**（SD/JPEG 桩 + TCG 计时，未建模物理卡与 MCU 断电后显示唤醒）　搭配 `build/loader_latest/eg2270_loader.bi`（`0x04154f3f`）：
  - `key_ui_rp`（`65 hooks / 7 ticks`）与 `key_ui_full`（`47 hooks / 6 ticks`）：照片档预置 6K 3:2 25p（`size=4`）加载后保持静默（`restore_requests=0`）；拨至视频档后由槽 37 UI 线程（`cpu0`）单次调用 `0x403F8D74` 将 `size` 恢复为 `6`。
  - `key_ui_rp` 切回照片档执行快速 `power=off → on`：复现 `0x40D64B88 → 0x40D6F958 → 0x40D64A3C` 关机中止路径，`0x40D6F958` 实测 `x2=0xa06cadce0`（原厂栈 `hdr`，未换影子表），中止恢复回照片档后 `pwr=1, size=4, restore_checked=0, restore_requests=1`（QEMU MCU 桩不建模 `power=off` 后的显示唤醒，`ui` 维持 `0`）。
  - `key_ui_rp` 切回照片档执行完整冷关机 `power=off`：两次 `0x40D6F958` 均透传原厂 `hdr`（`0xa06cadce0` / `0xa06c1de60`），SNOR `bank0` 与 `bank1` 块 25 均校验为 `w1=0x4dac0001, w2=0x0cb70001, size=4, rate=7`。
- **实机（UNTESTED）**　`key_ui_rp` / `key_ui_full` 尚待真机验证 6K 视频快速关开机、6K 视频切照片快速关开机、慢速冷重启 6K 恢复及释放模式弹栏表现。

## 构建核验记录

下表为历史基线 `937519c`（Loader v2 + `raw_precapture` + 清理重构 + **v1 兼容彻底清除**）。具体构建请始终核对同版 `manifest.json` / `loader_manifest.json` 与自检日志。

| 维度 | 核对结果 |
| --- | --- |
| **宿主（Host）** | `PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py` **5/5 阶段通过**（90 项单测、`verify_package_pair` VERIFIED、全预设 dry-run）；Unicorn 2.1.4 `unittest` **56/56 通过（0 跳过）**，含 **13/13 实编译 C 故障注入测试**；AArch64 ELF Pure-RO 核验全部通过（`data=0 B, bss=0 B`、零 `.data.rel.ro`、零 libc/libm） |
| **常驻 Loader v2** | `abi_version=2`，`schema_version=2`，`loader_id=0x14610660`（含 `NO_FILE` 10 次/~5 s 与 `READ_ERR` 3 次/~1.5 s 有界重试），82 物理点 → **44 活跃稀疏逻辑槽**（31 现有 + 7 静照 `P1..P6b` IDs `30..36` + 6 UI/HUD 槽 IDs `37..42`，保留槽 19/62，零常驻业务策略），通用 `b_cond_skip`；代码洞 `23,368 / 180,224 B`，`sizeof(z52_loader_ram_t)=3,544 B`（`api_size=144 B`）；`Z5_2_0120_loader.bin` 校验 `VERIFIED`（`package_crc16=0x8e4f`）；构建器与 `z52_ctl.py` 全部 v1 兼容分支已清除且严格拒收非 v2 |
| **`raw_precapture` 模块** | 第二层 `runtime/z52_still.{h,c}` + `runtime/z52_hud.{h,c}` + 第三层 `features/photo/raw_precapture/`，`ram_bytes=5,888`（`+0xB7C0..+0xCEC0 <= 0xD000`），默认**不进入 `full` 预设**，0 新增菜单、0 新增 SNOR 位；支持 C15/C30 预拍（`d3 > 0`）与正常连拍（`d3 = 0`）、`0x01A`/`0x02D` 解锁与 10 项不支持格式移除、父页 `0x01A` 右侧描述同步及 LiveView 右上角 HUD `prop[0x2403]` 实时同步 |
| **无头 QEMU**（SD/JPEG 桩 + TCG 计时） | **L3 Loader v2**：`NO_FILE` / `SKIPPED`（`WL.SKIP` + 8.3 `WL~1.SKI`）/ `BAD_ABI` / `BAD_ID`（`0` 与 `0xDEADBEEF`）/ `BAD_CRC` 全透传；动态 `full`（`WL~1.PAT` 与 `loader-inject --manifest`）`46 hooks, 6 ticks`，视频菜单 + 实体 OK `0x2B7` + LiveView `1024×682` + N-RAW `6k3x2` + 槽 62 SNOR 冷重启持久化通过。<br>**C15 正常连拍 + UI 解锁/移除 + HUD 实测（`loader_id=0x14610660`，`full + raw_precapture`）**：动态 `WL.PATCH`（`244,992 B`，`code=244,928 B, data=0 B, bss=0 B`，`crc32=0x6b2bb98e`）加载 `OK`（`64 hooks, 7 ticks`）；切至 `C15` 后 `0x01A` 画质行解锁且右侧实时显示 `NORM`/`RAW`，进入 `0x02D` 仅显示 3 项（`RAW+NORMAL` / `RAW` / `NORMAL`，其余 10 项已移除），选 `RAW` 退回 `0x01A` 右侧立即显示 `RAW >`，退回 LiveView 取景画面实测 `[0x0A03EB4F60]=3`、右上角显示 **`RAW [L] [FX]`**（左上 `[15]` + 左 `[ES]`），与原厂单拍 `RAW` 显示逻辑一致；`WL.SKIP` 对照透传通过。<br>**QEMU SD 卡边界**：`qemu-z63` 无 Z5 II SDHCI 卡仿真（`CARD_INSERTED=0`），无法执行真实 DCIM `.NEF`/`.JPG` 落盘与回放 |
| **实机（O1/T1）** | **未测试（UNTESTED）**——真机 IMX410 HE 码流有效长度、12b vs 14b 真实位深、NX Studio/Lightroom 真 RAW 解码、物理 UHS-II 写速/停顿、散热与真机刷写均待实机确认 |

> [!WARNING]
> **ABI v1 → v2 重刷与回退**：Loader v2（`abi_version=2`，`loader_id=0xf8804223`）与旧版 v1 及旧 ID（`0x325d8374`）在构建期和运行期均严格互拒，部署至机身**必须重刷匹配的 `eg2270_loader.bi` 并同步替换 `SD:/Z52/WL.PATCH`**。运行期可通过 `SD:/Z52/WL.SKIP`（或 8.3 `WL~1.SKI`）停用动态策略并透传原厂；若需退回旧版常驻 Loader，须经授权重刷原版本 `eg2270_loader.bi`。全部默认包保留 `.DO_NOT_FLASH`，校验通过不证明刷写安全。

### 里程碑与复现命令（`a970e09` → `937519c`）

| 提交 | 里程碑 | 关键核验结论 |
| --- | --- | --- |
| `5753bc8` | **H1 构建配对与原子发布** | `patch.py` / `z52patch/wl_patch.py` 构建前强制校验结构化 manifest（拒缺清单/零 ID/槽错配），先临时目录校验再原子写入 `WL.PATCH` |
| `6c99f81` | **D0 静态闭环** | 见 [D0_STATIC_CLOSURE.md](research/raw_precapture/D0_STATIC_CLOSURE.md) 与 `tools/research/d0_static_closure.py --emulate`（Unicorn 4/4 PASS）：闭合 SDHC `[vol+0x28]=0x402E99EC` 全 4 路同步 DMA、DAG 执行器 `0x40D1A038` 对 `PID 0x35/0x36` 超时 `rc=1` 自动重试不析构、DX（`4000×2672`）CropArea `(8,8,3984,2656)` 与 `PID 0x3E=4,128,256 B (1u)`，及全部 10 处 `P1..P6b` ROM 原指令与寄存器审计 |
| `6f59a03` | **Loader v2（L1–L3）** | ABI v2（`loader_id=0x325d8374`）、73 物理点 → 38 活跃稀疏逻辑槽（31 现有 + 7 静照 `30..36`，保留 19/62，零常驻策略）、通用 `b_cond_skip` 原语（P1 `0x40E765DC` / P5 `0x40E719F0` 零 clobber 快路径）、v1/v2 互拒、结构化 manifest、FAT32 8.3 回退；全宿主 + Unicorn + 无头 QEMU L3 通过 |
| `7b2a05c` | **`raw_precapture`（F1–F3 + Q1）** | Layer 2 `runtime/z52_still.{h,c}` + Layer 3 `features/photo/raw_precapture/`（`ram_bytes=5,888` 位于 `+0xB7C0..+0xCEC0 <= 0xD000`，默认不进 `full`，0 新增菜单/SNOR 位，保持 `M+0x294==3` 与 `Y` 只读），13/13 实编译 C 故障注入 + 无头 QEMU Q1 通过 |
| `999e772` | **精简重构** | 10 文件净删 `-513` 行，重建 `eg2270_loader.bi` 逐字节一致（SHA-256 `754e0b37...93bf`） |
| `937519c` | **v1 兼容彻底清除 + QEMU C15 E2E** | 彻底清除 `z52patch/wl_patch.py`、`tools/z52_ctl.py` 及测试中全部 Loader v1 兼容分支（严格要求 `abi_version==2`, `schema_version==2`, 非零 `loader_id`）；`eg2270_loader.bi` 仍逐字节一致；`selftest.py` 5/5（90 测）、Unicorn 56/56（0 跳过）与无头 QEMU C15 UI-1..UI-4 / DEMO / `WL.SKIP` 全通过 |

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
deps=$(mktemp -d)
python3 -m pip install --quiet --target "$deps" --only-binary=:all: unicorn==2.1.4
PYTHONPATH="$deps" python3 -B tools/research/d0_static_closure.py --emulate
PYTHONPATH="$deps" python3 -B -m unittest \
  tests.test_wl_patch tests.test_raw_precapture tests.test_architecture_audit \
  tests.test_nraw_opengate tests.test_toolchain -v
rm -rf "$deps"
```

---

## QEMU 快速验证

先按[构建步骤](../README.md)生成所需文件。默认工作区为 `~/z52-qemu-build`，需已有 `qemu-z63/build/qemu-system-aarch64` 和 `run_z52/nand_z52.img`。下例使用本地测试图 `build/colorchecker.raw`，也可省略 `--raw` 使用工作区已有的 `bars.raw`。

环境脚本见 [QEMU 构建](../qemu/setup_qemu.sh) 和 [NAND 初始化](../qemu/z52_nand_provision.py)。测试图可用 `python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw` 生成。

**静态启动与单次截屏**

```bash
./qemu/run_z52.sh --fw build/full/eg2270_full.bi \
  --raw build/colorchecker.raw --color-pipe auto \
  --headless --wake-hud --timeout 40 --out-png /tmp/z52.png
```

**动态注入与持续交互**需要两个终端。先启动 Loader v2 并保留 QMP 和 GDB 连接入口。

```bash
./qemu/run_z52.sh --fw build/loader/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto -display none -s
```

等取景画面启动后，在另一终端执行。`loader-inject` 推荐配合 `--manifest` 校验 v2 清单；状态命令使用同版、同预设静态构建的 RAM 布局，避免自动选中旧 manifest。

```bash
python3 tools/z52_ctl.py loader-inject build/sd_card/Z52/WL.PATCH \
  --manifest build/loader/loader_manifest.json
python3 tools/z52_ctl.py loader-status
python3 tools/z52_ctl.py --manifest build/full/manifest.json nraw-status
```

确认 `loaded=true`、`abi_version=2`、`last_status="OK"`，将 `patch_crc32`、`tick_count` 和 `hook_count` 与构建日志对照。运行时 `menu_count` 可为 0，不能据此判断生成的菜单失效。

**LUT 测试**使用独立目录。`QSD1` 负责补丁注入，`QSD2` 提供虚拟 LUT 文件。

```bash
qa_dir=$(mktemp -d)
python3 tools/cube2zlut.py --gen-test-pack "$qa_dir"
python3 tools/z52_ctl.py vfs-stage --dir "$qa_dir"
python3 tools/z52_ctl.py vfs-status
```

## 定向测试与运行时观测

[tools/selftest.py](../tools/selftest.py) 依次执行宿主单测、AArch64 编译与重定位、原厂包重打包校验和全预设 dry-run。只排查单个问题时可直接跑对应测试：

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_nraw_opengate tests.test_wl_patch tests.test_raw_precapture -v
python3 -m unittest tests.test_photo_lut tests.test_multi_menu -v
python3 tools/color_eval.py --raw build/colorchecker.raw --out-dir build/color_eval
```

`color_eval.py` 根据原厂和生成的曲线输出 `report.json`、Log 16-bit、CST Rec.709 和 VA 预览图。它适合离线比较三组曲线，不能替代面板或真实 JPEG 测量。

### CLI 控制

在已启动交互式 QEMU 的终端环境中执行。下例假定对应的是 `build/full` 的布局。写入动作会改变仿真状态，验证原厂菜单路径时只用查询命令。

```bash
z52ctl=(python3 tools/z52_ctl.py --manifest build/full/manifest.json)
"${z52ctl[@]}" status
"${z52ctl[@]}" menu-status
"${z52ctl[@]}" persist-status
"${z52ctl[@]}" log-status
"${z52ctl[@]}" arm
"${z52ctl[@]}" lut-set 4 rescan && "${z52ctl[@]}" lut-status
"${z52ctl[@]}" log-lut-set 2 force=1 rescan && "${z52ctl[@]}" log-lut-status
"${z52ctl[@]}" fc-set arri && "${z52ctl[@]}" fc-status
"${z52ctl[@]}" shutter-set leica && "${z52ctl[@]}" shutter-status
"${z52ctl[@]}" nraw-set low 4k3x2 force=1 && "${z52ctl[@]}" nraw-status
```

### 按键与时序

对应 `qemu-z63/hw/arm/nikon-z63-mcukeys.h`（Z5 II 5×6 `GPIOF` 矩阵与 GPIO 接线）：

| GUI 键盘快捷键 | 机身按键 / 功能 | `mcu-keys` Token |
| --- | --- | --- |
| `↑` / `↓` / `←` / `→` | 十字方向键（菜单导航） | `up` / `down` / `left` / `right` |
| `Enter` / 小键盘 `Enter` | `OK` 确认键 | `ok` |
| `M` / `I` / `D` / `P` | `MENU` / `i` 菜单 / `DISP` / `Playback` | `menu` / `i` / `disp` / `play` |
| `Backspace` / `Delete` | 删除键 (`Delete`) | `delete` |
| `V` | 照片 / 视频拨杆翻转 | `lever=photo` / `lever=video` |
| `H` / `Space` / `R` | 半按快门 / 全按快门 / 视频录制键 | `half` / `full` / `movie` |
| `A` / `F1` / `F2` | `AF-ON` / `Fn1` / `Fn2` | `af-on` / `fn` / `fn2` |
| `=` / `-` | 放大 / 缩小 | `zoom-in` / `zoom-out` |
| `W` / `S` / `Q` / `E` | 副选择器（摇杆）上 / 下 / 左 / 右 | `ss-up` / `ss-down` / `ss-left` / `ss-right` |

通过 QMP `qom-set /machine mcu-keys "<token>"` 另支持：`iso`、`exp-comp`、`picture-ctrl`、`release-mode`、`ss-center`、`dial-main=±N`、`dial-sub=±N`（`1..127`）、`mode=AUTO|P|S|A|M|U1|U2|U3`、`power=on|off`。（注意：`z52_qemu_overlay.patch` 未重映射 Z5 II 拨轮引脚，纯方向键切释放模式见下文速查。）

以下为原版 TCG 环境的按键时长参考。主机负载会影响虚拟时间，完成条件以状态变化为准。

| 操作类型 | `hold`（按下时长） | `delay`（释放间隔） | 备注 |
| --- | ---: | ---: | --- |
| 常规方向键 (`up`/`down`/`left`/`right`) | `0.36s` | `0.25s`（`0.24–0.30s`） | 低于 `0.35s` 易漏键 |
| `ok` / 进入子页 (`right`) | `0.38s` | `0.50–0.80s` | 给子页渲染留足虚拟时间 |
| `menu` 首次唤醒 | `0.45s` | `0.90s` | 配合状态计数重试最多 5 次 |

### Z5 II QEMU 菜单坐标、光标记忆与纯方向键 C15 导航速查

在无头 QEMU 编写自动 UI 脚本时，以下已实测坐标与记忆规则可避免盲按错位：

1. **左侧标签栏 `screendump` 像素同步**（`1024×682` P6 PPM）：
   - 菜单已打开判据：`rgb(15, 350) < (60, 60, 60)`（深灰/黑色侧栏背景）；
   - 左侧标签栏 `x = 15` 黄色选中高亮条的 `y` 坐标依次为：照片 `45`、视频 `145`、自定义设定 `245`、回放 `345`、设定 `445`、网络 `545`、我的菜单 `645`。
2. **光标记忆规则**：
   - `0x01A` 照片拍摄、自定义设定分类与 `0x297` 设定菜单在同一次会话内**记住上次停留行**（例如 `0x01A` 初始在行 `0` 重置，进过行 `6` 画质模式后，下次重开仍停在行 `6`）；
   - 离开 `d3` 预拍设置页前，若直接按 `menu` 关闭菜单，下次重开会直接恢复到 `d3` 内页——须先按 **`left × 2`** 退回 `d` 分类再关菜单；
   - `f1`（自定义 `i` 菜单 12 宫格）须按 **`MENU`** 保存并退出（按 `left` 只是左移格子）。
3. **精确行位表（从 0 起算）**：
   - **`0x01A` 照片拍摄**：`0`=重置、`1`=存储文件夹（无卡灰显）、`2`=文件命名、`3`=插槽 2 作用、`4`=影像区域、`5`=色调模式、`6`=图像品质（`0x02D`）；
   - **`0x02D` 图像品质（13 项循环回绕列表！）**：`0=RAW+FINE★`、`6=RAW`、`10=NORMAL`（默认）、`12=BASIC`。**严禁盲目多按 `up` 试图顶到第 0 项**（会循环绕回尾部），必须按精确差值移动（`10→0`：`up × 10`；`0→6`：`down × 6`；`6→10`：`down × 4`）；
   - **自定义设定分类**：`0`=重置、`1=a`、`2=b`、`3=c`、`4=d`（进入 `d → row 2` 即 `d3` 预拍选项：预拍 `OFF/0.3s/0.5s/1s`，正拍 `MAX/1s/2s/3s`）、`5=e`、`6=f`（进入 `f → row 0` 即 `f1` 自定义 `i` 菜单；槽 0 默认 `Picture Control`，向下 `down × 24` 为 `レリーズモード` 释放模式，`down × 23` 为 `d3`）；
   - **`0x297` 设定菜单**：从顶部 `up × 1` 回绕至最底行「固件版本」；从最底行 `up × 3` 为「无存储卡时释放快门（`カードなし時レリーズ`）」（合成 `qemu/snor_user_z52.bin` 默认已是 `OK` / 允许释放）；`up × 13` 为「照相机声音」（`up × 12` 为静音模式，见坑 10）。
4. **纯方向键切换 C15 / C30（绕过未映射的 Z5 II 拨轮）**：
   - `z52_qemu_overlay.patch` 未重映射 Z5 II 的 `dial-main`/`dial-sub` 引脚；
   - 可通过 `f1` 将 `レリーズモード`（释放模式，`down × 24`）绑定到 `i` 菜单槽 0；随后在 LiveView 按 **`i → ok`** 即可呼出 7 格横向释放模式栏：`0=S, 1=CL, 2=CH, 3=CH+, 4=C15, 5=C30, 6=Self-timer`，方向键选中后按 `ok` 提交，再按 `i` 关闭回到 LiveView。
5. **QEMU SD 卡环境边界**：
   - `qemu-z63` 中 Z5 II SD1（`0x17820000`/`0x17828200`）在 `nikon-z63-storage.h` 硬编码 `CARD_INSERTED=0`，SD2（`0x17b00000`）为纯零 RAM，`cfexpress=on` 仅适用于 Z6 III，LiveView HUD 恒显示 `[ -E- ]`。`QSD1`/`QSD2` 仅为自制 Loader/LUT 内存邮箱，对原厂 FAT/VFS 不可见。因此任何需要真实 SD 卡落盘 DCIM `.NEF`/`.JPG` 与回放的用例均须在物理实机执行。

### RAM 轮询条件

| 状态结构 | 基址 (VA) | 关键轮询字段（字节偏移） | 典型用途 |
| --- | --- | --- | --- |
| `gate_state` | `0x0A165F0000` | `+0x00 magic (0x5A353247)`, `+0x08 state`, `+0x14 arm_source`, `+0x1C poll_count` | 确认补丁心跳存活及 `ARMED` 来源 |
| `persist_state` / Word 1 & 2 | `0x0A165F0040` / `0x0A03EA2374` (`0x0F0B`) & `0x0A03EA23C8` (`0x0F20`) | Word 1 (`FC/Shutter/N-RAW/Log`), Word 2 (`bits 0..3 photo_lut`, `bits 4..7 log_lut`, `0xA000` + CRC-8) | 验证双字 SNOR 持久化落盘与重启恢复 |
| `menu_state` | `0x0A165F0060` | `+0x00 video_entry_cnt`, `+0x04 video_refresh_cnt`, `+0x08 open_custom_cnt`, `+0x0C sub_entry_cnt`, `+0x10 pick_cnt`, `+0x14 active_custom_idx` | **UI 导航同步核心判据** |
| `lv_pipe_ctrl` | `0x0A165F00C0` | `+0x00 fc_lut_va`, `+0x18 fc_frames`, `+0x30 active_owner`, `+0x34 skip_count`, `+0x38 last_y_va` (`0x0C..`/`0x0E..`) | 确认伪色 WB 缓存路径与 8 槽去重环 |
| `raw_precapture` (`Z5RP`) | `0x0A165FB7C0`（`full + raw_precapture`） | `+0x00 magic (0x5A355250)`, `ver`, `warm_init_count`, `active_count`, `first_error` | 验证 RAW 预拍初始化与资源账本（以同版 manifest `ram_slots` 为准） |
| `isp_mipu_state` | `0x0A165FD000` | `+0x00 magic (0x5A354D50)`, `active`, `fit_count`, `s1_apply_count`, `s2_apply_count` | 验证 Photo LUT 硬件 `MIPU_LV` |
| `disp_va_state` | `0x0A165FE000` | `+0x00 magic (0x5A355641)`, `m0_owner`, `m1_override_active`, `upload_count`, `cb_inv_count` | 验证 Video Log LUT 硬件 View Assist |
| `loader_state` | `0x0A165FF000` | `+0x00 magic (0x5A353244)`, `+0x04 abi_version (2)`, `+0x08 loaded`, `+0x1C tick_count`, `+0x20 hook_count`, `+0x2C last_status`, `+0x34 done`, `+0x38 loader_id`, `+0x3C active_slots` | 验证 Loader v2 状态机（`NO_FILE / BAD_ABI / BAD_ID / BAD_CRC / SKIPPED / OK`）与注册数 |

- **四大同步模式**：
  1. **打开视频主菜单**：循环按 `menu` 直到 `menu_state.video_entry_cnt > 0`（同时证明 `.data` 菜单钩子已生效，尤其适用于 `WL.PATCH` 动态加载后的首测）。
  2. **叶级子页 `OK` 确认返回（`ok_and_wait_parent`）**：按 `ok` 前记录 `before_ent = video_entry_cnt`，轮询直至 `video_entry_cnt > before_ent`（自动等完尼康原生 OK 确认闪烁与 pop-back），再等待 `~0.4s` 稳定。
  3. **`0x111` 视频文件类型切换提示框**：选中原厂 N-RAW 按 `ok` 后，尼康原生会弹出约 **2–3s 信息提示框**（"画面尺寸/帧频可能会改变"）再返回父页；需轮询 `video_entry_cnt > before_ent` 最多 `9s`，超时则补按一次 `ok` 关闭提示框。
  4. **未知行位探测（如 `0x2D5` 照相机声音）**：按 `right` 前记录 `open_custom_cnt`，若未递增则 `left + down` 尝试下一行，避免依赖脆弱行号。

## QEMU 自动化与原始启动参数

日常用 `qemu/run_z52.sh`。需要复现移植环境时，可按下面的参数直接启动。启动前确保相同运行目录没有其他 QEMU 实例。脚本每次复制 NAND，仅在缺少运行副本或指定 `--reset-settings` 时重新复制 SNOR。排查持久化时保留运行副本。

- `qemu/snor_user_z52.bin` → `~/z52-qemu-build/run_z52/snor_run.bin`
- `~/z52-qemu-build/run_z52/nand_z52.img` → `~/z52-qemu-build/run_z52/nand_run.img`
- 删除旧的 `qmp.sock`、`frame.ppm`、`z52_run.log`
- **精确启动参数**：
```bash
RUN_DIR="$HOME/z52-qemu-build/run_z52"
Z52_COLOR_PIPE=auto ~/z52-qemu-build/qemu-z63/build/qemu-system-aarch64 \
  -name z52-qa -cpu cortex-a53 -smp 4,maxcpus=5 \
  -bios build/full/eg2270_full.bi \
  -serial null -monitor none -display none \
  -machine "nikon-z63,snor-user=$RUN_DIR/snor_run.bin,nand=$RUN_DIR/nand_run.img,\
mcu-image=unpacked_z52/ex2270_010000.bi,\
mcu-wires=B14=a3:2+E3=a3:3+D12=a4:3+G6=a4:7+G8=a3:12+D7=a3:7,\
mcu-pins=D13=1:G7=1:E9=1:C2=0,\
z9-capture=on,z9-capture-raw=$RUN_DIR/bars.raw,\
gfx-skip-unmodelled=on,sio-sink=9:8:7:5" \
  -qmp "unix:$RUN_DIR/qmp.sock,server,nowait" \
  -s
```
- **关键点**：`mcu-wires` 必须用 Z5 II 接线（`B14=a3:2` 为 `TX_READY`，**严禁**将 `F4` 接入，否则冲突 `GPIOF` 按键矩阵）；`mcu-pins=D13=1:G7=1:E9=1:C2=0` 避免电池/USB-PD 误判插线。

**启动完成判据**：轮询 `z52_run.log` 出现 `"direct input (live view)"` 后再等待约 `3.5s` 让 UI/MCU 初始化稳定。

### QMP 单客户端与事件处理

- QEMU 的 `-qmp unix:.../qmp.sock,server,nowait` **同一时刻只服务一个 QMP 客户端**。
- **常见错误**：自动化脚本已长连接 `qmp.sock` 时，又通过 `subprocess` 调用 `python3 tools/z52_ctl.py status / menu-status`——`z52_ctl.py` 会重新连接同一个 `qmp.sock`，导致挂死或超时。
- **正确做法**：
  1. 在已有 QMP 连接上直接发 `human-monitor-command` 执行 HMP `xp /<N>wx <va>` 读取客体 RAM（与 `tools/z52_ctl.py` 的 `read_words()` 逻辑一致）；
  2. `cmd()` 接收循环必须主动丢弃异步事件包（`if "event" not in r: return r`），防止 `STOP`/`RESUME`/`SHUTDOWN` 事件打乱请求-响应配对。

### GDB RSP 内存注入会暂停 QEMU（必须 `cont` 恢复）

- `tools/z52_ctl.py` 中的 `loader-inject`、`vfs-stage`、`arm`/`disarm`、`*-set` 以及 `gdb_write_bytes()` / `gdb_write_u32()` 通过 GDB RSP（`127.0.0.1:1234`）向客体虚拟内存写入数据：
  - **QEMU 单文件 SD 邮箱 (`"QSD1"`)**：
    - 邮箱头 `0x0A165E0000`（64 B，`magic = 0x51534431 "QSD1"`，inline 负载紧跟在 `+0x40`，上限 `0xFFC0` B）；
    - 超大负载（`> 0xFFC0` B，如完整 `WL.PATCH`）写入扩展区 `0x0A18000000` 并在邮箱头 `payload_va` 填入该地址；
    - 注入后需清零 `LOADER_STATE_VA + 0x34`（`0x0A165FF034`，`done = 0`）以重新唤醒加载器轮询。
  - **QEMU 多文件虚拟 SD (`"QSD2"`, 用于 8 槽 Photo/Video `.ZLUT v2/v3` 联测)**：
    - 目录区位于暂存页顶端 4 KB **`0x0A165EF000`**（`2,112 B`：`64 B` 头 `{magic=0x51534432, count, generation, reserved[13]}` + `32 × 64 B` 目录项 `{u64 payload_va, u32 payload_size, u32 flags, char rel_path[48]}`），文件负载 64 B 对齐存放在 **`0x0A18200000+`**（与 `QSD1` 的 `0x0A18000000` 相隔 2 MB 互不干扰）；
    - 写入顺序必须为 **负载 → 目录项 → 最后写头并递增 `generation`**，固件检测到 `z52_lut_vfs_generation()` 变化即原子热重载，无需重启 QEMU；
    - 投递命令见页首 LUT 测试。
- **致命坑**：只要 GDB 客户端连入 `1234` 端口执行内存写，QEMU vCPU 会**隐式暂停（`running=false`）**；即便随后发 `D`（detach），在某些时序下 QEMU 仍可能停在停止态，导致 `loader_state` / `gate_state` 永远不推进。
- **强制规范**：每次 GDB 写入完成后，**必须**通过 QMP 发送 `cont`（独立运行 `tools/z52_ctl.py` 时默认已自动补发非阻塞 `cont`，脚本内自持 QMP 连接时可传 `--no-cont` 并由脚本统一 `cont`），并在等待循环中检查 `query-status`（若 `running == False` 自动补发 `cont`）。

### 实时 `screendump` 与一次性 `scanout-dump` 的区别

| 机制 | 启用方式 | 行为差异 | 适用场景 |
| --- | --- | --- | --- |
| `scanout-dump` | `-machine ...,scanout-dump=frame.ppm` | **一次性**：仅在首次显示扫描输出时落盘一次，后续菜单切换不会更新 | `./qemu/run_z52.sh --headless` 快速开机冒烟 |
| QMP `screendump` | `{"execute": "screendump", "arguments": {"filename": ".../live_snap.ppm"}}` | **按需实时**：每次调用均捕获当前 LCD 帧缓冲为 P6 PPM，可无限次连拍 | 多步骤菜单/子页/状态机自动化视觉回归 |

> 配合纯 Python `struct + zlib` 将 P6 PPM 转为 PNG，零第三方依赖（无需 Pillow）。

### 可复用的 QMP / GDB 脚本

从仓库根目录使用。脚本定义连接、轮询、截图和邮箱写入函数。持有 QMP 连接时通过已有连接发送 `cont`，避免另起客户端。`inject_mailbox` 返回后立即恢复 vCPU。

```python
#!/usr/bin/env python3
"""Minimal reusable headless QEMU QMP + GDB test harness for Nikon Z5 II C1.20."""
from __future__ import annotations

import json, re, shutil, socket, struct, subprocess, sys, time, zlib
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
from firmware.z52_c120.symbols import STATE_RAM_VA
from tools.z52_ctl import (
    LOADER_STATE_VA, QEMU_EXT_PAYLOAD_VA, QEMU_STAGING_VA,
    gdb_write_bytes, gdb_write_u32,
)

RUN_DIR = Path.home() / "z52-qemu-build" / "run_z52"
QEMU_BIN = Path.home() / "z52-qemu-build" / "qemu-z63" / "build" / "qemu-system-aarch64"
MENU_VA = STATE_RAM_VA + 0x60  # 0x0A165F0060
LOADER_ST = {
    0x00: "IDLE", 0x01: "OK", 0x02: "NO_FILE", 0x03: "READ_ERR",
    0x04: "BAD_HDR", 0x05: "BAD_ABI", 0x06: "BAD_ID", 0x07: "BAD_CRC",
    0x0E: "INIT_FAIL", 0x0F: "SKIPPED",
}


def ppm_to_png(ppm: Path, png: Path) -> None:
    with open(ppm, "rb") as f:
        f.readline()
        line = f.readline()
        while line.startswith(b"#"):
            line = f.readline()
        w, h = map(int, line.split())
        f.readline()
        rgb = f.read()
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + rgb[y * w * 3 : (y + 1) * w * 3] for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


class Z52Qmp:
    def __init__(self, sock_path: Path) -> None:
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(10.0)
        self.s.connect(str(sock_path))
        self._buf = b""
        self._recv()
        self.cmd("qmp_capabilities")

    def _recv(self) -> dict:
        while b"\n" not in self._buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("QMP closed")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return json.loads(line.decode())

    def cmd(self, execute: str, arguments: dict | None = None) -> dict:
        msg: dict = {"execute": execute}
        if arguments is not None:
            msg["arguments"] = arguments
        self.s.sendall((json.dumps(msg) + "\n").encode())
        while True:
            r = self._recv()
            if "event" not in r:  # skip async STOP/RESUME/SHUTDOWN events
                return r

    def read_words(self, va: int, count: int) -> list[int]:
        out = self.cmd("human-monitor-command", {"command-line": f"xp /{count}wx {va:#x}"}).get("return", "")
        words = [int(t, 16) for ln in out.splitlines() if ":" in ln for t in re.findall(r"0x[0-9a-fA-F]+", ln.split(":", 1)[1])]
        return words[:count]

    def key(self, name: str, count: int = 1, hold: float = 0.36, delay: float = 0.25) -> None:
        for _ in range(count):
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": name})
            time.sleep(hold)
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": ""})
            time.sleep(delay)

    def snap(self, out_png: Path, wait: float = 0.45) -> None:
        time.sleep(wait)
        ppm = RUN_DIR / "live_snap.ppm"
        ppm.unlink(missing_ok=True)
        self.cmd("screendump", {"filename": str(ppm)})
        if ppm.exists():
            ppm_to_png(ppm, out_png)

    def ok_and_wait_parent(self, timeout: float = 6.0) -> bool:
        before = self.read_words(MENU_VA, 1)[0]
        self.key("ok", 1, hold=0.38, delay=0.30)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.read_words(MENU_VA, 1)[0] > before:
                time.sleep(0.40)
                return True
            time.sleep(0.15)
        return False

    def wait_loader(self, expect: str, timeout: float = 20.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self.cmd("query-status").get("return", {}).get("running", True):
                self.cmd("cont")  # resume if GDB stub left vCPUs paused
            w = self.read_words(LOADER_STATE_VA, 14)
            st = {"loaded": bool(w[2]), "tick_cnt": w[7], "hook_cnt": w[8], "status": LOADER_ST.get(w[11], hex(w[11]))}
            if st["status"] == expect:
                return st
            time.sleep(0.4)
        raise TimeoutError(f"Loader did not reach {expect}: {st}")


def inject_mailbox(rel_path: bytes, payload: bytes, gdb_port: int = 1234) -> None:
    payload_va = 0 if len(payload) <= 0xFFC0 else QEMU_EXT_PAYLOAD_VA
    dst_va = (QEMU_STAGING_VA + 64) if payload_va == 0 else payload_va
    if payload:
        gdb_write_bytes("127.0.0.1", gdb_port, dst_va, payload)
    rel = rel_path + bytes(32 - len(rel_path))
    hdr = struct.pack("<IIIIQQ32s", 0x51534431, 1, len(payload), 0, payload_va, 0, rel)
    gdb_write_bytes("127.0.0.1", gdb_port, QEMU_STAGING_VA, hdr)
    gdb_write_u32("127.0.0.1", gdb_port, LOADER_STATE_VA + 0x34, 0)  # re-arm probe (done=0)
    # Caller MUST invoke q.cmd("cont") right after!
```

---

## 复核 ROM 调用点

以下示例从仓库根目录的 Python 环境执行。用 `Image` 读取 VA，再封装带可执行节的 ELF64，便于 `llvm-objdump-21` 显示正确的分支目标。

```python
import struct, subprocess, tempfile
from pathlib import Path
from z52patch.image import Image

image = Image(Path("unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
va, size = 0x40F4F034, 16
code = image.read(va, size)
header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01" + bytes(9),
                     2, 183, 1, va, 64, 120 + size, 0, 64, 56, 1, 64, 2, 0)
segment = struct.pack("<IIQQQQQQ", 1, 5, 120, va, va, size, size, 0x1000)
section = struct.pack("<IIQQQQIIQQ", 0, 1, 6, va, 120, size, 0, 0, 4, 0)
with tempfile.NamedTemporaryFile() as f:
    Path(f.name).write_bytes(header + segment + code + bytes(64) + section)
    subprocess.run(["llvm-objdump-21", "-d", f.name], check=True)
```

---

## 按现象排查

| 现象 | 优先检查 |
| --- | --- |
| 预拍短暂能回看，随后卡死且无文件 | 停用旧版 RAW 预拍，见[写卡前的缺陷与回归](#写卡前的缺陷与回归)。 |
| 首次加载时释放模式键无反应 | 见[按键映射和实机隔离](#首次加载与释放模式键)。 |
| QMP 无响应 | `qmp.sock` 同时只服务一个客户端。释放已有连接后再运行 `z52_ctl.py`。GDB 写入后用 QMP `cont` 恢复，工具默认自动发送。 |
| 按键无效、截图不变 | `qom-set` 写 `/machine` 的 `mcu-keys`，如 `menu` 保持 360–450 ms 后写空串释放。轮询 `menu-status` 和 `gate` 状态，切换拨杆用 `lever=video` 或 `lever=photo`，连续截图用 `screendump`。 |
| 实机找不到补丁或报 `BAD_ABI` / `BAD_ID` | 检查 `Z52` 目录、`WL.SKIP` 和 8.3 短名 `WL~1.PAT`/`WL.PAT`、`WL~1.SKI`/`WL.SKI`。Loader v2（`abi_version=2`, `0x325d8374`）与旧 v1 严格互拒，须先核对机身 Loader 与 manifest 配对。 |
| 实机 Loader 模式下 LUT 槽位全显示 Empty | 除检查路径 `Z52/LUTS/{VIDEO,PHOTO}/LUT02..08.ZLUT`（无下划线）外，旧版将 `Z52_LUT_SCRATCH_LOCK_VA` 放在 `0x0A165DFFFC`，Loader 冷启动仅拷贝到 `0x40900000` 未清零该段 LPDDR4，实机随机非零值会导致 `z52_lut_load_slot()` 永久返回 `Z52_LUT_ERR_BUSY`。已移至 `z52_core_ram_t.lut_scratch_lock` (`0x0A165F0098`)，随 `z52_gate_early_reset_trampoline` 在冷启动与唤醒时自动清零。 |
| 子页黑屏、OK 无效、标题不更新 | 查[视口、事件与文本绑定](Z52_UI_AND_MENU_RE.md)。中文界面 ASCII 异常时检查英文字库。快门音灰显先查静音模式。 |
| 伪色闪烁、实机掉帧、JPEG 重复套色 | 查[格式、裁剪、防重复处理与缓存维护](Z52_ISP_DISP_COLOR_RE.md)。QEMU 无法复现实机 NC 访存代价，JPEG 寄存器桩无法验证成片。 |
| 返回取景卡死 | 以 4K 16:9 为对照，记录画幅、帧率、切换顺序及停机阶段。查下方历史回归记录。 |

## 按原编号查故障根因

以下保留全部 27 条故障的原编号与专用诊断信息；与专题页相同的长表改由链接指向。历史上在 ABI v1 时期定位并修复的条目保留原记录并标明 `[历史 v1]`。

### 1–2 地址转换与反汇编

- **现象**：读取或修改 `.data` 页描述符（如 `0x0A028C35D0`）时读到全零或错位字节。
- **根因**：`eg2270_0120i0.bi` 中 `.text`/`.rodata` 基址为 `0x40160000`（文件偏移 `0x0`），而 `.data` 虚拟地址为 **`0x0A02808000`**，对应文件偏移 **`0x482B000`**，两者差值为 **`DATA_DELTA = 0x0A02808000 - 0x482B000 = 0x9FDFDD000`**（手算极易把 `0x9FDFDD000` 误算成 `0x9FDFFD000`）。
- **已验证修复**：**绝不手算偏移**；所有脚本和补丁构建统一通过 `z52patch.image.Image`（`read`/`u32`/`u64`/`put`）或 `z52patch.image.va_to_offset(va)` / `extent(va, len)` 访问，由 `firmware/z52_c120/package.json` 单一数据源驱动并自动拦截跨地址域越界。

反汇编使用上方[复核 ROM 调用点](#复核-rom-调用点)带可执行节的 ELF 示例。旧的裸 binary 和 `--adjust-vma` 用法不适用于 `llvm-objdump-21`。

### 3 常驻加载器与 `WL.PATCH` 的纯只读（Pure-RO）约束

- **现象**：向 `runtime/` 或 `features/` 添加可写静态变量或非双重 `const` 指针数组（如 `static const char *paths[] = {...};`）后，链接失败并报 `Mutable or non-PROGBITS section not allowed: .data / .bss / .data.rel.ro`。
- **根因**：常驻加载器与静态固件直接链接在闪存 ROX 代码洞，`z52patch/linker.py`（`link_elfs`）强制校验所有分配节必须满足 `sh_type == SHT_PROGBITS && !(sh_flags & SHF_WRITE)`；当前 `WL.PATCH` 同样保持 100% Pure-RO（`data=0 B, bss=0 B`）。
- **已验证修复**：
  1. 零 `.data` / 零 `.bss` / 零 `.data.rel.ro`：所有运行期可变状态统一放在固定 RW RAM 结构体（`Z52_STATE_RAM_VA`、`RamAllocator` 槽位及 `+0xD000/+0xE000/+0xF000` 驱动槽），通过 `magic` 字段做首次懒初始化；
  2. 避免可写静态指针数组，改用内联 `if` 分支、`static const` 纯标量数组或双重 `const`（`static const char *const arr[]`）。

### 4 FAT32 8.3 短文件名回退（`WL.PATCH` 找不到）

- **现象**：exFAT 卡可正常识别 `Z52\WL.PATCH` 与 `Z52\WL.SKIP`，但在部分 FAT32 格式化卡或旧驱动路径下 `fw_fs_file_exists` 返回不存在。
- **根因**：`.PATCH`（5 字符扩展名）与 `.SKIP`（4 字符扩展名）超出 FAT 8.3 规范，当固件走短名目录项查找时会被映射为 `WL~1.PAT` / `WL.PAT`。
- **已验证修复**：在 `runtime/z52_loader.c` 的 `loader_find_patch_path()` 与 `loader_skip_requested()` 中按固定优先级回退探测：
  - 补丁包：`Z52\WL.PATCH` → `Z52\WL~1.PAT` → `Z52\WL.PAT`
  - 跳过标志：`Z52\WL.SKIP` → `Z52\WL~1.SKI` → `Z52\WL.SKI`

### 5–10 菜单与字库

| 原编号 | 诊断入口 |
| --- | --- |
| 5 | `0x0BC` 黑屏先查 `PageDesc +0x20…+0x37` 和双矩形 |
| 6 | 触摸正常但实体 OK 无效，查 `0x2B7` 和 `0x6E3` 返回目标 |
| 7 | 小写 `q` 变图标，查 `FW_LANG_EN` 和字体记录对齐 |
| 8 | 自定义设定标题错位，查 `0x429E400C` 分类反查和 `0x4B1D` 徽章 |
| 9 | 标题不刷新区分列表行与独立控件，后者需完成 `mode 2` 到 `3` 的转换 |
| 10 | 照相机声音灰显先检查静音模式和原厂禁用标志 |

- **现象（坑 10）**：测试脚本在设定菜单（`0x297`）导航后发现 `照相机声音 (0x2D5)` 变灰不可进入，导致 `Shutter sound (0x2D7)` 无法打开。
- **根因**：在 `0x297` 菜单中，**静音模式（`Silent mode`）**紧挨在 `照相机声音` 下方（从底部 `固件版本` 向上按 12 下是 `静音模式`，向上按 **13 下** 才是 `照相机声音`）。一旦误触开启静音模式，原厂固件会强制灰显 `照相机声音`。
- **已验证修复**：
  1. 自动化脚本从 `固件版本` 直接 `up 13` 跳过 `静音模式`，并每次启动从干净 `qemu/snor_user_z52.bin` 复制 `snor_run.bin`；
  2. 实机或交互测试中如见 `照相机声音` 灰显，先关闭设定菜单中的「静音模式」。

对应表、回调和修正方法见[原生菜单](Z52_UI_AND_MENU_RE.md)。

### 11–12 分层和 Loader 绑定

分层检查见[开发规范](../AGENTS.md)。Loader 不能靠可写全局变量保存接口哈希。打包阶段由 `compute_loader_abi_hash()` 计算并回填 `z52_loader_id_const`。遇到 `BAD_ID (0x06)` 或 `BAD_ABI (0x05)` 应核对生成补丁时使用的 v2 清单和机身所装版本。

### 13 AArch64 `stage="after"` BL 挂点看不到被 callee 覆写的 `x1` 输出指针 & NCTG `a1` 写错寄存器

- **现象**：`nraw_opengate` 的码率行（`0x40D2167C`）和主动/编码/读出几何（`0x4103E994` / `0x4103E934` / `0x4103E8C0`）仅挂 `stage="after"` 时无法改写输出结构；NCTG 包装函数若改写 `a0` 而非 `a1` 会破坏输入上下文。
- **根因**：上述固件函数签名均为 `void fn(const ctx *x0, out_buf *x1)`，callee 内部会覆写 `x1`，跳板在 `after` 阶段看到的 `regs[0..1]` 已是返回后的脏寄存器；NCTG 写回调的输出记录指针在 **`a1`**（`x1`），`a0` 仅是输入上下文。
- **已验证修复**：
  1. 凡需在返回后改写出参的 BL/B 挂点均成对注册 `before` + `after`：`before` 捕获原始 `regs[0..1]`（按 CPU 核心分槽存入状态 RAM，或如 `MIPU_LV` 证实 callee 仅取 `(x0, x1)` 时通过 AAPCS 未使用寄存器 `regs[6..7]` 传递），`after` 校验指针并改写输出；
  2. 4 个 NCTG 包装函数一律仅写输出记录 **`a1`**，且按 `*(uint32_t *)(a0 + 0x20) == 6`（N-RAW）门控。

### 14 `shutter_sound` 实机电子快门无声（`0x220A` 门控、空槽与蜂鸣音隔离）

- **现象**：实机开启非 `Stock` 预设并在电子快门（如 `C15` / `C30`）拍摄时，仅有合焦蜂鸣音而完全没有电子快门音；旧版还会因覆写 `0x0A1C317980` / `0x0A1C319800` 污染原厂蜂鸣音，且在原厂槽为空时 `slots_redirected_mask` 为 `0x0`。
- **根因**：
  1. `CaptureService.c`（`0x40F51FB0` / `0x40F406A8`）在触发电子快门发声前检查设置 `0x220A`（`0x0A03EB4EF0`），而 Z5 II 原厂隐藏了「照相机声音」前 3 行并在 `0x40473EA0` 将 `0x220A` 默认置 `0`；
  2. `CaptureShutterSound.c`（`0x40F6FD5C`）读设置 `0x02001BBA`（`0x0A03EA8E90`）映射为 `sound_id (6, 13, 17, 21, 25)`，但 Z5 II 固件的 `0x40E31BA4` 仅对 `0..7` 有效（`10..25` 返回 NULL），需确保 `0x02001BBA = 0`（命中 `sound_id 6` → 槽 7 `0x0A03A58820`）；
  3. 播放路径 `0x40E2E148` 检查快门音量 `0x0A03A586A4`（原厂与蜂鸣音音量 `0x0A03A586A0` 同步，关闭蜂鸣音会导致快门音量为 `0` 而静音）；
  4. DRAM 槽 `8/9`（`0x0A1C317980` / `0x0A1C319800`）实为蜂鸣音缓冲，而非电子快门音。
- **已验证修复**（首次修复于 `[历史 v1]` `loader_id=0x2bad793d`，`build/shutter-fix/sd_card/Z52/WL.PATCH` CRC32 `0x99e71af8`，已完整保留至现行 Loader v2 主干）：
  1. 在 `Z52_RAM_SHUTTER_SOUND_VA`（`ram_bytes = 8192`）内开辟专属 64 B 对齐 WB 缓冲 `custom_pcm[7712]`（经 `dc cvac` 刷至 PoC），不再改动原厂蜂鸣音槽 `8/9`；
  2. 将动态槽 `0..7` 全部重定向到 `custom_pcm`（无论原槽是否为空，仍对非空原槽懒备份）；
  3. 启用自定义预设且静音模式 `0x06001BB2`（`0x0A03EA8E70`）为 `0` 时，自动置 `0x220A = 1`、`0x02001BBA = 0`，并将硬件快门音量 `0x0A03A586A4` 拉满至最大档 `5`；同时对 3 个内置预设做 `tanh` 软饱和响度提升（RMS 提升 +6.3～+7.5 dB）；静音模式开启时保持 `0x220A = 0`；切回 `Stock` 全部还原。
  4. **验证**：宿主 C 行为测试与无头 QEMU 动态注入验证 `Leica M` 激活（`slots_redirected=0xff`、`0x220A=1`、`slot7->0x0A165F1700`、蜂鸣音槽 8 未改）、静音模式切换（`0x220A` `1->0->1`）及 `Stock` 完整还原均通过。物理扬声器实际发声仍待实机确认。

### 15 `qemu-z63` `z9lab` 硬件 JPEG 寄存器为只写模型 & 连续拍照同 PA 去重陷阱

- **现象**：在 QEMU 中读取硬件 JPEG 寄存器 `0x15E20410..0x15E20434` 无法回读刚写入的 NV16 地址；若照片 LUT 的 JPEG 去重只比较 `(y_pa, uv_pa)` 而不随帧重置，实机连拍复用同一块 EXPEED 7 NV16 缓冲时第二张起会漏烘焙。
- **根因**：`qemu-z63` 的 `z9lab` 对 `JPEG_0/1` 地址寄存器实现为只写桩；实机硬件预检与正式编码会在同一次拍摄内以相同 `(y_pa, uv_pa)` 触发两次，但下一次拍摄可能复用同一地址。
- **已验证修复**：
  1. `photo_lut.c` 引入短 TTL（`4` tick）、LiveView 刷新、模式切换和重扫自动复位去重状态；静态拍照 NV16 烘焙已升级为经由 `runtime/z52_mem.h` 的 **WB 可缓存 `0x0C/0x0E` 路径 + 4 顶点四面体 17³ 插值 + 完整 `dc ivac` / `dc civac` 维护**；
  2. 验证策略采用**双层闭环**：QEMU 内核态验证客体 RX 空间 BL 站位（`0x40C9C89C`/`0x40C9C8E4`）及加载器跳板槽 `0,1` 已准确指向 `z52_photo_lut_pre_jpeg`，同时用宿主机编译 C 行为测试（`tests/test_photo_lut.py::TestPhotoLutRuntimeBehavior`）完整验证 NV16 烘焙像素值、连续同 PA 去重复位与 D-cache 维护调用。

### 16 双字设置扩展

- **现象**：原有持久化字 `0x0F0B`（`0x0A03EA2374`）的 13 位可用载荷已用 12 位，无法容纳两个 4-bit（`0..8`）8 槽 LUT 索引。
- **根因**：直接改写加载器导出 ABI 会迫使所有用户重刷 `eg2270_loader.bi`。
- **已验证修复**：定位到第 2 个结构完全一致的 1-byte-in-4-byte SNOR 设置项 **`0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`）**，在 `runtime/z52_persist.h` 中全部以 **`static inline`** 实现 `z52_persist2_*`（同样保留原厂低 8 位 + `0xA000` 魔数 + CRC-8），`WL.PATCH` 直接内联使用（`[历史 v1]` 引入时无需改常驻 ABI，现行 Loader v2 沿用该双字方案）。

字段、迁移关系和取值见[持久化布局](FEATURES_AND_ARCH.md#断电持久化)。

### 17 轮询 OSD 与帧提交

- **现象**：早期版本在 `0x41013668`（~140 Hz）轮询渲染 Format 6 OSD，严重卡顿并与 HUD 冲突；随后迁移到 LiveView NV12 帧钩子后的旧版 CPU `16×16×32` 3D LUT 仍在非缓存 DRAM 上跑出 ~3 FPS 且毁坏 N-Log 颜色（详见坑 24、坑 25）。

视频 LUT 使用 DISP，照片预览使用 `MIPU_LV`。伪色主入口在 DISP 锁前（槽 53），槽 17 保留回退。回放和菜单的 `0x402DDDDC` 不应用作取景入口。

### 18 Multi-Log View Assist 双槽位（`IX=0` & `IX=1`）与 `g14` 仲裁解耦

- **现象**：切换 S-Log3 / Log3G10 后开启机内 View Assist 或 Video Log LUT 时，部分场景色彩未生效，或 `log` 与 `log_lut` 互相覆盖表项。
- **根因**：
  1. Z5 II C1.20 的 Mode-1 View Assist 表存在 **`IX=0`**（MAT `0x0A02810BA0/BB8`、CurA `0x0A02810F38/FB8`、CurB `0x0A02811938/9B8`）和 **`IX=1`**（MAT `0x0A02810CA8/CC0`、CurA `0x0A02811438/4B8`、CurB `0x0A02811E38/EB8`）两套槽位，旧代码仅覆写了部分表；
  2. Video SDR 模式下 `m1=0, m0=0` 使用 Mode-0 表（`0x0A02810B40/58` 等，原厂 `enB=0, enA=0`），开启自定义 LUT 时必须统一仲裁 Mode-1 与 Mode-0 所有权并管理 `g14`（`0x040018C6`）。
- **已验证修复**：抽象 Layer-2 通用驱动 `runtime/z52_disp_va.{h,c}`（独占 `+0xE000`）：`log.c` 仅注册 Mode-1 基线（N-Log/S-Log3/Log3G10），`z52_log_lut.c` 通过优先级接口覆盖 Mode-1（Log 模式）或 Mode-0（SDR 模式），退出/切换自动无损还原原厂表与 `g14`，两特性零交叉引用。

### 19 S-Log3 / Log3G10 宽色域虚拟蓝原色的负 CIE Y 死黑截断（ACES 1.3 色域压缩）

- **现象**：用常规「按 Rec.709 CIE 亮度 `lum = 0.2126R + 0.7152G + 0.0722B` 向中性灰拉回、且 `lum <= 0` 置黑」算法生成 S-Log3 / Log3G10 → Rec.709 17³ LUT 时，SMPTE 彩条纯蓝条在 Log3G10 下直接变成 **`(0, 0, 0)` 死黑**，且红/绿高饱和色发生洋红/青色偏。
- **根因**：Sony `S-Gamut3.Cine`（`B=(0.0890, -0.0870)`）与 RED `REDWideGamutRGB`（`B=(0.095612, -0.084589)`）的蓝原色均位于 CIE 马蹄图外侧的**负 y 虚拟原色区**，其 `M_src_to_709` 的蓝通道 CIE Y 权重为负（`-0.1001` / `-0.1297`）。在 17³ YCbCr 立方体强蓝格点上，`lum` 会算出负值从而被直接清零。
- **已验证修复**：在 `slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 生成算法中改用 **ACES 1.3 参考色域压缩**（以 `achromatic = max(R, G, B)` 替代 CIE Y 计算距离，阈值 `th = 0.92` 双曲平滑压入 Rec.709）+ 胶片高光滚降，且对 `icb == 8 && icr == 8` 中性灰节点做零色偏精确计算。验证 18% 灰准确 `(113,113,113)`，纯蓝与 7 彩条均无死黑与色相偏移。

### 20 画幅切换与几何同步

原版只改 `rate_row`、`active` 和 `coded` 时，读出记录、缩减尺寸和传感器副本可能不同步。还要检查 `REC6`/`REC4`、`og_plan` 尾调用、`og_dims`、`og_sens_copy`、分类器、缓冲预算和文件头。后续遇到的退出菜单卡死另见下方历史回归，实机根因仍待确认。

### 21 QEMU 仿真 N-RAW / OpenGate 与色彩管线

1. **N-RAW 走副 ISP1（`0x15140000`）+ `source2`（`engine1518[2]`）**：
   - H.265 走主 ISP0（`0x15100000`）+ `source0`（`engine1518[0]`），而 N-RAW（含原厂 16:9 与 OpenGate 3:2）会切换到 ISP1 + `source2`；
   - 原 `qemu-z63` 未开启副 ISP1/流模型属性且硬编码了 `width <= 4096 && height <= 2160 && 16:9` 及仅认 `engine1518[0]`，导致一进 N-RAW 即触发 `BLK-FAM unmodeled write addr=0x15432004`。已在 `qemu-z63` 中修复并放行至 `6144×4096` 与 3:2 比例。
2. **`qemu/run_z52.sh` 的 `COLOR_PIPE` 默认值**：旧脚本默认 `COLOR_PIPE="off"` 会直接旁路硬件 Log/View Assist 色彩管线，容易误判为「Log 颜色不生效」；现已改为默认 **`COLOR_PIPE="auto"`**。
3. `scanout-dump` 只保存首次输出。测试按键前后画面要用 `screendump`，按键释放要写空字符串。

### 22 重刷条件

新增跳板、改变跳板类型或修改常驻二进制后会重新计算 `loader_id` 并要求重刷匹配的 `eg2270_loader.bi`。若仅复用现有接口且 ABI 与 `loader_id` 均匹配，可只替换 SD 补丁。（`[历史 v1]` 旧 18 槽版本 `0x1867c68e`、53 槽 `0x66fbc9fa`、63 槽 `0x2bad793d` 均为历史示例；当前 Loader v2 ID 见页首。）

### 23 固件版本页 (`0x2ED`) 的 16 位 UI 标志 `0x403F8D2C` vs 32 位属性 `fw_prop_get (0x403F8D44)`

- **现象**：在固件版本页（`Page 0x2ED`，`.data` 入口指针 `0x0A028F1F50 -> 0x405B07A8`）底部显示自定义状态标识时，误调用 `fw_prop_get(0x111u)`（`0x403F8D44`）判断是否为升级确认界面，导致恒返回非零并直接提前退出、文字不显示。
- **根因**：`0x405B07A8` 调用的是 16 位 UI 标志查询函数 **`0x403F8D2C(0x111)`**（普通版本查看页返回 `0`，SD 卡更新确认页返回非零），而非 32 位属性表函数 `0x403F8D44`。此外 `normal_slots` 最多仅循环 7 项（`0..6`），因此底部第 4 行控件 **`0x0CFE`**（`(143,254)-(183,290)`，与 `[C]` 左对齐）与 **`0x105C`**（`(236,262)-(652,290)`，416 px 宽，位于黄色「完成」按钮正上方）在正常查看页永久空闲，完全不占右上镜头 `[LF]`（`0x1039/0x103A`）及中间配件行空间。

升级确认页必须调用 `fw_fwver_is_update(0x111u)`，原厂更新前应先停用动态补丁。版本页槽号和控件见[菜单专题](Z52_UI_AND_MENU_RE.md)。

### 24 非缓存 `0x08..`/`0x0A194..` DRAM（`AttrIndx=4`）导致实机暴跌至 3 FPS，而 QEMU 无法复现

- **现象**：在 QEMU 中跑得飞快的伪色与拍照 JPEG 烘焙，烧到实机后暴跌到 ~200–400 ms/帧（约 3 FPS），整机明显卡顿。
- **根因**：核对实机页表 `dumps/pt_head.bin`、`dumps/page_tables.bin` 与 `MAIR_EL1 @ 0x401606D0 = 0x00000044ffbb0400` 发现：
  1. `L1[33..35]`（`0x0840..0x08FF`，3 GiB 图像库 DRAM）与 `L1[40]` 下的 `L2[202..511]`（`0x0A1940..0x0A3FFF`，620 MB LiveView 缓冲）均被标为 `AttrIndx=4`（**Normal Non-Cacheable**）；
  2. 旧代码 `if ((addr >> 34) == 3) addr -= 0x400000000ULL;` 把原本可缓存的 `0x0C..`/`0x0E..` 强制减回非缓存的 `0x08..`/`0x0A..`！在实机 Cortex-A53 上每读/写 1 个像素字节都直接打穿到外部 LPDDR 产生 ~200× 延迟，而 **QEMU TCG 完全不仿真缓存延迟**，因此仿真阶段毫无察觉。
- **已验证修复**：建立 Layer-1 `firmware/z52_c120/z52_mmu_addrs.h` 与 Layer-2 纯头文件 `runtime/z52_mem.h`：
  1. 凡 CPU 读写 DMA 图像缓冲，一律经 `z52_mem_to_cacheable(addr, len)` 转换为 **WB 可缓存别名**（`0x0840..0x08FF → 0x0C40..0x0CFF` `L1[49..51]`；`0x0A00..0x0A3F → 0x0E00..0x0E3F` `L1[56]`），并严格拒绝所有未映射空洞（`L1[32]`、`L1[36..39]`、`L1[41..47]`、`L1[48]`、`L1[52..55]`、`L1[57..63]`）；
  2. 读前执行 `z52_mem_dcache_inv()`（边缘 `dc civac` + 内部 `dc ivac` + `dsb sy`），写后执行 `z52_mem_dcache_clean()`（`dc cvac` + `dsb sy`），将实机伪色降至 ~1.0–1.5 ms/帧（60 FPS 满帧）。

### 25 LiveView DISP 格式表（`0x416808E0`）、裁剪框越界、1 槽去重闪烁与 16×16 量化毁色

- **现象**：实机开启 LiveView 帧钩子后出现三类故障：(a) 特定视频/HDR 模式下花屏绿条；(b) 裁剪偏移非零时画面底部异常或写越界；(c) EVF/LCD 切换或静态画面下伪色剧烈红↔灰、绿↔粉闪烁；(d) N-Log 画面经旧版 CPU `16×16×32` 3D LUT 出现严重色块与偏色。
- **根因**：
  1. **非 8-bit 格式误入**：反汇编 `0x402D9094` 格式映射表 `0x416808E0` 证实：`fmt=3 -> 3`（8-bit NV16）、`fmt=4 -> 4`（8-bit NV12），而 **`fmt=5 -> 7` 是 10-bit NV12**，`fmt=7..13` 为其他打包/非 8-bit 格式；旧代码把 `fmt=5` 与 `7..13` 全部当 8-bit 改写，直接破坏像素；
  2. **裁剪框高度越界**：`0x402D91C4..9260` 与 `0x402B9148` 表明可见区域为 `0x0A02F8E144..E14A` 定义的 `[crop_x0, crop_x1) × [crop_y0, crop_y1)`（`crop_w = x1 - x0`, `crop_h = y1 - y0`），旧代码从 `crop_y0` 起循环整帧 `buf_h` 行，必然越界 `crop_y0` 行；
  3. **1 槽去重环失效**：RSZ 使用 3–4 缓冲循环提交且 EVF+LCD 会重提交旧缓冲，1 槽 `guard_y_va` 漏检重提交，导致伪色二次作用在已着色像素上（红 `Y=86` 再映射变灰、绿 `Y=141` 再映射变粉）；
  4. **16×16 最近邻色度毁坏 Log**：N-Log 的 `Cb/Cr` 集中在 `110..145` 窄区间，16 档步长 `16` 直接将全画面色度量化进 2–3 个离散色块。
- **已验证修复**：
  1. `runtime/z52_lv_pipe.c` 严格仅放行 **`fmt == 3`（8-bit NV16）与 `fmt == 4`（8-bit NV12）**，安全跳过 `fmt == 5` 及其他格式；
  2. 严格按 `crop_x0/y0/x1/y1` 边界处理有效矩形并校验不超 `ystride`/`uvstride`/`buf_w`/`buf_h`；
  3. 升级为 **8 槽去重环（8×48 B，按 `(y_pa, uv_pa)` 原地更新）+ 8 点 FNV-1a Y/UV 指纹**，并联动 `false_color.c` 切换模式时递增 `lv->lut_gen`；
  4. 彻底移除 CPU `16×16×32` 3D LUT，Video/Photo LUT 的取景处理均交给硬件。

### 26–27 跨机型移植与色彩管线

- **26**：对照[Z5 II 与 Z6 III 移植边界](Z52_IMX410_SENSOR_MODES.md#z5-ii-与-z6-iii-移植边界)，重点核对分类器、尺寸分支、尾跳、6K 回退和环形池预算。
- **27**：对照[色彩管线](Z52_ISP_DISP_COLOR_RE.md)，检查 `MIPU_LV` 与 Still 调用点隔离、DISP 的 12-bit Q10 溢出和 EVF 独立校准。

---

## 历史里程碑与 v1 归档回归

以下记录全部为 **Loader v2 升级前（ABI v1）及离线研究阶段的历史归档数据**，保留原构建 ID、SHA-256、CRC32、实测数据与负面样本供溯源对照。**所有 v1 Loader ID（`0x66fbc9fa`、`0xafcb152b`、`0x2bad793d`、`0x019df2e6`）均已归档，不可用于现行 Loader v2（`0x325d8374`）。**

### [离线研究归档] B0 + R1–R5 + D0 离线研究与评审复核（2026-12-18）

基线：Git `HEAD = 1a60de7`（父提交 `558d22e`），原厂 `unpacked_z52/eg2270_0120i0.bi` 只读未改（整文件 SHA-256 `b00b635f2d62d025545aec7dcaa2e9ef3a2ba866a6b937188ce67c8a535027d8`）。综合结论见 [D0.md](research/raw_precapture/D0.md)，分报告见 [R1](research/raw_precapture/R1.md)–[R5](research/raw_precapture/R5.md)。

- **宿主（静态 + Unicorn 2.1.4 切片 + 宿主模型）—— 全部通过**：
  - **B0**：`verify_raw_precapture.py --emulate` 通过（常规/TDEC/共用 `76/48/45`、Loader v1 63 物理点 / 31 候选逻辑槽 / 97 去重组合 / `full` `109 → 46`）；`selftest.py` 77/77 通过。当时本地遗留的 `build/loader/loader_manifest.json` 为 54 槽旧文件 `0x019df2e6`（`slot 5 = nraw_rate_3`），`build/nraw-safe/loader/loader_manifest.json` 为 63 槽 `0x2bad793d`（`slot 5 = lv_window_0`）。
  - **R1**：`r1_verify.py --emulate`（12 属性、34 分支、8/8 切片）通过，纠偏 `A+0x4C`（`prop[0x2026]=3..6`）为 HSFC+ 速度 `C30/C120/C60/C15`，证实 `0x06000502/03/04` 不被覆写、画质叶页为 `0x02D`（Flag `0x1B` 锁定）。
  - **R2**：`r2_he_length_verify.py --emulate`（35 分支、21 指令、7 切片、23/23 正反例）通过，证实无逐帧 DMA 字节数写回、`121,344 B = 30×4040 + 144`。
  - **R3**：`r3_verify_lifecycle.py --emulate`（68 断言 + 6 切片）与 `r3_interleaving_model.py`（9/9 并发场景）通过，证实 G1 = 双 SD、G2 = `"P:"` 联机/PTP、`E` 无原厂 refcount、`J+0x6560` 为 40 B 指针。
  - **R4**：`r4_nef_desc.py --emulate`（45 BL、4 切片）通过，证实保持 `M+0x294==3` 杜绝二次 TENC、HSFC+ Normal 下 `PID 0x3E = 8,601,088 B (2u)`，补齐 `M+0x2AC=2` 与 CropArea 后与正常基线逐标签一致。
  - **R5**：`r5_pool_audit.py`、`r5_backpressure_sim.py`（18 场景零泄露）、`r5_hook_abi_audit.py` 全通过，证实 `PID 0x35` 固定 8×512 KiB、State RAM 余 `6,208 B`、`RuntimeDataPatcher` 直改 `0x0A02BE8518` 有 4 项硬缺陷。

### [离线研究归档] RAW 预拍只读复核

2026-12-17 初轮只读复核（`python3 -B tools/research/verify_raw_precapture.py [--emulate]`，Unicorn 2.1.4）：宿主静态复核通过（常规/TDEC/共用 `76/48/45`、63 处原分支、97 组合、9 共享组 + 22 独立槽 = 31 逻辑槽，`full` `109 → 46`）；Unicorn 切片证实 FX TENC 配置 `9,186,816 B`、SDR 模式 0/1/3 产生 `[0,2]/[2]/[0]`、类别 3 模式 0 下 RAW 描述符头仍为零、`+0x131` 跳过准备、析构单次释放。当时 `selftest.py` 77 项通过，QEMU 与实机未运行。

### [历史 v1 归档] 实机 LUT 锁修复与 Multi-Log `M1` ΔE00 校准（`log-cal-fix`）

基于 `[历史 v1]` 常驻 Loader（`loader_id = 0x2bad793d`，ABI v1，63/64 槽）：
- **LUT 临时锁修复**：将 `Z52_LUT_SCRATCH_LOCK_VA` 从未初始化的 `0x0A165DFFFC` 迁至 `z52_core_ram_t.lut_scratch_lock`（`0x0A165F0098`），解决实机 Loader 模式下冷启动/唤醒后 LUT 槽全显示 `Empty`（`Z52_LUT_ERR_BUSY`）问题。
- **Multi-Log 实机 `M1` 校准**：以实机直出原厂 N-Log H.265（`DSC_5396.MOV`）为基准，对比同参数直出 S-Log3（`DSC_5395.MOV`）与 Log3G10（`DSC_5394.MOV`）（6250K / ISO 800 / f/4 / 1/50，40 色色卡，见[校准流程](Z52_ISP_DISP_COLOR_RE.md#新增曲线实机-δe00-校准流程可复用于后续-log-曲线)）：
  - S-Log3：40 色均值 ΔE00 `3.42 → 1.66`，4 档肤色 `1.35 → 1.03`，8 阶中性灰 `1.16 → 0.63`，最大偏差 `12.47 → 4.24`；
  - Log3G10：40 色均值 ΔE00 `3.34 → 1.53`，4 档肤色 `1.79 → 1.15`，8 阶中性灰 `0.94 → 0.61`，最大偏差 `13.44 → 4.35`。
- **`.ZLUT v3` 电脑端预拟合**：`tools/cube2zlut.py` 新增 `--v3` / `--input-log`，将 448 B LCD+EVF 硬件 `z52_va_bundle_t` 打包进 `.ZLUT v3`（`15,251 B <= 16,380 B`），`runtime/z52_lut_io.c` 校验后零延迟直写 `+0x3C00` 并兼容 v1/v2。
- **归档产物**：`build/zlut-v3/sd_card/Z52/WL.PATCH`（`247,056 B`，CRC32 `0x36986db3`，`selftest.py` 77/77）。新包实机 LUT 读取与复拍 ΔE00 仍待实机确认。

### [历史 v1 归档] 架构审计、持久化修复与保存收紧回归（`architecture-cleanup`）

基于 `[历史 v1]` `build/nraw-safe/` Loader（SHA-256 `cfdb40c3ec234c05d063afb4e7d690a13edf7daeea14664616ebfb8332dcfcc6`，`loader_id = 0x2bad793d`，ABI v1，63/64 槽）：
- 完成全模块隔离审计、Word 2 首次初始化旧版照片 LUT 迁移保护、N-RAW 兼容保存零拷贝快路径与 DISARM 范围收紧。
- 宿主 `selftest.py` 73 项（新增 `tests/test_architecture_audit.py` 8 项）；`WL.PATCH` `246,896 B`（CRC32 `0xd5568e34`，6 ticks，109 hooks，6 menus，28 runtime `.data` patches）；静态 `full` 代码洞 `258,306 B`（RAM `39,056 B`）。
- 无头 QEMU 验证 `NO_FILE`/`SKIPPED`/`BAD_ID`/`BAD_CRC` → `OK`、默认 4K 16:9 `nraw_shadow_saves=0`、4 档画幅切换、视频菜单退出恢复 `1024×682`，以及写入旧版照片 LUT + 双字 SNOR 关机冷重启恢复（`w1=0xc0a12001`, `w2=0x14a01201`, `photo_lut.mode=2`, `log_lut.mode=1`）。

### [历史 v1 归档] N-RAW 视频冷启动、兼容保存与取景回归（`nraw-safe` / `nraw-boot` / `nraw-replan`）

1. **`nraw-safe`（ABI v1，`loader_id = 0x2bad793d`，63/64 槽，确立常驻边界基线）**：
   - 槽 19 恢复原厂选择器，槽 62 为通用保存入口；禁止在常驻 Loader 内放入 6K 特判。`WL.PATCH` `246,992 B`（CRC32 `0x2079492c`，109 订阅，N-RAW 55 处/97 订阅），宿主 65 项通过。
   - 无头 QEMU 菜单选 6K 3:2 25p，关机后两份模拟 SNOR 块 25 为尺寸码 4、帧率码 7（Word 1 `0x4dac0001`、Word 2 `0x0cb70001`）；视频拨杆冷启动（GDB 0x40FEA8F4 传入保存字段绕过 U3 默认覆盖）无补丁首计划 FX 4K 25p 正常取景，带补丁自动恢复 6K 3:2 25p（`restore_requests=1`, `lv_applies=1`, `plan_fallbacks=0`）。
2. **`nraw-boot`（已废止：曾含槽 19 常驻 6K 兼容，ABI v1，`loader_id = 0xafcb152b`，62/64 槽）**：
   - 槽 59–60 处理预览变化掩码，槽 61 处理代理 SPS；`WL.PATCH` `245,216 B`（CRC32 `0x6566c94a`，108 订阅）。
   - **实机旧版样片**：`DSC_5323.NEV` 45 帧编码尺寸 `6060×4040`、IFD 有效区 `6048×4032`；配套 MP4 副本替换 avcC 中 24 B SPS 后，FFmpeg 测得 `SAR 27:32`、`DAR 3:2`、`29.97 fps`，45 帧解码校验与原片一致。
3. **`nraw-replan`（返回取景重建回归）**：
   - 参考 [RdWing 取景重建](https://github.com/RdWing/z63patch/blob/bf6874f/native/arm_time/groups/open_gate.c#L465-L602)，保留第一次比较 `0x40F4EF38`，槽 54（`0x40F4F034 → 0x40F55CB0`）为同尺寸换画幅补发重建，槽 55（`0x40F4F3A0 → 0x40F5631C`）应用计划前切换几何。6K 30p 测到 `ctx +0x0C=1, +0x368=0`。
   - QEMU QSD1 注入 `WL.PATCH` 从原厂菜单依次切换 30p 模式（不用 force）均恢复取景，实测状态 `+0x8D0` 与传感器副本：

| 菜单选择 | 计划 | 输入 | 输出行数 |
| --- | ---: | --- | ---: |
| 6K 16:9 | 9 | `6064×3432` | 3432 |
| 6K 3:2 | 9 | `6064×4040` | 4040 |
| 4K 3:2 | 11 | `6060×4038` | 2692 |
| 4K 16:9 | 11 | `6060×3432` | 2288 |

4. **早期功能回归对照（历史版 Loader 53 槽 `0x66fbc9fa`：OK、6 ticks、99 hooks）**：
   - **Photo LUT**：QEMU `QSD2` 导入 8/8 `.ZLUT v2`，`MIPU_LV`（`0x0A165FD000`）Stage 1/2 回调命中且 `lv->photo_lut_va = 0`，视频模式自动隔离，JPEG 编码前挂钩接线与宿主 C 行为测试通过；
   - **Video Log LUT**：QEMU `QSD2` 导入 7/7 视频 `.ZLUT v2`，Mode-0 SDR 与 Mode-1 N-Log Slot 1 Rec.709（`g14=1`）及自定义拟合全部经 `z52_disp_va`（`0x0A165FE000`）通过，`cpu_lv_frames = 0`，OFF 无损恢复；
   - **False Color**：QEMU 实测 ARRI / SmallHD 命中 `0x0E..` WB 可缓存地址（零 NC 访问），截图清晰呈现 IRE 色带且 `osd.draw_count = 0`。
