# Nikon Z5 II (C1.20) EXPEED 7 ISP、DISP 色彩管线与 MMU 缓存逆向全纪录

> 本文档完整记录 **Nikon Z5 II (C1.20 / `eg2270_0120i0.bi`, 基址 `0x40160000`)** 上 EXPEED 7 硬件 ISP（`MIPU` / `MIPU_LV`）、显示直通色彩引擎（`DISP Direct Input / View Assist`）以及 AArch64 MMU 可缓存 DRAM 别名与 60-FPS NEON / Still JPEG 烘焙管线的反汇编铁证与三层解耦实现。
>
> 本文列出的所有虚拟地址、结构体偏移、硬件寄存器位宽及拟合精度均直接取自实机 ROM 反汇编与本仓库落地代码：
> - **Layer 1 目标地址定义**：`firmware/z52_c120/z52_isp_mipu_addrs.h`、`z52_disp_va_addrs.h`、`z52_mmu_addrs.h`、`fw_api.h`
> - **Layer 2 可复用硬件驱动**：`runtime/z52_isp_mipu.{h,c}`、`runtime/z52_disp_va.{h,c}`、`runtime/z52_mem.h`、`runtime/z52_lv_pipe.{h,c}`
> - **Layer 3 业务策略层**：`features/photo/photo_lut/`、`features/video/log/`、`features/video/log_lut/`、`features/display/false_color/`

---

## 目录

1. [EXPEED 7 ISP 架构与 `MIPU_LV` 逆向突破](#1-expeed-7-isp-架构与-mipu_lv-逆向突破)
2. [EXPEED 7 DISP Direct Input & View Assist 逆向全纪录](#2-expeed-7-disp-direct-input--view-assist-逆向全纪录)
3. [MMU 可缓存别名与 60-FPS NEON / JPEG 烘焙管线](#3-mmu-可缓存别名与-60-fps-neon--jpeg-烘焙管线)
4. [基于现有 ISP / DISP 逆向成果的可拓展方向](#4-基于现有-isp--disp-逆向成果的可拓展方向)

---

## 1. EXPEED 7 ISP 架构与 `MIPU_LV` 逆向突破

实现**拍照 3D LUT（Photo 3D LUT）**的核心工程难题在于：
- **取景（Photo LiveView）**必须达到 **0% CPU、60 FPS、零闪烁**，且完整支持暗部/高光分离色调（如 Cine Teal）与按色相调节（HSL）；
- **出片（Still Capture）**必须对拍照 ISP 保持 100% 原厂纯净，**绝不能在拍照 ISP 中重复叠算 LiveView 预览调色**（同时保证 RAW/NEF 零污染），再由前置硬件 JPEG 钩子在缓存 DRAM 上以精确 17³ 四面体 3D LUT 烘焙成片。

我们在 Z5 II C1.20 ROM 中对比了两条 EXPEED 7 硬件路径，最终验证并锁定了 **ISP `MIPU_LV` 独立取景管线**：

| 对比维度 | 方案 A：ISP `MIPU_LV` (`0x15140000`)（已采用） | 方案 B：DISP Direct Input Mode-0 (`0x402D9620`) |
|---|---|---|
| 硬件能力 | 线性 3×3 `M1` + **三通道独立 65 点 `RGB65`** + **32 扇区 `CPXS` HSL** | 单通道共享 Curve A + 3×3 矩阵 + 单通道共享 Curve B |
| 分离色调（如 Cine Teal） | 完整支持（R/G/B 独立 65 点曲线精确还原冷暖分离） | 不支持（单通道曲线无法独立拉扯暗部青/高光橙） |
| 按色相调节（HSL） | 完整支持（32 扇区 × 6 系数独立调色相/饱和/明度） | 不支持 |
| Still Capture / RAW 隔离 | 物理独立引擎（`0x15140000` vs `0x15100000`）+ 完全独立调用链 | 天然隔离（仅作用显示层） |
| CPU 开销 | **0% CPU**（仅切换槽位时单次拟合） | 0% CPU |

### 1.1 物理隔离证据与 LiveView / Still 调用链反汇编对照

在设备描述符表 `0x0A028086A8..0x0A028086FF` 中，EXPEED 7 为拍照与取景分配了**两套物理独立的 MIPU 硬件引擎**：

| 设备 ID | 引擎名称 | MMIO 基址 | DMA 参数缓冲 | 用途 |
|---|---|---|---|---|
| `0x1CF` | `MIPU`（Main） | `0x15100000` | `0x0A1B6A1B00` | 静态拍照（Still Capture）主 ISP |
| `0x1D0` | `MIPU_LV` | `0x15140000` | `0x0A1B6A8B00` | 实时取景（LiveView）专用 ISP |

在代码层面上，LiveView 与 Still Capture 的色彩参数构建调用链同样完全正交，**没有任何共享调用点**：

| 路径 | 阶段 | 调用函数 | BL 调用点 VA | 目标被调函数 VA | 下游分发与构建链 | 本项目是否 Hook |
|---|---|---|---|---|---|---|
| **LiveView 专用** | Stage 1（单管线） | `0x40E5F63C` | `0x40E5F74C` | `0x4102B80C` | `0x410EB474 -> 0x410EBBAC -> 0x410EE0A4` | **是**（Canonical Slot 49） |
| **LiveView 专用** | Stage 1（双管线） | `0x40E5F63C` | `0x40E5F724` | `0x4102B910` | `0x410EB478 -> 0x410EC08C -> 0x410F0498/E4` | **是**（Canonical Slot 50） |
| **LiveView 专用** | Stage 2（单管线） | `0x40E5F76C` | `0x40E5F8FC` | `0x4102BCFC` | `0x410EB484 -> 0x410EC578 -> 0x410F328C` | **是**（Canonical Slot 51） |
| **LiveView 专用** | Stage 2（双管线） | `0x40E5F76C` | `0x40E5F8E0` | `0x4102BE14` | `0x410EB488 -> 0x410EC64C -> 0x410F75A8/817C` | **是**（Canonical Slot 52） |
| **Still Capture** | Stage 1 | 拍照管线 | `0x40E62114` / `0x40E7538C` | `0x4102C9D4` | `0x410EB480 -> 0x410EC220` | **严禁触碰** |
| **Still Capture** | Stage 2 | 拍照管线 | `0x40E622B4` / `0x40E75544` | `0x4102CC88` | `0x410EB48C -> 0x410EC778` | **严禁触碰** |

> **AAPCS64 可重入指针传递验证**：反汇编确认上述 4 个 LiveView 被调函数（`0x4102B80C`、`0x4102B910`、`0x4102BCFC`、`0x4102BE14`）均**仅接收 `(x0, x1)` 两个参数**（`x1` 指向栈上输出结构体指针数组），且 `z52patch/hooks.py` 的标准 BL 跳板在 `orig_sym` 返回后仅覆写 `regs[0..1]`、保留栈帧中的 `regs[2..7]`。因此我们的 `before` 回调从 `x1` 提取输出结构体指针并暂存到 `regs[6..7]`，`after` 回调在原厂计算完成后直接从 `regs[6..7]` 取出指针进行叠加——100% 线程安全、零全局静态变量。

### 1.2 `MIPU_LV` 硬件色彩管线数据结构与上传标志位

通过反汇编硬件描述符上传函数 `0x40E4DFAC..0x40E4E258`（Stage 1）与 `0x40E4FBCC..0x40E50054`（Stage 2），确认 EXPEED 7 `MIPU_LV` 参数块完整内存布局如下：

#### Stage 1 输出结构体（`out_s1`，每帧随 AWB/CCM 无条件重写）
- **单管线 / 双管线 A**：`out_s1 = *(u64*)(x1 + 0x08)`，色彩子块 `s1_col = out_s1 + 0x01D8`
- **双管线 B**：`out_s1_b = *(u64*)(x1 + 0x10)`，色彩子块 `s1_col = out_s1_b + 0x0014`

| `s1_col` 偏移 | 名称 | 类型与定点格式 | 说明 |
|---|---|---|---|
| `+0x0012` | **`M1`** | `int16_t[9]`（Q10，1.0 = 1024） | 线性 RGB 3×3 色彩矩阵；硬件/色度平衡要求**每行之和严格等于 1024** |
| `+0x0070` | **`M2`** | `int16_t[9]`（Q9，1.0 = 512） | 后 Gamma RGB -> YCbCr 3×3 转换矩阵 |

#### Stage 2 输出结构体（`out_s2`，按需脏标志上传，在 LV 启动 `0x40E5EE58`、刷新 `0x40E60420`、恢复 `0x40E6551C` 时调用）
- **单管线 / 双管线 A**：`out_s2 = *(u64*)(x1 + 0x00)`，色彩子块 `s2_col = out_s2 + 0x0794`，22 字节脏标志数组 `s2_flg = out_s2 + 0x3C6D`
- **双管线 B**：`out_s2_b = *(u64*)(x1 + 0x08)`，色彩子块 `s2_col = out_s2_b + 0x0000`，22 字节脏标志数组 `s2_flg = out_s2_b + 0x34D0`

| `s2_col` 偏移 | 名称 | 类型与范围 | `s2_flg` 脏标志索引 | 作用说明 |
|---|---|---|---|---|
| `+0x0040` | `CPXS.a` | `int16_t[32]`（Q8，恒等 `256`） | `[0x01]` | 32 扇区 `Cb -> Cb` 系数 |
| `+0x00C0` | `CPXS.b` | `int16_t[32]`（Q8，恒等 `0`） | `[0x03]` | 32 扇区 `Cr -> Cb` 系数 |
| `+0x0140` | `CPXS.c` | `int16_t[32]`（Q8，恒等 `0`） | `[0x05]` | 32 扇区 `Cb -> Cr` 系数 |
| `+0x01C0` | `CPXS.d` | `int16_t[32]`（Q8，恒等 `256`） | `[0x07]` | 32 扇区 `Cr -> Cr` 系数 |
| `+0x0240` | `CPXS.e` | `int16_t[32]`（Q8，恒等 `0`） | `[0x09]` | 32 扇区 `Cb -> dY` 亮度偏移 |
| `+0x02C0` | `CPXS.f` | `int16_t[32]`（Q8，恒等 `0`） | `[0x0B]` | 32 扇区 `Cr -> dY` 亮度偏移 |
| `+0x09DE` | `RGB65[R]` | `uint16_t[65]`（12-bit `0..4095`） | `[0x0E]` (14) | 后 Gamma 红色 65 点曲线（原厂恒等表 `0x0A029C8D28`） |
| `+0x0A60` | `RGB65[G]` | `uint16_t[65]`（12-bit `0..4095`） | `[0x0F]` (15) | 后 Gamma 绿色 65 点曲线（步长 `0x82` = 130 B） |
| `+0x0AE2` | `RGB65[B]` | `uint16_t[65]`（12-bit `0..4095`） | `[0x10]` (16) | 后 Gamma 蓝色 65 点曲线 |

> **EXPEED 7 vs EXPEED 6 (Z30) `CPXS` 扇区顺序关键差异**：通过导出 Z5 II ROM 中全部 3 组原厂 `CPXS` `.data` 表（`0x0A029CBF20`、`0x0A029CC0A0`、`0x0A029CF0A0`）并在 `0x410F57BC..F8` 核对读写顺序，证实 `sec[15] == sec[16]` 且 `sec[23] == sec[24]`——**EXPEED 7 的 32 扇区按 `Cb/Cr` 平面圆周单调递增（`s = 0..31`，中心角 `(s + 0.5) * 11.25°`）**，不再使用 EXPEED 6/Z30 的象限位翻转索引 `(Cr>=0)<<4 | (Cb>=0)<<3 | sub`。

#### N-Log 视频录影 ISP `.data` 静态色彩表（Multi-Log `features/video/log/log.c` 使用）

与拍照 LiveView 的动态 `MIPU_LV` 钩子互补，视频录影的 Multi-Log（N-Log / S-Log3 / Log3G10）直接覆盖 EXPEED 7 录影 ISP 的 5 张 `.data` 静态色彩表（定义于 `firmware/z52_c120/fw_api.h`）：

| 常量名 | `.data` VA | 布局与尺寸 | 用途 |
|---|---|---|---|
| `FW_DATA_M1_NLOG_VA` | `0x0A029C68E2` | `9 × int16_t`（Q10，18 B） | N-Log 线性 RGB 3×3 色彩矩阵（切换 S-Gamut3.Cine / REDWideGamutRGB） |
| `FW_DATA_RGB15_NLOG_VA` | `0x0A029C6E84` | `3 × 229 × uint16_t`（每通道步长 `0x1CA` = 458 B） | 15-bit 线性转 Log 主曲线（R/G/B 三通道，写入 S-Log3 / Log3G10） |
| `FW_DATA_NLG12_NLOG_VA` | `0x0A029C82C0` | `229 × uint16_t`（458 B） | 12-bit N-RAW/N-Log 辅助 Log 编码表 |
| `FW_DATA_M2_NLOG_VA` | `0x0A029CB52E` | `9 × int16_t`（Q9，18 B） | 后 Log RGB -> YCbCr 矩阵（覆盖为 BT.709） |
| `FW_DATA_CPXS_VA` | `0x0A029CBF20` | `32 × 6 × int16_t`（Q8，384 B） | N-Log 录影 32 扇区色度微调矩阵（切换自定义 Log 时置恒等） |

### 1.3 机内 `.ZLUT -> (M1, RGB65, CPXS)` 拟合算法与实测精度

`runtime/z52_isp_mipu.c` 实现了一套**零 `libm`、零堆分配、纯只读 `.rodata`**（内置 65 点 IEC 61966-2-1 sRGB EOTF 查表与 32 扇区 `cos`/`sin` 查表）的机内 17³ `.ZLUT` 实时拟合器 `z52_isp_mipu_fit_zlut()`，仅在用户切换 LUT 槽位或重载 SD 卡文件时执行一次：

1. **中性轴 `RGB65` 提取与单色/调色单色检测**：
   - 在 `Cb=128, Cr=128` 上按 65 个均匀节点求值 `.ZLUT`，转 sRGB 后直接量化为 `3 × 65` 的 12-bit `RGB65`（`0..4095`）。
   - 采样 6 个域内饱和三原色/补色点，将输出 `(Cb, Cr)` 与同输出亮度 `oy` 处中性轴的 `(Cb, Cr)` 比对；若最大色度扩散 `<= 5 LSB`，则判定为单色或调色单色（同时精准覆盖纯黑白、硒调色 `B&W High` 与棕褐 `Sepia`）。
2. **线性 3×3 `M1` CMAT 拟合（Q10，严格行和 = 1024）**：
   - **单色/调色单色**：三行均设为 BT.601 线性亮度投影 `[306, 601, 117]`（和为 `1024`），在进入 `RGB65` 前彻底消除原图色相，再由 `RGB65` 绘制精确的对比度 S 曲线与硒/棕褐调色。
   - **彩色 LUT**：在 5×5×5 域内 sRGB 网格上先扣除当前亮度对应的中性分离色调偏移，再用三通道平均亮度曲线 `avg_curve` 求逆（防止分离色调的亮度耦合拉爆矩阵），跳过曲线饱和端点（`<= 0.03` 或 `>= 0.97`），对每行求解带岭回归（`reg = 0.35`）的闭式约束 2×2 最小二乘（`m_i2 = 1 - m_i0 - m_i1`），量化后将舍入余量补回对角项确保 `row_sum == 1024`。
3. **32 扇区 `CPXS` HSL 残差拟合（Q8）**：
   - **单色/调色单色**：输出纯恒等 `[256, 0, 0, 256, 0, 0]`（保留 `RGB65` 绘出的硒/棕褐调色，不被原厂 Vivid/Standard 饱和度二次扭曲）。
   - **彩色 LUT**：在 7×7×7 域内 sRGB 网格上前向模拟 `M1 -> OETF -> RGB65 -> YCbCr`，跳过近中性点（`u² + v² < 100`），通过 32 次点积 `argmax(u_m*cos32[s] + v_m*sin32[s])` 将每个样本**精准归类到硬件实际命中的后级扇区 `s`**；在每个扇区内求解条件数绝对稳定的 **2D 相似变换 `(p, q)`**（`a = d = p` 饱和度，`b = -q, c = +q` 色相旋转）与径向亮度偏移 `k_y`（`e = k_y*cos, f = k_y*sin`），并做 2 轮环形 `(1, 2, 1)/4` 平滑确保 360° 过渡无断层。
4. **分离色调 `RGB65` 后级 `CPXS` 预补偿**：
   - 对于重度分离色调 LUT（如 Cine Teal），中性灰经 `RGB65` 后已带微弱青/橙色度，若直接进入 `CPXS` 会被二次放大。拟合器末尾对 65 个中性灰节点运行 5 轮阻尼固定点迭代（步长 `0.65`），使 `CPXS(RGB65(k))` 精确回归 `.ZLUT` 中性轴目标值。

#### 宿主机全 17³ 立方体（4,913 点）前向硬件模型实测精度

| 测试 LUT | `mono` 判定 | 拟合 `M1` (Q10, 每行和=1024) | 全立方体 MAE (/255) | 全立方体 RMS (/255) | 中性灰最大误差 `gray_max` (/255) |
|---|---|---|---|---|---|
| **Identity（恒等）** | `0` | `[1020, 2, 2; -1, 1026, -1; 4, 2, 1018]` | **0.82** | **1.16** | **0.03** |
| **Kodak Warm（槽位 2）** | `0` | `[1119, -82, -13; -57, 1116, -35; -43, -76, 1143]` | **5.21** | **7.97** | **0.78** |
| **Cine Teal（槽位 1）** | `0` | `[1124, -92, -8; -96, 1175, -55; -82, -85, 1191]` | **9.11** | **13.32** | **3.97** |
| **B&W High（槽位 3）** | `1` | `[306, 601, 117]` × 3 | 19.68 *(注)* | 26.24 *(注)* | **0.03** |

> *注*：`B&W High` 的原定义在 sRGB 空间计算灰度且含硒调色，而 EXPEED 7 `M1` 在物理线性光空间投影，因此纯饱和立方体顶角存在线性-伽马亮度转换差，但**中性阶调与硒调色精确度达 `0.03 / 255`**，实拍画面观感更接近真实线性光黑白胶片；实际拍照 JPEG 成片仍由 Path B 精确 17³ 3D LUT 烘焙，确保 100% 像素级保真。

#### 0% CPU 零叠算与无痕还原机制
- 状态区 `z52_isp_mipu_ram_t`（2,560 B）独立驻留于 `Z52_RAM_ISP_MIPU_VA = Z52_STATE_RAM_VA + 0xD000`（4 KB 保留槽）。
- `PhotoLutFeature` 始终保持 `lv->photo_lut_va = 0ULL`（彻底绕过 CPU LiveView 渲染，OSD 绘制次数为 0）。
- **Stage 1**：每次 `after` 回调将 `M_lut` 左乘原厂新算出的 `M_stock`（`round(M_lut * M_stock / 1024)`，保持精确行和 `1024`），保留原厂 AWB 白平衡与传感器色彩校准。
- **Stage 2**：只要原厂置位脏标志即自动快照 `stock_rgb65` 与 `stock_cpxs` 到对应管线槽（`pipe[0..1]`）；仅当原厂重写或 `grade_gen` 变化时才写入合成表并置位 `s2_flg[0x01,0x03,0x05,0x07,0x09,0x0B,0x0E,0x0F,0x10]`（无变化帧 0 次总线上传）；当关闭 Photo LUT 或切换到视频模式（`FW_SHOOT_MODE_VA != 0`）时，自动用快照还原原厂 `RGB65`/`CPXS` 并触发单次脏标志上传。

---

## 2. EXPEED 7 DISP Direct Input & View Assist 逆向全纪录

在视频模式下（包含 N-Log / S-Log3 / Log3G10 以及常规 SDR 视频），EXPEED 7 的显示控制器（`DISP0` EVF `0x15480000` / `DISP1` LCD `0x15484000`）自带一条完整的**四级硬件色彩变换管线（Direct Input Color Engine / View Assist）**。驱动这条硬件管线可以让 **Video Log LUT（全部 8 槽位）与 Multi-Log 监看达到真正的 0% CPU、60 FPS、零录影污染**。

### 2.1 四级硬件色彩管线反汇编剖析

反汇编显示提交配置链（调用者 `0x402D5D30` / `0x402DDEDC` -> `0x402D9B60`、`0x402D9620`、`0x402D9774`）证实四级硬件处理顺序如下：

```
  NV12/NV16 YCbCr
        │
        ▼  [Stage 0] 0x402D9B60: BT.601 Full-Range YCbCr -> RGB 3×3 (Q12, 表 @ 0x0A02810A84)
        │
        ▼  [Stage 1] 0x402D9774 -> 0x402B6314: Curve A (128 B 共享单通道分段线性曲线)
        │            33 × u16 Y [0..8192] (14-bit 掩码, 标称 13-bit) + 31 × u16 X [32..992]
        │            (原厂默认 = 精确 sRGB EOTF)
        │
        ▼  [Stage 2] 0x402D9620 -> 0x402B32F0 (w1=1, w2=2 -> MMIO +0x548..+0x55F):
        │            3×3 色彩矩阵 (24 B): [enB(u8), enA(u8), 9 × int16_t Q10, 1, 0, 0, 0]
        │            *** 硬件寄存器位宽约束 (0x402B350C) ***:
        │            每个矩阵系数经 `& 0xFFF` 写入 12-bit 有符号二补码 Q10，
        │            严格合法范围 [-2048 .. +2047] (-2.0 .. +1.999)！越界会位回绕！
        │
        ▼  [Stage 3] 0x402D9774 -> 0x402B61E8 (使能位 0x402B3748 -> MMIO +0x540):
                     Curve B (128 B 共享单通道分段线性曲线)
                     33 × u16 Y [0..8190] + 31 × u16 X [2..7680] (非均匀对数加密暗部节点)
        │
        ▼  EVF OLED / LCD 面板输出
```

### 2.2 ROM 指针表、Mode-1 / Mode-0 `.data` 布局与 EVF OLED 校准规律

ROM 中内置的指针索引表地址：`0x4167EB80`（Playback）、`0x4167EB90`（Mode-0 MAT）、`0x4167EBD0`（Mode-1 MAT）、`0x4167EC50`/`0x4167EC90`（Mode-0 CurA/B）、`0x4167ECD0`/`0x4167ECF0`（Mode-1 CurA/B）。驱动根据模式标志 `(m1, m0, IX, variant)` 选择对应的可写 `.data` 表：

- **Mode-1（`m1=1`：N-Log / Multi-Log View Assist，`g14=ON` 时激活）**：

| 显示端 / 色彩索引 `IX` | Curve A (128 B) | 3×3 Matrix (24 B) | Curve B (128 B) |
|---|---|---|---|
| `IX=0` LCD | `0x0A02810F38` | `0x0A02810BA0` | `0x0A02811938` |
| `IX=0` EVF | `0x0A02810FB8` | `0x0A02810BB8` | `0x0A028119B8` |
| `IX=1` LCD（暖屏/红屏） | `0x0A02811438` | `0x0A02810CA8` | `0x0A02811E38` |
| `IX=1` EVF（暖屏/红屏） | `0x0A028114B8` | `0x0A02810CC0` | `0x0A02811EB8` |

- **Mode-0（`m1=0, m0=0, IX=0`：Video SDR 常规色彩模式）**：

| 显示端 | Curve A (128 B) | 3×3 Matrix (24 B) | Curve B (128 B) |
|---|---|---|---|
| LCD | `0x0A02810D38` | `0x0A02810B40` *(原厂 `enB=0, enA=0`, 恒等)* | `0x0A02811738` |
| EVF | `0x0A02810DB8` | `0x0A02810B58` *(原厂 `enB=1, enA=1`, EVF 校准矩阵)* | `0x0A028117B8` |

> **关键发现 1 — Mode-0 激活开关**：原厂 LCD Mode-0 矩阵（`0x0A02810B40`）头部两字节为 `enB=0, enA=0`（旁路 Curve A 与 Curve B）。将其置为 `enB=1, enA=1` 后，EXPEED 7 立即在常规 SDR 视频取景中启用完整的 **Curve A + 3×3 + Curve B** 硬件调色！
>
> **关键发现 2 — EVF OLED 面板色域与伽马校准**：解析 `MAT_M0[1]`（`0x0A02810B58`）与 `CRB_M0[1]`（`0x0A028117B8`）发现，尼康在 DISP 末级内嵌了精确的 EVF OLED 面板色域校正矩阵（`M_evf * M0_1` 与 `MAT_M0[3]` 吻合至 `±1 LSB Q10`）：
> ```
> M_evf = [  892,  123,    9 ] / 1024
>         [    6, 1041,  -23 ] / 1024
>         [    6,  -19, 1037 ] / 1024
> ```
> 因此在生成 EVF 端硬件矩阵与 Curve B 时，必须分别左乘 `M_evf` 并复合 EVF OLED 伽马曲线，保证 LCD 与 EVF 观感完全一致。

#### 运行时状态字与原子 VSYNC 刷新机制
- **缓存失效字节 `CB`**：位于 `FW_VA_CB_WORD_VA`（`0x0A02F8DFA0`）的字节 1（**`0x0A02F8DFA1`**）。将 `CB` 原子置为 `0xFF`（带 `dmb ishst` 屏障）后，显示驱动在下一个 VSYNC 立即重新加载上述 `.data` 表到 DISP0/DISP1 MMIO，实现**无撕裂、零闪烁即时切换**。
- **相关运行时状态**：当前显示色温索引 `FW_VA_IX_VA`（`0x0A02F8DF9E`）、当前活跃显示端 `FW_VA_VARIANT_VA`（`0x0A028104C4`: 0=LCD, 1=EVF）、Custom Setting g14 View Assist 开关 `FW_VA_G14_ITEM_VA`（`0x0A03EA4F14`），以及各视频格式色调模式（`0x0A03EA243C` H.265 MP4 / `0x0A03EA2440` H.265 MOV / `0x0A03EA2588` N-RAW / `0x0A03EA258C` RAW2，`2 == N-Log`）。

### 2.3 `runtime/z52_disp_va` 仲裁机制与 17³ `.ZLUT` 硬件拟合精度

Layer-2 驱动 `runtime/z52_disp_va.{h,c}` 独占 4 KB 状态槽 `Z52_RAM_DISP_VA_VA = Z52_STATE_RAM_VA + 0xE000`（与 `+0xD000` 的 `ISP_MIPU` 和 `+0xF000` 的 `LOADER` 完全隔离），彻底解耦 `features/video/log`（Multi-Log）与 `features/video/log_lut`（Video 3D LUT）：

1. **Mode-1 双层优先级仲裁（基线层 vs 自定义覆盖层）**：
   - `log.c` 通过 `z52_disp_va_set_m1_baseline()` 注册当前 Log 基线（原厂 N-Log / S-Log3 / Log3G10）；
   - `z52_log_lut.c` 通过 `z52_disp_va_set_m1_custom()` 接管 Mode-1 自定义 3D LUT 监看。若期间用户切换 Log 曲线，驱动仅更新内部基线指针而不破坏正在显示的自定义 LUT；当自定义 LUT 关闭（`clear_m1_custom`）或切回槽位 1 时，硬件自动无缝还原当前 Log 基线。
2. **Mode-0 归属仲裁**：通过 `m0_owner`（`VIDEO_SDR=1` / `PHOTO_LV=2`）管理所有权，释放时严格恢复原厂 `k_z52_va_mat_m0_{lcd,evf}_stock`（LCD `enB=0, enA=0`；EVF OLED 原厂校准表）。
3. **机内 17³ `.ZLUT -> (Curve A, 3×3 Q10, Curve B)` 拟合器 (`z52_disp_va_fit_zlut`)**：
   - 自动遍历 4 组预计算 Curve A 候选廓线（0=线性恒等、1=原厂 sRGB EOTF、2=指数 Log `(10^(2u)-1)/99`、3=陡峭 Log `(10^(3u)-1)/999`），求解带 12-bit `[-2048..+2047]` 钳位约束的 3×3 矩阵与 33 节点 Curve B，择优选择 RMSE 最低方案并生成 LCD + EVF 双端完整 448 B 硬件包（`z52_va_bundle_t`），缓存于对应 16 KB LUT 槽位未使用的尾部偏移 `+0x3C00`（魔数 `"VAFT"` + CRC32 校验，切换零延迟）。
   - **宿主机 14 组实测 LUT 拟合精度（0 次 12-bit 溢出）**：
     - `Slot 1 N-Log->Rec.709`：**2.09 / 255**（中性轴 `0.18`）
     - `B&W High`：**1.72 / 255**；`Vid MonoHi`：**1.35 / 255**；`Vid SwapRB`：**1.60 / 255**；`Vid Invert`：**2.46 / 255**
     - `Kodak Warm`：**2.88 / 255**；`Cine Warm/Teal/Green/Magenta`：**5.17 – 6.38 / 255**；`Log->WarmFilm`：**6.54 / 255**（中性轴 `3.60`）

---

## 3. MMU 可缓存别名与 60-FPS NEON / JPEG 烘焙管线

### 3.1 `MAIR_EL1` 与 `dumps/pt_head.bin` 实机页表映射铁证

此前实机上 **False Color 卡顿（~80–150 ms/帧）** 与 **拍照 JPEG 3D LUT 烘焙缓慢（数秒快门延迟）** 的共同根因，经解析实机转储 `dumps/pt_head.bin`、`dumps/page_tables.bin` 与引导处 `MAIR_EL1 @ 0x401606D0` 后被彻底定位：

- **`MAIR_EL1 = 0x00000044ffbb0400`**：
  - **`AttrIndx = 3` (`0xFF`)**：Normal Memory，**Inner & Outer Write-Back Read/Write-Allocate（全速缓存）**
  - **`AttrIndx = 4` (`0x44`)**：Normal Memory，**Inner & Outer Non-Cacheable（无缓存，每次字节读写直达外部 DRAM 总线！）**

实机 AArch64 L1/L2 页表映射如下（常量定义于 `firmware/z52_c120/z52_mmu_addrs.h`）：

| 物理内存区域 | L1 表项 | 虚拟地址范围 | 物理地址范围 | 内存属性 | 缓存别名关系 |
|---|---|---|---|---|---|
| **Image Bank DRAM**（3 GiB `BUFFER_EXT`） | `L1[32]` | `0x08_0000_0000 .. 0x08_3FFF_FFFF` | — | **UNMAPPED** | 严禁访问 |
| **Image Bank DRAM**（DMA 默认地址） | `L1[33..35]` | `0x08_4000_0000 .. 0x08_FFFF_FFFF` | `0x08_4000_0000 .. 0x08_FFFF_FFFF` | **Non-Cacheable (`AttrIndx=4`)** | 慢速非缓存直连 |
| **Image Bank DRAM**（高 1G 空洞） | `L1[36..39]` | `0x09_0000_0000 .. 0x09_FFFF_FFFF` | — | **UNMAPPED** | 严禁访问 |
| **Image Bank DRAM**（**高速缓存别名**） | `L1[49..51]` | **`0x0C_4000_0000 .. 0x0C_FFFF_FFFF`** | `0x08_4000_0000 .. 0x08_FFFF_FFFF` | **Write-Back Cacheable (`AttrIndx=3`)** | **`PA + 0x4_0000_0000`** |
| **System DRAM**（1 GiB OS/固件） | `L1[40]` | `0x0A_0000_0000 .. 0x0A_3FFF_FFFF` | `0x0A_0000_0000 .. 0x0A_3FFF_FFFF` | L2 混合（`0x0A_1940_0000..0x0A_3FFF_FFFF` 为 NC） | 帧缓冲落入 NC 段 |
| **System DRAM**（**全段高速缓存别名**） | `L1[56]` | **`0x0E_0000_0000 .. 0x0E_3FFF_FFFF`** | `0x0A_0000_0000 .. 0x0A_3FFF_FFFF` | **Write-Back Cacheable (`AttrIndx=3`, 平坦 1 GiB)** | **`PA + 0x4_0000_0000`** |

> **关键发现**：ROM 自身的地址转换函数 `0x41156444` / `0x4115645C` 同样使用固定的 `+0x4_0000_0000` 偏移在非缓存物理地址与 Write-Back 缓存别名间互转。旧版 `photo_lut.c::bus_to_dram_any()` 误将 `0x0C..` 减去 `0x4_0000_0000` 退回非缓存 `0x08..`，导致所有像素读写承受约 **30–50× 延迟惩罚**（且 QEMU 不模拟非缓存总线延迟，故仅在真机暴露）。

Layer-2 纯头文件原语 `runtime/z52_mem.h` 统一封装了边界校验与缓存一致性维护：
- `z52_mem_to_pa(addr, len)` / `z52_mem_to_cacheable(addr, len)`：同时接受 `0x0840..`/`0x0C40..` 与 `0x0A00..`/`0x0E00..`，严格拒绝未映射空洞（`0x0800..0x083F`、`0x0900..0x09FF`、`0x0A40..0x0BFF`、`0x0C00..0x0C3F`、`0x0D00..0x0DFF`、`0x0E40..0x0FFF`）及整数溢出，返回保证可缓存的 `0x0C40..` 或 `0x0E00..` VA。
- **DMA 读取前**：调用 `z52_mem_dcache_inv(va, len)`——对首尾非 64B 对齐边缘缓存行执行 **`dc civac`**（避免误丢相邻脏数据），对所有完整内部 64B 缓存行执行 **`dc ivac`**，末尾加 **`dsb sy`**。
- **CPU 写入后、DMA 读出前**：调用 `z52_mem_dcache_clean()`（`dc cvac`）或 `z52_mem_dcache_clean_inv()`（`dc civac` + `dsb sy`）刷新至 PoC。

### 3.2 `0x402D9094` LiveView 格式表、裁剪框与 60-FPS NEON 伪色管线

对于无法用单调 3×3/1D 曲线表达的非单调离散伪色映射（False Color：ARRI / SmallHD IRE 伪色带），`runtime/z52_lv_pipe.{h,c}` 挂载于 LiveView 显示驱动帧提交钩子 **`0x402D5C28 -> BL 0x402D9094`（`stage="before"`）**，在硬件扫描输出前就地处理显示缓冲：

1. **帧描述符（`x0`）与格式查找表 `0x416808E0` 严格校验**：
   - `*(u32*)(x0 + 0x000)` 为格式索引，`*(u64*)(x0 + 0x108)` 为 Y 平面基址，`*(u64*)(x0 + 0x110)` 为 UV 平面基址。
   - 经反汇编 `0x402D9094` 查表 `0x416808E0` 证实：
     - **`fmt == 3`** -> DISP `+0x200 = 3`（**8-bit NV16 4:2:2**，合法）
     - **`fmt == 4`** -> DISP `+0x200 = 4`（**8-bit NV12 4:2:0**，合法）
     - **`fmt == 5`** -> DISP `+0x200 = 7`（**10-bit NV12**，非 8-bit 布局！必须严格跳过，防止花屏）
2. **显示驱动结构体 `0x0A02F8DE40` 精确裁剪框（Crop Bounds）**：
   - `0x0A02F8E13C` (`u32`)：`buf_w | (buf_h << 16)`
   - `0x0A02F8E140` / `0x0A02F8E142` (`u16`)：`y_stride` / `uv_stride`（64B 对齐）
   - `0x0A02F8E144..0x0A02F8E14A`：`crop_x0` (`u16`, 偶数，对应 DISP `+0x274`)、`crop_y0` (`int16_t`)、`crop_x1`、`crop_y1`；仅遍历有效裁剪区 `[crop_x0..crop_x1) × [crop_y0..crop_y1)`，避免越界改写 OpenGate / 比例切换时的黑边或邻接缓冲。
3. **AArch64 NEON `vqtbl4q_u8` / `vqtbx4q_u8` 60-FPS 内核**：
   - 将打包的 `u32[256]` 伪色表懒展开为 3 张 64B 对齐的 256B 平面表（`fc_y`、`fc_cb`、`fc_cr`，常驻 L1D 缓存）。
   - 主循环每次迭代处理 **64 水平像素（32 对 CbCr）**：4 次 64B 分块查表（`vqtbl4q_u8` + 3×`vqtbx4q_u8`），寄存器占用严格控制在 `<= 15` 个 NEON 寄存器实现**零栈溢出**；配合 WB 缓存别名 `0x0C/0x0E`，单帧耗时仅约 **1.0–1.5 ms（Cortex-A53）**，轻松跑满 60 FPS。
   - 关闭 False Color 时入口仅约 3 条指令即返回（0% 开销）。
4. **4 槽 FNV-1a 双重上色防护环 (`z52_lv_pipe_cache_t`, 33,024 B)**：
   - 覆盖 RSZ 3/4 缓冲环与 EVF+LCD 双端重复提交场景：记录最近 4 帧的规范物理地址 `(y_pa, uv_pa)`、活跃裁剪区以及 8 点（2 行 × 4 列）处理前/后 Y+UV FNV-1a 指纹（`pre_fp` / `post_fp`）；若同一缓冲被再次提交且指纹等于 `post_fp`，立即安全跳过，彻底杜绝闪烁与二次误涂。

### 3.3 拍照 Still JPEG 缓存加速与四面体 17³ 烘焙管线

静态拍照时，`features/photo/photo_lut/photo_lut.c` 挂载硬件 JPEG 编码启动点 **`0x40C9C89C` / `0x40C9C8E4 -> BL 0x40C0D800`（`stage="before"`）**，通过 `regs[0]` 描述符解析活跃编码器（`FW_JPEG0_MMIO = 0x15E20000` 或 `FW_JPEG1_MMIO = 0x15E21000`）：

- **编码格式确认**：校验 `JPEG_R_MODE (+0x0000) & 0xFF == 0x31`（Full-range BT.601 **NV16 4:2:2**，交错色度字节序 **`[Cb, Cr]`**），读取宽/高（`+0x0418/+0x041C`）、步长（`+0x0410/+0x0414`）及总线基址（`(+0x0430/+0x0434) << 4`）。
- **WB 缓存映射 + DMA 同步**：使用 `z52_mem_to_cacheable()` 将 DMA 地址统一映射到 **`0x0C40..0x0CFF` / `0x0E00..0x0E3F`**（移除原像素指针上的 `volatile` 修饰以释放编译器优化），读取前对 Y/UV 执行 `z52_mem_dcache_inv()`，写入后执行 `z52_mem_dcache_clean_inv()`。
- **4 顶点四面体 17³ 插值 (`photo_lut_tetra_17`)**：
  - 每次循环处理 1 对 NV16 像素（共享同一组 `[Cb, Cr]`），将 `(cbi, cri, cbf, crf)` 的格点与偏移计算外提至像素对级别；
  - 用 6 单纯形（Simplex）分枝的 **4 顶点四面体插值** 替代 8 顶点三线性插值，内存访存与乘加数直接减半，且在斜向灰阶与色相过渡上更平滑；
  - 宿主机实测对 Cine Teal 64×64 色图与 8 顶点三线性基准比对：**`MAE = 0.12 / 255`、`max = 2 / 255`**，实机叠加 WB 缓存映射后较非缓存 `0x08..` 提速 **30–50×**，消除快门延迟；配合去重 TTL 防止主图/预览多通道重复触发，并严格门控在拍照非回放态（`shoot_mode == 0 && disp_state != 2 && disp_state != 3`）。

---

## 4. 基于现有 ISP / DISP 逆向成果的可拓展方向

本轮改造将底层硬件能力完全沉淀为可复用的 Layer-2 驱动，并划定了清晰无冲突的 64 KB State RAM 尾部分区（`+0xD000` `ISP_MIPU` 4 KB、`+0xE000` `DISP_VA` 4 KB、`+0xF000` `LOADER` 4 KB，业务 Feature Arena 严格限定于 `< +0xD000`）。基于已验证的硬件引擎，未来可直接拓展以下高价值功能：

| 拓展方向 | 依赖的已验证 Layer-2 能力 | 核心原理与优势 | 工程边界 / 注意事项 |
|---|---|---|---|
| **1. 拍照高级自定义 Picture Control（暗部/高光曲线 + 32 扇区 HSL）** | `runtime/z52_isp_mipu` + Still `MIPU` (`0x4102C9D4`/`0x4102CC88`) | 直接将 `M1` + `RGB65` + 32 扇区 `CPXS` 暴露为机内微调参数，实现超越原厂灵活度的胶片曲线与单色温控 | 若需同步直出 JPEG 且不想走 CPU 3D LUT 烘焙，可选择性接入 Still `MIPU` 站点；需与 Photo 3D LUT 互斥防止叠算 |
| **2. 硬件黑白滤镜（红/橙/黄/绿滤镜）与暗房调色** | `runtime/z52_isp_mipu` | 通过 `M1` 线性 RGB 通道权重（如红滤镜 `[820, 180, 24]`）模拟物理光学彩色滤镜压暗蓝天/提亮肤色，配合 `RGB65` 叠加硒/金/棕褐/蓝晒调色 | 0% CPU 实时预览；若同时导出对应 `.ZLUT` 给 Path B，可实现所见即所得的高保真黑白 JPEG |
| **3. Anamorphic 变宽监看 / HDR PQ & HLG 硬件监看转换** | `runtime/z52_disp_va` | 利用 `DISP Direct Input` Mode-0/Mode-1 的 Curve A（支持 PQ/HLG EOTF 逼近）+ 3×3 色域矩阵（BT.2020 -> sRGB/EVF OLED）+ Curve B，实现 0% CPU HDR 转 SDR 监看 | 受限于 12-bit Q10 矩阵范围 `[-2048..+2047]` 与单通道 Curve A/B，复杂色域映射需做软压缩钳位 |
| **4. 60-FPS 实时矢量示波器 / RGB 波形图 / 斑马纹** | `runtime/z52_mem.h` + `runtime/z52_lv_pipe.c` | 在 `0x402D5C28` 钩子中通过 `0x0C/0x0E` WB 缓存别名用 AArch64 NEON 以 1/4 下采样极速扫描 Y/Cb/Cr（`< 0.4 ms/帧`），绘制硬件无关的斑马纹或直方图/波形叠加 | 斑马纹可直接就地改写高光像素；独立图形叠加可写入 OSD Alpha 层并注意与 `z52_osd` 协调 |
| **5. 拍照模式实时 False Color 曝光辅助** | `runtime/z52_lv_pipe.c` + `runtime/z52_mem.h` | 目前 `z52_lv_pipe_submit_before()` 仅对 `shoot_mode == 1`（视频）开放；解除拍照模式门控并复用同一 NEON 管线与 `fmt=3/4` 校验，即可为静态摄影提供 60-FPS 精准 IRE 伪色测光 | 需在半按快门/拍照释放瞬间检测 `disp_state`，且绝不影响 Still Capture ISP 或 JPEG 编码源缓冲 |
