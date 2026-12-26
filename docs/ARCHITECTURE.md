# 模块、挂点与状态分配

本页描述稳定结构。具体槽数、RAM 占用和 `loader_id` 以同版 manifest 为准，汇总在[功能清单](FEATURE_STATUS.md#四资源预算)。

## 三层代码怎样配合

先区分两个时间点。构建时，Python 确定哪些原厂位置可以修改、要链接哪些回调、每个功能使用哪块 RAM。运行时，相机执行已链接的 C 代码，原厂事件和定时调用触发这些回调。相机无需解析 Python 文件或 JSON 清单。

```text
第三层  features/<领域>/<模块>/
        feature.py 声明依赖、能力与挂点        功能 C 文件决定何时启用、如何处理
                   ↓                                     ↓
第二层  z52patch/ TargetProfile、BuildPlan、   runtime/ 提供菜单、存储和硬件驱动
        生成器、跳板、镜像与配对校验
                   ↓                                     ↓
第一层  firmware/z52_c120/                     同一目标固件的 C 接口、地址与平台后端
        profile.py、symbols.py、loader_slots.py、menu_catalog.py、png_catalog.py、settings_catalog.py   fw_api.h、fw_platform_backend.h、z52_*_addrs.h
```

箭头表示代码依赖。第三层可以引用第一层符号和第二层接口。两个功能共享显示管线时，把仲裁放进公共驱动，让功能分别提交自己的状态。比如 `log` 更新基线、`log_lut` 提交监看覆盖，两者都调用 `z52_disp_va`，无需互相包含源文件。

### 面对一个改动，先找哪个文件

| 要查的问题 | 从哪里开始 | 继续跟踪 |
| --- | --- | --- |
| 原厂调用点跳向哪里 | [symbols.py](../firmware/z52_c120/symbols.py) 的 FW_HOOKS 和 FW_FUNCS | [fw_api.h](../firmware/z52_c120/fw_api.h) 的 C 接口，原厂 MAIN 的分支指令 |
| 某个选项为何出现在这里 | [menu_catalog.py](../firmware/z52_c120/menu_catalog.py) 的原厂页配置 | 功能的 menu_items() → [menu_gen.py](../z52patch/menu_gen.py) → [z52_menu_kit.c](../runtime/ui/z52_menu_kit.c) |
| 功能为何未进入产物 | [注册表](../features/__init__.py) 与 [plan.py](../z52patch/plan.py)（`BuildPlan`、`profile`/能力门禁） | [patch.py](../patch.py) 的构建分支、manifest 的 `build_plan` 与输出目录 `gen/` |
| 目标绑定、内存布局或资源超限 | [layout.toml](../firmware/z52_c120/layout.toml) 与 [profile.py](../firmware/z52_c120/profile.py) | `patch.py --target <id> --show-layout`、[target.py](../z52patch/target.py)（`load_target`）、[image.py](../z52patch/image.py) 与 [builder.py](../z52patch/builder.py)（`emit_target_headers` 生成 `z52_memory_map_gen.h` / `z52_fw_addrs_gen.h`） |
| `--profile debug` USB/PTP 调试 | [调试工具链](DEBUG_TOOLING.md) | `features/debug/{ptp_debug,observer}/`、`tools/ptp/` 与 [z52_ptp.py](../tools/z52_ptp.py) |
| 回调没执行 | 功能 hooks() 和 tick_fn | 静态查 [hooks.py](../z52patch/hooks.py)，动态查 [loader_slots.py](../firmware/z52_c120/loader_slots.py)、[slots.py](../z52patch/slots.py)、[wl_patch.py](../z52patch/wl_patch.py) 和 [z52_loader.c](../runtime/core/z52_loader.c) |
| 状态丢失或唤醒异常 | [z52_gate.c](../runtime/core/z52_gate.c) 的初始化和重置 | [z52_ram.h](../runtime/core/z52_ram.h)、[z52_persist.h](../runtime/services/z52_persist.h)、[z52_settings.h](../runtime/services/z52_settings.h) 与 [z52_card_cfg.h](../runtime/services/z52_card_cfg.h) |
| 设置键位或卡上配置 | [settings_catalog.py](../firmware/z52_c120/settings_catalog.py) 与 [settings_gen.py](../z52patch/settings_gen.py) | 功能的 `settings()` → `gen/z52_settings_gen.h` → [z52_settings.c](../runtime/services/z52_settings.c) / [z52_card_cfg.c](../runtime/services/z52_card_cfg.c) |
| 扩展页面栈与事件路由 | [z52_view_stack.h](../runtime/ui/z52_view_stack.h) | [z52_view_stack.c](../runtime/ui/z52_view_stack.c) 与 `z52_ui_shared_ram_t.view_stack` |
| 取景管线资源声明与仲裁 | [lv_gen.py](../z52patch/lv_gen.py) 与功能的 `lv_requests()` | [z52_lv_pipe.h](../runtime/drivers/z52_lv_pipe.h) / [z52_lv_pipe.c](../runtime/drivers/z52_lv_pipe.c) / [z52_lv_lut3d.c](../runtime/drivers/z52_lv_lut3d.c) 与 `z52_ctl.py lv-status` |

## 模块入口

`features/__init__.py` 管理预设和链接顺序，各模块的 `feature.py` 声明依赖、挂点和状态大小。`ram_bytes`、逻辑槽、SNOR 位与菜单入口见[功能清单资源表](FEATURE_STATUS.md#四资源预算)。

- **门控与语言**。[gate/feature.py](../features/core/gate/feature.py) 安装启动、周期、版本页与取景挂点；[ui_zh/feature.py](../features/core/ui_zh/feature.py) 仅在构建期改写默认语言表与字库（仅静态构建）。
- **视频曲线与监看**。[log/tables.py](../features/video/log/tables.py) + [log.c](../features/video/log/log.c) 管录制曲线和元数据；[z52_log_lut.c](../features/video/log_lut/z52_log_lut.c) 管监看 LUT 与 DISP 覆盖。
- **N-RAW**。[feature.py](../features/video/nraw_opengate/feature.py) 生成菜单行与挂点，[nraw_opengate.c](../features/video/nraw_opengate/nraw_opengate.c) / [nraw_menu.c](../features/video/nraw_opengate/nraw_menu.c) / [nraw_hooks.c](../features/video/nraw_opengate/nraw_hooks.c) 分别负责计划应用/兼容保存、菜单选择与 ROM 挂点，见[传感器专题](reference/SENSOR_VIDEO.md)。
- **照片与预拍**。[photo_lut.c](../features/photo/photo_lut/photo_lut.c) 管 16 槽机内导入（`z52_cube_fit.c` + `z52_ui_kit.c`）、`MIPU_LV` 预览与静照 `MIPU 2A` 硬件调色（[z52_isp_mipu.c](../runtime/drivers/z52_isp_mipu.c) / [z52_isp_mipu_still.c](../runtime/drivers/z52_isp_mipu_still.c)）；[photo_fx.c](../features/photo/photo_fx/photo_fx.c) + [photo_fx_kernel.c](../features/photo/photo_fx/photo_fx_kernel.c) 管柔光与颗粒取景/JPEG 处理；[live_photo.c](../features/photo/live_photo/live_photo.c) / [live_photo_dcim.c](../features/photo/live_photo/live_photo_dcim.c) / [live_photo_hooks.c](../features/photo/live_photo/live_photo_hooks.c) / [live_photo_menu.c](../features/photo/live_photo/live_photo_menu.c) / [live_photo_pb.c](../features/photo/live_photo/live_photo_pb.c) 联合 [z52_wave5.c](../runtime/drivers/z52_wave5.c)、[z52_audio_rec.c](../runtime/drivers/z52_audio_rec.c)、[z52_aac_enc.c](../runtime/codecs/z52_aac_enc.c) 与 [z52_live_mux.c](../runtime/codecs/z52_live_mux.c) / [z52_live_mux_nikon.c](../runtime/codecs/z52_live_mux_nikon.c) 管连续实况照片与机内回放；[raw_precapture.c](../features/photo/raw_precapture/raw_precapture.c) 经 [z52_still.c](../runtime/drivers/z52_still.c) 订阅槽 `30..36`，见[静照专题](reference/STILL_CAPTURE.md)。
- **伪色与快门音**。[false_color.c](../features/display/false_color/false_color.c) 选色表交 [z52_lv_pipe.c](../runtime/drivers/z52_lv_pipe.c) 处理（视频 17³ NEON 3D LUT 在 [z52_lv_lut3d.c](../runtime/drivers/z52_lv_lut3d.c)，叠加层见 [z52_osd.c](../runtime/drivers/z52_osd.c)）；[shutter_sound.c](../features/audio/shutter_sound/shutter_sound.c) 与 `shutter_pcm.h` 管理音频槽重定向与周期复查。

## 从构建命令到相机启动

### 目标描述与统一 BuildPlan

- **单源 `TargetProfile`**：第一层 [profile.py](../firmware/z52_c120/profile.py) 汇总 Z5 II C1.20 的固件身份、符号、槽表、菜单/PNG 目录、能力集与资源预算；第二层 [target.py](../z52patch/target.py) 将其封装为只读 `TargetProfile`（经 `load_target()` 加载），并提供 `TargetProfile.make_hook()`（按 `FW_HOOKS` 统一构造 `bl`/`b_call`/`b_tail_regs`/`b_cond_skip` 挂点）与非可刷模拟目标构造器 `make_mock_target_profile()`（`flashable = False`，`assert_flashable()` 禁止输出任何可刷包或常驻镜像）。PNG 覆盖、原生菜单、资源分配器及全部 9 个声明挂点的功能（`gate`/`observer`/`ptp_debug`/`photo_fx`/`photo_lut`/`live_photo`/`raw_precapture`/`log_lut`/`nraw_opengate`）均通过 `TargetProfile` 查询绑定，缺必需绑定在规划期直接报错并指明功能名与目标名；C1.20 专用路径经 `supported_targets=("z52_c120",)` 与 `c120_*` 能力门控隔离，目标标识由 `emit_target_headers()` 生成 `Z52_TARGET_ID` 宏注入 C 源码。
- **一次规划、只读消费**：[plan.py](../z52patch/plan.py) 的 `plan_build()` 是静态与动态构建的唯一规划入口。它在生成任何代码或目录前完成：输入归一化与去重（乱序/重复输入得到完全一致的产物）、`--profile release|debug` 与 `debug_only` 门禁、`supported_targets` 与必需/可选能力核验（含 `debug` 补丁在 `release` Loader 上的必需拒绝与可选降级说明），以及 RAM 槽位、文本槽（含 `Feature.text_slot_requests()`）、菜单项、PNG 覆盖、LiveView 管线资源仲裁（[lv_gen.py](../z52patch/lv_gen.py)）、周期任务、初始化与挂点链的一次性分配。后续生成器只读消费冻结后的 `BuildPlan`，不得二次分配或重排，并把完整资源归属与降级说明写入 manifest 的 `build_plan` 字段。

### 静态构建

1. `patch.py` 调用 `plan_build(..., mode="static")` 冻结只读 `BuildPlan`；`PatchBuilder.build_features()` 直接按计划写出 `z52_ram_slots.h`、菜单表、PNG 覆盖表、周期分发函数和静态挂点跳板（`z52_hooks.c`）。
2. [linker.py](../z52patch/linker.py) 处理 AArch64 目标文件和重定位。构建器将代码放入代码洞，调整冷启动拷贝范围，并在核对原始指令或表值后写入工作镜像。
3. 正式构建由 `build_and_verify()` 输出镜像、重打包结果与完整 `verify_package_pair` 校验（`--dry-run` 仅检查不落盘镜像，`--eg-only` 输出 `eg2270_*.bi` 与 `manifest.json` 但跳过加密 `.bin` 重打包；缺 `local/keys_backup/` 时 `PatchBuilder` 自动回退读取 `local/unpacked_z52/` 经 `Image` 强校验 SHA-256，并在未指定 `--eg-only`/`--dry-run` 时拒绝落盘重打包）。启动后生成的 `z52_modules_tick()` 直接调用所选模块的周期函数。

### 动态构建（FXCore / ABI v3）

1. `cmd_build_loader()` 按 `--profile release|debug`（默认 `release`）校验目标可刷性与第一层规范槽表 [loader_slots.py](../firmware/z52_c120/loader_slots.py)，经 [slots.py](../z52patch/slots.py) 逐点校验原厂指令并生成 `gen/z52_loader_slots_gen.h` 与 `gen/z52_loader_tramps_gen.c`，显式按完整路径链接 `RESIDENT_LOADER_SOURCES`（`runtime/core/`、`runtime/services/`、`runtime/drivers/z52_osd.c`）与 9 个核心服务点（含 `sd_mount_state_0..5`），并经 `assert_resident_symbols_clean()` 禁止策略符号泄漏。回填非零 `loader_id` 后写出 `eg2270_loader.bi`、构建 `manifest.json`（默认含 108 MB 加密包与 `verify_package_pair`，`--dry-run` / `--eg-only` 仅跳过加密包重打包）及结构化 ABI v3 `loader_manifest.json`（含 `schema_version=3`、`abi_version=3`、`profile`、`capabilities`、`api_size=192`、`pre_backfill_sha256`、逻辑槽与物理点映射、128 位 `slot_valid_mask`/`before_only_mask` 及导出符号表）。
2. `cmd_build_patch()` **在构建前**强制执行 [manifest.py](../z52patch/manifest.py) 的 `verify_loader_manifest()`（严格拒收缺失清单、ABI≠3、`schema_version≠3`、`release` 混用 `debug` 清单、零 ID、槽表或符号漂移），随后调用 `plan_build(..., mode="dynamic")` 核对 Loader 能力与槽表并冻结资源分配（`gate` 核心源码标记为常驻提供，其取景管线与 1,600 B 缓存保留在补丁中；`ui_zh` 标记为 `static_only` 并记录原因）。在临时目录完成 Pure-RO 编译链接（`data=0 B, bss=0 B`，经 [wl_patch.py](../z52patch/wl_patch.py) 与 [linker.py](../z52patch/linker.py) 共享重定位器）与 `verify_wl_patch_against_manifest()` 校验后，再原子发布 `Z52/WL.PATCH` 与含 `build_plan` 的 `patch_manifest.json`（`debug` 默认输出至 `build/sd_card_debug`）。
3. `RuntimeDataPatcher` 记录经校验的原厂可写数据修改。所需菜单框架、静照接口和硬件驱动随补丁链接。`z52_wl_entry.c` 中的 `wl_patch_init()` 检查 `abi_version == 3`、`struct_size == 192` 与 `loader_id`，再注册周期函数与每槽每阶段单入口回调（多订阅由补丁生成的静态 `z52_wl_dispatch_s<id>_<stage>` 按确定性顺序分发）。任一注册失败时原子回滚并清 `loaded = 0`。全部注册成功后，在菜单指针和回调公开之前执行可选的 `patch_init_fn`，仅初始化模块私有 RAM，最后应用数据表修改。菜单文字由 UI 入口准备。
4. 启动后被动服务 `z52_loader_sd_mount_trampoline` 在原厂存储管理任务中维护每卡奇偶 `mount_gen[2]`。`z52_loader_tick()` 等待任意卷在线后按 `Q → A → B` 单卷锁定探测（每卷先查 `WL.SKIP`/`WL~1.SKI`/`WL.SKI`，再查 `WL.PATCH`/`WL~1.PAT`/`WL.PAT`，读取经 `z52_fs_read_file_gen` 复核挂载代次）。Loader 核验跳过标记、文件头、`abi_version == 3`、非零 `loader_id` 精确匹配、Pure-RO（`data=0, bss=0`）与 IEEE CRC32，加载成功后通过释放屏障发布 `loaded = 1` 并分发周期函数；任意校验失败均完全透传原厂行为。新奇数挂载代次出现时自动复探。

这里有两类容易混淆的写操作。`WL.PATCH` 自身必须保持 Pure-RO（`data=0 B, bss=0 B`）。菜单注册可以在初始化时更新原厂 RAM 中的表指针，构建日志中的 runtime .data patches 统计后者。

### 构建产物怎样反查源码

下列文件在各自输出目录的 `gen/` 中按需生成。排查时可读，永久修改应落到对应生成器或功能声明。

| 文件 | 看什么 |
| --- | --- |
| `z52_memory_map_gen.h` | `emit_target_headers()` 由 `layout.toml` 生成的目标标识（`Z52_TARGET_ID`）、内存分区与边界宏 |
| `z52_fw_addrs_gen.h` | `emit_target_headers()` 由 `symbols.py::FW_DATA` 生成的原厂数据地址宏 |
| `z52_ram_slots.h` | 每个功能的实际 VA 和大小。与同版 manifest 的 `ram_slots` 对照 |
| `z52_dispatch.c` | 静态构建的周期调用顺序，或常驻 Loader 的周期桥接 |
| `z52_hooks.c` | 静态挂点跳板、原目标及 `before`/`after` 回调（含 `b_cond_skip`） |
| `z52_loader_slots_gen.h` | FXCore（ABI v3）生成的稀疏槽 ID 宏与双 64 位 `slot_valid_mask` / `before_only_mask` |
| `z52_loader_tramps_gen.c` | FXCore（ABI v3）生成的通用单入口跳板定义与 ROM 物理调用点绑定 |
| `z52_wl_entry.c` | 动态补丁实际注册的逻辑槽、阶段、函数和原厂表写入 |
| `z52_menu_gen.h` | 父页行、叶页事件和文本槽分配 |
| `z52_png_overrides_gen.h` | 槽 43 公共 PNG 图标覆盖描述符表（`z52_png_service.c` 消费） |
| `z52_settings_gen.h` | 类型化设置键表与静态内联读写接口（SNOR 四字与卡上双副本，`z52_settings.c` 消费） |
| `z52_nraw_vft_fsfr_gen.h` | N-RAW 文件类型及尺寸菜单专用行表 |
| `z52_log_tables.h` | 从 Log 表生成器得到的曲线和矩阵 |

## 运行时如何接管原厂事件

### 启动、唤醒与周期调度

```text
冷启动或唤醒 → z52_gate_early_reset_trampoline → 原厂 early_boot_remap
早期启动回调或周期回调 → z52_gate_poll → z52_modules_tick
                                         ├─ 静态 → 各功能 tick
                                         └─ 动态 → z52_loader_tick → 已注册的 tick
```

唤醒时可能保留旧 RAM，但代码映射和原厂数据已经重置。早期入口先清空 64 KiB 主状态区与 128 KiB 扩展功能区，避免把睡眠前的回调地址当成仍可调用的函数。需要跨重启保留的设置由持久化接口恢复。

`z52_gate_poll()` 处理 ARM/DISARM 命令后继续分发 tick。`z52_feature_enabled()` 还会检查初始化标记、ARMED 状态和功能掩码。因此看到周期计数增加时，还要核对具体功能是否启用。

### 挂点与加载

第一层 [loader_slots.py](../firmware/z52_c120/loader_slots.py)（`LOADER_SLOT_DEFS`）是唯一的槽表。它把原厂物理调用点收敛为最多 128 个**稀疏逻辑槽**，ID 允许空洞。原厂地址与原指令校验坐标留在 `symbols.py`（`FW_HOOKS` / `FW_FUNCS`），第二层 [slots.py](../z52patch/slots.py) 解析、校验并生成 `gen/z52_loader_slots_gen.h` 与 `gen/z52_loader_tramps_gen.c`。缺生成头时编译直接报错。

```mermaid
flowchart LR
    subgraph ROM["原厂 .text 物理调用点"]
        C1["0x41131808 BL fw_og_classify"]
        C2["... (共 17 处 BL)"]
        S1["0x4108ADC0 BL fw_memcpy"]
    end
    subgraph Loader["常驻 Loader 逻辑槽"]
        T1["Slot 28 (shared): z52_tramp_og_cls"]
        T2["Slot 25 (single): z52_tramp_og_sens_copy"]
    end
    subgraph Patch["SD:/Z52/WL.PATCH"]
        R1["register_hook(28, ...)"]
        R2["register_hook(25, ...)"]
    end
    C1 --> T1
    C2 --> T1
    S1 --> T2
    R1 -.-> T1
    R2 -.-> T2
```

**shared 与 single**

- `shared`：按函数语义拦截，同组所有调用点跑同一回调、不区分来源，同组 `before`/`after` 订阅序列必须完全一致。只允许 `tramp_kind == "call"`，同组可混合 `bl` 与 `b_call`。
- `single`：通用底层函数（如 `og_sens_copy` 调用的 `fw_memcpy`，不能按 callee 合并）；将来可能要按通道区分的调用点（`jpeg_kick_0/1`、`lv_window_0..3`）；以及所有块内跳转（`b_tail_regs`、`b_cond_skip`，各分支的存活寄存器不同）。

**槽号规则**

- 槽 ID 保持稳定，不随列表顺序重排；新增槽优先填空洞。当前 `70..77` 预留给 PR #3 `h265_opengate`、`78..79` 预留给 PR #3 `pcnnp_af`（暂未写入冻结常驻 Loader）。
- 槽 19 仍为 `0x4103BB48 → 0x4103E540` 原厂选择器，槽 62 仍为 `0x40FE6AB8 → 0x40D6F958` 通用设置保存。常驻 Loader 不含业务策略。
- 区分上限 128、活跃数和最大 ID。`z52_loader_api_t`（`struct_size = 192 B`）通过只读双 64 位位图 `slot_valid_mask[2]` 与 `before_only_mask[2]` 校验注册，先判 `< 128` 再查位。
- 常驻每槽每阶段采用单入口函数指针（`hooks[128][2]`，拒绝重复注册）；多订阅由补丁侧静态分发函数按确定顺序调用。Loader 最多 16 个周期函数。新增逻辑槽或修改跳板/构建档案（`--profile`）会改变 `loader_id`，需要重刷匹配的 `eg2270_loader.bi`。

| 挂点类型 | 跳板类别 | 原厂位置 | 回调阶段与能力 |
| --- | --- | --- | --- |
| `bl` | `call` | 普通 `BL` 调用 | `before` 查看或修改入参，`after` 查看返回结果（出参指针需在 `before` 捕获） |
| `b_call` | `call` | 作为尾调用的 `B` | 与 `bl` 共用 `Z52_DEFINE_TRAMPOLINE`，由跳板调用原目标并处理返回值 |
| `b_tail_regs` | `tail_regs` | 同函数内部跳向后续基本块的 `B` | **仅 `before`**：400 B 栈帧保存 `x29/x30`、`x0–x28` 与 `q0–q8`，修改存活寄存器后跳回原目标 |
| `b_cond_skip` | `cond_skip` | 非 PC 相对原厂指令（如 `ldr`） | **仅 `before`**：未加载或无订阅时走零寄存器污染快路径直执行原指令并落入 `fallthrough`；有订阅时保存 `x0–x28`/`q0–q8`/NZCV（`regs[29]`），回调置 `regs[30] != 0` 则跳过原指令直跳 `skip_va` |

**为什么需要 `b_cond_skip`**　RAW 预拍需在 P1（`0x40E765DC`）与 P5（`0x40E719F0`）按条件跳过原指令以阻止提前释放，普通 `call` 跳板必定调原目标且看不到 `x19`/`x23`；`b_cond_skip` 保持零策略，细节见[静照专题](reference/STILL_CAPTURE.md)。

**双视图 W^X 内存布局**　全目标 13 个内存分区由 [layout.toml](../firmware/z52_c120/layout.toml) 统一定义并在构建期执行无重叠校验（`python3 patch.py --show-layout`）。动态补丁 RX 视图 `0x40900000..0x40B7FFFF`、RW 别名 `0x0A16300000..0x0A1657FFFF`（总容量 `2.5 MiB`，尾部静态借出 `768 KiB` `ram.patch_ext`，有效代码上限锁定 `1.75 MiB` `0x40900000..0x40ABFFFF`，格式见 [FIRMWARE_FORMAT](reference/FIRMWARE_FORMAT.md#启动挂点与动态加载)）。常驻代码位于 `0x408D4000..0x408FFFFF`，状态页在 `+0xF000`（`2,480 B / 4,096 B`，见 [z52_loader.h](../runtime/core/z52_loader.h)）。

### 从伪色菜单到第一帧

1. `FalseColorFeature` 的菜单描述将当前值读取和选中动作交给功能回调。菜单框架负责导航和文字绑定。
2. `z52_false_color_menu_pick()` 写入所选模式，开启时通过门控启用功能，保存 SNOR 字段，并触发一次 `z52_false_color_tick()`。
3. 周期函数通过驱动接口 `z52_lv_pipe_set_fc_lut()` / `z52_lv_pipe_clear_fc_lut()` 发布或清除查找表地址并递增 `lut_gen`（业务层禁止直接读写 `lv->fc_lut_va`、`lv->log_lut_va` 等驱动控制块字段）。
4. 原厂提交取景帧时，[z52_lv_pipe.c](../runtime/drivers/z52_lv_pipe.c) 经 `z52_lv_pipe_task_submit_before()` 统一仲裁取景像素管线（按 [lv_gen.py](../z52patch/lv_gen.py) 声明的阶段、读写权限与优先级：伪色 > 视频 17³ 3D LUT；照片柔光/颗粒经 `z52_lv_pipe_try_acquire_borrow()` / `guard_check_y()` 借用保留帧与 8 槽去重环），检查格式、裁剪、扫描缓冲保护和重复帧后才处理像素，槽 53 激活时槽 17 仅重定向提交、禁止二次处理。画面无变化时依次检查菜单选值、门控与 `z52_ctl.py lv-status` 帧/旁路诊断计数，见[调试命令](TESTING.md#cli-控制)。

### 运行库五目录分层（Pure-RO）

`runtime/` 按职责拆分为五个无反向依赖的子目录，所有代码保持 `data = 0 B, bss = 0 B` 且零 libc/libm：

- `runtime/core/`：开机门控、暖唤醒清零、FXCore 常驻 Loader（ABI v3）、版本页 `0x2ED`、RAM 分区，以及依托 `firmware/<target>/fw_platform_backend.h` 实现的跨 E6/E7 内存/Cache/屏障/计时原语与轻量 RTOS 任务/同步封装（`z52_gate`、`z52_loader`、`z52_fwver`、`z52_ram.h`、`z52_mem.h`、`z52_rtos.h`；严格限定任务上下文，禁在真硬件 ISR 调阻塞/唤醒原语）。
- `runtime/services/`：持久化、文件系统、机身运行态、类型化设置、卡上双副本配置、统一流式 IEEE CRC32（64 B 4-bit 查表）、LUT 暂存区锁与 UTF-8 字符串工具（`z52_persist`、`z52_fs`、`z52_fs_replace`、`z52_cam_state.h`、`z52_settings`、`z52_card_cfg`、`z52_crc32`、`z52_lut_io.h`、`z52_str`）。
- `runtime/drivers/`：取景仲裁与视频 3D LUT、DISP VA、MIPU_LV/Still、静照预拍、IMB 缓冲借用/释放（显式分离 `.pa`/`.va`）、Wave5 硬件 HEVC、WM8962 拍照录音、HUD、常驻 OSD 与按需左栏固定槽位 OSD 徽标引擎、槽 43 PNG 服务（`z52_lv_pipe`、`z52_lv_lut3d`、`z52_disp_va`、`z52_isp_mipu`、`z52_isp_mipu_still`、`z52_still`、`z52_imb.h`、`z52_wave5`、`z52_audio_rec`、`z52_hud`、`z52_osd`、`z52_osd_badge`、`z52_png_service`）。
- `runtime/ui/`：原生菜单适配、列表/字体、加强版 8 层 ViewStack、双语字典与声明式控件（`z52_menu_kit`、`z52_ui_kit`、`z52_view_stack`、`z52_widgets`、`z52_i18n.h`）。
- `runtime/codecs/`：按需链接的 `.cube` 拟合（照片/视频）、`.wav` 重采样转码、AAC-LC 编码与 Live Photo 双格式混流（`z52_cube_fit*`、`z52_wav_io`、`z52_aac_enc`、`z52_live_mux*`），仅依赖 `z52_mem.h` 与底层服务（`z52_str.h`、`z52_crc32.h`、`z52_lut_io.h`），严禁依赖 `runtime/ui/`。

## 状态 RAM

基址 `0x0A165F0000`。以 [runtime/core/z52_ram.h](../runtime/core/z52_ram.h) 为准，模块偏移随预设变化，调试工具应读取匹配的 manifest。

| 偏移（含末字节） | 所有者 |
| --- | --- |
| 0000–00FF | 核心服务：gate `+00`、persist `+40`、menu `+60`、menu_font_rec `+88`、`lut_scratch_lock` `+98`、osd `+A0`、lv `+C0`（十六进制） |
| 0100–CFFF | RamAllocator，按模块分配 |
| D000–DFFF | ISP MIPU 驱动 |
| E000–EFFF | DISP View Assist 驱动 |
| F000–FFFF | 常驻 Loader |

核心区的 gate 保存开关状态，功能区中同名的 gate 分配项存放取景缓存。定位功能地址时，用 `ram_slots[name].offset` 加基址，或直接读 `va_hex`。切换预设后应重新取值。

### 状态区周围的内存

全目标内存布局与预算的单一事实源为 [layout.toml](../firmware/z52_c120/layout.toml)（经 [layout.py](../firmware/z52_c120/layout.py) 与 `load_target()` 加载，构建期由 `emit_target_headers()` 自动生成 `gen/z52_memory_map_gen.h` 与 `gen/z52_fw_addrs_gen.h` 并执行全区无重叠校验，可用 `python3 patch.py --target z52_c120 --show-layout` 查看）。

| 地址范围（含末字节） | 用途 |
| --- | --- |
| 0x0A164C0000–0x0A1657FFFF | 768 KiB 补丁扩容 RAM（`ram.patch_ext`，代码洞物理别名 `0x40AC0000..0x40B7FFFF`）：从 `WL.PATCH` 2.5 MiB 末尾静态划出并锁定 `WL_EFFECTIVE_CODE_MAX = 1.75 MiB`（零常驻 Loader 修改，由补丁入口在 `z52_wl_entry.c` 自动清零）；低 256 KiB（`0x0A164C0000..0x0A164FFFFF`）供 `RamAllocator` 三级溢出（`debug full` 档 `ptp_debug` 占 37 KiB + `observer` 占 64 KiB），顶 512 KiB（`0x0A16500000..0x0A1657FFFF`）预留为 `debug` 档 2×256 KiB 异步乒乓/预读 SD 流式暂存区（`Z52_SD_STAGING_VA`） |
| 0x0A16580000–0x0A1659FFFF | 128 KiB 扩展功能区 RAM：`0x0A16580000..0x0A1659BFFF`（112 KiB）供 `RamAllocator` 溢出分配（含按需 2,048 B `card_cfg` 槽，无卡上设置时不分配）；`0x0A1659C000..0x0A1659FFFF`（16 KiB）为 Layer-2 `z52_ui_shared_ram_t`（内嵌 8 层 `z52_view_stack_t`、75×40 字符 UTF-16LE 槽与双语字库缓存，冷启动与暖唤醒自动清零） |
| 0x0A165A0000–0x0A165DFFFF | 共享 LUT 池 |
| 0x0A165E0000–0x0A165EFFFF | QEMU 文件邮箱，QSD1 从区首开始，QSD2 目录在 +0xF000 |
| 0x0A165F0000–0x0A165FFFFF | 上述状态 RAM |

LUT 池 `0x0A165A0000..0x0A165DFFFF`：照片槽 `01–16` 位于 `0x0A165A0000..0x0A165AFFFF`（每槽 4 KiB，共 64 KiB，存 `.ZPL` 4 档 2A 包）；`0x0A165B0000..0x0A165B0FFF`（4 KiB）暂存待写照片包；`0x0A165B1000..0x0A165BFFFF`（60 KiB）为照片拟合工作区。视频 17³ 3D LUT 当前槽位于 `0x0A165C2000..0x0A165C7FFF`（24 KiB，存 19,972 B `z52_video_3dlut_t`），`0x0A165C8000..0x0A165CDFFF`（24 KiB）为 `.ZVL` v3 导入/加载暂存区；临时缓冲位于 `0x0A165DC000..0x0A165DFFFF`（16 KiB，末尾 `+0x3FC0` 供 `z52_fs_list_dir` 回调上下文），原子锁位于核心状态区 `z52_core_ram_t.lut_scratch_lock`（`0x0A165F0098`），确保冷启动与唤醒均自动清零。

## 断电持久化

设置按声明式类型化设置管理：

- **构建期全局校验与代码生成**：第一层 [settings_catalog.py](../firmware/z52_c120/settings_catalog.py) 维护 SNOR 四字位片表与退役 `key_id`（`0x0001..0x0003`）；各功能通过 `Feature.settings()` 声明 `SettingSpec`。[settings_gen.py](../z52patch/settings_gen.py) 在 `plan_build()` 阶段对全部已注册功能执行全局唯一性、退役键禁止复用、范围与位片重叠校验，生成 Pure-RO `gen/z52_settings_gen.h` 并写入 `patch_manifest.json`。
- **机身 SNOR 四字（[z52_settings.h](../runtime/services/z52_settings.h) + [z52_persist.c](../runtime/services/z52_persist.c)）**：Word 1–4 对应 `0x0F0B/0F20/0F2C/0F4B`（均为 u8 宿主项，保留低 8 位原厂字节，高 24 位存 3 位格式魔数 `0xA000` + 13 位载荷 + CRC-8）。支持 `EMPTY`/`VALID`/`UNKNOWN_FORMAT`/`CORRUPT` 四态分类，遇未知格式或坏 CRC 回退默认值且绝不在启动时自动清空。
- **卡上双副本配置（[z52_card_cfg.c](../runtime/services/z52_card_cfg.c)）**：面向 `storage="card"` 偏好，在补丁来源卷交替读写 `Z52/CFG0.BIN` 与 `Z52/CFG1.BIN`（`Z5CF` v1 20 B 头 + 升序 TLV，先校长度与 CRC32 再判版本、支持 32 位跨零回绕序号、保留未知键）。严格绑定 `(drive, mount_gen)` 并回读校验，录制中暂停写入、拔卡/换卡立即作废脏态，仅在存在卡上设置时按需链接并分配 2,048 B RAM。
- **8 层 ViewStack（[z52_view_stack.c](../runtime/ui/z52_view_stack.c)）**：内嵌于 `z52_ui_shared_ram_t`（单帧 `32 B` × 8 层），统一归一化按键/触控/拨轮事件、单顶层路由、按稳定项 ID 恢复父页光标，并在暖唤醒或换卡时作废过期事件；详见 [UI 开发指南](UI_DEV_GUIDE.md)。

菜单重开正常、关机后丢失时，用 `persist-status` 检查原始字与解码结果。下表位号相对 13 位载荷。

> [!IMPORTANT]
> 宿主项必须是 u8 属性（描述符类型 0、大小 1，原厂 `ldrb` 读取，由 `tests/test_persist_items.py` 核对）。u32 项（类型 9）会把载荷当设置值，见 [P-PER-01](PITFALLS.md#p-per-01-持久化字写入-u32-视频设置项)。

### Word 1：设置项 `0x0F0B`（`FW_PERSIST_WORD_VA = 0x0A03EA2374`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..1` | `Z52_PERSIST_FC_*` | `false_color` | `0=OFF, 1=ARRI IRE, 2=SmallHD` |
| `2..5` | *（预留）* | — | 空闲 4 bit |
| `6..7` | `Z52_PERSIST_NRAW_TIER_*` | `nraw_opengate` | `0=Normal 1.5, 1=Basic 1.0, 2=Low 0.8, 3=Fine 2.0` |
| `8..9` | `Z52_PERSIST_LOG_*` | `log` | `0=N-Log, 1=S-Log3, 2=Log3G10` |
| `10..11` | `Z52_PERSIST_OPENGATE_*` | `nraw_opengate` | `0=4K 16:9, 1=4K 3:2 OG, 2=6K 16:9, 3=6K 3:2 OG` |
| `12` | *（预留）* | — | 空闲 1 bit |

### Word 2：设置项 `0x0F20`（`FW_PERSIST_WORD2_VA = 0x0A03EA23C8`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0` | `live_photo.audio_off` | `live_photo` | `0=实况录音开（默认）, 1=关` |
| `1` | `live_photo.shutter_mute_off` | `live_photo` | `0=快门静音开（默认）, 1=关` |
| `2` | *（预留，PR #3）* | `h265_opengate` | 预留 1 bit（`h265_opengate.mode`） |
| `3..4` | *（预留，PR #3）* | `pcnnp_af` | 预留 2 bit（`pcnnp_af.mode`） |
| `5..7` | *（空闲）* | — | 空闲 3 bit |
| `8..12` | `Z52_PERSIST2_NRAW_*` | `nraw_opengate` | 写盘副本中 8–9 为画幅，10–11 为 30/25/24p 索引 0/1/2，12 为有效位 |

### Word 3：设置项 `0x0F2C`（`FW_PERSIST_WORD3_VA = 0x0A03EA23F8`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..2` | `Z52_PERSIST3_MIST_*` | `photo_fx` | `0=OFF, 1..3=白柔 1/4..1, 4..6=黑柔 1/4..1` |
| `3..5` | `Z52_PERSIST3_GRAIN_*` | `photo_fx` | `0=OFF, 1..3=Fuji 400 L/M/H, 4..6=HP5 L/M/H` |
| `6..7` | `Z52_PERSIST3_LUT_STR_*` | `photo_lut` | `0=100%（默认）, 1=25%, 2=50%, 3=75%` |
| `8..12` | `Z52_PERSIST3_SHUTTER_*` | `shutter_sound` | 存 `模式 + 1`：`0=未保存`，`1=Stock`，`2..4=内置预设`，`5..17=Slot 04..16` |

### Word 4：设置项 `0x0F4B`（`FW_PERSIST_WORD4_VA = 0x0A03EA2584`）

| 载荷位域 | 宏前缀 | 归属功能 | 取值说明 |
| --- | --- | --- | --- |
| `0..4` | `Z52_PERSIST4_PHOTO_LUT_*` | `photo_lut` | `0=OFF, 1..16=Slot 01..16` |
| `5..9` | `Z52_PERSIST4_LOG_LUT_*` | `log_lut` | `0=OFF, 1=Rec.709, 2..16=Slot 02..16` |
| `10..12` | `Z52_PERSIST4_LIVE_*` | `live_photo` | `0=OFF, 1=Apple, 2=Android, 3=Both` |

## 功能之间的联动

- **`log` ↔ `log_lut`**：通过第二层 `z52_disp_va` 与 `z52_lv_pipe` 协同。`log` 注册 Mode-1 基线；`log_lut` 仅在视频 Log 色调生效（SDR/H.264/HLG 自动跳过）：内置 `01: Rec.709` 走 0% CPU 硬件 DISP Mode-1，自定义槽 `02–16`（`.ZVL` v3 17³）由 DISP Mode-1 恒等直通并经 `z52_lv_pipe` 执行四面体 NEON 3D LUT，切回或退出时还原基线与 `g14`（`0x040018C6`）。格式与表结构见[ISP 专题](reference/ISP_COLOR.md)。
- **`photo_lut` ↔ `raw_precapture`**：`photo_lut` 走 `MIPU_LV` 预览与静照 `MIPU 2A` 硬件调色（`photo_fx` 负责柔光/颗粒取景与 JPEG 预编码，HSFC+ C15/C30 自动旁路）；`raw_precapture` 复用原生画质/释放模式/`d3`（不新增菜单与 SNOR 位），保持 `M+0x294 == 3`。见[静照专题](reference/STILL_CAPTURE.md)。
- **`false_color` ↔ `log_lut` ↔ HUD**：开启伪色时暂停 Video Log LUT 监看；`A` 下方徽标按 `(FC)` > `(LUT)` > `(ASSIST)` 优先，`N·LOG` 随 `Log settings` 显示。槽 43 图标替换统一由公共驱动 [z52_png_service.c](../runtime/drivers/z52_png_service.c) + [png_gen.py](../z52patch/png_gen.py) 经 `Feature.png_overrides()` 解耦分发（`log`、`log_lut`、`photo_lut` 各自提供纯选择函数，按调用栈令牌配对并用后释放指针），见[菜单专题](reference/UI_MENU.md#liveview-hud-nlog-与-assist-图标及显隐控制c120-实证)。
- **`shutter_sound`**：静音模式（`0x06001BB2`）开启时自动关闭电子快门发声门控，切回 `Stock` 无损还原；寄存器细节见 [P-AUD-01](PITFALLS.md#p-aud-01-电子快门无声)。
- **`nraw_opengate`**：与其他功能共享 Word 2 保存与 UI 线程恢复时序，见[传感器专题](reference/SENSOR_VIDEO.md)。
