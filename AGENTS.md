# FXCore 固件框架开发规范（当前目标：Z5 II C1.20）

适用于整个仓库。开始前先确认目标与构建档案（`--profile release|debug`，CLI 默认 `release`，当前开发阶段未指定时默认生成 `--profile debug` 产物）。详细设计与接口查[架构](docs/ARCHITECTURE.md)、[功能状态](docs/FEATURE_STATUS.md)、[UI 开发指南](docs/UI_DEV_GUIDE.md)、[调试工具链](docs/DEBUG_TOOLING.md)、[测试指南](docs/TESTING.md)和[变更记录](docs/CHANGELOG.md)。

**区分设计、实现和验证，坚持文档即事实。** 计划文档只描述目标；当前接口查源码，产物身份与资源占用查同版 manifest，实机能力查验证记录，不把未落地的计划或 QEMU 仿真结果当成实机已验证事实。结构或接口变更须同步减法更新文档对齐源码，禁仅在末尾追加冲突补丁。

## 安全、兼容性与档案隔离

- **原厂只读与完整校验**：`local/{origin_bin,unpacked_z52,keys_backup}/` 只读（`local/` 全目录不上传）。用 `z52patch.image.Image` 操作副本，不手算偏移；保留原值检查、写入窗口与 `verify_package_pair`，禁止放宽校验或破坏 `z52patch/{crypto,package,verify}.py` 不变量。
- **发布与无密钥分发安全**：默认输出保留 `.DO_NOT_FLASH`；刷写前须确认目标、配套产物、回退方案及用户授权。`.fxpatch` 仅在 `verify_package_pair` 通过后生成，严禁包含密钥、`salt_8b` 或未改动原厂明文；`tools/z52_patcher.py` 保持纯标准库零第三方依赖、绝不覆盖已有文件、写后强制 `fsync` + 整文件回读校验。
- **Loader 极简与透传边界**：常驻 Loader（ABI v3）只做门控、校验、加载、被动跳板与通用服务，策略逻辑全放 `WL.PATCH`（过 `assert_resident_symbols_clean`）。无卡、缺文件、`WL.SKIP`、校验/ID/ABI 不符或初始化失败时必须 100% 透传原厂（保留 FAT32 短名回退）。
- **外部兼容与档案隔离**：只维护当前 FXCore 与冻结 ABI v3，不维护旧外部 ABI、旧清单或历史配置迁移；未知卡上格式不得误读或自动清空，保留原厂设置与卡上源文件。`release` 与 `debug` 独立 `loader_id`；`release` 拒绝 `debug_only` 与 `debug` 清单，严守 **`release` 常驻逐字节零漂移**。
- **常驻冻结与回退**：`release` 与 `debug` 常驻均已冻结（当前 `loader_id` 查同版 `manifest.json` 或 [CHANGELOG](docs/CHANGELOG.md)），常规迭代只更 `WL.PATCH`、免重刷 `.bi`。修改常驻或超范围新增常驻挂点前，须先列明缺口、原厂调用证据、资源成本、失败路径与重刷影响并获确认。ABI 或 `loader_id` 变化须明示重刷匹配的 `eg2270_loader.bi` 并同步替换 `WL.PATCH`（`WL.SKIP` 不可撤销常驻刷写；静态单包无 `WL.SKIP`，回退须重刷）。

## 代码归属、目录边界与架构红线

| 位置 | 职责 |
| --- | --- |
| `firmware/<target>/` | 目标单一事实源（`layout.toml`、`symbols.py`、`loader_slots.py`、`*_addrs.h`、`fw_platform_backend.h`）：符号、原值、MMIO、跨平台后端、页布局、槽表与 RAM 预算 |
| `z52patch/`、`tools/` | `target.py`（唯一目标加载入口）、规划/链接/槽表/清单/补丁/菜单生成与 `.fxpatch`；`tools/qemu_harness.py`、`tools/z52_ctl.py`、`tools/ptp/` |
| `runtime/{core,services,drivers,ui,codecs}/` | 常驻核心、文件/设置/卡配/字符串服务、硬件驱动与仲裁、ViewStack/声明式控件、按需编解码 |
| `features/<domain>/<name>/` | 业务功能声明、算法、页面、设置与恢复（调试与观测统一隔离在 `features/debug/`） |

- **分层与多目标硬约束**：
  1. `runtime/` 根目录零 `.c/.h`，不建 `runtime/debug/`，`debug` 代码严禁混入常驻或通用运行时核心；
  2. `runtime/codecs/` 与底层服务禁反向依赖 UI 层（`runtime/ui/`）；
  3. `features/` 禁跨功能包含、禁直访驱动私有块、禁写裸 ROM/MMIO 地址；
  4. 机型与平台特定偏移/魔术地址/内存假设须收敛于 `firmware/<target>/` 与极薄适配层；**非 `z52patch/target.py` 严禁直接导入 `firmware.<target>`**，`patch.py` 与 `tools/z52_ptp.py` 统一经 `--target <id>` + `load_target()` 注入 `TargetProfile`。
- **目录稳定与常驻搬迁纪律**：公开 CLI 入口（`patch.py`、`tools/{z52_ptp,z52_patcher,selftest,check_docs}.py`）与卡上文件名契约（`WL.PATCH`/`WL.SKIP`/`WL.DBG`）保持稳定；顶层目录或包重命名须先确认。常驻源须显式按路径列举，禁引入 `__FILE__`/`__BASE_FILE__` 污染常驻只读段；常驻源码搬迁须与行为改写分开验证（非驻留代码建议分离）。
- **单一事实源与规划生成解耦**：维持 `firmware/<target>/ → TargetProfile → emit_target_headers() / 只读 BuildPlan → RamAllocator / 生成物` 单向链路；静态目标数据与 RAM 预算只定义一次，统一生成 `gen/z52_{memory_map,fw_addrs}_gen.h`，生成器禁二次分配或重排，不手改生成物。模拟目标禁止输出可刷包。
- **内部零旧债与克制抽象**：不触碰冻结常驻与原厂安全边界的前提下，内部演进不背历史兼容包袱——改接口/布局时直接更新调用点并物理删死代码，禁留 Compat Shim、通配 re-export、双轨解析或注释废弃代码。保持单文件高内聚精简，优先纯函数、静态表与已有服务，不引入动态分配、消息总线或运行时插件注册等过度抽象。

## ROM、内存与硬件

- **ROM 核实与挂点**：反汇编用带可执行节的 ELF64 `ET_EXEC`（禁向 `llvm-objdump-21` 传 `-b binary` / `--adjust-vma`），核实调用点、原指令、寄存器/栈存活与并发上下文。128 槽按调用类型选 `bl`/`b_call`/`b_tail_regs`/`b_cond_skip`，挂点声明经 `TargetProfile.make_hook()`，before-only 禁挂 after；改出参须配对捕获并释放，激活前完成可失败检查，失败彻底回滚原厂表。
- **非驻留公共原语**：优先复用 `runtime/` 公共原语（`z52_rtos.h`、`z52_mem.h`、`z52_cam_state.h`、`z52_imb.h`、`z52_osd_badge.h`、`z52_crc32.h`），避免重复实现与直读状态裸地址；**真硬件 ISR 中严禁调用 `wup_tsk` 或任何阻塞原语**。
- **Pure-RO 与 RAM 分区**：`runtime/` 与 `features/` 严禁可写 `.data`/`.bss`/`.data.rel.ro`、堆分配及 libc/libm，最终补丁必须 `data=0 B, bss=0 B`。全部可变状态（含自建 RTOS 任务栈）须经 `BuildPlan` + `RamAllocator` 确定性分配并以 `_Static_assert` 校验大小与对齐；**严禁编写 RAM 回退偏移宏（缺 `z52_ram_slots.h` 必须 `#error`）**，不得侵占驱动/Loader/UI 保留区或保留未引用的历史 RAM 字段。
- **LiveView 与视频/静照边界**：经 `Feature.lv_requests()` 与驱动发布/借用/去重 API 仲裁（同阶段同缓冲至多一写者，只读不越期持有指针），DMA 经可缓存别名并做好 cache invalidate/clean。槽 53 激活时槽 17 禁重复处理像素；不新增 CPU 视频 LUT 路径，不绕过驱动直写 LUT 指针；原厂几何/缩放改写优先采用投影式只读包装，首错锁存即回退原厂。N-RAW FX OpenGate 禁止把 6K 行改指 4K，代理限制见[视频专题](docs/reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法)。

## 设置与界面

- **设置与卡上配置**：经 `Feature.settings()` 声明键与存储，SNOR 宿主项保留原厂低位、掩码更新与校验，全量禁位重叠（SNOR 紧张时非高频开关优先 `storage="card"`）。卡上配置绑定补丁来源卷与挂载代次，双副本交替校验并回读确认；录制中、拔卡或换卡立即停止并作废脏态，绝不跨卡写入。
- **声明式菜单与双语**：扩展菜单统一走 `PageSpec` + 声明式控件 + ViewStack（见[UI 开发指南](docs/UI_DEV_GUIDE.md)），原生适配器独占视口、事件与重绘。简中/英文随语言切换、其余回退英文，仅在 UI 任务更新字库缓存；输入只向栈顶分发并校验代次，暖唤醒或换卡作废过期事件。

## 调试、PTP 与观测红线（仅 `--profile debug`）

- 全部调试挂点、USB/PTP 协议、异常黑匣子、原厂日志流、观测器与热探针严格限定 `debug_only` 与 `debug` 槽位，对 `release` 零代码零影响。
- 受卡上 8.3 文件（`Z52/WL.DBG`）门控；连接默认只读，写内存/原生调用/写 SD/设断点须按会话显式解锁，断线自动复锁并撤防；**硬禁止任何 NOR Flash 写操作**；禁真机全停机单步（真机仅非停机快照，全停机单步由 QEMU + GDB 承担）。
- 内存读写须验地址映射并按宽对齐，热探针与硬件断点/观察点禁覆 Loader cave、原厂/自有 VBAR 与 `ptp_debug` 自用 RAM；实机调试与推包统一经 `tools/z52_ptp.py`（操作流程、重载步骤与命令细则见[调试工具链](docs/DEBUG_TOOLING.md)及 `z52-debug` 技能）。

## 验证与交付

| 改动 | 必跑验证 |
| --- | --- |
| 仅文档 | `python3 tools/check_docs.py` |
| 功能、公共层、结构、构建器或 `.fxpatch` | 按需补高信噪比宿主单测，`PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py`，核对单功能与 `full`、Pure-RO、分层审计、配对与 `.fxpatch` 往返/零密钥；涉机身行为补无头 QEMU |
| Loader / 跳板 / 常驻搬迁 / 激活流程 | 补原值、寄存器、阶段、失败与回退用例（无卡/缺文件/短名/`WL.SKIP`/坏 CRC/错 ABI·ID/冷启/暖唤醒），核对 `release` 常驻与 `loader_id` 逐字节零漂移 |
| `debug` 档 PTP / 异常兜底 / 观测器 | 宿主协议与 `release` 零漂移回归；无头 QEMU 经 USB/IP 验门控、读写解锁、断线撤销、异常恢复与热探针还原；关键节点实机验连通、熔丝与断开自动归零 |
| 菜单、设置、RAM 布局或帧管线 | 验输入、返回、双语、持久化失败、模式切换与旁路；关键节点实机验触控、双副本落盘与暖唤醒、成片、帧序、带宽与散热 |

- **重构收口核对**：架构重构、目录调整或大文件拆分收口时核实 4 项底线：旧接口/废弃字段零残留、无新增空壳转发与目标硬编码泄漏、Pure-RO 与 `assert_resident_symbols_clean` 通过、常驻 SHA-256/`loader_id` 零漂移。
- **测试底座与 QEMU 纪律**：宿主 C 单测复用 `tests/helpers.py::compile_and_run_host_c`（禁手写裸 `clang` 或 mock `z52_ram_slots.h`），聚焦纯算法、编解码、安全红线、ROM/元数据契约与 Pure-RO，不堆空壳桩在 x86 强跑强硬件/RTOS 代码；禁删有效断言、吞错或伪造结果。QEMU 统一经 `tools/qemu_harness.py`，遵循[测试指南](docs/TESTING.md#按状态导航和截图)及 `z52-qemu` 技能。
- **交付口径与实机闭环**：**分开报告宿主、QEMU、实机结果**（未实机确认项标明“宿主/QEMU 已验，待实机确认”），写明未验项、产物路径（保留 `.DO_NOT_FLASH`）、是否免重刷及 `WL.SKIP` 回退方式；纯搬迁/宿主重构若板上产物逐字节未变免实机验证，跨越真机盲区的关键节点一并给出 3～5 项核验点与 `push-patch` 推送提示。同步按[文档归属规则](docs/README.md#信息写在哪里)更新受影响文档并通过 `python3 tools/check_docs.py`。
