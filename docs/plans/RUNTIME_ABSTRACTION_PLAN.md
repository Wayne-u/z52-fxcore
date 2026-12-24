# FXCore 跨平台（EXPEED 6/7）核心原语抽象与收口方案

> **文档性质**：实施计划（目标方案，非当前已落地事实）。每完成一个阶段须同步更新本页第 4 节状态表；涉及对外架构、规范与变更记录的文档须严格按各阶段要求同步更新并通过 `python3 tools/check_docs.py`。

## 0. 全局红线与范围边界

### 必须严守的硬红线
1. **常驻零漂移（免重刷 `.bi`）**：严禁修改 `RESIDENT_LOADER_SOURCES` 中 6 个常驻 `.c`、[runtime/services/z52_fs.h](../../runtime/services/z52_fs.h)（必须原样保留 `z52_fs_is_recording_active()`，因常驻 `z52_fs.c:550` 依赖它）、[runtime/drivers/z52_osd.h](../../runtime/drivers/z52_osd.h)、ABI v3 定义及 `z52_wl_entry.c` 生成模板中的 `"dmb ishst"`。每阶段必须比对 `build/loader_{release,debug}/loader_manifest.json` 的 `pre_backfill_sha256` 与 `loader_id` 逐字节零漂移。
2. **Pure-RO 与确定性内存**：`runtime/` 与 `features/` 严禁 `.data` / `.bss` / `.data.rel.ro`、堆分配及 libc/libm，最终补丁必须满足 `data=0 B, bss=0 B`；任务控制块、栈、徽标状态一律走 `BuildPlan` + `RamAllocator` + `_Static_assert`。
3. **跨平台（E6/E7）边界**：公开跨平台 API 签名禁写死 64 位地址类型，统一使用 `void *`、`uintptr_t`、`z52_pa_t`、`z52_irq_flags_t`；架构/RTOS/Cache 差异全部收敛在 `firmware/<target>/fw_platform_backend.h`；非 [z52patch/target.py](../../z52patch/target.py) 严禁直接导入 `firmware.<target>`。
4. **内部零旧债（无 Compat Shim）**：除冻结常驻依赖项外，直接穿透替换全部调用点并物理删除冗余包装、重复宏与测试 hack，不留一行转发壳。
5. **不越权改调度行为**：Phase 1 迁移 `live_photo` / `ptp_debug` 时仅做等价替换（任务创建、休眠、屏障、状态读取），**严禁顺手改动已有任务的休眠/唤醒节奏或取消抢占逻辑**。

### 明确不做清单（防范围膨胀）
- **不做** `z52_arena.h` 临时分配器，**不开放** `fw_heap_alloc` 给业务层。
- **不做**原厂 RTOS 内核信号量/互斥锁/消息队列封装（避免暖唤醒句柄泄漏与跨机型逆向负担）。
- **不做**运行时事件总线、插件注册表或通用 IMB 抢占回调总线。
- **不暴露** `fw_mig_tsk` 到通用 RTOS 头（受 [PITFALLS.md `P-DBG-01`](../PITFALLS.md#p-dbg-01-expeed-7-三核-watchpoint-不同步且原厂任务不触发) 限制）。
- **不提前抽象** ISP / Sensor / OpenGate / Wave5 / Audio 跨机型硬件 HAL。

### 提交计划与工作区洁净门禁（共 3 次核心提交）
- **开工前置检查**：每阶段动手前先执行 `git status -s`；除 Phase 1 允许存在未提交的本计划文档（或建议先单独提交本计划）外，**Phase 2 / Phase 3 开工前工作区必须完全干净**。
- **分阶段原子提交（每阶段门禁全绿后再提交，不跨阶段混提）**：
  1. **Commit 1（Phase 1 收口）**：`refactor(runtime): add E6/E7 backend, z52_rtos, z52_cam_state and harden z52_mem`
  2. **Commit 2（Phase 2 收口）**：`refactor(runtime,build): add make_hook, z52_imb, z52_osd_badge and unified z52_crc32`
  3. **Commit 3（Phase 3 收口）**：`docs(fxcore): finalize runtime abstraction review and sync AGENTS/docs`（若对抗评审发现代码微调，可先单独提交修复再提交文档同步）
  4. **（实机快验后可选 Commit 4）**：`docs(changelog): mark runtime abstraction verified on hardware`（回写实机结果并移除或归档本计划文档）
- **暂存与收口纪律**：按具体文件路径 `git add`（严禁误提交 `build/`、`local/` 或临时产物）；第 4 节状态表在该阶段提交前同步回填一并入库，提交后立即核对 `git status -s` 为空（不留任何未提交脏文件）。

### 测试克制原则（不留一次性垃圾测试）
- **长期单测只保留纯算法、安全红线与构建契约**：本次仅新增 3 项高信噪比长期测试——`z52_mem_copy64`（`4 mod 8` `-O2` 严格别名）、`z52_crc32`（流式一致性）、`TargetProfile.make_hook()`（4 种挂点契约）。
- **不写死一次性测试与重型空壳桩**：禁止为本次重构新增“重构墓碑 grep 测试”；禁止堆砌重型 x86 RTOS/OSD 空壳桩强行模拟真机行为（重构过程中若需临时对照核验，跑完即删、不提交进 `tests/`）。
- **真机/仿真各归其位**：RTOS 任务运行靠无头 QEMU（真实 AArch64 + RTOS）验证；OSD 徽标视觉与 `live_photo` 抢占时序留给 Phase 3 实机快验，不在宿主造假桩自欺。

---

## 1. Phase 1：E6/E7 平台后端 + 内存原语 + 机身运行态 + RTOS 抽象

**目标**：建立跨 E6/E7 底层后端边界；修复 `z52_mem_copy64()` 严格别名 UB 与 `live_photo.c` 双任务部分失败踩栈 bug；收口补丁侧裸屏障、裸状态读取与 RTOS 样板。

### 1.1 目标平台后端：`firmware/z52_c120/fw_platform_backend.h`
新建极薄纯头文件（`static inline`，~70 行），收敛 Z5 II EXPEED 7 平台细节，为未来 EXPEED 6（ARMv7 32-bit + μITRON/TOPPERS）留出同签名替换位：
- **基础类型与常量**：`z52_pa_t`（`uint64_t`）、`z52_irq_flags_t`（`uint64_t`）、`FW_DCACHE_LINE_BYTES (64u)`、`FW_RTOS_ONLINE_CPUS (3u)`（实机 3 在线核，见 `P-DBG-01`）、`FW_RTOS_CPU_SLOTS (4u)`（`mpidr_el1 & 3` 数组上限）、0-based 逻辑核角色 `FW_RTOS_CPU_MAIN (0u)` / `FW_RTOS_CPU_WORKER (2u)`、语义优先级 `FW_RTOS_PRIO_BG_REALTIME (180u)` / `FW_RTOS_PRIO_BG_NORMAL (180u)` / `FW_RTOS_PRIO_BG_LOW (185u)`。
- **内存/Cache/CPU 后端内联**：`fw_be_to_pa`、`fw_be_to_cacheable`、`fw_be_dcache_clean` / `inv` / `clean_inv` / `*_nodsb` / `dsb_sy`、`fw_be_wmb` / `fw_be_mb` / `fw_be_rmb`（AArch64 为 `dmb ishst`/`ish`/`ishld`；`__arm__` 下 `rmb` 退化为 `dmb ish`；宿主退化为 `__atomic_thread_fence`）、`fw_be_irq_save` / `fw_be_irq_restore`、`fw_be_cpu_id`、`fw_be_cntpct` / `fw_be_cntfrq`。
- **RTOS 后端内联**：`fw_be_rtos_create_and_start(entry, ctx, stack, stack_bytes, prio, cpu_hint, pin_cpu, &out_id)`（内部封装 56B `fw_rtos_task_attr_t` 与 0-based `0..2` → 1-based TOPPERS `prcid 1..3` 映射）、`fw_be_rtos_sleep_ms`、`fw_be_rtos_wait_signal_ms`、`fw_be_rtos_signal`。

### 1.2 扩充 [runtime/core/z52_mem.h](../../runtime/core/z52_mem.h)
确认 6 个常驻 `.c` 均不 `#include "z52_mem.h"`，零常驻风险：
- 底层指令与别名转换改由 `fw_platform_backend.h` 提供；
- **修复严格别名 UB（对齐 `P-DBG-03`）**：给 `z52_mem_copy64()` 引入 `typedef uint64_t __attribute__((__may_alias__)) z52_u64_alias_t` 与 `z52_u32_alias_t`，增加 4 字节对齐快路径；
- 新增 `z52_mem_wmb()` / `z52_mem_mb()` / `z52_mem_rmb()`、`z52_mem_copy_to_vol()` / `z52_mem_copy_from_vol()` / `z52_mem_zero_vol()`、`z52_mmio_rd{8,16,32,64}` / `z52_mmio_wr{8,16,32,64}`、`z52_mem_cntpct()` / `z52_mem_cntfrq()`（支持可选 `Z52_MEM_HOST_TIMER_HOOKS`）；
- **迁移清理**：
  - 迁移补丁侧全部裸 `dmb ish*`（15 文件约 54 处；**严禁触碰**常驻 `z52_loader.c`/`z52_loader.h`/`z52_gate.c`/`z52_fs.c` 及 `z52_wl_entry.c` 生成模板）；
  - 删除 [tests/test_architecture_audit.py](../../tests/test_architecture_audit.py#L454) 与 [tests/test_nraw_opengate.py](../../tests/test_nraw_opengate.py#L72) 中的 `"dmb ish(st)?"` 正则 hack；
  - 收口补丁侧通用 `*_memcpy`/`*_copy_bytes`/`*_zero`（保留 NEON 与环形专用拷贝不动）。

### 1.3 新建 `runtime/core/z52_rtos.h`（~160 行，纯头文件）
- **幂等 3 态任务创建**：`z52_rtos_task_t { int32_t id; uint32_t state; }`（`IDLE=0 / STARTING=1 / RUNNING=2`）+ `z52_rtos_task_cfg_t` + `z52_rtos_task_spawn_once()`：CAS 独占 `0 -> 1`，校验栈 16B 对齐与最小深度，仅在创建并启动均成功后发布 `id` 并 release 置 `2`，失败退回 `0`。
- **休眠、唤醒与限时轮询**：`z52_rtos_sleep_ms`、`z52_rtos_yield`、`z52_rtos_wait_signal_ms`、`z52_rtos_signal`、`Z52_RTOS_WAIT_UNTIL_US(cond, timeout_us, step_ms)`。
- **零内核对象轻同步（严格限定任务上下文调用，禁止真硬件 ISR 调 `wup_tsk`/阻塞接口）**：
  - `z52_rtos_trylock_t`（`try_lock` / `unlock`）；
  - `z52_rtos_mutex_t`（`try_lock` / `lock_timeout_ms` / `unlock`）；
  - 单消费者 `z52_rtos_sem_t`（原子计数 + `waiter` + `post` / `wait_ms`）；
  - 单消费者 `z52_rtos_event_t`（原子 32-bit 位图 + `waiter` + `set_bits` / `wait_any_ms`）。
- **CPU 与中断临界区**：`z52_rtos_cpu_id()`、`z52_rtos_online_cpus()`、`z52_rtos_irq_save()` / `z52_rtos_irq_restore(flags)`（返回原始标志值，兼容 `z52_ptp_wp.c` 显式清 `PSTATE.D`）。
- **宿主测试兼容**：非目标架构下提供默认安全实现 + 可选 `Z52_RTOS_HOST_HOOKS` 覆盖，**保留各子系统既有 `Z52_*_HOST_TEST` 隔离契约不动**。
- **首批迁移**：[live_photo.c](../../features/photo/live_photo/live_photo.c)（拆成独立 `mux_task`/`cap_task` 修复部分失败 bug，保持原睡眠节奏不变）、[z52_ptp_debug.c](../../features/debug/ptp_debug/z52_ptp_debug.c)、[z52_wave5.c](../../runtime/drivers/z52_wave5.c)、`z52_rtos_log.c`、`z52_observer*`、`z52_ptp_wp.c`、`z52_ptp_mem.c`（保留 `AT` 地址翻译块内聚不变）。

### 1.4 新建 `runtime/services/z52_cam_state.h`（~80 行，纯头文件）
- 提供 `z52_cam_shoot_mode` / `is_photo_mode` / `is_video_mode`、`z52_cam_disp_state` / `is_lv_visible` / `is_menu_or_pb`、`z52_cam_is_recording`、`z52_cam_is_hsfc_active`、`z52_cam_is_hdr_disp`、`z52_cam_is_silent_mode`（支持可选 `Z52_CAM_STATE_HOST_HOOKS`）。
- 物理删除 2 处同址重复宏：`FW_OG_SHOOT_MODE_VA`（[z52_og_addrs.h](../../firmware/z52_c120/z52_og_addrs.h)）与 `FW_STILL_MOVIE_REC_STATE_VA`（[z52_still_addrs.h](../../firmware/z52_c120/z52_still_addrs.h)）；迁移补丁侧与驱动中对这些状态的裸地址读取（**保留**常驻依赖的 `z52_fs.h:237` 不动）。

### 1.5 Phase 1 必过门禁与同步要求
- [ ] 新增长期宿主 C 单测（经 `tests/helpers.py::compile_and_run_host_c`）：仅补 `z52_mem_copy64` `4 mod 8` `-O2` 严格别名与边界（`z52_rtos` 不堆重型 x86 RTOS 空壳桩，任务创建与唤醒以 QEMU 真实 RTOS 回归及代码审读验证）。
- [ ] `PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py` 全绿（含 Pure-RO `data=0 B, bss=0 B` 与架构审计）。
- [ ] `release` 与 `debug` 常驻 `pre_backfill_sha256`、`loader_id` 逐字节零漂移。
- [ ] 无头 QEMU 回归：`qemu_ptp_e2e.py` 与 `qemu_observer_e2e.py` 全绿。
- [ ] 同步更新本计划文档第 4 节 Phase 1 状态，并确认 `python3 tools/check_docs.py` 为 0 问题。
- [ ] 完成 **Commit 1** 并确认提交后 `git status -s` 工作区完全干净。

---

## 2. Phase 2：构建侧助手 + IMB 借用 + OSD 徽章 + 流式 CRC32

**目标**：消除跨功能高频样板，净减少代码量并消除硬编码目标标识。

### 2.1 构建侧 `TargetProfile.make_hook()` + `Z52_TARGET_ID`
- 在 [z52patch/target.py](../../z52patch/target.py) 的 `TargetProfile` 新增 `make_hook()`（按 `FW_HOOKS` 元组自动构造 `bl` / `b_call` / `b_tail_regs` / `b_cond_skip` 的 `HookSpec`），穿透替换 9 个 `feature.py` 中的 `require_hook()` 手拆样板，并将 [photo_fx/feature.py](../../features/photo/photo_fx/feature.py) 与 [log_lut/feature.py](../../features/video/log_lut/feature.py) 的默认目标从 `Z52_C120_PROFILE` 改为 `load_target()`。
- 在 [z52patch/builder.py](../../z52patch/builder.py) 的 `write_memory_map_header()` 输出 `#define Z52_TARGET_ID "<target.id>"`，替换 `z52_ptp_debug.c` 中硬编码的 `"z52_c120"`。

### 2.2 新建 `runtime/drivers/z52_imb.h`（~80 行，纯头文件）
- 定义 `z52_imb_buf_t { void *desc; z52_pa_t pa; uint8_t *va; uint32_t bytes; }`，显式分离硬件 DMA 地址 `.pa` 与 WB Cacheable 指针 `.va`。
- 提供 `z52_imb_photo_pool_ready(pid)`、`z52_imb_borrow(&buf, tag, pid, bytes)`、`z52_imb_release(&buf)`（幂等、NULL-safe、清零结构）、`z52_imb_pool_free(pid)`；迁移 `z52_wave5.c` 与 `live_photo.c`。

### 2.3 新建 `runtime/drivers/z52_osd_badge.{h,c}`（~140 行，按需链接）
- **严禁改动**冻结常驻 `z52_osd.c` / `z52_osd.h`。
- 集中定义左栏固定槽位枚举（`SLOT_0` y=132 alpha=224..227、`SLOT_1` y=168 alpha=228..231、`SLOT_2` y=204 alpha=232..235…）防止坐标与 alpha tag 冲突。
- 状态 `z52_osd_badge_state_t` 存放在功能自有 `RamAllocator` 槽中；`z52_osd_badge_sync(state, &spec, &draw)` 内置非阻塞 `try_lock`、三缓冲 `planes[3]` 追踪、逐行 D-Cache invalidate、原厂 UI 防碰撞检测、自动擦除，并支持 `text_x_off` 与可选 `extra_draw` 回调（兼容 `photo_fx` 的 `M+G` 自绘 `+` 号）。
- 迁移 [photo_fx.c](../../features/photo/photo_fx/photo_fx.c) 与 [live_photo_hooks.c](../../features/photo/live_photo/live_photo_hooks.c)。

### 2.4 新建 `runtime/services/z52_crc32.{h,c}` + 扩展 [z52_lut_io.h](../../runtime/services/z52_lut_io.h)
- 采用 `z52_ptp_fs.c` 实机已验证的 64B `.rodata` 4-bit nibble 查表流式 IEEE 802.3 CRC32（`z52_crc32_update` + `z52_crc32`），穿透替换 7 份非驻留实现（`z52_lut_io.c`、`z52_card_cfg.c`、`z52_cube_fit.c`、`z52_wav_io.c`、`shutter_sound.c`、`z52_observer.c`、`z52_ptp_fs.c`）并物理删除 `runtime/services/z52_lut_io.c` 及冗余引用（**严禁改动**常驻 `z52_loader.c` 内部 CRC32）。
- 在 `z52_lut_io.h` 追加 `z52_lut_scratch_try_lock()` / `z52_lut_scratch_unlock()`，收口 `z52_cube_fit_{photo,video}.c` 与 `z52_wav_io.c` 对 `Z52_LUT_SCRATCH_LOCK_VA` 的裸原子锁（**不动**常驻 `z52_fs.c`）。

### 2.5 Phase 2 必过门禁与同步要求
- [ ] 新增长期宿主单测：仅补 `z52_crc32`（标准向量与分片流式一致性）与 `TargetProfile.make_hook()`（4 种挂点类型契约）；`z52_osd_badge` 不写重型帧缓冲 mock 进 `tests/`（视觉渲染与防撞留给 Phase 3 实机快验）。
- [ ] `PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py` 全绿（含 Pure-RO 与分层审计）。
- [ ] `release` 与 `debug` 常驻 `pre_backfill_sha256`、`loader_id` 逐字节零漂移。
- [ ] 无头 QEMU 回归全绿。
- [ ] 同步更新本计划文档第 4 节 Phase 2 状态，并确认 `python3 tools/check_docs.py` 为 0 问题。
- [ ] 完成 **Commit 2** 并确认提交后 `git status -s` 工作区完全干净。

---

## 3. Phase 3：独立对抗评审、文档同步与实机快验交接

**目标**：以独立挑刺视角审查 Phase 1+2 全部改动，完成**减法式文档同步**，产出最小闭环的实机快验交接单。

### 3.1 独立对抗评审 4 项硬实证（见 [AGENTS.md](../../AGENTS.md)，仅作当次命令实证，禁写进 `tests/` 墓碑 grep）
1. **体量对比**：统计 Phase 1+2 前后总行数、最大单文件行数，核查无新增空壳转发文件或 Compat Shim。
2. **全仓零残留检索**：确认已删重复宏（`FW_OG_SHOOT_MODE_VA`、`FW_STILL_MOVIE_REC_STATE_VA`）、`z52_lut_io.c`、`dmb` 单测正则 hack、非驻留重复 CRC32、硬编码 `"z52_c120"` 与 `Z52_C120_PROFILE` 默认参数全仓零残留。
3. **安全与零漂移铁证**：核验 Pure-RO（`data=0 B, bss=0 B`）、`assert_resident_symbols_clean`、`release`/`debug` 常驻 SHA-256 与 `loader_id` 逐字节零漂移；核验 `z52_rtos` 零内核对象且未在硬件 ISR 中调用 `wup_tsk`/阻塞原语。
4. **分层与 E6 可移植性审计**：核验跨平台公开头文件零 `uint64_t` 硬编码地址签名、无借全局块伪解耦、无绕过 `TargetProfile` 导入 `firmware.<target>`。

### 3.2 强制同步更新文档（严格遵循“文档即事实”与减法重构）
仅在 Phase 1+2 全部落地并通过验证后同步更新以下文档（直接改旧删旧，禁末尾追加冲突补丁）：
1. **[AGENTS.md](../../AGENTS.md)**（3 处极简增量）：
   - 目录职责表 `firmware/<target>/` 行补 `fw_platform_backend.h`；
   - “ROM、内存与硬件”补正向约束：非驻留公共能力统一经 `z52_rtos.h`（禁在真硬件 ISR 调 `wup_tsk` 或阻塞原语）、`z52_mem.h`、`z52_cam_state.h`、`z52_imb.h`、`z52_osd_badge.h`、`z52_crc32.h` 访问，禁再手填 `T_CTSK`、写裸 `dmb ish*`、直读状态裸地址或复制 CRC32；挂点声明统一经 `TargetProfile.make_hook()`；
   - “设置与界面”补半句：SNOR 余量紧张时，非高频开关优先使用 `storage="card"`。
2. **[docs/ARCHITECTURE.md](../ARCHITECTURE.md)**：同步运行库五目录清单、`fw_platform_backend.h` 与新增公共原语说明。
3. **[docs/CHANGELOG.md](../CHANGELOG.md)**：按“宿主 / QEMU / 实机”分开报告口径记录本次抽象与验证状态（未实机项诚实标注待实机确认，并确保与 `loader_manifest.json` 一致）。
4. **[docs/FEATURE_STATUS.md](../FEATURE_STATUS.md)**：若资源占用或模块入口描述发生变化则同步刷新。
5. **本计划文档**：回填第 4 节全部状态与评审结论；最后运行 `python3 tools/check_docs.py` 与 `PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py` 必须 0 错误，完成 **Commit 3** 并确认 `git status -s` 工作区完全干净。

### 3.3 实机快验交接单（仅输出最新 `--profile debug` 补丁）
在 Phase 3 结束时输出极简《实机快验交接单》：
1. 待测 `WL.PATCH` 与配套 `patch_manifest.json` 路径（保留 `.DO_NOT_FLASH` 提示）；
2. 明确 `release`/`debug` 常驻零漂移，**免重刷 `eg2270_loader.bi`**；
3. 推送方式：优先 `tools/z52_ptp.py --wpd push-patch`（提醒**推完关机等 5～10 秒彻底断开 → 开机进 LiveView 等 2～3 秒**自动重载，免拔线）及拷卡备选；
4. 4 项真机盲区核验：① `z52_ptp.py` `info` 与连接稳定（验 `Z52_TARGET_ID` + `z52_rtos`）；② `photo_fx` 切换 `MIST`/`GRN`/`M+G`/关（验 `z52_osd_badge` 实机无残影花块）；③ `live_photo` 触发实拍 + 切视频模式抢占与恢复（验 `z52_rtos` + `z52_imb` + `z52_osd_badge`）；④ 触发一次卡配保存或 LUT 导入（验 `z52_crc32`）；及 `WL.SKIP` 一键回退说明。

---

## 4. 执行状态追踪

| 阶段 | 状态 | 宿主 / `selftest` | QEMU 回归 | 常驻零漂移 | 文档同步 | 目标提交 |
| --- | --- | :---: | :---: | :---: | :---: | :---: |
| Phase 1（后端/内存/运行态/RTOS） | 已完成 | `selftest` 205/205 通过（含 `z52_mem_copy64` 严格别名） | `qemu_ptp_e2e` + `qemu_observer_e2e` 全绿 | `release` / `debug` 双档逐字节零漂移 | 第 4 节已同步，`check_docs` 0 问题 | Commit 1 |
| Phase 2（构建助手/IMB/OSD/CRC32） | 已完成 | `selftest` 207/207 通过（含 `z52_crc32` + `make_hook`） | `qemu_ptp_e2e` + `qemu_observer_e2e` 全绿 | `release` / `debug` 双档逐字节零漂移 | 第 4 节已同步，`check_docs` 0 问题 | Commit 2 |
| Phase 3（对抗评审/文档同步/快验单） | 已完成 | `selftest` 207/207 通过（评审 0 BLOCKER + 3 处加固） | `qemu_ptp_e2e` + `qemu_observer_e2e` 全绿 | `release` / `debug` 双档逐字节零漂移 | `AGENTS.md` + `docs/` 全同步，`check_docs` 0 问题 | Commit 3 |

### 独立对抗评审收口结论（Phase 3.1 实证）
- **体量与反膨胀**：相对 Phase 1 前基线（`3ac12fa`），生产代码净增 `+111` 行（`+0.15%`，其中 Python 净减 `-436` 行、C 已有文件净减 `-468` 行，新增 8 个公共原语文件共 `1,036` 行、物理删除 `z52_lut_io.c`），最大单文件仍为 `shutter_pcm.h`（1,480 行），零 Compat Shim / 空壳转发。
- **全仓零残留**：`FW_OG_SHOOT_MODE_VA`、`FW_STILL_MOVIE_REC_STATE_VA`、`Z52_SILENT_MODE_VA`、`z52_lut_io.c`/`z52_lut_crc32`、`tests/` `dmb ish` 正则 hack、非驻留裸 `dmb ish*`、非驻留重复 CRC32、C 源码硬编码 `"z52_c120"`、Python `Z52_C120_PROFILE` 默认参数、非驻留裸 `Z52_LUT_SCRATCH_LOCK_VA` 与 `feature.py` 手拆 `require_hook` 全仓零残留。
- **安全、零漂移与加固**：冻结常驻文件零触碰，`release`/`debug` 常驻双档 `pre_backfill_sha256` 与 `loader_id` 逐字节零漂移；双档 `WL.PATCH` 严格 Pure-RO（`data=0 B, bss=0 B`）；`z52_rtos.h` 零内核对象且无真硬件 ISR 调阻塞/唤醒原语，既有任务睡眠与抢占节奏未改；按评审建议追加 3 处边界加固（`z52_rtos_sem_post`/`event_set_bits` `SEQ_CST`、`z52_imb_borrow` 拒零 PA、`z52_osd_badge_sync` 无符号槽位判断）。
- **分层与 E6 可移植性**：6 个跨平台公开头签名零硬编码 `uint64_t` 地址参数，零跨层直接导入 `firmware.<target>`，严格遵守第 0 节“明确不做清单”与 3 项长期单测克制原则。
