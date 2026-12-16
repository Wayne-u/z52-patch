# AGENTS.md — Nikon Z5 II (C1.20) 自制固件 AI 编程代理开发指南

面向 `/home/wayne/Z52_CUSTOM_FIRMWARE` 仓库中所有 AI 编程代理（Coding Agent）的权威开发规范、红线约束与标准工作流速查。修改任何代码、ROM 挂点、菜单或构建脚本前请先通读本指南。

---

## 1. 项目定位与不可逾越的安全红线

- **目标硬件与 ROM**：Nikon Z5 II **C1.20**（AArch64 EXPEED 7，IMX410 2450 万像素非堆栈 BSI CMOS）。
  - 原厂 MAIN ROM：`unpacked_z52/eg2270_0120i0.bi`（**只读**；`.text`/`.rodata` 基址 VA `0x40160000`，`.data` 文件偏移 `0x482B000` → VA `0x0A02808000`，`.data` 大小 `0x40B975`，不含末尾 2 B CRC16 的有效载荷 `79,915,381 B`）。
  - QEMU 仿真工作区：`/home/wayne/z52-qemu-build`（通过 `./qemu/run_z52.sh` 启动）。
- **安全红线**：
  1. **严禁削弱打包与校验链路**：不得绕过 `verify_package_pair`，不得随意改动 `z52patch/{crypto,package,verify}.py`，默认固件产物必须保留 `.DO_NOT_FLASH` 后缀。
  2. **Loader ABI / `loader_id` 变更必须显式提示重刷**：当前常驻加载器为 **`loader_id = 0x66fbc9fa`**（ABI v1，已用 **53 / 64** 个规范跳板槽，占用 `22,296 / 180,224 B`）。凡修改 `LOADER_HOOK_SLOTS`、`runtime/z52_loader_api.h` 或 `runtime/z52_loader.{h,c}` 均会改变 `loader_id`，**要求用户重新刷入 `eg2270_loader.bi`**——务必在回复中明确提醒用户。
  3. **如实区分 QEMU 与实机验证边界**：`qemu-z63` 使用空 SD 卡槽桩（通过 GDB 注入 `QSD1`/`QSD2`）、只写硬件 JPEG 寄存器与 TCG 计时（不会暴露真实非缓存 DRAM 延迟）。汇报结果时必须明确区分**已在 QEMU 验证**与**需实机最终确认**（物理 SD/FAT32/exFAT 读写、真实 JPEG/NEV 成片、实机读出时序与散热）。
- **纯只读（Pure-RO）强约束**：
  - `runtime/` 与 `features/` 中**严禁出现任何可写 `.data`、`.bss` 或 `.data.rel.ro` 节**（`z52patch/linker.py` 会直接拦截；`build/sd_card/Z52/WL.PATCH` 必须保持 **`data=0 B, bss=0 B`**）。
  - 所有运行期可变状态必须存放在 `runtime/z52_ram.h` / `RamAllocator`（`< +0xD000`）、Layer-2 驱动专属 RAM（`+0xD000..+0xEFFF`）或固定 256 KB DRAM LUT 池（`0x0A165A0000..0x0A165DFFFF`）。避免可写静态指针数组，统一改用 `static const T *const` 或内联分支。
  - **零 `libc`/`libm` 依赖**：独立编译的 C 代码不得引用外部 `memcpy`/`memset`/`powf`/`sqrtf` 等符号，须自行实现或调用 `FW_FUNCS`。

---

## 2. 强制三层解耦架构

依赖方向严格自上而下（Layer 3 → Layer 2 → Layer 1），由代码审查与 `tools/selftest.py` 强制约束：

| 层级 | 路径 | 职责范围 | 严禁行为 |
| --- | --- | --- | --- |
| **Layer 1：目标固件常量层** | `firmware/z52_c120/`（`package.json`、`fw_api.h`、`symbols.py`、`menu_catalog.py`、`z52_{mmu,disp_va,isp_mipu,og}_addrs.h`） | 经逆向确认的 Z5 II C1.20 地址、`FW_FUNCS`、`FW_HOOKS`、`FW_DATA` 及硬件寄存器位域上限 | 编写任何运行时逻辑或业务策略 |
| **Layer 2：通用驱动与工具链层** | `runtime/`与 `z52patch/` | 可复用的纯 RO 硬件驱动、优先级仲裁、Hook/菜单/补丁构建器、`RamAllocator`、`TextSlotAllocator` | 硬编码裸十六进制 Z5 II 地址；出现具体功能名或功能特判分支 |
| **Layer 3：功能策略层** | `features/{core,video,display,photo,audio}/*` | 薄策略实现、原生菜单回调、持久化与按功能分配的 RAM 结构（`ram_bytes`） | 硬编码裸十六进制 ROM/MMIO 地址；**跨功能直接 `#include`**（必须经由 Layer 2 解耦！） |

### 64 KB 共享状态 RAM 精确分区（`Z52_STATE_RAM_VA = 0x0A165F0000`，`runtime/z52_ram.h`）

| 相对偏移 | 容量 | 归属与越界保护 |
| --- | ---: | --- |
| `+0x0000..+0x00FF` | 256 B | `z52_core_ram_t`：`gate (+0x00)`、`persist (+0x40)`、`menu (+0x60)`、`menu_font_rec (+0x88)`、`osd (+0xA0)`、`lv (+0xC0)` |
| `+0x0100..+0xCFFF` | 52.75 KB | `RamAllocator` 功能分配区（`full` 当前占用 `38,976 B` / `+0x9840`；构建期强断言 `< +0xD000`） |
| `+0xD000..+0xDFFF` | 4 KB | Layer-2 `Z52_RAM_ISP_MIPU_VA`（`runtime/z52_isp_mipu`，已用 `2,560 B`） |
| `+0xE000..+0xEFFF` | 4 KB | Layer-2 `Z52_RAM_DISP_VA_VA`（`runtime/z52_disp_va`，原厂 Mode-1 备份与仲裁状态） |
| `+0xF000..+0xFFFF` | 4 KB | 常驻加载器 `Z52_RAM_LOADER_VA`（`runtime/z52_loader`，`3,536 B <= 4,096 B`） |

- **固定 256 KB DRAM LUT 池（`0x0A165A0000..0x0A165DFFFF`）**：Photo Slots 1..8（`0x0A165A0000`，每槽 16 KB）、Video Slots 2..8（`0x0A165C0000`，每槽 16 KB，尾部 `+0x3C00` 缓存 `448 B` 拟合后 View Assist 硬件表包）、16 KB 临时缓冲 + 4 B 原子锁（`0x0A165DFFFC`）。
- **双字 SNOR 断电持久化（`runtime/z52_persist.h`）**：两字均完整保留尼康原厂低 8 位（`bits 0..7`），在 `bits 8..31` 封装 `0xA000` 魔数 + 13 位载荷 + CRC-8：
  - **Word 1（`0x0F0B`，`0x0A03EA2374`）**：`bits 0..1` 伪色、`2..3` 快门音、`4..5` 旧版 LUT（迁移保留）、`6..7` N-RAW 码率档、`8..9` Multi-Log、`10..11` OpenGate、`bit 12` 预留。
  - **Word 2（`0x0F20`，`0x0A03EA23C8`，头文件内联 API，不改 Loader ABI）**：`bits 0..3` Photo LUT（`0..8`）、`4..7` Video Log LUT（`0..8`）、`bits 8..12` 预留（5 bit）。
- **原生菜单与动态文本契约（`runtime/z52_menu_kit.{h,c}`）**：四大菜单域使用相互隔离的叶级子页（照片 `0x01A→0x0BC`、视频 `0x105→0x114`、自定义设定 `0x18A→0x23F`、设定/照相机声音 `0x2D5→0x2D7`），统一继承 `0x114` 的标准画布几何与 14 项含实体 OK 键（`0x2B7`）的事件表。动态文本槽 `271..299` 由 `TextSlotAllocator` 分配；固件版本页 `0x2ED` 第 4 行显示 `loader_id` / `WL.PATCH` 状态。

### 功能注册表与预设组合（`features/__init__.py`）

预设：`base`（`gate`）、`log`（`gate, log`）、`default`（`gate, log, ui_zh`）、`full`（以下全部 8 个模块，按规范 `FEATURE_ORDER` 确定性链接）：

| 功能名 | 路径 | Layer-2 驱动 / 实现机制 | 菜单域 / 界面入口 |
| --- | --- | --- | --- |
| `gate` | `features/core/gate/` | `z52_gate`、`z52_persist`、`z52_fwver` | 开机安全门控 + `0x2ED` 第 4 行状态栏 |
| `log` | `features/video/log/` | `z52_disp_va`（Mode-1 基线） | 视频 `0x105` → `0x114`（N-Log / S-Log3 / Log3G10） |
| `false_color` | `features/display/false_color/` | `z52_lv_pipe`（NEON WB `0x0C/0x0E`，Slot 17） | 自定义设定 `0x18A` → `0x23F`（重定位隐藏行 `0x344E`） |
| `log_lut` | `features/video/log_lut/` | `z52_disp_va`（0%-CPU Mode-0/1）+ `z52_lut_io` | 视频 `0x105` → `0x114`（Rec.709 + SD Slots 2..8） |
| `ui_zh` | `features/core/ui_zh/` | 静态/运行期 `.data` UI 补丁 | 默认简体中文界面与字库修正 |
| `shutter_sound` | `features/audio/shutter_sound/` | `FW_FUNCS` 音频槽表 + 每 16 周期懒校验 | 设定 `0x2D5` → `0x2D7`（静音模式开启时原厂灰显） |
| `photo_lut` | `features/photo/photo_lut/` | `z52_isp_mipu`（0%-CPU `MIPU_LV` Slots 49..52）+ WB JPEG 四面体 | 照片 `0x01A` → `0x0BC`（3 内置回退 + SD Slots 1..8） |
| `nraw_opengate` | `features/video/nraw_opengate/` | 46 挂点 / 88 条 `HookSpec` + `z52_og_addrs` | 原生 `0x111`（3:2/16:9 N-RAW）与 `0x113`（6K/4K/5K/3K） |

---

## 3. 实机高频陷阱（编码前必读）

1. **MMU 可缓存别名（`0x08..` 与 `0x0A..` DRAM 均为非缓存！）**：
   - 由实机 `MAIR_EL1 @ 0x401606D0 = 0x00000044ffbb0400` + `dumps/pt_head.bin` 铁证确认：
     - Image Bank：`0x0840000000..0x0900000000`（`AttrIndx=4` NC）↔ **`0x0C40000000..0x0D00000000`**（`AttrIndx=3` WB 可缓存）。
     - System DRAM：`0x0A00000000..0x0A40000000`（L2[202..511] NC）↔ **`0x0E00000000..0x0E40000000`**（`AttrIndx=3` WB 可缓存）。
   - **铁律**：访问 DMA 像素缓冲前必须经 `runtime/z52_mem.h`（`z52_mem_to_cacheable()`）转换为可缓存 VA，CPU 读前执行 `z52_mem_dcache_inv()`，写后执行 `z52_mem_dcache_clean()` / `clean_inv()`。QEMU TCG 会完全掩盖实机上约 **200×** 的非缓存卡顿！
2. **LiveView 坚持 0%-CPU 硬件优先（严禁新增 CPU 像素 LUT 循环）**：
   - **Video Log/SDR LUT**：通过 `runtime/z52_disp_va` 驱动 EXPEED 7 硬件 DISP View Assist（Log 走 Mode-1、SDR 走 Mode-0，12-bit 有符号 Q10 矩阵 `[-2048..+2047]` 按 `& 0xFFF` 掩码，EVF OLED 校准使用 `MAT_M0[1]`，原子刷新 `CB 0x0A02F8DFA1 -> 0xFF`）。**严禁设置 `lv->log_lut_va`**。
   - **Photo LiveView LUT**：通过 `runtime/z52_isp_mipu` 驱动仅作用于 LiveView 的独立硬件 `MIPU_LV`（`0x15140000`，设备号 `0x1D0`，Loader Slots `49..52`），与拍照 `MIPU`（`0x15100000`）物理隔离，确保静态 JPEG/RAW 绝不二次叠色。**严禁设置 `lv->photo_lut_va`**。
   - **CPU 像素处理（`runtime/z52_lv_pipe.c`）**：仅保留给 WB 缓存 DRAM 上的 60 FPS AArch64 NEON（`vqtbl4q_u8`/`vqtbx4q_u8`）伪色管线，强制 8-bit 格式门控（仅 `fmt==3` NV16 / `fmt==4` NV12，跳过 10-bit `fmt==5`）、严格裁剪框边界（`0x0A02F8E144..E14A`）与 4 槽规范 PA + FNV-1a 防双写环。
3. **Z5 II ≠ Z6 III（严禁未经反汇编核验直接照搬地址或模式号）**：
   - Z5 II 传感器模式分类函数 `0x41143EEC` 对 FX 视频返回 **`9`**（Z6 III 为 `10`），OpenGate 必须映射 **`9 -> 8`**。
   - Z5 II IMX410 为非堆栈传感器，ROM 中**不存在 FX 4K60 跳行/合并模式**；14-bit 全幅读出上限 `16.60 fps`，12-bit 全宽读出上限 `30 fps`。
   - 原生 6K N-RAW 由 `0x4103BB48 -> 0x4103E540` 解锁（切勿把 6K 菜单行 `75..77` 重定向到 4K）。
4. **`llvm-objdump-21` 不支持 `--adjust-vma` 且绝不手算 `DATA_DELTA`**：
   - 切勿对 `llvm-objdump-21` 传入 `--adjust-vma` 或 `-b binary`。反汇编 ROM 切片一律封装为最小 ELF64 `ET_EXEC`（见第 4.2 节）。
   - 绝不手算 `.data` 文件偏移（`DATA_DELTA = 0x9FDFDD000`）；一律使用 `z52patch.image.Image`（`read`/`u32`/`u64`/`put`/`va_to_offset`）。
5. **Hook 总线、Loader 容量上限与 `stage="after"` 出参捕获**：
   - `Z52_LOADER_MAX_SLOTS = 64`（当前活跃 `53` 槽：`0..52`），单挂点最多 `Z52_LOADER_MAX_SUBS = 3` 个订阅者。
   - `HookSpec.kind` 支持：`"bl"`（标准调用）、`"b_call"`（尾调用分支）、`"b_tail_regs"`（400 B 栈帧保存 `x29/x30, x0..x28, q0..q8`，传入 `regs`，末尾以 `b orig_sym` 跳回）。
   - 原厂被调函数常覆写 `x1`（输出结构体指针）：若需在返回后修改出参结构体，必须成对注册 `before` + `after` 挂点，在 `before` 阶段先捕获原始 `x0`/`x1`。
6. **QEMU 单客户端 QMP、GDB `cont` 与 FAT32 8.3 短名回退**：
   - `qmp.sock` 同一时间仅服务一个客户端（持有 QMP 连接期间切勿再调用 `z52_ctl.py`）。每次 GDB RSP 写内存都会暂停 vCPU——写完务必立刻发 QMP `cont`。
   - 实机 FAT32 卡会将 `.PATCH`/`.SKIP` 截断为 8.3 短名（`WL~1.PAT`/`WL.PAT`、`WL~1.SKI`/`WL.SKI`）；务必保留 `runtime/z52_loader.c` 的回退探测逻辑。

---

## 4. 标准工作流与验证命令

### 4.1 单文件纯 RO AArch64 快速编译校验
```bash
clang --target=aarch64-none-elf -O2 -Wall -Wextra -ffreestanding -fno-pic \
  -fno-asynchronous-unwind-tables -fno-unwind-tables \
  -Ifirmware/z52_c120 -Iruntime -Ifeatures/<domain>/<feat> \
  -c <file.c> -o /tmp/check.o
llvm-readelf-21 -S /tmp/check.o                  # 确认零 .data / .bss / .data.rel.ro
llvm-objdump-21 -t /tmp/check.o | grep '*UND*'   # 确认零 libc/libm 未定义符号
```

### 4.2 反汇编任意 Z5 II C1.20 ROM 切片（最小 ELF64 `ET_EXEC`）
```python
import struct, subprocess, tempfile
from pathlib import Path

def disasm_slice(fw_bytes: bytes, va: int, size: int) -> str:
    code = fw_bytes[va - 0x40160000 : va - 0x40160000 + size]
    ehdr = struct.pack("<16sHHIQQQIHHHHHH",
        b"\x7fELF\x02\x01\x01" + bytes(9), 2, 183, 1, va, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    phdr = struct.pack("<IIQQQQQQ", 1, 5, 120, va, va, len(code), len(code), 0x1000)
    with tempfile.NamedTemporaryFile(suffix=".elf") as f:
        Path(f.name).write_bytes(ehdr + phdr + code)
        return subprocess.check_output(["llvm-objdump-21", "-d", f.name], text=True)
```

### 4.3 全量测试、LUT 打包与生产构建流程
```bash
# 1. 宿主机单元测试（64/64）与完整 5 阶段自检（单测 + AArch64 链接 + 加密重打包校验 + 全预设）
python3 -m unittest discover -s tests -v
python3 tools/selftest.py

# 2. 生产构建（刷一次常驻加载器 + 纯 RO 动态补丁 WL.PATCH + 一体化静态 full）
python3 patch.py --build-loader --out-dir build/loader
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_card
python3 patch.py --preset full --out-dir build/full

# 3. 转换 Adobe .cube -> .ZLUT v2（14,803 B）或生成 QA 测试包（8 照片 + 7 视频）
python3 tools/cube2zlut.py input.cube -o build/sd_card --kind video --slot 2 --name "Film Look" --short-name "FILM"
python3 tools/cube2zlut.py --gen-test-pack build/sd_card   # 输出至 build/sd_card/Z52/LUTS/{PHOTO,VIDEO}/*.ZLUT
```

- **核心构建产物指标**：
  - `build/loader/eg2270_loader.bi`（`22,296 / 180,224 B`，`loader_id=0x66fbc9fa`，`53/64` 槽）+ `build/loader/loader_manifest.json`（`load_va=0x40900000`、`code_max=0x280000`、`data_va=0x0A16580000`）。
  - `build/sd_card/Z52/WL.PATCH`（`243,264 B`，`code=243,200 B`，**`data=0 B, bss=0 B`**，`6` ticks、`99` hooks、`6` menus、`32` 条运行期 `.data` 补丁）。
  - `build/full/eg2270_full.bi`（一体化静态固件，`cave=254,178 B`，`102` 处编辑，`38,976 B` 功能 RAM）。

### 4.4 无头 QEMU 验证与状态 RAM 观测
```bash
# 一体化 full 固件快速冒烟
./qemu/run_z52.sh --fw build/full/eg2270_full.bi \
  --raw build/colorchecker.raw --color-pipe auto --headless --wake-hud --timeout 40 --out-png /tmp/z52.png

# 64 槽 Loader + QSD1 WL.PATCH + QSD2 .ZLUT 动态测试（QEMU 带 -s 启动，另开终端用 z52_ctl.py 注入）
./qemu/run_z52.sh --fw build/loader/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto --reset-settings --headless --timeout 120 -s
python3 tools/z52_ctl.py loader-inject build/sd_card/Z52/WL.PATCH
python3 tools/z52_ctl.py loader-status            # 期望：loaded=true, OK (1), ticks=6, hooks=99, loader_id=0x66fbc9fa
python3 tools/z52_ctl.py vfs-stage --dir build/sd_card   # 投递 QSD2 Z52/LUTS/{PHOTO,VIDEO}/*.ZLUT 至 QEMU
python3 tools/z52_ctl.py vfs-status               # 核对 QSD2 虚拟 SD 目录项与 generation 计数
```
- **各功能运行期状态 CLI（`tools/z52_ctl.py`）**：`status`、`persist-status`、`menu-status`、`log-status`、`log-lut-status`、`lut-status`、`fc-status`、`nraw-status`、`shutter-status`。
- **确定性 RAM 轮询地址（取代盲 `sleep`）**：`gate` `0x0A165F0000`（`magic=0x5A353247`）、`persist` `0x0A165F0040`、`menu` `0x0A165F0060`（`video_entry_cnt`/`open_custom_cnt`/`pick_cnt`）、`lv_pipe` `0x0A165F00C0`、`isp_mipu` `0x0A165FD000`（`magic=0x5A354D50`）、`disp_va` `0x0A165FE000`（`magic=0x5A355641`）、`loader` `0x0A165FF000`（`magic=0x5A353244`）。
- **实时截屏**：连拍验证请用 QMP `screendump`（按需无限次输出 P6 PPM），而非一次性 `scanout-dump`。

### 4.5 新增功能或 ROM 挂点标准清单
1. 先按第 4.2 节对 `unpacked_z52/eg2270_0120i0.bi` 反汇编确认每一个目标 VA（绝不凭 Z6 III 猜测）。
2. 将 Layer-1 常量写入 `firmware/z52_c120/z52_<domain>_addrs.h`、`fw_api.h` 与 `symbols.py`（`FW_FUNCS`/`FW_HOOKS`/`FW_DATA`）。
3. 若需新增规范挂点槽位（`> 52` 且 `<= 63`），同步更新 `runtime/z52_loader_api.h`、`runtime/z52_loader.c`、`z52patch/wl_patch.py`（`LOADER_HOOK_SLOTS`）与 `tests/test_wl_patch.py`，并**明确提醒用户 `loader_id` 已变更、必须重刷 `eg2270_loader.bi`**。
4. 可复用的纯 RO 硬件驱动放入 Layer-2 `runtime/z52_<drv>.{h,c}`；Layer-3 `features/<domain>/<name>/` 保持薄策略、零跨功能 `#include`、零 `.data`/`.bss`。
5. 在 `features/__init__.py` 注册模块，在 `tests/test_<name>.py` 补全单元测试，跑通 `tools/selftest.py` 与无头 QEMU 验证，并按 `docs/README.md` 边界同步对应文档。

---

## 5. 文档速查导航

| 查询需求 | 查阅文档 |
| --- | --- |
| 文档总索引与职责维护边界 | [docs/README.md](docs/README.md) |
| 三层解耦架构、64 槽加载器、State RAM、双字 SNOR 与全部 8 个功能总览 | [docs/FEATURES_AND_ARCH.md](docs/FEATURES_AND_ARCH.md) |
| IMX410 全部读出模式、N-RAW/ProRes/H.265 参数表、物理与软件限制 | [docs/Z52_IMX410_SENSOR_MODES.md](docs/Z52_IMX410_SENSOR_MODES.md) |
| EXPEED 7 `MIPU_LV`、DISP View Assist、`.ZLUT` 拟合算法、MMU `0x0C/0x0E` NEON/JPEG | [docs/Z52_ISP_DISP_COLOR_RE.md](docs/Z52_ISP_DISP_COLOR_RE.md) |
| 原生菜单（`0x01A`/`0x105`/`0x18A`/`0x2D5`/`0x111`/`0x113`/`0x2ED`）与动态文本槽 | [docs/Z52_UI_AND_MENU_RE.md](docs/Z52_UI_AND_MENU_RE.md) |
| SoC 内存映射、实机 MMU 页表铁证、固件加密打包与 Dual-View W^X | [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md) |
| QEMU QMP/GDB/`QSD1`/`QSD2` 测试模板与全部 27 个实机开发踩坑 | [docs/DEV_TESTING_AND_PITFALLS.md](docs/DEV_TESTING_AND_PITFALLS.md) |
