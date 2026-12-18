# 测试指南

本页是宿主测试、无头 QEMU 与 ROM 复核的操作手册。QEMU 使用 SD 桩、JPEG 寄存器桩和 TCG 计时，物理卡写入、成片、时序、带宽和散热只能在实机确认。故障根因见[PITFALLS](PITFALLS.md)，各版本结果见[CHANGELOG](CHANGELOG.md)。

## 宿主测试

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

[selftest.py](../tools/selftest.py) 依次执行宿主单测、AArch64 编译与重定位、原厂包重打包校验、全预设 dry-run 和文档检查。安装 Unicorn 2.1.4 后会额外运行原厂代码切片测试：

```bash
deps=$(mktemp -d)
python3 -m pip install --quiet --target "$deps" --only-binary=:all: unicorn==2.1.4
PYTHONPATH="$deps" python3 -B -m unittest \
  tests.test_wl_patch tests.test_raw_precapture tests.test_architecture_audit \
  tests.test_nraw_opengate tests.test_toolchain -v
PYTHONPATH="$deps" python3 -B tools/research/d0_static_closure.py --emulate
rm -rf "$deps"
```

## QEMU 快速验证

先按[构建步骤](../README.md)生成所需文件。默认工作区为 `~/z52-qemu-build`，需已有 `qemu-z63/build/qemu-system-aarch64` 和 `run_z52/nand_z52.img`。下例使用本地测试图 `build/colorchecker.raw`，也可省略 `--raw` 使用工作区已有的 `bars.raw`。

环境脚本见 [QEMU 构建](../qemu/setup_qemu.sh) 和 [NAND 初始化](../qemu/z52_nand_provision.py)。测试图可用 `python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw` 生成。

**静态启动与单次截屏**

```bash
./qemu/run_z52.sh --fw build/full/eg2270_full.bi \
  --raw build/colorchecker.raw --color-pipe auto \
  --headless --wake-hud --timeout 40 --out-png /tmp/z52.png
```

**动态注入与持续交互**需要两个终端。先启动 Loader v2 并保留 QMP 和 GDB 连接入口。

```bash
./qemu/run_z52.sh --fw build/loader/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto -display none -s
```

等取景画面启动后，在另一终端执行。`loader-inject` 推荐配合 `--manifest` 校验 v2 清单；状态命令使用同版、同预设静态构建的 RAM 布局，避免自动选中旧 manifest。

```bash
python3 tools/z52_ctl.py loader-inject build/sd_card/Z52/WL.PATCH \
  --manifest build/loader/loader_manifest.json
python3 tools/z52_ctl.py loader-status
python3 tools/z52_ctl.py --manifest build/full/manifest.json nraw-status
```

确认 `loaded=true`、`abi_version=2`、`last_status="OK"`，将 `patch_crc32`、`tick_count` 和 `hook_count` 与构建日志对照。运行时 `menu_count` 可为 0，不能据此判断生成的菜单失效。

**LUT 测试**使用独立目录。`QSD1` 负责补丁注入，`QSD2` 提供虚拟 LUT 文件。

```bash
qa_dir=$(mktemp -d)
python3 tools/cube2zlut.py --gen-test-pack "$qa_dir"
python3 tools/z52_ctl.py vfs-stage --dir "$qa_dir"
python3 tools/z52_ctl.py vfs-status
```

## 定向测试与运行时观测

[tools/selftest.py](../tools/selftest.py) 依次执行宿主单测、AArch64 编译与重定位、原厂包重打包校验和全预设 dry-run。只排查单个问题时可直接跑对应测试：

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_nraw_opengate tests.test_wl_patch tests.test_raw_precapture -v
python3 -m unittest tests.test_photo_lut tests.test_multi_menu -v
python3 tools/color_eval.py --raw build/colorchecker.raw --out-dir build/color_eval
```

`color_eval.py` 根据原厂和生成的曲线输出 `report.json`、Log 16-bit、CST Rec.709 和 VA 预览图。它适合离线比较三组曲线，不能替代面板或真实 JPEG 测量。

### CLI 控制

在已启动交互式 QEMU 的终端环境中执行。下例假定对应的是 `build/full` 的布局。写入动作会改变仿真状态，验证原厂菜单路径时只用查询命令。

```bash
z52ctl=(python3 tools/z52_ctl.py --manifest build/full/manifest.json)
"${z52ctl[@]}" status
"${z52ctl[@]}" menu-status
"${z52ctl[@]}" persist-status
"${z52ctl[@]}" log-status
"${z52ctl[@]}" arm
"${z52ctl[@]}" lut-set 4 rescan && "${z52ctl[@]}" lut-status
"${z52ctl[@]}" log-lut-set 2 force=1 rescan && "${z52ctl[@]}" log-lut-status
"${z52ctl[@]}" fc-set arri && "${z52ctl[@]}" fc-status
"${z52ctl[@]}" shutter-set leica && "${z52ctl[@]}" shutter-status
"${z52ctl[@]}" nraw-set low 4k3x2 force=1 && "${z52ctl[@]}" nraw-status
```

### 按键与时序

对应 `qemu-z63/hw/arm/nikon-z63-mcukeys.h`（Z5 II 5×6 `GPIOF` 矩阵与 GPIO 接线）：

| GUI 键盘快捷键 | 机身按键 / 功能 | `mcu-keys` Token |
| --- | --- | --- |
| `↑` / `↓` / `←` / `→` | 十字方向键（菜单导航） | `up` / `down` / `left` / `right` |
| `Enter` / 小键盘 `Enter` | `OK` 确认键 | `ok` |
| `M` / `I` / `D` / `P` | `MENU` / `i` 菜单 / `DISP` / `Playback` | `menu` / `i` / `disp` / `play` |
| `Backspace` / `Delete` | 删除键 (`Delete`) | `delete` |
| `V` | 照片 / 视频拨杆翻转 | `lever=photo` / `lever=video` |
| `H` / `Space` / `R` | 半按快门 / 全按快门 / 视频录制键 | `half` / `full` / `movie` |
| `A` / `F1` / `F2` | `AF-ON` / `Fn1` / `Fn2` | `af-on` / `fn` / `fn2` |
| `=` / `-` | 放大 / 缩小 | `zoom-in` / `zoom-out` |
| `W` / `S` / `Q` / `E` | 副选择器（摇杆）上 / 下 / 左 / 右 | `ss-up` / `ss-down` / `ss-left` / `ss-right` |

通过 QMP `qom-set /machine mcu-keys "<token>"` 另支持：`iso`、`exp-comp`、`picture-ctrl`、`release-mode`、`ss-center`、`dial-main=±N`、`dial-sub=±N`（`1..127`）、`mode=AUTO|P|S|A|M|U1|U2|U3`、`power=on|off`。（注意：`z52_qemu_overlay.patch` 未重映射 Z5 II 拨轮引脚，纯方向键切释放模式见下文速查。）

`release-mode` 对应 GPIOF 矩阵 (0,4)，MCU 报告 `+0x10` 使 `0x0A03FB48CC` 出现 `ID_SW1_RELEASE_MODE=0x08000000`。旧 overlay 把它映射到 (1,4)，即报告 `+0x33` 的 `ss-center`；旧二进制可用 `ss-center` 发送释放模式键。无卡仿真下原厂与补丁按住该键都不弹出释放模式栏，UI 测试改用 f1 把释放模式绑定到 i 菜单（见下文速查）。

以下为原版 TCG 环境的按键时长参考。主机负载会影响虚拟时间，完成条件以状态变化为准。

| 操作类型 | `hold`（按下时长） | `delay`（释放间隔） | 备注 |
| --- | ---: | ---: | --- |
| 常规方向键 (`up`/`down`/`left`/`right`) | `0.36s` | `0.25s`（`0.24–0.30s`） | 低于 `0.35s` 易漏键 |
| `ok` / 进入子页 (`right`) | `0.38s` | `0.50–0.80s` | 给子页渲染留足虚拟时间 |
| `menu` 首次唤醒 | `0.45s` | `0.90s` | 配合状态计数重试最多 5 次 |

### Z5 II QEMU 菜单坐标、光标记忆与纯方向键 C15 导航速查

在无头 QEMU 编写自动 UI 脚本时，以下已实测坐标与记忆规则可避免盲按错位：

1. **左侧标签栏 `screendump` 像素同步**（`1024×682` P6 PPM）：
   - 菜单已打开判据：`rgb(15, 350) < (60, 60, 60)`（深灰/黑色侧栏背景）；
   - 左侧标签栏 `x = 15` 黄色选中高亮条的 `y` 坐标依次为：照片 `45`、视频 `145`、自定义设定 `245`、回放 `345`、设定 `445`、网络 `545`、我的菜单 `645`。
2. **光标记忆规则**：
   - `0x01A` 照片拍摄、自定义设定分类与 `0x297` 设定菜单在同一次会话内**记住上次停留行**（例如 `0x01A` 初始在行 `0` 重置，进过行 `6` 画质模式后，下次重开仍停在行 `6`）；
   - 离开 `d3` 预拍设置页前，若直接按 `menu` 关闭菜单，下次重开会直接恢复到 `d3` 内页——须先按 **`left × 2`** 退回 `d` 分类再关菜单；
   - `f1`（自定义 `i` 菜单 12 宫格）须按 **`MENU`** 保存并退出（按 `left` 只是左移格子）。
3. **精确行位表（从 0 起算）**：
   - **`0x01A` 照片拍摄**：`0`=重置、`1`=存储文件夹（无卡灰显）、`2`=文件命名、`3`=插槽 2 作用、`4`=影像区域、`5`=色调模式、`6`=图像品质（`0x02D`）；
   - **`0x02D` 图像品质（13 项循环回绕列表！）**：`0=RAW+FINE★`、`6=RAW`、`10=NORMAL`（默认）、`12=BASIC`。**严禁盲目多按 `up` 试图顶到第 0 项**（会循环绕回尾部），必须按精确差值移动（`10→0`：`up × 10`；`0→6`：`down × 6`；`6→10`：`down × 4`）；
   - **自定义设定分类**：`0`=重置、`1=a`、`2=b`、`3=c`、`4=d`（进入 `d → row 2` 即 `d3` 预拍选项：预拍 `OFF/0.3s/0.5s/1s`，正拍 `MAX/1s/2s/3s`）、`5=e`、`6=f`（进入 `f → row 0` 即 `f1` 自定义 `i` 菜单；槽 0 默认 `Picture Control`，向下 `down × 24` 为 `レリーズモード` 释放模式，`down × 23` 为 `d3`）；
   - **`0x297` 设定菜单**：从顶部 `up × 1` 回绕至最底行「固件版本」；从最底行 `up × 3` 为「无存储卡时释放快门（`カードなし時レリーズ`）」（合成 `qemu/snor_user_z52.bin` 默认已是 `OK` / 允许释放）；`up × 13` 为「照相机声音」（`up × 12` 为静音模式，见坑 10）。
4. **纯方向键切换 C15 / C30（绕过未映射的 Z5 II 拨轮）**：
   - `z52_qemu_overlay.patch` 未重映射 Z5 II 的 `dial-main`/`dial-sub` 引脚；
   - 可通过 `f1` 将 `レリーズモード`（释放模式，`down × 24`）绑定到 `i` 菜单槽 0；随后在 LiveView 按 **`i → ok`** 即可呼出 7 格横向释放模式栏：`0=S, 1=CL, 2=CH, 3=CH+, 4=C15, 5=C30, 6=Self-timer`，方向键选中后按 `ok` 提交，再按 `i` 关闭回到 LiveView。
5. **QEMU SD 卡环境边界**：
   - `qemu-z63` 中 Z5 II SD1（`0x17820000`/`0x17828200`）在 `nikon-z63-storage.h` 硬编码 `CARD_INSERTED=0`，SD2（`0x17b00000`）为纯零 RAM，`cfexpress=on` 仅适用于 Z6 III，LiveView HUD 恒显示 `[ -E- ]`。`QSD1`/`QSD2` 仅为自制 Loader/LUT 内存邮箱，对原厂 FAT/VFS 不可见。因此任何需要真实 SD 卡落盘 DCIM `.NEF`/`.JPG` 与回放的用例均须在物理实机执行。

### RAM 轮询条件

| 状态结构 | 基址 (VA) | 关键轮询字段（字节偏移） | 典型用途 |
| --- | --- | --- | --- |
| `gate_state` | `0x0A165F0000` | `+0x00 magic (0x5A353247)`, `+0x08 state`, `+0x14 arm_source`, `+0x1C poll_count` | 确认补丁心跳存活及 `ARMED` 来源 |
| `persist_state` / Word 1 & 2 | `0x0A165F0040` / `0x0A03EA2374` (`0x0F0B`) & `0x0A03EA23C8` (`0x0F20`) | Word 1 (`FC/Shutter/N-RAW/Log`), Word 2 (`bits 0..3 photo_lut`, `bits 4..7 log_lut`, `0xA000` + CRC-8) | 验证双字 SNOR 持久化落盘与重启恢复 |
| `menu_state` | `0x0A165F0060` | `+0x00 video_entry_cnt`, `+0x04 video_refresh_cnt`, `+0x08 open_custom_cnt`, `+0x0C sub_entry_cnt`, `+0x10 pick_cnt`, `+0x14 active_custom_idx` | **UI 导航同步核心判据** |
| `lv_pipe_ctrl` | `0x0A165F00C0` | `+0x00 fc_lut_va`, `+0x18 fc_frames`, `+0x30 active_owner`, `+0x34 skip_count`, `+0x38 last_y_va` (`0x0C..`/`0x0E..`) | 确认伪色 WB 缓存路径与 8 槽去重环 |
| `raw_precapture` (`Z5RP`) | `0x0A165FB7C0`（`full`） | `+0x00 magic (0x5A355250)`, `ver`, `warm_init_count`, `active_count`, `first_error` | 验证 RAW 预拍初始化与资源账本（以同版 manifest `ram_slots` 为准） |
| `isp_mipu_state` | `0x0A165FD000` | `+0x00 magic (0x5A354D50)`, `active`, `fit_count`, `s1_apply_count`, `s2_apply_count` | 验证 Photo LUT 硬件 `MIPU_LV` |
| `disp_va_state` | `0x0A165FE000` | `+0x00 magic (0x5A355641)`, `m0_owner`, `m1_override_active`, `upload_count`, `cb_inv_count` | 验证 Video Log LUT 硬件 View Assist |
| `loader_state` | `0x0A165FF000` | `+0x00 magic (0x5A353244)`, `+0x04 abi_version (2)`, `+0x08 loaded`, `+0x1C tick_count`, `+0x20 hook_count`, `+0x2C last_status`, `+0x34 done`, `+0x38 loader_id`, `+0x3C active_slots` | 验证 Loader v2 状态机（`NO_FILE / BAD_ABI / BAD_ID / BAD_CRC / SKIPPED / OK`）与注册数 |

- **四大同步模式**：
  1. **打开视频主菜单**：循环按 `menu` 直到 `menu_state.video_entry_cnt > 0`（同时证明 `.data` 菜单钩子已生效，尤其适用于 `WL.PATCH` 动态加载后的首测）。
  2. **叶级子页 `OK` 确认返回（`ok_and_wait_parent`）**：按 `ok` 前记录 `before_ent = video_entry_cnt`，轮询直至 `video_entry_cnt > before_ent`（自动等完尼康原生 OK 确认闪烁与 pop-back），再等待 `~0.4s` 稳定。
  3. **`0x111` 视频文件类型切换提示框**：选中原厂 N-RAW 按 `ok` 后，尼康原生会弹出约 **2–3s 信息提示框**（"画面尺寸/帧频可能会改变"）再返回父页；需轮询 `video_entry_cnt > before_ent` 最多 `9s`，超时则补按一次 `ok` 关闭提示框。
  4. **未知行位探测（如 `0x2D5` 照相机声音）**：按 `right` 前记录 `open_custom_cnt`，若未递增则 `left + down` 尝试下一行，避免依赖脆弱行号。


## QEMU 自动化与原始启动参数

日常用 `qemu/run_z52.sh`。需要复现移植环境时，可按下面的参数直接启动。启动前确保相同运行目录没有其他 QEMU 实例。脚本每次复制 NAND，仅在缺少运行副本或指定 `--reset-settings` 时重新复制 SNOR。排查持久化时保留运行副本。

- `qemu/snor_user_z52.bin` → `~/z52-qemu-build/run_z52/snor_run.bin`
- `~/z52-qemu-build/run_z52/nand_z52.img` → `~/z52-qemu-build/run_z52/nand_run.img`
- 删除旧的 `qmp.sock`、`frame.ppm`、`z52_run.log`
- **精确启动参数**：
```bash
RUN_DIR="$HOME/z52-qemu-build/run_z52"
Z52_COLOR_PIPE=auto ~/z52-qemu-build/qemu-z63/build/qemu-system-aarch64 \
  -name z52-qa -cpu cortex-a53 -smp 4,maxcpus=5 \
  -bios build/full/eg2270_full.bi \
  -serial null -monitor none -display none \
  -machine "nikon-z63,snor-user=$RUN_DIR/snor_run.bin,nand=$RUN_DIR/nand_run.img,\
mcu-image=unpacked_z52/ex2270_010000.bi,\
mcu-wires=B14=a3:2+E3=a3:3+D12=a4:3+G6=a4:7+G8=a3:12+D7=a3:7,\
mcu-pins=D13=1:G7=1:E9=1:C2=0,\
z9-capture=on,z9-capture-raw=$RUN_DIR/bars.raw,\
gfx-skip-unmodelled=on,sio-sink=9:8:7:5" \
  -qmp "unix:$RUN_DIR/qmp.sock,server,nowait" \
  -s
```
- **关键点**：`mcu-wires` 必须用 Z5 II 接线（`B14=a3:2` 为 `TX_READY`，**严禁**将 `F4` 接入，否则冲突 `GPIOF` 按键矩阵）；`mcu-pins=D13=1:G7=1:E9=1:C2=0` 避免电池/USB-PD 误判插线。

**启动完成判据**：轮询 `z52_run.log` 出现 `"direct input (live view)"` 后再等待约 `3.5s` 让 UI/MCU 初始化稳定。

### QMP 单客户端与事件处理

- QEMU 的 `-qmp unix:.../qmp.sock,server,nowait` **同一时刻只服务一个 QMP 客户端**。
- **常见错误**：自动化脚本已长连接 `qmp.sock` 时，又通过 `subprocess` 调用 `python3 tools/z52_ctl.py status / menu-status`——`z52_ctl.py` 会重新连接同一个 `qmp.sock`，导致挂死或超时。
- **正确做法**：
  1. 在已有 QMP 连接上直接发 `human-monitor-command` 执行 HMP `xp /<N>wx <va>` 读取客体 RAM（与 `tools/z52_ctl.py` 的 `read_words()` 逻辑一致）；
  2. `cmd()` 接收循环必须主动丢弃异步事件包（`if "event" not in r: return r`），防止 `STOP`/`RESUME`/`SHUTDOWN` 事件打乱请求-响应配对。

### GDB RSP 内存注入会暂停 QEMU（必须 `cont` 恢复）

- `tools/z52_ctl.py` 中的 `loader-inject`、`vfs-stage`、`arm`/`disarm`、`*-set` 以及 `gdb_write_bytes()` / `gdb_write_u32()` 通过 GDB RSP（`127.0.0.1:1234`）向客体虚拟内存写入数据：
  - **QEMU 单文件 SD 邮箱 (`"QSD1"`)**：
    - 邮箱头 `0x0A165E0000`（64 B，`magic = 0x51534431 "QSD1"`，inline 负载紧跟在 `+0x40`，上限 `0xFFC0` B）；
    - 超大负载（`> 0xFFC0` B，如完整 `WL.PATCH`）写入扩展区 `0x0A18000000` 并在邮箱头 `payload_va` 填入该地址；
    - 注入后需清零 `LOADER_STATE_VA + 0x34`（`0x0A165FF034`，`done = 0`）以重新唤醒加载器轮询。
  - **QEMU 多文件虚拟 SD (`"QSD2"`, 用于 8 槽 Photo/Video `.ZLUT v2/v3` 联测)**：
    - 目录区位于暂存页顶端 4 KB **`0x0A165EF000`**（`2,112 B`：`64 B` 头 `{magic=0x51534432, count, generation, reserved[13]}` + `32 × 64 B` 目录项 `{u64 payload_va, u32 payload_size, u32 flags, char rel_path[48]}`），文件负载 64 B 对齐存放在 **`0x0A18200000+`**（与 `QSD1` 的 `0x0A18000000` 相隔 2 MB 互不干扰）；
    - 写入顺序必须为 **负载 → 目录项 → 最后写头并递增 `generation`**，固件检测到 `z52_lut_vfs_generation()` 变化即原子热重载，无需重启 QEMU；
    - 投递命令见上文 LUT 测试。
- **致命坑**：只要 GDB 客户端连入 `1234` 端口执行内存写，QEMU vCPU 会**隐式暂停（`running=false`）**；即便随后发 `D`（detach），在某些时序下 QEMU 仍可能停在停止态，导致 `loader_state` / `gate_state` 永远不推进。
- **强制规范**：每次 GDB 写入完成后，**必须**通过 QMP 发送 `cont`（独立运行 `tools/z52_ctl.py` 时默认已自动补发非阻塞 `cont`，脚本内自持 QMP 连接时可传 `--no-cont` 并由脚本统一 `cont`），并在等待循环中检查 `query-status`（若 `running == False` 自动补发 `cont`）。

### 实时 `screendump` 与一次性 `scanout-dump` 的区别

| 机制 | 启用方式 | 行为差异 | 适用场景 |
| --- | --- | --- | --- |
| `scanout-dump` | `-machine ...,scanout-dump=frame.ppm` | **一次性**：仅在首次显示扫描输出时落盘一次，后续菜单切换不会更新 | `./qemu/run_z52.sh --headless` 快速开机冒烟 |
| QMP `screendump` | `{"execute": "screendump", "arguments": {"filename": ".../live_snap.ppm"}}` | **按需实时**：每次调用均捕获当前 LCD 帧缓冲为 P6 PPM，可无限次连拍 | 多步骤菜单/子页/状态机自动化视觉回归 |

> 配合纯 Python `struct + zlib` 将 P6 PPM 转为 PNG，零第三方依赖（无需 Pillow）。


### 可复用的 QMP / GDB 脚本

[tools/qemu_harness.py](../tools/qemu_harness.py) 提供 QMP 连接、按键、`screendump` 截图（PPM 转 PNG，无第三方依赖）、`ok_and_wait_parent`、`wait_loader` 和 QSD1 邮箱注入。从仓库根目录导入使用。持有 QMP 连接时通过已有连接发送 `cont`，`inject_mailbox` 返回后必须立即恢复 vCPU。

```python
from pathlib import Path
from tools.qemu_harness import RUN_DIR, Z52Qmp, inject_mailbox

q = Z52Qmp(RUN_DIR / "qmp.sock")
inject_mailbox(b"Z52/WL.PATCH", Path("build/sd_card/Z52/WL.PATCH").read_bytes())
q.cmd("cont")
print(q.wait_loader("OK"))
q.key("menu", hold=0.45, delay=0.9)
q.snap(Path("/tmp/menu.png"))
```

## 复核 ROM 调用点

以下示例从仓库根目录的 Python 环境执行。用 `Image` 读取 VA，再封装带可执行节的 ELF64，便于 `llvm-objdump-21` 显示正确的分支目标。

```python
import struct, subprocess, tempfile
from pathlib import Path
from z52patch.image import Image

image = Image(Path("unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
va, size = 0x40F4F034, 16
code = image.read(va, size)
header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01" + bytes(9),
                     2, 183, 1, va, 64, 120 + size, 0, 64, 56, 1, 64, 2, 0)
segment = struct.pack("<IIQQQQQQ", 1, 5, 120, va, va, size, size, 0x1000)
section = struct.pack("<IIQQQQIIQQ", 0, 1, 6, va, 120, size, 0, 0, 4, 0)
with tempfile.NamedTemporaryFile() as f:
    Path(f.name).write_bytes(header + segment + code + bytes(64) + section)
    subprocess.run(["llvm-objdump-21", "-d", f.name], check=True)
```
