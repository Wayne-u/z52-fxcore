# 变更记录

按时间倒序，只记录关键版本里程碑与结论。具体 CRC 与产物见同版 `manifest.json` / `loader_manifest.json`，故障细节见 [PITFALLS](PITFALLS.md)。

`loader_id` 改变时须重刷匹配的 `eg2270_loader.bi`，并同步替换 `SD:/Z52/WL.PATCH`。

## 当前版本

| 项 | 值 |
| --- | --- |
| 日期 / 分支 | 2026-12-25（`z52-og-pcnnp` 分支 · 新增 `h265_opengate` 3:2 片门全开 + `pcnnp_af` CEVA-XM6 / PCNNP AI 对焦增强，新增常驻槽 `70..79`） |
| 常驻 Loader (`release` / `debug`) | FXCore / ABI v3，`release` `loader_id = 0xa7efc62c`（63 / 128 逻辑槽单入口，124+9 点，cave `32,730 / 180,224 B`，API `192 B`；相较原冻结 `0x45d3ec03` 新增槽 `70..79`，实机使用须重刷匹配的 `eg2270_loader.bi` 并同步替换 `WL.PATCH`） |
| 动态补丁 (`release full`) | `release full`（12 模块）：`372,668 B`（`code = 372,604 B, data = 0 B, bss = 0 B`，Pure-RO），10 个周期任务，98 个单入口槽-阶段（120 个功能回调），14 项声明式双语菜单，13 项类型化 SNOR 设置，25 处运行时 `.data` 表修正 |
| 验证 | 宿主 `tools/selftest.py`（27 模块 213 项全通过，含 `test_h265_opengate`、`test_pcnnp_af`、Pure-RO、分层审计与 `check_docs` 0 问题）；QEMU 实测通过双菜单渲染、SNOR Word 4 持久化与真实 CEVA-XM6 DRAM 阈值表实时热改写/原厂逐比特还原；**实机待验**（H.265 3:2 真实编解码/MOV 封装、PCNNP 实机主体对焦手感及 SD 模型热替换尚未上真机验证） |

### 新增功能（`z52-og-pcnnp`）

- **`h265_opengate`（视频菜单 `0x105` · H.265 3:2 片门全开 `3840×2560` 8/10-bit 24/25/30p）**：新增常驻槽 `70..77`（Pool `0x50` `0xBB5600×4` 预留锁存、`hv_pair`、`hv_reg`/`hv_bld`、`hv_stop` `b_cond_skip`、Z5 II 读出叶 index 2、`hv_rate`）+ NCTG `0x101` 投影包装器，附 Zf 同款防呆（仅 FX 全幅、电子减震与高分辨率变焦关闭及运行时 `cfg +0x08 == FX` 时生效，否则安全透传原厂 16:9）。
- **`pcnnp_af`（照片菜单 `0x01A` · AI 识别增强 PCNNP）**：新增常驻槽 `78..79`（`0x40C9B680` PCNNP DMA 载入器与 `0x40C92E64` CEVA-XM6 AI ELF 载入器），支持 4 档（标准原厂还原 / 高灵敏度 / 防误检 / SD 卡 `Z52/PCNNP/SLOT00..09.PCN` 严格头与张量校验热替换）；菜单按 OK 实时写入 CEVA-XM6 DRAM 并做 D-cache clean。
- **`tools/z52_ctl.py`**：新增 `h265-og-status` 与 `pcnnp-status` 只读状态查询命令。

## 上一基线版本（冻结 `0x45d3ec03`）

| 项 | 值 |
| --- | --- |
| 日期 / 分支 | 2026-12-24（`fxcore` 分支 · FXCore 全仓重构 + 冻结 ABI v3 + `debug` USB/PTP 工具链） |
| 常驻 Loader (`release` / `debug`) | FXCore / ABI v3（冻结逐字节零漂移、无需重刷），`release` `loader_id = 0x45d3ec03`（53 / 128 逻辑槽单入口，98+9 点，cave `32,260 / 180,224 B`，状态页 `2,480 / 4,096 B`，API `192 B`）；`debug` `loader_id = 0x71c6fe73`（59 / 128 槽，110+9 点，cave `32,868 / 180,224 B`）亦全程逐字节零漂移 |
| 动态补丁 (`release full` / `debug full`) | `release full`（10 模块）：`349,440 B`（`code = 349,376 B, data = 0 B, bss = 0 B`，`crc32 = 0x1be6ad34`），8 个周期任务，81 个单入口槽-阶段（85 个功能回调，含槽 43 公共 `z52_png_service`），12 项声明式双语菜单，11 项类型化 SNOR 设置，7 项声明式 LiveView 管线仲裁条目，25 处运行时 `.data` 表修正；`debug full`（+ `ptp_debug`, `observer`）：`405,992 B`（`code = 405,928 B, data = 0 B, bss = 0 B`，`crc32 = 0xeb93e103`），90 个单入口槽-阶段（96 个回调） |
| 验证 | 宿主 `tools/selftest.py`（25 模块 202 项全通过，`skipped=5`，`check_docs` 0 问题，含无密钥 `.fxpatch` 往返、5 目录分层与目标隔离审计、Pure-RO、LV 仲裁与双档常驻逐字节零漂移）；无头 QEMU 通过冻结 `release` Loader 加载/回退与两套 `debug` USB/IP E2E；**实机 Nikon Z5 II C1.20 终验全通过**（卡点 3 核心业务 5 项 + 合并卡点 1 `--wpd` 调试通道：`shell` 全命令/安全熔丝/并发 BP+WP+热探针 5,841+40 命中零故障、`gdb-stub`+`gdb-multiarch` 513 线程/`Z1`/`Z2`/`vCont;s`/`detach` 自动归零、8 MiB `e2e_push=10.19` / `crc32=34.19` / `pull=13.82 MiB/s`、LiveView 60fps 伪色+17³ `.ZVL`、Photo LUT+Mist/Grain 及 C15/C30 旁路、N-RAW 6K/4K 3:2 OpenGate 录制与重启恢复、500 ms WAV 导入与电子快门音、`WL.SKIP` 透传回退；末态零故障） |

### FXCore（冻结 ABI v3）

- **FXCore 全仓架构重构与收口（阶段 ①–③；`release` `loader_id = 0x45d3ec03` 与 `debug` 常驻双档全程逐字节零漂移、免重刷 `.bi`）**：
  - **阶段 ①（`debug` 模块化拆薄与目标去硬编码，`907dce0`..`ada9709`）**：将 `ptp_debug` 拆为 `z52_ptp_{debug,usb,mem,wp,fs}.c`，将 `observer` 拆为 `z52_observer.c` + `z52_obs_{sample,hotprobe}.c`；将 `tools/ptp/shell.py` 拆分为 `shell.py` + `cmd_debug.py` + `cmd_fs.py`（零转发壳），抽取 `rtos.py` / `analysis.py` 共享逻辑并消除 `tools/ptp/` 中 `z52_c120` 裸地址硬编码；测试拆分 `test_ptp_{firmware,host}.py`。
  - **阶段 ②（目标单一事实源与 `--target` 解耦，`bffda52`..`ae27b5c`）**：收敛测试公共夹具至 `tests/helpers.py`（物理删除旧过渡夹具与旧基线重复用例）；`firmware/z52_c120/layout.toml` 与 `builder.py::emit_target_headers()` 统一生成 `gen/z52_memory_map_gen.h` 与 `gen/z52_fw_addrs_gen.h`，合并原独立 OpenGate Python 地址表并删除重复裸地址宏；全仓构建/工具改为经 `z52patch/target.py::load_target()` 加载，新增 `patch.py --target <id>` 与 `tools/z52_ptp.py --target <id>`，`plan_build()` 拆分为聚焦子阶段，`test_architecture_audit.py` 硬守零直接 `firmware.z52_c120` 导入与零跨功能包含。
  - **阶段 ③（构建器/QEMU 归口、C 巨石拆分与文档对齐，`59db537`..本提交）**：在 `z52patch/linker.py` 抽取共享 AArch64 重定位器并消除 `wl_patch.py` 重复实现；将 `wl_patch.py` 拆分为 `slots.py` + `manifest.py` + `wl_patch.py`（零 Compat Shim）；将 `menu_gen.py` 生成主函数拆分为内聚子函数；QMP/GDB/QSD2 与 `QemuSession` 单向收敛至 [tools/qemu_harness.py](../tools/qemu_harness.py) 并瘦身 [tools/z52_ctl.py](../tools/z52_ctl.py)；拆分四个 C 巨石文件（`z52_lv_pipe.c` + `z52_lv_lut3d.c`、`z52_isp_mipu.c` + `z52_isp_mipu_still.c`、`photo_fx.c` + `photo_fx_kernel.c`、`nraw_opengate.c` + `nraw_menu.c` + `nraw_hooks.c`）；同步全仓减法式文档重构。

- **UI 菜单修复与 500 ms 电子快门音导入（`db92f44`，常驻零漂移）**：
  - 修复 `0x113` FSFR 列表与面板控件 UTF-16LE 绑定、面板禁用态/进度条/闪屏问题；将 UI 共享区扩至 **16 KiB**（`0x0A1659C000..0x0A1659FFFF`），文本槽上限由 24 码元扩至 **40 字符**（文件浏览 38 字符 / 980 px）；[z52_wav_io.c](../runtime/codecs/z52_wav_io.c) 与 `shutter_sound` 支持最长 **500 ms**（`<=96,064 B` `.ZSM`，96 KiB 扩展 RAM 槽，兼容旧 7,776 B 文件）。

- **USB/PTP 调试通道三项端到端性能优化（Opt 2/3/4，仅 `--profile debug`；`release` 常驻 `loader_id = 0x45d3ec03` 零漂移、无需重刷，设计见 [DEBUG_TOOLING](DEBUG_TOOLING.md)）**：
  - **Opt 2（纯 C# 二进制帧 WPD 桥）**：[wpd_bridge.py](../tools/ptp/wpd_bridge.py) 移除每包 JSON/Base64 PowerShell 循环，改为 C# `RunBinaryLoop()` + `ExecRaw()` 原生二进制流直通（`Z52WPD1\n`、直接 `Marshal.Copy`、16 MiB 帧上限、`TRANSFER_CONTEXT` `finally` 释放与 Python `Ctrl-C`/断流自动销毁）。
  - **Opt 3（2×256 KiB 异步乒乓写 + 后台预读）**：[layout.toml](../firmware/z52_c120/layout.toml) 将 `ram.patch_ext` 扩至 `768 KiB`（256 KiB 功能 + 512 KiB 双缓冲，`WL_EFFECTIVE_CODE_MAX = 1.75 MiB`，零常驻 Loader 修改）；新增 `FXP2_CAP_FS_PIPELINE`（`1<<16`）、4 态 SPSC 异步写（`0=FREE→3=FILLING→1=QUEUED→2=WRITING`，免逐块 `FETCH`）与 `FXP2_FS_OPEN_FLAG_PREFETCH`（记录 `fs_file_size` 避免越界预读，消费时再提交统计）；`sd.py` 清理前复核录像态与槽位 `mount_gen`。
  - **Opt 4（TOPPERS/FMP 即时唤醒与真实时钟节拍）**：接入原厂 `fw_tslp_tsk (0x40186F2C)` + `fw_wup_tsk (0x401870B8)` 替代 `fw_dly_tsk(2)` 轮询（每 32 次忙循环让出 1 ms 防饿死低优先级任务）；`ptp_refresh_gate()` 改用 `CNTPCT_EL0`/`CNTFRQ_EL0` 严格按 50 ms 真实时间节拍轮询 `WL.DBG`。
  - **验证**：独立对抗审查（C1/H1/H2/M1–M3/LOW 1–4 闭环）；宿主 199 项 + QEMU 两套 USB/IP E2E + **实机 Nikon Z5 II C1.20（`WL.PATCH` `399,320 B, crc32=0x4795e359`）全 4 传输模式通过**：`--wpd`（8–16 MiB `raw_push=16.36–18.74` / `e2e_push=10.46` / `crc32=34.19–35.91` / `pull=13.09–13.44 MiB/s`，写/拉提速 3.0×–5.9× / 4.3×，100 RPC `123 req/s`）、`--usb`（8 MiB `17.93 / 9.93 / 34.67 / 10.17 MiB/s`，100 RPC `99.1 req/s` +42%）、`--ssh --wpd/--usb` 与全量 62 条 `shell` 命令 + 18 个 GDB RSP 包 + 23 条 `monitor` + `Z1`/`Z2`/`D` 全过，末态零异常。

- **通用交互调试终端、标准 AArch64 GDB RSP 实时桩、6 槽硬件断点与 `tools/ptp/` 模块化（仅 `--profile debug`；`release` 常驻零漂移）**：
  - **6 槽 3 核非停机硬件执行断点（[z52_ptp_wp.c](../features/debug/ptp_debug/z52_ptp_wp.c) / [z52_vbar_vec.S](../features/debug/ptp_debug/z52_vbar_vec.S)）**：支持 `DBGBVR0..5_EL1`（`EC=0x31`）+ 无阻塞 `snap_lock` 抓取完整 31-GPR + `SP`/`ELR`/`SPSR`/`FAR`/`ESR`/`TPIDR` 命中快照（`BP_SET`/`BP_CLEAR`/`DBG_SNAP`、`ptp_debug` RAM 37 KiB）；硬拒 Loader cave、原厂 VBAR、自有 `.text.vbar` 与 `.text` 向量处理器区间。
  - **统一终端与标准 GDB RSP（[z52_ptp.py](../tools/z52_ptp.py) / [shell.py](../tools/ptp/shell.py) / [gdb_stub.py](../tools/ptp/gdb_stub.py)）**：`tools/ptp/` 拆分为 8 个单一职责模块；统一单一入口支持彩色交互 `shell`（双栏 `help`、`clear`/`cls`、`cd -`、严格缺参校验，`NO_COLOR`/非 TTY 自动纯文本）、`gdb-stub`、`-c` 批量、符号/子命令 Tab 补全、`disasm`/`dump`/`find`/`strings`/`prop`/`cat`/`cancel`、全 128 槽 `trace`（微秒延迟表 + `--json`）与 `sample status|cancel`；GDB RSP 完整支持 `target.xml`、513 线程分页与批量 TCB 上下文缓存、`Z1`/`Z2..Z4`→`T05hwbreak`/`T05watch`/`T05rwatch`/`T05awatch` 与 AArch64 `vCont;s` 非停机视图步进、`monitor probe/trace/bt/prop/sysregs/crash/log/sd/sym/disasm` 与正常/异常断连自动撤防断点/热探针（已通过真实 GNU `gdb-multiarch` 17.1 实机全量验收与 40 命令 Shell 实机回归）；同步修复 `Fxp2Client._ensure_hello()` 在 `cancel()` 先行时漏填 `session_id` 的缺陷，并以标准库 `binascii.crc_hqx` 将 `tools/selftest.py` 缩短至 ~20 s。

- **Stage 3A/3B 观测器与热探针、Stage 3C 3 核 Watchpoint、256 KiB SD I/O 与 `layout.toml` SSOT（仅 `--profile debug`；`release` 常驻零漂移）**：
  - 新增 [layout.toml](../firmware/z52_c120/layout.toml) + [layout.py](../firmware/z52_c120/layout.py) 与 `patch.py --show-layout`（全 13 区无重叠校验与静态生成 `gen/z52_memory_map_gen.h`）。
  - 新增 [features/debug/observer/](../features/debug/observer/feature.py)：Pure-RO 48 KiB EventTrace 循环环（768 条、ABA 安全停机、离线调用树与分位延迟）、有界 LiveView NV12 ROI FrameSample 与 16 路只读 RX 跳板热探针（仅 System DRAM `.text` 单条 32-bit `B/BL` 原子热插拔与断线无损还原）。
  - `ptp_debug` 拆分为 `z52_ptp_{debug,wp,fs}.c`；在 `VBAR_EL1` IRQ 入口落地基于 `config_gen`/`cpu_synced_gen[4]` 的无锁 3 核同步与 `EL1t` 解屏蔽 `SPSR.D`；新增 FXP2 256 KiB SD 流式读写与机内物理回读 CRC32（实机 S1–S6 并发压测 23,955+ Watchpoint 命中零崩溃、108.7 MB 原厂固件机内 CRC32 `34.70 MiB/s`）。

- **`VBAR_EL1` 安全访存兜底、崩溃黑匣子与 `rtos_printf` 日志流（Stage 2B，仅 `--profile debug`；`release` 常驻零漂移）**：
  - 新增 2 KiB 对齐 16 槽 `VBAR_EL1` 异常表与 8 个无栈叶探针（仅 `EC=0x25` 命中探针区间时恢复返回 `ERR_FAULT`；意外崩溃写 4 KiB 黑匣子并无损转交原厂）；新增 `debug` 专属槽 68/69（`rtos_printf_log` / `rtos_mod_log`）与 16 KiB `nofp+nosimd` 日志环；实机通过真机 Data Abort 自动恢复（`ESR=0x96000004`）与 82 模块日志流验证。

- **无密钥密文差分补丁工具链（`z52.ciphertext-patch/v1`，纯宿主工具，常驻零漂移）**：
  - 新增纯标准库 [cipher_patch.py](../z52patch/cipher_patch.py) 与零第三方依赖 CLI [z52_patcher.py](../tools/z52_patcher.py)（`inspect`/`apply`，默认保留 `.DO_NOT_FLASH`、绝不覆盖已有文件、写后强制 `fsync` + 回读校验）；[patch.py](../patch.py) 集成 `--emit-fxpatch`（仅在 `verify_package_pair` 通过后生成，严禁包含密钥、盐或未改动原厂明文）。

- **LiveView 管线仲裁、运行库五目录收口与旧遗留清理（常驻 `loader_id = 0x45d3ec03` 零漂移）**：
  - 补丁侧运行库全部归位至 `runtime/{core,services,drivers,ui,codecs}/`（根目录零 `.c/.h`），新增 `z52_str` 切断 `runtime/codecs/` 对 `runtime/ui/` 的反向依赖；新增 [lv_gen.py](../z52patch/lv_gen.py) 与 `Feature.lv_requests()` 声明式 LiveView 管线仲裁，全功能迁走驱动发布/借用/去重 API（零直访驱动控制块）。

- **声明式控件、双语渲染与 7 功能菜单全量迁移（常驻零漂移）**：
  - 新增 [ui_schema.py](../z52patch/ui_schema.py)（`PageSpec`、`Text(zh, en)`、`Choice`/`Toggle`/`Panel`/`List`/`FilePicker`/`AssetManager` 控件）、[z52_i18n.h](../runtime/ui/z52_i18n.h) 与 [z52_widgets.c](../runtime/ui/z52_widgets.c)；[z52_menu_kit.c](../runtime/ui/z52_menu_kit.c) 全量切至 `fw_text_store_utf8` + `mode=4` 与按脚本隔离字库缓存（根治 `'q'` 缺字），补齐面板主/副拨轮 `0x2C9..0x2CC` 路由并完成 7 功能 12 菜单迁移。

- **类型化设置、卡上双副本配置与加强版 8 层 ViewStack（常驻零漂移）**：
  - 新增 [settings_catalog.py](../firmware/z52_c120/settings_catalog.py)、[settings_gen.py](../z52patch/settings_gen.py) 与 [z52_settings.c](../runtime/services/z52_settings.c)（构建期全局位片冲突/退役键校验与四态解码，7 功能 11 项 SNOR 设置全量迁移）；新增 [z52_card_cfg.c](../runtime/services/z52_card_cfg.c)（`Z5CF` v1 `CFG0/CFG1.BIN` 双副本交替校验、严格绑定 `(drive, mount_gen)`、录像停写、拔卡作废）；新增 [z52_view_stack.c](../runtime/ui/z52_view_stack.c) 固定 8 层栈与事件归一化路由。

- **统一 `TargetProfile` / `BuildPlan` 与槽 43 公共 PNG 服务（常驻零漂移）**：
  - 新增 [profile.py](../firmware/z52_c120/profile.py)、[target.py](../z52patch/target.py)（含非可刷模拟目标）与唯一规划入口 [plan.py](../z52patch/plan.py)（一次规划、只读消费、`profile`/能力门禁）；新增 [png_catalog.py](../firmware/z52_c120/png_catalog.py)、[png_gen.py](../z52patch/png_gen.py) 与 [z52_png_service.c](../runtime/drivers/z52_png_service.c) 统一解耦 `log`/`log_lut`/`photo_lut` 槽 43 图标覆盖。

- **Loader v3 定稿（需重刷匹配的 `eg2270_loader.bi` 并同步替换 `SD:/Z52/WL.PATCH`）**：
  - 常驻源归位并经 `RESIDENT_LOADER_SOURCES` 显式列举与 `assert_resident_symbols_clean()` 审计；ABI v3 扩展至 128 逻辑槽单入口（多订阅在补丁 `z52_wl_entry.c` 静态分发，状态页缩至 `2,480 B`），硬强制 Pure-RO（`data=0, bss=0`）。
  - 新增 0 逻辑槽被动核心服务 `sd_mount_state`（拦截 `fw_sd_mount_set_state @ 0x4088C364` 6 处 `BL`）维护奇偶 `mount_gen[2]`，`z52_fs.c` 补齐严格 `(drive, mount_gen)` 读写与 `Q → A → B` 单卷锁定探测（保留 8.3 短名回退）；确立 `--profile release|debug` 隔离（`release = 0x45d3ec03`、`debug` 独立 `loader_id` 并在版本页标注 `[DBG]`）。

## Loader v2（已停用）

| 日期 | 提交 | `loader_id` | 结论 |
| --- | --- | --- | --- |
| 2026-12-22 | `b09cf0b` | `0x2b168337` | 53/64 槽（98 点，29,144 B）：视频自定义槽升级为单模式 17³ NEON 3D LUT（`.ZVL` v3）并根治槽 17 双重处理；修复 H.265 伪色闪烁与 SNOR Word 4/5 误写；16 槽照片/视频 LUT 与快门音机内导入升级；+128 KiB 扩展 RAM 扩容。实机通过 H.265 24/30/60/120p、N-RAW、`g11` 开关、SDR/HLG 跳过与伪色。 |
| 2026-12-21 | 工作区 | `0xccee8139` | 新增 Stage-0 槽 12/13（53 槽 / 98 点）。照片 LUT 切换为原生 Neutral（`0x03C2`）完整 `0x158` B 配方 Stage-0 临时注入与 Stage-2 曲线隔离（实机验证切云创滤镜零串色）；纳入 [nx-jpeg](../tools/nx-jpeg/README.md)；取消 WL Flat 试验方案。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 完成照片柔光与胶片颗粒（`photo_fx`）：新增独立菜单与 Assist 下方 OSD 徽标；采用原厂 6 缓冲保留帧 `+0xA60` 路径 + 16 像素 NEON 叠加内核，实机 LCD/EVF 无闪烁；HSFC+ C15/C30 下自动旁路预览/徽标/JPEG；新增 SNOR Word 3（`0x0F2C`）持久化。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 新增 Still MIPU 槽 3/4/7/9（51 槽 / 95 点）。`z52_isp_mipu` 支持静照 `MIPU`（`0x15100000`）2A 硬件调色与 4 档强度菜单，移除旧 JPEG CPU 查表，实机单拍/连拍/预拍通过。 |
| 2026-12-19 | `5922707` | `0x4aef27e1` | 新增 HUD 槽 43/44/63；`False color` 与 `Video Log LUT` 移至视频菜单首屏；HUD 统一显示 `6.0K`/`4.0K` OpenGate 图标、`S·LOG3`/`LOG3G10` 与 `(FC)`/`(LUT)` 徽标；修复首次进菜单标题空白（[P-UI-04](PITFALLS.md#p-ui-04-首次进入菜单时标题空白)）。 |
| 2026-12-18 | `0df1cbc` | `0x4aef27e1` | `raw_precapture` 并入 `full` 预设。 |
| 2026-12-18 | `1d5e951` | `0x04154f3f` | Loader 改为等待原厂 SD 初始化完成标志（[P-LDR-04](PITFALLS.md#p-ldr-04-首次加载时的-sd-探测)）；修复快速关开机释放模式栏不弹与视频预设回退（[P-PWR-02](PITFALLS.md#p-pwr-02-快速关开机后释放模式栏不弹)、[P-PWR-03](PITFALLS.md#p-pwr-03-关机后视频预设回退)）。 |
| 2026-12-18 | `ea8cc92` | `0x14610660` | 新增 UI/HUD 槽 37–42（44 槽 / 82 点），C15/C30 下解锁 `0x01A` 画质行与 `0x02D` 三项选择。 |
| 2026-12-18 | `e1cbf83` | `0xf8804223` | 修复 RAW 预拍拍后卡死（[P-STILL-01](PITFALLS.md#p-still-01-raw-预拍拍后卡死且无文件)）；增加 `NO_FILE`/`READ_ERR` 有界重试，LUT 关闭时启动不探测 SD。 |
| 2026-12-18 | `6f59a03..937519c` | `0x325d8374` | 确立 Loader v2（ABI v2、稀疏逻辑槽 38/73、`b_cond_skip`、结构化 manifest 与原子发布），实现 `runtime/z52_still` 与 `raw_precapture`，清除全部 v1 兼容代码；技术细节见[静照专题](reference/STILL_CAPTURE.md)。 |

## v1 时代（已停用）

ABI v1 每物理点占一槽（上限 64），以下 ID 均不可用于现行 Loader：

| 日期 | `loader_id` | 里程碑 |
| --- | --- | --- |
| 2026-12-17 | `0x2bad793d` | 63/64 槽：确立常驻零策略边界（槽 19/62 回归通用），Multi-Log 实机 40 色 ΔE00 校准（见[ISP 专题](reference/ISP_COLOR.md#视频录制曲线)），修复 LUT 锁清零（[P-CLR-03](PITFALLS.md#p-clr-03-lut-槽全显示-empty)）与电子快门无声（[P-AUD-01](PITFALLS.md#p-aud-01-电子快门无声)），补发 N-RAW 同尺寸换画幅取景重建。 |
| 2026-12-17 | `0x66fbc9fa` | 53 槽版：确立三引擎分工（照片 `MIPU_LV`、视频监看 DISP、伪色 WB 别名）。 |
| 2026-12-16 | `0x1867c68e` | 18 槽初版：跑通“常驻 Loader + SD 卡 `WL.PATCH`”动态加载架构。 |
