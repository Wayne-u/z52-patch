# 原生菜单与动态文本

[索引](../README.md) · [N-RAW 尺寸](SENSOR_VIDEO.md)

## 先选菜单接入方式

普通选项通过 `MenuItemSpec` 注册，让同一菜单域的多个功能复用一个叶级子页。N-RAW 尺寸/帧率依赖原厂行、图标和 OK 状态转换，另有专用生成器。固件版本信息只借用现成控件，不新增可选行。`raw_precapture` 采用**零新增菜单**设计，直接联动原厂照片图像品质叶页 `0x02D`（`0x06000502`，在 C15/C30 下由原厂 Flag `0x1B` 锁定并保留原偏好显示）与 `d3`。

### 普通菜单从声明到回调

以[伪色菜单声明](../../features/display/false_color/feature.py)为例。下面是 `menu_items()` 返回列表中的一项。

```python
MenuItemSpec(
    id="false_color", title="False color",
    options=("OFF", "ARRI IRE", "SmallHD IRE"),
    short_options=("OFF", "ARRI", "SmHD"),
    get_fn="z52_false_color_menu_get",
    pick_fn="z52_false_color_menu_pick",
    after_stock_row=84, kind="choice",
    category="display", target="custom",
)
```

`target` 决定插入的菜单，`category` 表示所属功能类别。`options` 用于叶页，`short_options` 用于父页右侧。索引必须一一对应。`get_fn` 返回当前索引，`pick_fn` 接收新索引。需要按 SD 卡内容更新名称的模块还可提供 `on_open_fn`、`get_option_label_fn` 和 `get_short_label_fn`。

1. [menu_catalog.py](../../firmware/z52_c120/menu_catalog.py) 提供原厂页布局。构建时 [menu_gen.py](../../z52patch/menu_gen.py) 读取行和事件，分配文本槽，输出 `z52_menu_gen.h`。`apply_menu_hooks()` 将页面接到生成的表。
2. [z52_menu_kit.c](../../runtime/z52_menu_kit.c) 的父页入口绑定行和右值。打开选项时，`z52_menu_open_custom()` 记录当前项，叶页入口按菜单域选择相应的标题、选项和勾选位置。
3. `z52_menu_pick_custom()` 根据活动项调用选中回调。再次进入父页时，确认右值和重新打开后的勾选一致。若选择看似成功但重启丢失，再查[持久化字段](../ARCHITECTURE.md)。

### 修改后怎样检查

- 父页检查位置和滚动。自定义设定还要检查分类反查表 0x429E400C、章节头以及上下相邻的斑马纹选项。
- 叶页分别用实体 OK、右键、触摸确认，再用返回键取消。来回打开两个共用子页的选项，确认标题和回调都更新。
- 切换简体中文和英文查看短标签。ASCII 小写 q 显示成图标时检查字体槽，以及 `z52_menu_apply_font_slot` 覆盖的范围。
- 动态构建额外检查没有 WL.PATCH 或存在 WL.SKIP 时的原厂页面。相关宿主回归见 [test_multi_menu.py](../../tests/test_multi_menu.py)。

## 按页号定位

按下式直接定位 Handler 指针所在的字段。这里的基准地址已包含字段偏移。用原厂 MAIN 和 `Image` 核对，照片页应得到 `handler=0x0A028EAA98`、`desc=0x0A028D0780`。

```python
field = 0x0A028F9FE8 + pid * 0x60
handler = image.u64(field)
desc = image.u64(field + 0x28)
entry, refresh = image.u64(handler), image.u64(handler + 0x20)
```

描述符 +0x08 为元素数组指针（68 B/项），+0x10 为行表指针，+0x18 为每行的事件表指针数组，+0x20 低 16 位为行数。子页 ID 决定侧栏图标，须保持同域。

| 菜单域 | 左侧图标 | 父菜单 Page ID | 父菜单 Descriptor / Handler | 使用的叶级子页 ID | 子页 Descriptor / Handler / Stock Entry / Stock OK |
| --- | --- | --- | --- | --- | --- |
| **Photo** | 绿色相机 | `0x01A` (48 行) | `0x0A028D0780` / `0x0A028EAA98` | **`0x0BC`** | `0x0A028D3A20` / `0x0A028EC5F0` / `0x4060A56C` / `0x4060A580` |
| **Video** | 绿色摄像机 | `0x105` (46 行) | `0x0A028C35D0` / `0x0A028ECF78` | **`0x114`** | `0x0A028C3A80` / `0x0A028ED2C0` / `0x40577910` / `0x4057797C` |
| **Custom (`a–g`)** | 铅笔 | `0x18A` (92 行) | `0x0A028BAC50` / `0x0A028EE5A8` | **`0x23F`** | `0x0A028BE4E0` / `0x0A028EF430` / `0x4054172C` / `0x40522140` |
| **Setup (`照相机声音`)** | 橙色扳手 | `0x2D5` (6 行) | `0x0A028CEF20` / `0x0A028F1668` | **`0x2D7`** | `0x0A028CEFC0` / `0x0A028F16B8` / `0x405B3E68` / `0x405B3EEC` |

> 注：Setup 顶层菜单为 `0x297`（51 行，`0x0A028CDBC0` / `0x0A028F0E70`），其中 row `[30]` 为 `照相机声音` (`item=0x37ba`，跳转 `0x2D5`)，row `[48]` 为 `固件版本` (`item=0x37a5`，跳转 `0x2ED`)。Custom Settings 分类页 `a–g` 为 `0x185`（`0x0A028BAAC0` / `0x0A028EE3A0`），统一展开列表页为 `0x18A`（`entry=0x40523D70`, `refresh=0x40524688`）。

## 行与事件

每行 11 个 uint32，row[5] 为右值或图标。用 item_id 定位行，避免依赖可变行号。

- 事件为四个 uint64，依次为事件码、处理函数、守卫函数、目标页。0x3F7 终止。自定义设定上下键要保留章节同步回调。
- 叶页统一克隆 0x114 的 14 项事件表和视口（76, 58, 708, 480）。0x0BC 原视口为空且缺少实体 OK。验证右键 0x2B2、OK 0x2B7、触摸 0x2DA 都能选中并返回 0x6E3。
- 照相机声音保留原厂隐藏行，克隆 0x39CD 追加快门音，静音时灰显。伪色重定位隐藏行 0x344E 至斑马纹下方，检查章节头和左侧徽章 0x4B1D。

### 行标志与事件地址

- `row[0]`：左列标题文本 ID（若 `row[4] & 0x200` 置位，则按 **动态文本槽号** `0..299` 读取；否则按 29 语言静态字符串 ID `0..3014` 读取）
- `row[4]`：标志位（常见：`0x10104d` 普通带右值行、`0x101840/0x101849` Custom Settings 带 `a–g` 编号栏行；`bit 9 = 0x200` 启用动态文本槽）
- `row[6]`：**行标识 `item_id`**（如 `0x3011`、自定义 `0x2F95+`；所有 `fw_row_index` / `fw_widget_find` / `fw_row_value` 均按此 ID 定位）
- `row[7]`：行样式/徽章（Photo/Video/Setup = `0x00040004`，Custom Settings `0x18A` = `0x00130013`）

- `0x2AF` / `0x2B0`：上/下方向键（注意：Custom Settings `0x18A` 使用专用 `0x40539248` / `0x40539254` 以同步 `a–g` 章节头！）
- 域专用刷新事件回调（跨菜单绝不可混用）：
  - Photo `0x01A`：`0x405F69DC`
  - Video `0x105`：`0x4057D8FC`
  - Setup `0x297` / `0x2D5`：`0x405B2B2C`
  - Custom `0x18A`：`0x40539248` / `0x40539254` / `0x40539260`

### 声音和自定义设定

- 照相机声音 0x2D5 的描述符为 0x0A028CEF20，entry 为 0x405B3B30，refresh 为 0x405B3BB4。
  - 原厂 6 行：`[0] 0x386e` (快门音开关), `[1] 0x39c7` (音量), **`[2] 0x39cd` (快门音类型 → 跳转 `0x2D7`)**, `[3] 0x37f3` (蜂鸣音开关), `[4] 0x37bb` (音量), `[5] 0x37bc` (音调)。
  - **为什么 Z5 II 原厂不显示**：`0x405B3B30` (`entry`) 依次对 `0x386e`、`0x39c7`、`0x39cd` 调用 `fw_hide_row(win, idx, 1)` 隐藏。
  - **复用方式**（见 `firmware/z52_c120/menu_catalog.py`）：保持原厂 6 行不变（`0x386e`/`0x39c7`/`0x39cd` 仍由原厂隐藏），克隆 `0x39cd` 行模板（强制 `r[10] = 0x2` 以对齐蜂鸣音行高/样式）追加为第 7 行（`unhide_custom_on_entry = True`），将自定义 `Shutter sound` 绑定到动态文本槽，并接管其同域叶级子页 **`0x2D7`**（位于 Setup 域，左侧保持橙色扳手图标）。


- 自定义设定 0x18A 的原厂行表为 0x4392F040，事件表为 0x43930010。入口按 item_id 查行，重定位后仍需验证分类反查。原厂 g 区相邻行如下。
  - `[83]` `0x3227` `View assist` (`色彩显示辅助`)
  - `[84]` `0x32B8` `Zebra pattern` (`条纹图案`) ← **`False color` 插入此行正下方**
  - `[85]` `0x32C4` `Limit zebra pattern tone range`
  - `[87]` `0x34B2` `Brightness information display` (`亮度信息显示`)


## 文本与版本页

`fw_text_store` 单槽最多 50 B。子页标题用样式 3，选项用 4，右值用 0x46 并缩短文字，避免遮挡箭头。

| 槽 | 用途 |
| --- | --- |
| 268–269 | 版本页徽章和状态 |
| 270 | 子页标题 |
| 271–279 | 最多九个选项，N-RAW 页面临时复用 271–273 |
| 280–299 | TextSlotAllocator 分配的标签与右值 |

样式表从 0x0A03423738 开始，共 300 槽，每槽 24 B，样式索引在 +16。保留原厂槽 0–24。右值样式参考 0x405B3C90 和 0x40577E50。控件缓存刷新见下方绑定排障。

动态补丁在原厂周期回调内执行 `wl_patch_init`，这里只安装菜单表和入口。文字由 `z52_menu_parent_entry` 在调用原厂入口前准备，刷新时由 `bind_target_rows` 更新。复核 C1.20 的 `0x403FF600` 可见，`0x403FF648..660` 直接取槽的 +8 指针、复制文字并写结束符，随后更新长度、样式和字体缓存。避免在启动或恢复取景时从周期回调并发写这些 UI 数据。此处只涉及菜单文字，释放模式栏和画质属性 `0x2403` 仍走各自的显示路径。

版本页 0x2ED 的入口指针 0x0A028F1F50 原指向 0x405B07A8。`runtime/z52_fwver.c` 先调用原入口，升级确认页直接返回。第 4 行显示 WL 或 CF。动态模式显示 ABI、补丁状态及加载成功后的 tick/hook 数，完整 loader_id 查配套 manifest。

### 版本页控件

- **升级确认页保护**：先调用原厂 `fw_fwver_entry(window)`，随后调用 **`fw_fwver_is_update(0x111u)`（`0x403F8D2C`）**；若返回非零（SD 卡官方固件升级确认屏）直接退出，保留原厂升级界面。
- **底部第 4 行原生空闲控件**（完全不碰左上 `[C]` `0x1037/0x1038` 或右上镜头 `[LF]` `0x1039/0x103A`）：
  - **徽章 `0x0CFE`**（`(143,254)-(183,290)`，style `0x0208`，黑字 `0x00` 白底 `0x3A`，动态槽 **`268`**）：常驻加载器模式显示 `"WL"`，静态固件显示 `"CF"`；
  - **状态行 `0x105C`**（`(236,262)-(652,290)`，宽 416 px，style `0x0228`，白字 `0x3A` 黑底 `0x00`，动态槽 **`269`**）：按 `z52_loader_state()->abi_version` 动态渲染，当前 Loader v2 显示 `"Loader v2 + Patch OK (<ticks>T/<hooks>H)"`、`"(WL.SKIP)"`、`"(ERR: BAD ID/CRC/ABI/HDR/INIT)"`、`"(No Patch)"` 或静态标签 `"Z52 CFW Static"`。

## N-RAW 菜单

保留 0x111 的原厂文件类型。0x113 原厂共 127 行，下表从 0 起算。FX 各组三行依次对应 30p、25p、24p。

| 行 | 原厂 item_id | 补丁用途 |
| --- | --- | --- |
| 70–72 | 0x2FEE–0x2FF0 | 6K 3:2 |
| 75–77 | 0x305E–0x3060 | 6K 16:9 |
| 82–84 | 0x2FF5–0x2FF7 | 4K 3:2 |
| 87–89 | 0x3063–0x3065 | 4K 16:9 |
| 95–101 | 0x3066–0x306C | DX |

### 原厂页面与属性映射

- **`0x111` (`Video file type`)**：`p=0x0A028C3990`, `entry=0x405779B8`, `refresh=0x40577DDC`, `OK=0x40578308`, `cnt=10`
  - Row `[0]` `item=0x2fe0`：`N-RAW 12-bit (NEV)` → `vft = 6`（原厂可见，右键进 `0x112` 色调模式 `SDR/N-Log`）
  - Row `[1]` `item=0x2fe1`：原厂预留槽（原 ProRes RAW，Z5 II 上 `0x405779B8` 末尾调用 `fw_hide_row(win, idx, 1)` 将其隐藏）。`0x40577DDC` (`refresh`) 已内置其右列色调模式绑定（`0x04000F4D` / `SDR` / `N-Log`），右键同样支持进入 `0x112`。
  - `item_id -> vft` 映射表：`0x429F7588`（10 项 `{item_id, vft}`）；`vft -> item_id` 映射表：`0x429F8E50`（6 项）。
- **`0x113` (`Frame size/frame rate`)**：`p=0x0A028C3A30`, `entry=0x40576ECC`, `refresh=0x40577874`, `OK=0x4057B400`, `cnt=127`

0x2FE1 是旧版尝试借用的隐藏行。当前画幅选择在 0x113 中处理，不应按旧方案在 0x111 重命名隐藏项。0x113 的顶部副标题控件 0x06A2 由 0x40576F24 查找。

0x429F6750 表每行 24 B，小端六个 uint32，依次为 item_id、vft、fps_code、res_code、extra、icon。原厂第 75 行的 icon 为 6189，第 87 行为 6198。`fw_fsfr_ok` 按原厂行写入尺寸属性 0x05000F4E 和帧率属性 0x05000F50。补丁生成的文字和图标另查 `z52_nraw_vft_fsfr_gen.h`。

## 视口、字库与绑定排障

### 叶级子页视口几何（`PageDesc +0x20 .. +0x30`）
- 页头 +0x00 使用 FW_SUB_HDR_CLEAN_LIST（0x80001008），0x80000000 位标记侧栏背景。
- 页描述符的 `+0x20..+0x37` 存放可滚动选项列表的 `(u16 count, rect1{x,y,w,h}, rect2{x,y,w,h})`：
  - 标准干净的 `0x114` 列表视口：`+0x20 = 0x02C4003A004C0000 | count`、`+0x28 = 0x02C4003A004C01E0`、`+0x30 = 0x00000000000001E0`（`x=76, y=58, w=708, h=480`）。
  - 原厂 `0x0BC`（照片域）两个矩形全为 `0x0`——若不向 `+0x20..+0x30` 写入 `FW_SUB_GEOM_CLEAN_*`，主体会渲染为空白黑屏。
  - 原厂 `0x23F`（自定义设定域）为 `x=0, y=0x74`，原厂 `0x2D7`（设定域）为 `y=0x74`（预留副标题空隙）；统一覆写为 `FW_SUB_GEOM_CLEAN_*` 后，4 个菜单域的子页几何完全一致。

### 共享叶级子页事件表（`0x2B7` 实体 OK 键）
- 原厂 `0x0BC`（照片域）遗漏了事件码 `0x2B7`（机身实体 OK 键按下），并夹带页面专用回调（`0x18C`、`0x113`、`0x2DC`）。
- 4 个菜单域的叶级子页（`0x0BC`、`0x114`、`0x23F`、`0x2D7`）均可安全复用同一套从 `0x114` 克隆的标准 14 项 OK 事件转移表（`z52_menu_ok_trans`，完整包含 `0x2B2` 右键、`0x2B7` 实体 OK 键、`0x2DA` 触摸确认 → `z52_menu_pick_custom` → `0x6E3` 返回父页）。

### 中日文界面下的 ASCII 标签字库（`FW_LANG_EN = 1`）
- 在 29 语言表中：`lang=0` 为日文、`lang=1` 为英文、`lang=8` 为简体中文。
- 调用 `fw_font_face(ZH, 1268)` 返回的字库会将 ASCII 小写字母 `'q'` 映射为尼康私有带框方块图标字形（`[■]`）。
- 在 `z52_menu_apply_font_slot` 中始终固定传入 `FW_LANG_EN`（`1u`）查询字体，即可在简中/日文/英文界面下均渲染出干净统一的原生拉丁字形。

### 自定义设定（`0x18A`）分类表与左侧徽章控件（`0x4B1D`）
- `0x405240AC`（`get_category_for_cur_row`）用 `row[6]`（`item_id`）在 `.rodata` 的 90 项分类表 `0x429E400C`（步长 `20 B`：`{u32 id2, u32 item_id, u32 cat_1based, u32 badge_icon, u32 style}`）中反查章节归属。
- 未知 `item_id` 会触发 `0x40523FA8` 回退到图标 `0`（沙漏 `⏳`）与字符串 `0`，导致顶部标题栏错乱。
- **零 `.text` 补丁方案**：原厂第 `76` 行（`item_id = 0x344E`，原标签 `0x43D 'Disable'`）是 `0x429E400C` 中已注册为 `g` 类（`cat=7 -> g 视频`）但永久隐藏的占位行；将其重定位到 `after_stock_row=84`（`g12 条纹图案` 正下方），在 `z52_menu_custom_entry` 中取消隐藏 `0x344E`，并隐藏其左侧编号徽章控件 `0x4B1D`（`fw_widget_show(fw_row_value(w, 0x344E, 0x4B1D), 0)`），既保持原生 `g 视频` 顶栏又维持 `0x18A` 精确 92 行。

### 原厂独立控件与列表行控件的动态文本绑定
- 行内子控件 ID（`0x403B1BA8..0x403BF680`）：`0x4B19`（`FW_MENU_VALUE_WIDGET`）= 右列值 / 左侧分辨率帧频图标（`r[5]`）、`0x4B1A`（`FW_MENU_CHEVRON_WIDGET`）= 右侧 `>` 箭头、`0x4B1D`（`FW_MENU_BADGE_WIDGET`）= `0x18A` 左侧编号徽章。
- **行主标题（`r[0]`）直接挂在 `row_w` 自身**（`fw_widget_find(item_id, window + 0x18)`）：`[row_w + 0x08] = text_id`，`[row_w + 0x0C] = mode`（`2` = 静态多语言字符串、`3` = 动态文本槽 `0..299`，由 `r[4] | 0x200` 自动置位）。
- 由于尼康在调用 `page_entry` **之前**就已创建 `row_w`，`page_entry` 在 `fw_text_store(...)` 之后必须补调 `fw_text_bind(row_w, slot)` 以触发 `0x40331034 -> 0x40329078`（清空字形缓存并将 `[row_w + 0x3C]` 置 `dirty=1`）。
- 对于独立静态文本控件（如 `0x113` 顶部副标题 `0x06A2`，其初始 `mode == 2`），`0x40331034` 会直接拒绝 `2 -> 3` 状态转换，必须使用尼康原厂三步转换序列（取自 `fw_vft_refresh @ 0x40577E14`）：
  1. `fw_widget_clear_text(w)`（`0x404030A4`）
  2. `fw_widget_init_dyn_text(w)`（`0x403FE724`）
  3. `fw_widget_set_text_mode(w, 3u, slot)`（`0x40402FC0`）

## UI 函数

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

## LiveView HUD 与原生菜单解锁/隐藏开发指南（可复用接口）

本节沉淀 Z5 II C1.20 取景画面 HUD 与原生菜单限制/行裁剪的可复用三层接口，供后续功能（如自定义连拍、视频/照片模式扩展、自定义 HUD 标识）直接复用，避免重复逆向。

### 1. LiveView HUD 属性驱动架构（勿混淆 PTP/HDMI 通道）

- **主取景 HUD 通道（已 QEMU 实证）**：
  - 取景右上角画质图标（`NORM` / `RAW` / `RAW+N` 等）与 `[L]` 尺寸图标由 **UI 显示属性 `0x2403`**（RAM `0x0A03EB4F60`，缓存 `0x0A029806B0`）驱动，而非 `0x4083F18C`（后者为 PTP/HDMI 辅助通道，在 LiveView 屏显下不触发）。
  - `0x406B1054` 监听有效拍摄属性 `0x2019` / `0x201A`，把组合映射为 `0x2403`（`0=RAW+F`, `1=RAW+N`, `2=RAW+B`, `3=RAW`, `4=TIFF`, `5=FINE`, `6=NORM`, `7=BASIC`）。
  - LiveView 渲染器在 `0x404DA05C`（JPEG `[L]` 尺寸）、`0x404DA168`（RAW 尺寸）与 `0x404E9530`（右上角文字/图标表 `0x429DCD30/D50`）读取 `prop[0x2403]`，同时通过原厂属性总线监听 `0x2403` 变更并立即重绘 HUD。
- **推荐 HUD 修改流程（零管线污染）**：
  1. **绝不直接篡改拍摄有效属性 `0x201A`**（会牵连 `A+0x3B8` / `M+0x294` 与后端流水线）。
  2. 在 `tick_fn` 中调用 Layer 2 通用接口 `z52_hud_sync_prop_u32(FW_PROP_ID_LV_HUD_QUAL, desired)`（内部先读 `fw_prop_get_u32` 比对，仅在值变化时调用 `fw_prop_set` `0x403F8D48` 触发原厂 HUD 重绘）；退出条件或门控关闭时通过 `z52_hud_map_eff_qual_prop(prop[0x201A], prop[0x2019])` 恢复原厂有效画质值（切勿只凭 `prop[0x2100] == 1` 写回 `NORM`，因 `CL/CH/CH+` 下 `0x2100` 同样为 `1`）。
  3. 配合共享逻辑槽 **Slot 41 (`lv_hud_qual`)** 在 `0x404DA05C / 0x404DA168 / 0x404E9530` 的 `after` 回调兜底，消除 tick 间隔内的瞬时闪烁。

### 2. 原生菜单解锁、行隐藏/灰显与父页描述同步

| 层次 | 文件 | 职责与核心接口 |
| --- | --- | --- |
| **第一层（目标常量）** | `firmware/z52_c120/z52_hud_addrs.h`、`symbols.py`、`loader_slots.py` | 存放 `0x2403` 枚举、Flag 谓词表指针（`FW_UI_FLAG_1B_PREDS_VA=0x42CC53F4`、`FW_UI_FLAG_20E_PREDS_VA=0x42CC6528`）、`0x02D` 13 项 ID、`i` 菜单索引及常驻纯透传槽 `37..42` |
| **第二层（可复用驱动）** | `runtime/z52_hud.{h,c}`（仅随 `WL.PATCH` 链接，绝不入 Loader） | 提供纯只读通用 API：`z52_ui_flag_pred_matches()` / `z52_ui_flag_pred_skip()`（精准跳过单个 Flag 中的单个谓词，不影响其他 Flag）、`z52_ui_set_menu_item_hidden()` / `z52_ui_hide_qual_menu_mask()`（复用原厂 `fw_row_index` + `fw_hide_row` 移除/恢复行）、`z52_ui_set_menu_item_disabled()` / `z52_ui_apply_qual_menu_mask()`（可选灰显）、`z52_ui_imenu_apply_qual_mask()`（LCD/EVF i 菜单过滤）、`z52_ui_map_normal_qual_pref_idx()`（同步 `0x01A` 父页右值与 `0x02D` 光标）、`z52_hud_sync_prop_u32()`（通用 HUD 属性同步） |
| **第三层（功能策略）** | `features/<domain>/<name>/` | 仅决定何时激活（如 `z52_still_is_hsfc_c15_c30_eligible()`）及传入的 13 位掩码（如 `Z52_QUAL_MASK_HSFC_NORMAL`） |

### 3. 新增 HUD/UI 功能的标准开发步骤

1. **查属性表**：用 `0x43EA1D00 / 0x43E85920` 确认目标显示属性（`0x24xx` UI 层 vs `0x20xx` 拍摄层 vs `0x0600xxxx` 用户偏好层）的 RAM VA，优先操作纯 UI 显示属性 `0x24xx`。
2. **精准解锁 Flag**：若菜单被 `0x403A8D28` 锁定，检查 `0x42CC68B0[flag_id]` 的谓词列表指针 `x25` 与触发谓词索引 `w22`，直接订阅已有 **Slot 37 (`flag_pred_eval`)** 跳过指定 `(x25, w22)`，避免误伤共用该谓词的其他菜单。
3. **移除/灰显选项并同步父页**：在子页 `entry` 的隐藏点调用 `z52_ui_set_menu_item_hidden()`（退出模式时传全 1 掩码恢复），并同步父页右值/光标索引函数，确保切回上一级菜单时描述、光标与取景 HUD 三处完全一致。
4. **验证清单**：宿主纯只读 ELF 检查（`data=0 B, bss=0 B`）→ C 宿主桩测试正反例与回退 → 无头 QEMU 逐屏截屏确认父页、子页、LiveView HUD 与退出恢复。

---

## 原生 PNG 图标资源表与视频格式图标复用（C1.20 实证）

Z5 II C1.20 全机菜单与 LiveView HUD 图标均为标准 PNG（多为 8-bit 灰度 `ct=0`，HUD 图标另配描边版），通过只读描述符表 + RAM 指针统一查找：

- **PNG 描述符表**：`0x4316BEB8`（共 `6640` 项，每项 `24 B`：`+0x00 u16 flags`、`+0x04 u32 byte_size`、`+0x10 u64 png_ptr`）
- **RAM 指针与查找函数**：
  - `0x0A03058E38`：指向 `0x4316BEB8`（由 `0x403FB054 -> 0x40339064` 注册）
  - `0x0A03058E40`：指向 `icon_id -> index` 映射表（由 `0x4033907C` 注册）
  - `0x40339094`：`fw_png_asset_get(int *idx_ptr, asset_out_t *out)`
  - `0x403390FC`：`fw_png_asset_get_mapped(uint32_t icon_id, uint32_t *sz_out, uint64_t *ptr_out)`
- **视频格式 HUD 属性 `0x243E`**：计算函数 `0x406B2F68`（`.data` 中 5 个指针 `0x0A0296C6A8..0x0A0296C848`，缓存 RAM `0x0A02980778`）。原厂 `size=6` 分支 `0x406C4A84` 恒返回 `-1`，导致选 6K 后 HUD 停留在旧值；写入 `96..101` / `106..111` 即可直接驱动原生 `6.0K` / `4.0K` HUD 图标。

| 图标内容 | 菜单 72×36 ID | 描述符 VA | PNG 数据 VA | 字节数 | HUD `0x243E` 值 |
| --- | --- | --- | --- | --- | --- |
| `6.0K P★ 30` | `6188` | `0x431902D8` | `0x430C8160` | 820 | `96` (`0x60`) |
| `6.0K P  30` | `6189` | `0x431902F0` | `0x430C8494` | 744 | `97` (`0x61`) |
| `6.0K P★ 25` | `6190` | `0x43190308` | `0x430C877C` | 771 | `98` (`0x62`) |
| `6.0K P  25` | `6191` | `0x43190320` | `0x430C8A7F` | 705 | `99` (`0x63`) |
| `6.0K P★ 24` | `6192` | `0x43190338` | `0x430C8D40` | 744 | `100` (`0x64`) |
| `6.0K P  24` | `6193` | `0x43190350` | `0x430C9028` | 678 | `101` (`0x65`) |
| `4.0K P★ 30` | `6198` | `0x431903C8` | `0x430C9D3B` | 725 | `106` (`0x6A`) |
| `4.0K P  30` | `6199` | `0x431903E0` | `0x430CA010` | 658 | `107` (`0x6B`) |
| `4.0K P★ 25` | `6200` | `0x431903F8` | `0x430CA2A2` | 687 | `108` (`0x6C`) |
| `4.0K P  25` | `6201` | `0x43190410` | `0x430CA551` | 623 | `109` (`0x6D`) |
| `4.0K P★ 24` | `6202` | `0x43190428` | `0x430CA7C0` | 653 | `110` (`0x6E`) |
| `4.0K P  24` | `6203` | `0x43190440` | `0x430CAA4D` | 588 | `111` (`0x6F`) |

### LiveView HUD `N·LOG` 与 `(ASSIST)` 图标及显隐控制（C1.20 实证）

LiveView HUD 的白色图标与 2px 黑色外描边分别由一对 `ct=0`（`flags = 0x0100`）灰度 PNG 组成（实心 `64×32` + 描边 `68×36`，描边层与实心层零重叠），全部经 `0x40339094`（`fw_png_asset_get`）的两处 LiveView 调用点 `0x4033626C` / `0x40336404` 加载：

| 图标内容 | 类型 | Icon ID | 尺寸 | `flags` | 描述符 VA | PNG 数据 VA | 字节数 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `N·LOG` | 实心白字 | `2681` (`0x0A79`) | `64×32` | `0x0100` | `0x4317BA10` | `0x42E45188` | 581 |
| `N·LOG` | 黑描边 | `2682` (`0x0A7A`) | `68×36` | `0x0100` | `0x4317BA28` | `0x42E453CD` | 809 |
| `(ASSIST)` | 实心白字 | `2724` (`0x0AA4`) | `64×32` | `0x0100` | `0x4317BE18` | `0x42E4A8A5` | 853 |
| `(ASSIST)` | 黑描边 | `2725` (`0x0AA5`) | `68×36` | `0x0100` | `0x4317BE30` | `0x42E4ABFA` | 1034 |
| `(ASSIST)` | i 菜单 | `5955` (`0x1743`) | `72×36` | `0x0100` | `0x4318DF80` | — | 950 |

- **HUD 图标槽与显隐机制**：
  - `N·LOG` 位于 HUD 槽 `0x23`（`0x4042A458 -> 0x4042EF14(0x23, 3, 2, 2681, 2682)`）。
  - `(ASSIST)` 位于 HUD 槽 `0x45`（`0x4042D658 -> 0x4042EF14(0x45, 1, 0, 2724, 2725)`），其显隐由 `0x0A03435E28`（状态槽 `0x15`）经 `fw_hud_set_slot_vis`（`0x4041B1DC`）与 `fw_hud_get_slot_vis`（`0x404197F4`）同步至 LCD（`0x40433C2C`）、EVF（`0x404347D8`）及 `0x404485A4/620/6E8`。
- **Loader v2 规范槽（47/64 逻辑槽，91 物理挂点）**：
  - **Slot 43 (`png_asset_get`)**：共享 `0x4033626C` / `0x40336404`，按需将 `2681`/`2682` 替换为 `.rodata` 的 `S·LOG3` / `LOG3G10`，将 `2724`/`2725` 按优先级替换为 `(FC)` / `(LUT)`（并回写 `*idx_ptr = -1` 绕过 `0x402fa424` 解码缓存）。
  - **Slot 44 (`hud_assist_vis_set`)** & **Slot 63 (`hud_assist_slot45_commit` @ `0x40448F10`)**：按 **`伪色 (FC)` > `Video Log LUT (LUT)` > `原厂 g11 (ASSIST)`** 优先级控制槽 `0x45` 显隐与脏标志；两者均关闭时完全透传原厂 `g11` 行为。

> 全部 `6,640` 张原生 PNG 图标已导出至本地 `build/extracted_icons/all/`（附完整地址/尺寸索引 `build/extracted_icons/catalog.json`，自定义生成的 `S·LOG3` / `LOG3G10` / `(LUT)` 预览位于 `build/extracted_icons/custom/`），Layer 1 常量已同步写入 [z52_hud_addrs.h](../../firmware/z52_c120/z52_hud_addrs.h)。
