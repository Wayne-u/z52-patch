# Nikon Z5 II (C1.20) 技术原理、关键配置与寄存器参考

本文档记录 Z5 II C1.20 固件结构、补丁机制、QEMU 仿真适配要点以及逆向确认的关键地址/寄存器，供二次开发查阅。

---

## 1. 固件包格式与校验原理

官方固件 `Z5_2_0120.bin`（`108,716,229` 字节，SHA-256 `96fa8c2d735864c4c612dee498818f2e3b6911458b13ad55befcfe9ffdf35af9`）采用两层保护：

1. **外层头（`0x000..0x25F`，608 字节）**：
   - `0x240`（offset `576`）起 20 字节为 **加盐 SHA-1**：`SHA1(body + salt_8b)`（`body` 为 `0x260` 起全部密文，见 `z52patch/package.py`）。
   - `keys_backup/z52_sha1_salt_8b.bin` 存放从实机提取的 8 字节外层盐。
2. **密文体（`0x260..EOF`，`108,715,621` 字节）**：
   - 使用 **AES-256-CTR** 加密（48 字节密钥材料：`32B key + 16B IV`，存放在 `keys_backup/z52_aes_48b.bin`）。
   - 解密后前 208 字节为成员目录，包含 5 个子镜像，每个子镜像末尾带 **2 字节 CRC16**：
     - `ex2270_010000.bi`（524,290 B）：机身 STM32F469 级协处理器（MCU）固件，基址 `0x08000000`
     - `_tpj01_0210.bin`（57,346 B）：触控芯片固件
     - `eg2270_0120i0.bi`（79,915,383 B）：EXPEED 7 主 AArch64 RTOS 固件（TOPPERS/FMP），基址 `0x40160000`
     - `vr2270_010000.bi`（838,664 B）：IBIS 防抖子系统固件
     - `li2270_0120i0.bi`（27,379,714 B）：Linux 子系统镜像（烧写进虚拟 NAND）

---

## 2. `eg2270_0120i0.bi` 内存布局与代码洞

| 区域 | 文件偏移 | 虚拟地址 (VA) | 大小 | 说明 |
|---|---|---|---|---|
| 镜像基址 | `0x0` | `0x40160000` | — | 启动入口 `RVBAR = 0x40160000` |
| `.text` | `0x8000` | `0x40168000` | `0x14DEFCC` | 主程序代码段 |
| `cave_primary` | `0x774000` | `0x408D4000..0x40C00000` | `3,325,952` B (~3.17 MB) | 首选全零代码洞 |
| `cave_secondary` | `0x1117000` | `0x41277000..0x41601000` | `3,710,976` B (~3.54 MB) | 备用全零代码洞 |
| `.rodata` | `0x14E7000` | `0x41647000` | `0x33432E0` | 常量、LUT、29 语言 UTF-16LE 字符串表 |
| `.data` | `0x482B000` | `0x0A02808000` | `0x40B975` | 初始化全局数据段（VA-文件偏移差 `0x9FDFDD000`） |

### 关键注意：`.text` 加载器拷贝边界
- 位置：`VA 0x41158498`（文件偏移 `0xFF8498`），原指令为：
  ```asm
  movz x8, #0x3458           ; 08 8b 86 d2
  movk x8, #0x408d, lsl #16  ; a8 11 a8 f2  -> 0x408D3458
  ```
- **凡是向 `cave_primary` 注入代码，必须同步扩展此处拷贝边界**（否则实机冷启动不会复制代码洞）：
  - **一体化静态构建（`--preset` / `--features`）**：代码上限 `CAVE_CODE_LIMIT = 0x40B80000`，拷贝边界设为 **`CAVE_COPY_END = 0x40BF0000`**（`movz(8, 0x0000) + movk(8, 0x40BF, 16)`），既完整覆盖补丁代码并对尾部 `0x0A165A0000..0x0A165DFFFF` 256 KB 共享 LUT 池做冷启动清零，又绝不覆写末尾 64 KB RW 状态页（`0x40BF0000..0x40BFFFFF` ↔ `0x0A165F0000..0x0A165FFFFF`）。
  - **刷一次加载器（`--build-loader`）**：常驻加载器位于 `0x408D4000..0x408FFFFF`（176 KB），拷贝边界设为 **`0x40900000`**，将 `0x40900000..0x40B7FFFF`（2.5 MB）留给 `WL.PATCH` 运行期通过 Dual-View W^X 别名加载。

---

## 3. Z5 II C1.20 关键固件符号与地址表

### 3.1 RTOS 内核与日志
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

### 3.2 显示、温度与电源管理
| 功能 | 地址 (VA) | 说明 |
|---|---|---|
| 显示输出宽度设置 | `0x402B45D0` | 写 `[Xn, #0x132c]`（位于 `0x402B4364`） |
| 显示描述符（`.data`） | `0x0A02808440` / `0x0A02808478` | Unit 0 (`0x15480000`) / Unit 1 (`0x15484000`) |
| LiveView 显示帧提交点 | `0x402D5C28 -> 0x402D9094` | EXPEED 7 Photo/Video LiveView NV12/NV16 帧提交点（`runtime/z52_lv_pipe.c` 挂钩；`0x402DDDDC` 仅回放/菜单） |
| 显示驱动状态与步长 | `0x0A02F8E13C..154` | `+0x13C` 宽高、`+0x140/142` Y/UV 步长、`+0x146` Y 偏移、`+0x154` `disp_state` (`<=1` 为 LiveView) |
| View Assist 矩阵/曲线 (`IX=0/1`) | `0x0A02810C78..CD7` / `0x0A02811D38..F37` | `IX=0` 与 `IX=1` 两套 LCD/EVF View Assist 表，及属性 `g14` (`0x040018C6`) 与缓存失效位 `0x0A02F8DFA1` |
| `TEMPSRV` 主循环 | `0x40C8ED20` | 6 通道温度监控（ch0/1/3 GENADC、ch2 I2C3 `0x48`、ch4 电池、ch5 MCU ADC1 ch3） |
| 温度读取/转换 | `0x40C8F4FC` / `0x40C8F778` | ch0/1/3/4 查 10-bit NTC LUT `0x4166D920`（Q8 °C）；ch2/5 为 `raw << 4` |
| 电池温度设置 | `0x40C8F574` | 由 `0x40E86A04` 调用（`Hello World` 模板挂钩点） |
| MCU 温度设置 | `0x40C8F5B8` | 由 `0x40E88950` 调用（来自 MCU `family 4 kind 19` `[+0x32]`） |
| 电池过热阈值加载 | `0x40E87480` | 从 `SNOR_USER` `record 0x1c + 0xe0` 加载触发/恢复阈值到 `0x0A0292E318`（硬编码默认 `88°C / 77°C`） |
| 电池过热判定 | `0x40E86BF8` | 比较 `threshold <= battery_temp`，触发时置位 `0x0A03CE75F9`，由 `0x40E87E9C` -> `0x40D61A80` 触发过热关机 |
| `POWMNG` 事件投递 | `0x40D63C30` | `event 0x0b` 写关机原因 `0x0A035B185C`（`4` = 过热） |

### 3.3 `SNOR_USER` 与 UI 资源
| 功能 | 地址 (VA) | 说明 |
|---|---|---|
| `SNOR_USER` 99 记录表 | `0x0A02923B30` | 步长 `0x30`，ID `0x00..0x62`，读取函数 `0x40D6E388` |
| `SNOR_USER` 分区表 | `0x0A02924DC0` | 文件偏移 `0x4947DBC`，步长 `0x28`，44 项 |
| 传感器版本检查 | `0x41146D70` | 读 `record 0x62` (`0x47E80000`) `+0x117014..+0x117015`，要求 `b0 == 0x11` 且版本 `>= 0x100` |
| 29 语言字符串表 | 指针表 `0x431F84F0` / 文本块 `0x438777C0` | 每语种 3015 条 UTF-16LE；英文=`1`，简中=`8`，关键 ID 见 `firmware/z52_c120/package.json` |
| 视频菜单页表 | `0x0A028C35D0` | 行表 `0x43A953E0`（46 行 × 44 B），事件表 `0x43A95BC8` |
| 固件版本页 (`0x2ED`) 入口 | `0x0A028F1F50 -> 0x405B07A8` | `.data` 入口指针；底部第 4 行未用控件 `0x0CFE`（徽章 `(143,254)-(183,290)`）与 `0x105C`（宽文本 `(236,262)-(652,290)`），升级确认判定 `0x403F8D2C(0x111)` |

---

## 4. 合成 `SNOR_USER` (`qemu/snor_user_z52.bin`) 必填结构

`qemu/build_snor_user_z52.py` 生成的 40 MB (`0x45980000..0x48000000`) 合成 NOR 不含任何实机校准数据，仅包含启动必需的 5 项最小框架：

1. **分区 `ENDM` 尾标记**：按 `0x4947DBC` 分区表写入 15 个分区尾部的 `"ENDM"`。
2. **擦除态设置日志区**：`0x45E00000` 与 `0x461E0000` 头部填 `0xFF`（通过 `0x40D735CC` 检查）。
3. **`CPAC` 魔数**：`record 0x1f` (`0x462EBC00`) 与 `record 0x44` (`0x46300400`) 写入 `"CPAC"`（通过 `0x40F2FD90` / `0x40F2FDBC`）。
4. **`record 0x62` 传感器版本**：`0x47E80000 + 0x117014` 写 `0x11, 0x00`（消除 `Error 0x45`）。
5. **`record 0x1c` 电池温度阈值**：`0x462EB700 + 0xe0` 写 `<2I>(88, 77)`（消除 `0 <= 0` 电池过热关机）。

---

## 5. Z5 II 相对 Z6 III 的 QEMU 硬件差异（`nikon-z52` 分支）

所有改动已保存在 `qemu/z52_qemu_overlay.patch`（基于上游 `0c19869` 的 5 个提交）：

1. **EXPEED 初始页表 DRAM 映射 (`nikon-z63.c`)**：Z5 II 固件启动前要求在物理地址预置三段映射：`0x40200000+0xa00000 -> 0xa15c00000`、`0x40c00000+0xa00000 -> 0xa16600000`、`0x40168000+0x26000 -> 0xa17000000`。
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
     - 官方升级包中的 `ex2270_010000.bi` 将工厂校准扇区 `0x08004000..0x0801FFFF` 填为全 `0x00`（实机升级不会擦写该区，保留产线校准值）。
     - 校准解析函数 `0x08024258` 对多数参数做了 `> MAX` 回退默认值的检查（按擦除态 `0xFF` 设计），但 `PE9 / PC2` 轮询间隔与防抖次数（Sector 2 偏移 `0x8120 / 0x8124 / 0x8178 / 0x817C`，拷入 `0x20019f0c+68..71`）无上限回退，全 `0x00` 会使 `count < 0` 恒假，导致 `BatPd` 每毫秒翻转状态、以 ~800 Hz 狂读 `I2C1 0x18` / 写 `0x69` 并刷屏 `family 4 route 2 kind 10`（淹没 SPI4 与 `BatSvMMB` 邮箱，偶发丢弃 `family 4 kind 3`）。
     - QEMU 在 MCU 首次写 `RCC` 时检测 Z5 II 特征（`0x08024346`）且 `0x08008000..0x080081FF` 全零时，自动在内存 Flash 填入 `10 ms / 3 ticks`，**无需修改原固件文件**。
5. **机身按键矩阵与照相/视频拨杆 (`nikon-z63-mcukeys.h`)**：
   - Z6 III 使用 `FMPI2C1` (`0x22`/`0x23`) IO 扩展器；Z5 II 使用 **`GPIOF` 5×6 按键矩阵**（`PF2..PF6` 5 列低有效扫描，`PF7..PF12` 行上拉输入）。
   - **照相/视频拨杆**位于矩阵 `(row 3, col 0)`（映射至 `family 2 kind 1` 报告字节 `0x57`：`0=Photo`、`1=Video`）；交互窗口按 **`V`** 键切换，QMP 通过 `qom-set /machine mcu-keys "lever=video|photo"` 控制，并导出 `z52_lever_video`。
6. **实时视频、N-RAW 与 OpenGate 3:2 Live View 支持 (`nikon-z63-z9lab.h`, `nikon-z63-z9lab.c`)**：
   - 默认启用 22 项视频传输/副 ISP1/流接收/排空模型属性（含 `engine1543-video-control-model`、`video-raw-transport-model`、`engine151-video-stream-model` 以及 N-RAW 所需的 `video-secondary-isp-model`、`video-secondary-sensor-model`、`video-secondary-parallel-model`、`video-secondary-source-end-model`、`video-raw-queued-input-model`、`video-raw-packet-ring-model`、`video-raw-receiver-banks-model`）。
   - `engine1543_video_ready()`、`video_secondary_isp_ready()`、`engine151_video_ready()` 放行 Z5 II 内部流基址（`0xe0000000..0xe1000000` 128B 对齐）、`a[1] == 2`、最高 `6144×4096` 与 3:2 非 16:9 比例，并支持 N-RAW 使用的 `engine1518[2]`（ISP1 `source2`）。
   - `primary_bounded_reset_write()` 将 `z63_still` 清除 `event_control_1508[0]` 限制在连拍/静态捕捉路径，防止照相→视频重置时熄灭 `event_timing_active`。
7. **带缓存的实时色彩与 View Assist 管线 (`nikon-z52-colorpipe.h`, `nikon-z9-pixels.h`)**：
   - 通过 `Z52_COLOR_PIPE=off|auto|log|va`（`qemu/run_z52.sh` 默认 `auto`，可用 `--color-pipe` 覆盖）控制，按 ~2 KB `.data` 色彩表 FNV-1a 哈希缓存，稳态零额外开销。
   - `auto` 模式门控地址（均经 Z5 II C1.20 实测确认）：
     - 视频文件类型 (`item 0x0f06`)：`0x0A03EA2360`（`3=H.265 10-bit MOV`, `4=MP4`, `5=RAW2`, `6=N-RAW`）
     - 各编码色调模式：`0x0A03EA243C` (`0x0f3d`) / `0x0A03EA2440` (`0x0f3e`) / `0x0A03EA2588` (`0x0f4c`) / `0x0A03EA258C` (`0x0f4d`)，值为 `2` 时为 N-Log
     - 自定义设定 `g14` 查看辅助 (`item 0x18c6`)：`0x0A03EA4F14` (`u8`: `0=OFF`, `1=ON`)，结合显示驱动状态块 `0x0A02F8E154`（`+0 disp_state`, `+4 va_mode`, `+8 hdr_flag`）判定是否启用 View Assist 监看还原。
8. **`SENSOR-IF` 与日志插件**：
   - `nikon-z63-sensorif.h` 补充 Z5 II 的 `0x004c / 0x0058 / 0x005c` ACK 偏移。
   - `z63-tools/plugins/z63log.c` 默认日志钩子更新为 Z5 II 的 `0x40c069b0`、`0x40c06cfc` 和 `0x40e9e8c0`。
9. **MTTCG 启动稳定性与 GUI 按键响应优化**：
   - **SPI4 原子帧快照 (`nikon-z63.c`, `nikon-z63-stm32.h`)**：`z63_mcu_link_pump()` 对 8-bit 256B MCU->EXPEED TX 帧在 word 0 原子快照并校验 `arm_seq`，要求 MCU DMA 就绪后才打时钟，同时在 `SPI_CR2` 开启 DMA 时主动踢发，消除 MTTCG 下半帧撕裂（`sum BAD`）和看门狗触发的 `SYSRESETREQ`。
   - **GUI 短按防漏检 (`nikon-z63-mcukeys.h`)**：为交互窗口键盘事件增加 `130 ms` 虚拟时间最小保持定时器与自动重复防抖，匹配 GPIOF 5×6 矩阵 ~70–90 ms 消抖窗口（20–50 ms 快按 100% 识别；QMP `mcu-keys` 脚本接口不受影响）。
   - **降噪与渲染减负 (`nikon-z63-z9lab.c`, `nikon-z63-scanout.h`, `stm32f2xx_timer.c`)**：15 处每帧高频 `z9lab` stderr 日志默认关闭（设 `Z52_Z9LAB_VERBOSE=1` 可按需恢复）；`scanout` 静态画面跳过重复 `dpy_gfx_update_full()`；`tim10` 缓存对象指针避免每次重装堆分配。

---

## 6. 注意事项与常见排障

- **安全红线**：
  - 绝不修改 `origin_bin/` 与 `keys_backup/`；绝不上传/泄露密钥、盐值、解密固件或个人 NOR 转储。
  - 修改代码洞时必须同时修改 `0x41158498` `.text` 边界，并始终通过 `verify_package_pair()` 检查 diff 字节范围。

---

## 7. `z52_gate` 运行时安全门控基础设施

- **代码洞与 RW 别名划分 (`z52patch/builder.py`, `firmware/z52_c120/symbols.py`)**：
  - `0x408D4000..0x40B7FFFF`（2.67 MB，上限 `CAVE_CODE_LIMIT = 0x40B80000`）：只读可执行代码与常量区，由 `CaveAllocator` 顺序对齐分配（加载器模式下前 176 KB 为常驻加载器，后 2.5 MB `0x40900000..0x40B7FFFF` 为 `WL.PATCH` 双视图 ROX 映射）。
  - `0x0A16580000..0x0A1659FFFF`（128 KB）：`WL.PATCH` `.data`/`.bss` 安全区（`WL_DATA_SAFE_LIMIT = 0x20000`）。
  - `0x0A165A0000..0x0A165DFFFF`（256 KB）：零堆共享 DRAM LUT 池（Photo Slots 1..8 + Video Slots 2..8 + 16 KB 读缓存与原子锁 `0x0A165DFFFC`）。
  - `0x0A165E0000..0x0A165EFFFF`（64 KB）：QEMU 虚拟 SD 邮箱区（`0x0A165E0000` `QSD1` 单文件邮箱；顶端 4 KB `0x0A165EF000` `QSD2` 多文件 VFS 目录）。
  - `0x40BF0000..0x40BFFFFF`（64 KB）：保留零区，其可读写别名 **`0x0A165F0000..0x0A165FFFFF`** 作为共享状态 RAM（其中前 60 KB 由 `z52_core_ram_t` + `RamAllocator` 分配，**顶端 4 KB `0x0A165FF000..0x0A165FFFFF` 强制保留给 `LOADER_RAM_VA`**）。
  - `0x41158498` `.text` 加载器拷贝边界：静态构建扩展到 **`0x40BF0000`**（加载器构建扩展到 **`0x40900000`**），确保冷启动拷贝覆盖全部代码但绝不覆写末尾 64 KB RW 状态页。
- **双字 SNOR 持久化 (`runtime/z52_persist.h`)**：
  - Word 1 (`item 0x0F0B`, `0x0A03EA2374`)：存储 `false_color`、`shutter_sound`、`nraw_opengate`、`log` 与旧版 LUT 迁移位；
  - Word 2 (`item 0x0F20`, `0x0A03EA23C8`)：以 `static inline` 实现（无需重刷加载器），存储 4-bit `photo_lut` (`0..8`) 与 4-bit `log_lut` (`0..8`)，均保留原厂低 8 位并带 `0xA000` 魔数与 CRC-8 校验。
- **状态机与挂载点 (`runtime/z52_gate.h`, `runtime/z52_gate.c`)**：
  - `0x41013668`（`BL 0x40F11720`）：稳态周期 RTOS 心跳轮询点（Live View 期间 ~140 Hz 稳定运行）。
  - `0x40E86A04`（`BL 0x40C8F574`）：早期启动初始化点。
  - 默认处于 `Z52_STATE_INERT (0)`（100% 等同原厂行为）；通过 `z52_is_armed()` / `z52_feature_enabled(bit)` 门控所有后续功能模块；`ever_armed` 为运行时已激活诊断锁存位（注：固件升级拒否钩子未接入实机更新器，切勿在补丁激活态直接执行官方升级，应先移除 `WL.PATCH` 或放置 `WL.SKIP`）。
  - 构建与 QEMU 实测：`python3 patch.py --preset full` / `--build-loader` + `--build-patch` 与 `python3 tools/z52_ctl.py [status|arm|disarm|persist-status|menu-status|vfs-stage|lut-status|log-lut-status|nraw-status|loader-status]`。
- **排障速查**：
  - **QEMU 运行 ~60 秒后自动退出（日志见 `family 1 route 3 kind 6` 第 5 字节 `01` 及 `Z63_POWER`）**：这是相机**自动待机定时器**超时休眠触发的正常关机；在相机菜单 **自定义设定 → c3 电源关闭延迟 → 待机定时器** 设为 **无限制** 即可（会持久化到 `snor_run.bin`）。
  - **QEMU 稳定性与显示后端**：已通过上述 Sector 2 防抖填充 + `mcu-pins=D13=1:G7=1:E9=1:C2=0` + SPI4 原子帧快照解决启动抖动（默认 MTTCG 实测 10/10 稳定启动；**切勿**改用单线程 TCG `-accel tcg,thread=single`）。WSLg 下如觉得 GTK 窗口响应偏慢，可在 `./qemu/run_z52.sh` 后附加 `-display sdl`。
  - **实时取景只有彩条没有 HUD 图标**：启动后默认处于无 HUD 视图或未唤醒状态，使用 `--wake-hud` 或通过 QMP 脉冲 `F8/F9/F10` 即可点亮完整拍摄 HUD。
  - **`clang` 找不到**：在 WSL 中安装 `sudo apt-get install -y clang`；`z52patch/linker.py` 自动调用 `clang --target=aarch64-none-elf`。
