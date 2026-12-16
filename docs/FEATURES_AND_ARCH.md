# Nikon Z5 II (C1.20) 架构与功能技术参考

本文档为 **Nikon Z5 II（C1.20，AArch64 EXPEED 7）** 自制固件框架的精炼架构总览，涵盖严格三层解耦规范、64 槽刷一次加载器（Flash-Once Loader）、共享状态 RAM 分区、双字 SNOR 持久化映射以及全部 8 个已验证功能模块的核心设计。

> 完整文档索引见 [README.md](README.md)。底层硬件与 ROM 详细逆向表请分别查阅 [Z52_ISP_DISP_COLOR_RE.md](Z52_ISP_DISP_COLOR_RE.md)、[Z52_IMX410_SENSOR_MODES.md](Z52_IMX410_SENSOR_MODES.md)、[Z52_UI_AND_MENU_RE.md](Z52_UI_AND_MENU_RE.md)、[Z52_TECHNICAL_NOTES.md](Z52_TECHNICAL_NOTES.md) 与 [DEV_TESTING_AND_PITFALLS.md](DEV_TESTING_AND_PITFALLS.md)。

---

## 1. 严格三层解耦架构

仓库内所有模块严格归属唯一一层，且依赖关系仅允许自上而下（Layer 3 → Layer 2 → Layer 1）：

1. **Layer 1 — 目标固件常量层（`firmware/z52_c120/`）**：
   - Nikon Z5 II C1.20 地址、符号与菜单结构的单一数据源，**零业务逻辑**。
   - 核心文件：`package.json`、`symbols.py`、`menu_catalog.py` 与聚合头文件 `fw_api.h`。
   - 按领域拆分的子头文件（统一由 `fw_api.h` 引入）：
     - `z52_mmu_addrs.h`：经实机页表确认的 MMU L1/L2 可缓存 DRAM 别名边界（`0x0840..` ↔ `0x0C40..`，`0x0A00..` ↔ `0x0E00..`）
     - `z52_disp_va_addrs.h`：EXPEED 7 DISP View Assist Mode-1/Mode-0 `.data` 表、`CB`/`IX`/variant、`g14` 与各编码视频色调地址及硬件位域上限
     - `z52_isp_mipu_addrs.h`：EXPEED 7 LiveView ISP `MIPU_LV`（`0x15140000`）Stage 1/2 BL 挂点、结构体偏移与上传标志索引
     - `z52_og_addrs.{h,py}`：OpenGate 6K/4K 3:2 传感器计划、分类器（`9 -> 8`）、传感器拷贝、尺寸函数、环形缓冲预算、NRAW 头与 `.data` `og_sync` 地址
2. **Layer 2 — 通用工具链与纯只读运行时驱动层（`z52patch/`、`runtime/`）**：
   - **零具体功能策略**，且**零可写 `.data`/`.bss`/`.data.rel.ro`**（`WL.PATCH` 实测 `data=0 B, bss=0 B`）。
   - 工具链框架（`z52patch/`）：`image.py`、`linker.py`、`builder.py`（含 `.resolve()` C 源码去重与 `< +0xD000` RAM 上限校验）、`hooks.py`（`bl` / `b_call` / `b_tail_regs`）、`menu_gen.py`、`wl_patch.py`，以及独立隔离的 `crypto.py` / `package.py` / `verify.py`。
   - 硬件与 RTOS 驱动（`runtime/`）：
     - `z52_mem.h`：纯头文件 WB 可缓存 DRAM 别名转换器（`z52_mem_to_pa`、`z52_mem_to_cacheable`、`dc ivac`/`cvac`/`civac` 原语）
     - `z52_disp_va.{c,h}`：EXPEED 7 DISP View Assist 驱动（原厂表备份与恢复、Mode-1 基线/自定义优先级仲裁、Mode-0 归属仲裁、原子 `CB -> 0xFF` 刷新、通用 17³ `.ZLUT` 机内拟合器）
     - `z52_isp_mipu.{c,h}`：EXPEED 7 仅 LiveView ISP `MIPU_LV` 驱动（`M1`/`RGB65`/`CPXS` 快照/应用/恢复与 17³ `.ZLUT` 机内拟合器）
     - `z52_lv_pipe.{c,h}`：LiveView NV12/NV16 显示提交挂点（`0x402D5C28 -> 0x402D9094`）+ WB 缓存 AArch64 NEON（`vqtbl4q_u8`）伪色内核 + 4 槽双写防抖环
     - `z52_loader*.{c,h}` 与 `z52_fwver.{c,h}`：64 槽刷一次常驻加载器 + `0x2ED` 底部第 4 行状态栏
     - `z52_gate`、`z52_persist`、`z52_fs`、`z52_lut_io`、`z52_menu_kit`、`z52_osd`
3. **Layer 3 — 按领域分组的薄策略功能层（`features/`）**：
   - 仅包含薄业务策略、原生菜单、持久化与状态机（`core/`、`video/`、`display/`、`photo/`、`audio/`），在 `features/__init__.py` 中按 `FEATURE_ORDER` 确定性排序，并支持传递依赖 `requires` 与对称冲突 `conflicts` 校验。
   - **严禁跨功能直接 `#include`**：例如 `features/video/log/` 与 `features/video/log_lut/` 完全通过 Layer-2 `runtime/z52_disp_va.{h,c}` 协同，互不引用。

---

## 2. 双构建模式与 64 槽刷一次加载器

- **一体化静态预设（`--preset base|log|default|full`）**：
  - 单遍 AArch64 C 构建，链接至 `cave_primary`（`0x408D4000..0x40B7FFFF`，`CAVE_CODE_LIMIT = 0x40B80000`；冷启动搬运边界 `CAVE_COPY_END = 0x40BF0000`，确保尾部 DRAM 池上电自动清零）。
  - 当前 `full` 预设：`254,178 B` 代码洞、`102` 处 ROM 编辑、`38,976 B` 功能状态 RAM，已通过 `tools/selftest.py`（**64/64** 宿主机单元测试 + **5/5** 自检阶段）。
- **刷一次常驻加载器（`--build-loader` + `--build-patch`）**：
  - 直接复用 Z5 II C1.20 原厂 **Dual-View W^X MMU 别名**（`VA_EXEC = 0x40900000..0x40B7FFFF` ROX ↔ `VA_RW = 0x0A16300000..0x0A1657FFFF` RW-，零 MMU 魔改、零运行期重定位）。
  - 常驻加载器（`0x408D4000..0x408FFFFF`，已用 `22,296 / 180,224 B`，搬运边界 `0x41158498 -> 0x40900000`）提供：
    - **64 槽跳板容量（`Z52_LOADER_MAX_SLOTS = 64u`，`Z52_LOADER_MAX_SUBS = 3u`，当前活跃 `53` 个规范槽位 `0..52`）**，支持全部三种分支类型：
      - `bl`：标准调用点跳板（`x0..x7` + `before`/`after` 链式回调）
      - `b_call`：尾分支调用点跳板（`b orig_callee`，无损还原返回路径）
      - `b_tail_regs`：全寄存器/NEON 尾分支跳板（400 B 栈帧保存 `x29/x30`、`x0..x28`、`q0..q8`，以 `regs = &x0..x28` 执行 `before` 回调，全量恢复后经 `b orig_sym` 退出）
    - 纯 RO `z52_fs`、`z52_fwver`（`0x2ED` 底部状态栏 `[WL]` / `[CF]`）、`WL52` 64 B 头部 + IEEE CRC32 + `.rodata` `z52_loader_id_const` 防错配校验（**`loader_id = 0x66fbc9fa`**，ABI v1）、`dc cvau` + `ic ialluis` SMP 缓存同步以及 `z52_loader_api_t`。
  - 当前 `full` 预设生成的 `SD:/Z52/WL.PATCH`：**`243,264 B`**（`code = 243,200 B`，**`data = 0 B`，`bss = 0 B`**，`6 ticks`、`99 hooks`、`6 menus`、`32 条运行期 .data 补丁`）。删除 `WL.PATCH` 或放入 `Z52/WL.SKIP` 即可 100% 透明回退原厂 UI。
- **安全不变量**：`z52patch/crypto.py`、`package.py` 与 `verify.py`（`verify_package_pair`、默认 `.DO_NOT_FLASH` 后缀）严格隔离；`z52_gate` 默认以 `INERT` 启动并在 `disarm` 时完整还原原厂状态。

---

## 3. RW 状态 RAM 分区与零堆共享 DRAM 布局

### 3.1 完整 RW 补丁区（`0x0A16580000..0x0A165FFFFF`，512 KB）

| 虚拟地址区间 | 容量 | 用途 |
| --- | ---: | --- |
| `0x0A16580000..0x0A1659FFFF` | 128 KB | `WL.PATCH` `.data` + `.bss` 安全上限（`WL_DATA_SAFE_LIMIT = 0x20000`；当前纯 RO 占用 `0 B`） |
| `0x0A165A0000..0x0A165BFFFF` | 128 KB | **DRAM LUT 池 — Photo Slots 1..8**（步长 `0x4000`，每槽存放 `14,739 B` 17³ `.ZLUT`） |
| `0x0A165C0000..0x0A165DBFFF` | 112 KB | **DRAM LUT 池 — Video Slots 2..8**（步长 `0x4000`，`14,739 B` `.ZLUT` + 尾部 `+0x3C00` 缓存 `448 B` `z52_va_bundle_t`） |
| `0x0A165DC000..0x0A165DFFFF` | 16 KB | 共享 `.ZLUT` 加载/CRC 临时缓冲（`16,380 B`）+ `0x0A165DFFFC` 4 B 原子尝试锁 |
| `0x0A165E0000..0x0A165EEFFF` | 60 KB | QEMU `"QSD1"` 单文件投递邮箱（超长载荷置于 `0x0A18000000`） |
| `0x0A165EF000..0x0A165EFFFF` | 4 KB | QEMU `"QSD2"` 多文件 VFS 目录区（`32 × 64 B` 目录项；载荷位于 `0x0A18200000+`） |
| `0x0A165F0000..0x0A165FFFFF` | 64 KB | **统一状态 RAM（`Z52_STATE_RAM_VA`）** — 严格分区见下表 |

### 3.2 64 KB 状态 RAM 严格分区（`runtime/z52_ram.h`）

| 相对 `Z52_STATE_RAM_VA` 偏移 | 容量 | 归属与越界保护 |
| --- | ---: | --- |
| `+0x0000..+0x00FF` | 256 B | `z52_core_ram_t`（`gate (+0x00)`、`persist (+0x40)`、`menu (+0x60)`、`menu_font_rec (+0x88)`、`osd (+0xA0)`、64 B `lv (+0xC0)` 控制块） |
| `+0x0100..+0xCFFF` | 52.75 KB | `RamAllocator` 功能分配区（`full` 已用 `38,976 B` / `+0x9840`，剩余 14.4 KB 余量；构建期强断言 `< +0xD000`） |
| `+0xD000..+0xDFFF` | 4 KB | Layer-2 **`Z52_RAM_ISP_MIPU_VA`**（`runtime/z52_isp_mipu`，已用 `2,560 B`） |
| `+0xE000..+0xEFFF` | 4 KB | Layer-2 **`Z52_RAM_DISP_VA_VA`**（`runtime/z52_disp_va`，原厂 Mode-1 备份与仲裁状态） |
| `+0xF000..+0xFFFF` | 4 KB | 常驻加载器 **`Z52_RAM_LOADER_VA`**（`runtime/z52_loader`，`3,536 B <= 4,096 B`） |

---

## 4. 共享挂点总线、原生菜单与双字 SNOR 持久化

- **构建期共享挂点总线（`z52patch/hooks.py`）**：功能通过 `HookSpec(target_va, orig_callee, fn, stage="before"|"after", priority=50, kind="bl"|"b_call"|"b_tail_regs")` 声明挂点。静态构建自动合成 `gen/z52_hooks.c`；`WL.PATCH` 绑定至 53 个常驻规范跳板（按 `orig_callee`、`kind` 与 `LOADER_MAX_SUBS = 3` 强校验）。
- **原生五目标 / 四域隔离菜单套件（`z52patch/menu_gen.py` + `runtime/z52_menu_kit.c`）**：单菜单项支持最多 `MENU_MAX_OPTIONS = 9` 个选项（动态文本槽 `271..279`；`TextSlotAllocator` 管理 `280..299`），并支持 `on_open_fn` / `get_option_label_fn` / `get_short_label_fn` 动态标签回调。四大域各自拥有独立叶级子页（照片 `0x01A→0x0BC`、视频 `0x105→0x114`、自定义设定 `0x18A→0x23F`、设定/照相机声音 `0x297/0x2D5→0x2D7`），杜绝侧栏图标串台（详见 [Z52_UI_AND_MENU_RE.md](Z52_UI_AND_MENU_RE.md)）。
- **双字共享 SNOR 持久化（`runtime/z52_persist.h`）**：利用两处原厂 1-byte-in-4-byte 设置项的高 24 位，低 `bits 0..7` 保持原厂值不动，`bits 8..23` 存放 `magic 0xA000` + 13 位载荷，`bits 24..31` 为 CRC-8（多项式 `0x07`）校验。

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
| `8..12` | *（预留）* | — | 空闲 5 bits |

---

## 5. 各功能模块技术摘要

### 5.1 Multi-Log（`features/video/log/`）与 0%-CPU 硬件 Video Log LUT（`features/video/log_lut/`）
- **通过 Layer-2 `runtime/z52_disp_va.{h,c}` 彻底解耦**：`log_lut` 中零 `#include "log.h"`；所有硬件 DISP View Assist 表的备份/恢复、Mode-1 基线与自定义覆盖的优先级仲裁、Mode-0 归属仲裁及原子 `CB (0x0A02F8DFA1) -> 0xFF` 刷新全部收口于 `runtime/z52_disp_va.c`（完整硬件逆向见 [Z52_ISP_DISP_COLOR_RE.md](Z52_ISP_DISP_COLOR_RE.md)）。
- **Multi-Log（`Log settings`，视频菜单 `0x105 → 0x114`）**：按 **N-Log / S-Log3 / Log3G10** 切换 ISP 录影管线（`M1`、`RGB15`、`NLG12`、`M2`、`CPXS`）与 NCTG 元数据写入器（`0x0A02987DB0` / `0x0A02988770`），并通过 `z52_disp_va_set_m1_baseline()` 注册当前 Mode-1 View Assist 基线。在自定义 Video Log LUT 开启时切换 Multi-Log 仅更新 ISP 录影曲线，不会冲掉自定义监看硬件表。
- **8 槽位 Video Log 监看 LUT（`Video Log LUT`，视频菜单 `0x105 → 0x114`）**：
  - **0% CPU、60 FPS、10-bit 硬件精度**：始终保持 `lv->log_lut_va = 0ULL` 且零 OSD 操作（`osd.draw_count = 0`）。
  - **Slot 1（`1: Rec.709`）**：自动联动开启尼康 `g14` View Assist（`FW_PROP_VIEW_ASSIST_G14 = 0x040018C6`），直接复用精确的原厂 N-Log 或 Multi-Log S-Log3/Log3G10 Mode-1 硬件表。
  - **Slots 2..8（`Z52/LUTS/VIDEO/LUT02..08.ZLUT`，旧路径 `LOG_LUT.ZLUT` 回退至 Slot 2）**：首次加载/切换时由 `z52_disp_va_fit_zlut()` 单次拟合 17³ `.ZLUT`（耗时约 `0.3 ms`、栈占用 `2.8 KB`、零 `libc`/`libm`），生成 EXPEED 7 **Curve A + 12-bit 有符号 Q10 3×3 矩阵（`[-2048..+2047]`）+ 33 节点 Curve B** 硬件表包（含 Z5 II EVF OLED 独立色域/伽马校准，448 B 缓存在槽尾 `+0x3C00`）。视频 Log 模式驱动 **Mode-1**，视频 SDR 模式驱动 **Mode-0**（`MAT_M0`/`CURA_M0`/`CURB_M0`），关闭、开启伪色或切出视频模式时无损恢复基线与自动开启的 `g14`。

### 5.2 原生 6K/4K 3:2 OpenGate 与低码率 N-RAW（`features/video/nraw_opengate/`）
- **原生菜单无缝融合**：扩展 `视频文件类型 (0x111)`（新增 `N-RAW 12-bit 3:2 (NEV)`）与 `画面尺寸/帧频 (0x113)`（FX `6K 30p/25p/24p` 与 `4K 30p/25p/24p` 动态切换 16:9 / 3:2 标签；**原生真 6K**，绝不重定向至 4K），并新增 `Video quality (N-RAW)`（`0x114`）。
- **46 处独立 ROM 挂点 / 88 条 `HookSpec` 订阅（`ram_bytes = 768`）**：
  - **原生 6K 计划解锁**：`0x4103BB48 -> 0x4103E540` 的 `b_call` 挂点恢复视频计划类型 `6` / `9`（绕过原厂 FHD 回退限制）。
  - **Z5 II 专属传感器模式分类**：17 处调用 `0x41143EEC` 的 BL 挂点将 Z5 II FX 视频模式 **`9 -> 8`**（3:2 满高传感器读出；不同于 Z6 III 的 `10 -> 8`）。
  - **几何、计划、传感器拷贝、环形缓冲预算与 NRAW 头**：涵盖 `og_plan`（`0x4103B3BC` + 尾部 `0x4103AEB4`）、`og_dims`（5 处）、`og_sens_copy`（`0x4108ADC0 -> fw_memcpy`）、6K 与 4K 尺寸函数 `b_tail_regs`（`0x4103D638` / `0x4103D6C8`）、主动/编码/缩放几何与码率行挂点、PASS 安全环形缓冲预算（`0x40E550DC`，上限 `7,763,456 B`）、NRAW 头补丁（`0x4107C468`）、有界 AArch64 `ldaxrh/stlxrh` `.data` `og_sync` 与 4 个 NCTG 元数据包装器。
  - 完整 IMX410 读出模式清单及硬件/软件限制分析见 [Z52_IMX410_SENSOR_MODES.md](Z52_IMX410_SENSOR_MODES.md)。
- **V60 SD 卡（60 MB/s = 480 Mbps）码率档位矩阵（24p 标称）**：

| 画面规格（有效像素） | Low (0.8 bpp) | Basic (1.0 bpp) | Normal (1.5 bpp) | Fine (2.0 bpp) | 严格 V60（≤60 MB/s） |
| --- | ---: | ---: | ---: | ---: | --- |
| **4K 16:9**（`4032×2268`） | ~25 MB/s | ~31 MB/s | ~45 MB/s | ~59 MB/s | 全部 4 档 ✅ |
| **4K 3:2 OG**（`4032×2688`） | **~28 MB/s** | **~36 MB/s** | **~53 MB/s** | ~69 MB/s | Low / Basic / Normal ✅ |
| **6K 16:9**（`6048×3402`） | **~53 MB/s** | ~66 MB/s | ~97 MB/s | ~128 MB/s | Low ✅（Basic 需高速 V60/V90） |
| **6K 3:2 OG**（`6048×4032`） | **~60 MB/s** | ~76 MB/s | ~111 MB/s | ~148 MB/s | Low 压线 ✅（建议 V90） |

### 5.3 0%-CPU 硬件 Photo LUT 取景与 WB 缓存 JPEG 烘焙（`features/photo/photo_lut/`）
- **8 个可自定义槽位（`Photo 3D LUT`，照片菜单 `0x01A → 0x0BC`）**：加载 `Z52/LUTS/PHOTO/LUT01..08.ZLUT`（`.ZLUT v2`，`14,803 B`，含 IEEE CRC32 与自定义 ASCII 名称；Slots 1..3 保留可覆盖的内置回退 `Cine Teal` / `Kodak Warm` / `B&W High`，Slots 4..8 为空透传；SNOR Word 2 `0x0F20` 断电记忆）。
- **路径 A — 0% CPU EXPEED 7 硬件 `MIPU_LV` LiveView（`runtime/z52_isp_mipu.{h,c}`）**：
  - 挂钩 4 处仅服务于 LiveView 的独立 `MIPU_LV`（`0x15140000`，设备号 `0x1D0`）Stage 1（`0x40E5F74C`/`0x40E5F724`）与 Stage 2（`0x40E5F8FC`/`0x40E5F8E0`）BL 挂点（Loader Slots `49..52`），静态拍照 `MIPU`（`0x15100000`，设备号 `0x1CF`）与 RAW/NEF 保持 100% 原厂隔离。
  - 将任意 17³ `.ZLUT` 单次拟合为线性 3×3 `M1` CMAT（Q10，行和=1024）+ 伽马后 `3×65` `RGB65` + 32 扇区按色相 `CPXS` HSL，快照原厂表并在关闭或切入视频模式时无损还原，且始终保持 `lv->photo_lut_va = 0ULL`。
- **路径 B — 极速 WB 缓存四面体静态 JPEG 烘焙**：
  - 在 `0x40C9C89C` 与 `0x40C9C8E4`（`BL 0x40C0D800`）注册 `HookSpec(stage="before")`。经 `runtime/z52_mem.h` 将 Image Bank / 系统 DRAM 平面转换至 **WB 可缓存 `0x0C40..` / `0x0E00..` VA**（彻底消除约 200× 非缓存 `0x08..` 延迟），编码前执行 `z52_mem_dcache_inv`、烘焙后执行 `z52_mem_dcache_clean_inv`，每对 2 像素共享提取 NV16 `[Cb, Cr]` 并以精确 4 顶点四面体 17³ 插值原位调色（详见 [Z52_ISP_DISP_COLOR_RE.md](Z52_ISP_DISP_COLOR_RE.md)）。

### 5.4 60 FPS WB 缓存 NEON 实时伪色（`features/display/false_color/`）
- 位于 **自定义设定 `g 视频`（`0x18A → 0x23F`）** 中 `g12 条纹图案` 正下方（`OFF / ARRI IRE / SmallHD`）。
- 运行于 `runtime/z52_lv_pipe.c`（`0x402D5C28 -> 0x402D9094`，严格限定视频模式 `shoot_mode == 1u`）：
  - 通过 `runtime/z52_mem.h` 将 NV12/NV16 的 Y/UV 平面映射至 **WB 可缓存 `0x0C40..`/`0x0E00..`** 并执行显式缓存失效/回写维护。
  - 采用手工调优的 **AArch64 NEON（`vqtbl4q_u8` / `vqtbx4q_u8`）** 配合 64 B 对齐的平面化 `fc_y/fc_cb/fc_cr[256]` 查表（Cortex-A53 约 `1–1.5 ms/帧`）。
  - 严格执行 8-bit 格式门控（仅 `fmt == 3` NV16、`fmt == 4` NV12，安全跳过 10-bit `fmt == 5`）、精确显示裁剪框边界（`0x0A02F8E144..E14A`）与 **4 槽规范 PA + FNV-1a 防双写环**（彻底杜绝 EVF/LCD 重复着色彩闪）；激活时自动暂停 Video Log LUT 硬件覆盖。

### 5.5 自定义电子快门音（`features/audio/shutter_sound/`）与 Custom-DISP
- **电子快门音（设定 → 照相机声音 `0x2D5 → 0x2D7`）**：覆写启动后拷贝至 DRAM 的 48 kHz 16-bit 立体声缓冲（`0x0A1C317980` / `0x0A1C319800`）并重定向运行期快门音频槽 `0..7`（`0x0A03A587B0`），支持按槽懒备份、对抗音频管理器晚启动的周期完整性自愈及 `dc cvac` DMA 一致性维护（`Stock / Leica M / Mech DSLR / Film Click`）。
- **Custom-DISP**：Nikon Z5 II EXPEED 7 原厂已完整内置（`d16`/`d17`/`g15`/`g16`），本项目不重复造轮子。
