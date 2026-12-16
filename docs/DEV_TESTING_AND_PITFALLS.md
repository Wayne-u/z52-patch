# Nikon Z5 II (C1.20) 自动化测试工作流、脚本模板与开发避坑指南

> 本文档面向 Z5 II C1.20 自制固件开发与回归测试，总结已实测验证的 **无头 QEMU 自动化测试范式、QSD1/QSD2 虚拟 SD 投递、可复用脚本模板、工具链自检流程**，以及开发与实机排障过程中真实踩过的 **27 类关键工程坑与根因修复方案**。
>
> 相关参考：[docs/README.md](README.md) · [Z52_TECHNICAL_NOTES.md](Z52_TECHNICAL_NOTES.md) · [Z52_UI_AND_MENU_RE.md](Z52_UI_AND_MENU_RE.md) · [Z52_ISP_DISP_COLOR_RE.md](Z52_ISP_DISP_COLOR_RE.md) · [Z52_IMX410_SENSOR_MODES.md](Z52_IMX410_SENSOR_MODES.md) · [FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md)

---

## 一、自动化 QEMU 测试工作流与脚本模板

### 1.1 启动无头 QEMU（QMP + GDB Stub）

自动化测试需使用**无头模式**并同时开启 **Unix QMP**（按键控制、读内存、截屏、状态查询）与 **GDB Stub (`-s`, TCP `:1234`)**（写入 RAM / 投递 `WL.PATCH` 邮箱）：

- **前置清理**：每次测试从干净基线复制运行期镜像，避免前一次测试写入的 SNOR 设置（如静音模式、持久化位域）或残留套接字污染本次结果：
  - `qemu/snor_user_z52.bin` → `~/z52-qemu-build/run_z52/snor_run.bin`
  - `~/z52-qemu-build/run_z52/nand_z52.img` → `~/z52-qemu-build/run_z52/nand_run.img`
  - 删除旧的 `qmp.sock`、`frame.ppm`、`z52_run.log`
- **精确启动参数**：
  ```bash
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
  - **启动完成判据**：轮询 `z52_run.log` 出现 `"direct input (live view)"` 后再等待约 `3.5s` 让 UI/MCU 初始化稳定。
  - **日常快速单次验证**：可直接复用 `./qemu/run_z52.sh --fw <bi> --headless --wake-hud [--trace <va>] [--reset-settings]`。

### 1.2 QMP 单客户端铁律（禁止双连 `qmp.sock`）

- QEMU 的 `-qmp unix:.../qmp.sock,server,nowait` **同一时刻只服务一个 QMP 客户端**。
- **常见错误**：自动化脚本已长连接 `qmp.sock` 时，又通过 `subprocess` 调用 `python3 tools/z52_ctl.py status / menu-status`——`z52_ctl.py` 会重新连接同一个 `qmp.sock`，导致挂死或超时。
- **正确做法**：
  1. 在已有 QMP 连接上直接发 `human-monitor-command` 执行 HMP `xp /<N>wx <va>` 读取客体 RAM（与 `tools/z52_ctl.py` 的 `read_words()` 逻辑一致）；
  2. `cmd()` 接收循环必须主动丢弃异步事件包（`if "event" not in r: return r`），防止 `STOP`/`RESUME`/`SHUTDOWN` 事件打乱请求-响应配对。

### 1.3 GDB RSP 内存注入会暂停 QEMU（必须 `cont` 恢复）

- `tools/z52_ctl.py` 中的 `loader-inject`、`vfs-stage`、`arm`/`disarm`、`*-set` 以及 `gdb_write_bytes()` / `gdb_write_u32()` 通过 GDB RSP（`127.0.0.1:1234`）向客体虚拟内存写入数据：
  - **QEMU 单文件 SD 邮箱 (`"QSD1"`)**：
    - 邮箱头 `0x0A165E0000`（64 B，`magic = 0x51534431 "QSD1"`，inline 负载紧跟在 `+0x40`，上限 `0xFFC0` B）；
    - 超大负载（`> 0xFFC0` B，如完整 `WL.PATCH`）写入扩展区 `0x0A18000000` 并在邮箱头 `payload_va` 填入该地址；
    - 注入后需清零 `LOADER_STATE_VA + 0x34`（`0x0A165FF034`，`done = 0`）以重新唤醒加载器轮询。
  - **QEMU 多文件虚拟 SD (`"QSD2"`, 用于 8 槽 Photo/Video `.ZLUT v2` 联测)**：
    - 目录区位于暂存页顶端 4 KB **`0x0A165EF000`**（`2,112 B`：`64 B` 头 `{magic=0x51534432, count, generation, reserved[13]}` + `32 × 64 B` 目录项 `{u64 payload_va, u32 payload_size, u32 flags, char rel_path[48]}`），文件负载 64 B 对齐存放在 **`0x0A18200000+`**（与 `QSD1` 的 `0x0A18000000` 相隔 2 MB 互不干扰）；
    - 写入顺序必须为 **负载 → 目录项 → 最后写头并递增 `generation`**，固件检测到 `z52_lut_vfs_generation()` 变化即原子热重载，无需重启 QEMU；
    - 命令行一键投递测试包：
      ```bash
      python3 tools/cube2zlut.py --gen-test-pack /tmp/z52_zlut_qa   # 生成 8 Photo + 7 Video .ZLUT v2 (14,803 B)
      python3 tools/z52_ctl.py vfs-stage --dir /tmp/z52_zlut_qa    # 写入 QSD2 并自动递增 generation
      python3 tools/z52_ctl.py vfs-status                          # 核对目录项与 generation
      ```
- **致命坑**：只要 GDB 客户端连入 `1234` 端口执行内存写，QEMU vCPU 会**隐式暂停（`running=false`）**；即便随后发 `D`（detach），在某些时序下 QEMU 仍可能停在停止态，导致 `loader_state` / `gate_state` 永远不推进。
- **强制规范**：每次 GDB 写入完成后，**必须**通过 QMP 发送 `cont`（独立运行 `tools/z52_ctl.py` 时默认已自动补发非阻塞 `cont`，脚本内自持 QMP 连接时可传 `--no-cont` 并由脚本统一 `cont`），并在等待循环中检查 `query-status`（若 `running == False` 自动补发 `cont`）。

### 1.4 TCG 虚拟时间与按键防抖时序

- 在 TCG 软件仿真下，客体虚拟时钟慢于宿主机挂钟时间（通常慢 3–5 倍）。
- Z5 II 机身 MCU 的 `GPIOF` 5×6 按键矩阵固件防抖窗口约为 **70–90 ms 虚拟时间**；宿主机 `time.sleep(0.08)` 往往不足一次防抖而被丢弃，或造成相邻连按合并。
- **实测稳定的 QMP 按键参数**（`qom-set /machine mcu-keys`）：

| 操作类型 | `hold`（按下时长） | `delay`（释放间隔） | 备注 |
| --- | ---: | ---: | --- |
| 常规方向键 (`up`/`down`/`left`/`right`) | `0.36s` | `0.25s`（`0.24–0.30s`） | 低于 `0.35s` 易漏键 |
| `ok` / 进入子页 (`right`) | `0.38s` | `0.50–0.80s` | 给子页渲染留足虚拟时间 |
| `menu` 首次唤醒 | `0.45s` | `0.90s` | 配合状态计数重试最多 5 次 |

### 1.5 确定性状态同步判据（取代脆弱的盲 `sleep`）

与其堆砌大号 `time.sleep()`，应通过 QMP HMP `xp` 轮询共享状态 RAM（偏移定义见 `runtime/z52_ram.h` 与 `build/<name>/manifest.json` 的 `ram_slots`）：

| 状态结构 | 基址 (VA) | 关键轮询字段（`uint32_t` 偏移） | 典型用途 |
| --- | --- | --- | --- |
| `gate_state` | `0x0A165F0000` | `+0x00 magic (0x5A353247)`, `+0x08 state`, `+0x14 arm_source`, `+0x1C poll_count` | 确认补丁心跳存活及 `ARMED` 来源 |
| `persist_state` / Word 1 & 2 | `0x0A165F0040` / `0x0A03EA2374` (`0x0F0B`) & `0x0A03EA23C8` (`0x0F20`) | Word 1 (`FC/Shutter/N-RAW/Log`), Word 2 (`bits 0..3 photo_lut`, `bits 4..7 log_lut`, `0xA000` + CRC-8) | 验证双字 SNOR 持久化落盘与重启恢复 |
| `menu_state` | `0x0A165F0060` | `+0x00 video_entry_cnt`, `+0x04 video_refresh_cnt`, `+0x08 open_custom_cnt`, `+0x0C sub_entry_cnt`, `+0x10 pick_cnt`, `+0x14 active_custom_idx` | **UI 导航同步核心判据** |
| `lv_pipe_ctrl` | `0x0A165F00C0` | `+0x00 fc_lut_va`, `+0x18 fc_frames`, `+0x30 active_owner`, `+0x34 skip_count`, `+0x38 last_y_va` (`0x0C..`/`0x0E..`) | 确认伪色 WB 缓存路径与 4 槽去重环 |
| `isp_mipu_state` | `0x0A165FD000` | `+0x00 magic (0x5A354D50)`, `active`, `fit_cnt`, `s1_hits`, `s2_hits` | 验证 Photo LUT 0%-CPU 硬件 `MIPU_LV` |
| `disp_va_state` | `0x0A165FE000` | `+0x00 magic (0x5A355641)`, `m0_owner`, `m1_override`, `uploads`, `cb_inv_cnt` | 验证 Video Log LUT 0%-CPU 硬件 View Assist |
| `loader_state` | `0x0A165FF000` | `+0x00 magic (0x5A353244)`, `+0x08 loaded`, `+0x1C tick_cnt`, `+0x20 hook_cnt`, `+0x2C last_status`, `+0x30 probe_ticks`, `+0x34 done` | 验证 `NO_FILE / BAD_CRC / BAD_ID / SKIPPED / OK` 及注册数 |

- **四大同步模式**：
  1. **打开主菜单**：循环按 `menu` 直到 `menu_state.video_entry_cnt > 0`（同时证明 `.data` 菜单钩子已生效，尤其适用于 `WL.PATCH` 动态加载后的首测）。
  2. **叶级子页 `OK` 确认返回（`ok_and_wait_parent`）**：按 `ok` 前记录 `before_ent = video_entry_cnt`，轮询直至 `video_entry_cnt > before_ent`（自动等完尼康原生 OK 确认闪烁与 pop-back），再等待 `~0.4s` 稳定。
  3. **`0x111` 视频文件类型切换提示框**：选中 N-RAW 3:2/16:9 按 `ok` 后，尼康原生会弹出约 **2–3s 信息提示框**（"画面尺寸/帧频可能会改变"）再返回父页；需轮询 `video_entry_cnt > before_ent` 最多 `9s`，超时则补按一次 `ok` 关闭提示框。
  4. **未知行位探测（如 `0x2D5` 照相机声音）**：按 `right` 前记录 `open_custom_cnt`，若未递增则 `left + down` 尝试下一行，避免依赖脆弱行号。

### 1.6 实时 `screendump` 与一次性 `scanout-dump` 的区别

| 机制 | 启用方式 | 行为差异 | 适用场景 |
| --- | --- | --- | --- |
| `scanout-dump` | `-machine ...,scanout-dump=frame.ppm` | **一次性**：仅在首次显示扫描输出时落盘一次，后续菜单切换不会更新 | `./qemu/run_z52.sh --headless` 快速开机冒烟 |
| QMP `screendump` | `{"execute": "screendump", "arguments": {"filename": ".../live_snap.ppm"}}` | **按需实时**：每次调用均捕获当前 LCD 帧缓冲为 P6 PPM，可无限次连拍 | 多步骤菜单/子页/状态机自动化视觉回归 |

> 配合纯 Python `struct + zlib` 将 P6 PPM 转为 PNG，零第三方依赖（无需 Pillow）。

### 1.7 可复用自动化测试脚本模板

```python
#!/usr/bin/env python3
"""Minimal reusable headless QEMU QMP + GDB test harness for Nikon Z5 II C1.20."""
from __future__ import annotations

import json, re, shutil, socket, struct, subprocess, sys, time, zlib
from pathlib import Path

ROOT = Path("/home/wayne/Z52_CUSTOM_FIRMWARE")
sys.path.insert(0, str(ROOT))
from firmware.z52_c120.symbols import STATE_RAM_VA
from tools.z52_ctl import (
    LOADER_STATE_VA, QEMU_EXT_PAYLOAD_VA, QEMU_STAGING_VA,
    gdb_write_bytes, gdb_write_u32,
)

RUN_DIR = Path.home() / "z52-qemu-build" / "run_z52"
QEMU_BIN = Path.home() / "z52-qemu-build" / "qemu-z63" / "build" / "qemu-system-aarch64"
MENU_VA = STATE_RAM_VA + 0x60  # 0x0A165F0060
LOADER_ST = {
    0x00: "IDLE", 0x01: "OK", 0x02: "NO_FILE", 0x03: "READ_ERR",
    0x04: "BAD_HDR", 0x05: "BAD_ABI", 0x06: "BAD_ID", 0x07: "BAD_CRC",
    0x0E: "INIT_FAIL", 0x0F: "SKIPPED",
}


def ppm_to_png(ppm: Path, png: Path) -> None:
    with open(ppm, "rb") as f:
        f.readline()
        line = f.readline()
        while line.startswith(b"#"):
            line = f.readline()
        w, h = map(int, line.split())
        f.readline()
        rgb = f.read()
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + rgb[y * w * 3 : (y + 1) * w * 3] for y in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


class Z52Qmp:
    def __init__(self, sock_path: Path) -> None:
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(10.0)
        self.s.connect(str(sock_path))
        self._buf = b""
        self._recv()
        self.cmd("qmp_capabilities")

    def _recv(self) -> dict:
        while b"\n" not in self._buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError("QMP closed")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return json.loads(line.decode())

    def cmd(self, execute: str, arguments: dict | None = None) -> dict:
        msg: dict = {"execute": execute}
        if arguments is not None:
            msg["arguments"] = arguments
        self.s.sendall((json.dumps(msg) + "\n").encode())
        while True:
            r = self._recv()
            if "event" not in r:  # skip async STOP/RESUME/SHUTDOWN events
                return r

    def read_words(self, va: int, count: int) -> list[int]:
        out = self.cmd("human-monitor-command", {"command-line": f"xp /{count}wx {va:#x}"}).get("return", "")
        words = [int(t, 16) for ln in out.splitlines() if ":" in ln for t in re.findall(r"0x[0-9a-fA-F]+", ln.split(":", 1)[1])]
        return words[:count]

    def key(self, name: str, count: int = 1, hold: float = 0.36, delay: float = 0.25) -> None:
        for _ in range(count):
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": name})
            time.sleep(hold)
            self.cmd("qom-set", {"path": "/machine", "property": "mcu-keys", "value": ""})
            time.sleep(delay)

    def snap(self, out_png: Path, wait: float = 0.45) -> None:
        time.sleep(wait)
        ppm = RUN_DIR / "live_snap.ppm"
        ppm.unlink(missing_ok=True)
        self.cmd("screendump", {"filename": str(ppm)})
        if ppm.exists():
            ppm_to_png(ppm, out_png)

    def ok_and_wait_parent(self, timeout: float = 6.0) -> bool:
        before = self.read_words(MENU_VA, 1)[0]
        self.key("ok", 1, hold=0.38, delay=0.30)
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.read_words(MENU_VA, 1)[0] > before:
                time.sleep(0.40)
                return True
            time.sleep(0.15)
        return False

    def wait_loader(self, expect: str, timeout: float = 20.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self.cmd("query-status").get("return", {}).get("running", True):
                self.cmd("cont")  # resume if GDB stub left vCPUs paused
            w = self.read_words(LOADER_STATE_VA, 14)
            st = {"loaded": bool(w[2]), "tick_cnt": w[7], "hook_cnt": w[8], "status": LOADER_ST.get(w[11], hex(w[11]))}
            if st["status"] == expect:
                return st
            time.sleep(0.4)
        raise TimeoutError(f"Loader did not reach {expect}: {st}")


def inject_mailbox(rel_path: bytes, payload: bytes, gdb_port: int = 1234) -> None:
    payload_va = 0 if len(payload) <= 0xFFC0 else QEMU_EXT_PAYLOAD_VA
    dst_va = (QEMU_STAGING_VA + 64) if payload_va == 0 else payload_va
    if payload:
        gdb_write_bytes("127.0.0.1", gdb_port, dst_va, payload)
    rel = rel_path + bytes(32 - len(rel_path))
    hdr = struct.pack("<IIIIQQ32s", 0x51534431, 1, len(payload), 0, payload_va, 0, rel)
    gdb_write_bytes("127.0.0.1", gdb_port, QEMU_STAGING_VA, hdr)
    gdb_write_u32("127.0.0.1", gdb_port, LOADER_STATE_VA + 0x34, 0)  # re-arm probe (done=0)
    # Caller MUST invoke q.cmd("cont") right after!
```

### 1.8 单元测试与工具链全链路自检

每次修改工具链、运行时或功能模块后，先跑纯宿主机门禁再跑 QEMU 集成测试：

```bash
# 1. 全套 5 阶段工具链自检（必跑门禁：当前 64/64 单元测试）
python3 tools/selftest.py
#   [1/5] 发现并执行 tests/test_*.py 全部宿主机单元测试（特征依赖/冲突、分配器、Hook总线、9选项动态菜单、8槽LUT/SNOR Word 2、N-RAW 46站位/Shutter/FC、64槽加载器/53活跃槽与纯RO WL.PATCH loader_id=0x66fbc9fa）
#   [2/5] host clang AArch64 交叉编译 + ELF 重定位（校验命名 FW_FUNCS 解析）
#   [3/5] Image 零洞检查 + AES-256-CTR/加盐SHA-1/CRC16 重打包 + 独立 verify_package_pair 双向校验
#   [4/5] 所有 PRESETS（base/log/default/full）dry-run 构建与洞/RAM 统计
#   [5/5] 全量通过门禁

# 2. 单独快速跑某个模块测试
python3 -m unittest discover -s tests -v
python3 -m unittest tests/test_photo_lut.py tests/test_multi_menu.py tests/test_nraw_opengate.py tests/test_wl_patch.py -v
```

---

## 二、Z5 II C1.20 真实开发踩坑与根因修复清单

### 坑 1：`.data` 段 VA 到文件偏移的 `DATA_DELTA` 手算出错

- **现象**：读取或修改 `.data` 页描述符（如 `0x0A028C35D0`）时读到全零或错位字节。
- **根因**：`eg2270_0120i0.bi` 中 `.text`/`.rodata` 基址为 `0x40160000`（文件偏移 `0x0`），而 `.data` 虚拟地址为 **`0x0A02808000`**，对应文件偏移 **`0x482B000`**，两者差值为 **`DATA_DELTA = 0x0A02808000 - 0x482B000 = 0x9FDFDD000`**（手算极易把 `0x9FDFDD000` 误算成 `0x9FDFFD000`）。
- **已验证修复**：**绝不手算偏移**；所有脚本和补丁构建统一通过 `z52patch.image.Image`（`read`/`u32`/`u64`/`put`）或 `z52patch.image.va_to_offset(va)` / `extent(va, len)` 访问，由 `firmware/z52_c120/package.json` 单一数据源驱动并自动拦截跨地址域越界。

### 坑 2：`llvm-objdump-21` 不支持 `-b binary`，且 `--adjust-vma` 在 LLVM 21 下会报错/错乱分支目标

- **现象**：执行 `llvm-objdump-21 -b binary -m aarch64 -D slice.bin` 直接报错退出；给 `ET_REL` 对象传 `--adjust-vma <va>` 在 LLVM 21 下同样可能报错或导致 PC 相对分支地址计算偏移。
- **根因**：LLVM `llvm-objdump` 仅接受标准对象容器，且 `ET_EXEC` 单个 `PT_LOAD` 段（`p_vaddr = p_paddr = va`）自带准确基址，无需 `--adjust-vma`。
- **已验证修复**：用 10 行 Python 给裸固件切片包一层最小 **ELF64 AArch64 `ET_EXEC`**（`e_type=2`, `e_machine=183`, 单个 `PT_LOAD` `p_vaddr=va`，基址 `0x40160000`），直接调用 `llvm-objdump-21 -d`（**切勿使用 `--adjust-vma`**）：
  ```python
  import struct, subprocess, tempfile
  from pathlib import Path

  def disasm_slice(fw_bytes: bytes, va: int, size: int) -> str:
      off = va - 0x40160000
      code = fw_bytes[off : off + size]
      code_off = 64 + 56  # EHDR(64) + PHDR(56)
      ehdr = struct.pack("<16sHHIQQQIHHHHHH",
          b"\x7fELF\x02\x01\x01" + bytes(9), 2, 183, 1, va, 64, 0, 0, 64, 56, 1, 0, 0, 0)
      phdr = struct.pack("<IIQQQQQQ", 1, 5, code_off, va, va, len(code), len(code), 0x1000)
      with tempfile.NamedTemporaryFile(suffix=".elf") as f:
          Path(f.name).write_bytes(ehdr + phdr + code)
          return subprocess.check_output(["llvm-objdump-21", "-d", f.name], text=True)
  ```

### 坑 3：常驻加载器与 `WL.PATCH` 的纯只读（Pure-RO）约束

- **现象**：向 `runtime/` 或 `features/` 添加可写静态变量或非双重 `const` 指针数组（如 `static const char *paths[] = {...};`）后，链接失败并报 `Mutable or non-PROGBITS section not allowed: .data / .bss / .data.rel.ro`。
- **根因**：常驻加载器与静态固件直接链接在闪存 ROX 代码洞，`z52patch/linker.py`（`link_elfs`）强制校验所有分配节必须满足 `sh_type == SHT_PROGBITS && !(sh_flags & SHF_WRITE)`；当前 `WL.PATCH` 同样保持 100% Pure-RO（`data=0 B, bss=0 B`）。
- **已验证修复**：
  1. 零 `.data` / 零 `.bss` / 零 `.data.rel.ro`：所有运行期可变状态统一放在固定 RW RAM 结构体（`Z52_STATE_RAM_VA`、`RamAllocator` 槽位及 `+0xD000/+0xE000/+0xF000` 驱动槽），通过 `magic` 字段做首次懒初始化；
  2. 避免可写静态指针数组，改用内联 `if` 分支、`static const` 纯标量数组或双重 `const`（`static const char *const arr[]`）。

### 坑 4：FAT32 8.3 短文件名回退（`WL.PATCH` 找不到）

- **现象**：exFAT 卡可正常识别 `Z52\WL.PATCH` 与 `Z52\WL.SKIP`，但在部分 FAT32 格式化卡或旧驱动路径下 `fw_fs_file_exists` 返回不存在。
- **根因**：`.PATCH`（5 字符扩展名）与 `.SKIP`（4 字符扩展名）超出 FAT 8.3 规范，当固件走短名目录项查找时会被映射为 `WL~1.PAT` / `WL.PAT`。
- **已验证修复**：在 `runtime/z52_loader.c` 的 `loader_find_patch_path()` 与 `loader_skip_requested()` 中按固定优先级回退探测：
  - 补丁包：`Z52\WL.PATCH` → `Z52\WL~1.PAT` → `Z52\WL.PAT`
  - 跳过标志：`Z52\WL.SKIP` → `Z52\WL~1.SKI` → `Z52\WL.SKI`

### 坑 5：叶级子页 `PageDesc +0x20..+0x30` 视口几何错位/黑屏

- **现象**：复用 Photo 域子页 `0x0BC` 时主体全黑无选项；复用 Custom 域 `0x23F` 或 Setup 域 `0x2D7` 时选项列表整体偏移或顶部出现异常空隙。
- **根因**：页描述符 `+0x20..+0x37` 存放列表滚动画布几何 `(u16 count, rect1{x,y,w,h}, rect2{x,y,w,h})`。原厂 `0x0BC` 两个矩形全为 `0x0`；`0x23F` 为 `x=0, y=0x74`；`0x2D7` 为 `y=0x74`（预留副标题区）。
- **已验证修复**：在 `runtime/z52_menu_kit.c` 的 `set_sub_descriptor_for()` 中，凡切入自定义选项列表，均统一写入源自 `0x114` 的标准画布参数（`x=76, y=58, w=708, h=480`）：
  - `+0x00 = FW_SUB_HDR_CLEAN_LIST` (`0x80001008`)
  - `+0x20 = FW_SUB_GEOM_CLEAN_20 | count` (`0x02C4003A004C0000 | count`)
  - `+0x28 = FW_SUB_GEOM_CLEAN_28` (`0x02C4003A004C01E0`)
  - `+0x30 = FW_SUB_GEOM_CLEAN_30` (`0x00000000000001E0`)

### 坑 6：`0x0BC` 缺失实体 OK 键事件 `0x2B7`

- **现象**：进入 Photo 域自定义子页 `0x0BC` 后，方向键可移动光标，但按机身实体 **OK** 键毫无反应（仅右键或触摸有效）。
- **根因**：原厂 `0x0BC` 事件转移表省略了硬件 OK 事件码 **`0x2B7`**，且夹带页面专用事件（`0x18C`、`0x113`、`0x2DC`）。
- **已验证修复**：4 个菜单域的叶级子页（`0x0BC` / `0x114` / `0x23F` / `0x2D7`）全部统一克隆 **`0x114` 的标准 14 项 OK 事件转移表**（同时包含 `0x2B2` 右键、`0x2B7` 实体 OK、`0x2DA` 触摸确认 → 回调 `z52_menu_pick_custom` → `0x6E3` 返回父页）。

### 坑 7：中文/CJK 字库（`lang=8`）下 ASCII 小写 `'q'` 渲染成图标

- **现象**：中文界面下，菜单标题 `"Video quality"` 中的小写字母 `'q'` 变成了一个带框实心方块图标（`[■]`）。
- **根因**：尼康 29 语言表（`0=JP`, `1=EN`, `8=ZH-CN`）中，中文界面调用 `fw_font_face(8, 1268)` 得到的字库在 `'q'` 码位映射了尼康私有图标字形。
- **已验证修复**：在 `runtime/z52_menu_kit.c` 的 `z52_menu_apply_font_slot()` 中，对 ASCII 自定义标签**始终固定传入 `FW_LANG_EN` (`1u`)** 查询 `fw_font_face/size/align`，在简中/日文/英文界面下均输出干净统一的原生拉丁字形。

### 坑 8：自定义设定 `0x18A` 分类反查表 `0x429E400C` 与左侧徽章 `0x4B1D`

- **现象**：在 `Custom Settings (0x18A)` 直接插入新合成 `item_id`（如 `0x2F95+`）时，光标移到该行，顶部标题栏会变成**沙漏图标 (`⏳`) + 空白/错乱标题**。
- **根因**：`0x405240AC`（`get_category_for_cur_row`）用 `row[6]` (`item_id`) 在 `.rodata` 的 90 项分类表 **`0x429E400C`**（步长 20 B）中查找所属章节（`a–g`）；找不到时 `0x40523FA8` 回退到图标 `0`（沙漏）与字符串 `0`。
- **已验证修复（零 `.text` 补丁）**：
  1. 原厂第 **76** 行（`item_id = 0x344E`）是 `0x429E400C` 中已注册为 `cat=7`（`g 视频`）但永久隐藏的占位行；
  2. 在 `menu_gen.py` 中将其重定位到 `after_stock_row=84`（`g12 条纹图案` 正下方），保持 `0x18A` 总行数严格为原厂 **92 行**；
  3. 在入口钩子中 `fw_hide_row(..., 0)` 取消隐藏，并在刷新钩子中隐藏其左侧编号徽章控件 **`0x4B1D`**：`fw_widget_show(fw_row_value(w, 0x344E, 0x4B1D), 0u)`，完美保留原生 `g 视频` 顶栏。

### 坑 9：原厂控件动态文本绑定（`0x40331034` 拒绝 `mode 2→3` 与行控件缓存刷新）

- **现象**：
  - 对 `0x113` 顶部副标题控件 `0x06A2` 直接调 `fw_text_bind(w, slot)`，文字完全不更新；
  - 修改 `r[4] | 0x200` 行的动态槽文本后，重新进入页面仍显示旧字符串（或空白）。
- **根因**：
  1. 独立静态文本控件（如 `0x06A2`）初始 `mode == 2`（静态字符串 ID），底层 `0x40331034` **直接拒绝 `2 → 3` 状态跳变**；
  2. 列表行的主标题（`r[0]`）挂载在 **`row_w` 自身**（`fw_widget_find(item_id, window + 0x18)`），且尼康在调用 `page_entry` **之前**就已创建 `row_w` 并缓存字形，仅调 `fw_text_store()` 不会置位 `[row_w + 0x3C]` 脏标记。
- **已验证修复**：
  - **独立静态控件转动态槽**（取自原厂 `fw_vft_refresh @ 0x40577E14` 的官方三步序列）：
    ```c
    fw_widget_clear_text(w);                /* 0x404030A4 */
    fw_widget_init_dyn_text(w);             /* 0x403FE724 */
    fw_widget_set_text_mode(w, 3u, slot);   /* 0x40402FC0 */
    ```
  - **`r[4] | 0x200` 动态行刷新**：在 `page_entry` 写入 `fw_text_store(...)` 后，对每个目标行执行：
    ```c
    void *row_w = fw_widget_find(item_id, (uint8_t *)window + 0x18);
    if (row_w) fw_text_bind(row_w, slot);   /* 触发 0x40331034 -> 0x40329078 清字形缓存并置 dirty=1 */
    ```

### 坑 10：设定菜单「静音模式」会灰显禁用 `照相机声音 (0x2D5)`

- **现象**：测试脚本在设定菜单（`0x297`）导航后发现 `照相机声音 (0x2D5)` 变灰不可进入，导致 `Shutter sound (0x2D7)` 无法打开。
- **根因**：在 `0x297` 菜单中，**静音模式（`Silent mode`）**紧挨在 `照相机声音` 下方（从底部 `固件版本` 向上按 12 下是 `静音模式`，向上按 **13 下** 才是 `照相机声音`）。一旦误触开启静音模式，原厂固件会强制灰显 `照相机声音`。
- **已验证修复**：
  1. 自动化脚本从 `固件版本` 直接 `up 13` 跳过 `静音模式`，并每次启动从干净 `qemu/snor_user_z52.bin` 复制 `snor_run.bin`；
  2. 实机或交互测试中如见 `照相机声音` 灰显，先关闭设定菜单中的「静音模式」。

### 坑 11：`z52patch` 三层架构解耦规范（严禁跨层硬编码与特性互耦）

- **现象**：若在 `runtime/` 或 `z52patch/` 中硬编码某功能的项 ID、文本槽号、RAM 偏移或业务常量，或让两个 `features/*` 直接相互 `#include`，会导致子集构建失败、槽位冲突，并破坏加载器稳定性。
- **三层边界铁律**：
  1. **Layer 1 — 目标固件描述层（`firmware/z52_c120/`）**：仅存放单一数据源（`package.json`、`symbols.py`、`menu_catalog.py`、`fw_api.h` 及模块化地址头 `z52_mmu_addrs.h`、`z52_disp_va_addrs.h`、`z52_isp_mipu_addrs.h`、`z52_og_addrs.{h,py}`），**零业务逻辑**；
  2. **Layer 2 — 通用硬件驱动与运行时层（`z52patch/`、`runtime/`）**：仅提供机制与可复用驱动、不写业务策略——`runtime/z52_mem.h`（MMU 缓存别名与 D-cache）、`runtime/z52_disp_va.{h,c}`（DISP View Assist 驱动与拟合器，独占 `+0xE000`）、`runtime/z52_isp_mipu.{h,c}`（ISP `MIPU_LV` 驱动，独占 `+0xD000`）、`runtime/z52_lv_pipe.{h,c}`（60-FPS NEON 伪色帧管线）、`runtime/z52_loader.{h,c}`（64 槽通用跳板，独占 `+0xF000`）、`RamAllocator`（强制 `< +0xD000`）、`TextSlotAllocator`（`280..299`）；**严禁出现具体功能名称、原厂原始十六进制地址或特判分支**；
  3. **Layer 3 — 功能模块层（`features/<domain>/<name>/`）**：薄策略、菜单回调、持久化与状态机，**严禁特性间直接 `#include`**（例如 `log` 与 `log_lut` 通过 `runtime/z52_disp_va` 完全解耦）。

### 坑 12：`WL.PATCH` 与常驻加载器的 `loader_id` 强绑定（`BAD_ID` 防错配）

- **现象**：如果常驻加载器未校验 `loader_id`（旧版恒为 `0`），当用户在刷了旧版加载器的机器上放入新版 `WL.PATCH`（其跳板布局或符号变化）时，不会报错而可能跳转到错误地址。
- **根因**：`z52_loader.c` 必须是纯 RO（不可写全局），不能通过 `.data` 注入构建哈希。
- **已验证修复**：在 `runtime/z52_loader.c` 定义 `.rodata` 常量 `const volatile uint32_t z52_loader_id_const`，由 `patch.py --build-loader` 按 `compute_loader_abi_hash()` 在打包阶段原地回填非零 ABI/跳板哈希（当前 64 槽/53 活跃槽版为 **`0x66fbc9fa`**）；加载器校验 `hdr->loader_id` 不匹配即返回 **`Z52_LOADER_ST_BAD_ID (0x06)`** 拒绝加载并保持 100% 原厂启动。

### 坑 13：AArch64 `stage="after"` BL 挂点看不到被 callee 覆写的 `x1` 输出指针 & NCTG `a1` 写错寄存器

- **现象**：`nraw_opengate` 的码率行（`0x40D218C0`）和主动/编码/读出几何（`0x4103E994` / `0x4103E934` / `0x4103E8C0`）仅挂 `stage="after"` 时无法改写输出结构；NCTG 包装函数若改写 `a0` 而非 `a1` 会破坏输入上下文。
- **根因**：上述固件函数签名均为 `void fn(const ctx *x0, out_buf *x1)`，callee 内部会覆写 `x1`，跳板在 `after` 阶段看到的 `regs[0..1]` 已是返回后的脏寄存器；NCTG 写回调的输出记录指针在 **`a1`**（`x1`），`a0` 仅是输入上下文。
- **已验证修复**：
  1. 凡需在返回后改写出参的 BL/B 挂点均成对注册 `before` + `after`（OpenGate 现覆盖 46 处站位 / 88 个 `HookSpec`）：`before` 捕获原始 `regs[0..1]`（按 CPU 核心分槽存入状态 RAM，或如 `MIPU_LV` 证实 callee 仅取 `(x0, x1)` 时通过 AAPCS 未使用寄存器 `regs[6..7]` 传递），`after` 校验指针并改写输出；
  2. 4 个 NCTG 包装函数一律仅写输出记录 **`a1`**，且按 `*(uint32_t *)(a0 + 0x20) == 6`（N-RAW）门控。

### 坑 14：QEMU 下 `shutter_sound` 的 `slots_redirected_mask: 0x0` 与音频管理器启动竞态

- **现象**：QEMU 中 `shutter-status` 常报告 `slots_redirected_mask: 0x0`；实机若补丁在音频管理器初始化完成前套用快门音，随后会被原厂启动流程覆盖回原厂声音且永不重试。
- **根因**：反汇编 `0x40E31958` 证实运行期槽表 `0x0A03A587B0..0x0A03A58828`（`sound_id 0..7`，属快门音量组 `0x40E2F798`）由 `SNOR_USER` 资源 `0x54` 异步加载，而合成 `snor_user_z52.bin` 未填充 `0x54` 故 QEMU 中槽表为全零；此外 `0x40E31B24` 会异步把 `.rodata` 拷入 `0x0A1C317980` / `0x0A1C319800`。
- **已验证修复**：将 `slots_backed_up` 改为按槽位掩码（`bits 0..7`，仅在某槽出现有效非零 `ptr/byte_len` 时懒备份），并每 16 个周期执行一次完整性校验（`Z52_SHUTTER_VERIFY_DIV = 16`），若检测到原厂晚初始化覆写 DRAM 或填充新槽则自动重新套用。

### 坑 15：`qemu-z63` `z9lab` 硬件 JPEG 寄存器为只写模型 & 连续拍照同 PA 去重陷阱

- **现象**：在 QEMU 中读取硬件 JPEG 寄存器 `0x15E20410..0x15E20434` 无法回读刚写入的 NV16 地址；若照片 LUT 的 JPEG 去重只比较 `(y_pa, uv_pa)` 而不随帧重置，实机连拍复用同一块 EXPEED 7 NV16 缓冲时第二张起会漏烘焙。
- **根因**：`qemu-z63` 的 `z9lab` 对 `JPEG_0/1` 地址寄存器实现为只写桩；实机硬件预检与正式编码会在同一次拍摄内以相同 `(y_pa, uv_pa)` 触发两次，但下一次拍摄可能复用同一地址。
- **已验证修复**：
  1. `photo_lut.c` 引入短 TTL（`4` tick）、LiveView 刷新、模式切换和重扫自动复位去重状态；静态拍照 NV16 烘焙已升级为经由 `runtime/z52_mem.h` 的 **WB 可缓存 `0x0C/0x0E` 路径 + 4 顶点四面体 17³ 插值 + 完整 `dc ivac` / `dc civac` 维护**；
  2. 验证策略采用**双层闭环**：QEMU 内核态验证客体 RX 空间 BL 站位（`0x40C9C89C`/`0x40C9C8E4`）及加载器跳板槽 `0,1` 已准确指向 `z52_photo_lut_pre_jpeg`，同时用宿主机编译 C 行为测试（`tests/test_photo_lut.py::TestPhotoLutRuntimeBehavior`）完整验证 NV16 烘焙像素值、连续同 PA 去重复位与 D-cache 维护调用。

### 坑 16：SNOR Word 1 空间耗尽时扩展双字持久化（`0x0F20` @ `0x0A03EA23C8`）

- **现象**：原有持久化字 `0x0F0B`（`0x0A03EA2374`）的 13 位可用载荷已用 12 位，无法容纳两个 4-bit（`0..8`）8 槽 LUT 索引。
- **根因**：直接改写加载器导出 ABI 会迫使所有用户重刷 `eg2270_loader.bi`。
- **已验证修复**：通过反汇编定位到第 2 个结构完全一致的 1-byte-in-4-byte SNOR 设置项 **`0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`）**，在 `runtime/z52_persist.h` 中全部以 **`static inline`** 实现 `z52_persist2_*`（同样保留原厂低 8 位 + `0xA000` 魔数 + CRC-8），`WL.PATCH` 直接内联使用，**常驻加载器 ABI v1 零改动**。

### 坑 17：Format 6 OSD 轮询与 CPU 3D LUT 导致卡顿和毁色（迁移至 0%-CPU 硬件色彩 + 60-FPS NEON 伪色）

- **现象**：早期版本在 `0x41013668`（~140 Hz）轮询渲染 Format 6 OSD，严重卡顿并与 HUD 冲突；随后迁移到 LiveView NV12 帧钩子后的旧版 CPU `16×16×32` 3D LUT 仍在非缓存 DRAM 上跑出 ~3 FPS 且毁坏 N-Log 颜色（详见坑 24、坑 25）。
- **已验证修复**：彻底职责分离，零无效 CPU 像素循环：
  1. **Video Log LUT**：全权交给 **0%-CPU 硬件 EXPEED 7 DISP View Assist**（`runtime/z52_disp_va.{h,c}`，Mode-0 + Mode-1，`lv->log_lut_va` 恒为 `0`）；
  2. **Photo LUT LiveView**：全权交给 **0%-CPU 硬件 EXPEED 7 ISP `MIPU_LV`**（`runtime/z52_isp_mipu.{h,c}`，Loader Slots `49..52`，`lv->photo_lut_va` 恒为 `0`）；
  3. **False Color**：保留在原生 LiveView 帧提交点 **`0x402D5C28 -> bl 0x402D9094`**（`stage="before"`，**Loader Slot 17** `Z52_HOOK_LV_DISP_SUBMIT`；**切勿**挂错到回放/菜单的 `0x402DDDDC`），移除全部 CPU 3D LUT 代码，改为 **WB 可缓存 `0x0C/0x0E` + 零溢出寄存器 AArch64 NEON `vqtbl4q_u8`/`vqtbx4q_u8` 管线**（约 `1.0–1.5 ms/帧`，关闭时 ~3 条指令零开销返回）。

### 坑 18：Multi-Log View Assist 双槽位（`IX=0` & `IX=1`）与 `g14` 仲裁解耦

- **现象**：切换 S-Log3 / Log3G10 后开启机内 View Assist 或 Video Log LUT 时，部分场景色彩未生效，或 `log` 与 `log_lut` 互相覆盖表项。
- **根因**：
  1. Z5 II C1.20 的 Mode-1 View Assist 表存在 **`IX=0`**（MAT `0x0A02810BA0/BB8`、CurA `0x0A02810F38/FB8`、CurB `0x0A02811938/9B8`）和 **`IX=1`**（MAT `0x0A02810CA8/CC0`、CurA `0x0A02811438/4B8`、CurB `0x0A02811E38/EB8`）两套槽位，旧代码仅覆写了部分表；
  2. Video SDR 模式下 `m1=0, m0=0` 使用 Mode-0 表（`0x0A02810B40/58` 等，原厂 `enB=0, enA=0`），开启自定义 LUT 时必须统一仲裁 Mode-1 与 Mode-0 所有权并管理 `g14`（`0x040018C6`）。
- **已验证修复**：抽象 Layer-2 通用驱动 `runtime/z52_disp_va.{h,c}`（独占 `+0xE000`）：`log.c` 仅注册 Mode-1 基线（N-Log/S-Log3/Log3G10），`z52_log_lut.c` 通过优先级接口覆盖 Mode-1（Log 模式）或 Mode-0（SDR 模式），退出/切换自动无损还原原厂表与 `g14`，两特性零交叉引用。

### 坑 19：S-Log3 / Log3G10 宽色域虚拟蓝原色的负 CIE Y 死黑截断（ACES 1.3 色域压缩）

- **现象**：用常规「按 Rec.709 CIE 亮度 `lum = 0.2126R + 0.7152G + 0.0722B` 向中性灰拉回、且 `lum <= 0` 置黑」算法生成 S-Log3 / Log3G10 → Rec.709 17³ LUT 时，SMPTE 彩条纯蓝条在 Log3G10 下直接变成 **`(0, 0, 0)` 死黑**，且红/绿高饱和色发生洋红/青色偏。
- **根因**：Sony `S-Gamut3.Cine`（`B=(0.0890, -0.0870)`）与 RED `REDWideGamutRGB`（`B=(0.095612, -0.084589)`）的蓝原色均位于 CIE 马蹄图外侧的**负 y 虚拟原色区**，其 `M_src_to_709` 的蓝通道 CIE Y 权重为负（`-0.1001` / `-0.1297`）。在 17³ YCbCr 立方体强蓝格点上，`lum` 会算出负值从而被直接清零。
- **已验证修复**：在 `slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 生成算法中改用 **ACES 1.3 参考色域压缩**（以 `achromatic = max(R, G, B)` 替代 CIE Y 计算距离，阈值 `th = 0.92` 双曲平滑压入 Rec.709）+ 胶片高光滚降，且对 `icb == 8 && icr == 8` 中性灰节点做零色偏精确计算。验证 18% 灰准确 `(113,113,113)`，纯蓝与 7 彩条均无死黑与色相偏移。

### 坑 20：OpenGate 3:2 切入卡死（缺失 `.data` `og_sync` 表与完整传感器/尺寸/分类器挂点）

- **现象**：在 `0x111` 选择 `N-RAW 12-bit 3:2 (NEV)` 返回 LiveView 时直接卡死或画面几何异常。
- **根因**：仅挂 `rate_row`/`active`/`coded` 远远不够——`.data` 区 `og_sync` 表（10 个尺寸/行数项 + `REC6/REC4` 传感器记录块）、`reduced_geom`×5、`og_plan`（含尾调 `0x4103AEB4`）、`og_dims`×5、`og_sens_copy`、`size_fn` B-tail、17 处传感器模式分类器（`0x41143EEC`）及 `nraw_budget` 环形缓冲预算必须全链条一致（Z5 II 与 Z6 III 的关键差异另见坑 26）。
- **已验证修复**：在 `features/video/nraw_opengate/` 中完整实现 46 处验证站位（88 个 `HookSpec`）、分离式 6K/4K 原子 `ldaxrh/stlxrh` CAS `.data` 同步与 Photo/16:9 同步还原。

### 坑 21：QEMU 仿真 N-RAW / OpenGate 与色彩管线的 3 个常见陷阱

1. **N-RAW 走副 ISP1（`0x15140000`）+ `source2`（`engine1518[2]`）**：
   - H.265 走主 ISP0（`0x15100000`）+ `source0`（`engine1518[0]`），而 N-RAW（含原厂 16:9 与 OpenGate 3:2）会切换到 ISP1 + `source2`；
   - 原 `qemu-z63` 未开启副 ISP1/流模型属性且硬编码了 `width <= 4096 && height <= 2160 && 16:9` 及仅认 `engine1518[0]`，导致一进 N-RAW 即触发 `BLK-FAM unmodeled write addr=0x15432004`。已在 `qemu-z63` 中修复并放行至 `6144×4096` 与 3:2 比例。
2. **`qemu/run_z52.sh` 的 `COLOR_PIPE` 默认值**：旧脚本默认 `COLOR_PIPE="off"` 会直接旁路硬件 Log/View Assist 色彩管线，容易误判为「Log 颜色不生效」；现已改为默认 **`COLOR_PIPE="auto"`**。
3. **QMP `mcu-keys` 与 `scanout-dump` 采样时序**：
   - `mcu-keys` 使用瞬时按键名（如 `"menu"` 保持 `>= 360 ms` 后写 `""` 释放，不要写 `"menu=1"`；保持时间过短如 `140 ms` 会被 GPIOF 矩阵消抖滤掉）；
   - `scanout-dump` 仅首次扫描输出落盘，多阶段视觉验证请改用 QMP `screendump`。

### 坑 22：何时必须重刷常驻加载器 (`eg2270_loader.bi`)

- 仅修改 `WL.PATCH` 内部业务代码、表数据或复用已有跳板槽位时，**不需要**重刷加载器（`patch.py --build-patch` 会比对 `loader_id` 确认一致）。
- **以下改动会改变 `loader_id` 并要求重刷一次 `eg2270_loader.bi`**：
  1. 扩充或变更常驻加载器的 ROM 跳板槽位或跳板类型（当前架构已一次扩容至 **`Z52_LOADER_MAX_SLOTS = 64` 槽容量 / `53` 活跃槽**，完整支持 `bl`、`b_call` 与 `b_tail_regs`，含 `46` 处 OpenGate 站位、`2` 处 JPEG、`1` 处 LV Submit 及 `4` 处 `MIPU_LV`）；
  2. 修改编入常驻加载器的核心运行时 ABI（`z52_loader_api.h`、`z52_loader.c`、`z52_fwver.c` 等）。
- 实机上若用旧版加载器（如旧 18 槽 `0x1867c68e`）加载新版 `WL.PATCH`（当前 **`loader_id = 0x66fbc9fa`**），加载器会通过 `z52_loader_id_const` 检测到错配并返回 `BAD_ID`，安全回退到 100% 原厂固件，不会变砖；只需用新版 `build/loader/Z5_2_0120_loader.bin` 重刷一次加载器即可。

### 坑 23：固件版本页 (`0x2ED`) 的 16 位 UI 标志 `0x403F8D2C` vs 32 位属性 `fw_prop_get (0x403F8D44)`

- **现象**：在固件版本页（`Page 0x2ED`，`.data` 入口指针 `0x0A028F1F50 -> 0x405B07A8`）底部显示自定义状态标识时，误调用 `fw_prop_get(0x111u)`（`0x403F8D44`）判断是否为升级确认界面，导致恒返回非零并直接提前退出、文字不显示。
- **根因**：`0x405B07A8` 调用的是 16 位 UI 标志查询函数 **`0x403F8D2C(0x111)`**（普通版本查看页返回 `0`，SD 卡更新确认页返回非零），而非 32 位属性表函数 `0x403F8D44`。此外 `normal_slots` 最多仅循环 7 项（`0..6`），因此底部第 4 行控件 **`0x0CFE`**（`(143,254)-(183,290)`，与 `[C]` 左对齐）与 **`0x105C`**（`(236,262)-(652,290)`，416 px 宽，位于黄色「完成」按钮正上方）在正常查看页永久空闲，完全不占右上镜头 `[LF]`（`0x1039/0x103A`）及中间配件行空间。
- **已验证修复**：新增纯 RO 模块 `runtime/z52_fwver.c`，调用 `fw_fwver_is_update(0x111u)`（`0x403F8D2C`），占用独立动态文本槽 **`268 / 269`**（避开原厂 `0..24` 与菜单框架 `270..299`），同时合入常驻加载器与静态固件；已在 QEMU 实拍截图验证纯 Loader、Loader + `WL.PATCH` 及 Full 一体化固件三种状态。

### 坑 24：非缓存 `0x08..`/`0x0A194..` DRAM（`AttrIndx=4`）导致实机暴跌至 3 FPS，而 QEMU 无法复现

- **现象**：在 QEMU 中跑得飞快的伪色与拍照 JPEG 烘焙，烧到实机后暴跌到 ~200–400 ms/帧（约 3 FPS），整机明显卡顿。
- **根因**：核对实机页表 `dumps/pt_head.bin`、`dumps/page_tables.bin` 与 `MAIR_EL1 @ 0x401606D0 = 0x00000044ffbb0400` 发现：
  1. `L1[33..35]`（`0x0840..0x08FF`，3 GiB 图像库 DRAM）与 `L1[40]` 下的 `L2[202..511]`（`0x0A1940..0x0A3FFF`，620 MB LiveView 缓冲）均被标为 `AttrIndx=4`（**Normal Non-Cacheable**）；
  2. 旧代码 `if ((addr >> 34) == 3) addr -= 0x400000000ULL;` 竟然把原本可缓存的 `0x0C..`/`0x0E..` 强制减回非缓存的 `0x08..`/`0x0A..`！在实机 Cortex-A53 上每读/写 1 个像素字节都直接打穿到外部 LPDDR 产生 ~200× 延迟，而 **QEMU TCG 完全不仿真缓存延迟**，因此仿真阶段毫无察觉。
- **已验证修复**：建立 Layer-1 `firmware/z52_c120/z52_mmu_addrs.h` 与 Layer-2 纯头文件 `runtime/z52_mem.h`：
  1. 凡 CPU 读写 DMA 图像缓冲，一律经 `z52_mem_to_cacheable(addr, len)` 转换为 **WB 可缓存别名**（`0x0840..0x08FF → 0x0C40..0x0CFF` `L1[49..51]`；`0x0A00..0x0A3F → 0x0E00..0x0E3F` `L1[56]`），并严格拒绝所有未映射空洞（`L1[32]`、`L1[36..39]`、`L1[41..47]`、`L1[48]`、`L1[52..55]`、`L1[57..63]`）；
  2. 读前执行 `z52_mem_dcache_inv()`（边缘 `dc civac` + 内部 `dc ivac` + `dsb sy`），写后执行 `z52_mem_dcache_clean()`（`dc cvac` + `dsb sy`），将实机伪色降至 ~1.0–1.5 ms/帧（60 FPS 满帧）。

### 坑 25：LiveView DISP 格式表（`0x416808E0`）、裁剪框越界、1 槽去重闪烁与 16×16 量化毁色

- **现象**：实机开启 LiveView 帧钩子后出现三类故障：(a) 特定视频/HDR 模式下花屏绿条；(b) 裁剪偏移非零时画面底部异常或写越界；(c) EVF/LCD 切换或静态画面下伪色剧烈红↔灰、绿↔粉闪烁；(d) N-Log 画面经旧版 CPU `16×16×32` 3D LUT 出现严重色块与偏色。
- **根因**：
  1. **非 8-bit 格式误入**：反汇编 `0x402D9094` 格式映射表 `0x416808E0` 证实：`fmt=3 -> 3`（8-bit NV16）、`fmt=4 -> 4`（8-bit NV12），而 **`fmt=5 -> 7` 是 10-bit NV12**，`fmt=7..13` 为其他打包/非 8-bit 格式；旧代码把 `fmt=5` 与 `7..13` 全部当 8-bit 改写，直接破坏像素；
  2. **裁剪框高度越界**：`0x402D91C4..9260` 与 `0x402B9148` 表明可见区域为 `0x0A02F8E144..E14A` 定义的 `[crop_x0, crop_x1) × [crop_y0, crop_y1)`（`crop_w = x1 - x0`, `crop_h = y1 - y0`），旧代码从 `crop_y0` 起循环整帧 `buf_h` 行，必然越界 `crop_y0` 行；
  3. **1 槽去重环失效**：RSZ 使用 3–4 缓冲循环提交且 EVF+LCD 会重提交旧缓冲，1 槽 `guard_y_va` 漏检重提交，导致伪色二次作用在已着色像素上（红 `Y=86` 再映射变灰、绿 `Y=141` 再映射变粉）；
  4. **16×16 最近邻色度毁坏 Log**：N-Log 的 `Cb/Cr` 集中在 `110..145` 窄区间，16 档步长 `16` 直接将全画面色度量化进 2–3 个离散色块。
- **已验证修复**：
  1. `runtime/z52_lv_pipe.c` 严格仅放行 **`fmt == 3`（8-bit NV16）与 `fmt == 4`（8-bit NV12）**，安全跳过 `fmt == 5` 及其他格式；
  2. 严格按 `crop_x0/y0/x1/y1` 边界处理有效矩形并校验不超 `ystride`/`uvstride`/`buf_w`/`buf_h`；
  3. 升级为 **4 槽去重环（4×48 B，按 `(y_pa, uv_pa)` 原地更新）+ 8 点 FNV-1a Y/UV 指纹**，并联动 `false_color.c` 切换模式时递增 `lv->lut_gen`；
  4. 彻底移除 CPU `16×16×32` 3D LUT，Video/Photo LUT 全部改走 0%-CPU 硬件管线。

### 坑 26：OpenGate Z5 II vs Z6 III 固件关键差异（绝不可盲搬 Z6 III 地址与常量）

- **现象**：早期按 Z6 III `z63patch` 思路仅补了基础 BL 挂点后，实机切入 OpenGate 3:2 仍回退 16:9 或卡死，且 6K 选项被迫重定向回 4K。
- **根因**：反汇编 `eg2270_0120i0.bi` 证实 Z5 II C1.20 与 Z6 III 存在 4 处决定性差异：
  1. **传感器模式分类器返回值不同**：`0x41143EEC`（17 处 BL 调用）在 Z5 II FX 录影模式下返回 **`9`**（而 Z6 III 返回 `10`！），3:2 拍照模式返回 `8`——照搬 `10 -> 8` 在 Z5 II 上完全不触发，必须映射 **`9 -> 8`**；
  2. **原生 6K 被单点人为封堵**：Z5 II 固件已内置 6K `REC6`（`0x0A029842B8`）、码率表（`0x42984980`）与 `fw_fsfr_ok`（`0x4057B400`），仅在录影计划选择器 `0x4103E540`（唯一尾调 `b` 站位 `0x4103BB48`）拒绝 `size == 6` 并回退到 FHD type 3；
  3. **多处非 BL 尾调与内联块**：`og_plan` 存在 `b` 尾调 `0x4103AEB4`、`size_fn`（`~0x4103D4F4`）需 `b_tail_regs` 挂钩 6K (`0x4103D638`) 与 4K (`0x4103D6C8`)（Z5 II 无第 3 个 plan-5 分支，也无 `LEAF_EE00` 3:2 分支）、传感器配置拷入需挂 `og_sens_copy` (`0x4108ADC0 -> fw_memcpy`)；
  4. **环形缓冲预算上限**：Z5 II N-RAW 环形计划 `0x0A02B47A1C` 为 `(1350841344, 7763456, 174)`，需挂 `0x40E550DC` 将每帧预算安全钳位在 `7,763,456 B` 内。
- **已验证修复**：扩展常驻加载器支持 `b_call` 与 `b_tail_regs`（64 槽容量），在 `firmware/z52_c120/z52_og_addrs.{h,py}` 收录 Z5 II 实测验证的 46 处站位；通过 `0x4103BB48` 解锁原生 6K（返回计划类型 `6`/`9`），不再把 6K 菜单行重定向为 4K。

### 坑 27：EXPEED 7 0%-CPU 硬件色彩管线红线（`MIPU_LV` 物理隔离与 `DISP View Assist` 12-bit Q10 溢出）

- **现象**：若将 Photo LiveView LUT 错挂到静态拍照 ISP 路径会导致拍照 JPEG 被二次叠色、或污染 RAW 缩略图；若向 DISP View Assist 写入超出 `[-2048..+2047]` 的 3×3 矩阵系数，画面会突然反色/爆绿；若未组合 EVF OLED 校准矩阵，EVF 色彩会相对 LCD 严重偏色。
- **根因**：
  1. **ISP 双实例物理隔离**：反汇编证实 EXPEED 7 的 LiveView ISP **`MIPU_LV`（`0x15140000`, dev `0x1D0`）** 与静态拍照 **`MIPU`（`0x15100000`, dev `0x1CF`）** 物理独立，且静态拍照走完全不相交的调用点（`0x40E62114`/`0x40E7538C` 等），仅 LiveView 走 Stage-1（`0x40E5F74C/724`）与 Stage-2（`0x40E5F8FC/8E0`）；
  2. **DISP 矩阵硬件位宽与 EVF 面板矩阵**：反汇编 `0x402B350C` 证实 DISP View Assist 3×3 矩阵寄存器以 `& 0xFFF` 掩码写入（**12-bit 有符号 Q10，严格范围 `[-2048..+2047]`**，任何 `>= +2048` 均发生符号位翻转）；且 EVF 路径在 `MAT_M0[1]`（`0x0A02810B58`）与 `CRB_M0[1]`（`0x0A028117B8`）内嵌 OLED 面板色域/伽马校准矩阵。
- **已验证修复**：
  1. `runtime/z52_isp_mipu.c` 仅挂钩 4 处纯 LiveView `MIPU_LV` 站位（Loader Slots `49..52`），并在 `shoot_mode != 0` 或关闭时无损还原原厂快照，确保对 RAW/NEF 与静态 JPEG 零叠算；
  2. `runtime/z52_disp_va.c` 的机内 `.ZLUT` 拟合器将所有矩阵元素严格钳位并验证在 `[-2048..+2047]` 内（零位域溢出），同时自动右乘 EVF OLED 校准矩阵保证 LCD/EVF 观感一致。
