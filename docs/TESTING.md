# 测试指南

本页是宿主测试、无头 QEMU 与 ROM 复核的操作手册。QEMU 使用 SD 桩、JPEG 寄存器桩和 TCG 计时，物理卡写入、成片、时序、带宽和散热只能在实机确认。故障根因见[PITFALLS](PITFALLS.md)，各版本结果见[CHANGELOG](CHANGELOG.md)。

## 宿主测试

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

[selftest.py](../tools/selftest.py) 依次执行宿主单测（公共 C 编译/运行夹具、Pure-RO 审计、Loader 缓存与 `Z5CF` 编解码收敛在 [tests/helpers.py](../tests/helpers.py)）、AArch64 编译与重定位、原厂包重打包校验、全预设 dry-run 和文档检查。安装 Unicorn 2.1.4 后会额外运行原厂代码切片测试：

```bash
deps=$(mktemp -d)
python3 -m pip install --quiet --target "$deps" --only-binary=:all: unicorn==2.1.4
PYTHONPATH="$deps" python3 -B -m unittest \
  tests.test_wl_patch tests.test_raw_precapture tests.test_architecture_audit \
  tests.test_nraw_opengate tests.test_toolchain -v
PYTHONPATH="$deps" python3 -B tools/research/d0_static_closure.py --emulate
rm -rf "$deps"
```

### NX Studio 宿主验证

[nx-jpeg](../tools/nx-jpeg/README.md) 的独立测试需要 Pillow。运行 `python3 -m unittest discover -s tools/nx-jpeg/tests -v`。替身测试只验证调用与输出契约。

## QEMU 快速验证

先按[构建步骤](../README.md)生成所需文件。默认工作区为 `~/z52-qemu-build`，需已有 `qemu-z63/build/qemu-system-aarch64` 和 `run_z52/nand_z52.img`。下例使用本地测试图 `build/colorchecker.raw`，也可省略 `--raw` 使用工作区已有的 `bars.raw`。

环境脚本见 [QEMU 构建](../qemu/setup_qemu.sh) 和 [NAND 初始化](../qemu/z52_nand_provision.py)。测试图可用 `python3 tools/make_sensor_raw.py --chart colorchecker -o build/colorchecker.raw` 生成。

**静态启动与单次截屏**

```bash
./qemu/run_z52.sh --fw build/full/eg2270_full.bi \
  --raw build/colorchecker.raw --color-pipe auto \
  --headless --wake-hud --timeout 40 --out-png /tmp/z52.png
```

**动态注入与持续交互**需要两个终端。先启动 FXCore 常驻 Loader（ABI v3）并保留 QMP 和 GDB 连接入口。

```bash
./qemu/run_z52.sh --fw build/loader/eg2270_loader.bi \
  --raw build/colorchecker.raw --color-pipe auto -display none -s
```

等取景画面启动后，在另一终端执行。`loader-inject` 推荐配合 `--manifest` 校验 v3 清单；状态命令使用同版、同预设静态构建的 RAM 布局，避免自动选中旧 manifest。

```bash
python3 tools/z52_ctl.py --manifest build/loader/loader_manifest.json \
  loader-inject build/sd_card/Z52/WL.PATCH
python3 tools/z52_ctl.py loader-status
python3 tools/z52_ctl.py --manifest build/full/manifest.json nraw-status
```

确认 `loaded=true`、`abi_version=3`、`profile` 与构建档案一致（开发阶段默认 `"debug"`，发布档 `"release"`）、`last_status="OK"`，并将 `patch_crc32`、`tick_count` 和 `hook_count`（单入口槽数）与构建日志对照。

**SD 虚拟文件测试**使用独立目录。`QSD1` 负责补丁注入，`QSD2` 提供虚拟目录文件；`vfs-stage --dir` 会自动扫描托管库目录 `Z52/LIB/{PHOTO/*.ZPL,VIDEO/*.ZVL,SOUND/*.ZSM}` 及导入目录 `IMPORT/PHOTO/*.cube`、`IMPORT/VIDEO/*.cube`、`IMPORT/SOUND/*.wav`，也可直接传显式 `<rel_path>=<local_file>` 对覆盖或补充单文件。

```bash
qa_dir=$(mktemp -d)
mkdir -p "$qa_dir/IMPORT/PHOTO" "$qa_dir/IMPORT/VIDEO" "$qa_dir/IMPORT/SOUND"
# 放入测试用 .cube / .wav 文件后挂入 QSD2（也支持显式参数如 IMPORT/VIDEO/test.cube=/path/to/test.cube）
python3 tools/z52_ctl.py vfs-stage --dir "$qa_dir"
python3 tools/z52_ctl.py vfs-status
```

## 定向测试与运行时观测

只排查单个问题时可直接跑对应单测或离线色彩评估：

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_ptp_firmware tests.test_ptp_host tests.test_wl_patch tests.test_nraw_opengate tests.test_raw_precapture -v
python3 tools/color_eval.py --raw build/colorchecker.raw --out-dir build/color_eval
```

`color_eval.py` 根据原厂和生成的曲线输出 `report.json`、Log 16-bit、CST Rec.709 和 VA 预览图。它适合离线比较三组曲线，不能替代面板或真实 JPEG 测量。

### CLI 控制

在已启动交互式 QEMU 的终端环境中执行。下例假定对应的是 `build/full` 的布局。写入动作会改变仿真状态，验证原厂菜单路径时只用查询命令。

```bash
z52ctl=(python3 tools/z52_ctl.py --manifest build/full/manifest.json)
"${z52ctl[@]}" status
"${z52ctl[@]}" menu-status
"${z52ctl[@]}" persist-status
"${z52ctl[@]}" lv-status
"${z52ctl[@]}" log-status
"${z52ctl[@]}" arm
"${z52ctl[@]}" lut-set 4 rescan && "${z52ctl[@]}" lut-status
"${z52ctl[@]}" log-lut-set 2 force=1 rescan && "${z52ctl[@]}" log-lut-status
"${z52ctl[@]}" fc-set arri && "${z52ctl[@]}" fc-status
"${z52ctl[@]}" shutter-set leica && "${z52ctl[@]}" shutter-status
"${z52ctl[@]}" nraw-set low 4k3x2 force=1 && "${z52ctl[@]}" nraw-status
```

### 按键与时序

对应 `qemu-z63/hw/arm/nikon-z63-mcukeys.h`（Z5 II 5×6 `GPIOF` 矩阵与 GPIO 接线）：

| GUI 键盘快捷键 | 机身按键 / 功能 | `mcu-keys` Token |
| --- | --- | --- |
| `↑` / `↓` / `←` / `→` | 十字方向键（菜单导航） | `up` / `down` / `left` / `right` |
| `Enter` / 小键盘 `Enter` | `OK` 确认键 | `ok` |
| `M` / `I` / `D` / `P` | `MENU` / `i` 菜单 / `DISP` / `Playback` | `menu` / `i` / `disp` / `play` |
| `Backspace` / `Delete` | 删除键 (`Delete`) | `delete` |
| `V` | 照片 / 视频拨杆翻转（**保持态**，脚本用 `q.set_mcu(...)`，勿用 `q.key()`） | `lever=photo` / `lever=video` |
| `H` / `Space` / `R` | 半按快门 / 全按快门 / 视频录制键 | `half` / `full` / `movie` |
| `A` / `F1` / `F2` | `AF-ON` / `Fn1` / `Fn2` | `af-on` / `fn` / `fn2` |
| `=` / `-` | 放大 / 缩小 | `zoom-in` / `zoom-out` |
| `W` / `S` / `Q` / `E` | 副选择器（摇杆）上 / 下 / 左 / 右 | `ss-up` / `ss-down` / `ss-left` / `ss-right` |

通过 QMP `qom-set /machine mcu-keys "<token>"` 另支持：`iso`、`exp-comp`、`picture-ctrl`、`release-mode`、`ss-center`、`dial-main=±N`、`dial-sub=±N`（`1..127`）、`mode=AUTO|P|S|A|M|U1|U2|U3`、`power=on|off`。**注意区分两类控制**：普通按键通过 `q.key(...)` 发送按下与 `""` 释放；`lever=*`、`mode=*`、`power=*` 属于**保持态开关**，必须用 `q.set_mcu(...)` 写入且不能用 `""` 清零。

`release-mode` 对应 GPIOF 矩阵 (0,4)，MCU 报告 `+0x10` 使 `0x0A03FB48CC` 出现 `ID_SW1_RELEASE_MODE=0x08000000`。无卡仿真下原厂与补丁按住该键都不弹出释放模式栏，UI 测试改用 f1 把释放模式绑定到 i 菜单（见下文速查）。

以下为 TCG 环境的按键时长参考。主机负载会影响虚拟时间，完成条件以状态变化为准。

| 操作类型 | `hold`（按下时长） | `delay`（释放间隔） | 备注 |
| --- | ---: | ---: | --- |
| 常规方向键 (`up`/`down`/`left`/`right`) | `0.36s` | `0.25s`（`0.24–0.30s`） | 低于 `0.35s` 易漏键 |
| `ok` / 进入子页 (`right`) | `0.38s` | `0.50–0.80s` | 给子页渲染留足虚拟时间 |
| `menu` 首次唤醒 | `0.45s` | `0.90s` | 先确认窗口和截图，避免重复开关 |

### Z5 II QEMU 菜单坐标、光标记忆与纯方向键 C15 导航速查

在无头 QEMU 编写自动 UI 脚本时，以下已实测坐标与记忆规则可避免盲按错位：

1. **左侧标签栏 `screendump` 像素同步**（`1024×682` P6 PPM）：
   - 菜单已打开判据：`rgb(15, 350) < (60, 60, 60)`（深灰/黑色侧栏背景）；
   - 左侧标签栏 `x = 15` 黄色选中高亮条的 `y` 坐标依次为：照片 `45`、视频 `145`、自定义设定 `245`、回放 `345`、设定 `445`、网络 `545`、我的菜单 `645`。
2. **光标记忆规则**：
   - `0x01A` 照片拍摄、自定义设定分类与 `0x297` 设定菜单在同一次会话内**记住上次停留行**（例如 `0x01A` 初始在行 `0` 重置，进入画质模式再返回后，下次重开可能仍停在该项）；
   - 离开 `d3` 预拍设置页前，若直接按 `menu` 关闭菜单，下次重开会直接恢复到 `d3` 内页——须先按 **`left × 2`** 退回 `d` 分类再关菜单；
   - `f1`（自定义 `i` 菜单 12 宫格）须按 **`MENU`** 保存并退出（按 `left` 只是左移格子）。
3. **从顶部起算的可见位置（从 0 起算，用于手动按键）**：
   - **`0x01A` 照片拍摄**：`0`=重置、`1`=存储文件夹（无卡灰显）、`2`=文件命名、`3`=插槽 2 作用、`4`=影像区域、`5`=色调模式、`6`=图像品质（`0x02D`）。注意隐藏行，C1.20 原厂表中插槽 2 作用的索引为 6，图像品质为 9。自动导航使用表索引；
   - **`0x02D` 图像品质（13 项循环回绕列表！）**：`0=RAW+FINE★`、`6=RAW`、`10=NORMAL`（默认）、`12=BASIC`。**严禁盲目多按 `up` 试图顶到第 0 项**（会循环绕回尾部），必须按精确差值移动（`10→0`：`up × 10`；`0→6`：`down × 6`；`6→10`：`down × 4`）；
   - **自定义设定分类**：`0`=重置、`1=a`、`2=b`、`3=c`、`4=d`（进入 `d → row 2` 即 `d3` 预拍选项：预拍 `OFF/0.3s/0.5s/1s`，正拍 `MAX/1s/2s/3s`）、`5=e`、`6=f`（进入 `f → row 0` 即 `f1` 自定义 `i` 菜单；槽 0 默认 `Picture Control`，向下 `down × 24` 为 `レリーズモード` 释放模式，`down × 23` 为 `d3`）；
   - **`0x297` 设定菜单**：从顶部 `up × 1` 回绕至最底行「固件版本」；从最底行 `up × 3` 为「无存储卡时释放快门（`カードなし時レリーズ`）」（合成 `qemu/snor_user_z52.bin` 默认已是 `OK` / 允许释放）；`up × 13` 为「照相机声音」（`up × 12` 为静音模式，见坑 10）。
4. **纯方向键切换 C15 / C30（绕过未映射的 Z5 II 拨轮）**：
   - `z52_qemu_overlay.patch` 未重映射 Z5 II 的 `dial-main`/`dial-sub` 引脚；
   - 可通过 `f1` 将 `レリーズモード`（释放模式，`down × 24`）绑定到 `i` 菜单槽 0；随后在 LiveView 按 **`i → ok`** 即可呼出 7 格横向释放模式栏：`0=S, 1=CL, 2=CH, 3=CH+, 4=C15, 5=C30, 6=Self-timer`，方向键选中后按 `ok` 提交，再按 `i` 关闭回到 LiveView。
5. **QEMU SD 卡环境边界**：
   - `qemu-z63` 中 Z5 II SD1（`0x17820000`/`0x17828200`）在 `nikon-z63-storage.h` 硬编码 `CARD_INSERTED=0`，SD2（`0x17b00000`）为纯零 RAM，`cfexpress=on` 仅适用于 Z6 III，LiveView HUD 恒显示 `[ -E- ]`。`QSD1`/`QSD2` 仅为自制 Loader/LUT 内存邮箱，对原厂 FAT/VFS 不可见。因此任何需要真实 SD 卡落盘 DCIM `.NEF`/`.JPG` 与回放的用例均须在物理实机执行。

### RAM 轮询条件

| 状态结构 | 基址 (VA) | 关键轮询字段（字节偏移） | 典型用途 |
| --- | --- | --- | --- |
| `gate_state` | `0x0A165F0000` | `+0x00 magic (0x5A353247)`, `+0x08 state`, `+0x14 arm_source`, `+0x1C poll_count` | 确认补丁心跳存活及 `ARMED` 来源 |
| `persist_state` | `0x0A165F0040` | 位布局见[持久化](ARCHITECTURE.md#断电持久化) | 用 `persist-status` 查解码结果 |
| `menu_state` | `0x0A165F0060` | `+0x00 video_entry_cnt`, `+0x04 video_refresh_cnt`, `+0x08 open_custom_cnt`, `+0x0C sub_entry_cnt`, `+0x10 pick_cnt`, `+0x14 active_custom_idx` | **UI 导航同步核心判据** |
| `lv_pipe_ctrl` | `0x0A165F00C0` | `+0x00 fc_lut_va`, `+0x18 fc_frames`, `+0x1C log_lut_frames`, `+0x30 active_owner`, `+0x34 skip_count`, `+0x38 last_y_va`；配对 `gate` 缓存尾（`+0x61C`）`frame_seq`、`last_owner`、`last_bypass_reason` | 确认伪色/3D LUT WB 缓存路径、8 槽去重环、保留帧借用与仲裁状态（`z52_ctl.py lv-status`） |
| `raw_precapture` (`Z5RP`) | 同版 manifest `ram_slots["raw_precapture"]["va"]`（当前 `full` 为 `0x0A165F9DC0`） | `+0x00 magic (0x5A355250)`, `ver`, `warm_init_count`, `active_count`, `first_error` | 验证 RAW 预拍初始化与资源账本 |
| `isp_mipu_state` | `0x0A165FD000` | `+0x00 magic (0x5A354D50)`, `active`, `fit_count`, `s1_apply_count`, `s2_apply_count` | 验证 Photo LUT 硬件 `MIPU_LV` |
| `disp_va_state` | `0x0A165FE000` | `+0x00 magic (0x5A355641)`, `m0_owner`, `m1_override_active`, `upload_count`, `cb_inv_count` | 验证 Video Log LUT 硬件 View Assist |
| `png_service` (`Z5PN`) | 同版 manifest `ram_slots["png_service"]["va"]` | `+0x00 magic (0x5A35504E)`, `+0x04 version`, `+0x08 before_calls`, `+0x0C after_calls`, `+0x10 matched_calls`, `+0x14 paired_after`, `+0x18 replaced_calls`, `+0x1C passthru_after`, `+0x20 overflow_skips`, `+0x24 invalid_before` | 验证槽 43 公共 PNG 服务配对、替换计数与零溢出/零非法调用 |
| `loader_state` | `0x0A165FF000` | `+0x00 magic (0x5A353244)`, `+0x04 abi_version (3)`, `+0x08 loaded`, `+0x1C tick_count`, `+0x20 hook_count`, `+0x24 profile`, `+0x2C last_status`, `+0x30 probe_ticks`, `+0x34 done`, `+0x38 loader_id`, `+0x3C active_slots` | 验证 FXCore 常驻 Loader（ABI v3）状态机（`NO_FILE / BAD_HDR / BAD_ABI / BAD_ID / BAD_CRC / INIT_FAIL / SKIPPED / OK`）与注册数 |

- **四大同步模式**：
  1. **打开视频主菜单**：按一次 `menu` 后核对当前页，进入视频页时检查 `menu_state.video_entry_cnt` 增量及页号 `0x105`（同时证明 `.data` 菜单钩子已生效，尤其适用于 `WL.PATCH` 动态加载后的首测）。
  2. **叶级子页 `OK` 确认返回（`ok_and_wait_parent`）**：按 `ok` 前记录 `before_ent = video_entry_cnt`，轮询直至 `video_entry_cnt > before_ent`（自动等完尼康原生 OK 确认闪烁与 pop-back），再等待 `~0.4s` 稳定。
  3. **`0x111` 视频文件类型切换提示框**：选中原厂 N-RAW 按 `ok` 后，尼康原生会弹出约 **2–3s 信息提示框**（"画面尺寸/帧频可能会改变"）再返回父页；需轮询 `video_entry_cnt > before_ent` 最多 `9s`，超时则补按一次 `ok` 关闭提示框。
  4. **未知行位探测（如 `0x2D5` 照相机声音）**：按 `right` 前记录 `open_custom_cnt`，若未递增则 `left + down` 尝试下一行，避免依赖脆弱行号。


## QEMU 自动化与原始启动参数

日常使用 [qemu/run_z52.sh](../qemu/run_z52.sh)（完整 `qemu-system-aarch64` 参数、`mcu-wires` 与 `mcu-pins` 以该脚本为准；硬件差异见 [FIRMWARE_FORMAT](reference/FIRMWARE_FORMAT.md#qemu-机型适配与硬件差异)）。启动前确保运行目录无其他 QEMU 实例；仅在缺少副本或加 `--reset-settings` 时覆盖 `snor_run.bin`。

**启动完成判据**：轮询 `z52_run.log` 出现 `"direct input (live view)"` 后再等约 `3.5s`。

### QMP 单客户端与事件处理

- QEMU 的 `-qmp unix:.../qmp.sock,server,nowait` **同一时刻只服务一个 QMP 客户端**。
- **常见错误**：自动化脚本已长连接 `qmp.sock` 时，又通过 `subprocess` 调用 `python3 tools/z52_ctl.py status / menu-status`——`z52_ctl.py` 会重新连接同一个 `qmp.sock`，导致挂死或超时。
- **正确做法**：
  1. 在已有 QMP 连接上直接发 `human-monitor-command` 执行 HMP `xp /<N>wx <va>` 读取客体 RAM（与 [tools/qemu_harness.py](../tools/qemu_harness.py) 的 `Z52Qmp.read_words()` 逻辑一致）；
  2. `cmd()` 接收循环必须主动丢弃异步事件包（`if "event" not in r: return r`），防止 `STOP`/`RESUME`/`SHUTDOWN` 事件打乱请求-响应配对。

### GDB RSP 内存注入会暂停 QEMU（必须 `cont` 恢复）

- `tools/z52_ctl.py` 的 `loader-inject`、`vfs-stage`、`arm`/`disarm`、`*-set` 通过 GDB RSP（`127.0.0.1:1234`）写入客体内存；`QSD1`/`QSD2` 邮箱结构见 [z52_fs.h](../runtime/services/z52_fs.h) 与 [ARCHITECTURE](ARCHITECTURE.md#状态区周围的内存)。
- **子进程输出勿用未消费的 `PIPE`**：拉起 `run_z52.sh` / QEMU 时须将 `stdout`/`stderr` 重定向到日志文件或 `DEVNULL`，避免 64 KiB 管道写满阻塞 QEMU 主 I/O 线程。
- **强制规范**：GDB 写内存会隐式暂停 vCPU，完成后须经 QMP 发 `cont`（独立运行 `z52_ctl.py` 及 `inject_mailbox(..., qmp=q)` 已自动补发；自持连接时传 `--no-cont` 并统一 `cont`）。
- **截屏差异**：`scanout-dump` 仅在首次扫描输出时落盘一次（适合快速开机冒烟）；多步骤菜单/视觉回归请用 QMP `screendump` 按需实时连拍。

### 按状态导航和截图

[tools/qemu_harness.py](../tools/qemu_harness.py) 是 QEMU 通信与控制基础设施的唯一来源（[z52_ctl.py](../tools/z52_ctl.py)、[qemu_ptp_e2e.py](../tools/qemu_ptp_e2e.py) 与 [qemu_observer_e2e.py](../tools/qemu_observer_e2e.py) 均单向复用），提供无头进程上下文 `QemuSession`、QMP 单连接上下文 `Z52Qmp`（`connect_when_ready`）、瞬时按键 `key()`、保持态开关 `set_mcu()`、`screendump` 实时截图（纯 Python PPM 转 PNG，无第三方依赖）、`ok_and_wait_parent`、`wait_loader`、单次原子 GDB 会话 `GdbSession`/`inject_mailbox` 以及 `QSD2` 虚拟目录构造 `build_qsd2_image`/`vfs_stage_files`。从仓库根目录导入，全程复用一个 QMP 连接；下例演示动态注入补丁并导航查看照片图像品质（若上次停在其他页，先查 `menu.png` 和 `q.menu_state()` 定位父页）：

```python
from pathlib import Path
from tools.qemu_harness import RUN_DIR, Z52Qmp, inject_mailbox

with Z52Qmp.connect_when_ready(RUN_DIR / "qmp.sock") as q:
    q.wait_liveview(mode=0, timeout=30)
    inject_mailbox(b"Z52\\WL.PATCH", Path("build/sd_card/Z52/WL.PATCH").read_bytes(), qmp=q)
    print(q.wait_loader("OK"))
    q.press_and_verify("menu", lambda: q.menu_state() is not None,
                       hold=0.45, out_png=Path("/tmp/menu.png"))
    print(q.wait_menu_page(0x01A))
    print(q.navigate_menu([(0x01A, 9), (0x02D, None)],
                          out_png=Path("/tmp/quality.png")))
    q.press_and_verify("left", lambda: (s := q.menu_state()) is not None
                       and s.page == 0x01A and s.row == 9,
                       out_png=Path("/tmp/parent.png"))
    q.wait_cursor(0x01A, 9)
    q.key("half", hold=0.50, delay=0.10)
    q.wait_liveview(mode=0)
```

| 接口 | 完成条件和边界 |
| --- | --- |
| `menu_state()`、`wait_menu_page(page)`、`wait_cursor(page, row)` | 按 `0x403E6FCC → 0x403F63A4` 读取窗口栈顶。高 16 位是页号，窗口 `+0x32` 和 `+0x58` 的两个半字相加是绝对行。等待接口要求连续两次相同。无有效菜单窗口时快照为 `None`。共享叶页用 `items_va` 区分选项表。 |
| `navigate_menu(path)` | 起点是已打开的第一层，逐次按上下键并重新读行。允许越过隐藏行，遇越界、回绕或跨过目标就停。进入下一层前核对当前行事件表的右键 `0x2B2` 目标，动态分派或无法核实时停止。末项行号可为 `None`，保持原选择。不会在终点确认。 |
| `press_and_verify(key, verify)` | 条件应从假变真。按一次，检查状态和相对按键前的画面变化。面板原地切换可用 `before = q.read_words(MENU_VA, 8)[4]` 记录选择次数，条件检查计数改变和同版 manifest 对应的参数值。不要仅判断仍处于同一页。 |
| `wait_screen_stable(out_png, ...)` | 默认每 0.25 秒取样，连续 3 帧 RGB 一致。可传 `verify`、`before=上一帧` 和 `region=(x,y,w,h)`，比较区域内像素并保存完整帧。单独调用且不传基准时只能证明静止。动态颗粒、闪烁图标、时间码应避开，取景改用连续 `snap` 检查。 |
| `wait_liveview(mode)` | 照片 0、视频 1，省略接受任一模式。显示状态为 0/1 且同模式同显示单元的 DISP Direct Input Y 地址变化两次。可传 `counter_va` 改看同版已启用功能的 32 位取景帧计数。静态图、休眠或未启用功能不能凭一张截图证明换帧。 |

照片效果的像素检查使用 `build/colorchecker.raw` 和 1024×682 照片取景。按同版 `gen/z52_menu_gen.h` 找到 `photo_fx_mist`、`photo_fx_grain`（当前 full 行 20、21），核对各自右键事件进入 0x0BC。分别采集关闭、白柔 1、HP5 高、两者叠加以及黑柔 1 时的连续帧。半按退出后先检查 DISP 换帧，再检查 `wait_liveview(0, counter_va=photo_fx_va+0x40)`。比较灰阶边界区域 (185,380,15,10) 的亮度和灰块内部 (400,370,80,60) 的标准差、帧间纹理，排除徽标和对焦框。切视频后核对伪色计数增长、照片处理计数停止，回切照片再查处理计数和画面。

每次画面等待默认超时 12 秒，取景默认 15 秒。TCG 忙时可调大 `timeout`。画面等待超时会写同名 `.timeout.png`，未指定输出时写 `RUN_DIR/last_timeout.png`。先检查错误中的状态、末帧和当前连接上的 `query-status`，结合 Loader 的 `probe_ticks` 和功能帧数区分暂停、漏键和重绘延迟。不要直接重复提交。确认截图要同时查看标题、当前行和数值，尤其注意灰色过渡帧与错误层级。

## USB/PTP 调试通道（`--profile debug`）

完整架构、安全红线、四类传输后端（`--wpd`/`--usb`/`--usbip`/`--ssh`）、`z52_ptp.py` 全命令速查、标准 GDB RSP 实时桩与实机性能基准已独立成篇，见 [调试工具链](DEBUG_TOOLING.md)。

快速回归命令：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_ptp_e2e.py       # Stage 2 USB/IP 端到端
PYTHONDONTWRITEBYTECODE=1 python3 tools/qemu_observer_e2e.py  # Stage 3 观测/热探针/WP/BP/GDB E2E
python3 tools/z52_ptp.py --help-cmds                          # 离线查看全命令表
```

## 复核 ROM 调用点

以下示例从仓库根目录的 Python 环境执行。用 `Image` 读取 VA，再封装带可执行节的 ELF64，便于 `llvm-objdump-21` 显示正确的分支目标。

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

## 照片 LUT 与机内导入回归

宿主侧运行 `python3 -m unittest tests.test_in_camera_import tests.test_photo_lut tests.test_shutter_sound -v`，覆盖 `z52_ui_kit.c` 滚动列表、稀疏槽映射和二段确认删除、`z52_cube_fit.c` 拟合与 `.ZVL` v3 / `.ZPL` 烘焙以及 Neutral (`0x03C2`) Stage-0 底色注入。

在 QSD2 的 `IMPORT/VIDEO/` 放入超过一屏的 `.cube` 文件，选中测试 LUT 后直接进入目标槽位页（`.ZVL` v3 使用固定 Log `[64..192]` 色度窗，无需手选输入曲线），核对左键逐级返回、首次导入仅有 `S02 + New`、再次导入覆盖既有 `S02` 后视频 LUT 池参数更新，以及退出后菜单原行与 LiveView 换帧。

实机另用可替换测试槽将较大旧文件换成较小新文件，核对库文件长度、内容与重启后画面；双卡时把源文件和旧槽分开放，确认只更新旧槽所在卡。
