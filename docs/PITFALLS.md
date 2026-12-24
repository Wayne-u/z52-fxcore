# 故障根因

每条按“现象 → 根因 → 修法”记录已定位的问题，保留关键条目 ID 供引用。操作步骤见[测试指南](TESTING.md)，版本对应见 [CHANGELOG](CHANGELOG.md)。

## 按现象排查

| 现象 | 条目 |
| --- | --- |
| 读写 `.data` 得到全零或错位字节 | [P-ROM-01](#p-rom-01-data-地址换算) |
| 链接报 `.data` / `.bss` / `.data.rel.ro` 不允许 | [P-ROM-02](#p-rom-02-纯只读约束) |
| 实机找不到 `WL.PATCH`，或报 `BAD_ABI` / `BAD_ID` | [P-LDR-01](#p-ldr-01-fat32-短文件名回退)、[P-LDR-02](#p-ldr-02-loader-配对与重刷条件) |
| 首次刷写后释放模式键不弹栏，重新插卡恢复 | [P-LDR-04](#p-ldr-04-首次加载时的-sd-探测) |
| 已加载 `debug` 补丁时直接刷 `.bin` 卡死在 20%–30% | [P-LDR-05](#p-ldr-05-已加载-debug-补丁时直接机内刷机卡死在-2030) |
| `after` 回调改不动出参 | [P-LDR-03](#p-ldr-03-after-阶段看不到被覆写的出参) |
| 子页黑屏、实体 OK 无效、留页不刷新、小写 `q` 变图标 | [P-UI-01](#p-ui-01-菜单与字库诊断入口) |
| 照相机声音灰显，进不了 Shutter sound | [P-UI-02](#p-ui-02-照相机声音灰显) |
| 版本页底部状态不显示 | [P-UI-03](#p-ui-03-版本页的-16-位-ui-标志) |
| 首次进菜单左侧标题空白 | [P-UI-04](#p-ui-04-首次进入菜单时标题空白) |
| 实机取景掉到约 3 FPS，QEMU 正常 | [P-LV-01](#p-lv-01-非缓存-dram-导致实机掉帧) |
| 伪色花屏、底部越界、红灰或绿粉闪烁 | [P-LV-02](#p-lv-02-disp-格式裁剪与重复帧) |
| JPEG 预编码连拍漏处理 / QEMU 读不回 JPEG 寄存器 | [P-LV-04](#p-lv-04-jpeg-同地址去重与-qemu-只写寄存器) |
| 照片柔光/颗粒有徽标但取景无变化或叠加闪烁 | [P-LV-06](#p-lv-06-照片效果有徽标但取景无变化)、[P-LV-07](#p-lv-07-柔光叠加-hp5-高时偶发闪烁) |
| Loader 模式下 LUT 槽全显示 Empty | [P-CLR-03](#p-clr-03-lut-槽全显示-empty) |
| View Assist 或监看 LUT 不生效、互相覆盖 | [P-CLR-01](#p-clr-01-view-assist-双槽位与-g14) |
| S-Log3 / Log3G10 的纯蓝变死黑 | [P-CLR-02](#p-clr-02-宽色域蓝原色的负亮度截断) |
| 照片 LUT 开启后受云创滤镜/原厂优化校准串色 | [P-CLR-09](#p-clr-09-照片-lut-底色隔离与-s2-指针) |
| 切画幅后返回取景卡死或尺寸不对 | [P-NRAW-01](#p-nraw-01-画幅切换与几何同步) |
| N-RAW 一按录制就中断、H.265 预览花屏（云端版正常） | [P-PER-01](#p-per-01-持久化字写入-u32-视频设置项) |
| C15/C30 RAW 拍完卡死、卡上无文件 | [P-STILL-01](#p-still-01-raw-预拍拍后卡死且无文件) |
| 6K 或 3:2 下快速关开机后释放模式栏不弹 | [P-PWR-02](#p-pwr-02-快速关开机后释放模式栏不弹) |
| 关机数秒再开，视频预设回退 | [P-PWR-03](#p-pwr-03-关机后视频预设回退) |
| 电子快门无声 | [P-AUD-01](#p-aud-01-电子快门无声) |
| QEMU 中 N-RAW 报未建模写入、Log 不生效、QMP/GDB 卡住 | [P-QEMU-01](#p-qemu-01-qemu-仿真与调试限制) |

## 构建与 ROM

### P-ROM-01 `.data` 地址换算

- **现象**：读写 `.data` 页描述符（如 `0x0A028C35D0`）得到全零或错位字节。
- **根因**：`.text`/`.rodata` 基址 `0x40160000` 对应文件偏移 0，而 `.data` VA `0x0A02808000` 对应文件偏移 `0x482B000`（`DATA_DELTA = 0x9FDFDD000`），手算易错。
- **修法**：统一用 `z52patch.image.Image`（`read`/`u32`/`u64`/`put`）或 `va_to_offset()` 访问；反汇编用[带可执行节的 ELF](TESTING.md#复核-rom-调用点)，勿向 `llvm-objdump-21` 传 `-b binary` 或 `--adjust-vma`。

### P-ROM-02 纯只读约束

- **现象**：在 `runtime/` 或 `features/` 加了可写静态变量或 `static const char *paths[]` 后，链接报 `Mutable or non-PROGBITS section not allowed`。
- **根因**：代码位于只读执行区，`z52patch/linker.py` 强制 `data=0 B, bss=0 B`。
- **修法**：可变状态放固定 RW RAM（状态区、`RamAllocator` 槽位、驱动专属页），用 `magic` 懒初始化；指针表写为 `static const T *const` 或内联分支。

## Loader

### P-LDR-01 FAT32 短文件名回退

- **现象**：exFAT 卡能识别 `Z52\WL.PATCH`，部分 FAT32 卡上 `fw_fs_file_exists` 返回不存在。
- **根因**：`.PATCH`、`.SKIP` 超出 8.3 规范，短名目录项映射为 `WL~1.PAT` / `WL.PAT`。
- **修法**：[runtime/core/z52_loader.c](../runtime/core/z52_loader.c) 按序回退探测：`WL.PATCH` → `WL~1.PAT` → `WL.PAT`；`WL.SKIP` → `WL~1.SKI` → `WL.SKI`。

### P-LDR-02 Loader 配对与重刷条件

- 打包时由 `compute_loader_abi_hash()` 计算并回填只读常量 `z52_loader_id_const`。
- 遇 `BAD_ID (0x06)` 或 `BAD_ABI (0x05)` 时，核对生成补丁所用 `loader_manifest.json` 与机身已刷 Loader。
- 新增跳板、改跳板类型或改常驻代码都会改变 `loader_id`，须重刷匹配的 `eg2270_loader.bi`；仅复用现有槽只需更新 `WL.PATCH`。

### P-LDR-03 `after` 阶段看不到被覆写的出参

- **现象**：`nraw_opengate` 的码率/几何函数或 `MIPU_LV` 输出指针只挂 `after` 时改不动输出。
- **根因**：`void fn(const ctx *x0, out_buf *x1)` 的 callee 会覆写 `x1`，`after` 拿不到原始出参指针。
- **修法**：成对注册 `before` + `after`，在 `before` 捕获原始指针（按核存入 RAM 或借 `regs[6..7]` 传递）。NCTG 只写 `a1` 并以 `*(uint32_t *)(a0 + 0x20) == 6`（N-RAW）门控。

### P-LDR-04 首次加载时的 SD 探测

- **现象**：首次刷写加载后释放模式键不弹连拍栏，重新插卡后恢复。
- **根因**：在原厂卡初始化完成前访问 SD 并在启动挂点 `0x40E86A04` 轮询，竞争卡状态与按键路径。
- **修法**：移除启动轮询；`z52_fs.c` 先非阻塞检查 `FW_SD_SLOT_INIT_DONE_VA`（`0x0A04A7F980[slot]`），配合 `load_in_progress` 守卫与 `READ_ERR` 有界重试；LUT 关闭时启动不探测 SD。

### P-LDR-05 已加载 `debug` 补丁时直接机内刷机卡死在 20%–30%

- **现象**：相机已加载 `--profile debug` `WL.PATCH`（如刚经 USB 推完包未重启），直接进「设定菜单 → 固件版本 → 更新」刷写 `*.bin` 时，进度条停在 20%–30% 且 SD 卡灯熄灭无响应；拔电池、拔卡后重启可正常开机，主 Flash 未受损。
- **根因**：更新器在 20%–30% 阶段将 ~104 MB 固件包读入 DRAM 解包/重排内存时，与仍在运行的 `debug` `WL.PATCH` 冲突——`ptp_debug` 安装的 3 核自定义 `VBAR_EL1`（`0x40950000`）一旦被覆写或页表切换即触发 CPU 死锁，且后台任务（`ptp_debug`、`live_photo` worker 及 `PID 0x29`/Wave5/音频资源）未退场。
- **修法 / 规避**：
  - **操作规避**：任何重刷 `.bin` 前，必须先拔卡或置 `Z52/WL.SKIP`（或先换为 `loader_id` 不匹配的新 `WL.PATCH`）后**冷重启进入 100% 纯原厂透传态**，确认「固件版本」页无自定义补丁状态后再点更新。
  - **待修方向**：在 `WL.PATCH` 侧监听进入固件版本/更新页时主动全局退场（3 核恢复原厂 `VBAR_EL1`、清零 HW BP/WP 与热探针、停 `live_photo` 并归还 `PID 0x29`、休眠后台任务），并在 `tools/z52_ptp.py` 推送根目录 `*.bin` 时给出防呆提示。

## 菜单与字库

### P-UI-01 菜单与字库诊断入口

| 现象 | 先查 |
| --- | --- |
| `0x0BC` 等叶页黑屏 | `PageDesc +0x20…+0x37` 视口和双矩形 |
| 触摸正常但实体 OK 无效 | 事件表 `0x2B7` 和 `0x6E3` 返回目标 |
| `0x6E2` 留页面板按 OK 仍显示旧值 | 重新绑定行后须调 `0x403BBED4` + `0x403BBEF0` 重绘提交 |
| 小写 `q` 变成图标 | `FW_LANG_EN` 与字体记录对齐 |
| 自定义设定标题错位 | `0x429E400C` 分类反查与 `0x4B1D` 徽章 |
| 标题不刷新 | 独立控件须完成 `mode 2 → 3` 转换 |

细节见[菜单专题](reference/UI_MENU.md#视口字库与绑定排障)。

### P-UI-02 照相机声音灰显

- **现象**：设定菜单 `0x297` 中 `照相机声音 (0x2D5)` 灰显，进不了 `Shutter sound (0x2D7)`。
- **根因**：静音模式紧挨在照相机声音下方，误开静音模式后原厂强制灰显。
- **修法**：实机关闭静音模式；脚本从固件版本 `up × 13` 并使用干净的 `qemu/snor_user_z52.bin`。

### P-UI-03 版本页的 16 位 UI 标志

- **现象**：版本页 `0x2ED` 误用 `fw_prop_get(0x111u)`（`0x403F8D44`）判断升级确认界面，恒非零导致底部状态不显示。
- **根因**：`0x405B07A8` 实际使用 16 位 UI 标志查询 `fw_fwver_is_update(0x111u)`（`0x403F8D2C`），普通查看页返回 0。
- **修法**：改调 `fw_fwver_is_update(0x111u)` 并在底部第 4 行空闲控件 `0x0CFE`/`0x105C` 渲染；原厂升级前先停用动态补丁。

### P-UI-04 首次进入菜单时标题空白

- **现象**：开机后首次进入扩展菜单，左侧标题空白。
- **根因**：列表行控件首次绑定未触发脏刷新。
- **修法**：`z52_menu_kit.c` 的 `bind_target_rows()` 对 `row_w` 先绑 0 再绑 `desc->label_slot`，并在 `z52_menu_parent_entry()` 末尾调用；不在动态入口提前刷新菜单文字。

### P-UI-05 文件列表空行和叠字

固定九行面板用空格填充尾行，原厂仍会绘制灰底并允许光标进入。管理页按真实条数更新描述符并隐藏尾行。QEMU 复现从短列表切换长列表时只重绑文字会叠字，单调 `fw_set_cursor` 也不会迁移黄色高亮。需要同步高亮和原厂列表布局，详见[文件浏览与槽位选择](reference/UI_MENU.md#文件浏览与槽位选择)。

## 取景与 DMA

### P-LV-01 非缓存 DRAM 导致实机掉帧

- **现象**：QEMU 流畅的伪色/像素处理，实机掉到约 200–400 ms/帧。
- **根因**：图像库 DRAM（`0x0840..0x08FF`）与 LiveView 缓冲（`0x0A1940..0x0A3FFF`）在实机页表为 Normal Non-Cacheable；QEMU TCG 不模拟缓存延迟。
- **修法**：CPU 访问 DMA 像素缓冲一律经 `z52_mem_to_cacheable(addr, len)` 转 WB 别名，读前 `dcache_inv`、写后 `dcache_clean`，实机伪色降至 ~1.0–1.5 ms/帧。映射表见 [MMU 与 DMA](reference/FIRMWARE_FORMAT.md#mmu-与-dma)。

### P-LV-02 DISP 格式、裁剪与重复帧

- **现象**：视频/HDR 花屏、底部越界、EVF/LCD 切换闪烁；H.265 4K 30/60p 及 1080p 30/60p 开启伪色时出现块状闪烁花屏（24/25/50p 与 N-RAW 正常）。
- **根因**：仅 `fmt=3/4` 为 8-bit NV16/NV12（`fmt=5` 为 10-bit）；未按 `0x0A02F8E144..E14A` 裁剪；1 槽去重漏检多缓冲重提；H.265 30/60p 与 60 Hz 显示 VSYNC 同频，槽 53 原地改写当前来帧会与 ISP/RSZ DMA 或 DISP 扫描发生 64 B 缓存行竞争（与 [P-LV-06](#p-lv-06-照片效果有徽标但取景无变化) 同源）。
- **修法**：`z52_lv_pipe.c` 仅处理 `fmt` 3/4，严格裁剪并校验步长，采用 8 槽去重环 + 8 点 FNV-1a 指纹 + `lut_gen`；同时复用原厂队列 `+0xA60` 保留帧（`z52_lv_retained`）做 1 帧安全延迟，在槽 53 处理已写完的上一帧、跳过正由 DISP0/DISP1 扫描的缓冲，在槽 17 before 经独立 `direct_desc` 重定向提交并在槽 17 after 释放锁。

### P-LV-04 JPEG 同地址去重与 QEMU 只写寄存器

- **现象**：QEMU 读不回 JPEG 寄存器 `0x15E20410..0x15E20434`；连拍复用同一 NV16 缓冲时，若去重不随帧重置会漏处理。
- **根因**：`qemu-z63` 对 `JPEG_0/1` 地址寄存器为只写桩；实机预检与正式编码同次拍摄复用同地址，连拍也会复用缓冲。
- **修法**：`photo_fx` 的 JPEG 预编码去重带 TTL 并在取景刷新/切模式时复位，走 WB 路径并维护 D-cache；QEMU 只核对挂点接线，像素行为由宿主 C 测试覆盖。

### P-LV-06 照片效果有徽标但取景无变化

- **现象**：实机 SDR 下开启 `photo_fx` 柔光/颗粒，OSD 徽标出现但取景画面无变化或被原厂覆写。
- **根因**：原厂取景输出为 6 缓冲池，槽 53 看到当前提交帧时 ISP DMA 仍在回写或队列尚未轮换；旧代码在首个直接输入请求后永久停用槽 17，且定时补写会与显示竞争。
- **修法**：取消定时补写，在槽 53/17 仅对原厂保留的上一帧（`+0xA60`）成对校验并提交 Y/UV，共用非阻塞锁与 8 槽指纹环；HSFC+ C15/C30（IMB layout 1）旁路取景处理与徽标，切回其他模式自动恢复。

### P-LV-07 柔光叠加 HP5 高时偶发闪烁

- **现象**：实机同时开启白柔 1 与 HP5 高档时取景偶发闪烁（单开基本正常）。
- **根因**：原厂 6 缓冲池仅保护最近 2 帧（`+0xA58`、`+0xA60`），标量或未合并的叠加路径在槽 53 耗时过长（~465 万条指令），错过 VSYNC 提交窗口而被下一批 ISP DMA 绕回覆写。
- **修法**：保留原厂 `+0xA60` 6 缓冲路径（勿用私有 2 槽 Y 缓冲，实机因 VSYNC 影子寄存器会导致 LCD 撕裂与 EVF 花屏），合入 16 像素 NEON 叠加内核（降至 ~286 万条指令）并合并槽 53 的 `dsb sy` 屏障，实机 LCD/EVF 均无闪烁。

## 色彩

### P-CLR-01 View Assist 双槽位与 g14

- **现象**：切 Log 曲线或开监看 LUT 时部分场景不生效，或 `log` 与 `log_lut` 互盖。
- **根因**：Mode-1 含 `IX=0`/`IX=1` 两套表（见[ISP 专题](reference/ISP_COLOR.md#视频监看)），SDR 用 Mode-0，且需仲裁 `g14`（`0x040018C6`）。
- **修法**：由 `runtime/drivers/z52_disp_va.{h,c}` 独占 `+0xE000` 统一仲裁，退出还原原厂表与 `g14`。

### P-CLR-02 宽色域蓝原色的负亮度截断

- **现象**：按 Rec.709 亮度向中性灰拉回生成 Log → Rec.709 LUT 时，Log3G10 纯蓝彩条变 `(0,0,0)`。
- **根因**：S-Gamut3.Cine 与 REDWideGamutRGB 蓝原色在马蹄图外负 y 区，`M_src_to_709` 蓝通道 Y 权重为负。
- **修法**：`slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 改用 ACES 1.3 参考色域压缩（阈值 0.92）加高光滚降，保持中性灰零色偏。

### P-CLR-03 LUT 槽全显示 Empty

- **现象**：实机 Loader 模式下冷启动或唤醒后，LUT 槽全部显示 Empty。
- **根因**：旧版 `Z52_LUT_SCRATCH_LOCK_VA` 位于 `0x0A165DFFFC`，冷启动不清零 LPDDR4，随机非零导致一直返回 `BUSY`。
- **修法**：锁迁至 `z52_core_ram_t.lut_scratch_lock`（`0x0A165F0098`），随 `z52_gate_early_reset_trampoline` 在冷启动和唤醒时自动清零。

### P-CLR-09 照片 LUT 底色隔离与 S2 指针

- **现象**：只改 Stage-1/2 优化校准 ID 仍会受原厂云创滤镜/锐化/曲线串色；旧版 S2 指针（静照 `+0x28`、取景 `+0x30`）指向 `ctx+0x90` 而非原厂读取的 `ctx+0x98`。
- **根因**：原厂分字段传递锐化、饱和度与自定义曲线，且 S2 在 `0x410F32B0`/`0x410F75CC` 从 `x0+0x08`（静照）/`x0+0x10`（取景）读取 ID。
- **修法**：在 Stage-0 整体临时注入完整 `0x158` B 原生 Neutral（`0x03C2`）配方、Stage-2 清空自定义曲线指针并触发 `gate=1` 缓存失效，返回即还原。

### P-LV-08 槽 53 与槽 17 双重处理与 Mode-1 直通

- **现象**：视频 3D LUT 在 H.265 待机和 N-RAW 下出现严重过饱和高反差（像叠两层 LUT），H.265 按下录制键后恢复正常；同期伪色存在偶发闪烁。
- **根因**：槽 53（解锁任务提交，读 `req` 预提交几何）和槽 17（VSYNC 加锁提交，读已提交驱动寄存器）都允许调用像素处理内核；在 60 Hz 待机 / N-RAW 管线下若指纹环未命中，槽 17 会对槽 53 刚处理过的缓冲再跑一遍 3D LUT 或伪色。此外，Mode-1 LCD 直通若写 `enB=0, enA=0`，`0x402D9774` 会跳过 LUT-RAM 上传。
- **修法**：[z52_lv_pipe.c](../runtime/drivers/z52_lv_pipe.c)（与 [z52_lv_lut3d.c](../runtime/drivers/z52_lv_lut3d.c)）在 `!task_submit && cache->task_active != 0` 时直接 `goto submit;`（槽 17 仅负责保留帧描述符重定向，零像素写入）；Mode-1 LCD 直通改用 `enB=1, enA=1` + 单位阵 + `sRGB EOTF/OETF` 恒等曲线主动刷新 LUT-RAM。实机验证 3D LUT 双套与伪色闪烁一并消除。

## N-RAW 与静照

### P-NRAW-01 画幅切换与几何同步

同步检查 `REC6`/`REC4`、`og_plan` 尾调用、`og_dims`、`og_sens_copy`、分类器、缓冲预算与文件头，见[传感器专题](reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理)。

### P-STILL-01 RAW 预拍拍后卡死且无文件

- **现象**：C15/C30 的 RAW / RAW+JPEG 拍完卡死，卡上无文件（原厂 JPEG 正常）。
- **根因**：NEF 准备在 `0x406CC300..30C` 返回 512 B 对齐头长，旧版 P3 `after` 将非零头长误判为失败并提前归还 HE 条带、清空 `entry[0]`，导致写程序 `0x406D6830` 读到空指针。
- **修法**：P3 只记录头长；双卡 NEF 分别持有 G1 引用，最后一次写返回后才回收（`0x40E70CA4..0D18` 返回值 2 同样消耗成员，写回调缺席不按超时盲目释放）。复核见 `tools/research/r4_nef_desc.py`。

## 电源与音频

### P-PWR-02 快速关开机后释放模式栏不弹

- **现象**：6K 视频或从 6K 切回照片档后快速关开机，按释放模式键能切模式但不弹横栏（息屏唤醒恢复）。
- **根因**：未断 PMIC 走热恢复 `0x40D64A3C`（不重读 SNOR）；关机阶段 `power_state == 2` 时旧版槽 62 只改影子副本留下 `size == 6`，且旧恢复在非 UI 线程调无锁 `fw_prop_set_batch`。
- **修法**：`power_state == 2` 时槽 62 原位归一 `size = 4` 并清 `restore_checked`；`og_restore_once()` 移至 UI 线程槽 37（`0x403A8D98`），仅视频档且 `power_state < 2` 时原子提交一次。

### P-PWR-03 关机后视频预设回退

- **现象**：新增视频格式下关机数秒再开，画面尺寸或帧率回到旧值。
- **根因**：手选格式时帧率和画幅标记只写进兼容副本，未同步到当前 Word 2。
- **修法**：手选时同步写入 Word 2，仅改帧率也触发保存（同值不重复写），保留槽 62 的 6 → 4 兼容副本。

### P-AUD-01 电子快门无声

- **现象**：非 Stock 预设下电子快门只有蜂鸣音；旧版覆写槽 8/9 污染了蜂鸣音。
- **根因**：`0x220A`（`0x0A03EB4EF0`）默认 0；`0x02001BBA`（`0x0A03EA8E90`）须为 0 以命中 `sound_id 6`（槽 7）；快门音量 `0x0A03A586A4` 随蜂鸣音归零；槽 8/9 为蜂鸣音缓冲。
- **修法**：在 `Z52_RAM_SHUTTER_SOUND_VA`（扩展功能区 96 KiB 槽）开 64 B 对齐 WB 缓冲 `custom_pcm[96000]`（最长 500 ms @ 48 kHz 16-bit 立体声，`dc cvac`），仅重定向动态槽 `0..7`（`0x0A03A587B0`）；非静音时置 `0x220A = 1`、`0x02001BBA = 0` 并给默认音量 `5`，切回 Stock 还原。

## 设置持久化

### P-PER-01 持久化字写入 u32 视频设置项

- **现象**：12-21 工作区版本在机内选过 Photo LUT、Video Log LUT 或 Shutter sound 后，N-RAW 一按录制就显示中断，H.265 一进预览就花屏；云端 `75dd137` 正常。重启后仍在，因为错误值已写入 SNOR。
- **根因**：Word 4/5 放在 `0x0F2D`（`0x0A03EA23FC`）和 `0x0F2E`（`0x0A03EA2400`）。属性读取 `0x40FE9B64` 按描述符类型跳转（组表 `0x43EA1D00`、项表 `0x43E85920`、跳转表 `0x0A02BB3188`）。`0x0F0B/20/2C` 是类型 0、大小 1，走 `ldrb`，高 24 位不影响原厂。`0x0F2D/2E` 是类型 9、大小 4，走 `ldr w`（默认值 0 / 1），原厂读到的是带魔数和 CRC 的整字。`0x0F2E` 在录像模块（如 `0x40D3F96C`）和多处 UI 使用，`0x0F2D` 经 `0x40871970` 查 2 项表。
- **修法**：Word 4 改用 u8 项 `0x0F4B`（`0x0A03EA2584`），快门音改存 Word 3 位 `8..12`（存 `模式 + 1`），删除 Word 5。实机完成一次性清理后已移除修复代码；`tests/test_persist_items.py` 持续按 ROM 描述符核对所有宿主项必须是 u8 项。新增字前先确认是 u8 项，地址相邻不等于类型相同。

## QEMU

### P-QEMU-01 QEMU 仿真与调试限制

- **N-RAW 副 ISP1**：N-RAW 走 ISP1（`0x15140000`）+ `source2`，原 `qemu-z63` 未开启会报 `BLK-FAM unmodeled write addr=0x15432004`，已在 `qemu-z63` 放行至 `6144×4096` 与 3:2。
- **色彩管线与截屏**：`qemu/run_z52.sh` 须保持 `COLOR_PIPE="auto"`（`off` 会旁路硬件 Log/VA）；`scanout-dump` 只存首帧，前后对比用 `screendump`。
- **QMP 与 GDB**：QMP 为单客户端，GDB 写后须立即 `cont`，详见[测试指南](TESTING.md#qmp-单客户端与事件处理)。

### R4 首次预拍 tick 出现 UC_ERR_READ_UNMAPPED

完整预设可将 `raw_precapture` 状态分配到扩展 RAM。仅映射主状态区会让 Unicorn 在读取初始化标记时失败。R4 按同版 manifest 的 `arena`、`va` 和 `size` 补映射对应页，仍执行真实初始化和 P3/P4 回调。

### 视频 LUT 换槽和预览刷新

旧版在菜单确认时因显示状态为 2 而撤销自定义表，退出后依赖周期任务重新提交。C1.20 的矩阵和曲线选择器在菜单状态读取独立表。视频模式确认时可预写取景表，回到取景再提交一次。仍保留伪色、HDR 和照片模式限制。相同输入解码器编号不代表输出相同，需对比矩阵及输出曲线。

另一个独立问题是小于 17³ 的源表，原先多个目标点映射到同一源点，索引表只保留最后一个，余下为恒等值。现在倒序原地三线性扩展，旧的小网格文件须重新导入。此问题不影响 33³ 源表。

## USB/PTP 与硬件调试（debug 档）

### P-DBG-01 EXPEED 7 三核 Watchpoint 不同步且原厂任务不触发

- **现象**：早期 Stage 3C 原型只在 `task_310` 所在单核自写时触发硬件 Watchpoint；调用 `fw_mig_tsk(310, 1..3)` 试图跨核同步返回 `E_OBJ (-43)`，且原厂周期任务与 USB PTP 任务写/读目标地址均无命中。
- **根因**：1）EXPEED 7 Z5 II 仅有 3 个在线 A53 核（`CPU0/1/2`，`prc=4` 返回 `E_ID (-18)`），且 `affinity=-1` 任务不允许 `fw_mig_tsk`；2）原厂 RTOS `EL1t` 任务上下文默认置位 `SPSR_EL1.D = 1`（屏蔽 EL1 调试异常），即使在各核配好 `DBGWVR/DBGWCR/MDSCR.MDE` 也不会进 Watchpoint 异常。
- **修法**：在 [z52_vbar_vec.S](../features/debug/ptp_debug/z52_vbar_vec.S) 的 `+0x080`/`+0x280` IRQ 包装入口引入无栈单调代次同步（`config_gen` 对照每核 `cpu_synced_gen[4]`，免 `ldaxr/stlxr` 争用），全核 1 ms tick 自动同步硬件寄存器；当 `active_mask != 0` 且仅对 `EL1t`（`SPSR_EL1.M[0] == 0`）任务清除 `SPSR_EL1.D`；同步补齐 `active_mask == 0` 时的 SMP 自解防与单步期间屏蔽/恢复 `I+F`（`3 << 6`）。

### P-DBG-02 插着 USB 关开机不重载新 WL.PATCH

- **现象**：通过 `z52_ptp.py --wpd push-patch` 推送新 `WL.PATCH` 后，未拔 USB 线直接快速拨电源开关关机再开机，主机重连 `info` 仍显示旧补丁或 PTP `0x2005`。
- **根因**：1）关机等待不足时触发热中止恢复（`0x40D64A3C`），跳过 `0x40D6C3A0`（`z52_gate_early_reset_trampoline`），`Z52_STATE_RAM_VA` 未清零而沿用旧补丁；2）开机后未进入 LiveView 或未等满 `Z52_LOADER_START_TICKS`（210 拍 ≈ 1.5 s）即发起 PTP 请求，常驻 Loader 尚未完成加载而返回 `0x2005`。
- **修法**：推送新 `WL.PATCH` 后无需拔 USB 线——直接**拨 OFF 等 5～10 秒彻底断开 → 拨 ON 进入 LiveView 并等 2～3 秒**即可触发 `early_boot_remap` 清零并自动重载新补丁（实机已验 `probe_ticks`/`task_ticks`/`generation` 均归零重计）；仅在遇到异常未断开时再拔线断电重启。

### P-DBG-03 原厂 `fw_ptp_payload()` 返回 `4 mod 8` 与严格别名优化

- **现象**：为 256 KiB SD 批量传输在 `ptp_memcpy()` 加入 `uint64_t*` 8 字节拷贝后，宿主 `-O2` 测试崩溃且实机 256 KiB 拷贝仍回退 1 字节循环。
- **根因**：反汇编确认原厂 `fw_ptp_payload()`（`0x4080414C`）为 `add x0, x8, #0xc`，对 8 字节对齐的对象返回 `4 mod 8` 偏移；且直接将 `uint8_t*` 强转为 `uint64_t*` 在 `-O2` 下违反 C 严格别名规则。
- **修法**：在 [z52_ptp_internal.h](../features/debug/ptp_debug/z52_ptp_internal.h) 使用 `__attribute__((__may_alias__))` 定义 `ptp_u64_alias_t` / `ptp_u32_alias_t`，提供 8 字节与 4 字节双快路径。
