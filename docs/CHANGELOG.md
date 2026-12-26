# 变更记录

按时间倒序，只记录关键版本里程碑与结论。具体 CRC 与产物见同版 `manifest.json` / `loader_manifest.json`，故障细节见 [PITFALLS](PITFALLS.md)。

`loader_id` 改变时须重刷匹配的 `eg2270_loader.bi`，并同步替换 `SD:/Z52/WL.PATCH`。

## 当前版本

| 项 | 值 |
| --- | --- |
| 日期 / 分支 | 2026-12-26（`main` 分支 · `--eg-only` 无密钥 QEMU 构建模式 + PR 槽位/SNOR 预留 + 离线 HTML `.fxpatch` 还原器 + Continuous Live Photo Stage 3A/3B/3C） |
| 常驻 Loader (`release` / `debug`) | FXCore / ABI v3（冻结，免重刷 `.bi`），`release` `loader_id = 0xa0ec6e4a`（62 / 128 逻辑槽单入口，109+9 点，cave `33,124 / 180,224 B`，状态页 `2,480 / 4,096 B`，API `192 B`）；`debug` `loader_id = 0xf95f840f`（68 / 128 槽，121+9 点，cave `33,732 / 180,224 B`） |
| 动态补丁 (`release full` / `debug full`) | `release full`（9 动态模块，不含 `static_only` `ui_zh`）：`479,672 B`（`code = 479,608 B, data = 0 B, bss = 0 B`，`crc32 = 0x594f2267`），9 个周期任务，89 个单入口槽-阶段（96 个功能回调），13 项声明式双语菜单，14 项类型化 SNOR 设置，25 处运行时 `.data` 表修正；`debug full`（+ `ptp_debug`, `observer`）：`540,440 B`（`code = 540,376 B, data = 0 B, bss = 0 B`，`crc32 = 0x5edd6842`），98 个单入口槽-阶段（107 个回调） |
| 验证 | **宿主**：`tools/selftest.py`（26 模块 / 214 项全通过，含 `--eg-only` 无密钥构建与失败零落盘回归、`z52_patcher.html` 离线引擎对齐与篡改回归、`z52_live_mux_nikon.c` + `live_photo_pb.c` AArch64 Pure-RO、Apple/Android Nikon 容器与 `SEFT`/Tail-View/SWAR `moov` 裁剪/原子 LRU 缓存、原厂 4 态 RGBA 开关资源 `0x1259..0x125C`、面板禁用行事件路由与 `short_options` 宽度单测，`check_docs` 0 问题）；**QEMU**：无头 `tools/qemu_ptp_e2e.py`、`tools/qemu_observer_e2e.py` 与实况菜单原厂 4 态开关、灰显行跳过/拦截不退出/恢复启用循环切行与 `OK` 退回父菜单验证通过；**实机**：Nikon Z5 II C1.20（`debug` `0xf95f840f`，免重刷 `.bi`）已实机确认冷启首张与双模式回放/退播稳定；双格式抢占快取消（`256 KiB` 突发 + `4.0 s` 排空）、原厂 4 态 RGBA 开关运行期查表与面板禁用行跳过/防误触退出（`debug` `0x5edd6842`）待推上实机复验 |

### FXCore（冻结 ABI v3）

- **无密钥 `--eg-only` QEMU 构建模式（PR #4，[patch.py](../patch.py) / [builder.py](../z52patch/builder.py)；纯构建工具，常驻与动态补丁逐字节零漂移）**：
  - `PatchBuilder` 在缺少 `local/keys_backup/` 或 `local/origin_bin/` 时自动回退读取 `local/unpacked_z52/<stock_eg_filename>`（仍由 `Image` 强校验原厂 `MAIN` 长度与 SHA-256）；新增 `--eg-only` 支持 `--build-loader` 与静态构建输出 `eg2270_*.bi` + `manifest.json`（及 `loader_manifest.json`）并跳过加密 `.bin` 重打包，与 `--emit-fxpatch`/`--build-patch` 互斥；无密钥未传 `--eg-only`/`--dry-run` 时在创建输出目录与写盘前即时拒绝。

- **跨平台离线 HTML `.fxpatch` 还原器（[z52_patcher.html](../tools/z52_patcher.html)；纯宿主工具，常驻与动态补丁逐字节零漂移）**：
  - 新增零外链、严格 CSP（`default-src 'none'`）的离线单文件图形界面工具，与 [cipher_patch.py](../z52patch/cipher_patch.py) 1:1 校验对齐（严格 Stored-ZIP / RFC 8259 JSON / 纯 JS SHA-256 兼容 `file://` / 默认 `.DO_NOT_FLASH` 安全后缀），附带中英文切换、系统深浅色与可选 `WL.PATCH`（`WL52` / ABI v3 / Pure-RO / CRC32 / `loader_id`）配对核验；同步在 [test_cipher_patch.py](../tests/test_cipher_patch.py) 补齐 Node.js 离线引擎对齐与篡改回归测试，并更新中英文 README。

- **连续实况照片 Stage 3A/3B/3C（Nikon 兼容双格式混流 + Apple/纯 Android 机内有声回放 + 独立对抗审查加固；`release` `0xa0ec6e4a` / `debug` `0xf95f840f` 常驻双档逐字节零漂移、免重刷 `.bi`）**：
  - **Nikon 兼容混流器（[z52_live_mux_nikon.c](../runtime/codecs/z52_live_mux_nikon.c) / [z52_live_mux.c](../runtime/codecs/z52_live_mux.c) / [z52_live_mux_apple.c](../runtime/codecs/z52_live_mux_apple.c) / [z52_live_mux_android.c](../runtime/codecs/z52_live_mux_android.c)）**：落地 SPS `conformance_window` 裁剪（`1280×864 → 1280×852`）、真实 PTL `hvcC`、每帧 3 B HEVC AUD、IDR GOP 分 chunk、`30000/1001` CFR 与 `udta/NCDT`（`NCHD` + `NCTG` + 冻结窗口 `320×212` 缩图编码的 4 张 4:2:2 基准 JPEG + `NCDB`）；Apple `.MOV` 使用 24 B `ftyp 'niko'` 并将 `trak(mebx)` 严格置于 `moov` 末尾（兼顾 iOS 封面时间与机内内存裁剪）；Android `LVP_####.JPG` 内嵌 28 B `ftyp 'niko'` + `mp4a` AAC-LC（24 帧分 chunk）+ `udta/NCDT`（`0x31=2, 0x33=16, 0x34=48000`），保留完整 Google XMP / OPPO `oplus_8388608` / Samsung `SEFT`；同步修复 [z52_wave5.c](../runtime/drivers/z52_wave5.c) NV12 槽位按 32 行对齐避免相邻槽位 UV 越界。
  - **Stage 3A/3B/3C 回放桥与纯 Android Tail-View（[live_photo_pb.c](../features/photo/live_photo/live_photo_pb.c) / [z52_pb_bridge_addrs.h](../firmware/z52_c120/z52_pb_bridge_addrs.h)）**：新增冷启 `DCIM/100LIVE_/` DCF 内存表剔除；回放 `mux_task` 异步按盒结构校验 `LIVE####.MOV` 并自动回退探测纯 Android `LVP_####.JPG`（解析末尾 `SEFT` 定位 `[mp_base, mp_len)`），经 `z52_osd_badge` 独立槽 2（`y=204`，与取景槽 1 `y=168` 彻底分离）显示 `◎ LIVE` 徽标；按 `REC` 经 DCF 节点 `format_mask`（MOV `bit 5` / MP4 `bit 7`）+ 槽 21/22/23 + 纯 RAM 包装（`FW_W5_DEC_CB_SLOT_VA` 同步 Wave5 解码几何与 `FW_MOVCS_CROP_WH_VA` `IMPRSZ` 源裁剪至 `1280×852`、持久化 `FW_NCTG_VTABLE_VA` / `FW_MP_VTABLE_VA` `open/read/seek` 提供 Apple 8 字节 SWAR `moov` 裁剪与 Android Tail-View 虚拟切片）启动原厂 MoviePlay `0x05CD`。
  - **独立对抗审查加固与实机稳定性收口（C1–C4 / H1–H5 / M1 / M3 / M5 / L1 / L3 + `P-PB-01`）**：`lp_pb_app_active_wrap` 优先处理 `EXIT_0/1` 并移除 `0x4063A824` 返回后的嵌套 `page_lock`/`goto_page_ex`/`0x06EC` 重载，`lp_pb_check_exit` 严格等待 `FW_W5_VDI_BASE_VA == 0` 排空后再还原 MoviePlay 虚表；写盘前自动清理托管目录 `DCIM/100LIVE_/` 内同号陈旧 `LIVE/LVP_` 伴随文件解决删图重号首张缺失（不动原厂 `DCIM/NNNNCZ52/`）；`Both` 模式抢占将 SD 读写切片降至 `256 KiB` 并在每帧/每次 I/O 边界检查取消，配合 `4.0 s` 排空上限消除拍后秒按回放卡死；`redirect_active` 升为 3 态原子生命周期，`z52_imb_release` / `z52_w5_open` / `z52_lp_pb_cache` 全线原子加固。
  - **通用面板交互与原厂 4 态开关升级（[z52_ui_bars.c](../runtime/ui/z52_ui_bars.c) / [z52_png_service.h](../runtime/drivers/z52_png_service.h) / [z52_menu_kit.c](../runtime/ui/z52_menu_kit.c) / [menu_gen.py](../z52patch/menu_gen.py) / [ui_bar_pngs.py](../z52patch/ui_bar_pngs.py)）**：`Z52_UI_BAR_TOGGLE` 改为运行期直查原厂 PNG 资源表 `0x1259..0x125C`（`96×46 RGBA` 黄灯 ON / 灰灯 OFF 及半透明置灰态，零原厂素材拷入补丁并物理删除旧合成开关生成器）；同步原厂全局禁用表 `fw_menu_set_item_disabled`，为所有 `PanelWidget` 落地上下键自动跳过灰显行及禁用行 `OK`/触屏不退出并弹回启用行；实况菜单录音/快门静音升级为二值开关，父菜单改用紧凑短标（`关 / Apple / 安卓 / 双模`）。

- **跨平台（EXPEED 6/7）核心原语抽象与收口（Phase 1–3；`release` `0xa0ec6e4a` / `debug` `0xf95f840f` 双档常驻逐字节零漂移、免重刷 `.bi`）**：
  - **Phase 1（后端/内存/运行态/RTOS）**：新增 [fw_platform_backend.h](../firmware/z52_c120/fw_platform_backend.h) 收敛 EXPEED 7 / TOPPERS-FMP 平台后端（`z52_pa_t`/`z52_irq_flags_t`/Cache/屏障/计时/RTOS 映射）；扩充 [z52_mem.h](../runtime/core/z52_mem.h)（`__may_alias__` 修复 `z52_mem_copy64()` 严格别名 UB 并补 4B 快路径，新增屏障/volatile 拷贝/MMIO/计时原语，全量迁走非驻留裸 `dmb ish*` 并删除测试正则 hack）；新增 [z52_rtos.h](../runtime/core/z52_rtos.h)（3 态幂等 `z52_rtos_task_spawn_once`、零内核对象任务态轻同步与临界区，将 `live_photo.c` 拆为独立 `cap_task`/`mux_task` 修复部分失败踩栈 bug 且保持原调度节奏不变）；新增 [z52_cam_state.h](../runtime/services/z52_cam_state.h) 并物理删除同址重复宏 `FW_OG_SHOOT_MODE_VA`、`FW_STILL_MOVIE_REC_STATE_VA`、`Z52_SILENT_MODE_VA`。
  - **Phase 2（构建助手/IMB/OSD 徽章/CRC32）**：在 [target.py](../z52patch/target.py) 新增 `TargetProfile.make_hook()` 穿透替换全部 9 个 `feature.py` 手拆挂点样板并清除 `Z52_C120_PROFILE` 默认参数，由 [builder.py](../z52patch/builder.py) 生成 `Z52_TARGET_ID` 替换 `z52_ptp_debug.c` 硬编码目标名；新增 [z52_imb.h](../runtime/drivers/z52_imb.h)（分离 `.pa`/`.va`）迁移 `z52_wave5.c`/`live_photo.c`；新增按需链接左栏固定槽位徽标引擎 [z52_osd_badge.c](../runtime/drivers/z52_osd_badge.c) 迁移 `photo_fx`/`live_photo`（冻结 `z52_osd.{h,c}` 零改动）；新增 64 B 查表流式 [z52_crc32.c](../runtime/services/z52_crc32.c) 替换全部 7 份非驻留实现并物理删除 `z52_lut_io.c`，于 [z52_lut_io.h](../runtime/services/z52_lut_io.h) 收口 `z52_lut_scratch_try_lock/unlock`。
  - **Phase 3（独立对抗评审与文档同步）**：完成 4 项硬实证对抗评审（0 BLOCKER，补强 `z52_rtos_sem_post`/`event_set_bits` `SEQ_CST`、`z52_imb_borrow` 零 PA 拒绝与 `z52_osd_badge_sync` 无符号槽位校验），全仓旧接口/重复宏/裸屏障/硬编码目标名零残留，同步收口 `AGENTS.md` 与架构/状态文档。

- **连续实况照片 Stage 2（48 kHz 立体声录音 + Apple `lpcm` / Android `mp4a` AAC-LC 双标准混流 + 快门静音；常驻一次性合入槽 10/15/18/21/22/23，须重刷 `.bi`，后续 Stage 3 免再重刷）**：
  - **目标与驱动层**：新增 [z52_audio_rec_addrs.h](../firmware/z52_c120/z52_audio_rec_addrs.h)、[z52_pb_bridge_addrs.h](../firmware/z52_c120/z52_pb_bridge_addrs.h) 与 Pure-RO 录音驱动 [z52_audio_rec.c](../runtime/drivers/z52_audio_rec.c)（复用原厂 SoundTest 消息 `0x42030101..10B` 与原厂 1 MB DMA 环 `0x0A03352BF0`，无锁回调暂存 + worker 线程 WM8962 R21/R22 取消静音/还原，槽 10 抢占守卫放行 `0x4203010F` 快门/提示音）。
  - **编码与混流层**：新增独立零依赖 Pure-RO ISO 14496-3 AAC-LC 48 kHz 立体声编码器 [z52_aac_enc.c](../runtime/codecs/z52_aac_enc.c)（512 点 FFT MDCT + Codebook 11，`AudioSpecificConfig = 0x11 0x90`，`<256 B` 栈）；升级 [z52_live_mux.c](../runtime/codecs/z52_live_mux.c) 支持 Apple `.MOV` 三轨（`hvc1` + `mebx` + 24-bit LE `lpcm`）与 Android `LVP_####.JPG` 双轨（`hvc1` + `mp4a`/`esds`），音频关闭或缺失时自动回退纯视频。
  - **菜单、设置与 Stage 3A / 双线程零 UAF 优化**：`live_photo` 升级为 `PanelWidget` 子面板（格式 / 实况录音 / 快门静音），新增 SNOR W2 bits 0–1（`live_photo.audio_off`、`live_photo.shutter_mute_off`），扩展 RAM 槽增至 `14,336 B`，零常驻槽实现 `FW_SHUTTER_VOL_VA` 录音期间静音并自动恢复；拆分为双线程（`cap_task` pri 180 / `4,864 B` 栈专职 Wave5 + 音频滚环，`mux_task` pri 185 / `4,096 B` 栈专职 AAC-LC + SD 写卡），以单一原子 CAS 状态机 `mux_state`（`IDLE/PENDING/RUNNING`）+ `lp_mux_cancel_and_drain` 严格保证仅在两线程均归零后才释放 `PID 0x29`（根除 UAF 花屏），含 WM8962 热唤醒全零块掉电自愈、64-bit 拷贝、循环 `yield`/取消与 `0.5 s` IDR；Apple 与 Android `LVP_####.JPG` 统一归口 `DCIM/100LIVE_/`（对齐 Z8 保持主目录零重复）并挂载槽 15（`dcf_dir_filter`）；Stage 3B 回放徽标与 3C REC 机内播待推进。
  - **架构与拆 TU 收口（常驻双档零漂移）**：将 `z52_mem_now_us()` / `z52_mem_zero()` / `z52_mem_copy64()` 收敛至 [z52_mem.h](../runtime/core/z52_mem.h)、将 `fw_rtos_task_attr_t` 与 `z52_audio_rec_addrs.h` 统一归口 [fw_api.h](../firmware/z52_c120/fw_api.h)、在 [z52_audio_rec.c](../runtime/drivers/z52_audio_rec.c) 封装 `z52_audio_rec_should_preempt()` 消除业务层消息号泄漏；将 `z52_live_mux.c`（1,219 行）拆为 `z52_live_mux{,_apple,_android}.c` + `z52_live_mux_internal.h`，将 `live_photo.c`（1,188 行）拆为 `live_photo{,_dcim,_hooks,_menu}.c` + `live_photo_internal.h`（同时删废弃 `dir_len` 并收敛测试 `RELEASE_LOADER_ID` 单源基线）。

- **连续实况照片 Stage 1（EXPEED 7 Wave5 硬件 HEVC + Apple/Android 双格式；常驻新增槽 14/46/48，须重刷 `.bi`）**：
  - **目标与驱动层**：新增 [z52_wave5_addrs.h](../firmware/z52_c120/z52_wave5_addrs.h)（21 项 C1.20 实机核验 Wave5 入口/状态表地址）与 Pure-RO 驱动 [z52_wave5.c](../runtime/drivers/z52_wave5.c)（空闲客户端 4、`1280×852 @ 20 Mbps` 8-bit HEVC Main、2×2 双线性 Y/UV 缩放、按需借用 `PID 0x29` 并在槽 14/46 抢占时原子释放 + 2 秒冷却）。
  - **封装与业务层**：新增 Pure-RO 编解码封装器 [z52_live_mux.c](../runtime/codecs/z52_live_mux.c)（Apple QuickTime `.MOV` + `mebx` + 原位 MakerNote `0x0011` UUID 保 MPO；Android 单文件 JPEG + `804 B` Google XMP + MP4 + `SEFT` + `oplus_8388608`，支持 Z5 II `64 KiB` APP1 + `102 KiB` SOS 头部与 `415 B` HEVC SPS）及 [features/photo/live_photo/](../features/photo/live_photo/feature.py)（12 KiB 扩展 RAM、SNOR W4 bits 10–12、照片菜单 `OFF / Apple / Android / Both`、Slot 53 WB `DC CIVAC` 30 fps 乒乓无撕裂快照、prio 181 后台任务）；Stage 1.5 加固（常驻零漂移）：按 C1.20 ROM（`0x40888128..0x408881A4`）核验的位域直接解包 `file_id`（`slot/dir_num/file_num`）精确匹配双卡槽与自定义目录/前缀，改用单飞状态机自然合并连拍/备份卡写盘并超时释放纯 RAW 挂起，新增取景页 `LIVE` OSD 状态徽标（白框待命 / 黄框后录合成，切模式自动擦除），并优化 [z52_wave5.c](../runtime/drivers/z52_wave5.c) 64-bit 码流搬移。

- **FXCore 全仓架构重构与收口（阶段 ①–③；`release` `loader_id = 0x45d3ec03` 与 `debug` 常驻双档全程逐字节零漂移、免重刷 `.bi`）**：
  - **阶段 ①（`debug` 模块化拆薄与目标去硬编码，`907dce0`..`ada9709`）**：将 `ptp_debug` 拆为 `z52_ptp_{debug,usb,mem,wp,fs}.c`，将 `observer` 拆为 `z52_observer.c` + `z52_obs_{sample,hotprobe}.c`；将 `tools/ptp/shell.py` 拆分为 `shell.py` + `cmd_debug.py` + `cmd_fs.py`（零转发壳），抽取 `rtos.py` / `analysis.py` 共享逻辑并消除 `tools/ptp/` 中 `z52_c120` 裸地址硬编码；测试拆分 `test_ptp_{firmware,host}.py`。
  - **阶段 ②（目标单一事实源与 `--target` 解耦，`bffda52`..`ae27b5c`）**：收敛测试公共夹具至 `tests/helpers.py`（物理删除旧过渡夹具与旧基线重复用例）；`firmware/z52_c120/layout.toml` 与 `builder.py::emit_target_headers()` 统一生成 `gen/z52_memory_map_gen.h` 与 `gen/z52_fw_addrs_gen.h`，合并原独立 OpenGate Python 地址表并删除重复裸地址宏；全仓构建/工具改为经 `z52patch/target.py::load_target()` 加载，新增 `patch.py --target <id>` 与 `tools/z52_ptp.py --target <id>`，`plan_build()` 拆分为聚焦子阶段，`test_architecture_audit.py` 硬守零直接 `firmware.z52_c120` 导入与零跨功能包含。
  - **阶段 ③（构建器/QEMU 归口、C 巨石拆分与文档对齐，`59db537`..本提交）**：在 `z52patch/linker.py` 抽取共享 AArch64 重定位器并消除 `wl_patch.py` 重复实现；将 `wl_patch.py` 拆分为 `slots.py` + `manifest.py` + `wl_patch.py`（零 Compat Shim）；将 `menu_gen.py` 生成主函数拆分为内聚子函数；QMP/GDB/QSD2 与 `QemuSession` 单向收敛至 [tools/qemu_harness.py](../tools/qemu_harness.py) 并瘦身 [tools/z52_ctl.py](../tools/z52_ctl.py)；拆分四个 C 巨石文件（`z52_lv_pipe.c` + `z52_lv_lut3d.c`、`z52_isp_mipu.c` + `z52_isp_mipu_still.c`、`photo_fx.c` + `photo_fx_kernel.c`、`nraw_opengate.c` + `nraw_menu.c` + `nraw_hooks.c`）；同步全仓减法式文档重构。

- **UI 菜单修复与 500 ms 电子快门音导入（`db92f44`，常驻零漂移）**：
  - 修复 `0x113` FSFR 列表与面板控件 UTF-16LE 绑定、面板禁用态/进度条/闪屏问题；将 UI 共享区扩至 **16 KiB**（`0x0A1659C000..0x0A1659FFFF`），文本槽上限由 24 码元扩至 **40 字符**（文件浏览 38 字符 / 980 px）；[z52_wav_io.c](../runtime/codecs/z52_wav_io.c) 与 `shutter_sound` 支持最长 **500 ms**（`<=96,064 B` `.ZSM`，96 KiB 扩展 RAM 槽，兼容旧 7,776 B 文件）。

- **USB/PTP 调试通道三项端到端性能优化（Opt 2/3/4，仅 `--profile debug`；`release` 常驻 `loader_id = 0x45d3ec03` 零漂移、无需重刷，设计见 [DEBUG_TOOLING](DEBUG_TOOLING.md)）**：
  - **Opt 2（纯 C# 二进制帧 WPD 桥）**：[wpd_bridge.py](../tools/ptp/wpd_bridge.py) 移除每包 JSON/Base64 PowerShell 循环，改为 C# `RunBinaryLoop()` + `ExecRaw()` 原生二进制流直通（`Z52WPD1\n`、直接 `Marshal.Copy`、16 MiB 帧上限、`TRANSFER_CONTEXT` `finally` 释放与 Python `Ctrl-C`/断流自动销毁）。
  - **Opt 3（2×256 KiB 异步乒乓写 + 后台预读）**：[layout.toml](../firmware/z52_c120/layout.toml) 将 `ram.patch_ext` 扩至 `768 KiB`（256 KiB 功能 + 512 KiB 双缓冲，`WL_EFFECTIVE_CODE_MAX = 1.75 MiB`，零常驻 Loader 修改）；新增 `FXP2_CAP_FS_PIPELINE`（`1<<16`）、4 态 SPSC 异步写（`0=FREE→3=FILLING→1=QUEUED→2=WRITING`，免逐块 `FETCH`）与 `FXP2_FS_OPEN_FLAG_PREFETCH`（记录 `fs_file_size` 避免越界预读，消费时再提交统计）；`sd.py` 清理前复核录像态与槽位 `mount_gen`。
  - **Opt 4（TOPPERS/FMP 即时唤醒与真实时钟节拍）**：接入原厂 `fw_tslp_tsk (0x40186F2C)` + `fw_wup_tsk (0x401870B8)` 替代 `fw_dly_tsk(2)` 轮询（每 32 次忙循环让出 1 ms 防饿死低优先级任务）；`ptp_refresh_gate()` 改用 `CNTPCT_EL0`/`CNTFRQ_EL0` 严格按 50 ms 真实时间节拍轮询 `WL.DBG`。
  - **验证**：独立对抗审查（C1/H1/H2/M1–M3/LOW 1–4 闭环）；宿主 199 项 + QEMU 两套 USB/IP E2E + **实机 Nikon Z5 II C1.20（`WL.PATCH` `399,320 B, crc32=0x4795e359`）全 4 传输模式通过**：`--wpd`（8–16 MiB `raw_push=16.36–18.74` / `e2e_push=10.46` / `crc32=34.19–35.91` / `pull=13.09–13.44 MiB/s`，写/拉提速 3.0×–5.9× / 4.3×，100 RPC `123 req/s`）、`--usb`（8 MiB `17.93 / 9.93 / 34.67 / 10.17 MiB/s`，100 RPC `99.1 req/s` +42%）、`--ssh --wpd/--usb` 与全量 62 条 `shell` 命令 + 18 个 GDB RSP 包 + 23 条 `monitor` + `Z1`/`Z2`/`D` 全过，末态零异常。

- **通用交互调试终端、标准 AArch64 GDB RSP 实时桩、6 槽硬件断点与 `tools/ptp/` 模块化（仅 `--profile debug`；`release` 常驻零漂移）**：
  - **6 槽 3 核非停机硬件执行断点（[z52_ptp_wp.c](../features/debug/ptp_debug/z52_ptp_wp.c) / [z52_vbar_vec.S](../features/debug/ptp_debug/z52_vbar_vec.S)）**：支持 `DBGBVR0..5_EL1`（`EC=0x31`）+ 无阻塞 `snap_lock` 抓取完整 31-GPR + `SP`/`ELR`/`SPSR`/`FAR`/`ESR`/`TPIDR` 命中快照（`BP_SET`/`BP_CLEAR`/`DBG_SNAP`、`ptp_debug` RAM 37 KiB）；硬拒 Loader cave、原厂 VBAR、自有 `.text.vbar` 与 `.text` 向量处理器区间。
  - **统一终端与标准 GDB RSP（[z52_ptp.py](../tools/z52_ptp.py) / [shell.py](../tools/ptp/shell.py) / [gdb_stub.py](../tools/ptp/gdb_stub.py)）**：`tools/ptp/` 拆分为 8 个单一职责模块；统一单一入口支持彩色交互 `shell`（双栏 `help`、`clear`/`cls`、`cd -`、严格缺参校验，`NO_COLOR`/非 TTY 自动纯文本）、`gdb-stub`、`-c` 批量、符号/子命令 Tab 补全、`disasm`/`dump`/`find`/`strings`/`prop`/`cat`/`cancel`、全 128 槽 `trace`（微秒延迟表 + `--json`）与 `sample status|cancel`；GDB RSP 完整支持 `target.xml`、513 线程分页与批量 TCB 上下文缓存、`Z1`/`Z2..Z4`→`T05hwbreak`/`T05watch`/`T05rwatch`/`T05awatch` 与 AArch64 `vCont;s` 非停机视图步进、`monitor probe/trace/bt/prop/sysregs/crash/log/sd/sym/disasm` 与正常/异常断连自动撤防断点/热探针（已通过真实 GNU `gdb-multiarch` 17.1 实机全量验收与 40 命令 Shell 实机回归）；同步修复 `Fxp2Client._ensure_hello()` 在 `cancel()` 先行时漏填 `session_id` 的缺陷，并以标准库 `binascii.crc_hqx` 将 `tools/selftest.py` 缩短至 ~20 s。

- **Stage 3A/3B 观测器与热探针、Stage 3C 3 核 Watchpoint、256 KiB SD I/O 与 `layout.toml` SSOT（仅 `--profile debug`；`release` 常驻零漂移）**：
  - 新增 [layout.toml](../firmware/z52_c120/layout.toml) + [layout.py](../firmware/z52_c120/layout.py) 与 `patch.py --show-layout`（全 13 区无重叠校验与静态生成 `gen/z52_memory_map_gen.h`）。
  - 新增 [features/debug/observer/](../features/debug/observer/feature.py)：Pure-RO 48 KiB EventTrace 循环环（768 条、ABA 安全停机、离线调用树与分位延迟）、有界 LiveView NV12 ROI FrameSample 与 16 路只读 RX 跳板热探针（仅 System DRAM `.text` 单条 32-bit `B/BL` 原子热插拔与断线无损还原）。
  - `ptp_debug` 拆分为 `z52_ptp_{debug,wp,fs}.c`；在 `VBAR_EL1` IRQ 入口落地基于 `config_gen`/`cpu_synced_gen[4]` 的无锁 3 核同步与 `EL1t` 解屏蔽 `SPSR.D`；新增 FXP2 256 KiB SD 流式读写与机内物理回读 CRC32（实机 S1–S6 并发压测 23,955+ Watchpoint 命中零崩溃、108.7 MB 原厂固件机内 CRC32 `34.70 MiB/s`）。

- **`VBAR_EL1` 安全访存兜底、崩溃黑匣子与 `rtos_printf` 日志流（Stage 2B，仅 `--profile debug`；`release` 常驻零漂移）**：
  - 新增 2 KiB 对齐 16 槽 `VBAR_EL1` 异常表与 8 个无栈叶探针（仅 `EC=0x25` 命中探针区间时恢复返回 `ERR_FAULT`；意外崩溃写 4 KiB 黑匣子并无损转交原厂）；新增 `debug` 专属槽 68/69（`rtos_printf_log` / `rtos_mod_log`）与 16 KiB `nofp+nosimd` 日志环；实机通过真机 Data Abort 自动恢复（`ESR=0x96000004`）与 82 模块日志流验证。

- **无密钥密文差分补丁工具链（`z52.ciphertext-patch/v1`，纯宿主工具，常驻零漂移）**：
  - 新增纯标准库 [cipher_patch.py](../z52patch/cipher_patch.py) 与零第三方依赖 CLI [z52_patcher.py](../tools/z52_patcher.py)（`inspect`/`apply`，默认保留 `.DO_NOT_FLASH`、绝不覆盖已有文件、写后强制 `fsync` + 回读校验）；[patch.py](../patch.py) 集成 `--emit-fxpatch`（仅在 `verify_package_pair` 通过后生成，严禁包含密钥、盐或未改动原厂明文）。

- **LiveView 管线仲裁、运行库五目录收口与旧遗留清理（常驻 `loader_id = 0x45d3ec03` 零漂移）**：
  - 补丁侧运行库全部归位至 `runtime/{core,services,drivers,ui,codecs}/`（根目录零 `.c/.h`），新增 `z52_str` 切断 `runtime/codecs/` 对 `runtime/ui/` 的反向依赖；新增 [lv_gen.py](../z52patch/lv_gen.py) 与 `Feature.lv_requests()` 声明式 LiveView 管线仲裁，全功能迁走驱动发布/借用/去重 API（零直访驱动控制块）。

- **声明式控件、双语渲染与 7 功能菜单全量迁移（常驻零漂移）**：
  - 新增 [ui_schema.py](../z52patch/ui_schema.py)（`PageSpec`、`Text(zh, en)`、`Choice`/`Toggle`/`Panel`/`List`/`FilePicker`/`AssetManager` 控件）、[z52_i18n.h](../runtime/ui/z52_i18n.h) 与 [z52_widgets.c](../runtime/ui/z52_widgets.c)；[z52_menu_kit.c](../runtime/ui/z52_menu_kit.c) 全量切至 `fw_text_store_utf8` + `mode=4` 与按脚本隔离字库缓存（根治 `'q'` 缺字），补齐面板主/副拨轮 `0x2C9..0x2CC` 路由并完成 7 功能 12 菜单迁移。

- **类型化设置、卡上双副本配置与加强版 8 层 ViewStack（常驻零漂移）**：
  - 新增 [settings_catalog.py](../firmware/z52_c120/settings_catalog.py)、[settings_gen.py](../z52patch/settings_gen.py) 与 [z52_settings.c](../runtime/services/z52_settings.c)（构建期全局位片冲突/退役键校验与四态解码，7 功能 11 项 SNOR 设置全量迁移）；新增 [z52_card_cfg.c](../runtime/services/z52_card_cfg.c)（`Z5CF` v1 `CFG0/CFG1.BIN` 双副本交替校验、严格绑定 `(drive, mount_gen)`、录像停写、拔卡作废）；新增 [z52_view_stack.c](../runtime/ui/z52_view_stack.c) 固定 8 层栈与事件归一化路由。

- **统一 `TargetProfile` / `BuildPlan` 与槽 43 公共 PNG 服务（常驻零漂移）**：
  - 新增 [profile.py](../firmware/z52_c120/profile.py)、[target.py](../z52patch/target.py)（含非可刷模拟目标）与唯一规划入口 [plan.py](../z52patch/plan.py)（一次规划、只读消费、`profile`/能力门禁）；新增 [png_catalog.py](../firmware/z52_c120/png_catalog.py)、[png_gen.py](../z52patch/png_gen.py) 与 [z52_png_service.c](../runtime/drivers/z52_png_service.c) 统一解耦 `log`/`log_lut`/`photo_lut` 槽 43 图标覆盖。

- **Loader v3 定稿（需重刷匹配的 `eg2270_loader.bi` 并同步替换 `SD:/Z52/WL.PATCH`）**：
  - 常驻源归位并经 `RESIDENT_LOADER_SOURCES` 显式列举与 `assert_resident_symbols_clean()` 审计；ABI v3 扩展至 128 逻辑槽单入口（多订阅在补丁 `z52_wl_entry.c` 静态分发，状态页缩至 `2,480 B`），硬强制 Pure-RO（`data=0, bss=0`）。
  - 新增 0 逻辑槽被动核心服务 `sd_mount_state`（拦截 `fw_sd_mount_set_state @ 0x4088C364` 6 处 `BL`）维护奇偶 `mount_gen[2]`，`z52_fs.c` 补齐严格 `(drive, mount_gen)` 读写与 `Q → A → B` 单卷锁定探测（保留 8.3 短名回退）；确立 `--profile release|debug` 隔离（`release = 0x45d3ec03`、`debug` 独立 `loader_id` 并在版本页标注 `[DBG]`）。

## Loader v2（已停用）

| 日期 | 提交 | `loader_id` | 结论 |
| --- | --- | --- | --- |
| 2026-12-22 | `b09cf0b` | `0x2b168337` | 53/64 槽（98 点，29,144 B）：视频自定义槽升级为单模式 17³ NEON 3D LUT（`.ZVL` v3）并根治槽 17 双重处理；修复 H.265 伪色闪烁与 SNOR Word 4/5 误写；16 槽照片/视频 LUT 与快门音机内导入升级；+128 KiB 扩展 RAM 扩容。实机通过 H.265 24/30/60/120p、N-RAW、`g11` 开关、SDR/HLG 跳过与伪色。 |
| 2026-12-21 | 工作区 | `0xccee8139` | 新增 Stage-0 槽 12/13（53 槽 / 98 点）。照片 LUT 切换为原生 Neutral（`0x03C2`）完整 `0x158` B 配方 Stage-0 临时注入与 Stage-2 曲线隔离（实机验证切云创滤镜零串色）；纳入 [nx-jpeg](../tools/nx-jpeg/README.md)；取消 WL Flat 试验方案。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 完成照片柔光与胶片颗粒（`photo_fx`）：新增独立菜单与 Assist 下方 OSD 徽标；采用原厂 6 缓冲保留帧 `+0xA60` 路径 + 16 像素 NEON 叠加内核，实机 LCD/EVF 无闪烁；HSFC+ C15/C30 下自动旁路预览/徽标/JPEG；新增 SNOR Word 3（`0x0F2C`）持久化。 |
| 2026-12-20 | 工作区 | `0x89ac8530` | 新增 Still MIPU 槽 3/4/7/9（51 槽 / 95 点）。`z52_isp_mipu` 支持静照 `MIPU`（`0x15100000`）2A 硬件调色与 4 档强度菜单，移除旧 JPEG CPU 查表，实机单拍/连拍/预拍通过。 |
| 2026-12-19 | `5922707` | `0x4aef27e1` | 新增 HUD 槽 43/44/63；`False color` 与 `Video Log LUT` 移至视频菜单首屏；HUD 统一显示 `6.0K`/`4.0K` OpenGate 图标、`S·LOG3`/`LOG3G10` 与 `(FC)`/`(LUT)` 徽标；修复首次进菜单标题空白（[P-UI-04](PITFALLS.md#p-ui-04-首次进入菜单时标题空白)）。 |
| 2026-12-18 | `0df1cbc` | `0x4aef27e1` | `raw_precapture` 并入 `full` 预设。 |
| 2026-12-18 | `1d5e951` | `0x04154f3f` | Loader 改为等待原厂 SD 初始化完成标志（[P-LDR-04](PITFALLS.md#p-ldr-04-首次加载时的-sd-探测)）；修复快速关开机释放模式栏不弹与视频预设回退（[P-PWR-02](PITFALLS.md#p-pwr-02-快速关开机后释放模式栏不弹)、[P-PWR-03](PITFALLS.md#p-pwr-03-关机后视频预设回退)）。 |
| 2026-12-18 | `ea8cc92` | `0x14610660` | 新增 UI/HUD 槽 37–42（44 槽 / 82 点），C15/C30 下解锁 `0x01A` 画质行与 `0x02D` 三项选择。 |
| 2026-12-18 | `e1cbf83` | `0xf8804223` | 修复 RAW 预拍拍后卡死（[P-STILL-01](PITFALLS.md#p-still-01-raw-预拍拍后卡死且无文件)）；增加 `NO_FILE`/`READ_ERR` 有界重试，LUT 关闭时启动不探测 SD。 |
| 2026-12-18 | `6f59a03..937519c` | `0x325d8374` | 确立 Loader v2（ABI v2、稀疏逻辑槽 38/73、`b_cond_skip`、结构化 manifest 与原子发布），实现 `runtime/z52_still` 与 `raw_precapture`，清除全部 v1 兼容代码；技术细节见[静照专题](reference/STILL_CAPTURE.md)。 |

## v1 时代（已停用）

ABI v1 每物理点占一槽（上限 64），以下 ID 均不可用于现行 Loader：

| 日期 | `loader_id` | 里程碑 |
| --- | --- | --- |
| 2026-12-17 | `0x2bad793d` | 63/64 槽：确立常驻零策略边界（槽 19/62 回归通用），Multi-Log 实机 40 色 ΔE00 校准（见[ISP 专题](reference/ISP_COLOR.md#视频录制曲线)），修复 LUT 锁清零（[P-CLR-03](PITFALLS.md#p-clr-03-lut-槽全显示-empty)）与电子快门无声（[P-AUD-01](PITFALLS.md#p-aud-01-电子快门无声)），补发 N-RAW 同尺寸换画幅取景重建。 |
| 2026-12-17 | `0x66fbc9fa` | 53 槽版：确立三引擎分工（照片 `MIPU_LV`、视频监看 DISP、伪色 WB 别名）。 |
| 2026-12-16 | `0x1867c68e` | 18 槽初版：跑通“常驻 Loader + SD 卡 `WL.PATCH`”动态加载架构。 |
