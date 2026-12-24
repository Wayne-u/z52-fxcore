# USB/PTP 调试与观测工具链（`--profile debug`）

本文是 `--profile debug` 调试通道（`ptp_debug` + `observer`）的设计架构、安全红线与命令参考。`--profile release` 零包含、常驻 `loader_id` 零漂移。

## 一、架构与模块分工

### 机身侧（Pure-RO，`data = 0 B, bss = 0 B`）

| 组件 | 位置 | 职责 |
| --- | --- | --- |
| FXP2 调度与独立任务 | [z52_ptp_debug.c](../features/debug/ptp_debug/z52_ptp_debug.c) | `WL.DBG` 门控、会话生命周期、命令分发与独立低优先级 RTOS 任务（`prio=180`、`8 KiB` 栈，LiveView/菜单/回放全状态在线），`fw_tslp_tsk (0x40186F2C)` + `fw_wup_tsk (0x401870B8)` 即时唤醒（每 32 次连续忙循环让出 1 ms）与 `CNTPCT_EL0` 50 ms 真实时钟门控节拍；总 RAM 布局由 [z52_ptp_internal.h](../features/debug/ptp_debug/z52_ptp_internal.h) 中 `z52_ptp_ram_layout_t` + `_Static_assert` 统一约束 |
| USB/PTP 操作码与挂点 | [z52_ptp_usb.c](../features/debug/ptp_debug/z52_ptp_usb.c) | 注册 `0x95E0..0x95E3`（`HELLO`/`SUBMIT`/`FETCH`/`CONTROL`）只读描述符与槽 64..67 钩子；USB 回调仅校验/入队/回包 |
| 访存、AT 与崩溃转储 | [z52_ptp_mem.c](../features/debug/ptp_debug/z52_ptp_mem.c) | 多核 `VBAR_EL1` 安装、`AT S1E1R/W` 地址翻译、Flash 硬禁写守卫、故障安全访存、`sysregs`、`native_call` 与 `crash_dump` |
| `VBAR_EL1` 异常层 | [z52_vbar_vec.S](../features/debug/ptp_debug/z52_vbar_vec.S) / [z52_ptp_bb.h](../features/debug/ptp_debug/z52_ptp_bb.h) | 2 KiB 对齐 16 槽异常表（经语义符号 `fw_vbar_slot_000..780` 按目标 `stock_vbar_va` 链接直跳原厂向量）；8 个无栈叶探针捕获 Data Abort 返回 `ERR_FAULT`；意外崩溃写 5 KiB 黑匣子/快照区后转交原厂；`+0x080`/`+0x280` IRQ 入口无锁同步多核调试寄存器并为 `EL1t` 解屏蔽 `SPSR.D` |
| 硬件断点与观察点 | [z52_ptp_wp.c](../features/debug/ptp_debug/z52_ptp_wp.c) | 4 槽 3 核非停机硬件 Watchpoint（`DBGWVR0..3`，`EC=0x35`）与 6 槽硬件执行断点（`DBGBVR0..5`，`EC=0x31`），无阻塞 `snap_lock` 抓取完整 31-GPR + `SP`/`ELR`/`SPSR`/`FAR`/`ESR`/`TPIDR` 命中快照；支持机身侧 `--once`（抓到首帧后自动全核撤防）、`--count-only`（纯计数不刷快照）与 `--skip N`（跳过前 N 次命中）；拒绝 Loader cave、原厂 VBAR、自有 `.text.vbar` 与 `.text` 向量处理器 |
| 高速 SD 文件流 | [z52_ptp_fs.c](../features/debug/ptp_debug/z52_ptp_fs.c) | `FS_LIST` / `FS_OPEN` / `FS_WRITE` / `FS_READ` / `FS_CLOSE` / `FS_CRC32`；基于 2×256 KiB 乒乓缓冲（`FXP2_CAP_FS_PIPELINE`）：4 态 SPSC 异步写（`0=FREE→3=FILLING→1=QUEUED→2=WRITING`，USB 收包与 SD 写盘并发且免逐块 `FETCH`）+ 后台预读（记录 `fs_file_size` 避免越界预读，消费时再提交统计）；每流绑定 `(drive, mount_gen)`、录像中拒写、Pure-RO 64 B Nibble CRC32 |
| 原厂日志流与业务调试宏 | [z52_rtos_log.c](../features/debug/ptp_debug/z52_rtos_log.c) / [z52_dbg_log.h](../runtime/services/z52_dbg_log.h) | 槽 68/69（`rtos_printf_log` / `rtos_mod_log`），`nofp+nosimd` 16 KiB 无锁循环环，使用 `FW_ROM_TEXT_*`/`FW_DRAM_*` 边界检查且不改写调用者 `va_list`；业务功能可经 `Z52_DBG_PRINTF(...)` 输出带 `[FX] ` 前缀的整数格式化日志（`--profile release` 或未启用 `ptp_debug` 时编译展开为 `((void)0)`，零常驻漂移） |
| 轻量观测与热探针 | [z52_observer.c](../features/debug/observer/z52_observer.c) / [z52_obs_sample.c](../features/debug/observer/z52_obs_sample.c) / [z52_obs_hotprobe.c](../features/debug/observer/z52_obs_hotprobe.c) | 48 KiB EventTrace（768 条循环环 + 离线调用树/分位延迟）、有界 LiveView NV12/NV16 ROI FrameSample（`z52_mem_to_cacheable` + `dcache_inv` + CRC32）、16 路只读 RX 跳板热探针（各自独立 `AT`/Flash 守卫，仅 System DRAM `.text` 单条 32-bit `B/BL` 原子热插拔 + `dc cvau`/`ic ialluis` + 断线自动还原，支持 C 侧 `--count-only`、`--skip N` 与 `--x0-eq/--x0-ne` 过滤） |

### 内存布局（单一事实源：[layout.toml](../firmware/z52_c120/layout.toml)）

- `ram.patch_ext`（`0x0A164C0000..0x0A1657FFFF`，**768 KiB**，从 `WL.PATCH` 2.5 MiB 代码洞尾部静态借出，有效代码上限 `1.75 MiB`，零常驻 Loader 修改）：
  - 低 **256 KiB**（`0x0A164C0000..0x0A164FFFFF`）：`RamAllocator` 三级溢出（`debug full` 档 `ptp_debug` 占 37 KiB + `observer` 占 64 KiB，共 101 KiB）。
  - 顶 **512 KiB**（`0x0A16500000..0x0A1657FFFF`）：2×256 KiB SD 乒乓/预读暂存槽（`Z52_SD_STAGING_VA`）。
- `ptp_debug` 核心区 **37 KiB**（含 8 KiB 任务栈 + 5 KiB 黑匣子/快照区 + 16 KiB 日志环）。

### 宿主机侧（[tools/ptp/](../tools/ptp/__init__.py) + [tools/z52_ptp.py](../tools/z52_ptp.py)）

| 模块 | 职责 |
| --- | --- |
| `proto.py` / `fxp2.py` | FXP2 常量、结构体与异步/预读客户端（经 `z52_ptp.py --target <id>` 加载 `TargetProfile` 注入目标参数） |
| `rtos.py` | 目标参数化的 SOLID-OS / TOPPERS-FMP 批量 TCB 枚举、栈水位与 AArch64 回溯解析 |
| `transport.py` | `--usb`（Linux `pyusb`）、`--usbip <sock>`（QEMU USB/IP）、`--ssh "<cmd>"`（远端 `--stdio` 进程传输） |
| `wpd_bridge.py` | `--wpd`（WSL2 Windows WPD 桥）：缓存编译 C# DLL + 原生二进制帧循环（`Z52WPD1\n`，无 JSON/Base64、`Marshal.Copy` 直拷、16 MiB 帧上限、`Ctrl-C`/断流自动销毁） |
| `sd.py` | 2×256 KiB 流式读写、原子替换 + 机内物理回读 CRC32、`push-patch` 校验（目标地址与 `effective_wl_code_max` 全由 `TargetProfile` 注入）；异常清理前复核录像态与 `mount_gen` |
| `analysis.py` / `dwarf.py` | 经 `TargetProfile` 构建符号表、ELF64 + `llvm-objdump-21` 在线反汇编、`hexdump`、调用树统计、Nikon 属性快照/对比；`dwarf.py` 读取 `--profile debug` 旁路保留的 `debug_objs/*.o` 与 `patch_manifest.json` `debug_info`，经 `llvm-symbolizer-21` 提供 `WL.PATCH` 行号/内联符号化（`disasm`/`bt`/`crash`/`bp`/`wp`）并经 `llvm-dwarfdump-21` 驱动 `watch --struct` 实时结构体解码 |
| `shell.py` / `cmd_debug.py` / `cmd_fs.py` | 统一 SSH/SFTP 风格交互终端与 `-c` 批量执行（无转发壳 Mixin 拆分：`cmd_debug.py` 内存/RTOS/BP/WP/Observer + `cmd_fs.py` SD 文件操作；TTY 彩色界面、双栏 `help`、`clear`/`cd -`、`NO_COLOR`/非 TTY 自动纯文本；写命令自动复锁回只读） |
| `gdb_stub.py` | 标准 AArch64 GDB RSP 实时桩（复用 `analysis.py` / `rtos.py` 共享格式化；`target.xml`、513 线程分页与批量上下文缓存、`Z1` 断点/`Z2..Z4` 观察点 → `T05hwbreak`/`T05watch`/`T05rwatch`/`T05awatch` + AArch64 `vCont;s` 非停机视图步进、`monitor` 命令与断连自动撤防；FXCore 重构后宿主/QEMU/实机 `gdb-multiarch` 全通） |

## 二、安全红线与门控

- **卡上门控**：SD 卡 `Z52/` 须同时存在 `WL.PATCH` 与 8.3 文件 **`Z52/WL.DBG`**；缺 `WL.DBG` 时 100% 透传原厂 130 个操作码，`0x95E0..0x95E3` 返回 `0x2005`。
- **只读默认 & 自动撤销**：连接默认只读，写内存/原生调用/写 SD/设断点需按会话显式解锁（`shell` 写命令执行完即自动复锁），断线、换卡或移除 `WL.DBG` 自动撤销写锁、关闭流、卸载热探针并撤防全部 Watchpoint/Breakpoint。
- **Flash 硬禁写**：机身侧硬禁所有 BootROM / NOR / NAND / `SNOR_USER` 写操作（返回 `ERR_FLASH_FORBIDDEN`）。
- **无停机调试**：真机不执行 halt 单步，统一使用非停机硬件断点/观察点快照；全停机单步由 QEMU + GDB 承担。
- **更新 `WL.PATCH` 后重载**：经 `push-patch` 推送后无需拔 USB 线，直接**关机等 5～10 秒彻底断开 → 开机进入 LiveView 等 2～3 秒**即可自动重载新补丁（仅快速关开机触发热恢复或未进 LiveView 才会沿用旧补丁/报 `0x2005`，见 [P-DBG-02](PITFALLS.md#p-dbg-02-插着-usb-关开机不重载新-wlpatch)）。

## 三、构建、E2E 与日常命令

### 构建与无头 QEMU E2E

```bash
python3 patch.py --show-layout
python3 patch.py --build-loader --profile debug --emit-fxpatch
python3 patch.py --build-patch --profile debug \
  --loader-manifest build/loader_debug/loader_manifest.json \
  --preset full --features ptp_debug,observer

# 无头 QEMU USB/IP 端到端回归
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_ptp_e2e.py
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_observer_e2e.py
```

### 统一入口（[tools/z52_ptp.py](../tools/z52_ptp.py)）

四种传输后端按需任选：`--wpd`（WSL2 推荐）、`--usb`（Linux `pyusb`）、`--usbip <sock>`（QEMU）、`--ssh "<cmd>"`（经远端 `--stdio`）。离线查看全命令表：`python3 tools/z52_ptp.py --help-cmds`。

```bash
ptp=(python3 tools/z52_ptp.py --wpd)   # Linux 换 --usb，QEMU 换 --usbip <sock>

# 三种用法：交互终端 / 标准 GDB RSP 服务 / 单会话批量或一行直通
"${ptp[@]}"
"${ptp[@]}" gdb-stub --port 2345       # gdb-multiarch -ex "target remote 127.0.0.1:2345"（或 IDA/Ghidra）
"${ptp[@]}" -c "info; cd Z52; ls; crc32 WL.PATCH; cat WL.LOG 512"

# 核心检查与内存/符号
"${ptp[@]}" info                       # HELLO + IDENTITY + 能力位
"${ptp[@]}" status                     # 会话、门控、task_ticks、错误计数（--json 输出 JSON；cancel 取消挂起请求）
"${ptp[@]}" sysregs                    # EL1 寄存器与 BRPs/WRPs/OSLK
"${ptp[@]}" sym fw_ptp                 # 查原厂与 manifest 符号
"${ptp[@]}" disasm fw_ptp_response 12  # ELF64 + llvm-objdump-21 在线符号化反汇编
"${ptp[@]}" translate 0x0a165f0000     # AT S1E1R/W 翻译（--write）
"${ptp[@]}" read 0x0a165f0000 64       # 读内存（别名 x；支持 --width 1|2|4|8、--out、--raw、--bypass-translate）
"${ptp[@]}" write 0x0a165efd00 deadbeef --width 4  # 写内存（--dc-clean；Flash 硬禁）
"${ptp[@]}" dump 0x4080426c 256 /tmp/code.bin      # 导出内存到文件
"${ptp[@]}" find 0x0a165f0000 4096 "WL52"          # 搜索内存字节/文本
"${ptp[@]}" strings 0x40804000 4096    # 提取可打印字符串
"${ptp[@]}" prop 0x0f0b                # 读/写 Nikon 属性（支持 FW_PROP_* 名称；另支持 prop snapshot <name> [范围] [--out f.json]、prop diff <a> [b|live]、prop list）
"${ptp[@]}" call fw_prop_get 0x101     # 调用 EL1 原生函数（最多 8 参数）
"${ptp[@]}" watch 0x0a165f001c 4 --interval 0.5 --count 5
"${ptp[@]}" watch 0x0a165f0000 --struct z52_ptp_wp_slot_t --grep wcr --count 5  # DWARF 结构体实时解码、按字段过滤与变更高亮

# 崩溃、日志、任务、观测与硬件断点
"${ptp[@]}" crash                      # VBAR_EL1 多核掩码、探针故障与黑匣子（别名 crash-dump；支持 --clear、--json）
"${ptp[@]}" log                        # 拉取 rtos_printf 与 [FX] 调试日志（-f 持续跟踪；支持 --grep "[FX]" / --exclude "[mod "）
"${ptp[@]}" tasks 30                   # 枚举 RTOS 任务（0 查全部；支持 --grep <pat> / --core <0..2> / --stat <hex>）
"${ptp[@]}" stack 310                  # 查 TCB 栈水位与回溯（别名 bt）
"${ptp[@]}" trace dump --duration 0.5 --out trace.json # 128 槽 + 16 探针 EventTrace
"${ptp[@]}" sample 0,0,64,64 --out roi.bin             # ROI 抓帧（另支持 sample status|cancel）
"${ptp[@]}" probe attach 0x4080426C    # 热探针（attach|list|detach <id|all>；支持 --count-only / --skip N / --x0-eq V / --x0-ne V）
"${ptp[@]}" wp set 0x0a165f001c --width 4 --mode write --slot 0 --once --skip 10
"${ptp[@]}" bp set fw_ptp_response 0 --once --skip 5  # 6 槽 3 核硬件执行断点（set|list|snap|clear all；支持 --once / --count-only / --skip N）

# 2x256 KiB 高速 SD 卡文件管理
"${ptp[@]}" slots                      # SD Slot 1/2 挂载状态
"${ptp[@]}" ls Z52                     # 列目录（配合 cd <dir|-|/..>/pwd/cat/stat/mkdir/mv/rm/clear(cls)）
"${ptp[@]}" crc32 Z52/WL.PATCH         # 机内物理回读 CRC32（~35 MiB/s）
"${ptp[@]}" push-patch                 # 校验并原子推入 build/sd_card_debug/Z52/WL.PATCH（原名 push_patch）
"${ptp[@]}" push local.bin Z52/TEST.BIN
"${ptp[@]}" pull Z52/TEST.BIN /tmp/test.bin --overwrite

# 交互终端内置控制命令（进入 shell 后使用；离线查看完整清单：z52_ptp.py help [cmd] 或 --help-cmds）
#   help [cmd] / ? [cmd]  分类命令总览或单条用法     unlock / lock  保持会话写解锁或立即回锁
#   lcd <dir> / !cmd      切换本机目录或执行本机命令  clear (cls) / quit (exit / Ctrl-D)  清屏与退出
```

## 四、实机性能基准（Nikon Z5 II C1.20，USB 2.0 线）

| 模式 | 100 次 `status` RPC | 8 MiB 纯写 (`raw_push`) | 8 MiB 端到端安全写 (`e2e_push`) | 8 MiB 机内 `crc32` | 8 MiB 预读拉取 (`pull`) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `--wpd`（C# 二进制帧 + 乒乓/预读） | **`123.3 req/s` (`8.11 ms`)** | **`18.74 MiB/s`** | **`10.47 MiB/s`** | **`35.91 MiB/s`** | **`13.44 MiB/s`** |
| `--usb`（WSL2 `usbipd` + `pyusb`） | `99.1 req/s` (`10.09 ms`) | `17.93 MiB/s` | `9.93 MiB/s` | `34.67 MiB/s` | `10.17 MiB/s` |
