# Nikon Z5 II (C1.20) Native UI & Menu Engine Reverse-Engineering Reference

> 本文档持久化记录 Z5 II C1.20 (`eg2270_0120i0.bi`) 菜单系统、页表、行表、事件表、动态文本槽以及视频/声音原生子页的逆向结果，供后续菜单与 UI 开发直接复用，避免重复反编译。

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

> 注：Setup 顶层菜单为 `0x297`（51 行，`0x0A028CDBC0` / `0x0A028F0E70`），其中 row `[30]` 为 `照相机声音` (`item=0x37ba`，跳转 `0x2D5`)，row `[48]` 为 `固件版本` (`item=0x37a5`)。Custom Settings 分类页 `a–g` 为 `0x185`（`0x0A028BAAC0` / `0x0A028EE3A0`），统一展开列表页为 `0x18A`（`entry=0x40523D70`, `refresh=0x40524688`）。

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
- 槽位总数：**300 个（`0..299`）**，每槽 `24 B`（`0x0A03423738..0x0A03425358`），单槽文本长度上限 `50` 字节（`0x32`，见 `fw_text_store @ 0x403FF600`）。补丁菜单占用 `270..299`：`270` 为子页标题、`271..279` 为叶级子页选项（支持最多 **`MENU_MAX_OPTIONS = 9`** 项，如 `OFF` + 8 LUT 槽位）、`280..299` 由 `TextSlotAllocator` 动态分配。
- `fw_text_store(const char *ascii, uint32_t slot, uint32_t style)` (`0x403FF600`)：
  - **左列行标题 / 子页选项**：`style = 4`（需配合 `z52_menu_apply_font` 匹配原厂主菜单字体大小）
  - **子页顶部标题**：`style = 3`
  - **父菜单右列取值**（实测见 `0x405B3C90`、`0x40577E50`）：尼康原厂使用 **`style = 0x46` (70)**（右对齐紧凑小字），并配合 3–5 字符短码（如 `HIGH`、`N-Log`、`SDR`、`ARRI`、`Leica`），避免压住右侧 `>` 箭头。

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
| `fw_row_enable` | `0x403FE3DC` | `void (void *row_widget, uint32_t disabled)` — `0` 启用、`1` 灰显 |
| `fw_set_cursor` | `0x403BA890` | `void (void *window, uint32_t item_id)` — 定位高亮光标 |
| `fw_set_mark` | `0x403BA900` | `uint64_t (void *window, uint32_t item_id, uint32_t on)` — 设置右侧勾选/选中框 |
| `fw_prop_get` | `0x403F8D44` | `uint32_t (uint32_t prop_id)` — 读取固件属性（如 `0x06000F06` = 视频文件类型 `vft`） |
| `fw_prop_set` | `0x403F8D48` | `void (uint32_t prop_id, uint32_t val)` — 写入固件属性 |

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
    - `[75..77]` `item=0x305e / 0x305f / 0x3060`：**6K FX 30p/25p/24p**（原厂禁用占位，自带原生 `6K 30p/25p/24p` 图标 `val=6177/6179/6181`！）
    - `[87..89]` `item=0x3063 / 0x3064 / 0x3065`：**4K FX 30p/25p/24p**（原厂可见 `[FX] 4032×2268; 30p/25p/24p`，图标 `val=6199/6201/6203`）
    - `[99..101]` `item=0x306a / 0x306b / 0x306c`：**4K DX 30p/25p/24p**（原厂可见 `[DX] 3984×2240; 30p/25p/24p`）
  - **复用方式**：放行 `[75..77]`，为 `[75..77]` 与 `[87..89]` 绑定动态文本槽（16:9 显示 `6048x3402` / `4032x2268`，3:2 显示 `6048x4032` / `4032x2688` 并隐藏 DX 行）；选中 6K/4K 行时同步更新 `nraw_opengate` 的 `format_mode` 并委托原厂 `0x4057B400` 切换 30p/25p/24p 帧率。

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

---

## 4. QEMU 实测验证发现（C1.20 UI 引擎内部细节）

The following hardware/UI engine details were verified live in QEMU against `eg2270_full.bi` and `eg2270_loader.bi + Z52/WL.PATCH`:

### 4.1 Leaf Sub-Page Viewport Geometry (`PageDesc +0x20 .. +0x30`)
- A Page Descriptor's `+0x20..+0x37` stores `(u16 count, rect1{x,y,w,h}, rect2{x,y,w,h})` for the scrollable option list:
  - Clean `0x114` list viewport: `+0x20 = 0x02C4003A004C0000 | count`, `+0x28 = 0x02C4003A004C01E0`, `+0x30 = 0x00000000000001E0` (`x=76, y=58, w=708, h=480`).
  - Stock `0x0BC` (Photo) has `0x0` for both rects -> renders a black empty body unless `+0x20..+0x30` are populated with `FW_SUB_GEOM_CLEAN_*`.
  - Stock `0x23F` (Custom) has `x=0, y=0x74`, and `0x2D7` (Setup) has `y=0x74` (subtitle gap). Overwriting with `FW_SUB_GEOM_CLEAN_*` aligns all 4 domain sub-pages identically.

### 4.2 Shared Leaf Sub-Page Event Table (`0x2B7` Hardware OK)
- Stock `0x0BC` (Photo) omits event `0x2B7` (hardware OK button press) and contains page-specific handlers (`0x18C`, `0x113`, `0x2DC`).
- All 4 domain leaf sub-pages (`0x0BC`, `0x114`, `0x23F`, `0x2D7`) safely share one canonical 14-entry OK transition table cloned from `0x114` (`z52_menu_ok_trans`, containing `0x2B2` Right, `0x2B7` OK, `0x2DA` Touch OK -> `z52_menu_pick_custom` -> `0x6E3` pop-back).

### 4.3 ASCII Label Font Face in CJK Languages (`FW_LANG_EN = 1`)
- In the 29-language table, `lang=0` is Japanese, `lang=1` is English, `lang=8` is Simplified Chinese.
- Querying `fw_font_face(ZH, 1268)` maps ASCII lowercase `'q'` to a Nikon circled-square icon glyph (`[■]`).
- Always querying `FW_LANG_EN` (`1u`) in `z52_menu_apply_font_slot` yields clean native Latin glyphs for ASCII menu labels across all UI languages (ZH/JP/EN).

### 4.4 Custom Settings (`0x18A`) Category Table & Left Badge Widget (`0x4B1D`)
- `0x405240AC` (`get_category_for_cur_row`) looks up `row[6]` (`item_id`) in a 90-entry `.rodata` table at `0x429E400C` (stride `20 B`: `{u32 id2, u32 item_id, u32 cat_1based, u32 badge_icon, u32 style}`).
- Unknown `item_id`s return `cat=7` -> `0x40523FA8` falls back to icon `0` (hourglass `⏳`) and string `0` in the top header.
- **Zero-`.text`-patch solution**: Stock row `76` (`item_id = 0x344E`, label `0x43D 'Disable'`) is a permanently hidden `g`-category (`cat=7 -> g Video`) placeholder already in `0x429E400C`. Relocating row `76` to `after_stock_row=84` (below `g12 Zebra pattern`), unhiding `0x344E` in `z52_menu_custom_entry`, and hiding its left badge widget `0x4B1D` (`fw_widget_show(fw_row_value(w, 0x344E, 0x4B1D), 0)`) preserves the native `g Video` title bar and keeps `0x18A` at exact stock 92 rows.

### 4.5 Dynamic Text Binding on Stock Widgets & Row Widgets
- Row child widget IDs (`0x403B1BA8..0x403BF680`): `0x4B19` (`FW_MENU_VALUE_WIDGET`) = right value / left filmstrip icon (`r[5]`), `0x4B1A` (`FW_MENU_CHEVRON_WIDGET`) = `>` chevron, `0x4B1D` (`FW_MENU_BADGE_WIDGET`) = `0x18A` left badge.
- The **row main label (`r[0]`) lives directly on `row_w`** (`fw_widget_find(item_id, window + 0x18)`): `[row_w + 0x08] = text_id`, `[row_w + 0x0C] = mode` (`2` = static localized string, `3` = dynamic slot `0..299`, set automatically by `r[4] | 0x200`).
- Because Nikon creates `row_w` **before** calling `page_entry`, `page_entry` must call `fw_text_bind(row_w, slot)` after `fw_text_store(...)` to trigger `0x40331034 -> 0x40329078` (glyph cache flush + `dirty=1` at `[row_w + 0x3C]`).
- For standalone static text widgets (like `0x113`'s subtitle `0x06A2`, whose `mode == 2`), `0x40331034` rejects direct `2 -> 3` transitions. Use Nikon's 3-step conversion sequence (from `fw_vft_refresh @ 0x40577E14`):
  1. `fw_widget_clear_text(w)` (`0x404030A4`)
  2. `fw_widget_init_dyn_text(w)` (`0x403FE724`)
  3. `fw_widget_set_text_mode(w, 3u, slot)` (`0x40402FC0`)
