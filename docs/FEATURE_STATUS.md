# Z5 II C1.20 功能清单与路线图

本页是功能状态的唯一事实源。版本详情见 [CHANGELOG](CHANGELOG.md)，实现与命令见各专题。

状态说明：**通过**表示已在该环境验证；**—**表示不适用。QEMU 使用 SD 桩、JPEG 桩和 TCG 计时，无法替代实机写卡、成片与性能。

## 一、已实现功能

以下模块均在 `full` 预设中（`ui_zh` 改写原厂只读表，仅静态构建；`ptp_debug` / `observer` 仅 `--profile debug`）。

| 模块 | 功能简介 | 宿主 | QEMU | 实机 | 专题 |
| --- | --- | :---: | :---: | :---: | --- |
| 常驻 Loader（FXCore / ABI v3） | 刷一次的常驻加载器（冻结 ABI v3、`release\|debug` 隔离、128 槽单入口、`sd_mount_state` 挂载追踪），异常 100% 透传原厂 | 通过 | 通过 | 通过（`debug` 首刷已验；重构全程双档逐字节零漂移，免重刷） | [架构](ARCHITECTURE.md#挂点与加载) |
| `gate` | 开机门控、暖唤醒清零、SNOR 持久化、版本页 `0x2ED` 与取景管线仲裁 | 通过 | 通过 | 通过 | [架构](ARCHITECTURE.md#状态-ram) |
| `ui_zh` | 简体中文界面与英文 ASCII 字库修正（仅静态构建） | 通过 | 通过 | 通过 | [菜单](reference/UI_MENU.md#中日文界面下的双语-utf-8mode4与按脚本字库绑定) |
| `log` | Multi-Log 录制曲线（N-Log / S-Log3 / Log3G10，40 色色卡 ΔE00 校准） | 通过 | 通过 | 通过 | [ISP](reference/ISP_COLOR.md#视频录制曲线) |
| `log_lut` | 16 槽视频监看 LUT（`01: Rec.709` 硬件 DISP；`02..16` 机内 `.cube` 烘焙 `.ZVL` v3 17³ NEON 3D LUT，仅 Log 生效） | 通过 | — | 通过（H.265/N-RAW/回放/SDR 跳过） | [ISP](reference/ISP_COLOR.md#视频监看) |
| `photo_lut` | 16 槽照片 2A LUT（机内 `.cube` 拟合 4 档 `.ZPL`，原生 Neutral Stage-0 注入 + HUD `[PC] LUT`） | 通过 | 通过 | 通过 | [ISP](reference/ISP_COLOR.md#照片预览) |
| `photo_fx` | 白/黑柔光与 Fuji 400 / HP5 颗粒（实时取景 + 单拍 JPEG，HSFC+ C15/C30 自动旁路） | 通过 | 通过 | 通过（含 C15/C30 旁路） | [ISP](reference/ISP_COLOR.md#伪色与-jpeg) |
| `live_photo` | 连续实况照片（EXPEED 7 Wave5 1280×852 @ 20 Mbps 硬件 HEVC 滚环 + 48 kHz 立体声录音/热唤醒自愈 + Nikon 兼容容器 Apple `lpcm` / Android `mp4a` AAC-LC 双格式混流 + 真实 4:2:2 预览图 `udta/NCDT` + CAS 零 UAF 双线程采集/写卡解耦 + 快门静音 + 原厂 4 态开关子面板 + `DCIM/100LIVE_/` 冷启剔除/隐藏 + Stage 3B 单图回放 `◎ LIVE` 独立槽 2 徽标 + Stage 3C `REC` 键借壳原厂 MoviePlay `0x05CD` 有声回放，支持 Apple `LIVE####.MOV` 与纯 Android `LVP_####.JPG` Tail-View） | 通过 | 部分通过（PB `.data` 挂点、`REC` 位 `0x0A0341E9ED`、原厂 4 态开关与灰显跳过/防误触退出均已验，无真卡写盘/成片） | Stage 1/2 与 Stage 3A/3B/3C（Apple + 纯 Android 机内有声满幅回放、退播防卡死与删图重号首张修复，`debug` `0xd90aa21a`）已实机通过；双格式快取消抢占（`256 KiB` 突发 + `4.0 s` 排空）、原厂 4 态 RGBA 开关、父菜单短标与禁用行跳过/拦截（`debug` `0x5edd6842`）宿主与 QEMU 已验，待实机复验 | [架构](ARCHITECTURE.md#模块入口) |
| `false_color` | ARRI IRE / SmallHD IRE 实时取景伪色（60 FPS） | 通过 | 通过 | 通过 | [ISP](reference/ISP_COLOR.md#伪色与-jpeg) |
| `shutter_sound` | 16 槽电子快门音（3 内置 + 机内 `.wav` 转 `.ZSM`，静音模式自动旁路） | 通过 | — | 通过（含 500 ms 机内 WAV 导入与静音旁路） | [PITFALLS](PITFALLS.md#p-aud-01-电子快门无声) |
| `nraw_opengate` | FX 4K/6K 16:9 与 3:2 OpenGate N-RAW、4 档码率、兼容保存与 MP4 代理 SAR | 通过 | 通过 | 通过 | [传感器](reference/SENSOR_VIDEO.md) |
| `raw_precapture` | C15/C30 零重压缩 HE RAW 预拍，联动原生画质、释放模式与 d3 | 通过 | 通过（无写卡） | 通过 | [静照](reference/STILL_CAPTURE.md) |
| LiveView HUD | OpenGate 原生图标与槽 43 公共 PNG 服务（曲线名、`(FC)`/`(LUT)`、`[PC] LUT`） | 通过 | 通过 | 通过 | [菜单](reference/UI_MENU.md#liveview-hud-与原生菜单解锁隐藏开发指南可复用接口) |
| `ptp_debug` (`debug`) | FXP2 USB/PTP 调试、`VBAR_EL1` 兜底/黑匣子、日志流、3 核 HW WP/BP、2×256 KiB 异步 SD I/O、`shell` 与 GDB RSP | 通过 | 通过 | 通过（FXCore 重构后 `--wpd` `shell`/GDB/8 MiB 吞吐实机全通；热拔卡与录像写保护未在实机触发） | [调试工具链](DEBUG_TOOLING.md) |
| `observer` (`debug`) | EventTrace 事件追踪、LiveView NV12 ROI FrameSample 与 16 路运行时热探针 | 通过 | 通过 | 通过（FXCore 重构后实机全通零故障） | [调试工具链](DEBUG_TOOLING.md) |

已知限制：
- MP4 代理仅修正 SPS SAR（`27:32`），编码仍为 `1920×1080`，见[代理限制](reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法)。
- RAW 预拍仅支持 HE 压缩，C30 RAW+JPEG 长连拍受 SD 写速限制，见[带宽估算](reference/STILL_CAPTURE.md#内存池与带宽)。
- 连续实况照片已知局限：单飞门控下每张需约 `1.5 s` 后卷 + `~1.1–1.8 s` 后台合流（开机首秒缓冲未满 `12 帧` 前按快门不触发实况）；Apple `trak(mebx)` 内存裁剪依赖 `moov` 8 字节头未跨块读边界；纯 Android `LVP_####.JPG` 机内回放 `pb_fs_stat` 仍返回整文件长度（依赖 `MOVFS_P` 经虚表 `SEEK_END`/`read` 截断）；手机端 iOS/Android 相册导入兼容性尚未在实机导入手机验证。

## 二、待开发功能

以下方向仅有 ROM 线索，尚未实现；未经同意不新增常驻挂点。

| 候选方向 | 域 | 难度 | 已知线索与主要待解问题 | 依据 |
| --- | --- | --- | --- | --- |
| H.265 3:2 OpenGate | `video` | 中（高优先） | `3840×2560`/`4800×3200` 24–30p，待解缩放器、帧面步长、HEVC 描述符与回放尺寸 | [传感器](reference/SENSOR_VIDEO.md#h265-32-opengate) |
| 原生 3:2 方形像素 MP4 代理 | `video` | 中 | 需先比对实机 NEV/MP4 同帧裁剪，再追 ISP 缩放与编码输入 | [代理限制](reference/SENSOR_VIDEO.md#mp4-代理的限制与验证方法) |
| H.265 自定义码率 | `video` | 低–中 | 码率表 `0x428D03C8`；待解录制预算、分段与回放标记 | [传感器](reference/SENSOR_VIDEO.md#h265-自定义码率) |
| 变形宽银幕反挤压监看 | `display` | 中 | 1.33×–2.0× DISP Direct Input 窗口投影；待解 LCD/EVF/回放一致性 | [传感器](reference/SENSOR_VIDEO.md#变形宽银幕反挤压与高速视频) |
| 高级 Picture Control / 黑白滤镜 | `photo` | 中 | 复用 `MIPU_LV`，需与 Still ISP 和 `photo_lut` 隔离 | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| HDR PQ/HLG 转 SDR 监看 | `display` | 中 | DISP Curve A + 3×3 矩阵 + Curve B，待校准高光压缩与 EVF | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| 示波器 / 波形 / 直方图 / 斑马纹 | `display` | 中高 | WB 别名 + `z52_osd` 1/4 下采样，需满足 60 fps / ≤0.4 ms 预算 | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| 拍照实时伪色 | `photo` / `display` | 中 | 复用 8-bit NEON 伪色，需保护半按/释放/回放不污染 JPEG/RAW | [ISP](reference/ISP_COLOR.md#后续可开发功能) |
| ProRes 422 / RAW HQ | `video` | **高风险** | `BProResCodecService` 是否响应硬件编码器未证实，超时易卡死 | [传感器](reference/SENSOR_VIDEO.md#prores-422-hq422ltproxy-与-raw-hq) |
| 1080p 200/240p 高速视频 | `video` | **高风险** | Area 8 读出仅 672 行，画质与音视频同步待解 | [传感器](reference/SENSOR_VIDEO.md#变形宽银幕反挤压与高速视频) |

## 三、硬件边界与排除项

| 项目 | 结论 | 依据 |
| --- | --- | --- |
| FX 6K60 / FX 4K60 | 硬件不支持 | IMX410 12-bit 全宽约 30 fps；几何表无 FX 4K60 路径，见[移植边界](reference/SENSOR_VIDEO.md#z5-ii-与-z6-iii-移植边界) |
| 高速 14-bit（>16.6 fps） | 硬件不支持 | `0x41146A1C/6B0C` 限制全像素 14-bit ≤16.60 fps |
| Custom-DISP | 无需开发 | 原厂已内置 `d16`/`d17`/`g15`/`g16` |

## 四、资源预算

基线见 [CHANGELOG「当前版本」](CHANGELOG.md#当前版本)，全代码 `data = 0 B, bss = 0 B`，内存布局由 [layout.toml](../firmware/z52_c120/layout.toml) 统一维护（`patch.py --show-layout`）。

| 资源 | 容量 | 当前占用 | 余量 | 说明 |
| --- | ---: | ---: | ---: | --- |
| Loader 逻辑槽 | 128 槽 | `release`: 62 槽（109+9 点）；`debug`: 68 槽（121+9 点） | 60–66 槽 | `sd_mount_state` 6 点为 0 槽被动服务 |
| Loader 代码洞（`0x408D4000..0x408FFFFF`） | 180,224 B | `release`: 33,124 B；`debug`: 33,732 B | 146,492–147,100 B | 门控、FS、持久化、版本页、跳板（新增槽 10/15/18/21/22/23，须一次性重刷 `.bi`） |
| Loader 状态页（`+0xF000`） | 4,096 B | 2,480 B | 1,616 B | `st`/`ticks`/`hooks[128][2]`/`api`/`mount_gen` |
| 主功能区 State RAM（`+0x0100..+0xCFFF`） | 52,992 B | 46,464 B | 6,528 B | 禁入驱动专属区 `+0xD000..+0xEFFF`（8 KiB） |
| 扩展功能区 RAM（`0x0A16580000..0x0A1659BFFF`） | 114,688 B | 114,688 B | 0 B | `shutter_sound` 96 KiB + `live_photo` 16 KiB（后续新增模块自动落入 `patch_ext`）；顶 16 KiB（`0x0A1659C000`）为 UI 共享区与 ViewStack |
| 补丁扩容 RAM（`0x0A164C0000..0x0A1657FFFF`） | 768 KiB | `release`: 0 B；`debug`: `ptp_debug` 37 KiB + `observer` 64 KiB + SD 512 KiB | 功能区 155–256 KiB | 有效代码上限 `1.75 MiB`，零常驻 Loader 修改 |
| 共享 LUT 池（`0x0A165A0000..0x0A165DFFFF`） | 256 KiB | 192 KiB | 64 KiB | 照片 16 槽 + 拟合区 + 视频当前槽/暂存 + 临时区 |
| SNOR Word 1..4（`0x0F0B/20/2C/4B`） | 52 bit | 38 bit | 14 bit | 均为 u8 宿主项，见[持久化](ARCHITECTURE.md#断电持久化) |

| 模块 | `ram_bytes` | 逻辑槽 | SNOR 位 | 菜单入口 |
| --- | ---: | --- | --- | --- |
| `gate` | 1,600 | 17、53 | 管理四字 | 版本页 `0x2ED` |
| `log` | 3,584 | 43（经 `png_service`） | W1 8–9 | 视频 `0x105 → 0x114` |
| `false_color` | 64 | 经 `gate` | W1 0–1 | 视频 `0x105` 首屏 |
| `log_lut` | 1,024 | 43（经 `png_service`）、44、63 | W4 5–9 | 视频 `0x105 → 0x114` |
| `ui_zh` | 0 | — | — | — |
| `shutter_sound` | 98,304 | — | W3 8–12 | 设定 `0x2D5 → 0x2D7` |
| `photo_lut` | 1,024 | 3、4、7、9、12、13、43、49–52 | W4 0–4；W3 6–7 | 照片 `0x01A → 0x0BC` |
| `photo_fx` | 256 | 0、1、17、53 | W3 0–5 | 照片 `0x01A → 0x0BC` |
| `live_photo` | 16,384 | 10、14、15、21、22、23、34、43（经 `png_service`）、46、48、53 | W4 10–12；W2 0–1 | 照片 `0x01A` 子面板 |
| `nraw_opengate` | 32,592 | 24 槽（含共享槽 37） | W1 6–7/10–11；W2 8–12 | 原生 `0x111`、`0x113` |
| `raw_precapture` | 5,888 | 30–42（含共享槽 37） | — | 原生 `0x01A`、`0x02D` |
