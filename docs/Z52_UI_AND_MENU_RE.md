# Nikon Z5 II (C1.20) 原生 UI 与菜单引擎逆向参考

> 本文档持久化记录 Z5 II C1.20 (`eg2270_0120i0.bi`) 菜单系统、页表、行表、事件表、动态文本槽以及视频/声音/固件版本原生子页的逆向结果，供后续菜单与 UI 开发直接复用，避免重复反编译。
>
> 相关参考：[docs/README.md](README.md) · [Z52_TECHNICAL_NOTES.md](Z52_TECHNICAL_NOTES.md) · [DEV_TESTING_AND_PITFALLS.md](DEV_TESTING_AND_PITFALLS.md) · [FEATURES_AND_ARCH.md](FEATURES_AND_ARCH.md)

---

## 1. 全局菜单主表与句柄表

### 1.1 Master Page Table（全局页索引表）
- **基址**：`0x0A028FA028`（验证公式：`PHOTO_ENTRY_PTR_VA` 引用位于 `0x0A028FA9A8 = 0x0A028FA028 + 0x01A * 0x60`）
- **步长**：`0x60` 字节 / Page ID (`pid`)
- **关键字段**（相对于 `E = 0x0A028FA028 + pid * 0x60`）：
  - `*(uint64_t *)(E + 0x00)`：**Handler Table VA**（该页回调函数表首址）
    - `[+0x00]` = `entry(void *window)`
    - `[+0x20]` = `refresh(void *window)`
  - `*(uint64_t *)(E + 0x28)`：**Page Descriptor VA**（该页静态/可写 `.data` 描述符）
    - `[+0x00]` = `uint64_t hdr`（`bit 31 = 0x80000000` 表示带左侧菜单栏背景条）
    - `[+0x08]` = `uint64_t elements_ptr`（68 字节/项的可视元素数组，以 `type==0` 终止）
    - `[+0x10]` = `uint64_t items_ptr`（44 字节/项的行描述符数组）
    - `[+0x18]` = `uint64_t events_ptr`（每行一个 `uint64_t` 指针，指向 `32 B/条` 的事件转移表）
    - `[+0x20]` = `uint16_t count`（总行数）

### 1.2 左侧边栏图标归属（按 Page ID 域决定）
尼康窗口管理器按 **Page ID 所属区间** 点亮左侧边栏图标，因此**切勿跨大菜单共用同一个子页 ID**（否则会出现“从设定/照片点开子页，左侧图标却跳成绿色摄像机”的串台现象）：

| 菜单域 | 左侧图标 | 父菜单 Page ID | 父菜单 Descriptor / Handler | 推荐空闲叶级子页 ID | 子页 Descriptor / Handler / Stock Entry / Stock OK |
| --- | --- | --- | --- | --- | --- |
| **Photo** | 绿色相机 | `0x01A` (48 行) | `0x0A028D0780` / `0x0A028EAA98` | **`0x0BC`** | `0x0A028D3A20` / `0x0A028EC5F0` / `0x4060A56C` / `0x4060A580` |
| **Video** | 绿色摄像机 | `0x105` (46 行) | `0x0A028C35D0` / `0x0A028ECF78` | **`0x114`** | `0x0A028C3A80` / `0x0A028ED2C0` / `0x40577910` / `0x4057797C` |
| **Custom (`a–g`)** | 铅笔 | `0x18A` (92 行) | `0x0A028BAC50` / `0x0A028EE5A8` | **`0x23F`** | `0x0A028BE4E0` / `0x0A028EF430` / `0x4054172C` / `0x40522140` |
| **Setup (`照相机声音`)** | 橙色扳手 | `0x2D5` (6 行) | `0x0A028CEF20` / `0x0A028F1668` | **`0x2D7`** | `0x0A028CEFC0` / `0x0A028F16B8` / `0x405B3E68` / `0x405B3EEC` |

> 注：Setup 顶层菜单为 `0x297`（51 行，`0x0A028CDBC0` / `0x0A028F0E70`），其中 row `[30]` 为 `照相机声音` (`item=0x37ba`，跳转 `0x2D5`)，row `[48]` 为 `固件版本` (`item=0x37a5`，跳转 `0x2ED`)。Custom Settings 分类页 `a–g` 为 `0x185`（`0x0A028BAAC0` / `0x0A028EE3A0`），统一展开列表页为 `0x18A`（`entry=0x40523D70`, `refresh=0x40524688`）。

---

## 2. 行结构 (`44 B = 11 × uint32_t`)、事件表与核心 UI 原语

### 2.1 行描述符 (`uint32_t row[11]`)
- `row[0]`：左列标题文本 ID（若 `row[4] & 0x200` 置位，则按 **动态文本槽号** `0..299` 读取；否则按 29 语言静态字符串 ID `0..3014` 读取）
- `row[4]`：标志位（常见：`0x10104d` 普通带右值行、`0x101840/0x101849` Custom Settings 带 `a–g` 编号栏行；`bit 9 = 0x200` 启用动态文本槽）
- `row[5]`：右列值/图标 ID（`0x113` 画面尺寸页中为左侧分辨率+帧频图标 ID，如 `6177/6179/6181` = `6K 30p/25p/24p`，`6199/6201/6203` = `4K 30p/25p/24p`）
- `row[6]`：**全局唯一 `item_id`**（如 `0x3011`、自定义 `0x2F95+`；所有 `fw_row_index` / `fw_widget_find` / `fw_row_value` 均按此 ID 定位）
- `row[7]`：行样式/徽章（Photo/Video/Setup = `0x00040004`，Custom Settings `0x18A` = `0x00130013`）

### 2.2 事件转移表 (`32 B = 4 × uint64_t`，以 `e == 0x3F7` 终止)
每条格式：`{ event_code, handler_fn, guard_fn, next_page_id }`
- `0x2AF` / `0x2B0`：上/下方向键（注意：Custom Settings `0x18A` 使用专用 `0x40539248` / `0x40539254` 以同步 `a–g` 章节头！）
- `0x2B2` / `0x2B7` / `0x2CB` / `0x2DA`：OK / 右键 / 触摸点击（叶级子页目标 `next_page_id = 0x6E3` 表示选中并返回父页；父菜单行目标为对应子页 ID）
- 域专用刷新事件回调（跨菜单绝不可混用）：
  - Photo `0x01A`：`0x405F69DC`
  - Video `0x105`：`0x4057D8FC`
  - Setup `0x297` / `0x2D5`：`0x405B2B2C`
  - Custom `0x18A`：`0x40539248` / `0x40539254` / `0x40539260`

### 2.3 动态文本槽与样式引擎 (`FW_STYLE_WORDS_VA = 0x0A03423738`)
- 槽位总数：**300 个（`0..299`）**，每槽 `24 B`（`0x0A03423738..0x0A03425358`），单槽文本长度上限 `50` 字节（`0x32`，见 `fw_text_store @ 0x403FF600`）。当前严格分区分配（见 `z52patch/menu_gen.py` 与 `runtime/z52_fwver.c`）：
  - **`0..24`**：尼康原厂动态槽（含 `0x2ED` 固件版本原厂条目等，补丁绝不触碰）
  - **`268..269`**：`runtime/z52_fwver.c` 专用（`Z52_FWVER_SLOT_BADGE = 268`, `Z52_FWVER_SLOT_TEXT = 269`）
  - **`270`**：`MENU_SLOT_SUB_TITLE`（四域共用叶级子页顶部标题）
  - **`271..279`**：`MENU_SLOT_SUB_OPT_BASE`（叶级子页选项槽，支持最多 **`MENU_MAX_OPTIONS = 9`** 项，如 `OFF` + 8 LUT 槽位；`z52_menu_apply_font_slot` 覆盖 `271..299`）
  - **`280..299`**：`TextSlotAllocator` 动态分配池（20 槽，分配给自定义父菜单项标签/右值及 `nraw_opengate` `0x111`/`0x113` 动态标签）
- `runtime/z52_menu_kit.c` 同时导出 `z52_menu_register_dynamic()`（最多 `Z52_MENU_MAX_DYNAMIC` 项），供 `WL.PATCH` 运行期注册菜单项。
- `fw_text_store(const char *ascii, uint32_t slot, uint32_t style)` (`0x403FF600`)：
  - **左列行标题 / 子页选项**：`style = 4`（配合 `z52_menu_apply_font_slot` 匹配原厂主菜单字体大小）
  - **子页顶部标题**：`style = 3`
  - **父菜单右列取值**（实测见 `0x405B3C90`、`0x40577E50`）：尼康原厂使用 **`style = 0x46` (70)**（右对齐紧凑小字），并配合 3–6 字符短码（如 `HIGH`、`N-Log`、`SDR`、`ARRI`、`SmHD`），避免压住右侧 `>` 箭头。

### 2.4 核心 UI 固件函数（已反汇编验证）
| 符号名 | VA | 签名 / 行为 |
| --- | --- | --- |
| `fw_row_index` | `0x403BA0A8` | `int32_t (void *window, uint32_t item_id)` — 按 `item_id` 查当前窗口行索引（`-1` 未找到） |
| `fw_hide_row` | `0x403BCB68` | `void (void *window, uint32_t row_idx, uint32_t hide)` — `hide=1` 隐藏、`hide=0` 显示该行 |
| `fw_row_value` | `0x40515C7C` | `void *(void *window, uint32_t item_id, uint32_t widget_id=0x4B19)` — 获取行右列值控件 |
| `fw_text_store` | `0x403FF600` | `void (const char *s, uint32_t slot, uint32_t style)` — 写入动态文本槽（最大 50 B） |
| `fw_text_bind` | `0x40403228` | `void (void *widget, uint32_t slot_or_strid)` — 绑定动态槽或静态文本到控件 |
| `fw_widget_find` | `0x403A71AC` | `void *(uint32_t widget_id, void *list_at_win_plus_0x18)` — 查找窗口子控件 |
| `fw_widget_show` | `0x40402FF0` | `void (void *widget, uint32_t visible)` — 显隐控件 |
| `fw_widget_set_fg` / `_bg` | `0x40403028` / `0x40403030` | `void (void *widget, uint32_t idx, uint32_t color)` — 设置前/背景色（如 `0x00` 黑 / `0x3A` 白） |
| `fw_row_enable` | `0x403FE3DC` | `void (void *row_widget, uint32_t disabled)` — `0` 启用、`1` 灰显 |
| `fw_set_cursor` | `0x403BA890` | `void (void *window, uint32_t item_id)` — 定位高亮光标 |
| `fw_set_mark` | `0x403BA900` | `uint64_t (void *window, uint32_t item_id, uint32_t on)` — 设置右侧勾选/选中框 |
| `fw_prop_get` / `_set` | `0x403F8D44` / `0x403F8D48` | 读写 32 位固件属性（如 `0x06000F06` = 视频文件类型 `vft`） |
| `fw_fwver_is_update` | `0x403F8D2C` | `uint32_t (uint32_t flag_id)` — 查询 16 位 UI 标志（`0x111` 在 SD 升级确认页返回非零） |

---

## 3. 原生子页专项逆向结果

### 3.1 `视频文件类型` (`0x111`) 与 `画面尺寸/帧频` (`0x113`)
- **`0x111` (`Video file type`)**：`p=0x0A028C3990`, `entry=0x405779B8`, `refresh=0x40577DDC`, `OK=0x40578308`, `cnt=10`
  - Row `[0]` `item=0x2fe0`：`N-RAW 12-bit (NEV)` → `vft = 6`（原厂可见，右键进 `0x112` 色调模式 `SDR/N-Log`）
  - Row `[1]` `item=0x2fe1`：原厂预留槽（原 ProRes RAW，Z5 II 上 `0x405779B8` 末尾调用 `fw_hide_row(win, idx, 1)` 将其隐藏）。`0x40577DDC` (`refresh`) 已内置其右列色调模式绑定（`0x04000F4D` / `SDR` / `N-Log`），右键同样支持进入 `0x112`！
  - `item_id -> vft` 映射表：`0x429F7588`（10 项 `{item_id, vft}`）；`vft -> item_id` 映射表：`0x429F8E50`（6 项）。
  - **复用方式**：在 `0x111` 放行（`fw_hide_row(win, idx, 0)`）并动态重命名 `0x2fe1` 为 `N-RAW 12-bit 3:2 (NEV)`；点击 `0x2fe1` 时将 `0x06000F06` 设为 `6`（走原生 N-RAW 管线）并置位 `nraw_is_3_2 = 1`；点击 `0x2fe0` 时设为 `6` 并清零 `nraw_is_3_2 = 0`。
- **`0x113` (`Frame size/frame rate`)**：`p=0x0A028C3A30`, `entry=0x40576ECC`, `refresh=0x40577874`, `OK=0x4057B400`, `cnt=127`
  - 顶部副标题控件 ID = **`0x6A2`**（由 `0x40576F24` 查找并绑定文件类型名，可在 3:2 模式下绑定为 `"N-RAW 12-bit 3:2 (NEV)"`）。
  - 元数据表 `0x429F6750`（每项 `24 B = 6 × uint32_t`：`{item_id, vft, fps_code, res_code, extra, icon}`），`vft == 6`（N-RAW）关键行：
    - `[75..77]` `item=0x305e / 0x305f / 0x3060`：**原生 6K FX 30p/25p/24p**（原厂禁用占位，自带原生 `6K 30p/25p/24p` 图标 `val=6177/6179/6181`！）
    - `[87..89]` `item=0x3063 / 0x3064 / 0x3065`：**原生 4K FX 30p/25p/24p**（原厂可见 `[FX] 4032×2268; 30p/25p/24p`，图标 `val=6199/6201/6203`）
    - `[99..101]` `item=0x306a / 0x306b / 0x306c`：**4K DX 30p/25p/24p**（原厂可见 `[DX] 3984×2240; 30p/25p/24p`）
  - **原生 6K 与 4K 复用方式（`features/video/nraw_opengate/nraw_opengate.c`）**：
    - `z52_fsfr_entry()` 放行 `[75..77]` 并为 `[75..77]` 与 `[87..89]` 绑定动态标签（16:9 显示 `6048x3402` / `4032x2268`，3:2 显示 `6048x4032` / `4032x2688` 并隐藏 DX `[99..101]`，若原光标在 DX 则自动回落至 6K/4K FX 对应帧率）；
    - **`z52_fsfr_pick_nraw()` 绝不将 6K 行 `[75..77]` 重定向至 4K 行 `[87..89]`**：原厂 `fw_fsfr_ok`（`0x4057B400`）查表 `0x429F6750` 原生写入 **`0x05000F4E = 6`（6K）** 与 `0x05000F50 = 6/7/8`（30p/25p/24p），配合 `0x4103BB48 -> 0x4103E540` 计划选择器钩子直通 Z5 II 原生 6K `REC6`（`0x0A029842B8`）管线！选中 `[87..89]` 则原生写入 `0x05000F4E = 4`（4K FX）。

### 3.2 `设定菜单 -> 照相机声音` (`0x2D5`) 与 `快门音类型` (`0x2D7`)
- **`0x2D5` (`Camera sounds`)**：`p=0x0A028CEF20`, `entry=0x405B3B30`, `refresh=0x405B3BB4`, `cnt=6`
  - 原厂 6 行：`[0] 0x386e` (快门音开关), `[1] 0x39c7` (音量), **`[2] 0x39cd` (快门音类型 → 跳转 `0x2D7`)**, `[3] 0x37f3` (蜂鸣音开关), `[4] 0x37bb` (音量), `[5] 0x37bc` (音调)。
  - **为什么 Z5 II 原厂不显示**：`0x405B3B30` (`entry`) 极其精简，仅依次对 `0x386e`、`0x39c7`、`0x39cd` 调用 `fw_hide_row(win, idx, 1)` 隐藏！
  - **复用方式**（见 `firmware/z52_c120/menu_catalog.py`）：保持原厂 6 行不变（`0x386e`/`0x39c7`/`0x39cd` 仍由原厂隐藏），克隆 `0x39cd` 行模板（强制 `r[10] = 0x2` 以对齐蜂鸣音行高/样式）追加为第 7 行（`unhide_custom_on_entry = True`），将自定义 `Shutter sound` 绑定到动态文本槽，并接管其同域叶级子页 **`0x2D7`**（位于 Setup 域，左侧保持橙色扳手图标）。

### 3.3 `自定义设定` (`0x18A`, 92 行)
- `p=0x0A028BAC50`, `entry=0x40523D70`, `refresh=0x40524688`, `items=0x4392F040`, `events=0x43930010`
- `0x40523D70` 全部通过 `fw_row_index(window, item_id)` 按 ID 查找行，无硬编码行号，插行 100% 安全。
- `g`（视频）区末尾关键原厂行：
  - `[83]` `0x3227` `View assist` (`色彩显示辅助`)
  - `[84]` `0x32B8` `Zebra pattern` (`条纹图案`) ← **`False color` 插入此行正下方**
  - `[85]` `0x32C4` `Limit zebra pattern tone range`
  - `[87]` `0x34B2` `Brightness information display` (`亮度信息显示`)

### 3.4 `固件版本页` (`0x2ED`) 底部第 4 行徽章与状态文本 (`runtime/z52_fwver.c`)
- **入口钩子**：`.data` 函数指针 `FW_FWVER_ENTRY_PTR_VA = 0x0A028F1F50` 原指向 `fw_fwver_entry (0x405B07A8)`，替换为纯只读包装 `z52_fwver_entry()`（同时编入常驻加载器与静态固件）。
- **升级确认页保护**：先调用原厂 `fw_fwver_entry(window)`，随后调用 **`fw_fwver_is_update(0x111u)`（`0x403F8D2C`）**；若返回非零（SD 卡官方固件升级确认屏）直接退出，100% 保留原厂升级界面。
- **底部第 4 行原生空闲控件**（完全不碰左上 `[C]` `0x1037/0x1038` 或右上镜头 `[LF]` `0x1039/0x103A`）：
  - **徽章 `0x0CFE`**（`(143,254)-(183,290)`，style `0x0208`，黑字 `0x00` 白底 `0x3A`，动态槽 **`268`**）：常驻加载器模式显示 `"WL"`，静态固件显示 `"CF"`；
  - **状态行 `0x105C`**（`(236,262)-(652,290)`，宽 416 px，style `0x0228`，白字 `0x3A` 黑底 `0x00`，动态槽 **`269`**）：按 `z52_loader_state()` 实时显示 `"Loader v1 + Patch OK (6T/99H)"`、`"(WL.SKIP)"`、`"(ERR: BAD ID/CRC/ABI/HDR/INIT)"`、`"(No Patch)"` 或静态标签 `"Z52 CFW Static"`。

---

## 4. QEMU 实测验证发现（C1.20 UI 引擎内部细节）

以下硬件与 UI 引擎内部行为均已在 QEMU 中基于 `eg2270_full.bi` 与 `eg2270_loader.bi + Z52/WL.PATCH` 实测验证：

### 4.1 叶级子页视口几何（`PageDesc +0x20 .. +0x30`）
- 页描述符的 `+0x20..+0x37` 存放可滚动选项列表的 `(u16 count, rect1{x,y,w,h}, rect2{x,y,w,h})`：
  - 标准干净的 `0x114` 列表视口：`+0x20 = 0x02C4003A004C0000 | count`、`+0x28 = 0x02C4003A004C01E0`、`+0x30 = 0x00000000000001E0`（`x=76, y=58, w=708, h=480`）。
  - 原厂 `0x0BC`（照片域）两个矩形全为 `0x0`——若不向 `+0x20..+0x30` 写入 `FW_SUB_GEOM_CLEAN_*`，主体会渲染为空白黑屏。
  - 原厂 `0x23F`（自定义设定域）为 `x=0, y=0x74`，原厂 `0x2D7`（设定域）为 `y=0x74`（预留副标题空隙）；统一覆写为 `FW_SUB_GEOM_CLEAN_*` 后，4 个菜单域的子页几何完全一致。

### 4.2 共享叶级子页事件表（`0x2B7` 实体 OK 键）
- 原厂 `0x0BC`（照片域）遗漏了事件码 `0x2B7`（机身实体 OK 键按下），并夹带页面专用回调（`0x18C`、`0x113`、`0x2DC`）。
- 4 个菜单域的叶级子页（`0x0BC`、`0x114`、`0x23F`、`0x2D7`）均可安全复用同一套从 `0x114` 克隆的标准 14 项 OK 事件转移表（`z52_menu_ok_trans`，完整包含 `0x2B2` 右键、`0x2B7` 实体 OK 键、`0x2DA` 触摸确认 → `z52_menu_pick_custom` → `0x6E3` 返回父页）。

### 4.3 中日文界面下的 ASCII 标签字库（`FW_LANG_EN = 1`）
- 在 29 语言表中：`lang=0` 为日文、`lang=1` 为英文、`lang=8` 为简体中文。
- 调用 `fw_font_face(ZH, 1268)` 返回的字库会将 ASCII 小写字母 `'q'` 映射为尼康私有带框方块图标字形（`[■]`）。
- 在 `z52_menu_apply_font_slot` 中始终固定传入 `FW_LANG_EN`（`1u`）查询字体，即可在简中/日文/英文界面下均渲染出干净统一的原生拉丁字形。

### 4.4 自定义设定（`0x18A`）分类表与左侧徽章控件（`0x4B1D`）
- `0x405240AC`（`get_category_for_cur_row`）用 `row[6]`（`item_id`）在 `.rodata` 的 90 项分类表 `0x429E400C`（步长 `20 B`：`{u32 id2, u32 item_id, u32 cat_1based, u32 badge_icon, u32 style}`）中反查章节归属。
- 未知 `item_id` 会触发 `0x40523FA8` 回退到图标 `0`（沙漏 `⏳`）与字符串 `0`，导致顶部标题栏错乱。
- **零 `.text` 补丁方案**：原厂第 `76` 行（`item_id = 0x344E`，原标签 `0x43D 'Disable'`）是 `0x429E400C` 中已注册为 `g` 类（`cat=7 -> g 视频`）但永久隐藏的占位行；将其重定位到 `after_stock_row=84`（`g12 条纹图案` 正下方），在 `z52_menu_custom_entry` 中取消隐藏 `0x344E`，并隐藏其左侧编号徽章控件 `0x4B1D`（`fw_widget_show(fw_row_value(w, 0x344E, 0x4B1D), 0)`），既保持原生 `g 视频` 顶栏又维持 `0x18A` 精确 92 行。

### 4.5 原厂独立控件与列表行控件的动态文本绑定
- 行内子控件 ID（`0x403B1BA8..0x403BF680`）：`0x4B19`（`FW_MENU_VALUE_WIDGET`）= 右列值 / 左侧分辨率帧频图标（`r[5]`）、`0x4B1A`（`FW_MENU_CHEVRON_WIDGET`）= 右侧 `>` 箭头、`0x4B1D`（`FW_MENU_BADGE_WIDGET`）= `0x18A` 左侧编号徽章。
- **行主标题（`r[0]`）直接挂在 `row_w` 自身**（`fw_widget_find(item_id, window + 0x18)`）：`[row_w + 0x08] = text_id`，`[row_w + 0x0C] = mode`（`2` = 静态多语言字符串、`3` = 动态文本槽 `0..299`，由 `r[4] | 0x200` 自动置位）。
- 由于尼康在调用 `page_entry` **之前**就已创建 `row_w`，`page_entry` 在 `fw_text_store(...)` 之后必须补调 `fw_text_bind(row_w, slot)` 以触发 `0x40331034 -> 0x40329078`（清空字形缓存并将 `[row_w + 0x3C]` 置 `dirty=1`）。
- 对于独立静态文本控件（如 `0x113` 顶部副标题 `0x06A2`，其初始 `mode == 2`），`0x40331034` 会直接拒绝 `2 -> 3` 状态转换，必须使用尼康原厂三步转换序列（取自 `fw_vft_refresh @ 0x40577E14`）：
  1. `fw_widget_clear_text(w)`（`0x404030A4`）
  2. `fw_widget_init_dyn_text(w)`（`0x403FE724`）
  3. `fw_widget_set_text_mode(w, 3u, slot)`（`0x40402FC0`）
