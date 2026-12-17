# C1.20 包格式与地址参考

[索引](README.md) · [状态分区](FEATURES_AND_ARCH.md) · [原生菜单](Z52_UI_AND_MENU_RE.md)

## 包与校验

以 `firmware/z52_c120/package.json` 和 `z52patch/package.py` 为准。以下文件切片右端不含。

- 原厂包 108,716,229 B。头为 `raw[:0x260]`。正文前 32 B 原样保留，从 0x280 起用 AES-256-CTR 处理，block_offset 为 2。
- `raw[0x240:0x254]` 存放完整解密正文拼接 8 B 盐后的 SHA-1。正文目录 208 B。原包、解密正文和原始 MAIN 载荷均核验 SHA-256。
- MAIN 载荷 79,915,381 B，末尾另附大端 CRC16-XMODEM。重打包必须通过 `verify_package_pair`。

### 原始包与五个成员

官方固件 `Z5_2_0120.bin`（`108,716,229` 字节，SHA-256 `96fa8c2d735864c4c612dee498818f2e3b6911458b13ad55befcfe9ffdf35af9`）。正文 108,715,621 B，密钥材料 `keys_backup/z52_aes_48b.bin` 含 32 B key 和 16 B IV，盐文件为 `keys_backup/z52_sha1_salt_8b.bin`。仅在本地读取。下列成员长度含尾部 CRC16。

- `ex2270_010000.bi`（524,290 B）：机身 STM32F469 级协处理器（MCU）固件，基址 `0x08000000`
- `_tpj01_0210.bin`（57,346 B）：触控芯片固件
- `eg2270_0120i0.bi`（79,915,383 B）：EXPEED 7 主 AArch64 RTOS 固件（TOPPERS/FMP），基址 `0x40160000`
- `vr2270_010000.bi`（838,664 B）：IBIS 防抖子系统固件
- `li2270_0120i0.bi`（27,379,714 B）：Linux 子系统镜像（烧写进虚拟 NAND）

## MAIN 与代码洞

代码洞地址区间不含右端点。

| 区域 | 文件偏移 | 虚拟地址 (VA) | 大小 | 说明 |
|---|---|---|---|---|
| 镜像基址 | `0x0` | `0x40160000` | — | 启动入口 `RVBAR = 0x40160000` |
| `.text` | `0x8000` | `0x40168000` | `0x14DEFCC` | 主程序代码段 |
| `cave_primary` | `0x774000` | `0x408D4000..0x40C00000` | `3,325,952` B | 首选全零代码洞 |
| `cave_secondary` | `0x1117000` | `0x41277000..0x41601000` | `3,710,976` B | 备用全零代码洞 |
| `.rodata` | `0x14E7000` | `0x41647000` | `0x33432E0` | 常量、LUT、29 语言 UTF-16LE 字符串表 |
| `.data` | `0x482B000` | `0x0A02808000` | `0x40B975` | 初始化全局数据段 |

原厂 0x41158498 处设置拷贝终点 0x408D3458，未覆盖首选代码洞。静态构建代码上限 0x40B80000，冷启动拷贝至 0x40BF0000，保留末尾 64 KiB 状态区。Loader 模式拷贝至 0x40900000，后方留给动态补丁。两个终点均不包含在拷贝范围内。

### 冷启动检查

- 位置：`VA 0x41158498`（文件偏移 `0xFF8498`），原指令为：
  ```asm
  movz x8, #0x3458           ; 08 8b 86 d2
  movk x8, #0x408d, lsl #16  ; a8 11 a8 f2  -> 0x408D3458
  ```

静态构建使用 `CAVE_COPY_END`，Loader 使用 `0x40900000`。检查 `PatchBuilder.ensure_loader_boundary()` 与 [patch.py](../patch.py) 的 Loader 分支。前者还覆盖 LUT 池对应的零区，后者为动态加载保留空间。拷贝终点保留状态页，启动时另由 `z52_gate_early_reset_trampoline` 清空旧状态。

## MMU 与 DMA

原厂常量 `Image.u64(0x401606D0)` 为 `0x00000044FFBB0400`。MAIR 索引 3 为 WB，4 为 NC。对照 `dumps/pt_head.bin` 和 `firmware/z52_c120/z52_mmu_addrs.h`，以下范围含末字节。

| `AttrIndx` | 编码 | 内存属性 | 典型用途 |
| :---: | :---: | --- | --- |
| `0` | `0x00` | Device-nGnRnE | 外设 MMIO 寄存器（`0x10000000..` 等） |
| `1` | `0x04` | Device-nGnRE | 弱序外设窗口 |
| `2` | `0xBB` | Normal Inner/Outer Write-Through | 写通内存 |
| **`3`** | **`0xFF`** | **Normal Inner/Outer Write-Back R/W-Allocate** | **全速可缓存别名（`0x0C40..`/`0x0E00..` 及系统工作区）** |
| **`4`** | **`0x44`** | **Normal Inner/Outer Non-Cacheable** | **非缓存 DMA 视图（`0x0840..`/`0x0A194..`）** |

| L1 项 | 虚拟地址范围 (VA) | 物理地址 (PA) | 属性 | 状态与说明 |
| --- | --- | --- | --- | --- |
| `L1[32]` | `0x08_0000_0000..0x08_3FFF_FFFF` | — | **UNMAPPED (0)** | **未映射禁区**（访问必触发 Data Abort） |
| `L1[33..35]` | `0x08_4000_0000..0x08_FFFF_FFFF` | `0x08_4000_0000..0x08_FFFF_FFFF` | `AttrIndx=4` (**NC**) | 3 GiB 图像库 DRAM（`BUFFER_EXT`），非缓存视图 |
| `L1[36..39]` | `0x09_0000_0000..0x09_FFFF_FFFF` | — | **UNMAPPED (0)** | **未映射禁区** |
| `L1[40]` | `0x0A_0000_0000..0x0A_3FFF_FFFF` | `0x0A_0000_0000..0x0A_3FFF_FFFF` | L2 混合表 (`0x0A04E27000`) | 1 GiB 系统 DRAM：`0x0A07400000..0x0A193FFFFF` 为 WB (`AttrIndx=3`，含 `0x0A165F0000`)；**`0x0A19400000..0x0A3FFFFFFF`（620 MiB，含 RSZ/LiveView 缓冲）为 NC (`AttrIndx=4`)** |
| `L1[41..47]` | `0x0A_4000_0000..0x0B_FFFF_FFFF` | — | **UNMAPPED (0)** | **未映射禁区** |
| `L1[48]` | `0x0C_0000_0000..0x0C_3FFF_FFFF` | — | **UNMAPPED (0)** | **未映射禁区** |
| **`L1[49..51]`** | **`0x0C_4000_0000..0x0C_FFFF_FFFF`** | **`0x08_4000_0000..0x08_FFFF_FFFF`** | **`AttrIndx=3` (WB)** | **3 GiB 图像库 DRAM 全速可缓存别名**（`PA + 0x400000000`） |
| `L1[52..55]` | `0x0D_0000_0000..0x0D_FFFF_FFFF` | — | **UNMAPPED (0)** | **未映射禁区** |
| **`L1[56]`** | **`0x0E_0000_0000..0x0E_3FFF_FFFF`** | **`0x0A_0000_0000..0x0A_3FFF_FFFF`** | **`AttrIndx=3` (WB)** | **1 GiB 系统 DRAM 全速可缓存平坦别名**（`PA + 0x400000000`，无空洞） |
| `L1[57..63]` | `0x0E_4000_0000..0x0F_FFFF_FFFF` | — | **UNMAPPED (0)** | **未映射禁区** |

- **尼康原厂转换函数**：`0x41156444`（若 `(addr >> 34) == 2` 则 `+0x400000000` 转总线/可缓存 VA）与 `0x4115645C`（若 `(addr >> 34) > 2` 则 `-0x400000000` 还原 PA）。

勿对任意指针直接加偏移。用 `runtime/z52_mem.h` 校验整段缓冲，按[像素访问流程](Z52_ISP_DISP_COLOR_RE.md)维护缓存。QEMU 无法复现实机 NC 访问代价。

## 调试地址

### RTOS 内核与日志
| 功能 | 地址 (VA) | 说明 |
|---|---|---|
| 模块日志主写入器 | `0x40C069B0` | `(mod_ptr, lvl, a, code, b)`，已接入 `libz63log.so` |
| 辅助日志写入器 | `0x40C06B74` / `0x40C06C34` / `0x40C06CFC` | `APPCTL` 日志 (`0x40F3E2CC`) 尾调 `0x40C06CFC` |
| 相机错误上报 | `0x40E9E8C0` | 等价于 Z6 III `sub_40EB1414`，已接入 `libz63log.so` |
| `APPCTL` 错误分发 | `0x40F1E1F0` | `APPCTL` 异常入口 |
| TOPPERS/FMP `p_tcb_table` | `0x0A04C31110` | 256 项指针表，**TCB 步长 `0x78`**（注意 Z6 III 为 `0x80`） |
| `FLGCB` 指针表 | `0x0A04C42118` | `ROMRAM` 事件标志 ID `0x4a` -> `0x0A04C3C638` |
| `STSQNAND` 挂载断点 | `0x40D6DE74` | `ANAND` 挂载 (`0x41158EC0`) 之后，用于 `z52_nand_provision.py` |
| `ANAND` 写入函数 | `0x411590EC` | `(unit, units, src)` |

### 显示、温度与电源管理
| 功能 | 地址 (VA) | 说明 |
|---|---|---|
| 显示输出宽度设置 | `0x402B45D0` | 写 `[Xn, #0x132c]`（位于 `0x402B4364`） |
| 显示描述符（`.data`） | `0x0A02808440` / `0x0A02808478` | Unit 0 (`0x15480000` EVF) / Unit 1 (`0x15484000` LCD) |
| `TEMPSRV` 主循环 | `0x40C8ED20` | 6 通道温度监控（ch0/1/3 GENADC、ch2 I2C3 `0x48`、ch4 电池、ch5 MCU ADC1 ch3） |
| 温度读取/转换 | `0x40C8F4FC` / `0x40C8F778` | ch0/1/3/4 查 10-bit NTC LUT `0x4166D920`（Q8 °C）；ch2/5 为 `raw << 4` |
| 电池温度设置 | `0x40C8F574` | 由 `0x40E86A04` 调用（早期启动初始化点） |
| MCU 温度设置 | `0x40C8F5B8` | 由 `0x40E88950` 调用（来自 MCU `family 4 kind 19` `[+0x32]`） |
| 电池过热阈值加载 | `0x40E87480` | 从 `SNOR_USER` `record 0x1c + 0xe0` 加载触发/恢复阈值到 `0x0A0292E318`（硬编码默认 `88°C / 77°C`） |
| 电池过热判定 | `0x40E86BF8` | 比较 `threshold <= battery_temp`，触发时置位 `0x0A03CE75F9`，由 `0x40E87E9C` -> `0x40D61A80` 触发过热关机 |
| `POWMNG` 事件投递 | `0x40D63C30` | `event 0x0b` 写关机原因 `0x0A035B185C`（`4` = 过热） |

### SNOR 与 UI

| 功能 | 地址 (VA) | 说明 |
|---|---|---|
| `SNOR_USER` 99 记录表 | `0x0A02923B30` | 步长 `0x30`，ID `0x00..0x62`，读取函数 `0x40D6E388` |
| SNOR 分区表 | 文件偏移 0x4947DBC | 步长 0x28，详见 qemu/build_snor_user_z52.py |
| 视频主菜单 | 0x0A028C35D0 | 行表 0x43A953E0，事件表 0x43A95BC8 |
| 传感器版本检查 | `0x41146D70` | 读 `record 0x62` (`0x47E80000`) `+0x117014..+0x117015`，要求 `b0 == 0x11` 且版本 `>= 0x100` |
| 29 语言字符串表 | 指针表 `0x431F84F0` / 文本块 `0x438777C0` | 每语种 3015 条 UTF-16LE；英文=`1`，简中=`8` |

### 启动挂点与动态加载

- 早期重置 `0x40D6C3A0`，启动回调 `0x40E86A04 → 0x40C8F574`，稳态周期 `0x41013668 → 0x40F11720`。原版在取景时观察到约 140 Hz，轮询次数不能直接当帧数。
- **`WL52` v2 文件头（64 B）**：小端 `<4sIIIIIQIIIII12s`，依次为 `magic("WL52")`、`abi_version(2)`、`loader_id`（必须非零且与常驻 Loader 精确相等）、`flags`、`load_va(0x40900000)`、`entry_va`、64 位 `data_va(0x0A16580000)`、`code_size`、`data_size`、`bss_size`、`crc32`、`feature_mask`（`+0x30`）、12 B `build_tag`。IEEE CRC32 覆盖补齐后的 `code || data`。
- **v2 严格配对与加载**：Loader v2（`schema_version=2`、`abi_version=2`）与旧版 v1 严格互拒，所有 v1 兼容分支已从构建器与工具中移除；配套 `loader_manifest.json` 记录 `pre_backfill_sha256`、38 个稀疏逻辑槽与 73 处物理点映射、`slot_valid_mask`、`before_only_mask` 及导出符号表。Loader 经 RW 别名读文件，校验后将代码前移 64 B，清理数据缓存并通知各核失效指令缓存；若 RX 与 RW 首指令仍不一致，等待 NOR 到 DRAM 的映射完成再试。内存分区和调度见[架构说明](FEATURES_AND_ARCH.md)。

## QEMU 合成 SNOR

`qemu/build_snor_user_z52.py` 生成的 38.5 MiB (`0x45980000..0x47FFFFFF`) 合成 NOR 不含任何实机校准数据，仅包含启动必需的 5 项最小框架：

1. **分区 `ENDM` 尾标记**：按 `0x4947DBC` 分区表写入 15 个分区尾部的 `"ENDM"`。
2. **擦除态设置日志区**：`0x45E00000` 与 `0x461E0000` 头部填 `0xFF`（通过 `0x40D735CC` 检查）。
3. **`CPAC` 魔数**：`record 0x1f` (`0x462EBC00`) 与 `record 0x44` (`0x46300400`) 写入 `"CPAC"`（通过 `0x40F2FD90` / `0x40F2FDBC`）。
4. **`record 0x62` 传感器版本**：`0x47E80000 + 0x117014` 写 `0x11, 0x00`（消除 `Error 0x45`）。
5. **`record 0x1c` 电池温度阈值**：`0x462EB700 + 0xe0` 写 `<2I>(88, 77)`（消除 `0 <= 0` 电池过热关机）。


## QEMU 机型适配与硬件差异

原版移植记录对应 [z52_qemu_overlay.patch](../qemu/z52_qemu_overlay.patch)，启动参数以 [run_z52.sh](../qemu/run_z52.sh) 为准。以下是仿真模型和历史排障依据，不能用它推算实机温度、吞吐或时序。

1. **EXPEED 初始页表 DRAM 映射 (`nikon-z63.c`)**：Z5 II 固件启动前要求在物理地址预置三段映射：`0x40200000+0xa00000 -> 0xa15c00000`、`0x40c00000+0xa00000 -> 0xa16600000`、`0x40168000+0x26000 -> 0xa17000000`。物理内存挂载 `dram`（`0x0A00000000`, 1 GiB）与 `buffer_ext`（`0x0840000000`, 3 GiB），客体 MMU 走实机相同页表翻译 `0x0C40..`/`0x0E00..` 别名。
2. **双 SD 卡槽 (`nikon-z63.c`)**：Z5 II 两个卡槽均为 SD（无 CFexpress），额外映射 `z52_sd2_region` / `z52_sd2_phy`，`Z63_TOP_SIZE = 0x400`。
3. **EXPEED `GENADC` (`nikon-z63.c`)**：`0x0e002010..0x0e00201c` 返回中值 `0x200`（约 `24.9°C`）。
4. **真实 MCU (`ex2270_010000.bi`) 握手、快门、电池/USB-PD 引脚与校准扇区**：
   - Z5 II 的 `TX_READY` (`EXPEED port 3 bit 2`) 是 **`PB14`**（Z6 III 为 `PB12`）！
   - 标准连线参数：`mcu-wires=B14=a3:2+E3=a3:3+D12=a4:3+G6=a4:7+G8=a3:12+D7=a3:7`（其中 `PG8=a3:12` / `PD7=a3:7` 为快门/采集同步线，消除照相↔视频切换时的 `Err`；**切勿**连接 `F4=a3:12`，因为 `GPIOF` 是按键矩阵）。
   - **电池与 USB-PD 输入引脚差异**（标准参数 `mcu-pins=D13=1:G7=1:E9=1:C2=0`，已写入 `qemu/run_z52.sh`）：
     - 电池单总线数据脚：Z6 III 为 `PD13`，Z5 II 为 **`PG7`**（`0x08025950` 轮询，空闲上拉为 `1`，需 `G7=1`）。
     - USB-C VBUS 检测脚：**`PE9`**（`0x08026088` -> `0x08026a5c`，低有效：`0`=插入线缆、`1`=未插线；默认悬空读 `0` 会误判插线，需 `E9=1`）。
     - USB-PD 检测脚：**`PC2`**（`0x0802e0c0` -> `0x080255fe`，因 `GPIOC PUPDR` 片内上拉默认读 `1`，未插线需拉低 `C2=0`）。
     - 另测得 `PC5`（`0x0802605c`，低有效，初始化阶段读取一次）。
   - 快门马达使能引脚 (`nikon-z63-stm32.h`)：Z6 III 为 `PA11`，Z5 II 为 **`PD0`**，仿真同时兼容两者。
   - STM32 `I2C1` 设备地址（`nikon-z63-stm32.h`）：新增 `0x18`（8-bit `0x30`，实为 Z5 II **USB-PD 控制器**，`0x0802ef7a` 读取 `reg 0xa8/0xa9` 协商电压/电流），`0x69` 为充电管理芯片，`0x32` 为 RTC。
   - **STM32 Flash Sector 2 工厂校准防抖默认填充 (`z63_stm32_flash_cal_fixup`)**：
     - 官方升级包中的 `ex2270_010000.bi` 将工厂校准扇区 `0x08004000..0x0801FFFF` 填为全 `0x00`；QEMU 在 MCU 首次写 `RCC` 时检测 Z5 II 特征（`0x08024346`）且 `0x08008000..0x080081FF` 全零时，自动在内存 Flash 填入 `10 ms / 3 ticks`，消除 `BatPd` ~800 Hz 抖动，**无需修改原固件文件**。
5. **机身按键矩阵与照相/视频拨杆 (`nikon-z63-mcukeys.h`)**：
   - Z5 II 使用 **`GPIOF` 5×6 按键矩阵**（`PF2..PF6` 5 列低有效扫描，`PF7..PF12` 行上拉输入）。
   - **照相/视频拨杆**位于矩阵 `(row 3, col 0)`（映射至 `family 2 kind 1` 报告字节 `0x57`：`0=Photo`、`1=Video`）；交互窗口按 **`V`** 键切换，QMP 通过 `qom-set /machine mcu-keys "lever=video|photo"` 控制，并导出 `z52_lever_video`。
6. **实时视频、N-RAW 与 OpenGate 3:2 Live View 支持 (`nikon-z63-z9lab.h`, `nikon-z63-z9lab.c`)**：
   - 默认启用 22 项视频传输/副 ISP1/流接收/排空模型属性，放行 Z5 II 内部流基址（`0xe0000000..0xe1000000` 128B 对齐）、`a[1] == 2`、最高 `6144×4096` 与 3:2 比例，并支持 N-RAW 使用的 `engine1518[2]`（ISP1 `source2`）。
   - `primary_bounded_reset_write()` 将 `z63_still` 清除 `event_control_1508[0]` 限制在连拍/静态捕捉路径，防止照相→视频重置时熄灭 `event_timing_active`。
7. **带缓存的实时色彩与 View Assist 管线 (`nikon-z52-colorpipe.h`, `nikon-z9-pixels.h`)**：
   - 通过 `Z52_COLOR_PIPE=off|auto|log|va`（`qemu/run_z52.sh` 默认 `auto`，可用 `--color-pipe` 覆盖）控制，按 ~2 KB `.data` 色彩表 FNV-1a 哈希缓存，稳态零额外开销。
   - `auto` 模式门控地址：视频文件类型 `0x0A03EA2360`（`item 0x0f06`）、各编码色调模式 `0x0A03EA243C/440/588/58C`（`2` = N-Log）、`g14` 查看辅助 `0x0A03EA4F14`（`item 0x18c6`）及显示驱动状态块 `0x0A02F8E154`。
8. **`SENSOR-IF` 与日志插件**：`nikon-z63-sensorif.h` 补充 Z5 II `0x004c/0x0058/0x005c` ACK 偏移；`z63log.c` 默认日志钩子为 `0x40c069b0`、`0x40c06cfc`、`0x40e9e8c0`。
9. **MTTCG 启动稳定性与 GUI 按键响应优化**：SPI4 原子帧快照消除 `sum BAD`；GUI 短按 `130 ms` 最小保持防抖；默认静默 `z9lab` 高频日志（`Z52_Z9LAB_VERBOSE=1` 可恢复）。


### 启动与待机故障

- **QEMU 运行 ~60 秒后自动退出（日志见 `family 1 route 3 kind 6` 及 `Z63_POWER`）**：自动待机定时器触发；在 **自定义设定 → c3 电源关闭延迟 → 待机定时器** 设为 **无限制**。
- **QEMU 稳定性与显示后端**：默认 MTTCG 稳定启动（**切勿**改用 `-accel tcg,thread=single`）；WSLg 下可附加 `-display sdl`。
- **实时取景只有彩条没有 HUD**：使用 `--wake-hud` 或通过 QMP 脉冲 `F8/F9/F10`。
- **`clang` 找不到**：`sudo apt-get install -y clang`；`z52patch/linker.py` 自动调用 `clang --target=aarch64-none-elf`。
