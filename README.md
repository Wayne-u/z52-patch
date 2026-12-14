# Nikon Z5 II (C1.20) Custom Firmware Toolchain

面向 **Nikon Z5 II C1.20** 的自制固件开发、补丁编译链接、加密校验与 QEMU 仿真工具链。

> 原理说明、安全注意事项、Z5 II 关键地址/寄存器/MCU 引脚映射详见 [docs/Z52_TECHNICAL_NOTES.md](docs/Z52_TECHNICAL_NOTES.md)。

---

## 1. 目录结构

```text
Z52_CUSTOM_FIRMWARE/
├── origin_bin/                  # [只读] 官方原始固件 Z5_2_0120.bin（请勿修改）
├── keys_backup/                 # [只读] 已提取的 AES 密钥与外层 SHA-1 盐（请勿外泄）
├── unpacked_z52/                # [只读] 解包后的原始 5 个子镜像（eg2270 / ex2270 / li2270 等）
├── profiles/
│   └── z52-c120-package.json    # Z5 II C1.20 固件布局、代码洞与符号配置表
├── z52patch/                    # 核心补丁框架（Image / clang 链接器 / 加密重打包 / 独立校验）
├── tools/
│   ├── selftest_z52patch.py     # 工具链自检脚本
│   ├── build_hello_world.py     # 最小端到端 C Hook 补丁模板（编译+注入+重打包+校验）
│   ├── nikon_fw_tool.py         # 底层解包/重打包工具
│   ├── nikon_ptp_mem.py         # USB PTP 实机内存读写工具
│   ├── z52_capture_key.py       # 实机抓 AES 密钥脚本（已完成，留档）
│   └── z52_capture_salt.py      # 实机抓 SHA-1 盐脚本（已完成，留档）
├── qemu/
│   ├── run_z52.sh               # 统一 QEMU 启动器（交互窗口 / 无头截图 / 函数追踪）
│   ├── setup_qemu.sh            # 一键拉取并编译 QEMU 10.2.4 + z63-qemu + Z5 II 补丁
│   ├── build_snor_user_z52.py   # 生成合成 SNOR_USER 镜像 (qemu/snor_user_z52.bin)
│   ├── z52_nand_provision.py    # 制作 Z5 II NAND 镜像 (nand_z52.img)
│   ├── diag_z52_tasks.sh        # 导出运行中 RTOS 全部 255 个任务状态
│   └── z52_qemu_overlay.patch   # Z5 II 相对 z63-qemu 的完整适配补丁
├── docs/
│   └── Z52_TECHNICAL_NOTES.md   # 原理、注意事项、关键地址/寄存器/引脚参考
└── build/                       # 编译输出目录（.gitignore 忽略）
```

---

## 2. 迁移到原生 WSL

在 WSL（如 Ubuntu 26.04）中执行：

```bash
# 1. 复制工程到原生 Linux 文件系统（避免 /mnt/d 的跨文件系统 IO 瓶颈）
cp -a /mnt/d/Z52_CUSTOM_FIRMWARE ~/Z52_CUSTOM_FIRMWARE
cd ~/Z52_CUSTOM_FIRMWARE

# 2. 确保脚本为 LF 换行并具备执行权限
sed -i 's/\r$//' qemu/*.sh
chmod +x qemu/*.sh

# 3. 确认 Python / clang 依赖（若尚未安装）
sudo apt-get update && sudo apt-get install -y python3 python3-cryptography clang
```

> 说明：已编译好的 QEMU 和运行时镜像默认位于 `~/z52-qemu-build/qemu-z63`（分支 `nikon-z52`）和 `~/z52-qemu-build/run_z52/`（含 `nand_z52.img` 与 `bars.raw`）。如需换目录，可设置环境变量 `Z52_QEMU_DIR` / `Z52_RUN_DIR`。
> 若在新 WSL 环境中从零编译 QEMU，直接运行 `./qemu/setup_qemu.sh`。

---

## 3. 常用命令速查

所有命令均在工程根目录（`~/Z52_CUSTOM_FIRMWARE`）下执行：

### 3.1 补丁编译与校验

```bash
# 工具链自检（clang 编译链接 + 加密重打包 + 独立校验）
python3 tools/selftest_z52patch.py

# 构建并校验最小 Hello World C Hook 补丁
# 产物：build/hello_world/eg2270_hello.bi（QEMU 用）和 Z5_2_0120_hello.bin（加密包）
python3 tools/build_hello_world.py

# 重新生成合成 SNOR_USER 镜像（qemu/snor_user_z52.bin）
python3 qemu/build_snor_user_z52.py
```

### 3.2 QEMU 启动与调试

```bash
# 1. 启动交互式 GUI 窗口（WSLg / X11，运行官方原版固件）
./qemu/run_z52.sh

# 2. 启动交互式 GUI 窗口（运行自定义补丁固件）
./qemu/run_z52.sh --fw build/hello_world/eg2270_hello.bi

# 3. 无头启动 + 唤醒拍摄 HUD + 导出 1024x682 截图
./qemu/run_z52.sh --headless --wake-hud --out-png build/hud.png

# 4. 无头启动 + 追踪指定 AArch64 函数调用（验证 C Hook 是否命中）
./qemu/run_z52.sh --fw build/hello_world/eg2270_hello.bi \
  --headless --trace 0x408d4000:0x40c8f574

# 5. 仅启用 Z5 II RTOS 模块日志追踪（输出在 ~/z52-qemu-build/run_z52/z52_trace.log）
./qemu/run_z52.sh --headless --trace default

# 6. 导出 RTOS 全部存活任务状态表（输出在 ~/z52-qemu-build/run_z52/tasks_z52.txt）
./qemu/diag_z52_tasks.sh
```

### 3.3 QMP 运行时控制（触屏 / 按键）

QEMU 启动后会监听 Unix Socket `~/z52-qemu-build/run_z52/qmp.sock`，可实时发送触屏或按键：

```bash
# 示例：唤醒 HUD（拉低 GPIOF 行引脚 F8/F9/F10）
# 示例：触屏点击 (x, y)，坐标范围 0..1023 x 0..681，抬起为 "up"
python3 -c '
import socket, json, time
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect("/home/wayne/z52-qemu-build/run_z52/qmp.sock")
s.recv(4096); s.sendall(b"{\"execute\":\"qmp_capabilities\"}\n"); s.recv(4096)
s.sendall(json.dumps({"execute":"qom-set","arguments":{"path":"/machine","property":"touch","value":"512:341"}}).encode()+b"\n")
print(s.recv(4096).decode())
time.sleep(0.3)
s.sendall(json.dumps({"execute":"qom-set","arguments":{"path":"/machine","property":"touch","value":"up"}}).encode()+b"\n")
print(s.recv(4096).decode())
'
```

---

## 4. 人工开发标准流程

1. **编写补丁脚本**：复制 `tools/build_hello_world.py` 作为起点，在 C 代码中用 `extern ... original_<hex_va>(...);` 引用原固件函数，通过 `z52patch.compile_and_link()` 链接进 `cave_primary` (`0x408D4000`)。
2. **施加受检修改**：用 `Image.put(va, data, purpose, expected=...)` 或 `zero=True` 修改原镜像，确保无重叠、原字节严格匹配。
3. **重打包与独立校验**：调用 `pkg.replace_main()` 生成新固件包，并用 `verify_package_pair()` 验证除允许范围外其余字节 100% 一致且 SHA-1/CRC16 合法。
4. **QEMU 实机仿真验证**：先用 `./qemu/run_z52.sh --fw <eg2270_patched.bi> --headless --trace <hook_va>` 确认 Hook 命中且能正常进入实时取景，再开 GUI 窗口实测交互。
5. **绝对不要跳过 QEMU 直接刷机**：任何涉及可执行代码或菜单结构的修改，必须先通过 `verify_package_pair` 与 QEMU 启动验证。

## 5. 参考链接
https://github.com/RdWing/z63patch

https://github.com/XinmiaoZhao/NikonFirmwarePatch

https://github.com/J-X-C-Z/Z63-Ultra