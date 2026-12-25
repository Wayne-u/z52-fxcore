# 故障根因

每条按“现象 → 根因 → 修法”记录已定位的问题，保留既有条目 ID 供引用。操作步骤见[测试指南](TESTING.md)，版本对应见[CHANGELOG](CHANGELOG.md)。

## 按现象排查

| 现象 | 条目 |
| --- | --- |
| 读写 `.data` 得到全零或错位字节 | [P-ROM-01](#p-rom-01-data-地址换算) |
| 链接报 `.data` / `.bss` / `.data.rel.ro` 不允许 | [P-ROM-02](#p-rom-02-纯只读约束) |
| 实机找不到 `WL.PATCH`，或报 `BAD_ABI` / `BAD_ID` | [P-LDR-01](#p-ldr-01-fat32-短文件名回退)、[P-LDR-02](#p-ldr-02-loader-配对与重刷条件) |
| `after` 回调改不动出参 | [P-LDR-03](#p-ldr-03-after-阶段看不到被覆写的出参) |
| 首次刷写后释放模式键不弹栏，重新插卡恢复 | [P-LDR-04](#p-ldr-04-首次加载时的-sd-探测) |
| 已加载 `debug` 补丁时直接刷 `.bin` 卡死在 20%–30% | [P-LDR-05](#p-ldr-05-已加载-debug-补丁时直接机内刷机卡死在-2030) |
| 子页黑屏、实体 OK 无效、留页不刷新、小写 `q` 变图标 | [P-UI-01](#p-ui-01-菜单与字库诊断入口) |
| 照相机声音灰显，进不了 Shutter sound | [P-UI-02](#p-ui-02-照相机声音灰显) |
| 版本页底部状态不显示 | [P-UI-03](#p-ui-03-版本页的-16-位-ui-标志) |
| 首次进菜单左侧标题空白 | [P-UI-04](#p-ui-04-首次进入菜单时标题空白) |
| 文件列表出现可聚焦空行或切换长短列表叠字 | [P-UI-05](#p-ui-05-文件列表空行和叠字) |
| 实机取景掉到约 3 FPS，QEMU 正常 | [P-LV-01](#p-lv-01-非缓存-dram-导致实机掉帧) |
| 伪色花屏、底部越界、红灰或绿粉闪烁 | [P-LV-02](#p-lv-02-disp-格式裁剪与重复帧) |
| JPEG 预编码连拍漏处理 / QEMU 读不回 JPEG 寄存器 | [P-LV-04](#p-lv-04-jpeg-同地址去重与-qemu-只写寄存器) |
| 照片柔光/颗粒有徽标但取景无变化或叠加闪烁 | [P-LV-06](#p-lv-06-照片效果有徽标但取景无变化)、[P-LV-07](#p-lv-07-柔光叠加-hp5-高时偶发闪烁) |
| 视频 3D LUT 待机/N-RAW 像叠两层 LUT，录制后恢复 | [P-LV-08](#p-lv-08-槽-53-与槽-17-双重处理与-mode-1-直通) |
| View Assist 或监看 LUT 不生效、互相覆盖 | [P-CLR-01](#p-clr-01-view-assist-双槽位与-g14) |
| S-Log3 / Log3G10 的纯蓝变死黑 | [P-CLR-02](#p-clr-02-宽色域蓝原色的负亮度截断) |
| Loader 模式下 LUT 槽全显示 Empty | [P-CLR-03](#p-clr-03-lut-槽全显示-empty) |
| 照片 LUT 开启后受云创滤镜/原厂优化校准串色 | [P-CLR-09](#p-clr-09-照片-lut-底色隔离与-s2-指针) |
| 切画幅后返回取景卡死或尺寸不对 | [P-NRAW-01](#p-nraw-01-画幅切换与几何同步) |
| C15/C30 RAW 拍完卡死、卡上无文件 | [P-STILL-01](#p-still-01-raw-预拍拍后卡死且无文件) |
| 6K 或 3:2 下快速关开机后释放模式栏不弹 | [P-PWR-02](#p-pwr-02-快速关开机后释放模式栏不弹) |
| 关机数秒再开，视频预设回退 | [P-PWR-03](#p-pwr-03-关机后视频预设回退) |
| 电子快门无声 | [P-AUD-01](#p-aud-01-电子快门无声) |
| 选过 LUT/快门音后 N-RAW 录制中断、H.265 预览花屏 | [P-PER-01](#p-per-01-持久化字写入-u32-视频设置项) |
| QEMU 中 N-RAW 报未建模写入、Log 不生效、QMP/GDB 卡住 | [P-QEMU-01](#p-qemu-01-qemu-仿真与调试限制) |
| 三核 Watchpoint 不同步或原厂任务不触发 | [P-DBG-01](#p-dbg-01-expeed-7-三核-watchpoint-不同步且原厂任务不触发) |
| 插着 USB `push-patch` 后关开机仍为旧补丁或报 `0x2005` | [P-DBG-02](#p-dbg-02-插着-usb-关开机不重载新-wlpatch) |
| 实况照片机内回放右/底花屏拉丝、报 1s 错、退播死锁重启或删片复用编号无实况 | [P-PB-01](#p-pb-01-实况照片-movieplay-几何裁剪trakmebx-与退播死锁) |
| PTP 批量传输 8 字节拷贝崩溃或未走快路径 | [P-DBG-03](#p-dbg-03-原厂-fw_ptp_payload-返回-4-mod-8-与严格别名优化) |

## 构建与 ROM

### P-ROM-01 `.data` 地址换算

- **根因**：`.text`/`.rodata` 基址 `0x40160000` 对文件偏移 `0`，而 `.data` VA `0x0A02808000` 对偏移 `0x482B000`（`DATA_DELTA = 0x9FDFDD000`），手算易错位。
- **修法**：一律用 `z52patch.image.Image` 或 `va_to_offset()` 访问；反汇编用[带可执行节的 ELF](TESTING.md#复核-rom-调用点)，勿向 `llvm-objdump-21` 传 `-b binary` / `--adjust-vma`。

### P-ROM-02 纯只读约束

- **根因**：代码位于只读执行区，`z52patch/linker.py` 强制 `data=0 B, bss=0 B`，可写静态变量或未加 `const` 修饰的指针表（如 `static const char *paths[]`）会生成 `.data`/`.data.rel.ro`。
- **修法**：可变状态放 `RamAllocator` 分配的固定 RW RAM 并以 `magic` 懒初始化；指针表写 `static const T *const` 或内联分支。

## Loader

### P-LDR-01 FAT32 短文件名回退

- **根因**：`.PATCH` / `.SKIP` 超出 FAT32 8.3 规范，部分卡上 `fw_fs_file_exists` 按长名查不到，短名映射为 `WL~1.PAT` / `WL.PAT`。
- **修法**：[z52_loader.c](../runtime/core/z52_loader.c) 按序探测 `WL.PATCH → WL~1.PAT → WL.PAT` 与 `WL.SKIP → WL~1.SKI → WL.SKI`。

### P-LDR-02 Loader 配对与重刷条件

- 打包由 `compute_loader_abi_hash()` 回填只读常量 `z52_loader_id_const`；遇 `BAD_ID (0x06)` 或 `BAD_ABI (0x05)` 时，核对构建 `WL.PATCH` 所用 `loader_manifest.json` 与机身已刷 Loader 是否同版同档。

### P-LDR-03 `after` 阶段看不到被覆写的出参

- **根因**：原厂函数返回时会覆写 `x0..x7`，`after` 阶段看不到入参里的出参指针。
- **修法**：在 `before` 捕获出参指针（单核/同调用栈场景可用静态槽，并发场景经 `frame->user_data` 传递），`after` 中配对读取并清理；before-only 槽位禁挂 `after`。

### P-LDR-04 首次加载时的 SD 探测

- **根因**：开机早期在 SD 控制器初始化完成前轮询探测会干扰原厂按键/释放模式栏初始化。
- **修法**：`z52_fs.c` 先非阻塞检查 `FW_SD_SLOT_INIT_DONE_VA`（`0x0A04A7F980[slot]`），配合 `load_in_progress` 守卫与 `READ_ERR` 有界重试；LUT 关闭时启动不探测 SD。

### P-LDR-05 已加载 `debug` 补丁时直接机内刷机卡死在 20%–30%

- **现象**：相机已加载 `--profile debug` `WL.PATCH` 时，直接进「设定 → 固件版本 → 更新」刷 `*.bin` 会卡在 20%–30%（拔电池拔卡后可正常开机，主 Flash 未受损）。
- **根因**：更新器解包 ~104 MB 固件重排 DRAM 时，覆写或切换了 `ptp_debug` 安装的 3 核自定义 `VBAR_EL1`（`0x40950000`）与未退场的后台任务（`ptp_debug`、`live_photo` worker、`PID 0x29`/Wave5），触发死锁。
- **修法**：重刷任何 `*.bin` 前必须先拔卡或置 `Z52/WL.SKIP` 后**冷重启进入 100% 纯原厂透传态**，确认「固件版本」页无自定义补丁状态后再更新。

## 菜单与字库

### P-UI-01 菜单与字库诊断入口

| 现象 | 先查 |
| --- | --- |
| `0x0BC` 等叶页黑屏 | `PageDesc +0x20…+0x37` 视口和双矩形 |
| 触摸正常但实体 OK 无效 | 事件表 `0x2B7` 和 `0x6E3` 返回目标 |
| `0x6E2` 留页面板按 OK 仍显示旧值 | 重绑行后须调 `0x403BBED4` + `0x403BBEF0` 重绘提交 |
| 小写 `q` 变成图标 / 自定义标题错位 / 标题不刷新 | `FW_LANG_EN` 字库对齐、`0x429E400C` 分类反查、控件完成 `mode 2 → 3` |

细节见[菜单专题](reference/UI_MENU.md#视口字库与绑定排障)。

### P-UI-02 照相机声音灰显

- **根因**：设定菜单 `0x297` 中静音模式紧挨「照相机声音 (`0x2D5`)」下方，开启静音后原厂强制灰显，无法进入 `Shutter sound (0x2D7)`。
- **修法**：关闭静音模式；QEMU 脚本从最底行「固件版本」`up × 13` 并使用干净的 `qemu/snor_user_z52.bin`。

### P-UI-03 版本页的 16 位 UI 标志

- **根因**：版本页 `0x2ED` 须调 16 位 UI 标志查询 `fw_fwver_is_update(0x111u)`（`0x403F8D2C`，普通查看页返回 0），而非恒非零的 `fw_prop_get(0x111u)`（`0x403F8D44`）。
- **修法**：改调 `fw_fwver_is_update(0x111u)` 并在底部第 4 行空闲控件 `0x0CFE`/`0x105C` 渲染。

### P-UI-04 首次进入菜单时标题空白

- **根因**：列表行控件首次绑定未触发脏刷新。
- **修法**：`z52_menu_kit.c` 的 `bind_target_rows()` 对 `row_w` 先绑 0 再绑 `desc->label_slot`，并在 `z52_menu_parent_entry()` 末尾调用。

### P-UI-05 文件列表空行和叠字

- **根因**：固定 9 行面板用空格填尾行时原厂仍绘灰底并允许聚焦；从短列表切长列表只重绑文字会叠字，单调 `fw_set_cursor` 不迁移黄色高亮。
- **修法**：按真实条数更新描述符、隐藏尾行并同步高亮与原厂列表布局，详见[文件浏览与槽位选择](reference/UI_MENU.md#文件浏览与槽位选择)。

## 取景与 DMA

### P-LV-01 非缓存 DRAM 导致实机掉帧

- **现象**：QEMU 流畅的像素处理在实机掉到 ~200–400 ms/帧（QEMU TCG 不模拟缓存延迟）。
- **根因**：图像库 DRAM（`0x0840..0x08FF`）与 LiveView 缓冲（`0x0A1940..0x0A3FFF`）在实机页表为 Normal Non-Cacheable。
- **修法**：CPU 访问 DMA 像素缓冲一律经 `z52_mem_to_cacheable(addr, len)` 转 WB 别名，读前 `dcache_inv`、写后 `dcache_clean`（伪色降至 ~1.0–1.5 ms/帧）。映射表见[MMU 与 DMA](reference/FIRMWARE_FORMAT.md#mmu-与-dma)。

### P-LV-02 DISP 格式、裁剪与重复帧

- **现象**：视频/HDR 花屏、底部越界、EVF/LCD 切换闪烁；H.265 4K/1080p 30/60p 开伪色出现块状闪烁（24/25/50p 与 N-RAW 正常）。
- **根因**：仅 `fmt=3/4` 为 8-bit NV16/NV12（`fmt=5` 为 10-bit）；需按 `0x0A02F8E144..E14A` 裁剪；60 Hz VSYNC 同频下在槽 53 原地改写当前来帧会与 ISP/RSZ DMA 或 DISP 扫描发生 64 B 缓存行竞争（与 [P-LV-06](#p-lv-06-照片效果有徽标但取景无变化) 同源）。
- **修法**：`z52_lv_pipe.c` 仅处理 `fmt` 3/4，严格裁剪并校验步长，使用 8 槽去重环 + 8 点 FNV-1a 指纹 + `lut_gen`；复用原厂队列 `+0xA60` 保留帧做 1 帧安全延迟，槽 53 处理上一帧并跳过正在扫描的缓冲，槽 17 before 经独立 `direct_desc` 重定向并在 after 释放锁。

### P-LV-04 JPEG 同地址去重与 QEMU 只写寄存器

- **根因**：`qemu-z63` 对 `JPEG_0/1` 地址寄存器（`0x15E20410..34`）为只写桩；实机预检、正式编码与连拍会复用同一 NV16 缓冲地址。
- **修法**：`photo_fx` 的 JPEG 预编码去重带 TTL 并在取景刷新/切模式时复位，走 WB 路径维护 D-cache；QEMU 只验挂点接线，像素行为由宿主 C 单测覆盖。

### P-LV-06 照片效果有徽标但取景无变化

- **根因**：原厂 6 缓冲池在槽 53 看到当前提交帧时 ISP DMA 仍在回写；旧定时补写会与显示竞争。
- **修法**：取消定时补写，槽 53/17 仅对原厂保留的上一帧（`+0xA60`）成对校验并提交 Y/UV，共用非阻塞锁与 8 槽指纹环；HSFC+ C15/C30（IMB layout 1）旁路取景处理与徽标。

### P-LV-07 柔光叠加 HP5 高时偶发闪烁

- **根因**：原厂 6 缓冲池仅保护最近 2 帧（`+0xA58`、`+0xA60`），未向量化叠加路径在槽 53 耗时过长（~465 万条指令），错过 VSYNC 提交窗口被下批 ISP DMA 绕回覆写。
- **修法**：保留原厂 `+0xA60` 6 缓冲路径（勿用私有 2 槽 Y 缓冲，VSYNC 影子寄存器会导致 LCD 撕裂与 EVF 花屏），合入 16 像素 NEON 叠加内核（~286 万条指令）并合并 `dsb sy` 屏障。

### P-LV-08 槽 53 与槽 17 双重处理与 Mode-1 直通

- **现象**：视频 3D LUT 在 H.265 待机和 N-RAW 下严重过饱和（像叠两层 LUT），按下录制后恢复；同期伪色偶发闪烁。
- **根因**：槽 53（解锁任务提交）与槽 17（VSYNC 加锁提交）若都允许跑像素内核，指纹未命中时槽 17 会二次处理槽 53 刚写过的缓冲；此外 Mode-1 LCD 直通若写 `enB=0, enA=0`，`0x402D9774` 会跳过 LUT-RAM 上传。
- **修法**：[z52_lv_pipe.c](../runtime/drivers/z52_lv_pipe.c) 在 `!task_submit && cache->task_active != 0` 时直接 `goto submit;`（槽 17 只做保留帧重定向，零像素写入）；Mode-1 LCD 直通改用 `enB=1, enA=1` + 单位阵 + `sRGB EOTF/OETF` 恒等曲线主动刷新 LUT-RAM。

## 色彩

### P-CLR-01 View Assist 双槽位与 g14

- **根因**：Mode-1 含 `IX=0`/`IX=1` 两套表（见[ISP 专题](reference/ISP_COLOR.md#视频监看)），SDR 用 Mode-0，且需仲裁 `g14`（`0x040018C6`）；菜单态（显示状态 2）切槽后需在回取景时重新提交表。
- **修法**：由 `runtime/drivers/z52_disp_va.{h,c}` 独占 `+0xE000` 统一仲裁，退出还原原厂表与 `g14`；视频模式确认时预写取景表并在回到取景时再提交一次。

### P-CLR-02 宽色域蓝原色的负亮度截断

- **根因**：S-Gamut3.Cine 与 REDWideGamutRGB 蓝原色在 Rec.709 马蹄图外负 y 区，`M_src_to_709` 蓝通道 Y 权重为负，直接向中性灰拉回会导致纯蓝变 `(0,0,0)`。
- **修法**：`slot1_slog3_rec709.h` 与 `slot1_log3g10_rec709.h` 采用 ACES 1.3 参考色域压缩（阈值 0.92）加高光滚降，保持中性灰零色偏。

### P-CLR-03 LUT 槽全显示 Empty

- **根因**：实机冷启动不自动清零 LPDDR4，位于核心清零区外的锁位（旧地址 `0x0A165DFFFC`）上电残留随机非零值，导致一直返回 `BUSY`。
- **修法**：所有冷启必须归零的锁/状态放核心区（如 `z52_core_ram_t.lut_scratch_lock` @ `0x0A165F0098`），随 `z52_gate_early_reset_trampoline` 自动清零。

### P-CLR-09 照片 LUT 底色隔离与 S2 指针

- **根因**：原厂分字段传递锐化/饱和度/自定义曲线，且 Stage-2 在 `0x410F32B0`/`0x410F75CC` 从 `x0+0x08`（静照）/`x0+0x10`（取景）读取 `ctx+0x98`（非旧版误指的 `ctx+0x90`）。
- **修法**：Stage-0 临时注入完整 `0x158` B 原生 Neutral（`0x03C2`）配方、Stage-2 清空自定义曲线指针并触发 `gate=1` 缓存失效，返回即还原。

## N-RAW 与静照

### P-NRAW-01 画幅切换与几何同步

- 切画幅后卡死或尺寸异常时，同步核查 `REC6`/`REC4`、`og_plan` 尾调用、`og_dims`、`og_sens_copy`、分类器、缓冲预算与文件头，见[传感器专题](reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理)。

### P-STILL-01 RAW 预拍拍后卡死且无文件

- **根因**：NEF 准备在 `0x406CC300..30C` 返回 512 B 对齐头长（非 0 表示成功而非错误），若在 P3 `after` 误判失败并提前归还 HE 条带、清空 `entry[0]`，写程序 `0x406D6830` 会解引用空指针。
- **修法**：P3 只记录头长；双卡 NEF 分别持有 G1 引用，最后一次写返回后才回收（`0x40E70CA4..0D18` 返回值 2 同样消耗成员，写回调缺席不按超时盲释放）。复核见 `tools/research/r4_nef_desc.py`。

## 电源与音频

### P-PWR-02 快速关开机后释放模式栏不弹

- **根因**：未断 PMIC 走热恢复 `0x40D64A3C`（不重读 SNOR）；关机阶段 `power_state == 2` 时槽 62 若只改影子副本会残留 `size == 6`，且非 UI 线程不可调无锁 `fw_prop_set_batch`。
- **修法**：`power_state == 2` 时槽 62 原位归一 `size = 4` 并清 `restore_checked`；`og_restore_once()` 迁至 UI 线程槽 37（`0x403A8D98`），仅视频档且 `power_state < 2` 时原子提交一次。

### P-PWR-03 关机后视频预设回退

- **根因**：手选新增视频格式/帧率时未同步写入持久化 Word 2。
- **修法**：手选时同步写 Word 2，仅改帧率也触发保存（同值不重复写），保留槽 62 的 `6 → 4` 兼容副本。

### P-AUD-01 电子快门无声

- **根因**：`0x220A`（`0x0A03EB4EF0`）默认 0、`0x02001BBA`（`0x0A03EA8E90`）须为 0 才能命中 `sound_id 6`（槽 7）；快门音量 `0x0A03A586A4` 随蜂鸣音归零；槽 8/9 为蜂鸣音缓冲不可覆写。
- **修法**：在 `Z52_RAM_SHUTTER_SOUND_VA`（96 KiB 槽）开 64 B 对齐 WB 缓冲 `custom_pcm[96000]`（`dc cvac`），仅重定向动态槽 `0..7`（`0x0A03A587B0`）；非静音置 `0x220A = 1`、`0x02001BBA = 0`、默认音量 `5`，切回 Stock 还原。

## 设置持久化

### P-PER-01 持久化字写入 u32 视频设置项

- **现象**：切换自定义设置后 N-RAW 一按录制就中断、H.265 预览花屏，且重启后持续存在（已落入 SNOR）。
- **根因**：原厂属性读取 `0x40FE9B64` 按描述符类型跳转：`0x0F0B/20/2C/4B` 为 u8（类型 0，`ldrb`），高 24 位不影响原厂；而相邻的 `0x0F2D/2E`（`0x0A03EA23FC/400`）是 u32（类型 9，`ldr w`），被录像与多处 UI 读取，写入带魔数/CRC 的高 24 位会直接破坏原厂配置。
- **修法**：只允许使用经 ROM 描述符核验的 u8 项（`0x0F0B/20/2C/4B`），由 `tests/test_persist_items.py` 持续校验；地址相邻不等于类型相同。

## QEMU

### P-QEMU-01 QEMU 仿真与调试限制

- **N-RAW 副 ISP1**：N-RAW 走 ISP1（`0x15140000`）+ `source2`，`qemu-z63` 需放行至 `6144×4096` 与 3:2 否则报 `BLK-FAM unmodeled write addr=0x15432004`。
- **色彩管线与截屏**：`qemu/run_z52.sh` 须保持 `COLOR_PIPE="auto"`（`off` 会旁路硬件 Log/VA）；`scanout-dump` 只存首帧，前后对比用 QMP `screendump`。
- **QMP、GDB 与 Unicorn 映射**：QMP 严格单客户端，GDB 写后须立即 `cont`，详见[测试指南](TESTING.md#qmp-单客户端与事件处理)；Unicorn 切片测试若功能被分配到扩展 RAM，须按同版 manifest 的 `arena`/`va`/`size` 补映射对应页。
- **MTTCG 偶发冷启动超时**：QEMU 多核 TCG 下冷启动小概率停在 `display=7`（未达 Live View）；`tools/qemu_harness.py` 的 `QemuSession` 默认 `boot_retries=1`，冷启动 `TimeoutError` 时会自动清理进程组并重试 1 次（进程提前异常退出仍立即快速失败）。

## USB/PTP 与硬件调试（debug 档）

### P-DBG-01 EXPEED 7 三核 Watchpoint 不同步且原厂任务不触发

- **根因**：1）Z5 II 仅 3 个在线 A53 核（`CPU0/1/2`），且 `affinity=-1` 任务不允许 `fw_mig_tsk`；2）原厂 `EL1t` 任务默认 `SPSR_EL1.D = 1`（屏蔽 EL1 调试异常）。
- **修法**：[z52_vbar_vec.S](../features/debug/ptp_debug/z52_vbar_vec.S) 在 `+0x080`/`+0x280` IRQ 入口用无栈单调代次（`config_gen` vs `cpu_synced_gen[4]`）1 ms 自动全核同步调试寄存器；`active_mask != 0` 且为 `EL1t` 时清 `SPSR_EL1.D`，撤防时 SMP 自解防。

### P-DBG-02 插着 USB 关开机不重载新 WL.PATCH

- **根因**：1）关机时间不足触发热中止恢复（`0x40D64A3C`），跳过 `z52_gate_early_reset_trampoline` 导致沿用旧补丁；2）开机未进 LiveView 或未满 `Z52_LOADER_START_TICKS`（~1.5 s）即发 PTP 会报 `0x2005`。
- **修法**：`push-patch` 后无需拔 USB 线——直接**拨 OFF 等 5～10 秒彻底断开 → 拨 ON 进入 LiveView 并等 2～3 秒**即可自动重载（异常未断开时再拔线断电重启）。

### P-DBG-03 原厂 `fw_ptp_payload()` 返回 `4 mod 8` 与严格别名优化

- **根因**：`fw_ptp_payload()`（`0x4080414C`）执行 `add x0, x8, #0xc`，对 8 字节对齐对象返回 `4 mod 8` 偏移；强转 `uint64_t*` 在 `-O2` 下违反严格别名。
- **修法**：[z52_ptp_internal.h](../features/debug/ptp_debug/z52_ptp_internal.h) 用 `__attribute__((__may_alias__))` 定义 `ptp_u64_alias_t` / `ptp_u32_alias_t` 提供双快路径。

## 回放与实况照片

### P-PB-01 实况照片 MoviePlay 几何裁剪、`trak(mebx)` 与退播死锁

- **根因**：1）槽 21 将非标准高度 `1280×852` 映为 `1920×1080`（`res_class=3`）以拿到 FHD 缓冲后，`0x40CFA2DC` 会把 `MOVCS_D` 的 `IMPRSZ` 源裁剪写死为 `1920×1080`（`FW_MOVCS_CROP_WH_VA = 0x0A032E19F4`），导致硬件对右 1/3 与底 21% 边缘拉丝；2）`MOVFS_P`（`0x40CECA38`）遇 Apple 第 3 轨 `trak(mebx)` 报 Error 6；3）退播结束时原厂 `0x4063A824` 已在回放任务上触发异步页面切换且 Wave5 仍在关闭，若在 `lp_pb_app_active_wrap` 内紧接嵌套调用 `lp_fw_pb_page_lock` / `lp_fw_pb_goto_page_ex` / `0x06EC` 重载，或在未等 `FW_W5_VDI_BASE_VA == 0` 时提前撤虚表/`nb_mask`，会引发概率性死锁并触发硬件看门狗重启；4）机内删片后尼康复用 `DSC_####` 编号，若 `DCIM/100LIVE_/` 残留同号旧伴随文件，严格 `create_excl` 会拒写导致新照片无实况；5）双格式（Both）混流期间若立刻按回放触发槽 46（`imb_layout_check`），单次 2 MiB 写盘未分段检查取消且 `z52_lp_preempt_all` 仅等 1.5 s 超时会跳过 `lp_ring_release`，带着 `PID 0x29` 占块返回原厂布局切换导致卡死。
- **修法**：在 [live_photo_pb.c](../features/photo/live_photo/live_photo_pb.c) 的 `lp_pb_w5_dec_cb_wrap` 内同时对齐 Wave5 解码几何与 `0x0A032E19F4 = {1280, 852}`；在 `moov` 末尾放置 `trak(mebx)` 并经持久化 NCTG/MoviePlay 虚表读包装在内存中裁剪 `moov.size`（卡上零损保 iPhone 兼容）；退播严格先放行 `orig(msg, arg)`，仅静默恢复 `0x4810 -> orig_fid`（禁在退播路径嵌套 `goto_page_ex` / `page_lock`），并以 3 态原子 `redirect_active` 等待 `!mp_act && FW_W5_VDI_BASE_VA == 0` 满 `250 ms`（3 s 兜底）后再撤表与放行 `cap_task`；在 [live_photo.c](../features/photo/live_photo/live_photo.c) 写盘前仅清理自有 `DCIM/100LIVE_/` 内同 4 位编号的旧伴随文件（绝不触碰原厂 `DCIM/NNNNCZ52/`）；双格式混流将单次 SD 读写突发封顶 `256 KiB` 并在每次 I/O 与帧循环检查 `io->cancelled`，`z52_lp_preempt_all` 首行并行置位 `release_req + mux_cancel` 并将排空上限扩至 `4.0 s` 确保 `PID 0x29` 彻底释放后再返回槽 46。
