# Z5 II C1.20 开发规范

适用于整个仓库。修改代码、ROM 挂点、菜单或构建脚本前先读本页。具体版本见[变更记录](docs/CHANGELOG.md)，状态见[功能清单](docs/FEATURE_STATUS.md)。

## 安全与兼容性

- **交接红线：保持现有常驻 Loader 的功能边界。** 无卡、缺文件、`WL.SKIP`、校验失败或 ID 不匹配时，视频和设置挂点必须透传原厂行为。禁止把 6K 计划兜底、OpenGate、代理、H.265、兼容保存或启动恢复逻辑放进 Loader，或经常驻依赖间接引入。槽 19 保留原厂选择器，槽 62 只提供通用保存挂点。扩展策略由成功加载的 `WL.PATCH` 实现。
- 本轮代理与 H.265 研究沿用现有 Loader、ABI 和槽表。如确需新增常驻挂点或改变边界，先说明现有接口的限制、影响和重刷要求，取得用户明确同意后再改。先读[代理限制与验证方法](docs/reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法)。
- 原厂 MAIN `unpacked_z52/eg2270_0120i0.bi` 只读。禁止绕过 `verify_package_pair` 或随意改动 `z52patch/{crypto,package,verify}.py`。默认包必须保留 `.DO_NOT_FLASH`。
- 修改 `LOADER_HOOK_SLOTS`、`runtime/z52_loader_api.h`、`runtime/z52_loader.{h,c}` 后重新构建并核对 `loader_id`。ABI 或 ID 改变时，明确提醒用户需重刷匹配的 `eg2270_loader.bi`。保留 FAT32 短名回退。
- 报告分开写宿主测试、QEMU 和实机结果。QEMU 使用 SD 桩、JPEG 寄存器桩和 TCG 计时。物理卡、成片、时序、带宽及散热需实机确认。
- 修改后按[文档归属规则](docs/README.md#信息写在哪里)更新相关文档

## 依赖方向与内存

1. `firmware/z52_c120/` 仅存目标常量、地址及位域。新增 VA 先对 C1.20 MAIN 反汇编，按需同步 `symbols.py`、`fw_api.h` 和专用地址头。禁止照搬 Z6 III。
2. `runtime/` 和 `z52patch/` 实现可复用驱动与构建器，禁止硬编码目标地址或功能特判。
3. `features/` 仅实现策略、菜单和持久化。禁止裸 ROM/MMIO 地址和跨功能直接包含，公共能力经第二层提供。
4. `runtime/` 和 `features/` 必须纯只读。禁止可写 `.data`、`.bss` 和 `.data.rel.ro`，指针表使用 `static const T *const` 或内联分支。禁止依赖 libc/libm，检查编译器生成的未定义符号。
5. 可变状态仅用[既定分区](docs/ARCHITECTURE.md#状态-ram)。功能用 `ram_bytes` 和 `RamAllocator`，不得侵入 `+0xD000` 以上区域。驱动用专属区，LUT 用固定池。补丁必须 `data=0 B, bss=0 B`。

## 关键文件与分区

| 修改范围 | 必查位置 | 约束 |
| --- | --- | --- |
| 原厂 MAIN | `firmware/z52_c120/package.json`、`z52patch/image.py` | AArch64 EXPEED 7，VA 基址 0x40160000，.data 位于 0x0A02808000，原厂工作载荷不含末尾 CRC16 |
| 跳板 | `symbols.py`、`hooks.py`、`wl_patch.py`、`z52_loader_api.h` | 普通调用用 bl，尾调用用 b_call，块内跳转用 b_tail_regs。保留原目标、寄存器和阶段语义 |
| 菜单 | `menu_catalog.py`、`menu_gen.py`、`z52_menu_kit.c` | 每域独立叶页，沿用 0x114 视口与事件表。检查实体 OK 0x2B7。文本槽经 TextSlotAllocator 分配 |
| 设置 | `z52_persist.h`、`z52_persist.c` | 0x0F0B 和 0x0F20 保留原厂低 8 位，按掩码更新载荷并校验 CRC-8 |
| 状态 | `z52_ram.h`、生成的 `z52_ram_slots.h` | 基址 0x0A165F0000。核心区 +0x00…+0xFF，功能区 +0x100…+0xCFFF，MIPU、DISP、Loader 各保留一个 4 KiB 页 |
| LUT | `z52_lut_io.c`、`z52_mem.h` | 固定池 0x0A165A0000…0x0A165DFFFF；原子锁在核心区 `0x0A165F0098` |

## 实现检查

- ROM 用 `z52patch.image.Image` 读写工作副本，禁止手算 DATA_DELTA。反汇编用带可执行节的 ELF64 ET_EXEC，勿向 `llvm-objdump-21` 传 `-b binary` 或 `--adjust-vma`。
- 新增规范槽同步 `firmware/z52_c120/loader_slots.py`、Loader API、Loader 实现、`z52patch/wl_patch.py` 和 `tests/test_wl_patch.py`。最多 64 槽，每槽的 before、after 各最多 3 个订阅者。需要返回后修改出参时，在 before 捕获原始指针。
- DMA 像素访问经 `z52_mem_to_cacheable()`，读前 invalidate，写后 clean 或 clean_inv。LiveView 禁止新增 CPU LUT 循环或设置 `lv->log_lut_va`、`lv->photo_lut_va`。视频用 DISP，照片预览用 MIPU_LV。保留伪色格式、裁剪、地址与防重复处理检查。
- [N-RAW](docs/reference/SENSOR_VIDEO.md) 的 FX OpenGate 分类映射为 9 → 8。严禁把 6K 行 75–77 改指 4K。不得根据菜单推断 FX 4K60 可用。
- 新模块在 `features/__init__.py` 注册，补充 `tests/test_<name>.py`。新增模块须先按[资源预算](docs/FEATURE_STATUS.md#四资源预算)和同版 manifest 核对功能区 RAM 与逻辑槽余量。更新[对应专题](docs/README.md)，运行 `python3 tools/selftest.py`，按[构建指南](README.md)生成所需产物并完成无头 QEMU 验证。未验证的项目明确说明。

## 新增模块或挂点的工作流

1. 用[ROM 切片示例](docs/TESTING.md#复核-rom-调用点)验证调用点和原目标。检查参数、返回值、寄存器存活范围和数据原值，确认同一个函数还有哪些入口。
2. 目标常量放第一层。通用驱动放 `runtime/`，业务逻辑放 `features/<domain>/<name>/`。在 `feature.py` 声明 requires、c_sources、include_dirs、tick_fn、ram_bytes 及所需菜单和挂点。状态结构用 `_Static_assert` 核对分配大小。
3. 按[架构说明](docs/ARCHITECTURE.md)核对注册顺序、已有槽和驱动所有权。静态检查 `gen/z52_hooks.c`，动态检查 `gen/z52_wl_entry.c`。不能只改生成文件。
4. 宿主单测覆盖正常路径、禁用或回退、地址与原指令校验。QEMU 验证启动、菜单、退出、唤醒和持久化。Loader 相关变更再测缺文件、WL.SKIP、错误 ID 和成功加载。
5. 版本结果写进 [CHANGELOG](docs/CHANGELOG.md)，新定位的故障写进 [PITFALLS](docs/PITFALLS.md)，状态变化更新 [FEATURE_STATUS](docs/FEATURE_STATUS.md)。保留可复现的步骤和未解决的限制。

### 单文件纯只读检查

```bash
obj=$(mktemp)
clang --target=aarch64-none-elf -O2 -Wall -Wextra -ffreestanding -fno-pic \
  -fno-asynchronous-unwind-tables -fno-unwind-tables \
  -Ifirmware/z52_c120 -Iruntime -c runtime/z52_gate.c -o "$obj"
llvm-readelf-21 -S "$obj" && llvm-objdump-21 -t "$obj" | grep -F '*UND*'
```

需无写节，且无外部 `memcpy`/`memset`/`powf`/`sqrtf`（原厂 `fw_*` 由链接器解析）。依赖生成头时加 `-I<build>/gen`。

### 实机与仿真边界

- NC/WB 区间与校验见 [MMU 表](docs/reference/FIRMWARE_FORMAT.md#mmu-与-dma)；DISP Q10 限 −2048…2047（Log Mode-1 / SDR Mode-0）；照片预览仅用 MIPU_LV；伪色仅处理 fmt 3/4 并保留裁剪与 8 槽去重。
- QEMU 默认 `~/z52-qemu-build`，QMP 单客户端，GDB 写后立即 `cont`，连拍用 `screendump`，状态查询传同版 manifest。

### QEMU 菜单导航与截图

- 使用 [QEMU 操作手册](docs/TESTING.md#按状态导航和截图) 和 `tools/qemu_harness.py` 的同一个 `Z52Qmp` 连接。先用 `wait_liveview` 检查实际模式和换帧；切换拨杆、退出菜单、唤醒后重新验证。固定延时只用于按键时长和采样间隔。
- 每层先读 `menu_state()`，用 `wait_menu_page`、`wait_cursor` 核对当前页和绝对行号。多层优先用 `navigate_menu`，依据同版行表和右键事件选择路径，保留光标记忆。共享叶页还要核对 `items_va` 或当前功能。不要把从顶部按键次数当作行表索引。
- 单次操作用 `press_and_verify`，留页面板检查 `pick_cnt` 增量和实际参数。超时检查最后状态和诊断帧，禁止盲目重发 OK、切换或保存。测试导航优先只进页再返回，不改变拍摄偏好。
- 用 `wait_screen_stable` 确认目标状态及画面变化，保留通过检查的那一帧。动态画面用静态区域或连拍，交付前查看原图，核对标题、光标、数值和遮挡。周期计数、参数改变和截图稳定分别验证。
