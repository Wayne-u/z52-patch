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

- **现象**：首次刷写并加载后，释放模式键不弹出连拍栏，MENU 和 i 正常，重新插卡后恢复。
- **根因**：Loader 在原厂卡初始化完成前访问 SD，并在启动挂点 `0x40E86A04` 中做周期轮询，与原厂卡状态和按键路径竞争。
- **修法**：启动挂点不再做周期或 SD 轮询。`z52_fs.c` 访问前先非阻塞检查原厂卡初始化完成标志 `FW_SD_SLOT_INIT_DONE_VA`（`0x0A04A7F980[slot]`，来自 `0x40878E60 / 0x4087D914`），不探测未就绪的卡槽。加原子 `load_in_progress` 守卫，首次探测延后，`READ_ERR` 有界重试并在版本页显示 `(ERR: READ)`，未加载成功时支持拔插卡重试。另外，LUT 关闭时不再在启动阶段探测 15 个 LUT 文件，延后到打开 LUT 页时。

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

## 取景与 DMA

### P-LV-01 非缓存 DRAM 导致实机掉帧

- **现象**：QEMU 中流畅的伪色与 JPEG 烘焙，实机降到约 200–400 ms/帧。
- **根因**：实机页表与 `MAIR_EL1 @ 0x401606D0 = 0x00000044ffbb0400` 显示，`0x0840..0x08FF`（图像库 DRAM）和 `0x0A1940..0x0A3FFF`（LiveView 缓冲）为 `AttrIndx=4`（Normal Non-Cacheable）。旧代码把可缓存的 `0x0C..`/`0x0E..` 减回非缓存地址。QEMU TCG 不模拟缓存延迟。
- **修法**：CPU 访问 DMA 图像缓冲一律经 `z52_mem_to_cacheable(addr, len)` 转为 WB 别名（`0x0840..0x08FF → 0x0C40..0x0CFF`，`0x0A00..0x0A3F → 0x0E00..0x0E3F`），拒绝未映射空洞。读前 `z52_mem_dcache_inv()`，写后 `z52_mem_dcache_clean()`。实机伪色降到约 1.0–1.5 ms/帧。映射表见 [MMU 与 DMA](reference/FIRMWARE_FORMAT.md#mmu-与-dma)。

### P-LV-02 DISP 格式、裁剪与重复帧

- **现象**：(a) 部分视频/HDR 模式花屏绿条；(b) 裁剪偏移非零时底部异常或越界；(c) EVF/LCD 切换或静止画面下伪色红↔灰、绿↔粉闪烁；(d) N-Log 经旧版 CPU 3D LUT 出现色块。
- **根因**：
  1. 格式表 `0x416808E0`：`fmt=3` 为 8-bit NV16、`fmt=4` 为 8-bit NV12，`fmt=5` 是 10-bit NV12，`7..13` 也不是 8-bit。旧代码把它们当 8-bit 改写。
  2. 可见区域为 `0x0A02F8E144..E14A` 给出的 `[crop_x0, crop_x1) × [crop_y0, crop_y1)`，旧代码从 `crop_y0` 循环整帧 `buf_h` 行。
  3. RSZ 用 3–4 个缓冲循环提交，EVF+LCD 会重提交旧缓冲，1 槽去重漏检，伪色作用了两次。
  4. N-Log 的 Cb/Cr 集中在 `110..145`，16 档量化后只剩 2–3 个色块。
- **修法**：`runtime/z52_lv_pipe.c` 只处理 `fmt` 3/4；严格按裁剪框并校验步长与缓冲尺寸；8 槽去重环（按 `(y_pa, uv_pa)` 更新）加 8 点 FNV-1a 指纹，切换模式时递增 `lut_gen`；移除 CPU 3D LUT，视频监看用 DISP、照片预览用 `MIPU_LV`。

### P-LV-03 轮询 OSD 与帧提交

早期在 `0x41013668`（约 140 Hz）轮询绘制 Format 6 OSD，卡顿并与 HUD 冲突。现在伪色主入口在 DISP 锁前（槽 53），槽 17 作回退。回放和菜单的 `0x402DDDDC` 不能当取景入口。

### P-LV-04 JPEG 同地址去重与 QEMU 只写寄存器

- **现象**：QEMU 读不回 JPEG 寄存器 `0x15E20410..0x15E20434`。若照片 LUT 只按 `(y_pa, uv_pa)` 去重且不随帧重置，实机连拍复用同一 NV16 缓冲时第二张起漏烘焙。
- **根因**：`qemu-z63` 的 `z9lab` 对 `JPEG_0/1` 地址寄存器只做写桩。实机预检与正式编码在同一次拍摄内用相同地址触发两次，下一次拍摄也可能复用同一地址。
- **修法**：`photo_lut.c` 的去重状态有 4 tick TTL，在 LiveView 刷新、模式切换和重扫时复位。JPEG 烘焙走 WB 路径、17³ 四面体插值并完整维护 D-cache。QEMU 只核对挂点接线，像素与去重行为由 `tests/test_photo_lut.py` 的 C 行为测试覆盖。

## 色彩

### P-CLR-01 View Assist 双槽位与 g14

- **现象**：切 S-Log3 / Log3G10 后开 View Assist 或监看 LUT，部分场景不生效，或 `log` 与 `log_lut` 互相覆盖。
- **根因**：Mode-1 表有 `IX=0`（MAT `0x0A02810BA0/BB8`、CurA `0x0A02810F38/FB8`、CurB `0x0A02811938/9B8`）和 `IX=1`（MAT `0x0A02810CA8/CC0`、CurA `0x0A02811438/4B8`、CurB `0x0A02811E38/EB8`）两套，旧代码只写了一部分。SDR 下使用 Mode-0 表，开自定义 LUT 时要统一仲裁 Mode-0/1 所有权和 `g14`（`0x040018C6`）。
- **修法**：第二层驱动 `runtime/z52_disp_va.{h,c}` 独占 `+0xE000`。`log.c` 只注册 Mode-1 基线，`z52_log_lut.c` 按优先级覆盖 Mode-1 或 Mode-0，退出时还原原厂表与 `g14`，两个模块互不引用。

### P-CLR-02 宽色域蓝原色的负亮度截断

- **现象**：用“按 Rec.709 亮度向中性灰拉回、`lum <= 0` 置黑”的算法生成 Log → Rec.709 LUT，Log3G10 下纯蓝彩条变成 `(0,0,0)`，红绿高饱和色偏洋红或青。
- **根因**：S-Gamut3.Cine 与 REDWideGamutRGB 的蓝原色在马蹄图外的负 y 区，`M_src_to_709` 的蓝通道 Y 权重为负（`-0.1001` / `-0.1297`），强蓝格点算出负亮度。
- **修法**：`slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 改用 ACES 1.3 参考色域压缩（以 `max(R,G,B)` 计算距离，阈值 0.92）加高光滚降，中性灰节点 `icb == 8 && icr == 8` 零色偏。18% 灰为 `(113,113,113)`。

### P-CLR-03 LUT 槽全显示 Empty

- **现象**：实机 Loader 模式下冷启动或唤醒后，LUT 槽全部显示 Empty。
- **根因**：旧版 `Z52_LUT_SCRATCH_LOCK_VA` 位于 `0x0A165DFFFC`，Loader 冷启动不清零这段 LPDDR4，随机非零值让 `z52_lut_load_slot()` 一直返回 `Z52_LUT_ERR_BUSY`。
- **修法**：锁移到 `z52_core_ram_t.lut_scratch_lock`（`0x0A165F0098`），随 `z52_gate_early_reset_trampoline` 在冷启动和唤醒时清零。同时确认 LUT 路径为 `Z52/LUTS/{VIDEO,PHOTO}/LUT02..08.ZLUT`（无下划线）。

### P-CLR-04 跨机型色彩管线

对照[色彩管线](reference/ISP_COLOR.md)，检查 `MIPU_LV` 与 Still 调用点隔离、DISP 的 12-bit Q10 溢出和 EVF 独立校准，不要沿用 Z6 III 的数值。

## N-RAW

### P-NRAW-01 画幅切换与几何同步

只改 `rate_row`、`active` 和 `coded` 时，读出记录、缩减尺寸和传感器副本可能不同步。还要检查 `REC6`/`REC4`、`og_plan` 尾调用、`og_dims`、`og_sens_copy`、分类器、缓冲预算和文件头。返回取景时的重建见[传感器专题](reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理)。

### P-NRAW-02 跨机型移植

对照 [Z5 II 与 Z6 III 移植边界](reference/SENSOR_VIDEO.md#z5-ii-与-z6-iii-移植边界)，重点核对分类器、尺寸分支、尾跳、6K 回退和环形池预算。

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

- **现象**：6K 视频，或从 6K 视频切回照片档后，快速关机再开，按住释放模式键转拨轮能切换模式但横栏不显示。自动息屏唤醒后恢复，`WL.SKIP` 正常，4K 3:2 正常。
- **根因**：
  1. 关机状态机 `0x40D64354 → 0x40D64B88` 在未切断 PMIC 供电时会被中止，由 `0x40D64A3C` 在原 DRAM 上热恢复，不重走冷启动 `0x40D6C344`，也不重读 SNOR。外层电源状态在 `0x0A035B1458`（唯一写入点 `0x40D643BC → 0x40D645AC`：`1=RUNNING, 2=SHUTTING_DOWN, 3=RESUMING`）。调用槽 62 `0x40D6F958` 前，`0x40D64034(1, 5)` 已停止 UI（`0x40385D84(4)`）和属性系统（`0x410B266C(4)`）。
  2. 旧版槽 62 在关机时只修改影子副本，实时 RAM 留着 `FW_OG_NRAW_SIZE_VA == 6` 进入热恢复。
  3. `fw_prop_set_batch`（`0x403F8D74 → 0x410B18BC`）的 125 处原厂调用全部在 UI 线程，释放属性锁后会同步经 `0x403EC5E8 → 0x4038B794(1)` 改写无锁 UI 全局区。旧版在非 UI 的周期挂点 `0x41013668` 中提交恢复。
- **修法**：`z52_og_settings_before` 在 `power_state == 2` 时把需要转换的设置原位归一为 `size = 4`（及合法帧率和 Word 2 标记）并清 `restore_checked`，`regs[2]` 透传原厂 `hdr`；运行期保存仍走影子副本。`og_restore_once()` 移到 UI 线程槽 37（`flag_pred_eval`，`0x403A8D98`，before，不改 `regs[]`），只在视频档提交，`power_state >= 2` 时禁止提交，用原子交换保证只提交一次。
- **曾尝试但无效**：延后菜单文字初始化；连续 2 秒稳定取景后才恢复（按键计时）。

### P-PWR-03 关机后视频预设回退

- **现象**：新增视频格式下关机数秒再开，画面尺寸或帧率回到旧值。
- **根因**：手选格式时帧率和画幅标记只写进了兼容副本，当前 Word 2 没有。
- **修法**：手选时同步帧率和画幅标记到当前 Word 2，只改帧率也触发一次保存，重选同一设置不重复保存。保留槽 62 的尺寸码 6 → 4 兼容副本。

## 音频

### P-AUD-01 电子快门无声

- **现象**：开启非 Stock 预设后，电子快门（如 C15/C30）只有合焦蜂鸣音。旧版还覆写 `0x0A1C317980` / `0x0A1C319800` 污染蜂鸣音，原厂槽为空时 `slots_redirected_mask` 为 0。
- **根因**：
  1. `CaptureService.c`（`0x40F51FB0` / `0x40F406A8`）发声前检查设置 `0x220A`（`0x0A03EB4EF0`），Z5 II 隐藏了照相机声音前 3 行并在 `0x40473EA0` 默认置 0。
  2. `CaptureShutterSound.c`（`0x40F6FD5C`）读 `0x02001BBA`（`0x0A03EA8E90`）映射 `sound_id (6, 13, 17, 21, 25)`，但 `0x40E31BA4` 只对 `0..7` 有效，需要 `0x02001BBA = 0`（`sound_id 6` → 槽 7 `0x0A03A58820`）。
  3. 播放路径 `0x40E2E148` 检查快门音量 `0x0A03A586A4`，原厂与蜂鸣音音量 `0x0A03A586A0` 同步，关蜂鸣音会把快门音静音。
  4. DRAM 槽 8/9 是蜂鸣音缓冲，不是快门音。
- **修法**：在 `Z52_RAM_SHUTTER_SOUND_VA` 内开 64 B 对齐 WB 缓冲 `custom_pcm[7712]`（`dc cvac` 刷到 PoC），把动态槽 `0..7` 全部重定向过去，不动槽 8/9。启用自定义预设且静音模式 `0x06001BB2`（`0x0A03EA8E70`）为 0 时，置 `0x220A = 1`、`0x02001BBA = 0` 并提供快门音量。静音模式开启时保持 `0x220A = 0`，切回 Stock 全部还原。

## QEMU

### P-QEMU-01 N-RAW 与色彩管线仿真

1. N-RAW（含 16:9 与 OpenGate 3:2）走副 ISP1（`0x15140000`）+ `source2`（`engine1518[2]`），H.265 走 ISP0。原 `qemu-z63` 未开启 ISP1 并限制 `4096×2160` 16:9，进 N-RAW 即报 `BLK-FAM unmodeled write addr=0x15432004`。已在 `qemu-z63` 中放行到 `6144×4096` 与 3:2。
2. `qemu/run_z52.sh` 默认 `COLOR_PIPE="auto"`。设为 `off` 会旁路硬件 Log/View Assist 管线，看起来像 Log 不生效。
3. `scanout-dump` 只保存首次输出，按键前后对比用 `screendump`。

### P-QEMU-02 QMP 单客户端与 GDB 暂停

QMP 同一时刻只服务一个客户端，GDB 写内存会暂停 vCPU。规范见[测试指南](TESTING.md#qmp-单客户端与事件处理)。
