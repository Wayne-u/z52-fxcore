# UI 开发指南（FXCore）

本文档说明如何用 FXCore 声明式 UI 体系在机身原生菜单中新增页面、组合控件、接入自适应小方块指示条与原厂 `0x021` 确认弹窗。底层逆向地址见 [原生菜单与 HUD](reference/UI_MENU.md)，红线约束见 [开发规范](../AGENTS.md)。

---

## 1. 分层架构

```text
features/<domain>/<name>/feature.py   ← 声明 PageSpec + 控件 + 双语 Text(zh, en)
        │
        ▼ (编译期生成 gen/z52_menu_gen.h + gen/z52_ui_bar_pngs_gen.h)
runtime/ui/z52_view_stack.c           ← 8 层页面栈、按键归一化、光标恢复、热拔卡作废
runtime/ui/widgets/*.c                ← 独立 Pure-RO 控件（按需链接，零业务耦合）
        │
        ▼ (统一快照 z52_ui_view_snapshot_t)
runtime/ui/z52_menu_kit.c             ← 尼康原生窗口/事件表/文本槽/0x021 弹窗适配
runtime/ui/z52_ui_bars.c              ← Slot 43 原生 GRAY8 PNG 行尾自适应小方块渲染
```

业务功能只写 `PageSpec` 和极简 `get/set` 回调，**严禁**直接访问尼康窗口偏移或调用 `fw_text_*` / `fw_menu_*`。

---

## 2. 内置控件速查

| 控件 | 源码 | 适用场景 | 交互与视觉 |
| --- | --- | --- | --- |
| `ChoiceWidget` | `widgets/choice.c` | 1–9 项静态单选（如 Log、伪色） | `OK`/右键立即选中并返回；支持可选 `confirm_prompt` 弹原厂 `0x021` 是/否弹窗、可选 `row_bars` |
| `ToggleWidget` | `widgets/panel.c` + `z52_ui_bars.c` | 独立 2 态开关 | 系统图标样式右对齐开关（`[ O OFF ]` / `[ ON O ]`），行文案自动省略「开/关」字样；左右键/拨轮/`OK` 切换 |
| `PanelWidget` + `PanelRowSpec` | `widgets/panel.c` | 1–6 行参数面板（柔光、颗粒、LUT 强度、N-RAW 码率、实况照片） | 每行独立声明 `kind="stepper"`（限位步进 + 累加小方块）、`kind="radio"`（循环切换 + 单格点亮）或 `kind="toggle"`（原厂 4 态 RGBA 开关，自动省略开/关字样）；灰显禁用行自动跳过上下光标、拦截左右/拨轮/触控确认且不退出；启用行左右键/主副拨轮页内调节，`OK` 保存并返回；底部自动带原厂整行深灰提示栏 |
| `ListWidget` | `widgets/list.c` | 1–17 项动态滚动单选（16 槽 LUT / 快门音） | 支持 `on_open_fn` 懒扫描 SD 与动态行文案 |
| `FilePicker` | `widgets/file_picker.c` | 独立 SD 卡目录文件选择页 | 传入 `dir`、`ext_filter`、`on_file_picked` 回调，自动处理文件名省略与卷代次绑定 |
| `AssetManagerWidget` | `widgets/asset_mgr.c` | 4 层导入/删除管理器 | 组合 `FilePicker` + 可选选项页 + 槽位页 + `confirm.c`（`0x021` 弹窗） |
| `Confirm`（辅助服务） | `widgets/confirm.c` | 任意破坏性/覆盖操作二次确认 | 调 `z52_ui_confirm_set_prompt()` + 返回 `Z52_VIEW_RES_BEGIN_CONFIRM` 即自动弹出原厂 `0x021` 弹窗（默认高亮「否」） |

---

## 3. 快速示例

### 3.1 静态单选（`ChoiceWidget`）

```python
PageSpec(
    id="false_color",
    title=Text("曝光色彩", "False color"),
    widget=ChoiceWidget(
        options=(Text("关闭", "OFF"), Text("ARRI IRE", "ARRI IRE"), Text("SmallHD IRE", "SmallHD IRE")),
        short_options=(Text("关", "OFF"), Text("ARRI", "ARRI"), Text("SmHD", "SmHD")),
        get_fn="z52_false_color_menu_get",
        pick_fn="z52_false_color_menu_pick",
        setting_key="false_color.mode",
        # 可选：confirm_prompt=Text("确认切换?", "Apply change?"),
    ),
    after_stock_row=9,
    target="video",   # photo | video | custom | setup | camera_sounds
    category="display",
)
```

### 3.2 参数面板与声明式行控件（`PanelWidget` + `PanelRowSpec`）

每一行都是独立的声明式行控件，**无需手写 `if (row == 0)` 或字符串拼接**：

```python
PageSpec(
    id="photo_fx_mist",
    title=Text("柔光滤镜", "Mist filter"),
    widget=PanelWidget(
        rows=(
            PanelRowSpec(
                id="type",
                label=Text("类型", "Type"),
                values=(Text("关", "OFF"), Text("白柔", "White"), Text("黑柔", "Black")),
                get_fn="z52_photo_fx_mist_type_get",
                set_fn="z52_photo_fx_mist_type_set",
                kind="radio",          # 循环切换 + 3 格单点亮小方块
            ),
            PanelRowSpec(
                id="strength",
                label=Text("强度", "Strength"),
                values=(Text("1/4", "1/4"), Text("1/2", "1/2"), Text("1", "1")),
                get_fn="z52_photo_fx_mist_str_get",
                set_fn="z52_photo_fx_mist_str_set",
                kind="stepper",        # 限位步进 + 3 格累加小方块
                is_disabled_fn="z52_photo_fx_mist_is_off",  # 为关时自动置灰并屏蔽输入
            ),
        ),
        get_fn="z52_photo_fx_mist_menu_get",
        get_short_label_fn="z52_photo_fx_mist_panel_short_label",  # 或直接填 short_options=(...)
    ),
    after_stock_row=16,
    target="photo",
    category="photo",
)
```

C 侧只需提供极简 `uint32_t get(void)` / `void set(uint32_t v)`（以及可选 `uint8_t is_disabled(void)`），`panel.c` 自动处理：
- 双语行文案拼装（`属性: 数值`）；
- 左右键 / 主副拨轮步进与限位/循环；
- 禁用行原厂置灰与输入拦截；
- 右侧 `108×36` 自适应圆角小方块（2–8 格按 `len(values)` 自动均分生成，兼容原厂上下光标局部重绘裁剪框）与原厂 4 态 RGBA 开关图标（`kind="toggle"` 运行期经 `z52_png_lookup_stock_asset()` 直接查原厂 PNG 资源表 `0x1259..0x125C` 实现开/关与置灰态，零原厂资源拷入补丁，自动省略行内「开/关」字样）。

### 3.3 独立复用 `FilePicker`（C 侧组合）

在任意自定义 `ViewStack` 页面里，直接扫描目录并压栈 `k_z52_widget_file_picker_page`：

```c
static const z52_widget_file_picker_t k_my_picker = {
    .title          = {"选择文件", "Select file"},
    .dir            = "IMPORT\\MYDIR",
    .ext_filter     = ".cfg",
    .on_file_picked = my_on_file_picked,
    .user_ctx       = NULL,
};
/* 触发打开前先扫描 */
if (z52_ui_file_picker_scan(k_my_picker.dir, k_my_picker.ext_filter) > 0u) {
    z52_view_push(vs, &k_z52_widget_file_picker_page.base, 1u, (void *)&k_my_picker);
}
```

---

## 4. 校验红线与开发检查清单

1. **双语与字库**：所有中文字符在构建期自动核验 C1.20 `face[2]` 字库（缺字直接构建失败）；子页 UTF-16LE 行缓冲上限 40 字符（`FilePicker` 显示上限 38 字符 / 980 px）；父菜单右侧 `short_options` 显示宽度 ≤ 6 半角单位（防止撞 `>` 箭头）。
2. **Pure-RO 与 RAM**：控件代码必须 `data=0 B, bss=0 B`，零堆分配；会话状态统一放 `z52_ui_shared_ram_t`（16 KiB 上限，`0x0A1659C000..0x0A1659FFFF`，`_Static_assert` 守门）。
3. **验证流程**：新增或修改菜单后必跑 `python3 tools/selftest.py`（含多控件独立与组合回归）并在无头 QEMU 中留存中/英双语原图核对无空白、叠字、错位或遮挡。
