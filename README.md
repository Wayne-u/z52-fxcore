<div align="center">

# Nikon Z5 II C1.20 自制固件工具链

简体中文 · [English](README.en.md)

**面向 Nikon Z5 II C1.20 的 FXCore 开源研究与 AArch64 补丁构建工具链**

支持 **一体化静态固件** 与 **FXCore 常驻加载器（冻结 ABI v3）+ SD 卡动态补丁** 双模式

[![Target](https://img.shields.io/badge/Target-Nikon%20Z5%20II%20C1.20-007ACC?style=flat-square)](#)
[![Arch](https://img.shields.io/badge/Arch-AArch64%20EXPEED%207-4B5563?style=flat-square)](#)
[![Runtime](https://img.shields.io/badge/Patch-Pure--RO%20(data%3D0%2C%20bss%3D0)-16A34A?style=flat-square)](#)
[![Project](https://img.shields.io/badge/Nature-Non--Profit%20%2F%20Research-EA580C?style=flat-square)](#公益性质与免责声明)

[主要功能](#主要功能features) · [快速开始](#快速开始) · [构建模式](#构建模式) · [机身菜单](#机身菜单速查) · [功能清单](docs/FEATURE_STATUS.md) · [文档索引](docs/README.md) · [开发规范](AGENTS.md)

</div>

---

> [!WARNING]
> **仅供技术研究与学习交流，风险自负。**
> - 本仓库**不包含**任何尼康原厂固件、密钥、私人转储或版权资产，所有原厂材料须由用户自行合法准备。
> - 默认固件包保留 `.DO_NOT_FLASH` 后缀。`.bi` 为 EXPEED 7 MAIN 镜像，可直接用于 QEMU。打包校验通过仅说明文件结构与预期一致，**不保证刷机安全**。
> - 动态模式要求机身 Loader 与 `WL.PATCH` 的 `loader_id` 严格一致；Loader 的 ABI 或槽表变化后需要重刷匹配的 `eg2270_loader.bi`。

---

## 主要功能（Features）

以下模块均已包含在 `full` 预设中，验证状态与硬件边界详见[功能清单](docs/FEATURE_STATUS.md)：

| 类别 | 功能 | 说明 |
| --- | --- | --- |
| **核心加载** | **FXCore 常驻加载器 + SD 动态补丁** | 刷一次常驻加载器（冻结 ABI v3、`--profile release\|debug` 隔离、128 槽单入口、`sd_mount_state` 挂载代次追踪），按 `loader_id` 配对加载 Pure-RO `SD:/Z52/WL.PATCH`；无卡、缺文件、校验失败或存在 `WL.SKIP` 时完全透传原厂行为 |
| **核心框架** | **门控与持久化 (`gate`)** | 开机门控、暖唤醒清零（含 64 KiB 主状态区与 128 KiB 扩展功能区 RAM）、类型化 SNOR 四字持久化（Word 1–4）与按需卡上双副本配置（`Z5CF`）、声明式双语菜单（8 层 ViewStack）、固件版本页（`0x2ED`）状态显示与声明式取景管线仲裁 |
| **视频曲线** | **Multi-Log (`log`)** | 在 N-Log 基础上新增 **S-Log3** / **Log3G10** 录制曲线，已用 40 色色卡完成 ΔE00 校准 |
| **视频监看** | **16 槽视频监看 LUT (`log_lut`)** | 内置 `01: Rec.709` 走 0% CPU 硬件 DISP View Assist；槽 `02–16` 机内直接从 `SD:/IMPORT/VIDEO/` 导入 `.cube` 并烘焙为 17³ 四面体 `.ZVL` v3 存入 `Z52/LIB/VIDEO/`；支持滚动选择、覆盖和删除；仅 Log 色调生效，SDR/H.264/HLG 自动跳过 |
| **视频拍摄** | **N-RAW OpenGate (`nraw_opengate`)** | 解锁 FX `6K`/`4K` 的 `3:2` OpenGate 与 `16:9` N-RAW（`24p`/`25p`/`30p`），提供 4 档码率（`Normal`/`Basic`/`Low`/`Fine`）、兼容保存及 MP4 代理 SAR 修正（`27:32`） |
| **照片调色** | **16 槽照片 3D LUT (`photo_lut`)** | 槽 `01–16` 机内直接从 `SD:/IMPORT/PHOTO/` 导入 `.cube`（OKLab 拟合 4 档 MIPU 2A 参数为 `.ZPL` 存入 `Z52/LIB/PHOTO/`）；支持滚动选择、覆盖和删除；`MIPU_LV` 取景与静照 `MIPU 2A` 硬件调色，支持 `25%`/`50%`/`75%`/`100%` 强度、原生 Neutral (`0x03C2`) Stage-0 底色注入隔离与 HUD `[PC] LUT` 图标 |
| **照片效果** | **柔光与胶片颗粒 (`photo_fx`)** | 白柔/黑柔（`1/4`、`1/2`、`1`）与胶片颗粒（Fuji 400 / HP5，`Low`/`Med`/`High`）；槽 53/17 保留帧实时取景预览、16 像素 NEON 内核与单拍 JPEG 预编码；Assist 下方 OSD 徽标 `(MIST)`/`(GRN)`/`(M+G)`；HSFC+ C15/C30 自动旁路取景预览、徽标与 JPEG，切回其他释放模式后恢复 |
| **实况照片** | **连续实况照片 (`live_photo`)** | EXPEED 7 Wave5 硬件 HEVC（`1280×852 @ 20 Mbps`）3 秒前后卷滚环 + 48 kHz 立体声录音（Apple `lpcm` `.MOV` / Android `mp4a` AAC-LC 内嵌 `LVP_####.JPG` 双格式或独立模式）+ 快门静音；统一归口 `DCIM/100LIVE_/` 冷启隐藏，回放显示 `◎ LIVE` 徽标，按 `REC` 键调用原厂 MoviePlay 机内有声回放 |
| **静照连拍** | **零重压缩 RAW 预拍 (`raw_precapture`)** | 在 `C15`/`C30` 下解锁零重压缩 HE `RAW+NORMAL` / `RAW` 预拍，联动原生图像品质、释放模式与 `d3` 预拍时长 |
| **取景辅助** | **实时取景伪色 (`false_color`)** | 支持 `ARRI IRE` / `SmallHD IRE`，60 FPS 实时渲染（开启时自动暂停视频监看 LUT） |
| **音频定制** | **16 槽电子快门音 (`shutter_sound`)** | 48 kHz 16-bit 立体声，内置 `01–03`（`Leica M`、`Mech DSLR`、`Film Click`）+ 槽 `04–16` 机内直接从 `SD:/IMPORT/SOUND/` 导入 `.wav`（转为 `.ZSM` 存入 `Z52/LIB/SOUND/`）；静音模式自动灰显 |
| **界面增强** | **中文界面与 LiveView HUD (`ui_zh` / HUD)** | 简体中文界面与英文 ASCII 字库修正（`ui_zh` 仅静态构建）；HUD 显示 `6K`/`4K` OpenGate 图标、`S·LOG3`/`LOG3G10` 曲线名、`(FC)`/`(LUT)` 徽标与 `[PC] LUT` 优化校准图标 |
| **开发调试** | **USB/PTP 调试与观测 (`--profile debug`)** | 仅 `debug` 档包含（`release` 零代码零漂移）：`WL.DBG` 门控、交互终端 `z52_ptp.py`、标准 AArch64 GDB RSP、3 核硬件断点/观察点、EventTrace / 热探针与 2×256 KiB 异步 SD 读写，详见[调试工具链](docs/DEBUG_TOOLING.md) |

> [!NOTE]
> **已知限制**：MP4 代理仅修正 H.264 SPS 的 SAR（编码分辨率仍为 `1920×1080`）；RAW 预拍仅支持 HE 压缩，长时间 C30 RAW+JPEG 连拍可能受 SD 写速限制而积压；照片柔光/颗粒在 HSFC+ C15/C30 下暂停取景预览与徽标（JPEG 同样旁路），切回其他释放模式自动恢复。硬件限制（如 FX 6K60/4K60 不支持）与待开发路线见[功能清单](docs/FEATURE_STATUS.md)。

---

## 快速开始

从仓库根目录运行。需要 Python 3、`cryptography`、支持 `aarch64-none-elf` 的 `clang` / `llvm-objdump-21` / `llvm-readelf-21`，以及本地只读原厂材料 `local/origin_bin/Z5_2_0120.bin`、`local/unpacked_z52/`、`local/keys_backup/`（`local/` 已加入 `.gitignore`，切勿提交或分享密钥、原厂镜像与私人转储）。仅做宿主测试或 QEMU 仿真且无 `local/keys_backup/` 时，只要有 `local/unpacked_z52/eg2270_0120i0.bi`，可加 `--eg-only` 产出 `eg2270_*.bi` 与 `loader_manifest.json`（跳过加密 `.bin` 重打包）并继续 `--build-patch`。

```bash
python3 patch.py --list
python3 patch.py --preset full --dry-run
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

| 预设 / 组合 | 包含模块 | 说明 |
| --- | --- | --- |
| `base` | `gate` | 核心门控、持久化、版本页与取景帧基础设施 |
| `log` | `base` + `log` | Multi-Log 录制曲线（N-Log / S-Log3 / Log3G10） |
| `default` | `log` + `ui_zh` | 加简体中文界面与字库修正（仅静态构建生效） |
| `full` | 全部 11 个已实现模块 | 含 `gate`、`log`、`false_color`、`log_lut`、`ui_zh`、`shutter_sound`、`photo_lut`、`photo_fx`、`nraw_opengate`、`raw_precapture`、`live_photo` |

单模块验证可用 `python3 patch.py --features log_lut --dry-run`，依赖解析器会自动补齐 `gate`、`log` 并校验 RAM 与镜像编辑范围。

---

## 构建模式

| 场景 | 构建模式 | 必须一起归档的配对文件 |
| --- | --- | --- |
| QEMU 集成调试、启用 `ui_zh` 改写原厂只读表 | 静态一体化（`--preset full`） | `eg2270_full.bi`、加密包（含 `.DO_NOT_FLASH`）、`manifest.json` |
| 首次部署 FXCore 常驻加载器或变更常驻槽表/ABI/构建档案 | 先 `--build-loader`，再 `--build-patch`（默认 `--profile release`） | `eg2270_loader.bi`、`loader_manifest.json`、`Z52/WL.PATCH`、`patch_manifest.json` |
| 机身已是匹配 `loader_id` 的常驻加载器（ABI v3），仅更新动态策略 | 指定已刷入版本的 `--loader-manifest` 重新 `--build-patch` | 原 `loader_manifest.json`、新 `Z52/WL.PATCH`、`patch_manifest.json` 与 `gen/` |

> [!TIP]
> 同一个 `full` 预设在动态与静态模式下分工不同：动态模式下 `gate` 常驻于 Loader，`ui_zh` 修改原厂只读字库/指针表，无法仅靠 SD 补丁安装。详见[构建流程](docs/ARCHITECTURE.md#从构建命令到相机启动)。

**1. 静态一体化固件**（无需 `SD:/Z52/WL.PATCH`，换卡或机内格式化不丢失功能；也适合 QEMU 直接启动，MAIN 输出至 `build/full/eg2270_full.bi`）：

```bash
python3 patch.py --preset full --out-dir build/full --emit-fxpatch
```

**2. FXCore 常驻加载器（ABI v3）+ 动态补丁**（默认 `--profile release`、`--target z52_c120`，构建前校验 ABI v3 loader manifest，验证通过后原子写出 `WL.PATCH`；开发调试可传 `--profile debug`，输出隔离至 `build/loader_debug` / `build/sd_card_debug` 并拥有独立 `loader_id`）：

```bash
python3 patch.py --build-loader --out-dir build/loader --emit-fxpatch
# 无密钥仅构建 QEMU 用 eg2270_loader.bi + loader_manifest.json（跳过加密 .bin，与 --emit-fxpatch 互斥）：
# python3 patch.py --build-loader --out-dir build/loader --eg-only
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_card
```

**3. 终端用户无密钥还原（`.fxpatch` / `z52.ciphertext-patch/v1`）**：开发者侧 `--emit-fxpatch` 仅在 `verify_package_pair` 通过后生成无密钥密文差分归档（不含密钥、盐或未改动原厂明文）。终端用户无需密钥、LLVM 或任何第三方库，仅凭官方原厂 `Z5_2_0120.bin` 与 `.fxpatch` 即可逐字节还原出校验后的固件包：

- **图形界面（跨平台离线单文件）**：直接用 Windows / macOS / Linux 现代浏览器离线双击打开 [tools/z52_patcher.html](tools/z52_patcher.html)（零外链零上传、跟随系统深浅色、支持中/英文切换、内置纯 JS SHA-256 离线引擎、默认保留 `.DO_NOT_FLASH` 安全后缀，并附带可选 `WL.PATCH` ABI v3 / `loader_id` 配对核验与特色功能一览）。
- **命令行（纯标准库 CLI，带 `fsync` + 落盘整文件回读校验）**：

```bash
# 查看 .fxpatch 元数据（profile、loader_id 或 static 模式提示）
python3 tools/z52_patcher.py inspect Z5_2_0120_loader.fxpatch

# 从官方原厂固件还原（适用于 Loader 或静态 full 的 .fxpatch）
python3 tools/z52_patcher.py apply Z5_2_0120.bin Z5_2_0120_loader.fxpatch
```

- **配对与透传**：Loader 拒收 `loader_id` 不符或 CRC 错误的补丁。无卡、缺文件、校验失败或存在 `Z52/WL.SKIP` 时完全透传原厂行为。FAT32 卡上的 8.3 短名 `WL~1.PAT` / `WL.PAT`、`WL~1.SKI` / `WL.SKI` 同样识别。
- **保留历史 manifest**：切勿覆盖已刷入机身版本的 `loader_manifest.json`，构建器只能校验指定清单，无法直接读取机身。

### SD 卡目录结构

```text
IMPORT/                     用户放入的原始文件（机内只读，导入和删除均不修改源文件）
├── PHOTO/*.cube            待导入的照片 3D LUT（17³ / 33³ / 65³ .cube）
├── VIDEO/*.cube            待导入的视频监看 3D LUT（17³ / 33³ / 65³ .cube）
└── SOUND/*.wav             待导入的电子快门音（8/16/24-bit 单声道/立体声 .wav）

Z52/
├── WL.PATCH                动态补丁（Pure-RO，与机身常驻加载器 ABI v3 的 loader_id 严格配对）
├── WL.SKIP                 可选：存在时跳过补丁并透传原厂（常驻加载器仍保留）
├── WL.DBG                  可选（仅 --profile debug）：存在时开启 FXP2 USB/PTP 调试通道
└── LIB/                    机内导入后自动生成的库文件（删除槽位仅删此目录对应文件）
    ├── PHOTO/S01..S16.ZPL  照片 3D LUT（3,264 B，含 4 档 MIPU 2A 硬件参数）
    ├── VIDEO/S02..S16.ZVL  视频监看 LUT（20,036 B，.ZVL v3 17³ 四面体 3D LUT）
    └── SOUND/S04..S16.ZSM  电子快门音（≤96,064 B，最长 500 ms 48 kHz 16-bit 立体声 PCM；兼容旧 7,776 B）
```

### 回退与停用

1. 等写卡指示灯熄灭后正常关机，写入期间不要拔卡或断电。
2. 在 SD 卡放入 `Z52/WL.SKIP`（或短名 `WL~1.SKI`）后开机，固件版本页显示 `Loader v3 (WL.SKIP)` 即表示已停用全部动态功能并透传原厂。也可以换成同 `loader_id`、不含某个模块的 `WL.PATCH`。
3. 停用前若使用过 6K 或 OpenGate N-RAW，建议先切回普通 FX 4K 16:9 再关机，见[视频开机规则](docs/reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理)。
4. 退回旧版常驻 Loader 或原厂固件需要重刷对应的包，只替换 `WL.PATCH` 不够。

---

## 机身菜单速查

| 机身路径 | 选项与行为 |
| --- | --- |
| 照片拍摄 → `照片 LUT` | 滚动选择 `关闭` 或已导入槽 `01–16`（随 SNOR Word 4 掉电保存） |
| 照片拍摄 → `导入照片 LUT` | 从 `SD:/IMPORT/PHOTO/` 浏览 `.cube` 并导入至槽 `01–16`，或二段确认删除已导入槽位（不动源文件） |
| 照片拍摄 → `LUT 强度` | `25%`、`50%`、`75%`、`100%`（随 SNOR Word 3 掉电保存） |
| 照片拍摄 → `柔光滤镜` | 两行面板：第一行 `类型` 循环 `关`/`白柔`/`黑柔`，第二行 `强度` 循环 `1/4`、`1/2`、`1`；预览与 JPEG 共用强度，C15/C30 下不显示预览与徽标 |
| 照片拍摄 → `质感噪点` | 两行面板：第一行 `风格` 循环 `关`/`FUJI400`/`HP5`，第二行 `强度` 循环 `弱`/`中`/`强`；动态颗粒预览随新帧换种子，C15/C30 下不显示预览与徽标 |
| 照片拍摄 → `动态照片` | 三行面板：第一行 `格式` 循环 `关`/`Apple`/`安卓`/`双模`，第二行 `实况录音` 原厂二值开关，第三行 `快门静音` 原厂二值开关（`格式=关` 时后两行灰显跳过）；回放带 `◎ LIVE` 徽标，按 `REC` 键机内有声回放 |
| 照片拍摄 → 图像品质 + 释放模式 `C15`/`C30` + `d3` | 无新增菜单。C15/C30 下图像品质可选 `RAW+NORMAL` / `RAW` / `NORMAL`，d3 设置预拍时长 |
| 视频拍摄 → `Log 设置` | `N-Log`、`S-Log3`、`Log3G10` |
| 视频拍摄 → `视频 Log LUT` | 滚动选择 `关闭`、内置 `01: Rec.709`（硬件 DISP）或已导入槽 `02–16`（SNOR Word 4，17³ 3D LUT），仅 Log 色调生效（SDR/H.264/HLG 自动跳过）；开启伪色时暂停 |
| 视频拍摄 → `导入视频 LUT` | 从 `SD:/IMPORT/VIDEO/` 浏览 `.cube` 并导入至槽 `02–16`，或二段确认删除已导入槽位 |
| 视频拍摄 → `曝光色彩` | `关闭`、`ARRI IRE`、`SmallHD IRE` |
| 视频文件类型 → `N-RAW` → 画面尺寸/帧频 | FX `6K`/`4K` 的 `3:2` 与 `16:9`（`30p`/`25p`/`24p`） |
| 视频拍摄 → `视频品质 (N-RAW)` | `正常`、`基本`、`低`、`精细`，估算见[N-RAW 写入量](docs/reference/SENSOR_VIDEO.md#n-raw-四档写入量估算) |
| 设定 → 照相机声音 → `自定义快门音` | 滚动选择 `关闭`、内置 `01–03`（`Leica M`/`机械单反`/`Film Click`）或已导入槽 `04–16`（SNOR Word 3）；静音模式自动灰显 |
| 设定 → 照相机声音 → `导入快门音` | 从 `SD:/IMPORT/SOUND/` 浏览 `.wav` 并导入至槽 `04–16`，或二段确认删除已导入槽位 |
| 设定 → 固件版本 | 底部第 4 行显示 `WL`（`Loader v3 + Patch OK (<T>T/<H>H)`、`debug` 档标注 `[DBG]` 等状态）或 `CF`（静态构建） |

---

## 导入 LUT 与快门音

照片 LUT、视频监看 LUT 与自定义快门音均支持**机内直接从 SD 卡导入**，无需电脑端预转换：

1. 将标准 `.cube`（`17³`/`33³`/`65³`）或 `.wav`（8/16/24-bit，单声道/立体声）直接拷贝到 SD 卡对应目录：`IMPORT/PHOTO/`、`IMPORT/VIDEO/`、`IMPORT/SOUND/`。
2. 在机身菜单进入 `导入照片 LUT`、`导入视频 LUT` 或 `导入快门音`。上下滚动，右键或 OK 进入，左键逐级返回并恢复上一层光标。文件列表最多显示 64 个匹配文件，优先显示文件名。
3. `+ 新建` 使用首个可写空槽。覆盖时直接选已有槽，核对 `确认覆盖 Sxx?` 后再按 OK。左键取消确认。保存至 `Z52/LIB/`，无需先删除。
4. 照片 LUT 自动注入原生 Neutral（`0x03C2`）Stage-0 完整配方并隔离机身优化校准与云创滤镜。删除槽位采用二段确认，仅删除 `Z52/LIB/` 下的库文件，**不触碰 `IMPORT/` 源文件**。

旧 NEF 可通过 [nx-jpeg](tools/nx-jpeg/README.md) 批量导出原尺寸 16 位 TIFF；`tools/prepare_wav.py --gen-builtin` 仅用于重新生成内置 3 组快门音源码表。

---

## 仓库结构

仓库分为电脑端与相机端两部分。电脑端 Python 解析只读原厂镜像、解析功能依赖、生成 C 代码与跳板并打包校验；相机端纯只读 AArch64 代码（`data=0 B, bss=0 B`）负责启动门控、菜单交互、硬件驱动与原厂调用点回调。

<details>
<summary>展开查看完整目录结构</summary>

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                       构建入口：静态固件、FXCore 常驻加载器、动态 WL.PATCH（--target / --profile release|debug）
├── firmware/z52_c120/             第一层：Z5 II C1.20 目标单一事实源（纯目标事实）
│   ├── layout.toml / layout.py    RAM/ROM/洞分区预算与自动生成 C 头源
│   ├── profile.py                 TargetProfile 单源目标描述与能力/预算表
│   ├── package.json               原包指纹、5 成员列表与段偏移
│   ├── symbols.py / fw_api.h      Python 与 C 共用的原厂函数、数据与挂点
│   ├── loader_slots.py            ABI v3 稀疏逻辑槽表（128 槽单入口）
│   ├── menu_catalog.py / png_catalog.py / settings_catalog.py   原生菜单、槽 43 PNG 图标组与 SNOR 四字目录
│   └── z52_*_addrs.h              MMU、DISP、MIPU、OG、HUD、PTP 与静照纯硬件常量
├── z52patch/                      第二层：电脑端构建器（目标无关）
│   ├── target.py / plan.py        TargetProfile（load_target）、模拟目标隔离与统一只读 BuildPlan
│   ├── image.py / builder.py      VA↔偏移转换、原值校验、emit_target_headers、RamAllocator 与 TextSlotAllocator
│   ├── hooks.py / slots.py / manifest.py / wl_patch.py   静态跳板、ABI v3 槽表/清单校验、WL52 链接与原子发布
│   ├── ui_schema.py / menu_gen.py 声明式双语控件/页面校验、菜单与事件表生成
│   ├── settings_gen.py / png_gen.py / lv_gen.py   类型化设置、公共 PNG 覆盖与 LiveView 管线仲裁校验
│   ├── linker.py                  AArch64 Pure-RO（data=0, bss=0）共用重定位与链接器
│   └── crypto.py / package.py / verify.py / cipher_patch.py   解包、重打包、校验与无密钥 .fxpatch
├── runtime/                       第二层：相机端公共服务（Pure-RO，零 libc/libm，五子目录职责隔离）
│   ├── core/                      z52_gate、z52_loader、z52_fwver、z52_ram.h、z52_mem.h
│   ├── services/                  z52_persist、z52_fs/fs_replace、z52_settings、z52_card_cfg、z52_lut_io、z52_str
│   ├── drivers/                   z52_lv_pipe/lut3d、z52_disp_va、z52_isp_mipu/still、z52_still、z52_hud、z52_osd、z52_png_service
│   ├── ui/                        z52_menu_kit、z52_ui_kit、z52_ui_bars、z52_view_stack、widgets/*、z52_i18n.h
│   └── codecs/                    z52_cube_fit（photo/video）、z52_wav_io（按需链接，不依赖 ui/）
├── features/                      第三层：业务与调试功能策略（禁止裸地址、跨功能包含与绕过驱动直访状态）
│   ├── __init__.py                ALL_FEATURES、PRESETS 与冲突/依赖解析
│   ├── core/                      gate、ui_zh
│   ├── video/                     log、log_lut、nraw_opengate（核心 / nraw_menu / nraw_hooks）
│   ├── photo/                     photo_lut、photo_fx（主体 / photo_fx_kernel）、raw_precapture
│   ├── display/                   false_color
│   ├── audio/                     shutter_sound
│   └── debug/                     ptp_debug（任务/访存/USB）、observer（EventTrace/采样/热探针；仅 debug 档）
├── tests/                         宿主单测（tests/helpers.py 统一底座）、Unicorn 切片与 C 故障注入回归
├── tools/                         selftest、check_docs、z52_patcher（CLI + 离线 HTML）、z52_ptp + tools/ptp/*、qemu_harness + z52_ctl
├── qemu/                          仿真器补丁、合成 SNOR、NAND 初始化与启动脚本
├── docs/                          文档，入口见 docs/README.md
└── build/                         本地生成的镜像、补丁、manifest 与中间文件
```

</details>

新增或修改功能前先读[开发规范](AGENTS.md)和[架构说明](docs/ARCHITECTURE.md)，可以从[伪色声明](features/display/false_color/feature.py) → [回调](features/display/false_color/false_color.c) → [取景驱动](runtime/drivers/z52_lv_pipe.c)这条最短的链路读起。遇到问题先查[按现象排查](docs/PITFALLS.md#按现象排查)。

---

## 参考项目

[WonderLantern](https://github.com/WonderLantern/wonder-lantern-z30) · [z63patch](https://github.com/RdWing/z63patch) · [NikonFirmwarePatch](https://github.com/XinmiaoZhao/NikonFirmwarePatch) · [Z63-Ultra](https://github.com/J-X-C-Z/Z63-Ultra)

---

## 公益性质与免责声明

本项目为**个人兴趣驱动的公益、非盈利开源研究项目**，旨在分享相机固件逆向与系统开发的技术思路：

- **非盈利**：所有代码与文档免费开源，不出售任何固件、刷机包或付费解锁服务。
- **不担保、不担责**：本项目按“现状”（AS IS）提供，作者不对任何因使用、修改、构建或刷入本项目相关产物所导致的相机损坏、变砖、数据丢失、拍摄失败或保修失效等直接或间接损失承担任何责任。是否使用及一切后果均由使用者自行承担。
- **版权声明**：本项目与 Nikon Corporation 无任何关联；“Nikon”、“EXPEED”、“N-Log”、“N-RAW” 等商标归原权利人所有。

---

## 自愿捐赠

如果你觉得这个项目对你有帮助，且愿意支持后续开发维护，欢迎自愿请我喝杯咖啡。**所有捐赠将主要用于补贴 AI 订阅费等日常开发开销。**

> 捐赠完全自愿，**不构成任何服务承诺、商业交易或售后担保**；即使不捐赠也可以自由使用本项目的全部开源内容。

<div align="center">
  <img src="docs/assets/donate_alipay.jpg" alt="支付宝收款码" width="260" />
  <br />
  <sub>支付宝扫码自愿赞助（感谢支持公益开源）</sub>
</div>
