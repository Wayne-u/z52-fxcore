# FXCore 固件框架开发规范（当前目标：Z5 II C1.20）

适用于整个仓库。开始前先确认目标与构建档案（`debug` / `release`，当前开发阶段未指定时默认生成 `--profile debug` 产物）。详细设计与接口查[架构](docs/ARCHITECTURE.md)、[功能状态](docs/FEATURE_STATUS.md)、[UI 开发指南](docs/UI_DEV_GUIDE.md)、[调试工具链](docs/DEBUG_TOOLING.md)、[测试指南](docs/TESTING.md)和[变更记录](docs/CHANGELOG.md)。

**区分设计、实现和验证，坚持文档即事实。** 计划文档只描述目标；当前接口查源码，产物身份与资源占用查同版 manifest，实机能力查验证记录，不把未落地的计划或 QEMU 仿真结果当成实机已验证事实。目录、架构或接口变更须同步做**减法式文档重构**（直接删改过期描述与旧路径以对齐源码事实，禁止仅在末尾追加冲突补丁）。

## 安全、兼容性与档案隔离

- **原厂只读与完整校验**：`local/{origin_bin,unpacked_z52,keys_backup}/` 只读（`local/` 全目录不上传）。用 `z52patch.image.Image` 操作副本，不手算偏移；保留原值检查、写入窗口与 `verify_package_pair`，禁止放宽校验或随意改动 `z52patch/{crypto,package,verify}.py`。
- **发布与无密钥分发安全**：默认输出保留 `.DO_NOT_FLASH`；刷写前须确认目标、配套产物、回退方案及用户授权。`.fxpatch` 仅在 `verify_package_pair` 通过后生成，严禁包含密钥、`salt_8b` 或未改动原厂明文；`tools/z52_patcher.py` 保持纯标准库零第三方依赖、绝不覆盖已有文件、写后强制 `fsync` + 整文件回读校验。
- **Loader 极简与透传边界**：常驻 Loader（ABI v3）只做门控、校验、加载、被动跳板与通用服务，策略逻辑全部放在 `WL.PATCH`（检查 `assert_resident_symbols_clean`）。无卡、缺文件、`WL.SKIP`、校验/ID/ABI 不符或初始化失败时必须 100% 透传原厂（保留 FAT32 短名回退）。
- **FXCore 唯一维护、内部零旧债与档案隔离**：
  - **外部边界**：只维护当前 FXCore 架构与冻结常驻 ABI v3，不维护旧外部 ABI、旧清单或历史配置迁移；未知卡上格式不得误读或自动清空，保留原厂设置与卡上源文件。`--profile release|debug`（CLI 默认 `release`；当前开发阶段生成固件未指定时默认使用 `--profile debug`）共享核心框架，但独立 `loader_id`；`release` 拒绝 `debug_only` 功能及 `debug` 清单，且须严守 **`release` 常驻逐字节零漂移**。
  - **内部断代瘦身（零向后兼容）**：在不触碰已冻结常驻（ABI v3）与原厂安全边界的前提下，仓库内部演进**无需兼容旧内部架构、过渡接口、历史 TOML 过渡字段或旧 RAM 拼装结构**；调整内部接口、内存模型或目录时直接穿透修改全部调用点并物理删除死代码，严禁保留 Compat Shim / Wrapper、通配 re-export、一行转发包装、双轨解析或注释废弃代码。
- **常驻冻结与回退**：`release` 与 `debug` 常驻（ABI v3）均已冻结（当前 `loader_id` 见同版 `manifest.json` 或 [CHANGELOG](docs/CHANGELOG.md)），常规迭代只更新 `WL.PATCH`、免重刷 `.bi`。修改常驻或超出已批准范围新增常驻挂点前，须先列出缺口、原厂调用证据、资源成本、失败路径与重刷影响并获确认。ABI 或 `loader_id` 变化时须明示需重刷匹配的 `eg2270_loader.bi` 并同步替换 `WL.PATCH`（`WL.SKIP` 不能撤销常驻刷写；静态单包无 `WL.SKIP`，回退须重刷）。

## 代码归属、目录边界与架构红线

| 位置 | 职责 |
| --- | --- |
| `firmware/<target>/` | 目标单一事实源（`layout.toml`、`symbols.py`、`loader_slots.py`、`*_catalog.py`、`*_addrs.h`、`fw_platform_backend.h`）：符号、原值、纯硬件 MMIO/位域、跨平台底层后端、页布局、槽表与 RAM/资源预算 |
| `z52patch/`、`tools/` | `target.py`（唯一目标加载入口）、`plan.py`、`linker.py`、`slots.py`、`manifest.py`、`wl_patch.py`、`menu_gen.py`、镜像、`.fxpatch`；`tools/qemu_harness.py`（QMP/GDB/QSD2 唯一底座）、`tools/z52_ctl.py` 与 `tools/ptp/`（按协议/传输/WPD/SD/RTOS/分析/Shell/GDB 分离） |
| `runtime/{core,services,drivers,ui,codecs}/` | 常驻核心、文件/设置/卡配/字符串服务、硬件驱动与平台适配/仲裁、ViewStack/声明式控件、按需编解码 |
| `features/<domain>/<name>/` | 业务功能声明、算法、页面、设置与恢复（调试与观测统一隔离在 `features/debug/`） |

- **分层与多目标硬约束**：
  1. `runtime/` 根目录零 `.c/.h`，不建 `runtime/debug/`，`debug` 代码严禁混入常驻或通用运行时核心；
  2. `runtime/codecs/` 与底层服务禁反向依赖 UI 层（`runtime/ui/`）；
  3. `features/` 禁跨功能包含、禁直访驱动私有块、禁写裸 ROM/MMIO 地址；
  4. 机型、固件版本与平台特定偏移/魔术地址/内存假设须收敛于 `firmware/<target>/` 与极薄底层适配层；**非 `z52patch/target.py` 严禁直接导入 `firmware.<target>`**（由 `tests/test_architecture_audit.py` 硬拦截），`patch.py` 与 `tools/z52_ptp.py` 统一经 `--target <id>` + `load_target()` 注入 `TargetProfile`。
- **目录演进与搬迁纪律**：公开 CLI 入口（`patch.py`、`tools/z52_ptp.py`、`tools/z52_patcher.py`、`tools/selftest.py`、`tools/check_docs.py`）与卡上文件名契约（`WL.PATCH`/`WL.SKIP`/`WL.DBG`）保持稳定；顶层目录或包重命名须先论证 ROI 并获批准。常驻源须显式按路径列举；**“纯路径搬迁/物理拆分”与“内部行为改写”必须分开提交**，严禁引入 `__FILE__`/`__BASE_FILE__` 等路径宏污染常驻只读段，结构变更后同步更新本文件、架构审计测试与 `docs/`。
- **单一事实源与规划生成解耦**：维持 `firmware/<target>/ → TargetProfile → emit_target_headers() / 只读 BuildPlan → RamAllocator / 生成物` 的单向无冗余链路。纯静态目标数据与 RAM 预算只定义一次，由 `emit_target_headers()` 统一生成 `gen/z52_{memory_map,fw_addrs}_gen.h`（消灭 `.py`/`.h` 双写，也不将复杂逻辑硬塞进 TOML 造 DSL）；生成器不得二次分配、重排或夹带旧拼装；只改声明与生成源，不手改生成物。模拟目标禁止输出可刷包。
- **文件粒度与克制抽象（减法反膨胀）**：保持单文件高内聚与精简体量，大 C 模块按核心/挂点/内核/菜单拆 TU，宿主工具按传输/协议/命令拆薄，避免回退成超长巨石文件。优先使用纯函数、静态表与已有服务，不为假设需求或“表面解耦”引入动态分配、消息总线、运行时插件注册及空壳抽象。

## ROM、内存与硬件

- **ROM 核实与挂点**：反汇编使用带可执行节的 ELF64 `ET_EXEC`（不向 `llvm-objdump-21` 传 `-b binary` / `--adjust-vma`），核实调用点、原指令、寄存器/栈存活与并发上下文。单入口 128 槽按调用类型选用 `bl`/`b_call`/`b_tail_regs`/`b_cond_skip`，挂点声明统一经 `TargetProfile.make_hook()`，before-only 禁挂 after；修改出参须配对捕获并释放，激活前完成全部可失败检查，失败彻底回滚原厂表。
- **非驻留公共原语收敛**：非驻留公共能力统一经 `z52_rtos.h`（严格限定任务上下文，禁在真硬件 ISR 调 `wup_tsk` 或阻塞原语）、`z52_mem.h`、`z52_cam_state.h`、`z52_imb.h`、`z52_osd_badge.h`、`z52_crc32.h` 访问，禁再手填 `T_CTSK`、写裸 `dmb ish*`、直读状态裸地址或复制 CRC32。
- **Pure-RO 与 RAM 分区**：`runtime/` 与 `features/` 严禁可写 `.data`/`.bss`/`.data.rel.ro`、堆分配及 libc/libm，最终补丁必须 `data=0 B, bss=0 B`。全部可变状态（含自建 RTOS 任务栈）须经 `BuildPlan` + `RamAllocator` 确定性分配并以 `_Static_assert` 校验大小与对齐；**严禁编写 RAM 回退偏移宏（缺 `z52_ram_slots.h` 必须 `#error`）**，不得侵占驱动/Loader/UI 保留区或保留未引用的历史 RAM 字段。
- **LiveView 与视频/静照边界**：经 `Feature.lv_requests()` 与驱动发布/借用/去重 API 仲裁（同阶段同缓冲至多一写者，只读不越期持有指针），DMA 经可缓存别名并做好 cache invalidate/clean。槽 53 激活时槽 17 禁重复处理像素；不新增 CPU 视频 LUT 路径，不绕过驱动直写 LUT 指针；涉及原厂几何/缩放改写优先采用投影式只读包装，首错锁存即回退原厂。N-RAW FX OpenGate 禁止把 6K 行改指 4K，代理限制见[视频专题](docs/reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法)。

## 设置与界面

- **设置与卡上配置**：功能通过 `Feature.settings()` 声明键与存储，SNOR 宿主项保留原厂低位、掩码更新与校验，全量禁位重叠（SNOR 余量紧张时，非高频开关优先使用 `storage="card"`）。卡上配置绑定补丁来源卷与本次挂载代次，双副本交替校验并回读确认；录制中、拔卡或换卡立即停止并作废脏态，绝不跨卡写入。
- **声明式菜单与双语**：扩展菜单统一走 `PageSpec` + 声明式控件 + ViewStack（细则见[UI 开发指南](docs/UI_DEV_GUIDE.md)），原生适配器独占视口、事件与重绘。简中/英文随语言切换、其余回退英文，仅在 UI 任务更新字库缓存；输入只向栈顶分发并校验代次，暖唤醒或换卡作废过期事件。

## 调试、PTP 与观测红线（仅 `--profile debug`）

- 全部调试挂点、USB/PTP 协议、异常兜底/黑匣子、原厂日志流、观测器与热探针严格限定 `debug_only` 与 `debug` 槽位，对 `release` 零代码零影响；内部保持协议、访存/VBAR、USB、SD、观测与宿主模块清晰边界。
- 受卡上开关文件（8.3 短名合规，如 `Z52/WL.DBG`）门控；连接默认只读，写内存与原生调用须按会话显式解锁并在断线时自动归只读；**硬禁止任何 NOR Flash 写操作**。
- 内存读写须先验证地址映射并按显式宽度对齐访问；热探针仅允许在已核验位于系统 DRAM 的 `.text` 单条 32-bit 分支指令上原子修改、正确维护指令/数据缓存并支持无损还原；硬件断点/观察点（`DBGBVR0..5`/`DBGWVR0..3`）禁止覆盖 Loader cave、原厂/自有 VBAR 与 `ptp_debug` 自用 RAM。
- USB 回调只做入队与回包，长任务/轮询走独立后台任务（不依赖仅 LiveView 运行的 tick）；禁止真机全停机单步调试（真机仅用非停机快照，全停机单步由 QEMU + GDB 承担）。
- **实机调试入口与重载纪律**：统一使用 `tools/z52_ptp.py [--target <id>] --wpd|--usb|--usbip|--ssh`（交互 `shell`、`gdb-stub`、`-c` 批量，禁回退手写裸脚本）；经 `push-patch` 更新 `WL.PATCH` 后无需拔 USB 线，直接**关机等 5～10 秒彻底断开 → 开机进入 LiveView 等 2～3 秒**即可触发 `early_boot_remap` 自动重载（快速关开机触发热恢复或未进 LiveView 才会沿用旧补丁/报 `0x2005`）。

## 验证、对抗评审与交付

| 改动 | 必跑验证 |
| --- | --- |
| 仅文档 | `python3 tools/check_docs.py` |
| 功能、公共层、目录结构、构建器或 `.fxpatch` | 按需补高信噪比宿主单测，`PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py`，核对单功能与 `full`、Pure-RO、分层审计、配对与 `.fxpatch` 往返/零密钥泄漏；涉机身行为补无头 QEMU |
| Loader / 跳板 / 常驻路径搬迁 / 激活流程 | 补原值、寄存器、阶段、失败与回退用例（无卡/缺文件/短名/`WL.SKIP`/坏 CRC/错 ABI·ID/冷启/暖唤醒），核对 `release` 常驻二进制与 `loader_id` 逐字节零漂移 |
| `debug` 档 PTP / 异常兜底 / 观测器 | 宿主协议与 `release` 零漂移回归；无头 QEMU 经 USB/IP 端到端验门控、读写解锁、断线撤销、异常恢复与热探针还原；关键节点实机验 USB 连通、硬件熔丝、`gdb-stub`/断点/热探针断开自动归零与末态洁净 |
| 菜单、设置、RAM 布局重塑或帧管线 | 验输入、返回、双语、持久化失败、模式切换与旁路；关键节点实机验触控、物理卡双副本与重启/暖唤醒、成片、帧序、带宽与散热 |

- **独立对抗评审门禁**：架构重构、目录调整或大文件拆薄收口时，须以独立挑刺视角出具 4 项实证：① 重构前后体量对比（总行数、最大单文件行数、无新增空壳转发文件）；② 已删旧接口/废弃字段全仓零残留检索；③ Pure-RO（`data=0 B, bss=0 B`）、`assert_resident_symbols_clean` 与常驻 SHA-256/`loader_id` 零漂移比对；④ 无借全局块伪解耦或目标硬编码泄漏。
- **关键节点实机门禁（人工闭环）**：纯路径搬迁、文件拆分或宿主侧重构若板上产物二进制逐字节未变，免除实机验证；仅在跨越 QEMU 仿真盲区的关键里程碑暂停推进，输出极简《实机快验交接单》：① 待测产物路径（保留 `.DO_NOT_FLASH`）与配套 manifest；② 常驻是否零漂移（明确免重刷 `.bi`）；③ 优先使用 `tools/z52_ptp.py` `push-patch` 推送（提醒**推完关机等 5～10 秒彻底断开 → 开机进入 LiveView 等 2～3 秒**，免拔线）及拷卡备选；④ 3～5 项真机盲区核验步骤与 `WL.SKIP` 回退方式。
- **测试底座与 QEMU 纪律**：宿主 C 单测统一复用 `tests/helpers.py::compile_and_run_host_c`（禁止手写裸 `clang` 或 mock `z52_ram_slots.h`）；QEMU QMP/GDB/QSD2 与 `QemuSession` 统一归口 `tools/qemu_harness.py`。按真实行为保留高信噪比回归测试（宿主单测只测纯算法、容器/编解码、安全红线、ROM 字节/元数据契约与 Pure-RO；禁写重构墓碑 grep、禁堆砌空壳桩强行在 x86 跑强硬件/RTOS 业务 `.c`、禁多文件重复硬编码同一基线如 `loader_id`），禁止删有效断言、吞错或伪造结果；QEMU 操作遵循[测试指南](docs/TESTING.md#按状态导航和截图)（单连接 + 同版 manifest、GDB 写后即 `cont`、核对状态后再操作、超时先查诊断不盲发）。
- **交付口径与文档同步**：**分开报告宿主、QEMU、实机结果**（QEMU 桩不代表真实落盘、成片或性能；未实机确认项诚实标注“宿主/QEMU 已验，待实机确认”），写明未验项、产物清单、是否需重刷及回退方式，并按[文档归属规则](docs/README.md#信息写在哪里)同步删旧更新受影响文档并通过 `python3 tools/check_docs.py`。