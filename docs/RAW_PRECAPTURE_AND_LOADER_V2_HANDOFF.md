# Z5 II C1.20 RAW 预拍验收计划与实机交接

> **实机阻断**　旧版 C15/C30 的 RAW、RAW+JPEG 均有拍后卡死且无文件的反馈。原厂 JPEG 正常。修复版尚未完成实机验证。先用不含 RAW 的对照版隔离首次启动按键问题，见[卡死复盘与复测](DEV_TESTING_AND_PITFALLS.md#raw-预拍卡死与释放模式键)。

> **历史基线（`937519c`）**：离线研究（`B0` / `R1–R5` / `D0` / `D0 静态闭环`）、构建器配对（`H1`）、常驻 **Loader v2**（`L1–L3`，`abi_version=2`，`loader_id=0x325d8374`）、**`raw_precapture` 模块实现**（`F1–F3` + 13 项实编译 C 故障注入）、**v1 兼容清除**（`937519c`）及无头 QEMU（`Q1` + **C15 UI-1..UI-4 / DEMO / `WL.SKIP`**）已全部完成。**当前仅剩需物理机身与实体 SD 卡的 `O1`（原厂对照与实机观测）→ `T1`（实机六格验收）→ `P1`（发布评审）阶段。**
>
> [功能清单](FEATURE_STATUS.md) · [仓库约束](../AGENTS.md) · [设计与原厂证据](RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md) · [构建与验证记录](DEV_TESTING_AND_PITFALLS.md#构建核验记录) · [架构与内存](FEATURES_AND_ARCH.md) · [构建入口](../README.md)

## 1. 里程碑总览（已完成 vs 待实机）

```mermaid
flowchart LR
    B["B0 + R1–R5 + D0<br/>(DONE a970e09)"] --> S["H1 + D0 静态闭环<br/>(DONE 5753bc8/6c99f81)"]
    S --> L["Loader v2 L1–L3<br/>(DONE 6f59a03)"]
    L --> F["raw_precapture F1–F3 + Q1<br/>(DONE 7b2a05c)"]
    F --> C["重构 + v1 清除 + QEMU UI/DEMO<br/>(DONE 999e772/937519c)"]
    C --> O["O1 实机原厂对照与观测<br/>(待授权)"]
    O --> T["T1 实机六格分级验收<br/>(待授权)"]
    T --> P["P1 发布评审<br/>(待实机证据)"]
```

| 阶段 | 状态 | 提交 / 证据档案 | 核心结论 |
| --- | :---: | --- | --- |
| **B0 基线与 R1–R5 离线逆向** | **已完成** | `a970e09` · [R1](research/raw_precapture/R1.md) / [R2](research/raw_precapture/R2.md) / [R3](research/raw_precapture/R3.md) / [R4](research/raw_precapture/R4.md) / [R5](research/raw_precapture/R5.md) / [D0](research/raw_precapture/D0.md) | 原厂 MAIN 整文件 SHA-256 `b00b635f...27d8`；证实 `0x06000502` 不被 HSFC+ 覆写、无逐帧 DMA 长度写回、`E` 无原厂 refcount、`M+0x294==3` 产齐 4 路预览、`PID 0x35` 固定 8 块 |
| **H1 构建配对与原子发布** | **已完成** | `5753bc8` · `z52patch/wl_patch.py` | 构建 `WL.PATCH` 前强制执行 `verify_loader_manifest()`，先临时目录验证再原子发布 |
| **D0 静态闭环** | **已完成** | `6c99f81` · [D0_STATIC_CLOSURE.md](research/raw_precapture/D0_STATIC_CLOSURE.md) | 闭合 SDHC `[vol+0x28]=0x402E99EC` 全 4 路同步 DMA、DAG `0x40D1A038` 对 `PID 0x35/0x36` 超时自动重试、DX CropArea 与 P1–P6 原指令审计 |
| **Loader v2（L1–L3）** | **已完成** | `6f59a03` / `999e772` / `937519c` | `abi_version=2`，`loader_id=0x325d8374`，73 物理点 → 38 稀疏逻辑槽（含 7 静照槽 `30..36`），通用 `b_cond_skip` 零常驻策略，v1 兼容已彻底清除，QEMU L3 全负例透传通过 |
| **`raw_precapture`（F1–F3 + Q1 + UI/DEMO E2E）** | **已完成** | `7b2a05c` / `937519c` · [核验记录](DEV_TESTING_AND_PITFALLS.md#构建核验记录) | Layer 2 `runtime/z52_still.{h,c}` + Layer 3 `features/photo/raw_precapture/`（`ram_bytes=5,888`，默认排除出 `full`，0 新增菜单/SNOR）；Unicorn 56/56（13 项 C 故障注入）与 QEMU UI-1..UI-4 / DEMO / `WL.SKIP` 通过 |
| **O1 / T1 / P1（物理实机）** | **旧版失败，修复待测** | 见上方实机反馈 | 因 `qemu-z63` 无 Z5 II SDHCI 卡仿真（`CARD_INSERTED=0`），真机 DCIM `.NEF`/`.JPG`、HE 有效字节与位深、NX Studio/Lightroom 真解码、UHS-II 写速/停顿/散热及刷写均待实机 |

## 2. 红线与架构落点（已实装）

**常驻边界不可逾越**：槽 19 继续调用原厂选择器，槽 62 只提供通用保存挂点。无卡、缺文件、`WL.SKIP`（含 `WL~1.SKI`）、坏头、坏 CRC、错 ABI/ID 时完全透传原厂。常驻层及其依赖不承载任何 RAW、6K 兜底、OpenGate、代理、H.265、兼容保存或启动恢复策略。保留 FAT32 8.3 短名回退、`verify_package_pair` 和默认 `.DO_NOT_FLASH`。

| 分层 | 实装文件 | 职责与约束 |
| --- | --- | --- |
| 第一层（目标定义） | `firmware/z52_c120/symbols.py`、`loader_slots.py`、`fw_api.h`、`z52_still_addrs.h` | C1.20 已核验地址、73→38 稀疏逻辑槽与静照结构体偏移 |
| 第二层（构建与常驻） | `patch.py`、`z52patch/wl_patch.py`、`hooks.py`、`runtime/z52_loader*.{h,c}` | H1 配对校验、原子发布、ABI v2 通用跳板（含 `b_cond_skip`），零业务策略 |
| 第二层（静照公共接口） | `runtime/z52_still.{h,c}`、`runtime/z52_mem.h` | 对象读取、HE 范围与 `L_tenc(E)` 校验、原厂资源查询，禁止进入常驻 Loader 依赖 |
| 第三层（功能策略） | `features/photo/raw_precapture/{feature.py,raw_precapture.h,raw_precapture.c}` | R1 准入矩阵、批次快照、逐帧 `Z5RP` 状态机、`entry[0..6]` 重定向、`M+0x2AC=2` 与 FX/DX CropArea 补齐（`ram_bytes=5,888`，0 新增菜单/SNOR，默认不进 `full`） |
| 测试与观测 | `tests/test_raw_precapture.py`、`tests/test_wl_patch.py`、`tools/research/`、`tools/z52_ctl.py` | 宿主单测、Unicorn 56/56（13 项实编译 C 故障注入）与 QEMU 控制 |

## 3. 生命周期、资源与 UI 验收清单

### 3.1 生命周期与并发场景（宿主已注入，实机 T1 复核）

| 场景 | 必须证实的结果 | 当前状态 |
| --- | --- | --- |
| 半按期间补丁才加载，或菜单打开时加载 | 不接管半途批次；退出菜单、松手后重读设置，下一批显示与输出一致 | 宿主模型已覆盖，待 T1 |
| 预约前空间不足、取得首个 ID 后失败、提交后门控撤销 | 区分取消准入与已承诺后的失败；晚到回调仍能收尾，门控撤销不跳过归还 | 13 项 C 故障注入已覆盖，待 T1 |
| 两组回调交换顺序、取消与完成重入、超时后同址复用 | 不错配代次，不依赖已归还的 `Y`，不重复释放或清除新帧记录 | 13 项 C 故障注入已覆盖，待 T1 |
| 前批排空与新批半按重叠，切拨杆、回放、休眠与唤醒 | 确认早期清零前排空或原厂接管；唤醒后无旧引用，不把状态全零当无泄漏证据 | 待 T1 |
| Photo 3D LUT 开关、双 JPEG 通道与三种画质组合 | 核对预览来自同帧、单次 LUT 烘焙颜色与耗时、HE 条带零污染 | 格式与单次烘焙静态证实，耗时待 T1 |

### 3.2 原厂 UI 联动验收（UI-1..UI-6）

正式交互规范见[设计稿 §0.1](RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md#01-正式版交互与文件结果)。无头 QEMU 已完成 `UI-1..UI-4`（见[核验记录](DEV_TESTING_AND_PITFALLS.md#构建核验记录)），`UI-5..UI-6` 及实机显示/文件核对移交 `T1`：

| 编号 | 操作 | 预期与交付物 | 状态 |
| --- | --- | --- | :---: |
| **UI-1** | 原厂、无补丁、`WL.SKIP`、错 ID、未包含模块与正常加载对比 | 照片菜单 `0x01A`、`0x02D`、i 菜单、`d3`、释放模式栏无新增预拍行、无新增 SNOR 位；无功能时保持原厂 | **QEMU PASS**（实机复核） |
| **UI-2** | 普通模式选 `RAW+F★` / `RAW` / `JPEG` → 进 `C15`/`C30` → 回单拍 | `0x06000502` 绝不被覆写；`0x01A` 灰显行保留原偏好显示，HUD 读 `0x201A` 显示 `NORM`；回单拍自动恢复 | **QEMU PASS**（实机核对文件与 HE/HE★/无损交叉） |
| **UI-3** | 主菜单与 i 菜单修改画质，方向键/拨轮/OK/触摸确认与取消，切中英文、LCD/EVF，交替开 Photo 3D LUT | 确认只提交一次，取消不写入，不绕过灰显；勾选、标题、箭头与返回焦点正常 | **QEMU PASS**（中英/触摸/EVF 实机复核） |
| **UI-4** | `d3` 无/0.3s/0.5s/1s、立即全按、短半按、覆盖、半按松开取消、90 s 超时与触摸快门 | `0.5s` 精确对应 `C15=8 / C30=15`；半按取消不新增文件 ID；触摸单拍不误触发 | **QEMU 部分 PASS**（90 s 超时/真实选帧待 T1） |
| **UI-5** | 卡满、写保护、卡路由变化、慢卡排空与单成员失败 | 对比剩余张数、`rXXX`、实际预算与写入结果；区分全批拒绝与部分失败，无静默降级或假成功 | **待 T1**（受 QEMU 无 SD 卡限制） |
| **UI-6** | 连拍间换画质、`U1/U2/U3`、复位、冷启动、暖唤醒与延迟加载 | 当批不混模式，下批取最新确认设置；逐帧核对真实文件，回放缩略图不能代替文件数量 | **待 T1** |

## 4. O1 / T1 实机取样顺序与 P1 发布判定

### 4.1 下一阶段工作包

| 任务 | 前置条件 | 工作与通过条件 |
| --- | --- | --- |
| **O1 原厂对照与观测** | 已获设备操作授权 | 先用未改原厂固件测 C15/C30 常规 JPEG 与单拍 HE NEF 对照（记卡型、画幅、温度、排空时间）；再刷入匹配的 Loader v2（`0x325d8374`）并用测试卡实测只读/最小观测，核对 IMX410 HE 实际码流首尾与位深 |
| **T1 实机六格验收** | O1 通过且无硬阻塞 | 使用 `full + raw_precapture` 独立验证构建按下表六格推进；每档单独记录配置、结果与不支持边界，**任一失败立即停止扩大范围** |
| **P1 发布评审** | T1 六格与全部回归通过 | 逐格审查真实解码、资源账本、回退与未测项，决定是否将 `raw_precapture` 纳入默认预设及发布迁移说明；不得按单一通过样本宣称全组合可用 |

### 4.2 T1 六格取样矩阵

下表记录修复候选版。第一轮从 **FX 3:2、SDR、单卡、d3 预拍 0.5 秒 + 正拍 1 秒**开始（起始样本，不硬编码）。每格按原厂实际选帧数 `N` 对账，期望输出见[设计稿 §0.1](RAW_PRECAPTURE_AND_LOADER_V2_DESIGN.md#01-正式版交互与文件结果)。DX、双卡备份/分流独立建表，不从单卡推断。

| 释放模式 | JPEG 对照 | RAW+JPEG Normal | RAW-only |
| --- | :---: | :---: | :---: |
| **C15** | ① 未测 | ② 未测 | ③ 未测 |
| **C30** | ④ 未测 | ⑤ 未测 | ⑥ 未测 |

- 每格补齐原厂可选预拍/正拍时长边界、半按取消 10 次、约 90 秒超时、环覆盖、立即全按、连续 10 轮、慢卡压力与回放。
- 首轮双文件比对同帧独立 JPEG 与内嵌预览；RAW-only 核对 0 份独立 JPEG 但 4 路内嵌预览齐全；JPEG 组确认 0 份 NEF 且不延长 `E` 持有。
- 每格附固件版本、构建摘要、机身配对依据、卡和设置、文件清单、**NX Studio / Lightroom / LibRaw 真实 RAW 解码结果**（仅能看缩略图/预览不算通过）、`Z5RP` 资源账本、UI-1..UI-6 证据及未决问题。

## 5. 构建复现、三层对账与回退

### 5.1 本地基线与试验包构建（仓库根目录）

```bash
set -e
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py

out=$(mktemp -d "$PWD/build/raw-t1.XXXXXX")
python3 -B patch.py --build-loader --out-dir "$out/loader"
python3 -B patch.py --build-patch --preset full \
  --loader-manifest "$out/loader/loader_manifest.json" --out-dir "$out/sd_full"
python3 -B patch.py --build-patch --preset full --features raw_precapture --name full_precap \
  --loader-manifest "$out/loader/loader_manifest.json" --out-dir "$out/sd_precap"
python3 -B patch.py --preset full --features raw_precapture --name static_precap \
  --out-dir "$out/static_precap"
```

> 切勿覆盖已刷入机身版本的 `loader_manifest.json`；默认固件包保留 `.DO_NOT_FLASH`。QEMU 注入与验证命令见[QEMU 快速验证](DEV_TESTING_AND_PITFALLS.md#qemu-快速验证)。

### 5.2 三层对账原则（T1 必查）

按批次、实际帧身份和成员类型核对，重试次数单列。排空后不得有未解释差额、在途成员或未归还持有：
1. **文件与帧身份对账**：从原厂选帧序列生成应有成员清单，逐项关联预约 ID 与卡上实际可读文件（排查未获 ID 失败、空文件、同名覆盖、错配与多余文件）；JPEG 与 NEF 按帧身份配对，不能仅比总数。
2. **文件 ID 终态对账**：已取得 ID 数 = 完成 + 已撤销 + 明确失败 + 仍在途的互斥之和；每个已提交成员须核查关闭、字节数、机内回放与电脑端真解码。
3. **HE 条带 `E` 所有权对账**：已转交 `E` 数 = 已按协议归还 + 仍持有之和；检查归还次序、代次与 `PID 0x3F`/`0x3E`/`0x29`/`0x35` 水位恢复至空闲基线。

### 5.3 停止条件与回退顺序

- **停止条件**：出现任一未解释的文件丢失、图像损坏、卡死、内存越界、早释、重复归还、回调误配、水位持续下降或原厂功能回归，**立即停止扩大测试**并保存去隐私日志。写入期间严禁拔卡或主动断电。
- **回退顺序**：
  1. 停止拍摄并待指示灯完全排空；切回普通单拍或选 JPEG 即可退出 RAW 预拍；
  2. 正常关机后在 SD 卡放置 `Z52/WL.SKIP`（或短名 `WL~1.SKI`）重启并核对固件版本页 `0x2ED` 显示 `Loader v2 (WL.SKIP)`，即可彻底停用动态补丁并透传原厂；或替换为不含 `raw_precapture` 的同 `loader_id` `WL.PATCH`；
  3. 若涉及旧版 6K 设置，先按[普通 FX 4K 关机迁移规则](Z52_IMX410_SENSOR_MODES.md#视频开机窗口刷新和-mp4-代理)操作；若需从 Loader v2 退回旧常驻版本或原厂固件，须另行授权重刷对应包，不可仅替换旧补丁。

## 6. 实机阶段交付模板

```text
任务编号 (O1 / T1-格号 / P1) / 负责人 / Git HEAD 与构建目录
一句话结论 / 证据等级 (实机对照 / 实机验证) / 覆盖范围
机身配对 (loader_id / manifest SHA-256) / 存储卡型与格式化 / 拍摄设置 (画幅/d3/画质/LUT)
三层对账结果 (选帧 N / 实际 NEF & JPG / Z5RP 账本 / 池水位恢复)
真机解码结果 (NX Studio / Lightroom / LibRaw 像素、位深、黑电平、色彩、EXIF、4 路预览)
UI-1..UI-6 实拍与截图编号 / 吞吐、排空时间、峰值积压与温升
发现的异常、未决问题与下一项最小实验
```
