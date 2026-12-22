# 模块、挂点与状态分配

本页描述稳定结构。具体槽数、RAM 占用和 `loader_id` 以同版 manifest 为准，汇总在[功能清单](FEATURE_STATUS.md#四资源预算)。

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

`features/__init__.py` 管理预设和链接顺序，各模块的 `feature.py` 声明依赖、挂点和状态大小。`ram_bytes`、逻辑槽、SNOR 位与菜单入口见[功能清单资源表](FEATURE_STATUS.md#四资源预算)。

- **门控与语言**。[gate/feature.py](../features/core/gate/feature.py) 安装启动、周期、版本页与取景挂点；[ui_zh/feature.py](../features/core/ui_zh/feature.py) 仅在构建期改写默认语言表与字库（仅静态构建）。
- **视频曲线与监看**。[log/tables.py](../features/video/log/tables.py) + [log.c](../features/video/log/log.c) 管录制曲线和元数据；[z52_log_lut.c](../features/video/log_lut/z52_log_lut.c) 管监看 LUT 与 DISP 覆盖。
- **N-RAW**。[feature.py](../features/video/nraw_opengate/feature.py) 生成菜单行与挂点，[nraw_opengate.c](../features/video/nraw_opengate/nraw_opengate.c) 处理选择、应用计划与兼容保存，见[传感器专题](reference/SENSOR_VIDEO.md)。
- **照片与预拍**。[photo_lut.c](../features/photo/photo_lut/photo_lut.c) 管 16 槽机内导入（`z52_cube_fit.c` + `z52_ui_kit.c`）、`MIPU_LV` 预览与静照 `MIPU 2A` 硬件调色；[raw_precapture.c](../features/photo/raw_precapture/raw_precapture.c) 经 [z52_still.c](../runtime/z52_still.c) 订阅槽 `30..36`，见[静照专题](reference/STILL_CAPTURE.md)。
- **伪色与快门音**。[false_color.c](../features/display/false_color/false_color.c) 选色表交 [z52_lv_pipe.c](../runtime/z52_lv_pipe.c) 处理（叠加层见 [z52_osd.c](../runtime/z52_osd.c)）；[shutter_sound.c](../features/audio/shutter_sound/shutter_sound.c) 与 `shutter_pcm.h` 管理音频槽重定向与周期复查。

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
4. 启动后 `z52_loader_tick()` 等待存储挂载并探测补丁（含 FAT32 8.3 短名回退 `WL~1.PAT` / `WL.PAT` 与 `WL~1.SKI` / `WL.SKI`）。Loader 核验跳过标记、文件头、`abi_version == 2`、非零 `loader_id` 精确匹配与 IEEE CRC32，加载成功后分发已注册的周期函数；任意校验失败均完全透传原厂行为。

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

唤醒时可能保留旧 RAM，但代码映射和原厂数据已经重置。早期入口先清空 64 KiB 主状态区与 128 KiB 扩展功能区，避免把睡眠前的回调地址当成仍可调用的函数。需要跨重启保留的设置由持久化接口恢复。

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

- 槽 ID 保持稳定，不随列表顺序重排；新增槽优先填空洞。
- 槽 19 仍为 `0x4103BB48 → 0x4103E540` 原厂选择器，槽 62 仍为 `0x40FE6AB8 → 0x40D6F958` 通用设置保存。常驻 Loader 不含业务策略。
- 区分上限 64、活跃数和最大 ID。`z52_loader_api_t`（`struct_size = 144 B`）通过只读位图 `slot_valid_mask` 与 `before_only_mask` 校验注册，先判 `< 64` 再查位。
- 每槽每阶段最多 3 个订阅，Loader 最多 16 个周期函数。新增逻辑槽或修改跳板会改变 `loader_id`，需要重刷匹配的 `eg2270_loader.bi`。

| 挂点类型 | 跳板类别 | 原厂位置 | 回调阶段与能力 |
| --- | --- | --- | --- |
| `bl` | `call` | 普通 `BL` 调用 | `before` 查看或修改入参，`after` 查看返回结果（出参指针需在 `before` 捕获） |
| `b_call` | `call` | 作为尾调用的 `B` | 与 `bl` 共用 `Z52_DEFINE_TRAMPOLINE`，由跳板调用原目标并处理返回值 |
| `b_tail_regs` | `tail_regs` | 同函数内部跳向后续基本块的 `B` | **仅 `before`**：400 B 栈帧保存 `x29/x30`、`x0–x28` 与 `q0–q8`，修改存活寄存器后跳回原目标 |
| `b_cond_skip` | `cond_skip` | 非 PC 相对原厂指令（如 `ldr`） | **仅 `before`**：未加载或无订阅时走零寄存器污染快路径直执行原指令并落入 `fallthrough`；有订阅时保存 `x0–x28`/`q0–q8`/NZCV（`regs[29]`），回调置 `regs[30] != 0` 则跳过原指令直跳 `skip_va` |

**为什么需要 `b_cond_skip`**　RAW 预拍需在 P1（`0x40E765DC`）与 P5（`0x40E719F0`）按条件跳过原指令以阻止提前释放，普通 `call` 跳板必定调原目标且看不到 `x19`/`x23`；`b_cond_skip` 保持零策略，细节见[静照专题](reference/STILL_CAPTURE.md)。

**双视图 W^X 内存布局**　动态补丁 RX 视图 `0x40900000..0x40B7FFFF`、RW 别名 `0x0A16300000..0x0A1657FFFF`（上限 `0x280000` B 含 64 B `WL52` 头，格式见 [FIRMWARE_FORMAT](reference/FIRMWARE_FORMAT.md#启动挂点与动态加载)）。常驻代码位于 `0x408D4000..0x408FFFFF`，状态页在 `+0xF000`（见 `runtime/z52_loader.h`）。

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
| 0x0A16580000–0x0A1659FFFF | 128 KiB 扩展功能区 RAM：`0x0A16580000..0x0A1659DFFF`（120 KiB）供 `RamAllocator` 溢出分配；`0x0A1659E000..0x0A1659FFFF`（8 KiB）为 Layer-2 `z52_ui_kit` 共享 UI 会话区（冷启动与暖唤醒均自动清零） |
| 0x0A165A0000–0x0A165DFFFF | 共享 LUT 池 |
| 0x0A165E0000–0x0A165EFFFF | QEMU 文件邮箱，QSD1 从区首开始，QSD2 目录在 +0xF000 |
| 0x0A165F0000–0x0A165FFFFF | 上述状态 RAM |

LUT 池 `0x0A165A0000..0x0A165DFFFF`：照片槽 `01–16` 位于 `0x0A165A0000..0x0A165AFFFF`（每槽 4 KiB，共 64 KiB，存 `.ZPL` 4 档 2A 包）；`0x0A165B0000..0x0A165B0FFF`（4 KiB）暂存待写照片包；`0x0A165B1000..0x0A165BFFFF`（60 KiB）为照片拟合工作区。视频 17³ 3D LUT 当前槽位于 `0x0A165C2000..0x0A165C7FFF`（24 KiB，存 19,972 B `z52_video_3dlut_t`），`0x0A165C8000..0x0A165CDFFF`（24 KiB）为 `.ZVL` v3 导入/加载暂存区；临时缓冲位于 `0x0A165DC000..0x0A165DFFFF`（16 KiB，末尾 `+0x3FC0` 供 `z52_fs_list_dir` 回调上下文），原子锁位于核心状态区 `z52_core_ram_t.lut_scratch_lock`（`0x0A165F0098`），确保冷启动与唤醒均自动清零。

## 断电持久化

设置跟随菜单值保存。`z52_persist.c` 与 `z52_persist.h` 负责读写、字段掩码和 CRC，功能只负责解释自己的位。Word 1 对应 `0x0A03EA2374`（`0x0F0B`），Word 2 对应 `0x0A03EA23C8`（`0x0F20`），Word 3 对应 `0x0A03EA23F8`（`0x0F2C`），Word 4 对应 `0x0A03EA2584`（`0x0F4B`）。Word 2–4 通过 `static inline` 读写。菜单重开正常、关机后丢失时，先用 `persist-status` 检查原始字和解码结果，再查模块初始化读取。

`runtime/z52_persist.h` 保留各 SNOR 字的低 8 位，高 24 位存放 13 位载荷、3 位魔数（0xA000 的高三位）和 CRC-8（多项式 0x07）。下表位号相对载荷。新增字段需兼容旧值并保留其他位。

> [!IMPORTANT]
> 宿主项必须是 u8 属性：描述符类型 0、大小 1，原厂读取走 `ldrb`（`0x40FE9C18`）。描述符表见 `FW_DATA.PROP_*`，`tests/test_persist_items.py` 逐项核对。u32 项（类型 9，`ldr w`）会把载荷当成设置值，见 [P-PER-01](PITFALLS.md#p-per-01-持久化字写入-u32-视频设置项)。视频组 `0x0F` 只剩这四个 u8 项。

### Word 1：设置项 `0x0F0B`（`FW_PERSIST_WORD_VA = 0x0A03EA2374`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..1` | `Z52_PERSIST_FC_*` | `false_color` | `0=OFF, 1=ARRI IRE, 2=SmallHD` |
| `2..3` | `Z52_PERSIST_SHUTTER_*` | *（旧版回退）* | 快门音已迁至 Word 3；Word 3 未保存过时只读此处 |
| `4..5` | *（预留）* | — | 空闲 2 bit |
| `6..7` | `Z52_PERSIST_NRAW_TIER_*` | `nraw_opengate` | `0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0` |
| `8..9` | `Z52_PERSIST_LOG_*` | `log` | `0=N-Log, 1=S-Log3, 2=Log3G10` |
| `10..11` | `Z52_PERSIST_OPENGATE_*` | `nraw_opengate` | `0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG` |
| `12` | *（预留）* | — | 空闲 1 bit |

### Word 2：设置项 `0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..3` | `Z52_PERSIST2_PHOTO_LUT_*` | *（旧版废弃）* | 16 槽升级后迁至 Word 4 |
| `4..7` | `Z52_PERSIST2_LOG_LUT_*` | *（旧版废弃）* | 16 槽升级后迁至 Word 4 |
| `8..12` | `Z52_PERSIST2_NRAW_*` | `nraw_opengate` | 写盘副本中 8–9 为画幅，10–11 为 30/25/24p 索引 0/1/2，12 为有效位 |

### Word 3：设置项 `0x0F2C`（`FW_PERSIST_WORD3_VA = 0x0A03EA23F8`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..2` | `Z52_PERSIST3_MIST_*` | `photo_fx` | `0=OFF, 1..3=白柔 1/4..1, 4..6=黑柔 1/4..1` |
| `3..5` | `Z52_PERSIST3_GRAIN_*` | `photo_fx` | `0=OFF, 1..3=Fuji 400 L/M/H, 4..6=HP5 L/M/H` |
| `6..7` | `Z52_PERSIST3_LUT_STR_*` | `photo_lut` | `0=100%（默认）, 1=25%, 2=50%, 3=75%`（`0` 对应默认值，避免同字首次写入偏移） |
| `8..12` | `Z52_PERSIST3_SHUTTER_*` | `shutter_sound` | 存 `模式 + 1`：`0=未保存（回退 Word 1）`，`1=Stock`，`2..4=内置预设`，`5..17=Slot 04..16` |

### Word 4：设置项 `0x0F4B`（`FW_PERSIST_WORD4_VA = 0x0A03EA2584`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..4` | `Z52_PERSIST4_PHOTO_LUT_*` | `photo_lut` | `0=OFF, 1..16=Slot 01..16` |
| `5..9` | `Z52_PERSIST4_LOG_LUT_*` | `log_lut` | `0=OFF, 1=Rec.709, 2..16=Slot 02..16` |
| `10..12` | *（预留）* | — | 空闲 3 bit |

## 功能之间的联动

- **`log` ↔ `log_lut`**：通过第二层 `z52_disp_va` 与 `z52_lv_pipe` 协同。`log` 注册 Mode-1 基线；`log_lut` 仅在视频 Log 色调生效（SDR/H.264/HLG 自动跳过）：内置 `01: Rec.709` 走 0% CPU 硬件 DISP Mode-1，自定义槽 `02–16`（`.ZVL` v3 17³）由 DISP Mode-1 恒等直通并经 `z52_lv_pipe` 执行四面体 NEON 3D LUT，切回或退出时还原基线与 `g14`（`0x040018C6`）。格式与表结构见[ISP 专题](reference/ISP_COLOR.md)。
- **`photo_lut` ↔ `raw_precapture`**：`photo_lut` 走 `MIPU_LV` 预览与 JPEG 编码前单次烘焙；`raw_precapture` 复用原生画质/释放模式/`d3`（不新增菜单与 SNOR 位），保持 `M+0x294 == 3`。见[静照专题](reference/STILL_CAPTURE.md)。
- **`false_color` ↔ `log_lut` ↔ HUD**：开启伪色时暂停 Video Log LUT 监看；`A` 下方徽标按 `(FC)` > `(LUT)` > `(ASSIST)` 优先，`N·LOG` 随 `Log settings` 显示。见[菜单专题](reference/UI_MENU.md#liveview-hud-nlog-与-assist-图标及显隐控制c120-实证)。
- **`shutter_sound`**：静音模式（`0x06001BB2`）开启时自动关闭电子快门发声门控，切回 `Stock` 无损还原；寄存器细节见 [P-AUD-01](PITFALLS.md#p-aud-01-电子快门无声)。
- **`nraw_opengate`**：与其他功能共享 Word 2 保存与 UI 线程恢复时序，见[传感器专题](reference/SENSOR_VIDEO.md)。
