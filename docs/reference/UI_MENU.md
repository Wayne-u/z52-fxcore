# 原生菜单与动态文本

## 先选菜单接入方式

普通选项通过 `PageSpec` + 声明式控件（`ChoiceWidget`、`ToggleWidget`、`PanelWidget`、`ListWidget`、`AssetManagerWidget`）注册，让同一菜单域的多个功能复用一个叶级子页。N-RAW 尺寸/帧率依赖原厂行、图标和 OK 状态转换，另有专用生成器。固件版本信息只借用现成控件，不新增可选行。`raw_precapture` 采用**零新增菜单**设计，直接联动原厂照片图像品质叶页 `0x02D`（`0x06000502`，在 C15/C30 下由原厂 Flag `0x1B` 锁定并保留原偏好显示）与 `d3`。

### 普通菜单从声明到回调

参考 [false_color/feature.py](../../features/display/false_color/feature.py) 的 `PageSpec`：`target` 决定菜单域，`category` 表示类别，`Text(zh, en)` 声明双语标题与 `options` / `short_options`（构建期校验 `<= 24` UTF-16 码元与 C1.20 `face[2]` 字库覆盖），`get_fn` / `pick_fn` 读写选项；动态列表另配 `on_open_fn`、`get_option_label_fn`、`get_short_label_fn`，多行面板与资产管理由 [z52_widgets.c](../../runtime/ui/z52_widgets.c) + [z52_view_stack.c](../../runtime/ui/z52_view_stack.c) 统一驱动。

1. [menu_gen.py](../../z52patch/menu_gen.py) 基于 [menu_catalog.py](../../firmware/z52_c120/menu_catalog.py) 生成 `z52_menu_gen.h`，`apply_menu_hooks()` 接入生成表。
2. [z52_menu_kit.c](../../runtime/ui/z52_menu_kit.c) 在父页绑定行与右值，`z52_menu_open_custom()` / `z52_menu_pick_custom()` 共用叶页并分发回调。
3. 验证：自定义设定另查 `0x429E400C` 分类与章节头；叶页测实体 OK/右键/触摸/返回；切换中英文查短标签与 `q` 字形；动态模式测无补丁/`WL.SKIP`（回归见 [test_multi_menu.py](../../tests/test_multi_menu.py)）。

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
- 照相机声音保留原厂隐藏行，克隆 0x39CD 追加快门音，静音时灰显。自定义设定域可重定位隐藏行 0x344E（见下文），检查章节头和左侧徽章 0x4B1D。

### 行标志与事件地址

- `row[0]`：标题 ID（`row[4] & 0x200` 置位为动态槽 `0..299`，否则静态表 `0..3014`）；`row[4]`：标志（`0x10104d` 普通行、`0x101840/49` 自定义行）；`row[6]`：`item_id`；`row[7]`：样式/徽章（Photo/Video/Setup `0x00040004`，Custom `0x00130013`）。
- 方向键 `0x2AF/0x2B0`；域专用刷新回调（不可混用）：Photo `0x405F69DC`、Video `0x4057D8FC`、Setup `0x405B2B2C`、Custom `0x40539248/54/60`。

### 声音和自定义设定

- **照相机声音 `0x2D5`**（`desc=0x0A028CEF20`, `entry=0x405B3B30`, `refresh=0x405B3BB4`）：原厂 `[0] 0x386e`、`[1] 0x39c7`、`[2] 0x39cd`（→`0x2D7`）被 `entry` 隐藏，保留 `[3..5]` 蜂鸣音。克隆 `0x39cd`（设 `r[10]=2`）作第 7 行挂 `Shutter sound` 并接管 `0x2D7`。
- **自定义设定 `0x18A`**（行表 `0x4392F040`、事件表 `0x43930010`）：g 区 `[83] 0x3227 View assist`、`[84] 0x32B8 Zebra`、`[85] 0x32C4 Limit zebra`、`[87] 0x34B2 Brightness info`。


## 文本与版本页

`fw_text_store` 单槽最多 50 B。子页标题用样式 3，选项用 4，右值用 0x46 并缩短文字，避免遮挡箭头。

| 槽 | 用途 |
| --- | --- |
| 105 | 资产管理短列表的目录或当前文件名，独立于光标 |
| 106–169 | `TextSlotAllocator` 分配的滚动列表共享文字区，最多 64 行 |
| 170 | 子页标题 |
| 171–179 | 最多九个选项，N-RAW 页面临时复用 171–173 |
| 180–267 | TextSlotAllocator 分配的标签与右值（88 槽，最多 44 个菜单项） |
| 268–269 | 版本页徽章和状态 |

样式表从 0x0A03423738 开始，共 300 槽，每槽 24 B，样式索引在 +16。保留原厂槽 0–24。右值样式参考 0x405B3C90 和 0x40577E50。控件缓存刷新见下方绑定排障。

动态补丁在原厂周期回调内执行 `wl_patch_init`，这里只安装菜单表和入口。文字由 `z52_menu_parent_entry` 在调用原厂入口前准备，刷新时由 `bind_target_rows` 更新。复核 C1.20 的 `0x403FF600` 可见，`0x403FF648..660` 直接取槽的 +8 指针、复制文字并写结束符，随后更新长度、样式和字体缓存。避免在启动或恢复取景时从周期回调并发写这些 UI 数据。此处只涉及菜单文字，释放模式栏和画质属性 `0x2403` 仍走各自的显示路径。

版本页 0x2ED 的入口指针 0x0A028F1F50 原指向 0x405B07A8。[runtime/core/z52_fwver.c](../../runtime/core/z52_fwver.c) 先调用原入口，升级确认页直接返回。第 4 行显示 WL 或 CF。动态模式显示 ABI v3、构建档案（`debug` 标 `[DBG]`）、补丁状态及加载成功后的 tick/单入口 hook 数，完整 `loader_id` 查配套 manifest。

### 版本页控件

- 先调原厂 `fw_fwver_entry(window)`，再查 `fw_fwver_is_update(0x111u)`（`0x403F8D2C`），非零（升级确认页）直接返回。
- 复用底部第 4 行空闲控件：**徽章 `0x0CFE`**（`(143,254)-(183,290)`, style `0x0208`, 槽 `268`：`"WL"` / `"CF"`）；**状态行 `0x105C`**（`(236,262)-(652,290)`, style `0x0228`, 槽 `269`：`"Loader v3 + Patch OK (<T>T/<H>H)"` / `"Loader v3 [DBG] OK (<T>T/<H>H)"` / `"(WL.SKIP)"` / `"(ERR: ...)"` / `"(No Patch)"` / `"Z52 CFW Static"`）。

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

画幅选择在 0x113 中处理，不在 0x111 借用或重命名隐藏行 0x2FE1。0x113 的顶部副标题控件 0x06A2 由 0x40576F24 查找。

0x429F6750 表每行 24 B，小端六个 uint32，依次为 item_id、vft、fps_code、res_code、extra、icon。原厂第 75 行的 icon 为 6189，第 87 行为 6198。`fw_fsfr_ok` 按原厂行写入尺寸属性 0x05000F4E 和帧率属性 0x05000F50。补丁生成的文字和图标另查 `z52_nraw_vft_fsfr_gen.h`。

## 视口、字库与绑定排障

### 文件浏览与槽位选择

[z52_ui_kit.c](../../runtime/ui/z52_ui_kit.c) 在 16 KiB UI 共享区（`0x0A1659C000..0x0A1659FFFF`）维护可见行到物理槽号的映射。选择页用原厂标记指示当前槽，保留 OFF、内置项和已装入槽。管理页只在有已导入项时显示删除。文件、曲线和目标槽用同域叶页，左键 `0x2B1` 在内部退一层，管理首页沿用原厂返回。覆盖和删除需再次确认。

管理器先创建 64 个行控件，再按当前列表设置 `PageDesc+0x20` 低 16 位和行可见性。进入下一级的行使用 `0x4B1A` 原厂箭头。文件名按拉丁字形估算宽度，超过预算时中间省略，保存名称受文件头限制最多 23 字节。切换视图需清除旧高亮、重设光标、设置新高亮，再按 `0x403BB334..34C` 的顺序重排和更新滚动条。原厂物理 OK `0x2B7`、右键和触摸选择保留。

### 视口几何、事件表与字库

- **叶页视口（`PageDesc +0x20..+0x37`）**：页头 `+0x00` 设为 `FW_SUB_HDR_CLEAN_LIST (0x80001008)`；统一写入 `0x114` 的干净视口（`+0x20 = 0x02C4003A004C0000 | count`, `+0x28 = 0x02C4003A004C01E0`, `+0x30 = 0x1E0`，即 `76,58,708,480`），避免 `0x0BC` 黑屏及 `0x23F`/`0x2D7` 顶部空隙。
- **共享事件表（`z52_menu_ok_trans`）**：4 域叶页统一克隆 `0x114` 的 14 项 OK 转移表（补齐 `0x0BC` 缺失的实体 OK `0x2B7`，含 `0x2B2` 右键、`0x2DA` 触摸 → `0x6E3`）。

### 中日文界面下的双语 UTF-8（`mode=4`）与按脚本字库绑定
29 语言表中 `0=日/1=英/8=简中`。`fw_font_face(ZH, 1268)`（`face[2]`）仅覆盖 937 字符且缺小写 `'q'` 等 18 个 ASCII 字符；[z52_menu_kit.c](../../runtime/ui/z52_menu_kit.c) 通过 `fw_text_store_utf8`（`mode=4`）存储文本，并按串内容选择字体：纯 ASCII 绑定 `FW_LANG_EN (1u)`，含非 ASCII 绑定 `FW_LANG_ZH (8u)`。`font_recs` 位于 16 KiB UI 共享区且经 `_Static_assert` 锁定与 `FW_FONT_CACHE_VA` 同余 `mod 16 == 8`。

### 自定义设定 `0x18A` 分类表与文本绑定
- `0x405240AC` 按 `item_id` 查 `0x429E400C`（90 项×20 B），未知 ID 会回退到 `0` 图标错乱。需要新增时可重定位已注册 `g` 类的隐藏占位行 `0x344E`（原 row 76）并隐藏左侧徽章 `0x4B1D`。
- 行内子控件：`0x4B19`（右值/图标）、`0x4B1A`（`>` 箭头）、`0x4B1D`（编号徽章）。行主标题直接挂在 `row_w`（`+0x08=text_id`, `+0x0C=mode`: `2` 静态 / `3` 动态），`page_entry` 在 `fw_text_store` 后须调 `fw_text_bind(row_w, slot)` 置脏。
- 独立控件（如 `0x113` 副标题 `0x06A2`，初始 `mode==2`）必须按 `fw_widget_clear_text (0x404030A4)` → `fw_widget_init_dyn_text (0x403FE724)` → `fw_widget_set_text_mode (0x40402FC0, 3u, slot)` 三步切换。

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

- **主取景 HUD 通道**：画质与 `[L]` 图标由 UI 属性 **`0x2403`**（RAM `0x0A03EB4F60`, 缓存 `0x0A029806B0`）驱动，`0x4083F18C` 仅用于 PTP/HDMI。`0x406B1054` 由有效拍摄属性 `0x2019`/`0x201A` 映射 `0x2403`（`0=RAW+F..7=BASIC`），渲染器在 `0x404DA05C`/`0x404DA168`/`0x404E9530`（表 `0x429DCD30/D50`）读取。**禁止改 `0x201A`**；用 `z52_hud_sync_prop_u32()` + 槽 `41 (lv_hud_qual)` 同步，退出调 `z52_hud_map_eff_qual_prop(prop[0x201A], prop[0x2019])`。
- **三层接口**：第一层 `z52_hud_addrs.h`（`FW_UI_FLAG_1B_PREDS_VA=0x42CC53F4`, `FW_UI_FLAG_20E_PREDS_VA=0x42CC6528`, 槽 `37..42`）；第二层 `runtime/drivers/z52_hud.{h,c}`（`z52_ui_flag_pred_skip()`、`z52_ui_set_menu_item_hidden()`、`z52_ui_hide_qual_menu_mask()`、`z52_ui_imenu_apply_qual_mask()`、`z52_ui_map_normal_qual_pref_idx()`）；第三层只传激活条件与 13 位掩码。
- **接入步骤**：在 `0x43EA1D00/0x43E85920` 查 `0x24xx` UI 属性 → 用槽 `37 (flag_pred_eval)` 精确跳过 `0x42CC68B0[flag_id]` 指定 `(x25, w22)` → 子页 `entry` 隐/显并同步父页与 HUD。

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

### 照片调色和效果

在照片拍摄菜单原厂第 16 行（从 0 起）后依次插入五项（`Photo LUT`、`LUT strength`、`Import Photo LUT`、`Mist filter`、`Film grain`）。

- `Photo LUT` 经 `ListWidget` + `z52_ui_kit`（`z52_ui_pager_*`）实现 16 槽滚动选择器，仅列出 `OFF` 与已导入的 `01–16` 号槽（`01: <名称>`），`z52_ui_pager_open()` 自动隐藏空槽；`z52_photo_lut_menu_pick()` 亦对未装入槽位做防御性忽略，不改变当前选择或持久化字。下一项 `LUT strength`（`PanelWidget` 步进器）独立选择 `25%`、`50%`、`75%`、`100%`。
- `Import Photo LUT`（`AssetManagerWidget` / `z52_photo_lut_mgr_desc`）负责机内扫描 `IMPORT\PHOTO\*.cube` 并拟合导入至 1–16 号槽及删除已占槽位。
- `Mist filter`、`Film grain` 走 `PanelWidget` 各两行：第一行（`radio`）循环关闭和两种类型，第二行（`stepper`）有界步进调节强度（不循环）。走面板事件表（`z52_menu_ev_panel`）：左/右键及指令拨盘在当前行原地增减（`0x6E2`），按 OK 或点按确认并返回上级（`0x6E3`）。预览跟随效果，取景与 JPEG 共用强度表，颗粒随新帧更换种子。
- 照片取景在 Assist 下方的 OSD 空白区（1024×682 下 x=8、y=132，68×30）显示 MIST、GRN 或 M+G。只写透明或自己已占用的区域，遇原厂内容让位。切到视频或退出取景时只在已记录的缓冲再次成为当前面时清理。徽标不进入 JPEG 或取景 Y 平面。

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
- **使用的 Loader 槽**：
  - **Slot 43 (`png_asset_get`)**：共享 `0x4033626C` / `0x40336404`，统一由公共 Pure-RO 驱动 [z52_png_service.c](../../runtime/drivers/z52_png_service.c) 经 `Feature.png_overrides()` 生成只读描述符表分发（按栈帧令牌配对 `before`/`after` 并立即清理出参引用）：`log` 负责 `2681`/`2682`（`S·LOG3`/`LOG3G10`）、`log_lut` 负责 `2724`/`2725`（`(FC)`/`(LUT)`）、`photo_lut` 负责 170 项 Picture Control 表（`[PC] LUT`），由适配器统一回写 `*idx_ptr = -1` 绕过 `0x402fa424` 解码缓存。无消费者时不订阅。
  - **Slot 44 (`hud_assist_vis_set`)** & **Slot 63 (`hud_assist_slot45_commit` @ `0x40448F10`)**：按 **`伪色 (FC)` > `Video Log LUT (LUT)` > `原厂 g11 (ASSIST)`** 优先级控制槽 `0x45` 显隐与脏标志；两者均关闭时完全透传原厂 `g11` 行为。

> 全部 `6,640` 张原生 PNG 图标已导出至本地 `build/extracted_icons/all/`（附完整地址/尺寸索引 `build/extracted_icons/catalog.json`，自定义生成的 `S·LOG3` / `LOG3G10` / `(LUT)` 预览位于 `build/extracted_icons/custom/`），Layer 1 常量已同步写入 [z52_hud_addrs.h](../../firmware/z52_c120/z52_hud_addrs.h)。
