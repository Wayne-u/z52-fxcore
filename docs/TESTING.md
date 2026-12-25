# 测试指南

本页是宿主测试、无头 QEMU 与 ROM 复核的操作手册。QEMU 使用 SD 桩、JPEG 寄存器桩和 TCG 计时，物理卡写入、成片、时序、带宽和散热只能在实机确认。故障根因见[PITFALLS](PITFALLS.md)，各版本结果见[CHANGELOG](CHANGELOG.md)。

## 宿主测试

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

[selftest.py](../tools/selftest.py) 依次执行宿主单测（公共 C 夹具、Pure-RO 审计、Loader 缓存与 `Z5CF` 编解码收敛在 [tests/helpers.py](../tests/helpers.py)）、AArch64 编译与重定位、原厂包重打包校验、全预设 dry-run 和文档检查。安装 Unicorn 2.1.4 后会额外跑原厂代码切片测试：

```bash
deps=$(mktemp -d)
python3 -m pip install --quiet --target "$deps" --only-binary=:all: unicorn==2.1.4
PYTHONPATH="$deps" python3 -B -m unittest \
  tests.test_wl_patch tests.test_raw_precapture tests.test_architecture_audit \
  tests.test_nraw_opengate tests.test_toolchain -v
PYTHONPATH="$deps" python3 -B tools/research/d0_static_closure.py --emulate
rm -rf "$deps"
```

定向单测示例：`python3 -m unittest tests.test_ptp_firmware tests.test_ptp_host tests.test_in_camera_import tests.test_photo_lut tests.test_shutter_sound -v`；离线色彩评估：`python3 tools/color_eval.py --raw build/colorchecker.raw --out-dir build/color_eval`（不可替代真实面板/JPEG 测量）；NX Studio 附属工具测试见 [tools/nx-jpeg/README.md](../tools/nx-jpeg/README.md)。

## QEMU 快速验证

先按[构建步骤](../README.md)生成产物。默认工作区为 `~/z52-qemu-build`，需已有 `qemu-z63/build/qemu-system-aarch64` 和 `run_z52/nand_z52.img`（环境脚本见 [setup_qemu.sh](../qemu/setup_qemu.sh)、[z52_nand_provision.py](../qemu/z52_nand_provision.py)；测试图可用 `python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw` 生成）。

> **自动化回归脚本优先使用 [tools/qemu_harness.py](../tools/qemu_harness.py) 的 `QemuSession`**（自动启动、重定向日志、连接单 QMP 并按进程组回收）；下述命令行适合快速冒烟或双终端手工排查。

**无头冒烟截屏**（`--wake-hud` 经 QMP `screendump` 抓取唤醒 HUD 后的实拍帧）：

```bash
./qemu/run_z52.sh --fw build/loader_debug/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto \
  --headless --wake-hud --timeout 40 --out-png /tmp/z52.png
```

**常驻 Loader 动态注入（双终端）**：开发期默认 `--profile debug` 用 `build/loader_debug/` + `build/sd_card_debug/Z52/WL.PATCH`（`release` 档用 `build/loader/` + `build/sd_card/Z52/WL.PATCH`，须同档配对）：

```bash
# 终端 1：启动 Loader 并开放 QMP 与 GDB
./qemu/run_z52.sh --fw build/loader_debug/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto -display none -s

# 终端 2：等待取景就绪后注入 WL.PATCH 并查状态
python3 tools/z52_ctl.py --manifest build/loader_debug/loader_manifest.json \
  loader-inject build/sd_card_debug/Z52/WL.PATCH
python3 tools/z52_ctl.py loader-status
python3 tools/z52_ctl.py --manifest build/sd_card_debug/patch_manifest.json nraw-status
```

确认 `loaded=true`、`abi_version=3`、`profile` 与构建档案一致、`last_status="OK"`，并核对 `patch_crc32`、`tick_count` 与 `hook_count`。

**QSD2 虚拟文件测试**：`QSD1` 用于单文件补丁邮箱，`QSD2` 提供多文件虚拟目录（Loader 亦支持直接从 `QSD2` 读取 `Z52\WL.PATCH`）；`vfs-stage --dir` 自动扫描 `Z52/LIB/{PHOTO/*.ZPL,VIDEO/*.ZVL,SOUND/*.ZSM}` 与 `IMPORT/{PHOTO/*.cube,VIDEO/*.cube,SOUND/*.wav}`，也支持显式 `<rel_path>=<local_file>` 覆盖与 `--clear`：

```bash
qa_dir=$(mktemp -d)
mkdir -p "$qa_dir/IMPORT/PHOTO" "$qa_dir/IMPORT/VIDEO" "$qa_dir/IMPORT/SOUND"
python3 tools/z52_ctl.py vfs-stage --dir "$qa_dir"
python3 tools/z52_ctl.py vfs-status
```

### CLI 控制

`tools/z52_ctl.py` 默认依次查找 `build/sd_card_debug/patch_manifest.json`、`build/sd_card/patch_manifest.json`、`build/full/manifest.json`（多构建并存时建议显式传 `--manifest`）。常用命令（完整列表见 [z52_ctl.py](../tools/z52_ctl.py) 头部用法）：`status`、`menu-status`、`persist-status`、`lv-status`、`log-status`、`arm`/`disarm`、`lut-status`/`lut-set`、`log-lut-status`/`log-lut-set`、`fc-status`/`fc-set`、`shutter-status`/`shutter-set`、`nraw-status`/`nraw-set`。写入动作会改变仿真状态，验证原厂菜单路径时只用查询命令。

### 按键与时序

对应 `qemu-z63/hw/arm/nikon-z63-mcukeys.h`（Z5 II 5×6 `GPIOF` 矩阵与 GPIO 接线）：

| GUI 键盘快捷键 | 机身按键 / 功能 | `mcu-keys` Token |
| --- | --- | --- |
| `↑` / `↓` / `←` / `→` | 十字方向键（菜单导航） | `up` / `down` / `left` / `right` |
| `Enter` / 小键盘 `Enter` | `OK` 确认键 | `ok` |
| `M` / `I` / `D` / `P` | `MENU` / `i` 菜单 / `DISP` / `Playback` | `menu` / `i` / `disp` / `play` |
| `Backspace` / `Delete` | 删除键 (`Delete`) | `delete` |
| `V` | 照片 / 视频拨杆翻转（**保持态**，用 `q.set_mcu(...)`，勿用 `q.key()`） | `lever=photo` / `lever=video` |
| `H` / `Space` / `R` | 半按快门 / 全按快门 / 视频录制键 | `half` / `full` / `movie` |
| `A` / `F1` / `F2` | `AF-ON` / `Fn1` / `Fn2` | `af-on` / `fn` / `fn2` |
| `=` / `-` | 放大 / 缩小 | `zoom-in` / `zoom-out` |
| `W` / `S` / `Q` / `E` | 副选择器（摇杆）上 / 下 / 左 / 右 | `ss-up` / `ss-down` / `ss-left` / `ss-right` |

QMP `qom-set /machine mcu-keys "<token>"` 另支持：`iso`、`exp-comp`、`picture-ctrl`、`release-mode`、`ss-center`、`dial-main=±N`、`dial-sub=±N`（`1..127`）、`mode=AUTO|P|S|A|M|U1|U2|U3`、`power=on|off`。**注意区分两类控制**：普通按键通过 `q.key(...)` 按下并 `""` 释放；`lever=*`、`mode=*`、`power=*` 为**保持态开关**，必须用 `q.set_mcu(...)` 写入且不可用 `""` 清零。

TCG 按键参考时长（完成条件始终以状态变化为准）：

| 操作类型 | `hold`（按下时长） | `delay`（释放间隔） | 备注 |
| --- | ---: | ---: | --- |
| 常规方向键 (`up`/`down`/`left`/`right`) | `0.36s` | `0.25s`（`0.24–0.30s`） | 低于 `0.35s` 易漏键 |
| `ok` / 进入子页 (`right`) | `0.38s` | `0.50–0.80s` | 给子页渲染留足虚拟时间 |
| `menu` 首次唤醒 | `0.45s` | `0.90s` | 先核对窗口与截图，避免重复开关 |

### Z5 II QEMU 菜单坐标、光标记忆与纯方向键 C15 导航速查

1. **左侧标签栏 `screendump` 像素同步**（`1024×682` P6 PPM）：
   - 菜单已打开判据：`rgb(15, 350) < (60, 60, 60)`；
   - 左侧标签栏 `x = 15` 黄色高亮条 `y` 坐标：照片 `45`、视频 `145`、自定义设定 `245`、回放 `345`、设定 `445`、网络 `545`、我的菜单 `645`。
2. **光标记忆与易错页**：
   - `0x01A` 照片拍摄、自定义设定分类与 `0x297` 设定菜单在同会话内**记住上次停留行**；
   - 离开 `d3` 预拍设置页须先按 **`left × 2`** 退回 `d` 分类再关菜单，否则下次重开仍停在 `d3` 内页；`f1`（自定义 `i` 菜单 12 宫格）须按 **`MENU`** 保存退出；
   - **`0x02D` 图像品质为 13 项循环回绕列表**（`0=RAW+FINE★`、`6=RAW`、`10=NORMAL` 默认、`12=BASIC`），**严禁盲目多按 `up` 顶头**（会绕回尾部），必须按精确差值移动；
   - **`0x01A` / `0x297` 常用定位**：`0x01A` 原厂表索引中插槽 2 作用为 `6`、图像品质（`0x02D`）为 `9`（自动导航优先用 `navigate_menu` 读表索引）；`0x297` 顶部 `up × 1` 回绕至「固件版本」，由此 `up × 3` 为「无存储卡时释放快门」、`up × 13` 为「照相机声音」（`up × 12` 为静音模式）。
3. **纯方向键切换 C15 / C30（绕过未映射的 Z5 II 拨轮）**：
   - `z52-qemu` 未重映射 Z5 II `dial-main`/`dial-sub`；无卡仿真下按 `release-mode` 亦不弹释放模式栏。
   - 通过 `f → f1`（自定义 `i` 菜单）将 `レリーズモード`（槽 0 向下 `down × 24`）绑定到槽 0 后，在 LiveView 按 **`i → ok`** 呼出 7 格横向释放模式栏（`0=S, 1=CL, 2=CH, 3=CH+, 4=C15, 5=C30, 6=Self-timer`），方向键选定后 `ok` 提交、`i` 关闭。
4. **QEMU SD 卡环境边界**：
   - `qemu-z63` 中 Z5 II SD1 硬编码 `CARD_INSERTED=0`，SD2 为零 RAM，`cfexpress=on` 仅适用于 Z6 III，LiveView HUD 恒显示 `[ -E- ]`。`QSD1`/`QSD2` 对原厂 FAT/VFS 不可见，真实 SD 落盘 DCIM `.NEF`/`.JPG` 与回放须在实机验证。

### RAM 轮询条件

各功能完整 RAM 布局均已由同版 `patch_manifest.json`（`ram_slots`）记录并可经 `tools/z52_ctl.py <feature>-status` 直接解码（如 `gate`/`persist`/`lv`/`raw_precapture` (`Z5RP`)/`isp_mipu`/`disp_va`/`png_service`）；手写轮询脚本最常用的两个固定基址结构为：

| 状态结构 | 基址 (VA) | 关键轮询字段（字节偏移） | 典型用途 |
| --- | --- | --- | --- |
| `menu_state` | `0x0A165F0060` | `+0x00 video_entry_cnt`, `+0x04 video_refresh_cnt`, `+0x08 open_custom_cnt`, `+0x0C sub_entry_cnt`, `+0x10 pick_cnt`, `+0x14 active_custom_idx` | **UI 导航同步核心判据** |
| `loader_state` | `0x0A165FF000` | `+0x00 magic (0x5A353244)`, `+0x04 abi_version (3)`, `+0x08 loaded`, `+0x1C tick_count`, `+0x20 hook_count`, `+0x24 profile`, `+0x2C last_status`, `+0x30 probe_ticks`, `+0x34 done`, `+0x38 loader_id`, `+0x3C active_slots` | FXCore 常驻 Loader（ABI v3）状态机与注册数 |

- **四大同步模式**：
  1. **打开视频主菜单**：按 `menu` 后核对页号 `0x105` 与 `menu_state.video_entry_cnt` 增量（同时证明 `.data` 菜单钩子生效）；
  2. **叶级子页 `OK` 确认返回（`ok_and_wait_parent`）**：记录 `before = video_entry_cnt`，按 `ok` 后轮询 `video_entry_cnt > before` 再稳 `~0.4s`；
  3. **`0x111` 视频文件类型切换提示框**：选中 N-RAW 按 `ok` 会弹 2–3s 提示框，轮询 `video_entry_cnt > before` 最多 `9s`，超时再补按一次 `ok`；
  4. **未知行位探测（如 `0x2D5` 照相机声音）**：按 `right` 前记 `open_custom_cnt`，未递增则 `left + down` 试下一行。

## QEMU 自动化与原始启动参数

日常使用 [qemu/run_z52.sh](../qemu/run_z52.sh)（硬件差异见 [FIRMWARE_FORMAT](reference/FIRMWARE_FORMAT.md#qemu-机型适配与硬件差异)）。启动前确保无其他 QEMU 实例；仅缺副本或传 `--reset-settings` 时覆盖 `snor_run.bin`。手工启动判据：`z52_run.log` 出现 `"direct input (live view)"` 后再等约 `3.5s`。

### QMP 单客户端与事件处理

- `-qmp unix:.../qmp.sock,server,nowait` **同一时刻只服务一个 QMP 客户端**。
- 脚本已持 `Z52Qmp` 长连接时，**严禁再经 `subprocess` 调 `tools/z52_ctl.py`**（会抢占同一 socket 导致挂死），改用已有连接上的 `q.read_words()` / `q.menu_state()` / `inject_mailbox(..., qmp=q)`。
- `Z52Qmp.cmd()` 已自动过滤异步 `STOP`/`RESUME`/`SHUTDOWN` 事件包；勿在外部另写裸 socket 轮询。

### GDB RSP 内存注入会暂停 QEMU（必须 `cont` 恢复）

- `QSD1`/`QSD2` 邮箱经 GDB RSP 写入客体内存，结构见 [z52_fs.h](../runtime/services/z52_fs.h) 与 [ARCHITECTURE](ARCHITECTURE.md#状态区周围的内存)。
- **子进程输出勿用未消费的 `PIPE`**：拉起 `run_z52.sh` / QEMU 时须将 `stdout`/`stderr` 重定向到日志文件或 `DEVNULL`（`QemuSession` 已内置处理）。
- **强制规范**：GDB 写内存会隐式暂停 vCPU，完成后须经 QMP 恢复运行（`inject_mailbox(..., qmp=q)`、`vfs_stage_files(..., qmp=q)` 与独立 `z52_ctl.py` 均已自动处理；直接用 `GdbSession` 写完须调 `q.ensure_running()`）。
- **截屏差异**：`scanout-dump` 仅首帧落盘一次；多步菜单/视觉回归统一用 QMP `screendump`（`q.snap()` / `out_png=`）。

### 按状态导航和截图

[tools/qemu_harness.py](../tools/qemu_harness.py) 是 QEMU 通信与控制基础设施的唯一来源（`z52_ctl.py`、`qemu_ptp_e2e.py`、`qemu_observer_e2e.py` 均单向复用），提供 `QemuSession`（自动拉起/回收进程组）、`Z52Qmp`、`key()`、`set_mcu()`、`snap()`、`ok_and_wait_parent`、`wait_loader`、`GdbSession`/`inject_mailbox` 及 `QSD2` 构造接口。范例：

```python
from pathlib import Path
from tools.qemu_harness import RUN_DIR, QemuSession, inject_mailbox

with QemuSession(Path("build/loader_debug/eg2270_loader.bi"), log_path=RUN_DIR / "qa.log") as sess:
    q = sess.qmp
    inject_mailbox(b"Z52\\WL.PATCH", Path("build/sd_card_debug/Z52/WL.PATCH").read_bytes(), qmp=q)
    print(q.wait_loader("OK"))
    q.press_and_verify("menu", lambda: q.menu_state() is not None,
                       hold=0.45, out_png=Path("/tmp/menu.png"))
    print(q.navigate_menu([(0x01A, 9), (0x02D, None)], out_png=Path("/tmp/quality.png")))
    q.press_and_verify("left", lambda: (s := q.menu_state()) is not None
                       and s.page == 0x01A and s.row == 9, out_png=Path("/tmp/parent.png"))
    q.key("half", hold=0.50, delay=0.10)
    q.wait_liveview(mode=0)
```

| 接口 | 完成条件和边界 |
| --- | --- |
| `menu_state()`、`wait_menu_page(page)`、`wait_cursor(page, row)` | 按 `0x403E6FCC → 0x403F63A4` 读窗口栈顶（高 16 位页号，`+0x32` 与 `+0x58` 半字和为绝对行），等待接口要求连续两次一致；共享叶页用 `items_va` 区分。 |
| `navigate_menu(path)` | 从已打开的第一层逐次上下移动，允许越过隐藏行，遇越界/回绕/跨过即停；进下一层前核对当前行事件表右键 `0x2B2` 目标，末项行号可为 `None`，终点不确认。 |
| `press_and_verify(key, verify)` | 条件应从假变真；单次按键后同时验证状态与相对按键前的画面变化，绝不自动重发。 |
| `wait_screen_stable(out_png, ...)` | 默认每 `0.25s` 取样连续 3 帧 RGB 一致；支持 `verify`、`before`、`region=(x,y,w,h)`（动态颗粒/闪烁图标需避开）。 |
| `wait_liveview(mode)` | 照片 `0`、视频 `1` 或 `None`；要求显示状态 `0/1` 且 DISP Direct Input Y 地址变化两次（或传 `counter_va` 看功能帧计数）。 |

画面等待超时会落盘同名 `.timeout.png`（或 `<sock_dir>/last_timeout.png`）。遇超时先核查错误里的状态、末帧截图、`query-status` 与 Loader `probe_ticks`，区分 vCPU 暂停、漏键、重绘延迟或层级错误，**严禁盲目重试**。

## USB/PTP 调试通道（`--profile debug`）

完整架构、红线、命令清单与基准见[调试工具链](DEBUG_TOOLING.md)。无头 QEMU USB/IP 端到端回归：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_ptp_e2e.py       # Stage 2 USB/IP E2E
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_observer_e2e.py  # Stage 3 观测/热探针/WP/BP/GDB E2E
```

## 复核 ROM 调用点

用 `Image` 读取 VA 并封装带可执行节的 ELF64，供 `llvm-objdump-21` 正确解析分支目标：

```python
import struct, subprocess, tempfile
from pathlib import Path
from z52patch.image import Image

image = Image(Path("local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
va, size = 0x40F4F034, 16
code = image.read(va, size)
header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01" + bytes(9),
                     2, 183, 1, va, 64, 120 + size, 0, 64, 56, 1, 64, 2, 0)
segment = struct.pack("<IIQQQQQQ", 1, 5, 120, va, va, size, size, 0x1000)
section = struct.pack("<IIQQQQIIQQ", 0, 1, 6, va, 120, size, 0, 0, 4, 0)
with tempfile.NamedTemporaryFile() as f:
    Path(f.name).write_bytes(header + segment + code + bytes(64) + section)
    subprocess.run(["llvm-objdump-21", "-d", f.name], check=True)
```
