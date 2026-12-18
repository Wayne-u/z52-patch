# 模块、挂点与状态分配

本页描述稳定结构。具体槽数、RAM 占用和 `loader_id` 以同版 manifest 为准，汇总在[功能清单](FEATURE_STATUS.md#五全仓库资源预算总览)。

## 三层代码怎样配合

先区分两个时间点。构建时，Python 确定哪些原厂位置可以修改、要链接哪些回调、每个功能使用哪块 RAM。运行时，相机执行已链接的 C 代码，原厂事件和定时调用触发这些回调。相机无需解析 Python 文件或 JSON 清单。

```text
第三层  features/<领域>/<模块>/
        feature.py 声明要接入的位置         功能 C 文件决定何时启用、如何处理
                   ↓                                     ↓
第二层  z52patch/ 生成表、跳板、镜像          runtime/ 提供菜单、存储和硬件驱动
                   ↓                                     ↓
第一层  firmware/z52_c120/                   同一目标固件的 C 接口与地址
        symbols.py、loader_slots.py、menu_catalog.py   fw_api.h、z52_*_addrs.h
```

箭头表示代码依赖。第三层可以引用第一层符号和第二层接口。两个功能共享显示管线时，把仲裁放进公共驱动，让功能分别提交自己的状态。比如 `log` 更新基线、`log_lut` 提交监看覆盖，两者都调用 `z52_disp_va`，无需互相包含源文件。

### 面对一个改动，先找哪个文件

| 要查的问题 | 从哪里开始 | 继续跟踪 |
| --- | --- | --- |
| 原厂调用点跳向哪里 | [symbols.py](../firmware/z52_c120/symbols.py) 的 FW_HOOKS 和 FW_FUNCS | [fw_api.h](../firmware/z52_c120/fw_api.h) 的 C 接口，原厂 MAIN 的分支指令 |
| 某个选项为何出现在这里 | [menu_catalog.py](../firmware/z52_c120/menu_catalog.py) 的原厂页配置 | 功能的 menu_items() → [menu_gen.py](../z52patch/menu_gen.py) → [z52_menu_kit.c](../runtime/z52_menu_kit.c) |
| 功能为何未进入产物 | [注册表](../features/__init__.py) 中的 ALL_FEATURES、PRESETS、requires | [patch.py](../patch.py) 中的构建分支与输出目录 gen/ |
| 地址或补丁冲突 | [image.py](../z52patch/image.py) 的地址转换与原值检查 | [builder.py](../z52patch/builder.py) 的代码洞、RAM 分配和 manifest |
| 回调没执行 | 功能 hooks() 和 tick_fn | 静态查 [hooks.py](../z52patch/hooks.py)，动态查 [loader_slots.py](../firmware/z52_c120/loader_slots.py)、[wl_patch.py](../z52patch/wl_patch.py) 和 [z52_loader.c](../runtime/z52_loader.c) |
| 状态丢失或唤醒异常 | [z52_gate.c](../runtime/z52_gate.c) 的初始化和重置 | [z52_ram.h](../runtime/z52_ram.h) 与 [z52_persist.h](../runtime/z52_persist.h) |

## 模块入口

`features/__init__.py` 管理预设和链接顺序。各模块的 `feature.py` 声明依赖、挂点和状态大小。静态构建将所选功能链接进 MAIN。动态构建由常驻 Loader 提供基础服务，实际进入补丁的模块以构建日志为准。

| 模块 | 路径（相对 features） | `ram_bytes` | 机制或菜单入口 |
| --- | --- | ---: | --- |
| `gate` | `core/gate` | `1,280` | 开机门控、状态、持久化、版本页、LV 帧去重环 |
| `log` | `video/log` | `3,584` | 视频 `0x105 → 0x114`，Multi-Log 曲线与 DISP Mode-1 基线 |
| `false_color` | `display/false_color` | `64` | 视频 `0x105` 首屏，LiveView WB+NEON 伪色 |
| `log_lut` | `video/log_lut` | `512` | 视频 `0x105 → 0x114`，DISP View Assist（Mode-1 / Mode-0） |
| `ui_zh` | `core/ui_zh` | `0` | 简体中文界面和字库修正（仅静态构建） |
| `shutter_sound` | `audio/shutter_sound` | `8,192` | 照相机声音 `0x2D5 → 0x2D7`，48 kHz WB PCM 重定向 |
| `photo_lut` | `photo/photo_lut` | `512` | 照片 `0x01A → 0x0BC`，`MIPU_LV` 预览与 JPEG 四面体烘焙 |
| `nraw_opengate` | `video/nraw_opengate` | `32,592` | 原生文件类型 `0x111`、画面尺寸 `0x113`、兼容保存与代理 SAR |
| `raw_precapture` | `photo/raw_precapture` | `5,888` | 无新增菜单和 SNOR 位，联动原生画质 `0x06000502`、`C15`/`C30` 与 `d3` |

### 模块目录里的文件怎么读

- **门控与语言**。[gate/feature.py](../features/core/gate/feature.py) 安装静态启动、周期和版本页入口，并声明取景挂点。[ui_zh/feature.py](../features/core/ui_zh/feature.py) 在构建时改写默认语言槽的偏移表、文本、辅助表及字体描述符，没有单独的周期回调。
- **视频曲线与监看**。[log/tables.py](../features/video/log/tables.py) 生成数据，[log.c](../features/video/log/log.c) 处理曲线切换和元数据。[z52_log_lut.c](../features/video/log_lut/z52_log_lut.c) 负责选择内置 Rec.709 或外部 LUT，调用 DISP。区分录制结果和屏幕效果时分别跟这两条路径。
- **N-RAW**。[feature.py](../features/video/nraw_opengate/feature.py) 生成原生菜单行和挂点声明，[nraw_opengate.h](../features/video/nraw_opengate/nraw_opengate.h) 定义状态，[nraw_opengate.c](../features/video/nraw_opengate/nraw_opengate.c) 处理选择、比较、应用计划和编码。见[分阶段排查](reference/SENSOR_VIDEO.md)。
- **照片与预拍**。[photo_lut.c](../features/photo/photo_lut/photo_lut.c) 管理槽位、预览和 JPEG 编码前回调，内置回退表在同目录 `photo_lut_tables.h`；预览异常从 `MIPU_LV` 查起，成片异常查 JPEG 输入缓冲。[raw_precapture/feature.py](../features/photo/raw_precapture/feature.py) 与 [raw_precapture.c](../features/photo/raw_precapture/raw_precapture.c) 经第二层 [z52_still.c](../runtime/z52_still.c) 订阅静照逻辑槽 `30..36`，零重压缩复用前端 HE 条带，保持后端 `M+0x294==3`。见[静照管线与 RAW 预拍](reference/STILL_CAPTURE.md)。
- **伪色**。[false_color.c](../features/display/false_color/false_color.c) 选择 ARRI 或 SmallHD 表。[z52_lv_pipe.c](../runtime/z52_lv_pipe.c) 在取景提交时处理像素。[z52_osd.c](../runtime/z52_osd.c) 另提供表面获取、画框和文字绘制接口。
- **快门音**。[shutter_sound.c](../features/audio/shutter_sound/shutter_sound.c) 管理原厂音频槽和预设切换，数据位于 `shutter_pcm.h`。音频管理器可能在开机后重建槽表，所以 tick 还会定期检查重定向是否仍有效。

## 从构建命令到相机启动

### 静态构建

1. `patch.py` 读取预设或功能列表。`resolve_features()` 展开依赖，检查循环与冲突，再按依赖和规范顺序排列。
2. `PatchBuilder.build_features()` 为声明了 `ram_bytes` 的模块分配地址，生成头文件、菜单表、周期分发函数和挂点跳板。`BuildContext` 让生成器共用符号、RAM 和文本槽。
3. [linker.py](../z52patch/linker.py) 处理 AArch64 目标文件和重定位。构建器将代码放入代码洞，调整冷启动拷贝范围，并在核对原始指令或表值后写入工作镜像。
4. 正式构建由 `build_and_verify()` 输出镜像与重打包结果。包结构与校验范围见[底层参考](reference/FIRMWARE_FORMAT.md)。启动后生成的 `z52_modules_tick()` 直接调用所选模块的周期函数。

### 动态构建（Loader v2）

1. `cmd_build_loader()` 读取第一层规范槽表 [loader_slots.py](../firmware/z52_c120/loader_slots.py)，经 [wl_patch.py](../z52patch/wl_patch.py) 逐点校验原厂指令并生成 `gen/z52_loader_slots_gen.h` 与 `gen/z52_loader_tramps_gen.c`，随后将门控、文件访问、持久化、版本页和通用跳板编入常驻镜像。回填非零 `loader_id` 后写出结构化 v2 `loader_manifest.json`（含 `schema_version=2`、`abi_version=2`、`pre_backfill_sha256`、逻辑槽与物理点映射、`slot_valid_mask`、`before_only_mask` 及导出符号表）。
2. `cmd_build_patch()` **在构建前**强制执行 H1 `verify_loader_manifest()`（严格拒收缺失清单、ABI≠2、`schema_version≠2`、零 ID、槽表或符号漂移），先在临时目录完成编译、链接与 `verify_wl_patch_against_manifest()` 校验，再原子发布 `Z52/WL.PATCH`。从解析后的功能中选出有 C 源码的非 gate 模块；分配 RAM 时仍遍历完整功能列表以保留 gate 取景缓存；`ui_zh` 只有构建期只读表编辑，无法经 SD 补丁安装。
3. `RuntimeDataPatcher` 记录经校验的原厂可写数据修改。所需菜单框架、静照接口和硬件驱动随补丁链接。`z52_wl_entry.c` 中的 `wl_patch_init()` 检查 `abi_version == 2`、`struct_size == 144` 与 `loader_id`，再注册周期函数与逻辑槽回调。任一注册失败时原子回滚并清 `loaded = 0`。全部注册成功后，在菜单指针和回调公开之前执行可选的 `patch_init_fn`，仅初始化模块私有 RAM，最后应用数据表修改。菜单文字由 UI 入口准备。
4. 启动后 `z52_loader_tick()` 等待存储挂载并探测补丁（含 FAT32 8.3 短名回退 `WL~1.PAT` / `WL.PAT` 与 `WL~1.SKI` / `WL.SKI`）。Loader 核验跳过标记、文件头、`abi_version == 2`、非零 `loader_id` 精确匹配与 IEEE CRC32，加载成功后分发已注册的周期函数；v1 补丁或任意校验失败均完全透传原厂行为。

这里有两类容易混淆的写操作。`WL.PATCH` 自身必须保持 Pure-RO（`data=0 B, bss=0 B`）。菜单注册可以在初始化时更新原厂 RAM 中的表指针，构建日志中的 runtime .data patches 统计后者。

### 构建产物怎样反查源码

下列文件在各自输出目录的 `gen/` 中按需生成。排查时可读，永久修改应落到对应生成器或功能声明。

| 文件 | 看什么 |
| --- | --- |
| `z52_ram_slots.h` | 每个功能的实际 VA 和大小。与同版 manifest 的 `ram_slots` 对照 |
| `z52_dispatch.c` | 静态构建的周期调用顺序，或常驻 Loader 的周期桥接 |
| `z52_hooks.c` | 静态挂点跳板、原目标及 `before`/`after` 回调（含 `b_cond_skip`） |
| `z52_loader_slots_gen.h` | Loader v2 生成的稀疏槽 ID 宏、`slot_valid_mask` 与 `before_only_mask` |
| `z52_loader_tramps_gen.c` | Loader v2 生成的通用跳板定义与 ROM 物理调用点绑定 |
| `z52_wl_entry.c` | 动态补丁实际注册的逻辑槽、阶段、函数和原厂表写入 |
| `z52_menu_gen.h` | 父页行、叶页事件和文本槽分配 |
| `z52_nraw_vft_fsfr_gen.h` | N-RAW 文件类型及尺寸菜单专用行表 |
| `z52_log_tables.h` | 从 Log 表生成器得到的曲线和矩阵 |

## 运行时如何接管原厂事件

### 启动、唤醒与周期调度

```text
冷启动或唤醒 → z52_gate_early_reset_trampoline → 原厂 early_boot_remap
早期启动回调或周期回调 → z52_gate_poll → z52_modules_tick
                                         ├─ 静态 → 各功能 tick
                                         └─ 动态 → z52_loader_tick → 已注册的 tick
```

唤醒时可能保留旧 RAM，但代码映射和原厂数据已经重置。早期入口先清空 64 KiB 状态区，避免把睡眠前的回调地址当成仍可调用的函数。需要跨重启保留的设置由持久化接口恢复。

`z52_gate_poll()` 处理 ARM/DISARM 命令后继续分发 tick。`z52_feature_enabled()` 还会检查初始化标记、ARMED 状态和功能掩码。因此看到周期计数增加时，还要核对具体功能是否启用。

### 挂点与加载

第一层 [loader_slots.py](../firmware/z52_c120/loader_slots.py)（`LOADER_SLOT_DEFS`）是唯一的槽表。它把原厂物理调用点收敛为最多 64 个**稀疏逻辑槽**，ID 允许空洞。原厂地址与原指令校验坐标留在 `symbols.py`（`FW_HOOKS` / `FW_FUNCS`），第二层 [wl_patch.py](../z52patch/wl_patch.py) 解析、校验并生成 `gen/z52_loader_slots_gen.h` 与 `gen/z52_loader_tramps_gen.c`。缺生成头时编译直接报错。

```mermaid
flowchart LR
    subgraph ROM["原厂 .text 物理调用点"]
        C1["0x41131808 BL fw_og_classify"]
        C2["... (共 17 处 BL)"]
        S1["0x4108ADC0 BL fw_memcpy"]
    end
    subgraph Loader["常驻 Loader 逻辑槽"]
        T1["Slot 28 (shared): z52_tramp_og_cls"]
        T2["Slot 25 (single): z52_tramp_og_sens_copy"]
    end
    subgraph Patch["SD:/Z52/WL.PATCH"]
        R1["register_hook(28, ...)"]
        R2["register_hook(25, ...)"]
    end
    C1 --> T1
    C2 --> T1
    S1 --> T2
    R1 -.-> T1
    R2 -.-> T2
```

**shared 与 single**

- `shared`：按函数语义拦截，同组所有调用点跑同一回调、不区分来源，同组 `before`/`after` 订阅序列必须完全一致。只允许 `tramp_kind == "call"`，同组可混合 `bl` 与 `b_call`。
- `single`：通用底层函数（如 `og_sens_copy` 调用的 `fw_memcpy`，不能按 callee 合并）；将来可能要按通道区分的调用点（`jpeg_kick_0/1`、`lv_window_0..3`）；以及所有块内跳转（`b_tail_regs`、`b_cond_skip`，各分支的存活寄存器不同）。

**槽号规则**

- 独立槽沿用旧号，共享槽取组内最小 ID，新槽优先填空洞。
- 槽 19 仍为 `0x4103BB48 → 0x4103E540` 原厂选择器，槽 62 仍为 `0x40FE6AB8 → 0x40D6F958` 通用设置保存。常驻 Loader 不含业务策略。
- 区分上限 64、活跃数和最大 ID。`z52_loader_api_t`（`struct_size = 144 B`）通过只读位图 `slot_valid_mask` 与 `before_only_mask` 校验注册，先判 `< 64` 再查位。
- 每槽每阶段最多 3 个订阅，Loader 最多 16 个周期函数。新增逻辑槽或修改跳板会改变 `loader_id`，需要重刷匹配的 `eg2270_loader.bi`。

| 挂点类型 | 跳板类别 | 原厂位置 | 回调阶段与能力 |
| --- | --- | --- | --- |
| `bl` | `call` | 普通 `BL` 调用 | `before` 查看或修改入参，`after` 查看返回结果（出参指针需在 `before` 捕获） |
| `b_call` | `call` | 作为尾调用的 `B` | 与 `bl` 共用 `Z52_DEFINE_TRAMPOLINE`，由跳板调用原目标并处理返回值 |
| `b_tail_regs` | `tail_regs` | 同函数内部跳向后续基本块的 `B` | **仅 `before`**：400 B 栈帧保存 `x29/x30`、`x0–x28` 与 `q0–q8`，修改存活寄存器后跳回原目标 |
| `b_cond_skip` | `cond_skip` | 非 PC 相对原厂指令（如 `ldr`） | **仅 `before`**：未加载或无订阅时走零寄存器污染快路径直执行原指令并落入 `fallthrough`；有订阅时保存 `x0–x28`/`q0–q8`/NZCV（`regs[29]`），回调置 `regs[30] != 0` 则跳过原指令直跳 `skip_va` |

**为什么需要 `b_cond_skip`**　RAW 预拍要阻止 TDEC 之后的提前释放：

```asm
40E765D4  ldr  x8, [x19, #0x6560]
40E765D8  cbnz x8, 0x40E765E8
40E765DC  ldr  x0, [x23, #0x6C0]   ; P1 b_cond_skip 挂点（非 PC 相对）
40E765E0  bl   0x41026488          ; fallthrough
40E765E4  str  xzr, [x23, #0x6C0]
```

普通 call 跳板必定调用原目标，且看不到 `x19`/`x23`。`0x41026488` 收到空指针会在 `0x4101F670` 异常，`J+0x6560` 是描述符指针而不是开关，直接改 TDEC 表 `0x0A02BE8518` 也不可行。因此增加了不含策略的 `b_cond_skip` 原语，覆盖 P1（`0x40E765DC`）与 P5（`0x40E719F0`，绕开 PC 相对的 `cbz`），常驻层不解析任何相机对象。

**构建与加载检查**

1. 逐点核对原厂指令、kind、目标或 skip VA 与 `FW_FUNCS`。按优先级和声明顺序比较共享组的完整订阅序列，不一致直接报错。
2. [patch.py](../patch.py) 构建 `WL.PATCH` 前执行 `verify_loader_manifest()`，拒绝缺清单、零 ID、错误目标或 ABI、槽定义错配和符号漂移。在临时目录构建并校验后再原子发布。
3. 运行时要求非零 `loader_id` 完全相等。初始化失败时原子回滚已注册回调并清 `loaded=0`。无卡、缺文件、`WL.SKIP`（含 8.3 `WL~1.SKI`）、坏头、错 ABI/ID/CRC 全部透传原厂。

**双视图 W^X 内存布局**　动态补丁执行视图为 `0x40900000..0x40B7FFFF`，可写别名为 `0x0A16300000..0x0A1657FFFF`，映射到同一组物理页。常驻代码位于 `0x408D4000..0x408FFFFF`。补丁文件上限 `0x280000` B（含 64 B `WL52` 头）。常驻状态页位于 `+0xF000`，结构见 `runtime/z52_loader.h`。

### 从伪色菜单到第一帧

1. `FalseColorFeature` 的菜单描述将当前值读取和选中动作交给功能回调。菜单框架负责导航和文字绑定。
2. `z52_false_color_menu_pick()` 写入所选模式，开启时通过门控启用功能，保存 SNOR 字段，并触发一次 `z52_false_color_tick()`。
3. 周期函数把选中的查找表地址发布到 `lv->fc_lut_va`，切换表时更新 `lut_gen`。关闭时清除地址。这里传递的是表地址和版本。
4. 原厂提交取景帧时，`z52_lv_pipe_task_submit_before()` 进入帧处理路径。驱动检查格式、裁剪和重复帧后才处理像素。画面无变化时依次检查菜单选值、门控、表地址与帧计数，见[调试命令](TESTING.md#cli-控制)。

## 状态 RAM

基址 `0x0A165F0000`。以 `runtime/z52_ram.h` 为准，模块偏移随预设变化，调试工具应读取匹配的 manifest。

| 偏移（含末字节） | 所有者 |
| --- | --- |
| 0000–00FF | 核心服务：gate `+00`、persist `+40`、menu `+60`、menu_font_rec `+88`、`lut_scratch_lock` `+98`、osd `+A0`、lv `+C0`（十六进制） |
| 0100–CFFF | RamAllocator，按模块分配 |
| D000–DFFF | ISP MIPU 驱动 |
| E000–EFFF | DISP View Assist 驱动 |
| F000–FFFF | 常驻 Loader |

核心区的 gate 保存开关状态，功能区中同名的 gate 分配项存放取景缓存。定位功能地址时，用 `ram_slots[name].offset` 加基址，或直接读 `va_hex`。切换预设后应重新取值。

### 状态区周围的内存

| 地址范围（含末字节） | 用途 |
| --- | --- |
| 0x0A16580000–0x0A1659FFFF | 保留的补丁数据空间，当前纯只读构建不分配可写段 |
| 0x0A165A0000–0x0A165DFFFF | 共享 LUT 池 |
| 0x0A165E0000–0x0A165EFFFF | QEMU 文件邮箱，QSD1 从区首开始，QSD2 目录在 +0xF000 |
| 0x0A165F0000–0x0A165FFFFF | 上述状态 RAM |

LUT 池 `0x0A165A0000..0x0A165DFFFF`，每槽 16 KiB。照片槽 1–8 从池首开始，视频槽 2–8 从 `0x0A165C0000` 开始，每个视频槽在 +0x3C00 缓存 448 B 拟合表。照片池止于 0x0A165BFFFF，视频池止于 0x0A165DBFFF。临时缓冲从 0x0A165DC000 开始，原子锁位于核心状态区 `z52_core_ram_t.lut_scratch_lock` (`0x0A165F0098`)，确保 Loader 模式下冷启动与唤醒均自动清零。

## 断电持久化

设置跟随菜单值保存。`z52_persist.c` 与 `z52_persist.h` 负责读写、字段掩码和 CRC，功能只负责解释自己的位。Word 1 对应 `0x0A03EA2374`，Word 2 对应 `0x0A03EA23C8`。菜单重开正常、关机后丢失时，先用 `persist-status` 检查原始字和解码结果，再查模块初始化读取。

`runtime/z52_persist.h` 保留两个 SNOR 字各自的低 8 位，高 24 位存放 13 位载荷、3 位魔数（0xA000 的高三位）和 CRC-8（多项式 0x07）。下表位号相对载荷。新增字段需兼容旧值并保留其他位。

### Word 1：设置项 `0x0F0B`（`FW_PERSIST_WORD_VA = 0x0A03EA2374`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..1` | `Z52_PERSIST_FC_*` | `false_color` | `0=OFF, 1=ARRI IRE, 2=SmallHD` |
| `2..3` | `Z52_PERSIST_SHUTTER_*` | `shutter_sound` | `0=Stock, 1=Leica M, 2=Mech DSLR, 3=Film Click` |
| `4..5` | `Z52_PERSIST_LUT_*` | *（旧版 Photo LUT）* | 仅作一次性只读迁移至 Word 2 |
| `6..7` | `Z52_PERSIST_NRAW_TIER_*` | `nraw_opengate` | `0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0` |
| `8..9` | `Z52_PERSIST_LOG_*` | `log` | `0=N-Log, 1=S-Log3, 2=Log3G10` |
| `10..11` | `Z52_PERSIST_OPENGATE_*` | `nraw_opengate` | `0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG` |
| `12` | *（预留）* | — | 空闲 1 bit |

### Word 2：设置项 `0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..3` | `Z52_PERSIST2_PHOTO_LUT_*` | `photo_lut` | `0=OFF, 1..8=Slot 1..8` |
| `4..7` | `Z52_PERSIST2_LOG_LUT_*` | `log_lut` | `0=OFF, 1=Rec.709, 2..8=Slot 2..8` |
| `8..12` | `Z52_PERSIST2_NRAW_*` | `nraw_opengate` | 写盘副本中 8–9 为画幅，10–11 为 30/25/24p 索引 0/1/2，12 为有效位 |

## 功能之间的联动

- **Multi-Log（`Log settings`，视频菜单 `0x105 → 0x114`）**：按 **N-Log / S-Log3 / Log3G10** 切换 ISP 录影管线（`M1`、`RGB15`、`NLG12`、`M2`、`CPXS`）与 NCTG 元数据写入器（`0x0A02987DB0` / `0x0A02988770`），并通过 `z52_disp_va_set_m1_baseline()` 注册当前 Mode-1 View Assist 基线。在自定义 Video Log LUT 开启时切换 Multi-Log 仅更新 ISP 录影曲线，不会冲掉自定义监看硬件表。
- **8 槽位 Video Log 监看 LUT（`Video Log LUT`，视频菜单 `0x105 → 0x114`）**：
  - **Slot 1（`1: Rec.709`）**：自动联动开启尼康 `g14` View Assist（`FW_PROP_VIEW_ASSIST_G14 = 0x040018C6`），直接复用精确的原厂 N-Log 或 Multi-Log S-Log3/Log3G10 Mode-1 硬件表。
  - **Slots 2..8（`Z52/LUTS/VIDEO/LUT02..08.ZLUT`，旧路径 `LOG_LUT.ZLUT` 回退至 Slot 2）**：支持 **`.ZLUT v3`**（`15,251 B`，电脑端 `cube2zlut.py --v3` 基于原始 `.cube` 做 CIEDE2000 预拟合，嵌入 448 B LCD+EVF 硬件包零延迟直写 `+0x3C00`）并 100% 兼容 `.ZLUT v1/v2`（首次加载由 `z52_disp_va_fit_zlut()` 机内单次拟合，旧版测量耗时约 `0.3 ms`、栈占用 `2.8 KB`、零 `libc`/`libm`），生成 EXPEED 7 **Curve A + 12-bit 有符号 Q10 3×3 矩阵（`[-2048..+2047]`）+ 33 节点 Curve B** 硬件表包（含 Z5 II EVF OLED 独立色域/伽马校准）。视频 Log 模式驱动 **Mode-1**，视频 SDR 模式驱动 **Mode-0**（`MAT_M0`/`CURA_M0`/`CURB_M0`），关闭、开启伪色或切出视频模式时无损恢复基线与自动开启的 `g14`。

- **8 个可自定义槽位（`Photo 3D LUT`，照片菜单 `0x01A → 0x0BC`）**：加载 `Z52/LUTS/PHOTO/LUT01..08.ZLUT`（`.ZLUT v2`，`14,803 B`，含 IEEE CRC32 与自定义 ASCII 名称；Slots 1..3 保留可覆盖的内置回退 `Cine Teal` / `Kodak Warm` / `B&W High`，Slots 4..8 为空透传；SNOR Word 2 `0x0F20` 断电记忆）。

- **RAW 预拍（`raw_precapture`）**：不新增菜单和 SNOR 位，读取原厂普通画质偏好 `0x06000502`，联动释放模式 `C15`/`C30` 与 `d3`。后端保持 `M+0x294 == 3`，4 路预览齐全，与 `photo_lut` 的单次烘焙兼容。见[静照管线与 RAW 预拍](reference/STILL_CAPTURE.md)。

- **电子快门音（设定 → 照相机声音 `0x2D5 → 0x2D7`）**：在状态区专属 64 B 对齐 WB 缓冲（`Z52_RAM_SHUTTER_SOUND_VA + 0xC0`，7,712 B，经 `dc cvac` 刷至 PoC）存放 48 kHz 16-bit 立体声自定义 PCM，将运行期动态快门音槽 `0..7`（`0x0A03A587B0`，含原厂为空的槽）全部重定向至该缓冲，同时不再覆写原厂蜂鸣音槽 `8/9`（`0x0A1C317980` / `0x0A1C319800`）。启用非原厂预设时，在非静音模式下自动打开 `CaptureService.c` 电子快门发声门控 `0x220A`（`0x0A03EB4EF0 = 1`）、将类型 `0x02001BBA`（`0x0A03EA8E90`）设为 `0` 以命中 `sound_id 6`（槽 7），并在快门音量 `0x0A03A586A4` 为 `0`（蜂鸣音关闭）时提供默认音量 `4`；静音模式（`0x06001BB2` = `0x0A03EA8E70`）开启时自动保持 `0x220A = 0`，切回 `Stock` 无损还原。
- **伪色、监看 LUT 与 HUD 徽标**：开启伪色时暂停 Video Log LUT 监看。LiveView `A` 下方徽标按 `(FC)` > `(LUT)` > 原厂 g11 `(ASSIST)` 的优先级显示，`N·LOG` 随 `Log settings` 显示 `S·LOG3` / `LOG3G10`。实现见[菜单专题](reference/UI_MENU.md#liveview-hud-nlog-与-assist-图标及显隐控制c120-实证)。

更多实现细节见[色彩管线](reference/ISP_COLOR.md)和[N-RAW 码率与内存池](reference/SENSOR_VIDEO.md)。
