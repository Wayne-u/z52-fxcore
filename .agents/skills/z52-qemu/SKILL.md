---
name: z52-qemu
description: >-
  Runbook for headless QEMU emulation, state-driven UI navigation, screendumps,
  dynamic `WL.PATCH` injection, and QSD2 virtual file testing on Nikon Z5 II via
  `qemu/run_z52.sh`, `tools/qemu_harness.py`, and `tools/z52_ctl.py`. Use this skill
  whenever launching QEMU, writing or running QEMU regression scripts, inspecting
  guest RAM/menus/screenshots, or troubleshooting QMP/GDB timeouts.
---

# Z5 II Headless QEMU & Harness Runbook

完整按键表、菜单坐标/光标记忆速查、RAM 偏移表与 `qemu_harness` 接口说明见 `docs/TESTING.md`。本技能只维护操作流程与高频防呆规则，不复制易变坐标与偏移表。

## 1. 核心纪律（必守）

- **唯一通信底座与优先入口**：所有 Python 自动化回归优先使用 `tools/qemu_harness.py` 的 `QemuSession` 上下文管理器（自动拉起 `run_z52.sh`、重定向日志、连接单 `Z52Qmp` 并在退出时清理进程）；手工双终端排查再使用 `run_z52.sh` + `tools/z52_ctl.py`。禁止重新手写 QMP/GDB socket 封装。
- **QMP 严格单客户端**：`qmp.sock` 同一时刻只服务一个连接。脚本已持有 `Z52Qmp` 连接时，**严禁再通过 `subprocess` 调 `tools/z52_ctl.py`**（会抢占同一 socket 导致挂死），改用现有 `q.read_words()` / `q.menu_state()` / `inject_mailbox(..., qmp=q)`。
- **同版 Manifest 对齐**：使用 `z52_ctl.py` 注入或读状态时，显式传 `--manifest` 指向同版、同预设构建产物（如 `build/loader/loader_manifest.json` 或 `build/full/manifest.json`），避免自动选到旧构建。
- **区分瞬时键与保持态开关**：
  - 普通按键（`up`/`down`/`left`/`right`/`ok`/`menu`/`i`/`half`/`full` 等）用 `q.key(...)`（自动按下并释放）；
  - 保持态开关（`lever=photo|video`、`mode=AUTO|P|S|A|M|U1|U2|U3`、`power=on|off`）**必须用 `q.set_mcu(...)`**，禁止用 `q.key()` 清零。
- **GDB 写后即 `cont`**：通过 GDB RSP 写客体内存会隐式暂停 vCPU。
  - Python 脚本内用 `inject_mailbox(..., qmp=q)` / `vfs_stage_files(..., qmp=q)`（自动经现有 `q` 恢复）；若直接用 `GdbSession` 手动写，写完须调 `q.ensure_running()`；
  - 独立命令行调用 `tools/z52_ctl.py` 默认已自动 `cont`（仅在需要刻意保持暂停时才传 `--no-cont`）。
- **子进程输出勿用未消费 `PIPE`**：拉起 `run_z52.sh` / QEMU 时将 `stdout`/`stderr` 重定向至日志文件或 `DEVNULL`，避免 64 KiB 管道写满阻塞 QEMU 主线程。
- **仿真边界诚信**：QEMU 使用 SD 桩、JPEG 寄存器桩与 TCG 计时；`QSD1`/`QSD2` 仅为补丁/虚拟文件邮箱，对原厂 FAT/DCIM 不可见。物理卡落盘、成片画质、帧序、带宽与散热必须在实机验证。

## 2. 常用启动与注入流程

> **环境与无密钥构建**：首次使用需先运行 `./qemu/setup_qemu.sh` 准备外部 `z52-qemu` 二进制。无 `local/keys_backup/` 时，只要具备 `local/unpacked_z52/eg2270_0120i0.bi`，即可通过 `python3 patch.py --build-loader --profile debug --eg-only`（或静态 `--preset full --eg-only`）直接产出 QEMU 所需的 `eg2270_*.bi` 与 `loader_manifest.json`，再正常执行 `--build-patch`。

### A. 静态单包冒烟截屏

```bash
./qemu/run_z52.sh --fw build/full/eg2270_full.bi \
  --raw build/colorchecker.raw --color-pipe auto \
  --headless --wake-hud --timeout 40 --out-png /tmp/z52.png
```

### B. 常驻 Loader 动态注入（`WL.PATCH` + `QSD2`，手工双终端）

> **同档配对**：开发期默认 `--profile debug` 使用 `build/loader_debug/` + `build/sd_card_debug/Z52/WL.PATCH`；`--profile release` 使用 `build/loader/` + `build/sd_card/Z52/WL.PATCH`。下例以 `debug` 档为例：

1. 启动前确认无残留 QEMU 实例；后台或另一终端启动 Loader：
   ```bash
   ./qemu/run_z52.sh --fw build/loader_debug/eg2270_loader.bi \
     --raw build/colorchecker.raw --color-pipe auto -display none -s
   ```
2. 启动判据：等待 `z52_run.log` 出现 `"direct input (live view)"` 后再留约 `3.5s`（Python 脚本直接用 `q.wait_liveview()`）。
3. 注入并核验 Loader 状态（确认 `loaded=true`、`abi_version=3`、`profile` 与构建档案一致、`last_status="OK"`）：
   ```bash
   python3 tools/z52_ctl.py --manifest build/loader_debug/loader_manifest.json \
     loader-inject build/sd_card_debug/Z52/WL.PATCH
   python3 tools/z52_ctl.py loader-status
   ```
4. 如需测试 LUT / 音频导入或托管库，用独立临时目录准备 `IMPORT/{PHOTO,VIDEO,SOUND}` 或 `Z52/LIB/...` 后挂载 `QSD2`（亦支持显式 `<rel_path>=<local_file>` 覆盖与 `--clear` 清空）：
   ```bash
   python3 tools/z52_ctl.py vfs-stage --dir "$qa_dir"
   python3 tools/z52_ctl.py vfs-status
   ```

## 3. 状态驱动导航与超时诊断

- **禁止盲发定时按键**：始终按状态推进——用 `wait_liveview()`、`wait_menu_page(page)`、`wait_cursor(page, row)`、`navigate_menu(path)`、`press_and_verify(key, verify)`、`wait_screen_stable(out_png, ...)`。
- **多步截屏**：持续交互请用 QMP `screendump`（`q.snap()` / `out_png=`），`scanout-dump` 仅在首次扫描输出写盘一次。
- **超时处理（严禁盲目重试）**：
  1. 画面等待超时会自动保存同名 `.timeout.png`（或 `RUN_DIR/last_timeout.png`）；
  2. 先检查报错中的状态快照、末帧截图，并在当前 QMP 连接查 `query-status`、Loader `probe_ticks` 与功能帧数；
  3. 区分 **vCPU 被 GDB 暂停 / 漏键 / 过渡帧重绘延迟 / 停在错误菜单层级** 后再决定下一步动作；
  4. 核验截图时须同时核对标题、当前选中行与数值，警惕灰色过渡帧。

## 4. 按需查阅 `docs/TESTING.md` 对应章节

- 完整 `mcu-keys` 按键表与 TCG `hold`/`delay` 时序 → `docs/TESTING.md`「按键与时序」
- 菜单绝对行号、光标记忆、`0x02D` 循环回绕与纯方向键切 C15/C30 → `docs/TESTING.md`「Z5 II QEMU 菜单坐标、光标记忆与纯方向键 C15 导航速查」
- 各模块 RAM 状态结构与四大同步模式 → `docs/TESTING.md`「RAM 轮询条件」
- `Z52Qmp` Python 导航范例与接口契约 → `docs/TESTING.md`「按状态导航和截图」
- QEMU 已知限制与排错 → `docs/PITFALLS.md` `P-QEMU-01`
