---
name: z52-debug
description: >-
  Workflow and safety runbook for Nikon Z5 II `--profile debug` USB/PTP debugging,
  observability, and live patch deployment via `tools/z52_ptp.py`. Use this skill
  when pushing `WL.PATCH` to a real camera (`push-patch`), inspecting logs/crashes/tasks,
  attaching hotprobes/hardware breakpoints/watchpoints, running `gdb-stub`, or
  running QEMU USB/IP debug E2E (`qemu_ptp_e2e.py`, `qemu_observer_e2e.py`).
---

# Z5 II Debug & PTP Runbook (`--profile debug`)

权威架构、完整命令清单与实机性能基准见 `docs/DEBUG_TOOLING.md`，故障排查见 `docs/PITFALLS.md`（`P-DBG-*` / `P-LDR-05`）。本技能只维护操作流程与防呆红线，不复制易变参数表。

## 1. 安全红线（操作前必核）

- **统一入口**：始终使用 `python3 tools/z52_ptp.py [--target <id>] <transport> ...`，禁止手写裸 pyusb / WPD / socket 脚本绕过门控。
- **卡上门控**：SD 卡 `Z52/` 须同时存在 `WL.PATCH` 与 8.3 短名文件 `Z52/WL.DBG`；缺 `WL.DBG` 时所有 `0x95E0..0x95E3` 操作码返回 `0x2005`。
- **只读默认 & 禁写 Flash**：连接默认只读，写内存/写 SD/原生调用/设断点须会话显式解锁；机身侧硬禁所有 NOR/NAND/BootROM/`SNOR_USER` 写操作。
- **无停机调试**：真机严禁 halt 单步（全停机单步改用 QEMU + GDB，见 `z52-qemu` 技能）；真机仅使用非停机硬件断点/观察点快照与热探针。
- **禁区保护**：硬件断点/观察点（`DBGBVR0..5`/`DBGWVR0..3`）与热探针不得覆盖 Loader cave、原厂/自有 `VBAR_EL1` 与 `ptp_debug` 自用 RAM；热探针仅允许附着在已核验的 System DRAM `.text` 单条 32-bit `B/BL` 指令上。
- **机内刷 `*.bin` 防卡死**：若已加载 `debug` 补丁，**切勿直接经机身「固件版本 → 更新」刷写官方或自制 `*.bin`**（易卡死在 20%–30%，见 `docs/PITFALLS.md` `P-LDR-05`），须先拔卡或放置 `Z52/WL.SKIP` 后冷重启进入纯原厂透传态，确认「固件版本」页无自定义补丁状态后再点更新。

## 2. 选择传输后端

```bash
# WSL2 连真机（推荐，高速 C# 二进制桥）
ptp=(python3 tools/z52_ptp.py --wpd)

# Linux 直连真机（pyusb）
ptp=(python3 tools/z52_ptp.py --usb)

# 无头 QEMU USB/IP 调试
ptp=(python3 tools/z52_ptp.py --usbip /path/to/usbip.sock)

# 远端主机转发（远端必须带 --stdio）
ptp=(python3 tools/z52_ptp.py --ssh "ssh host python3 tools/z52_ptp.py --usb --stdio")
```

离线查看全部子命令：`python3 tools/z52_ptp.py --help-cmds`；加载非默认目录的符号/DWARF 可附加全局 `--manifest <path>`。

## 3. 标准作业流程

### A. 首次连通与健康检查

```bash
"${ptp[@]}" info      # 核对 HELLO + IDENTITY + 能力位
"${ptp[@]}" status    # 核对门控、task_ticks 与错误计数
"${ptp[@]}" crash     # 检查是否残留异常黑匣子
```

### B. 推送 `WL.PATCH` 与真机重载（免拔 USB 线）

1. 先确认目标档位与匹配的 `loader_manifest.json`（默认开发档构建：`build/sd_card_debug/Z52/WL.PATCH`）。
2. 推送并校验（`push-patch` 默认推送 `build/sd_card_debug/Z52/WL.PATCH` 且内建原子替换与机内物理回读 CRC32；非默认路径显式传入 `[local_path]`）：
   ```bash
   "${ptp[@]}" push-patch            # 或 push-patch <path/to/WL.PATCH>
   # 可选二次复核： "${ptp[@]}" crc32 Z52/WL.PATCH
   ```
3. **重载纪律（关键）**：推送完成后**无需拔 USB 线**，直接 **关机等 5～10 秒彻底断开 → 开机进入 LiveView 等 2～3 秒**，触发 `early_boot_remap` 自动重载新补丁。
   - 快速关开机易触发原厂热恢复、或开机未进 LiveView 会沿用旧补丁/报 `0x2005`（详见 `docs/PITFALLS.md` `P-DBG-02`）。
4. 重载后跑 `"${ptp[@]}" info` 与 `"${ptp[@]}" status` 确认新补丁生效。

### C. 日志、任务、热点与断点排查

- 批量执行优先用单会话 `"-c"` 减少重连开销：
  ```bash
  "${ptp[@]}" -c "status; log; tasks 30"
  ```
- 实时日志 / 崩溃 / 栈水位：`log`（支持 `-f`、`--grep "[FX]"`）、`crash`、`tasks`、`stack <tid>`（或 `bt`）。
- 结构体实时观测：`watch <va> --struct <type>`（依赖 `--profile debug` 旁路保留的 `debug_objs/*.o` 与 `patch_manifest.json`）。
- 硬件断点/观察点/热探针：优先加 `--once` / `--count-only` / `--skip N` 控制采样量；**结束前或断开后**核对自动撤防与热探针无损还原，确认末态洁净。
- 接入 `gdb-multiarch` / IDA / Ghidra（默认只读；确需 GDB 写内存时加 `--allow-write`，Flash 仍硬禁）：
  ```bash
  "${ptp[@]}" gdb-stub --port 2345
  ```

### D. 无头 QEMU USB/IP 端到端回归

改动 `ptp_debug` / `observer` / `tools/ptp/` 后必跑：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_ptp_e2e.py
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_observer_e2e.py
```

## 4. 按需查阅参考文档

- 机身/宿主模块分工、RAM 布局、完整命令示例与吞吐基准 → `docs/DEBUG_TOOLING.md`
- USB 重载异常、机内刷机卡死、门控排错 → `docs/PITFALLS.md`
