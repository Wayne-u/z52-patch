# Nikon Z5 II (C1.20) 自动化测试工作流、脚本模板与开发避坑指南

> 本文档面向 Z5 II C1.20 自制固件开发与回归测试，总结已实测验证的 **无头 QEMU 自动化测试范式、QSD1/QSD2 虚拟 SD 投递、可复用脚本模板、工具链自检流程**，以及开发过程中真实踩过的 **16 类关键工程坑与根因修复方案**。
>
> 相关参考：[docs/Z52_TECHNICAL_NOTES.md](Z52_TECHNICAL_NOTES.md) · [docs/Z52_UI_AND_MENU_RE.md](Z52_UI_AND_MENU_RE.md) · [docs/FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md)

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
  ~/z52-qemu-build/qemu-z63/build/qemu-system-aarch64 \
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
# 1. 全套 5 阶段工具链自检（必跑门禁：当前 63/63 单元测试）
python3 tools/selftest.py
#   [1/5] 发现并执行 tests/test_*.py 全部宿主机单元测试（特征依赖/冲突、分配器、Hook总线、9选项动态菜单、8槽LUT/SNOR Word 2、N-RAW/Shutter/FC、WL.PATCH纯RO与loader_id）
#   [2/5] host clang AArch64 交叉编译 + ELF 重定位（校验命名 FW_FUNCS 解析）
#   [3/5] Image 零洞检查 + AES-256-CTR/加盐SHA-1/CRC16 重打包 + 独立 verify_package_pair 双向校验
#   [4/5] 所有 PRESETS（base/log/default/full）dry-run 构建与洞/RAM 统计
#   [5/5] 全量通过门禁

# 2. 单独快速跑某个模块测试
python3 -m unittest discover -s tests -v
python3 -m unittest tests/test_photo_lut.py tests/test_multi_menu.py tests/test_wl_patch.py -v
```

---

## 二、Z5 II C1.20 真实开发踩坑与根因修复清单

### 坑 1：`.data` 段 VA 到文件偏移的 `DATA_DELTA` 手算出错

- **现象**：读取或修改 `.data` 页描述符（如 `0x0A028C35D0`）时读到全零或错位字节。
- **根因**：`eg2270_0120i0.bi` 中 `.text`/`.rodata` 基址为 `0x40160000`（文件偏移 `0x0`），而 `.data` 虚拟地址为 **`0x0A02808000`**，对应文件偏移 **`0x482B000`**，两者差值为 **`DATA_DELTA = 0x0A02808000 - 0x482B000 = 0x9FDFDD000`**（手算极易把 `0x9FDFDD000` 误算成 `0x9FDFFD000`）。
- **已验证修复**：**绝不手算偏移**；所有脚本和补丁构建统一通过 `z52patch.image.Image`（`read`/`u32`/`u64`/`put`）或 `z52patch.image.va_to_offset(va)` / `extent(va, len)` 访问，由 `firmware/z52_c120/package.json` 单一数据源驱动并自动拦截跨地址域越界。

### 坑 2：`llvm-objdump-21` 不支持 `-b binary` 反汇编裸固件切片

- **现象**：执行 `llvm-objdump-21 -b binary -m aarch64 -D slice.bin` 直接报错退出（不同于 GNU `aarch64-linux-gnu-objdump`）。
- **根因**：LLVM `llvm-objdump` 仅接受标准对象容器（ELF/Mach-O/COFF），不支持原始无头二进制输入。
- **已验证修复**：用 10 行 Python 给裸固件切片包一层最小单节 **ELF64 AArch64 (`ET_REL`/`ET_EXEC`, `e_machine=183`)** 头，直接喂给 `llvm-objdump-21 -d`：
  ```python
  import struct, subprocess, tempfile
  from pathlib import Path

  def disasm_slice(fw_bytes: bytes, va: int, size: int) -> str:
      off = va - 0x40160000
      code = fw_bytes[off : off + size]
      shstr = b"\x00.text\x00.shstrtab\x00"
      code_off = 64
      shstr_off = code_off + len(code)
      shoff = (shstr_off + len(shstr) + 7) & ~7
      ehdr = struct.pack("<16sHHIQQQIHHHHHH",
          b"\x7fELF\x02\x01\x01" + bytes(9), 1, 183, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 2)
      sh0 = bytes(64)
      sh_text = struct.pack("<IIQQQQIIQQ", 1, 1, 6, va, code_off, len(code), 0, 0, 4, 0)
      sh_str  = struct.pack("<IIQQQQIIQQ", 7, 3, 0, 0, shstr_off, len(shstr), 0, 0, 1, 0)
      elf = ehdr + code + shstr + bytes(shoff - shstr_off - len(shstr)) + sh0 + sh_text + sh_str
      with tempfile.NamedTemporaryFile(suffix=".o") as f:
          Path(f.name).write_bytes(elf)
          return subprocess.check_output(["llvm-objdump-21", "-d", "--adjust-vma", hex(va), f.name], text=True)
  ```

### 坑 3：常驻加载器的纯只读（Pure-RO）约束

- **现象**：向 `runtime/z52_loader.c` 或 `runtime/z52_fs.c` 添加静态变量或字符串指针数组（如 `static const char *paths[] = {...};`）后，链接失败并报 `Mutable or non-PROGBITS section not allowed: .data / .bss / .data.rel.ro`。
- **根因**：常驻加载器直接链接在闪存 ROX 代码洞（`0x408D4000..0x408FFFFF`），`z52patch/linker.py`（`link_elfs`）强制校验所有分配节必须满足 `sh_type == SHT_PROGBITS && !(sh_flags & SHF_WRITE)`——任何 `.data`、`.bss` 或带可写标志的 `.data.rel.ro` 指针表都会在物理上无法写入或触发校验拒绝。
- **已验证修复**：
  1. 常驻加载器零 `.data` / 零 `.bss`：所有运行期可变状态统一放在固定 RW RAM 结构体（`Z52_RAM_LOADER_VA = 0x0A165FF000`、`Z52_STATE_RAM_VA = 0x0A165F0000`），通过 `magic` 字段做首次懒初始化；
  2. 避免静态指针数组（易生成 `.data.rel.ro`），改用内联 `if` 分支、`static const` 纯标量数组或栈上局部缓冲；若需常量指针数组务必双重 `const`（`static const char *const arr[]`）并由链接器验证通过。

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

### 坑 11：`z52patch` 三层架构解耦规范（严禁跨层硬编码）

- **现象**：若在 `runtime/` 或 `z52patch/` 中硬编码某功能的项 ID、文本槽号、RAM 偏移或业务常量，会导致任意 `--features` 子集构建失败、功能间槽位冲突，甚至迫使每次改功能都必须重刷常驻加载器。
- **三层边界铁律**：
  1. **固件描述层（`firmware/z52_c120/`）**：仅存放目标固件单一数据源（`package.json`、`symbols.py`、`menu_catalog.py`、`fw_api.h`），**零业务逻辑**；
  2. **通用框架与运行时层（`z52patch/`、`runtime/`）**：仅提供机制不写策略——`RamAllocator` 分配状态 RAM（保留顶端 4 KB `LOADER_RAM_VA`）、`TextSlotAllocator` 分配动态槽（`280..299`，`271..279` 支持最多 `MENU_MAX_OPTIONS = 9` 选项）、`HookSpec` 管理共享 BL 挂点、`MenuItemSpec` / `z52_menu_kit.c` 管理四域原生菜单、`z52_lut_io.c` 提供纯 RO 的 256 KB 共享 LUT 池；**严禁出现具体功能名称、常量或特判分支**；
  3. **功能模块层（`features/<domain>/<name>/`）**：完全自包含，持有各自的 C 源码、原生子页扩展（如 `nraw_opengate` 对 `0x111`/`0x113` 的扩展）与持久化位域，通过声明式接口接入框架。

### 坑 12：`WL.PATCH` 与常驻加载器的 `loader_id` 强绑定（`BAD_ID` 防错配）

- **现象**：如果常驻加载器未校验 `loader_id`（旧版恒为 `0`），当用户在刷了旧版加载器的机器上放入新版 `WL.PATCH`（其跳板布局或符号变化）时，不会报错而可能跳转到错误地址。
- **根因**：`z52_loader.c` 必须是纯 RO（不可写全局），不能通过 `.data` 注入构建哈希。
- **已验证修复**：在 `runtime/z52_loader.c` 定义 `.rodata` 常量 `const volatile uint32_t z52_loader_id_const`，由 `patch.py --build-loader` 在打包阶段原地回填非零 ABI/跳板哈希（如 `0xf4b121bc`）；加载器校验 `hdr->loader_id` 不匹配即返回 **`Z52_LOADER_ST_BAD_ID (0x06)`** 拒绝加载并保持 100% 原厂启动（零 `.data`/`.bss`，已在 QEMU 翻转 `0xf4b121bc -> 0xf4b121bd` 实测触发 `BAD_ID`）。

### 坑 13：AArch64 `stage="after"` BL 挂点看不到被 callee 覆写的 `x1` 输出指针 & NCTG `a1` 写错寄存器

- **现象**：`nraw_opengate` 的码率行（`0x40D218C0`）和主动/编码几何（`0x4103E994` / `0x4103E934`）仅挂 `stage="after"` 时无法改写输出结构；NCTG 包装函数若改写 `a0` 而非 `a1` 会破坏输入上下文。
- **根因**：上述三个固件函数签名均为 `void fn(const ctx *x0, out_buf *x1)`，且 callee 内部会覆写 `x1`，跳板在 `after` 阶段看到的 `regs[0..1]` 已是返回后的脏寄存器；NCTG 写回调的输出记录指针在 **`a1`**（`x1`），`a0` 仅是输入上下文。
- **已验证修复**：
  1. 全部 8 处 BL 挂点均成对注册 `before` + `after`（共 16 个 `HookSpec`）：`before` 捕获原始 `regs[1]` 到状态 RAM，`after` 校验指针并改写 `width`/`height`/`bits_per_second`；
  2. 4 个 NCTG 包装函数（含新增宽度挂点 `0x0A02987CB0` → `0x406DB514`）一律仅写输出记录 **`a1`**，且按 `*(uint32_t *)(a0 + 0x20) == 6`（N-RAW）门控。

### 坑 14：QEMU 下 `shutter_sound` 的 `slots_redirected_mask: 0x0` 与音频管理器启动竞态

- **现象**：QEMU 中 `shutter-status` 常报告 `slots_redirected_mask: 0x0`；实机若补丁在音频管理器初始化完成前套用快门音，随后会被原厂启动流程覆盖回原厂声音且永不重试。
- **根因**：反汇编 `0x40E31958` 证实运行期槽表 `0x0A03A587B0..0x0A03A58828`（`sound_id 0..7`，属快门音量组 `0x40E2F798`）由 `SNOR_USER` 资源 `0x54` 异步加载，而合成 `snor_user_z52.bin` 未填充 `0x54` 故 QEMU 中槽表为全零；此外 `0x40E31B24` 会异步把 `.rodata` 拷入 `0x0A1C317980` / `0x0A1C319800`。
- **已验证修复**：将 `slots_backed_up` 改为按槽位掩码（`bits 0..7`，仅在某槽出现有效非零 `ptr/byte_len` 时懒备份），并每 16 个周期执行一次完整性校验（`Z52_SHUTTER_VERIFY_DIV = 16`），若检测到原厂晚初始化覆写 DRAM 或填充新槽则自动重新套用。

### 坑 15：`qemu-z63` `z9lab` 硬件 JPEG 寄存器为只写模型 & 连续拍照同 PA 去重陷阱

- **现象**：在 QEMU 中读取硬件 JPEG 寄存器 `0x15E20410..0x15E20434` 无法回读刚写入的 NV16 地址；若照片 LUT 的 JPEG 去重只比较 `(y_pa, uv_pa)` 而不随帧重置，实机连拍复用同一块 EXPEED 7 NV16 缓冲时第二张起会漏烘焙。
- **根因**：`qemu-z63` 的 `z9lab` 对 `JPEG_0/1` 地址寄存器实现为只写桩；实机硬件预检与正式编码会在同一次拍摄内以相同 `(y_pa, uv_pa)` 触发两次，但下一次拍摄可能复用同一地址。
- **已验证修复**：
  1. `photo_lut.c` 引入短 TTL（`4` tick）、LiveView 刷新、模式切换和重扫自动复位去重状态，且烘焙前后执行完整 `dc ivac` / `dc civac` 缓存维护；
  2. 验证策略采用**双层闭环**：QEMU 内核态验证客体 RX 空间 BL 站位（`0x40C9C89C`/`0x40C9C8E4`）及加载器跳板槽 `0,1` 已准确指向 `z52_photo_lut_pre_jpeg`，同时用宿主机编译 C 行为测试（`tests/test_photo_lut.py::TestPhotoLutRuntimeBehavior`）完整验证 NV16 烘焙像素值、连续同 PA 去重复位与 D-cache 维护调用。

### 坑 16：SNOR Word 1 空间耗尽时扩展双字持久化（`0x0F20` @ `0x0A03EA23C8`）

- **现象**：原有持久化字 `0x0F0B`（`0x0A03EA2374`）的 13 位可用载荷已用 12 位，无法容纳两个 4-bit（`0..8`）8 槽 LUT 索引。
- **根因**：直接改写加载器导出 ABI 会迫使所有用户重刷 `eg2270_loader.bi`。
- **已验证修复**：通过反汇编定位到第 2 个结构完全一致的 1-byte-in-4-byte SNOR 设置项 **`0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`）**，在 `runtime/z52_persist.h` 中全部以 **`static inline`** 实现 `z52_persist2_*`（同样保留原厂低 8 位 + `0xA000` 魔数 + CRC-8），`WL.PATCH` 直接内联使用，**常驻加载器 ABI v1 零改动、零重刷**。

### 坑 17：Format 6 OSD 140 Hz 轮询渲染导致伪色与 Photo LUT 严重卡顿（迁移至原生 NV12 显示管线）

- **现象**：旧版 False Color、Photo 3D LUT 与 Video Log LUT 均挂在 `0x41013668`（~140 Hz 轮询）中读取 NV12 再逐像素三线性插值并写 Format 6 OSD 图层，导致画面卡顿、拖慢 RTOS 主循环、且易与原厂 HUD/菜单发生 alpha 覆盖冲突。
- **根因**：
  1. `0x41013668` 是高频状态轮询而非视频帧同步点，叠加全屏 8 顶点三线性插值会严重挤占 A53 算力；
  2. Format 6 OSD 属于叠加层而非视频帧缓冲，强行当视频滤镜层使用存在带宽与合成开销。
- **已验证修复**：
  1. 新增纯只读（0 `.data`/0 `.bss`）通用管线 `runtime/z52_lv_pipe.h` / `runtime/z52_lv_pipe.c`，挂钩在反汇编确认的 EXPEED 7 原生 LiveView 帧提交点 **`0x402D5C28 -> bl 0x402D9094`**（`stage="before"`，Loader Slot 10；**切勿**挂错到仅用于回放/菜单的 `0x402DDDDC`）；
  2. 在 `core/gate` RAM 中开辟 32 KB L1D 常驻快速查表缓存 `fast_lut[16][16][32]`（按 `Cb/Cr` 16×16 切片 + `Y` 32 档线性插值），就地改写帧描述符 `x0` 指向的 NV12/NV16 `Y/UV` 平面（附 4 点前后像素指纹校验，防止暂停帧被重复调色）；
  3. Photo 3D LUT、Video Log LUT、False Color 统一通过 `z52_core_ram()->lv` 注册指针并按模式仲裁（视频：`False Color > Video Log LUT`；照片：`Photo 3D LUT`），静态拍照 JPEG 仍保留编码前 17³ 完整三线性 NV16 原位烘焙。QEMU 实测 Photo LUT **20.0 FPS**、False Color **14.0 FPS**，`osd_sentinels = 0`。

### 坑 18：Multi-Log View Assist 双槽位（`IX=0` & `IX=1`）与 `g14` 双重 LUT 叠加

- **现象**：切换 S-Log3 / Log3G10 后开启机内 View Assist 或 Video Log LUT 时，部分场景色彩未生效，或出现双重 Rec.709 过曝/高反差。
- **根因**：
  1. Z5 II C1.20 的 View Assist 表存在 **`IX=0`**（`0x0A02810C78/C90`、`0x0A02811D38/DB8`）和 **`IX=1`**（`0x0A02810CA8/CC0`、`0x0A02811E38/EB8`）两套槽位，旧代码仅覆写了 `IX=0`；
  2. 开启自定义 Video Log LUT 时若原厂 `g14 View Assist`（属性 ID **`0x040018C6`**，反汇编确认自 `0x40846AB4`）仍为 `1`，硬件 View Assist 与自定义 LUT 会同时生效；此外旧代码限制 Slots 2..8 仅在 N-Log 模式下工作，SDR 视频加载创意 LUT 无效。
- **已验证修复**：
  1. `features/video/log/log.c` 备份/写入/恢复同时覆盖 `IX=0` 与 `IX=1` 全部 4 组矩阵 + 4 组 Curve B 表（`ram_bytes = 3584`）；
  2. `z52_log_lut.c` 在启用任意 LUT 时主动调用 `fw_prop_set(FW_PROP_VIEW_ASSIST_G14, 0u)` 关闭 `g14`，并放开 Slots 2..8 在任意视频模式（Log 或 SDR）下生效。

### 坑 19：S-Log3 / Log3G10 宽色域虚拟蓝原色的负 CIE Y 死黑截断（ACES 1.3 色域压缩）

- **现象**：用常规「按 Rec.709 CIE 亮度 `lum = 0.2126R + 0.7152G + 0.0722B` 向中性灰拉回、且 `lum <= 0` 置黑」算法生成 S-Log3 / Log3G10 → Rec.709 17³ LUT 时，SMPTE 彩条纯蓝条在 Log3G10 下直接变成 **`(0, 0, 0)` 死黑**，且红/绿高饱和色发生洋红/青色偏。
- **根因**：Sony `S-Gamut3.Cine`（`B=(0.0890, -0.0870)`）与 RED `REDWideGamutRGB`（`B=(0.095612, -0.084589)`）的蓝原色均位于 CIE 马蹄图外侧的**负 y 虚拟原色区**，其 `M_src_to_709` 的蓝通道 CIE Y 权重为负（`-0.1001` / `-0.1297`）。在 17³ YCbCr 立方体强蓝格点上，`lum` 会算出负值从而被直接清零。
- **已验证修复**：在 `slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 生成算法中改用 **ACES 1.3 参考色域压缩**（以 `achromatic = max(R, G, B)` 替代 CIE Y 计算距离，阈值 `th = 0.92` 双曲平滑压入 Rec.709）+ 胶片高光滚降，且对 `icb == 8 && icr == 8` 中性灰节点做零色偏精确计算。验证 18% 灰准确 `(113,113,113)`，纯蓝与 7 彩条均无死黑与色相偏移。

### 坑 20：OpenGate 3:2 切入卡死（缺失 `.data` `og_sync` 表与 `reduced_geom`/`og_plan` 挂钩）

- **现象**：在 `0x111` 选择 `N-RAW 12-bit 3:2 (NEV)` 返回 LiveView 时直接卡死或画面几何异常。
- **根因**：参考 `RdWing/z63patch` `open_gate_geom.c` 对比 Z5 II C1.20 反汇编发现，仅挂 `rate_row`/`active_0..1`/`coded_0..2` 不够：
  1. `.data` 区 `og_sync` 表（13 个半字尺寸/行数项 + 2×16 B 模式块：`FW_OG_REC6_VA`、`FW_OG_REC4_VA`、`FW_OG_BLOCK_OPEN_VA`、`FW_OG_RAW_ROWS_VA` 等）仍保留 16:9 参数，导致 3:2 高度裁剪计算下溢；
  2. 缺少 5 处 `fw_og_reduced_geom`（`0x4103E8C0`）、第 3 处 `og_active_2`（`0x4103ECDC`）及 `fw_og_plan`（`0x4103B3BC -> 0x4103D000`）挂钩；
  3. `z52_vft_pick_nraw_3_2()` 写入 `fmt` 与调用原厂回调的顺序不对会触发状态竞争。
- **已验证修复**：在 `features/video/nraw_opengate/` 中完整补齐 `.data` `og_sync` 备份/替换/还原、8 个新挂点（`reduced_geom`×5 + `og_active_2` + `og_plan`，占用 Loader Slots `11..17`）并修正选单回调顺序。

### 坑 21：QEMU 仿真 N-RAW / OpenGate 与色彩管线的 3 个常见陷阱

1. **N-RAW 走副 ISP1（`0x15140000`）+ `source2`（`engine1518[2]`）**：
   - H.265/ProRes 走主 ISP0（`0x15100000`）+ `source0`（`engine1518[0]`），而 N-RAW（含原厂 16:9 与 OpenGate 3:2）会切换到 ISP1 + `source2`；
   - 原 `qemu-z63` 的 `nikon-z63-z9lab.h` 默认未开启 `video-secondary-isp-model` / `video-secondary-sensor-model` / `video-secondary-parallel-model` / `video-secondary-source-end-model` / `video-raw-queued-input-model` / `video-raw-packet-ring-model` / `video-raw-receiver-banks-model`，且 `nikon-z63-z9lab.c` 中 `engine1543_video_ready` / `video_secondary_isp_ready` / `engine151_video_ready` 硬编码了 `width <= 4096 && height <= 2160 && 16:9` 及仅认 `engine1518[0]`，导致一进 N-RAW 或 OpenGate 就触发 `BLK-FAM unmodeled write addr=0x15432004` 停机。已在 `qemu-z63` 中一并修复并放行至 `6144×4096` 与 3:2 比例。
2. **`qemu/run_z52.sh` 的 `COLOR_PIPE` 默认值**：旧脚本默认 `COLOR_PIPE="off"` 会直接旁路硬件 Log/View Assist 色彩管线，容易误判为「Log 颜色不生效」；现已改为默认 **`COLOR_PIPE="auto"`**。
3. **QMP `mcu-keys` 与 `scanout-dump` 采样时序**：
   - `mcu-keys` 使用瞬时按键名（如 `"menu"` 保持 `>= 340 ms` 后写 `""` 释放，不要写 `"menu=1"`；保持时间过短如 `140 ms` 会被 GPIOF 矩阵消抖滤掉）；
   - `scanout-dump` 按 1 Hz 定时器落盘，切换 LUT/模式后必须等待至少 2 次文件 `mtime` 更新后再采样像素，避免读到上一状态缓存帧。

### 坑 22：何时必须重刷常驻加载器 (`eg2270_loader.bi`)

- 仅修改 `WL.PATCH` 内部业务代码、表数据或复用已有跳板槽位时，**不需要**重刷加载器（`patch.py --build-patch` 会比对 `loader_id` 确认一致）。
- **以下改动会改变 `loader_id` 并要求重刷一次 `eg2270_loader.bi`**：
  1. 扩充或变更常驻加载器的 ROM 跳板槽位（例如本次为支持 NV12 LiveView 管线 `0x402D5C28` 与 OpenGate 7 处新挂点，将 `Z52_LOADER_MAX_SLOTS` 从 **`10` 扩容至 `18`**）；
  2. 修改编入常驻加载器的核心运行时（如本次将 `runtime/z52_lv_pipe.c` 与 32 KB `fast_lut` 缓存纳入 `core/gate`）。
- 实机上若用旧版 10 槽加载器加载新版 18 槽 `WL.PATCH`，加载器会通过 `z52_loader_id_const`（新版 `0x1867c68e`）检测到错配并返回 `BAD_ID`，安全回退到 100% 原厂固件，不会变砖；只需用新版 `build/loader/Z5_2_0120_loader.bin` 重刷一次加载器即可。

### 坑 23：固件版本页 (`0x2ED`) 的 16 位 UI 标志 `0x403F8D2C` vs 32 位属性 `fw_prop_get (0x403F8D44)`

- **现象**：在固件版本页（`Page 0x2ED`，`.data` 入口指针 `0x0A028F1F50 -> 0x405B07A8`）底部显示自定义状态标识时，误调用 `fw_prop_get(0x111u)`（`0x403F8D44`）判断是否为升级确认界面，导致恒返回非零并直接提前退出、文字不显示。
- **根因**：`0x405B07A8` 调用的是 16 位 UI 标志查询函数 **`0x403F8D2C(0x111)`**（普通版本查看页返回 `0`，SD 卡更新确认页返回非零），而非 32 位属性表函数 `0x403F8D44`。此外 `normal_slots` 最多仅循环 7 项（`0..6`），因此底部第 4 行控件 **`0x0CFE`**（`(143,254)-(183,290)`，与 `[C]` 左对齐）与 **`0x105C`**（`(236,262)-(652,290)`，416 px 宽，位于黄色「完成」按钮正上方）在正常查看页永久空闲，完全不占右上镜头 `[LF]`（`0x1039/0x103A`）及中间配件行空间。
- **已验证修复**：新增纯 RO 模块 `runtime/z52_fwver.c`，调用 `fw_fwver_is_update(0x111u)`（`0x403F8D2C`），占用独立动态文本槽 `268 / 269`（避开原厂 `0..24` 与菜单框架 `271..299`），同时合入常驻加载器与静态固件；已在 QEMU 实拍截图验证纯 Loader、Loader + `WL.PATCH` 及 Full 一体化固件三种状态。
