# 文档索引

| 文档 | 内容 |
| --- | --- |
| [项目首页](../README.md) | 简介、快速开始、构建、SD 卡布局、回退、机身菜单速查、LUT 与快门音制备 |
| [开发规范](../AGENTS.md) | 常驻 Loader 边界、依赖方向、纯只读检查、实机与仿真边界 |
| [功能清单](FEATURE_STATUS.md) | 各模块三端验证状态、待开发方向、硬件边界与资源预算 |
| [架构](ARCHITECTURE.md) | 三层代码、TargetProfile 与 BuildPlan、FXCore（ABI v3）槽模型、状态 RAM、SNOR 持久化与功能联动 |
| [调试工具链](DEBUG_TOOLING.md) | `--profile debug` FXP2 USB/PTP 架构、内存布局、安全红线、`z52_ptp` 全命令、GDB RSP 与实机基准 |
| [测试指南](TESTING.md) | `selftest`、QEMU 启动与 `z52_ctl`、按键与菜单坐标、RAM 轮询、QMP/GDB 规范与 ROM 复核 |
| [UI 开发指南](UI_DEV_GUIDE.md) | FXCore 声明式控件、PanelRow、FilePicker、0x021 确认弹窗与双语红线 |
| [故障根因](PITFALLS.md) | 按现象排查、按子系统分组的根因条目（`P-XXX-NN`） |
| [变更记录](CHANGELOG.md) | 各版本提交、`loader_id` 和里程碑结论 |

**参考专题**（原厂逆向结果）

| 文档 | 内容 |
| --- | --- |
| [包格式与地址](reference/FIRMWARE_FORMAT.md) | 原厂包与 5 个成员、代码洞与冷启动拷贝、MMU 与 WB/NC 别名、`WL52` 头、QEMU 差异 |
| [原生菜单与 HUD](reference/UI_MENU.md) | 菜单声明与事件表、页号、动态文本槽、版本页、N-RAW 行表、字库、LiveView HUD 与 PNG 图标 |
| [ISP 与色彩](reference/ISP_COLOR.md) | `.ZPL`/`.ZVL` 机内拟合、`MIPU_LV`/2A 照片调色、Multi-Log 曲线与 ΔE00 校准、DISP、伪色与柔光/颗粒 |
| [传感器与视频](reference/SENSOR_VIDEO.md) | 菜单到传感器的切换阶段、预览与 NEV、MP4 代理、几何表、码率与内存池、Z6 III 移植边界 |
| [静照与 RAW 预拍](reference/STILL_CAPTURE.md) | 交互与文件结果、IMB 内存池与带宽、前后端交接、文件预约、HE 长度、写入与回收 |

## 信息写在哪里

每类信息只在一处维护，其他地方用链接引用。

| 信息 | 位置 |
| --- | --- |
| 功能状态、三端验证摘要、待开发方向与资源预算 | FEATURE_STATUS |
| 构建快照（提交、`loader_id`、总槽数、物理点数） | CHANGELOG「当前版本」，其他文档只放链接 |
| 某个版本做了什么 | CHANGELOG |
| `--profile debug` USB/PTP 架构、命令与基准 | DEBUG_TOOLING |
| 故障现象、根因、修法 | PITFALLS（新条目按子系统追加 ID，已有 ID 不改） |
| 宿主与 QEMU 测试流程 | TESTING |
| 原厂地址、结构、调用关系 | reference/ 下对应专题 |
| 开发约束与红线 | AGENTS.md，其他文档不重复 |

## 维护约定

- 修改代码后同步更新受影响文档；宿主、QEMU、实机结果分开写。
- 不写外部通识与多轮排错流水账；大段代码放进 `tools/`，文档只写用法。
- 提交前运行 `python3 tools/check_docs.py`（`selftest.py` 已包含），核验死链、锚点及 `CHANGELOG` 与 `loader_manifest.json` 一致性。
