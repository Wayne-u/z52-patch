# D0 离线静态闭环与 Loader v2 静照挂点审计（Z5 II C1.20）

> [!NOTE]
> 历史档案，写于 RAW 预拍实现之前，不再维护。结论以[静照管线与 RAW 预拍](../../reference/STILL_CAPTURE.md)为准，文中“待验证”“待实机”等状态均已过时。

> **文档状态**：离线静态闭环与挂点指令审计，2026-12-18。闭合 [D0](D0.md) §4 第一栏遗留的三项离线静态项，并对 Loader v2 与 `raw_precapture`（F1–F3）所需的全部 P1–P6 候选挂点及固件辅助函数完成逐字反汇编与寄存器/ABI 审计。**严格只读分析，未改动原厂 MAIN、构建器、Loader、ABI、槽表或业务代码。**
>
> 复现脚本：[d0_static_closure.py](file:///home/wayne/Z52_CUSTOM_FIRMWARE/tools/research/d0_static_closure.py) · 关联文档：[D0](D0.md) · [R3](R3.md) · [R4](R4.md) · [R5](R5.md)

---

## 0. 执行摘要

| 任务 | 判定 | 核心结论 |
| :--- | :---: | :--- |
| **1. SDHC `[vol+0x28]` DMA 同步闭环** | **`已证实（同步）`** | 双 SD 卡槽挂载链 `0x40326854 -> 0x402E7840 -> 0x402E3DE8 -> 0x402E2F4C -> 0x402E695C -> 0x408D0AB8 -> 0x408CFAC4` 将静态驱动表 `0x41F1CA08["SD"]` 的块写函数 **`0x402E99EC`** 写入 `[0x0A04C59740 + vol*0xE0 + 0x28]`。`0x402E99EC -> 0x402E9AB8` 分发至两套 SDHC 控制器（Path A `0x402AB01C` / Path B `0x40291E10`，均含 UHS-II 与 UHS-I 子模式），**全部 4 条硬件子路径在返回前均执行 D-cache clean 并同步阻塞等待硬件 DMA/Transfer Complete 中断或状态位且屏蔽清除中断**。由此 **静态闭合 R3 时间点 (c)**：`0x402E4DCC` 的 `TWF_ANDW(0xE)` 返回后不再有在途 SDHC DMA 读 `E+0x40`（物理卡 FTL 刷盘仍属时间点 (d) / 实机验证）。 |
| **2. 调度器对 `0x40E7E9B0` 超时返 `1` 的处置** | **`已证实（自动重试）`** | 通用 11×15 DAG 阶段执行器 **`0x40D1A038`** 在 `0x40D1A0EC: blr x8` 后：`rc=0` 推进下个动作，`rc=2` 重启本阶段，`rc=1`（`PID 0x35` / `PID 0x36` 1000 ms 超时或 bit-31）在 `[pipeline_ctx+0x568]==0` 时 **经 `0x40D1A118 -> 0x40D1A0E0` 立即无限重试同一动作**，**绝不中止帧、绝不触发 `0x40E7190C`**；仅当显式管线暂停置位 `[pipeline_ctx+0x568]=1`（且动作 `flag==1`）时经 `[0x0A0331C5A8] = 0x40D191C8` 挂起回队。另纠正：Stage 23（G2 `"P:"`）实际使用 **`PID 0x36`**（`0x40E7EF0C`），不与 G1 的 `PID 0x35` 争池。 |
| **3. DX (`4000×2672`) `0x41032324` 与 `Y+0xC0` 切片** | **`已证实（Unicorn）`** | DX（`M+0x26C=1`）下 `0x41032324` 在 `mode=3` 清零 `M+0x27C..+0x28B`，在 `mode=0/1` 写入 `M+0x280..+0x287 = (8, 8, 3992, 2664)` → MakerNote `0x0045` **`CropArea = (8, 8, 3984, 2656)`**（注意 `y=8`，区别于 FX 的 `y=4`）。在 `M+0x290=1`（Normal）下 `DX cat=3 mode=3` 仅占 **`PID 0x3E = 4,128,256 B`（`0x3EFE00`，1 单元）**（对比 `mode=0` 的 `11,209,728 B` / 3 单元），且 **`Y+0xC0`（`1620×1080`，偏移 `+0x360A00`，容量 `572,928 B`）照常分配齐备**。 |
| **4. Loader v2 静照挂点 P1–P6 与辅助函数签名审计** | **`已证实（全通过）`** | 核验全部 10 处物理 VA 的 32 位原指令、分支目标、活跃寄存器与 ABI（0 栈参、0 FP 参、0 `x8` 读前写、0 跨调用 NZCV）。**关键安全发现**：① **P5 严禁将 `0x40E719F4` (`cbz`, PC-relative) 原样移出执行**，通用非 PC-relative `b_cond_skip` 应挂在 **`0x40E719F0` (`0xF9436260: ldr x0, [x19, #0x6c0]`)**（与 P1 **`0x40E765DC` (`0xF94362E0: ldr x0, [x23, #0x6c0]`)** 同类，fallthrough `0x40E719F4` / skip `0x40E71A00`，亦给出 `bl` 变体 `0x40E765E0` / `0x40E719F8` 对照）；② **`0x40FE7318` 是 3 参数批量查询器（数组指针），不可传标量 `prop_id`**；单属性无锁读取应走 **`0x40FE72AC`** 或直接读 RAM **`*(const volatile uint32_t *)0x0A03E9CFF8`**（`0x06000502`），而已有 `fw_prop_get` (`0x403F8D44`) 经 `0x410B1258` 封装 UI 门控后尾跳 `0x40FE72AC`。 |

---

## 1. 任务 1：SDHC `[vol+0x28]` DMA 同步性静态闭环

### 1.1 卷虚表注册链（`0x0A04C59740 + vol*0xE0 + 0x28`）

R3 已追踪至 FAT 层 `0x408D1F48`（`0x408D1F8C: ldr x9, [x8, #0x28]; ldr x0, [x8]; blr x9`）。通过扫描全 ROM 对 `0x0A04C59740` 的写入与 VFS 挂载 IPC 链，完整静态注册路径闭合如下：

1. **开机块驱动注册**：`0x402E3ABC -> bl 0x402E76C4` 调用 `0x402E76B0` 读取 `.rodata` 静态驱动描述符表 **`0x41F1CA08`**（步长 `0x30`，以 NULL 结尾），复制到 `0x0A02F9F3C0` 并登记指针到 `0x0A02F9F438[0..1]`：
   - `[0]` `name = "SD"`（`0x448E153C`）：`close=0x402E96EC`、`open=0x402E92E4`、**`ioctl=0x402E8D9C`、`read=0x402E9780`、`write=0x402E99EC`**。
   - `[1]` `name = "XQD"`（`0x41F1CAA8`）：`0x402E7E6C, 0x402E79F4, 0x402E8D9C, 0x402E7EC8, 0x402E8034`（Z5 II 为双 SD 机型，不挂载 XQD）。
2. **SD 双槽挂载与虚表写入**：
   - `0x40326854 -> bl 0x402E7840("SD", slot, ..., &vt, &ctx)` 调 `0x402E92E4` 并置 `*out_vt = desc + 0x20` = `{0x402E8D9C, 0x402E9780, 0x402E99EC}`。
   - `0x403268B8`（及 `0x80001006` 重试 `0x403268F0`）调用 VFS Mount IPC **`0x402E3DE8`**（`op=2`；全 ROM 另一处调用者 `0x4032738C` 所属 `0x40327318` 经全 ROM 扫描确认 **0 调用者**）。
   - VFS 服务端 `0x402E2F4C -> bl 0x402E695C -> bl 0x408D0AB8 -> bl 0x408CFAC4` 在 `0x408CFB4C..90` 将虚表写入 `vol = 0x0A04C59740 + slot*0xE0`（`slot ∈ {0, 1}`）：
     - `[vol + 0x18] = vt[0] = 0x402E8D9C`（几何/ioctl）
     - `[vol + 0x20] = vt[1] = 0x402E9780`（块读）
     - **`[vol + 0x28] = vt[2] = 0x402E99EC`（块写，`0x408CFB90: stp x8, xzr, [x9, #0x28]`）**

### 1.2 SD 块写函数 `0x402E99EC` 全路径 DMA 同步审计

`0x402E99EC(ctx, sector, count, buf)` 获取控制器锁（`0x402E92BC`/`0x402E9278`），调用 **`0x402E9AB8(slot_type, drv, lba, count, buf)`**，返回后再释放锁（`0x402E92D0`）。`0x402E9AB8` 按 `slot_type`（`0x402E9B80` 确认 Slot 0/A 走 `1`，Slot 1/B 走 `0`）分发至两套硬件 SDHC 控制器驱动，共 4 条子路径：

| 控制器路径 | 入口与传输函数 | D-cache 维护 | 硬件 DMA / Transfer Complete 同步机制 | 返回前同步性 |
| :--- | :--- | :--- | :--- | :---: |
| **Path A — UHS-II 原生**（`slot_type==1`, `w23==3`） | `0x402AB01C -> 0x402AD980`（DMA 描述符）`-> 0x402AC440` | `0x402AB448: bl 0x40D30B3C` (`fw_dcache_clean`) | `0x402AC53C: bl 0x40D30F4C` 清事件标志 -> 发起传输 -> **`0x402AC730` & `0x402AC770: bl 0x40D30FE8`（RTOS `twai_flg`，超时 `10,000 ms`）循环阻塞**直至 Command/Transfer Complete（`tst w1, #3 -> 0x402AC930`）或错码，随后清理控制器状态 | **100% 同步** |
| **Path A — SD/UHS-I CMD25**（`slot_type==1`, `w23!=3`） | `0x402AB01C -> 0x402AD980 -> 0x402AD0F4`（CMD25 `0x193A`） | `0x402AB550: bl 0x40D30B3C` | `0x402AD208: bl 0x40D30F4C` 清标志 -> 发起传输 -> **`0x402AD384: bl 0x40D30FE8` 循环阻塞**直至 `bit 0`（CMD Complete）与 `bit 1`（Transfer Complete，`0x402AD3DC..F4`）全部到达 | **100% 同步** |
| **Path B1 — UHS-II 控制器**（`slot_type==0`, `[x26]==6`, MMIO `0x17828000`） | `0x40291E10 -> 0x402A13F8 -> 0x402A1EC8 -> 0x402A43AC -> 0x4029E5C4` | `0x402A15D4: bl 0x40D30B3C` | `0x4029E5C4(err_mask, 0x10)` **同步循环**读 MMIO `0x17828230`/`0x178282C4`（或中断模式下由 ISR 写入的 `0x0A02E5E980`/`0x0A02E5EEDC`，超 500 us 调 `0x40D328D0(1)` 让出）直至 **Transfer Complete (`bit 4 = 0x10`)** 或超时；返回前 `0x402A4474..D8` 屏蔽并清除 `0x17828234/238/2C8/2CC` 中断使能 | **100% 同步** |
| **Path B2 — UHS-I 控制器**（`slot_type==0`, `[x26]!=6`, MMIO `0x17820000`） | `0x40291E10 -> 0x40298618 -> 0x40298C84/F44 -> 0x40294970 -> 0x40294F3C -> 0x402934B8` | `0x40298850: bl 0x40D30B3C` | `0x402947E8 -> 0x402934B8(0xF, 0x1)` 等 CMD Complete，随后 **`0x40294F3C -> 0x402934B8(0x100, 0x2)` 同步循环**读 SDHCI `0x17820030`（或 ISR 镜像 `0x0A02E5E980`）直至 **SDHCI Transfer Complete (`bit 1 = 0x2`)** 或错误；返回前 `0x40294FB4: bl 0x40294E00` 屏蔽 `0x17820034/38` 中断 | **100% 同步** |

- **对 R3 时间点 (c) 的结论**：**静态完全闭合**。全部双 SD 槽块写路径在返回给 `0x408D1F94 -> 0x408CA7A4 -> 0x402E6C98 -> 0x402E5BF0` 之前均已完成硬件 DMA 传输并清除主机控制器中断。因此当 `0x402E4DCC` 的 `TWF_ANDW(0xE)` 返回（即 `0x406D5BAC` 返回至 `0x40E70CA4`）时，**不存在任何仍在读取 `E+0x40` 的 SDHC DMA**。

---

## 2. 任务 2：上层调度器对 `0x40E7E9B0`（`PID 0x35` 1000 ms 超时返 `1`）的处置

### 2.1 Stage 8 / Stage 23 资源池与超时返回核对

- **Stage 8（Group 1 SD）**：常规表 `0x0A02BE6AD8` 与 TDEC 表 `0x0A02BE9EE0` 一致：
  - `action[0]`：`flag = 1`, `fn = 0x40E7E870` — 分配 **`PID 0x35`**（`0x40E7E8F4: mov w21, #0x35`，8 固定块），等待 `0x0A03CE2DF4` 掩码 `0x80000020` 超时 `1000 ms`（`0x40E7E9B0: bl 0x40D30FE8`），超时或 bit-31 返回 **`w0 = 1`**（`0x40E7E9B8/C4`）。
  - `action[1]`：`flag = 0`, `fn = 0x40E7E9D0`（条目构造 + `0x406D49C4` 准备）。
- **Stage 23（Group 2 `"P:"`）**：常规表 `0x0A02BE79D8` 与 TDEC 表 `0x0A02BEAA20` 一致：
  - `action[0]`：`flag = 1`, `fn = 0x40E7EEA8` — **【静态更正】分配 `PID 0x36`**（`0x40E7EF0C: mov w21, #0x36`，不与 G1 的 `PID 0x35` 争池！），等待 `0x0A03CE2DF4` 掩码 `0x80000040` 超时 `1000 ms`（`0x40E7EFC8`），超时或 bit-31 返回 **`w0 = 1`**。
  - `action[1]`：`flag = 0`, `fn = 0x40E7F008`。

### 2.2 通用 DAG 阶段执行器 `0x40D1A038` 的返回码语义（静态 + Unicorn 实证）

`0x40E6FD1C -> b 0x40D1961C` 将 11×15 管线表提交至通用 DAG 调度器 `0x40D1961C..0x40D1A1D0`。阶段动作循环位于 **`0x40D1A038..0x40D1A1D0`**（`x21` 为阶段运行态，`[x21+0x48]` 为动作下标 `k`，`x24 = [J+0x08]` 为管线上下文，`[x24+0x568]` 为显式管线暂停标志）：

| `action[k].fn_va(J)` 返回值 (`w0`) | 调度器精确动作（C1.20 VA） | 是否中止帧 / 触发 `0x40E7190C`？ |
| :---: | :--- | :---: |
| **`0`** | `0x40D1A0F0: cbz w0, 0x40D1A120` → `k += 1`，继续执行下一个动作直至 `NULL` 结束本阶段 | 否（正常推进） |
| **`2`** | `0x40D1A0F4..F8: cmp w0, #2; b.eq 0x40D1A160` → 置 `k = 0` 并跳回 `0x40D1A064` 重启本阶段（供 Stage 9/24 多成员写出循环使用） | 否（循环下一文件） |
| **`1`（且 `[x24+0x568] == 0` 或 `flag != 1`）** | `0x40D1A0FC..118` 检查 `action[k].flag == 1` 与 `[x24+0x568]`；正常拍摄 `[x24+0x568] == 0` → **`0x40D1A118: cbz w10, 0x40D1A0E0` 立即原地重试同一动作 `k`** | **否！绝不中止、绝不调 `0x40E7190C`** |
| **`1`（且 `flag == 1` 且 `[x24+0x568] != 0`）** | `0x40D1A11C -> 0x40D1A158` 置 `w25 = 3`，执行收尾后尾跳 **`[0x0A0331C5A8] = 0x40D191C8`**（于 `0x40D191B8` 注册），将泳道状态置 `2` 并移入挂起队列 `[x19+0x268]` 等待恢复 | **否**（挂起让出，不析构） |

- **工程影响**：
  1. 慢卡停顿（如 1.5 s UHS-II GC 停顿）或双卡备份触发 `PID 0x35` 1000 ms 超时返回 `1` 时，**原厂调度器会自动以 1000 ms 为步长安全重试等待，不会丢帧或破坏生命周期**（Unicorn Slice C 已实证 `[1, 1, 0]` 重试 3 次后成功完结）。
  2. 反面约束：由于 `[J+0x04]` 仅在 `0x40D1A080` 阶段入口检查、不在 `rc=1` 重试环内检查，若任何补丁代码**泄漏** `PID 0x35` 块或造成 G1 工作者死锁，Stage 8 将永久阻塞在 1000 ms 重试循环中直至外部触发管线暂停（`[x24+0x568]=1`）。

---

## 3. 任务 3：DX（`4000×2672`）`0x41032324` CropArea 与 `Y+0xC0` Unicorn 切片

使用 Unicorn 2.1.4 直接执行原厂 `0x41032324`、`0x410206D8` 与 `0x41020CDC`（`M+0x26C=1` DX、`M+0x28C=0` 3:2、`M+0x290=1` Normal、`M+0x2A4=4` HE、`M+0x2A8=1`）：

### 3.1 `0x41032324` 输出（`M+0x270..+0x28B`，14×`u16`）与 MakerNote `0x0045` CropArea

| 画幅 / `M+0x294` | `M+0x270..+0x27B`（全感 / 裁切 / 偏移） | `M+0x27C..+0x27F`（中心） | `M+0x280..+0x287`（`l, t, r, b`） | MakerNote `0x0045` `(x, y, w, h)` |
| :--- | :---: | :---: | :---: | :---: |
| FX (`0`) / `mode=3` | `(6064, 4040, 6064, 4040, 0, 0)` | `(0, 0)` | `(0, 0, 0, 0)` | **`(0, 0, 0, 0)`（缺陷）** |
| FX (`0`) / `mode=0/1` | `(6064, 4040, 6064, 4040, 0, 0)` | `(3032, 2020)` | `(8, 4, 6056, 4036)` | **`(8, 4, 6048, 4032)`** |
| DX (`1`) / `mode=3` | `(6064, 4040, 4000, 2672, 1032, 684)` | `(0, 0)` | `(0, 0, 0, 0)` | **`(0, 0, 0, 0)`（缺陷）** |
| **DX (`1`) / `mode=0/1`** | **`(6064, 4040, 4000, 2672, 1032, 684)`** | **`(2000, 1336)`** | **`(8, 8, 3992, 2664)`** | **`(8, 8, 3984, 2656)`** |

> 关键细节：DX 的顶边距为 **`y = 8`**（FX 为 `y = 4`），传感器裁切偏移为 `(1032, 684)`。在补丁中直接用 `q_copy`（仅置 `q_copy.mode = 0`）调用原厂 **`fw_calc_crop_area(0x41032324)`** 即可统一无硬编码覆盖 FX 与 DX。

### 3.2 DX `PID 0x3E` 预算（`0x410206D8`）与 `Y` 预览偏移布局（`0x41020CDC`，`M+0x290=1` Normal）

| 配置 | `PID 0x3E` 预算（单元 `0x41A000`） | `Y+0x38` 主 JPEG (`3984×2656`) | `Y+0x58` RAW (`4000×2672`) | `Y+0xA0` (`640×424`) | **`Y+0xC0` (`1620×1080`)** | `Y+0xE0` (`160×120`) |
| :--- | ---: | :--- | :--- | :--- | :--- | :--- |
| **`DX cat=3 mode=3`（推荐）** | **`4,128,256 B` (`0x3EFE00`, 1u)** | `off=0x0, cap=3,452,928` | `0`（空） | `off=0x34B000, cap=88,576` | **`off=0x360A00, cap=572,928`（就绪）** | `off=0x3EC800, cap=13,824` |
| `DX cat=3 mode=0` | `11,209,728 B` (`0xAB0C00`, 3u) | `off=0x0, cap=3,452,928` | `fmt=0 (缺头), off=0x34B000, cap=4,018,688` | `off=0x720200, cap=88,576` | `off=0x735C00, cap=572,928` | `off=0xAAD600, cap=13,824` |
| `DX cat=0 mode=0`（对照） | `11,209,728 B` (`0xAB0C00`, 3u) | `off=0x0, cap=3,452,928` | `fmt=3, b=5, 4000×2672, off=0x34B000, cap=4,018,688` | `off=0x720200, cap=88,576` | `off=0x735C00, cap=572,928` | `off=0xAAD600, cap=13,824` |

- 证实 DX 下保持 `M+0x294 == 3` 复用 `E` 不仅将 `PID 0x3E` 从 `3u` 降至 **`1u`（126 帧并发上限）**，且 **`Y+0x38 / Y+0xA0 / Y+0xC0 / Y+0xE0` 四路预览全齐**，可直接走与 FX 完全相同的 `entry[0..6]` 重定向逻辑。

---

## 4. 任务 4：Loader v2 静照挂点（P1–P6）与固件辅助函数精确审计

所有字节直接来自 `unpacked_z52/eg2270_0120i0.bi`（去尾 2B CRC16），经 `z52patch.image.Image` 与 ELF64 ET_EXEC + `llvm-objdump-21` 复核。

### 4.1 两个 `b_cond_skip` 站点（P1 & P5）逐指令与安全选址审计

#### P1 (`tdec_e_rel`, `b_cond_skip`)：`0x40E765D0..0x40E765F0`

```asm
40e765d0: 97ff7804  bl   0x40e545e0
40e765d4: f972b268  ldr  x8, [x19, #0x6560]
40e765d8: b5000088  cbnz x8, 0x40e765e8
40e765dc: f94362e0  ldr  x0, [x23, #0x6c0]   ; <-- 推荐补丁点 (位置无关指令!)
40e765e0: 9406bfaa  bl   0x41026488          ; <-- fallthrough VA = 0x40E765E0
40e765e4: f90362ff  str  xzr, [x23, #0x6c0]
40e765e8: 910003e0  mov  x0, sp              ; <-- skip 目标 VA = 0x40E765E8
40e765ec: 97f8197c  bl   0x40c7cbdc
```

- **精确参数（推荐非 PC-relative `b_cond_skip`）**：`call_va = 0x40E765DC`、`orig_insn = 0xF94362E0`（`ldr x0, [x23, #0x6c0]`，位置无关可直接异地复现）、`fallthrough_va = 0x40E765E0`、`skip_va = 0x40E765E8`。
- **内部跳转审计**：`±0x400` 范围内唯一落入该窗口的分支是 `0x40E765D8 -> 0x40E765E8`；**无任何分支落入 `0x40E765DC/E0/E4`**。
- **寄存器与 NZCV 安全性**：入口活 `x19 = J`、`x23 = R`、`[x23, #0x6c0] = E`、`x8 = 0`。前后均有 `bl`（`0x40E765D0` 与 `0x40E765EC`），故在 `0x40E765E8` 处 **`x0` 立即被 `mov x0, sp` 覆盖（死）、全部 caller-saved GPR (`x0..x18`)、FP (`v0..v7, v16..v31`) 与 NZCV 全死**；跳过 `0x40E765DC..E4` 完整保留 `[x23, #0x6c0]` 不清零。

#### P5 (`frame_dtor_e`, `b_cond_skip`)：`0x40E719E4..0x40E71A10`

```asm
40e719e4: b4000060  cbz  x0, 0x40e719f0
40e719e8: 9406c1a5  bl   0x4102207c
40e719ec: f902fa7f  str  xzr, [x19, #0x5f0]
40e719f0: f9436260  ldr  x0, [x19, #0x6c0]   ; <-- 推荐补丁点 (Option A: 位置无关, 与 P1 同构!)
40e719f4: b4000060  cbz  x0, 0x40e71a00      ; <-- PC-relative! 严禁作为异地复现原指令的补丁点!
40e719f8: 9406d2a4  bl   0x41026488          ; <-- Option B (若做 bl_cond_skip 重编码 BL)
40e719fc: f903627f  str  xzr, [x19, #0x6c0]
40e71a00: f941fa60  ldr  x0, [x19, #0x3f0]   ; <-- skip 目标 VA = 0x40E71A00
40e71a04: b4000060  cbz  x0, 0x40e71a10
```

- **★ 关键防踩坑结论**：`0x40E719F4`（`cbz x0, +0xc`）与 `0x40E719F8`（`bl 0x41026488`）**均为 PC-relative 指令**，不可原样拷贝进跳板异地执行！
- **Option A（推荐 — 与 P1 共用一套纯位置无关 `b_cond_skip` 原语）**：
  - `call_va = 0x40E719F0`、`orig_insn = 0xF9436260`（`ldr x0, [x19, #0x6c0]`，100% 位置无关）、`fallthrough_va = 0x40E719F4`、`skip_va = 0x40E71A00`。
  - `0x40E719E4: cbz x0, 0x40e719f0` 恰好跳至补丁点 `0x40E719F0`，行为完全一致；回调见 `x19 = R`、`E = *(uint64_t *)(x19 + 0x6c0)`（若 `E == NULL` 返回 0 不跳过，fallthrough 后由 `0x40E719F4` 正常跳过）。
  - 在 `0x40E71A00` 处：**`x0` 立即被 `ldr x0, [x19, #0x3f0]` 覆盖（死）、NZCV 死、所有 caller-saved GPR/FP 死**（前后均为 `bl`：`0x40E719E8` 与 `0x40E71A08`）。
- **Option B（对照 — 若 Loader v2 采用 `bl`-re-emitting 变体）**：
  - P1：`call_va = 0x40E765E0`（`0x9406BFAA: bl 0x41026488`）、`fallthrough_va = 0x40E765E4`、`skip_va = 0x40E765E8`（入口 `x0 = E, x19 = J, x23 = R`）。
  - P5：`call_va = 0x40E719F8`（`0x9406D2A4: bl 0x41026488`）、`fallthrough_va = 0x40E719FC`、`skip_va = 0x40E71A00`（入口 `x0 = E != NULL, x19 = R`）。

### 4.2 标准 `bl` 站点总表（P2 / P3 / P4 / P6a / P6b）

全部 8 处物理 `bl` 站点经 `d0_static_closure.py` 逐字核验与 ABI 审计（**0 栈参、0 FP 参数读前写、0 `x8` 间接返回、0 跨调用 NZCV 依赖**）：

| 编号 / 建议逻辑槽名 | 物理 VA | 精确 32 位原指令 | 反汇编与原目标 | 建议 `FW_FUNCS` 符号名 | 入口活参 / 返回值 / 上下文 |
| :--- | :---: | :---: | :--- | :--- | :--- |
| **P2** `still_reserve` | `0x40F66554` | `0x97FFC46F` | `bl 0x40F57710` | `fw_still_reserve` | 前：`x0=sp+8`（`+0x18=M, +0x20=Q`）、`x1=R+0x14`、`x2=R+0x38`（注：`0x40F66540` 的 `d0` 仅作内存拷贝，非 FP 传参）；后：`w0`（被 `0x40F66558` 忽略，NZCV 死）；`CaptureService` 串行 |
| **P3a** `file_prep` (G1, 共享) | `0x40E7EAE0` | `0x97E157B9` | `bl 0x406D49C4` | `fw_file_prep` | 前：`w0=0 (grp)`, `w1=write_mode (1=NEF)`, `x2=entry+0x48`；后：`w0`（原厂 `0x40E7EAE4` 丢弃，NZCV 死）；`BE_RECPC` Stage 8 |
| **P3b** `file_prep` (G2, 共享) | `0x40E7F104` | `0x97E15630` | `bl 0x406D49C4` | `fw_file_prep` | 同 P3a（`w0=1`）；`BE_RECPC` Stage 23（与 P3a 共用 1 逻辑槽，双组可重入） |
| **P4a** `file_write` (G1, 共享) | `0x40E70CA0` | `0x97E18F4A` | `bl 0x406D49C8` | `fw_file_write` | 前：`w0=0`, `w1=write_mode`, `x2=entry+0x48`；后：`w0` 状态（`0x40E70CA4: mov w20, w0`，NZCV 死）；G1 SD 写工作线程 |
| **P4b** `file_write` (G2, 共享) | `0x40E70E84` | `0x97E18ED1` | `bl 0x406D49C8` | `fw_file_write` | 同 P4a（`w0=1`）；后：`w0==2` 触发 100 ms 重试；G2 `"P:"` 写工作线程（与 P4a 共用 1 逻辑槽） |
| **P6a** `fe_be_handoff` | `0x40F431B8` | `0x9403BAC0` | `bl 0x41031CB8` | `fw_fe_be_handoff` | 前：`x0=A ([x19,#0xa58])`, `x1=M ([x20,#0x710])`；后：`w0`（忽略，NZCV 死，`0x40F431BC` 立即覆写 `x0`）；`CaptureService` |
| **P6b_1** `precap_submit` (环, 共享) | `0x40F436CC` | `0x94008B39` | `bl 0x40F663B0` | `fw_precap_submit` | 前：`x0=R`, `w1=w21`；后：`w0`（忽略，NZCV 死）；持有预拍环锁，回调不可阻塞 |
| **P6b_2** `precap_submit` (实拍, 共享) | `0x40F43774` | `0x94008B0F` | `bl 0x40F663B0` | `fw_precap_submit` | 同 P6b_1（`x0=x20=R`, `w1=w21`；与 P6b_1 共用 1 逻辑槽） |

### 4.3 固件辅助函数与属性地址已验证 C 签名（供 `z52_still_addrs.h` & `fw_api.h`）

```c
/* 1. 属性读取：务必区分以下三者，严禁将 0x40FE7318 当作单属性 getter！ */
uint32_t fw_prop_get(uint32_t prop_id);      /* 0x403F8D44 -> 0x410B1258 -> 0x40FE72AC (已有符号; 经 0x410B1210 UI 门控) */
uint32_t fw_prop_get_u32(uint32_t prop_id);  /* 0x40FE72AC -> 0x40FE9B64(prop_id, &out) (无 UI 门控, CaptureService/BE 安全) */
/* 警告: 0x40FE7318 实为 int32_t prop_get_batch(const uint32_t *ids, uint32_t *out, uint32_t count) — 3 参数数组接口! */

/* 经 0x40FE9B64 + 0x43EA1D00 + 0x43E85920 + 0x0A02BB3188(type=9 -> u32) 静态证实的直读 RAM VA: */
#define FW_PROP_USER_IMG_AREA_VA    0x0A03E9CFF4ULL  /* 0x07000501 (u32): 0=FX, 1=DX */
#define FW_PROP_USER_QUAL_VA        0x0A03E9CFF8ULL  /* 0x06000502 (u32): 用户普通画质偏好 (不随 C15/C30 覆盖) */
#define FW_PROP_USER_JPG_QUAL_VA    0x0A03E9CFFCULL  /* 0x06000503 (u32): 0=Fine, 1=Normal, 2=Basic */
#define FW_PROP_USER_JPG_SIZE_VA    0x0A03E9D000ULL  /* 0x06000504 (u32): 0=L, 1=M, 2=S */
#define FW_PROP_EFF_JPG_QUAL_VA     0x0A03EB4B24ULL  /* 0x2019 (u32) */
#define FW_PROP_EFF_QUAL_VA         0x0A03EB4B28ULL  /* 0x201A (u32) */
#define FW_PROP_EFF_JPG_SIZE_VA     0x0A03EB4B30ULL  /* 0x201C (u32) */
#define FW_PROP_EFF_IMG_AREA_VA     0x0A03EB4B5CULL  /* 0x2024 (u32) */
#define FW_PROP_HSFC_SPEED_VA       0x0A03EB4B64ULL  /* 0x2026 (u32): 3=C30, 4=C120, 5=C60, 6=C15 */

/* 2. 静照池与元数据辅助函数（均经 ABI 审计通过: 0 栈参/FP/x8 违例） */
uint32_t fw_he_strip_free(void *e_obj);                          /* 0x41026488 -> 0x4101F65C; 返 1=成功/0=失败; 严禁传 NULL! */
uint32_t fw_imb_pool_free_query(uint32_t pid, uint32_t req_sz);  /* 0x41025700 -> 0x40CDD378; PID 0x35 传 req_sz=0 */
uint32_t fw_imb_pool_total_query(uint32_t pid, uint32_t req_sz); /* 0x41025744 -> 0x40CDD4C0 */
void     fw_calc_crop_area(const void *q_ptr, void *out_28b);    /* 0x41032324; Q=M+0x26C, out=M+0x270 (14 x u16) */
```

---

## 5. 复现命令与分层验证结果

### 复现命令

```bash
# 纯静态核验（无外部依赖，需 llvm-objdump-21）
python3 -B tools/research/d0_static_closure.py

# 完整静态 + Unicorn 2.1.4 指令切片（DX CropArea / Y 布局 / 调度器 rc=1 / P1 & P5 双路跳过）
deps=$(mktemp -d)
python3 -m pip install -q --target "$deps" --only-binary=:all: unicorn==2.1.4
PYTHONPATH="$deps" python3 -B tools/research/d0_static_closure.py --emulate
rm -rf "$deps"
```

### 分环境状态

| 验证层次 | 状态 | 结果与边界说明 |
| :--- | :---: | :--- |
| **宿主（静态 + Unicorn 2.1.4）** | **通过（exit 0）** | `d0_static_closure.py` 全部静态断言与 `--emulate` 4 组切片（Slice A–D）均通过；未修改任何构建器/Loader/固件代码。 |
| **QEMU** | **未测（本阶段不涉及）** | 本任务属离线静态与切片闭环；QEMU 无真实 SDHC 硬件 DMA 控制器，后续 Loader v2 与 F1–F3 实施阶段由 Q1 执行 QEMU 回归。 |
| **实机** | **未测（本阶段不涉及）** | 实机物理卡 FTL 刷盘（时间点 (d)）、C15/C30 真实 TICO HE 有效字节数、真实位深（12b vs 14b）及 DX 实拍 `A+0x08` 仍需获批实机验证。 |
