# 故障根因

每条按“现象 → 根因 → 修法”记录已定位的问题，条目 ID 不会改变，可以直接引用。操作步骤见[测试指南](TESTING.md)，版本对应关系见 [CHANGELOG](CHANGELOG.md)。

## 按现象排查

| 现象 | 条目 |
| --- | --- |
| 读写 `.data` 得到全零或错位字节 | [P-ROM-01](#p-rom-01-data-地址换算) |
| 链接报 `.data` / `.bss` / `.data.rel.ro` 不允许 | [P-ROM-02](#p-rom-02-纯只读约束) |
| 实机找不到 `WL.PATCH`，或报 `BAD_ABI` / `BAD_ID` | [P-LDR-01](#p-ldr-01-fat32-短文件名回退)、[P-LDR-02](#p-ldr-02-loader-配对与重刷条件) |
| 首次刷写后释放模式键不弹栏，重新插卡恢复 | [P-LDR-04](#p-ldr-04-首次加载时的-sd-探测) |
| `after` 回调改不动出参 | [P-LDR-03](#p-ldr-03-after-阶段看不到被覆写的出参) |
| 子页黑屏、实体 OK 无效、标题不刷新、小写 q 变图标 | [P-UI-01](#p-ui-01-菜单与字库诊断入口) |
| 照相机声音灰显，进不了 Shutter sound | [P-UI-02](#p-ui-02-照相机声音灰显) |
| 版本页底部状态不显示 | [P-UI-03](#p-ui-03-版本页的-16-位-ui-标志) |
| 首次进菜单左侧标题空白 | [P-UI-04](#p-ui-04-首次进入菜单时标题空白) |
| 实机取景掉到约 3 FPS，QEMU 正常 | [P-LV-01](#p-lv-01-非缓存-dram-导致实机掉帧) |
| 伪色花屏、底部越界、红灰或绿粉闪烁 | [P-LV-02](#p-lv-02-disp-格式裁剪与重复帧) |
| 连拍第二张起没有套用照片 LUT | [P-LV-04](#p-lv-04-jpeg-同地址去重与-qemu-只写寄存器) |
| 照片恒等 LUT 把白点 255 映射到 254 | [P-CLR-05](#p-clr-05-照片恒等表的末段误差) |
| Loader 模式下 LUT 槽全显示 Empty | [P-CLR-03](#p-clr-03-lut-槽全显示-empty) |
| View Assist 或监看 LUT 不生效、互相覆盖 | [P-CLR-01](#p-clr-01-view-assist-双槽位与-g14) |
| S-Log3 / Log3G10 的纯蓝变死黑 | [P-CLR-02](#p-clr-02-宽色域蓝原色的负亮度截断) |
| 切画幅后返回取景卡死或尺寸不对 | [P-NRAW-01](#p-nraw-01-画幅切换与几何同步) |
| C15/C30 RAW 拍完卡死、卡上无文件 | [P-STILL-01](#p-still-01-raw-预拍拍后卡死且无文件) |
| 6K 或 3:2 下快速关开机后释放模式栏不弹 | [P-PWR-02](#p-pwr-02-快速关开机后释放模式栏不弹) |
| 关机数秒再开，视频预设回退 | [P-PWR-03](#p-pwr-03-关机后视频预设回退) |
| 电子快门无声 | [P-AUD-01](#p-aud-01-电子快门无声) |
| QMP 无响应、GDB 写入后状态不推进 | [P-QEMU-02](#p-qemu-02-qmp-单客户端与-gdb-暂停) |
| QEMU 中 N-RAW 报未建模写入、Log 颜色不生效 | [P-QEMU-01](#p-qemu-01-n-raw-与色彩管线仿真) |

## 构建与 ROM

### P-ROM-01 `.data` 地址换算

- **现象**：读写 `.data` 页描述符（如 `0x0A028C35D0`）得到全零或错位字节。
- **根因**：`.text`/`.rodata` 基址 `0x40160000` 对应文件偏移 0，而 `.data` VA `0x0A02808000` 对应文件偏移 `0x482B000`，`DATA_DELTA = 0x9FDFDD000`，手算很容易写成 `0x9FDFFD000`。
- **修法**：不手算偏移。统一通过 `z52patch.image.Image`（`read`/`u32`/`u64`/`put`）或 `va_to_offset()` / `extent()` 访问，由 `firmware/z52_c120/package.json` 驱动并拦截跨域越界。反汇编用[带可执行节的 ELF](TESTING.md#复核-rom-调用点)，不要给 `llvm-objdump-21` 传 `-b binary` 或 `--adjust-vma`。

### P-ROM-02 纯只读约束

- **现象**：在 `runtime/` 或 `features/` 加了可写静态变量或 `static const char *paths[]` 后，链接报 `Mutable or non-PROGBITS section not allowed`。
- **根因**：代码链接在闪存 ROX 代码洞，`z52patch/linker.py` 要求所有分配节为 `SHT_PROGBITS` 且不可写。`WL.PATCH` 也必须 `data=0 B, bss=0 B`。
- **修法**：可变状态放固定 RW RAM（状态区、`RamAllocator` 槽位、驱动专属页），用 `magic` 字段懒初始化。指针表写成 `static const char *const arr[]` 或改为内联分支。

## Loader

### P-LDR-01 FAT32 短文件名回退

- **现象**：exFAT 卡能识别 `Z52\WL.PATCH`，部分 FAT32 卡上 `fw_fs_file_exists` 返回不存在。
- **根因**：`.PATCH`、`.SKIP` 超出 8.3 规范，固件走短名目录项时映射为 `WL~1.PAT` / `WL.PAT`。
- **修法**：`runtime/z52_loader.c` 按顺序回退探测：`WL.PATCH` → `WL~1.PAT` → `WL.PAT`；`WL.SKIP` → `WL~1.SKI` → `WL.SKI`。

### P-LDR-02 Loader 配对与重刷条件

- Loader 不能用可写全局变量保存接口哈希。打包时由 `compute_loader_abi_hash()` 计算并回填 `z52_loader_id_const`。
- 遇到 `BAD_ID (0x06)` 或 `BAD_ABI (0x05)`，核对生成补丁用的 `loader_manifest.json` 和机身所装 Loader。
- 新增跳板、改变跳板类型或修改常驻二进制都会改变 `loader_id`，需要重刷匹配的 `eg2270_loader.bi`。只复用现有槽时，只换 SD 上的 `WL.PATCH` 即可。

### P-LDR-03 `after` 阶段看不到被覆写的出参

- **现象**：`nraw_opengate` 的码率行（`0x40D2167C`）与几何函数（`0x4103E994` / `0x4103E934` / `0x4103E8C0`）只挂 `after` 时改不动输出。NCTG 包装函数改写 `a0` 会破坏输入上下文。
- **根因**：这些函数签名为 `void fn(const ctx *x0, out_buf *x1)`，callee 内部会覆写 `x1`，`after` 看到的 `regs[0..1]` 已经变了。NCTG 输出记录在 `a1`。
- **修法**：需要返回后改出参的挂点成对注册 `before` + `after`。`before` 捕获原始指针（按 CPU 核心分槽存入状态 RAM，或在 callee 只用 `(x0, x1)` 时借 `regs[6..7]` 传递）。NCTG 只写 `a1`，并以 `*(uint32_t *)(a0 + 0x20) == 6`（N-RAW）门控。

### P-LDR-04 首次加载时的 SD 探测

- **现象**：首次刷写加载后释放模式键不弹连拍栏，重新插卡后恢复。
- **根因**：在原厂卡初始化完成前访问 SD，并在启动挂点 `0x40E86A04` 做周期轮询，竞争卡状态与按键路径。
- **修法**：移除启动挂点轮询；`z52_fs.c` 先非阻塞检查 `FW_SD_SLOT_INIT_DONE_VA`（`0x0A04A7F980[slot]`）；加 `load_in_progress` 守卫与 `READ_ERR` 有界重试，未就绪支持拔插重试。LUT 关闭时不在启动期探测 LUT 文件。

## 菜单与字库

### P-UI-01 菜单与字库诊断入口

| 现象 | 先查 |
| --- | --- |
| `0x0BC` 等叶页黑屏 | `PageDesc +0x20…+0x37` 视口和双矩形 |
| 触摸正常但实体 OK 无效 | 事件表 `0x2B7` 和 `0x6E3` 返回目标 |
| 小写 `q` 变成图标 | `FW_LANG_EN` 与字体记录对齐 |
| 自定义设定标题错位 | `0x429E400C` 分类反查与 `0x4B1D` 徽章 |
| 标题不刷新 | 区分列表行与独立控件，独立控件要完成 `mode 2` 到 `3` 的转换 |

细节见[菜单专题](reference/UI_MENU.md#视口字库与绑定排障)。

### P-UI-02 照相机声音灰显

- **现象**：自动化脚本在设定菜单 `0x297` 导航后，`照相机声音 (0x2D5)` 灰显，进不了 `Shutter sound (0x2D7)`。
- **根因**：静音模式紧挨在照相机声音下方（从底部固件版本向上 12 下是静音模式，13 下才是照相机声音）。误开静音模式后原厂强制灰显照相机声音。
- **修法**：脚本从固件版本 `up × 13`，每次启动从干净的 `qemu/snor_user_z52.bin` 复制 SNOR。实机遇到时先关闭静音模式。

### P-UI-03 版本页的 16 位 UI 标志

- **现象**：在版本页 `0x2ED`（入口 `0x0A028F1F50 -> 0x405B07A8`）底部显示状态时，误用 `fw_prop_get(0x111u)`（`0x403F8D44`）判断升级确认界面，恒返回非零，文字不显示。
- **根因**：`0x405B07A8` 用的是 16 位 UI 标志查询 `0x403F8D2C(0x111)`（普通查看页返回 0，SD 卡更新确认页非零）。`normal_slots` 最多循环 7 项，底部第 4 行控件 `0x0CFE`（`(143,254)-(183,290)`）与 `0x105C`（`(236,262)-(652,290)`）在正常查看页空闲。
- **修法**：用 `fw_fwver_is_update(0x111u)` 判断升级页。原厂升级前先停用动态补丁。

### P-UI-04 首次进入菜单时标题空白

- **现象**：开机后首次进入扩展菜单，左侧标题空白。
- **根因**：列表行控件首次绑定时未触发刷新。曾尝试延后初始化菜单文字，同样出现空标题。
- **修法**：`runtime/z52_menu_kit.c` 的 `bind_target_rows()` 对 `row_w` 先绑 0 再绑 `desc->label_slot`，并在 `z52_menu_parent_entry()` 末尾调用。动态入口不再提前调用 `z52_menu_refresh_all_texts()`，菜单文字由 UI 入口准备。

### P-UI-05 自动导航进入错误的子页

从顶部数到图像品质需要向下六次，但用原厂行表索引 6 右转会进入插槽 2 作用（`0x028`）。隐藏行占用表项。读取当前窗口的滚动偏移和行号，用行表索引 9 进入图像品质（`0x02D`）。[按状态导航和截图](TESTING.md#按状态导航和截图)会在发送右键前检查目标页，并在截图前等待状态与画面都更新。

## 取景与 DMA

### P-LV-01 非缓存 DRAM 导致实机掉帧

- **现象**：QEMU 中流畅的伪色与 JPEG 烘焙，实机降到约 200–400 ms/帧。
- **根因**：实机页表与 `MAIR_EL1 @ 0x401606D0 = 0x00000044ffbb0400` 显示，`0x0840..0x08FF`（图像库 DRAM）和 `0x0A1940..0x0A3FFF`（LiveView 缓冲）为 `AttrIndx=4`（Normal Non-Cacheable）。旧代码把可缓存的 `0x0C..`/`0x0E..` 减回非缓存地址。QEMU TCG 不模拟缓存延迟。
- **修法**：CPU 访问 DMA 图像缓冲一律经 `z52_mem_to_cacheable(addr, len)` 转为 WB 别名（`0x0840..0x08FF → 0x0C40..0x0CFF`，`0x0A00..0x0A3F → 0x0E00..0x0E3F`），拒绝未映射空洞。读前 `z52_mem_dcache_inv()`，写后 `z52_mem_dcache_clean()`。实机伪色降到约 1.0–1.5 ms/帧。映射表见 [MMU 与 DMA](reference/FIRMWARE_FORMAT.md#mmu-与-dma)。

### P-LV-02 DISP 格式、裁剪与重复帧

- **现象**：视频/HDR 花屏、底部越界、EVF/LCD 切换闪烁，或旧 CPU 3D LUT 出色块。
- **根因**：`fmt=3/4` 为 8-bit NV16/NV12，`fmt=5` 等非 8-bit；未按 `0x0A02F8E144..E14A` 裁剪；1 槽去重漏检 EVF/LCD 循环提交。
- **修法**：`z52_lv_pipe.c` 仅处理 `fmt` 3/4，严格裁剪并校验步长；8 槽去重环 + 8 点 FNV-1a 指纹 + `lut_gen`；监看走 DISP、照片预览走 `MIPU_LV`。

### P-LV-03 轮询 OSD 与帧提交

早期在 `0x41013668`（约 140 Hz）轮询绘制 Format 6 OSD，卡顿并与 HUD 冲突。现在伪色主入口在 DISP 锁前（槽 53），槽 17 作回退。回放和菜单的 `0x402DDDDC` 不能当取景入口。

### P-LV-04 JPEG 同地址去重与 QEMU 只写寄存器

- **现象**：QEMU 读不回 JPEG 寄存器 `0x15E20410..0x15E20434`。若照片 LUT 只按 `(y_pa, uv_pa)` 去重且不随帧重置，实机连拍复用同一 NV16 缓冲时第二张起漏烘焙。
- **根因**：`qemu-z63` 的 `z9lab` 对 `JPEG_0/1` 地址寄存器只做写桩。实机预检与正式编码在同一次拍摄内用相同地址触发两次，下一次拍摄也可能复用同一地址。
- **修法**：`photo_lut.c` 的去重状态有 4 tick TTL，在 LiveView 刷新、模式切换和重扫时复位。JPEG 烘焙走 WB 路径、17³ 四面体插值并完整维护 D-cache。QEMU 只核对挂点接线，像素与去重行为由 `tests/test_photo_lut.py` 的 C 行为测试覆盖。

## 色彩

### P-CLR-01 View Assist 双槽位与 g14

- **现象**：切 Log 曲线或开监看 LUT 时部分场景不生效，或 `log` 与 `log_lut` 互盖。
- **根因**：Mode-1 含 `IX=0`/`IX=1` 两套表（地址见[ISP 专题](reference/ISP_COLOR.md#视频监看)），SDR 用 Mode-0，且需仲裁 `g14`（`0x040018C6`）。
- **修法**：由 `runtime/z52_disp_va.{h,c}` 独占 `+0xE000` 统一仲裁，退出还原原厂表与 `g14`。

### P-CLR-02 宽色域蓝原色的负亮度截断

- **现象**：用“按 Rec.709 亮度向中性灰拉回、`lum <= 0` 置黑”的算法生成 Log → Rec.709 LUT，Log3G10 下纯蓝彩条变成 `(0,0,0)`，红绿高饱和色偏洋红或青。
- **根因**：S-Gamut3.Cine 与 REDWideGamutRGB 的蓝原色在马蹄图外的负 y 区，`M_src_to_709` 的蓝通道 Y 权重为负（`-0.1001` / `-0.1297`），强蓝格点算出负亮度。
- **修法**：`slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 改用 ACES 1.3 参考色域压缩（以 `max(R,G,B)` 计算距离，阈值 0.92）加高光滚降，中性灰节点 `icb == 8 && icr == 8` 零色偏。18% 灰为 `(113,113,113)`。

### P-CLR-03 LUT 槽全显示 Empty

- **现象**：实机 Loader 模式下冷启动或唤醒后，LUT 槽全部显示 Empty。
- **根因**：旧版 `Z52_LUT_SCRATCH_LOCK_VA` 位于 `0x0A165DFFFC`，Loader 冷启动不清零这段 LPDDR4，随机非零值让 `z52_lut_load_slot()` 一直返回 `Z52_LUT_ERR_BUSY`。
- **修法**：锁移到 `z52_core_ram_t.lut_scratch_lock`（`0x0A165F0098`），随 `z52_gate_early_reset_trampoline` 在冷启动和唤醒时清零。同时确认 LUT 路径为 `Z52/LUTS/{VIDEO,PHOTO}/LUT02..08.ZLUT`（无下划线）。

### P-CLR-04 跨机型色彩管线
见[色彩管线](reference/ISP_COLOR.md)（重点核对 `MIPU_LV`/Still 隔离、Q10 溢出与 EVF 校准，勿沿用 Z6 III 数值）。

### P-CLR-05 照片恒等表的末段误差

- **现象**　宿主用恒等 RGB 函数生成 v3 表，固定 Cb、Cr 为 128。JPEG 四面体模型在 Y=249…255 输出 Y−1，白点降到 254。此误差在 JPEG 压缩前已存在。
- **根因**　`cube2zlut.py` 末两节点是 240 和 255，`photo_lut_tetra_17` 仍按 16 等分，255 的末节点权重只有 15/16。旧精度测试容许 ±2，不能证明恒等透传。
- **设计建议，尚未改固件**　OFF、强度 0 和已确认的恒等变换直接旁路。新格式对每个轴的末区间用实际跨度 15 归一化，再比较分数选择四面体。复核三轴端点、灰阶、旧表兼容和 LV 拟合采样。

## N-RAW

### P-NRAW-01 画幅切换与几何同步
同步检查 `REC6`/`REC4`、`og_plan` 尾调用、`og_dims`、`og_sens_copy`、分类器、缓冲预算与文件头，见[传感器专题](reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理)。

### P-NRAW-02 跨机型移植
见[Z5 II 与 Z6 III 移植边界](reference/SENSOR_VIDEO.md#z5-ii-与-z6-iii-移植边界)。

## 静照与 RAW 预拍

### P-STILL-01 RAW 预拍拍后卡死且无文件

- **现象**：早期版本在 C15/C30 的 RAW 和 RAW+JPEG 下拍完卡死，偶尔能短暂回看，卡上无文件。原厂 JPEG 正常。
- **根因**：NEF 准备在 `0x406CC300..30C` 把头长按 512 B 对齐写入 `entry+0x2AC`，经 `0x406CCD70` 由 `w0` 返回，G1 调用者 `0x40E7EAE4` 直接覆盖 `w0`。旧版 P3 `after` 把正常的非零头长判成失败，提前归还 HE 条带并清掉 `entry[0]` 指向的描述符。原厂写程序 `0x406D6830..34` 取地址时读到 0，而之前缓存的长度仍非零。预览正常不能说明 NEF 可写。
- **修法**：P3 只记录头长。两张 SD 卡的 NEF 分别持有 G1 引用，最后一个写调用返回后才回收。`0x40E70CA4..0D18` 对返回值 2 也消耗该成员，只有不接管的 G2 联机路径会重试。写回调始终缺席时不按超时盲目释放。
- **验证**：Unicorn 用真实补丁槽 33、34 加原厂 NEF 头与分块代码：`python3 tools/research/r4_nef_desc.py --patch-manifest <build>/patch_manifest.json`。修复后 12/14 位样本写入前零释放、成功后释放一次。宿主场景覆盖两档速度、两种 RAW 组合、门控撤销、异常头长、双卡完成顺序和提前析构。

## 电源与持久化

### P-PWR-01 双字设置扩展

- **现象**：持久化字 `0x0F0B` 的 13 位载荷已用 12 位，放不下两个 4-bit LUT 索引。
- **根因**：改写 Loader 导出 ABI 会迫使所有人重刷。
- **修法**：找到结构相同的第 2 个 SNOR 设置项 `0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`），在 `runtime/z52_persist.h` 中以 `static inline` 实现 `z52_persist2_*`，同样保留原厂低 8 位、`0xA000` 魔数和 CRC-8。字段见[持久化布局](ARCHITECTURE.md#断电持久化)。

### P-PWR-02 快速关开机后释放模式栏不弹

- **现象**：6K 视频或从 6K 切回照片档后快速关开机，按释放模式键能切模式但不弹横栏（息屏唤醒恢复，`WL.SKIP` / 4K 3:2 正常）。
- **根因**：未断 PMIC 时关机被中止并走热恢复 `0x40D64A3C`（不重读 SNOR）。关机阶段 `0x0A035B1458 == 2` 时 UI/属性系统已停；旧版槽 62 只改影子副本留下 `size == 6`，且旧恢复在非 UI 线程调无锁 `fw_prop_set_batch`。
- **修法**：`power_state == 2` 时槽 62 原位归一 `size = 4` 并清 `restore_checked`（透传 `hdr`）；`og_restore_once()` 移至 UI 线程槽 37（`0x403A8D98`），仅视频档且 `power_state < 2` 时原子提交一次。失败尝试：延后菜单文字初始化、2 秒按键空闲计时。

### P-PWR-03 关机后视频预设回退

- **现象**：新增视频格式下关机数秒再开，画面尺寸或帧率回到旧值。
- **根因**：手选格式时帧率和画幅标记只写进了兼容副本，当前 Word 2 没有。
- **修法**：手选时同步帧率和画幅标记到当前 Word 2，只改帧率也触发一次保存，重选同一设置不重复保存。保留槽 62 的尺寸码 6 → 4 兼容副本。

## 音频

### P-AUD-01 电子快门无声

- **现象**：非 Stock 预设下电子快门（如 C15/C30）只有蜂鸣音；旧版覆写槽 8/9 污染了蜂鸣音。
- **根因**：`0x220A`（`0x0A03EB4EF0`）默认置 0；`0x02001BBA`（`0x0A03EA8E90`）须为 0 以命中有效 `sound_id 6`（槽 7）；快门音量 `0x0A03A586A4` 随蜂鸣音归零；槽 8/9 是蜂鸣音缓冲。
- **修法**：在 `Z52_RAM_SHUTTER_SOUND_VA` 开 64 B 对齐 WB 缓冲 `custom_pcm[7712]`（`dc cvac`），仅重定向动态槽 `0..7`（`0x0A03A587B0`）；非静音（`0x06001BB2 == 0`）时置 `0x220A = 1`、`0x02001BBA = 0` 并给默认音量 `4`，切回 Stock 还原。

## QEMU

### P-QEMU-01 N-RAW 与色彩管线仿真

1. N-RAW（含 16:9 与 OpenGate 3:2）走副 ISP1（`0x15140000`）+ `source2`（`engine1518[2]`），H.265 走 ISP0。原 `qemu-z63` 未开启 ISP1 并限制 `4096×2160` 16:9，进 N-RAW 即报 `BLK-FAM unmodeled write addr=0x15432004`。已在 `qemu-z63` 中放行到 `6144×4096` 与 3:2。
2. `qemu/run_z52.sh` 默认 `COLOR_PIPE="auto"`。设为 `off` 会旁路硬件 Log/View Assist 管线，看起来像 Log 不生效。
3. `scanout-dump` 只保存首次输出，按键前后对比用 `screendump`。

### P-QEMU-02 QMP 单客户端与 GDB 暂停
见[测试指南](TESTING.md#qmp-单客户端与事件处理)。

### 照片效果占用 Assist

照片柔光和颗粒曾写入视频 HUD 状态，使 Assist 显隐回调强制显示槽 `0x45` 并替换原厂 PNG。照片效果现在只写独立 OSD 区，复测时用照片/视频拨杆切换并核对 `FW_SHOOT_MODE_VA`。图标冲突本身不能证明拨杆状态被改写。

### 面板按 OK 后仍显示旧值

叶页在 `0x6E2` 留页时，更新文字槽和重新绑定行不会立即提交画面。`fw_set_cursor`（`0x403BA890`）只更新滚动位置与行号。复用 C1.20 下移路径 `0x403BBED4` 和 `0x403BBEF0` 的列表重绘、提交调用，在重新绑定后刷新。验证时按一次实体 OK 后直接截屏，再移动光标，避免掩盖漏刷。

### 视频切回照片后徽标重绘

QEMU 中观察到拨杆切回照片时 Loader 的 `probe_ticks` 暂停增长，而 `photo_fx.lv_frames` 仍会增加。取景帧提交也尝试刷新独立 OSD，与周期任务共用非阻塞锁。若两种计数均停止、原厂随后刷新 OSD，徽标可能暂时消失。复测需同时观察两种计数、当前 alpha 面和实际截图，半按快门后的实机表现待确认。

### P-LV-05 柔光与胶片颗粒实机取景闪烁

- **现象**：实机开启 `photo_fx` 柔光滤镜或胶片颗粒后，照片实时预览立即闪烁，无法正常显示效果（QEMU 中未暴露掉帧）。
- **根因**：旧版 `z52_photo_fx_lv_submit_before` 在槽 53 直接调用给单拍 JPEG 设计的标量 C 路径（`step=1` 下采样 + 逐像素双次 Murmur3 哈希），在实机 Cortex-A53 上每帧耗时约 25–60 ms，远超 60 FPS（16.6 ms）预算；且对整帧 Y 缓冲做一次性 `dcache_inv` / `dcache_clean_inv` 与 ISP 6 缓冲 DMA 环竞争。同时仅用 1 槽 `last_lv_y_pa` 去重且无并发 `busy` 锁，多缓冲重提与同 PA 新帧均会误判（同类问题见 [P-LV-02](#p-lv-02-disp-格式裁剪与重复帧)）。
- **修法**：`features/photo/photo_fx/photo_fx.c` 新增取景专用 AArch64 NEON 管线（`512+16` 字节零均值只读噪声砖 + `vpadalq_u8`/`vrhaddq_s8`/`vqmovun_s16` 向量化）与 L1D 热区按条带/按 8 行带流式缓存维护，将单帧耗时压回约 1–2 ms；复用 `z52_lv_pipe_cache()` 的非阻塞原子 `busy` 锁与 8 槽 FNV-1a 像素指纹环（`Z52_LV_OWNER_PHOTO_FX = 4`）。仅更新 `WL.PATCH`，无需重刷 Loader。
