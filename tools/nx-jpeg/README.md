# nx-jpeg · Nikon NEF + NP3 → JPEG / 16 位 TIFF

本地无头导出，不打开编辑器，不上传照片。WL Flat 选择 NX 后端，保留 NP3 自定义曲线。下列命令从仓库根目录执行。

## WSL 快速开始

本机已装 NX Studio，目录内的 `.win-python` 是独立的 Windows Python 3.13.9 和 Pillow 13 运行环境，未纳入 Git。其他机器可用 `NX_WIN_PYTHON` 指向从 WSL 可执行的 Windows Python 路径，需安装 requirements.txt 里的依赖。启动器使用 Windows 原生临时目录，只在输出成功后发布到目标目录。

```bash
raw=build/wlflat/cal_photo/gray/WL_FLAT/DSC_5765.NEF
look=build/wlflat/WL-Flat-Lab/NIKON/CUSTOMPC/PICCON02.NP3
mkdir -p build/wlflat/nxout
tools/nx-jpeg/nx-wsl "$raw" "$look" build/wlflat/nxout/wl.tif
tools/nx-jpeg/nx-wsl "$raw" --as-shot build/wlflat/nxout/shot.tif
```

输出用 .jpg 或 .jpeg 时，默认质量 95，4:4:4。用 .tif 或 .tiff 时校验 RGB 三通道各 16 位并原样保留渲染结果，避免 Pillow 重编码造成位深损失。请求转换至 sRGB，本机 TIFF 不含 ICC。不要用内嵌预览代替 RAW 渲染。

批量场景照片放到 `build/wlflat/cal_photo/scene`，无需手工生成 JPEG。以下命令仅处理该目录第一层的 NEF，按同一文件名导出。目标目录须事先创建。已存在同名目标或名称冲突时整批拒绝启动。运行中出错会保留已完成的文件。

```bash
src=build/wlflat/cal_photo/scene
look=build/wlflat/WL-Flat-Lab/NIKON/CUSTOMPC/PICCON02.NP3
mkdir -p build/wlflat/nxout/{wl,shot}
tools/nx-jpeg/nx-wsl "$src" "$look" build/wlflat/nxout/wl --batch tif
tools/nx-jpeg/nx-wsl "$src" --as-shot build/wlflat/nxout/shot --batch tif
```

`--as-shot` 按拍摄时设置渲染，忽略原目录手工编辑。它不会把不同照片强制改为 Neutral。使用拍摄设置作为统一参考前，核对每张 NEF 的优化校准。完整 6048×4032 TIFF 约 140 MiB，两份约 280 MiB。WSL 入口固定调用 NX Studio。直接运行 Python 脚本时默认仍为 SDK，NX 需显式选取。

| 后端 | 工作方式 | 限制 |
|---|---|---|
| `nx` | 已安装 NX Studio 的 SaveProcess 通过临时 NKSC 接收完整 NP3 | 非公开接口。已在 Windows 1.10.0.3003 对 Z5 II 的无损与 HE★ NEF 实测，升级后应复核 |
| `sdk` | nkfl-cli 读取 NEF，经 Nikon Image SDK 生成 8 位 PNG 再编码 JPEG | 不支持自定义曲线、原生 TIFF、按拍摄设置导出。勿用于 WL Flat 标定 |

## Windows 快速开始

进入 `tools/nx-jpeg` 目录后用 PowerShell 运行。准备 Python 3.10+（64 位）：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\setup-sdk.ps1
.\.venv\Scripts\python.exe nxjpeg.py "D:\photos\DSC_0001.NEF" "D:\looks\MyLook.NP3" "D:\photos\DSC_0001-look.jpg"
```

`setup-sdk.ps1` 只在输入 DOWNLOAD 后下载、校验并解压到本项目的 backend；不安装系统组件。云端已下载核对固定发布包的 SHA-256 及文件清单。使用前请阅读 backend/LICENSE.nikon.txt 和随附许可。本项目不附尼康程序、SDK 或 DLL。如果 PowerShell 策略不允许脚本，无需更改系统策略：从 [nkfl-rs v0.0.0-20260614](https://github.com/PkmX/nkfl-rs/releases/tag/v0.0.0-20260614) 下载 `nkfl-x86_64-pc-windows-gnu.zip`，用 `Get-FileHash` 确认 SHA256 为 `42d540eb1a3d192205c711083954b57ba585678f0067921be453beb8d669b100`，解压到 backend，保留全部同级文件。其他位置用 `--renderer "D:\...\nkfl-cli.exe"` 指定。Pillow 仅用于图像读取和编码；它不解释 NP3。

已有 NX Studio、想试原厂应用自带的渲染器，无需运行 setup-sdk：

```powershell
.\.venv\Scripts\python.exe nxjpeg.py DSC_0001.NEF MyLook.NP3 studio.jpg --backend nx
```

自动查找 Program Files 下 Nikon 目录中的 SaveProcess.exe；也可传 `--renderer "C:\Program Files\Nikon\NXStudio\SaveProcess.exe"`。不要指向 NXStudio.exe。macOS 同样可试 `python3 nxjpeg.py ... --backend nx`，默认查找 NX Studio 应用内 SaveProcess。当前示例均假设输出目录已存在。

## 输出和边界

- 保留原始 RAW / NP3，不读取或覆盖同目录现有的 NX 调整边车，不继承原有手工编辑。Windows NX 后端在本机临时目录生成中间文件，其余后端在输出目录创建临时目录。正常退出或异常时清理。预留足够磁盘空间。不会覆盖已存在的输出文件；并发使用相同输出路径时，至多一次成功。
- `--quality 95`（默认，1–100）；JPEG 4:4:4。输出检查可解码、尺寸一致；不保证与 NX Studio 的 JPEG 编码器、白平衡默认值、ICC、旋转或裁切行为完全一致。ICC 只在中间图自带时保留；不复制原照片 EXIF/GPS。SDK 中间图是未标记色彩配置的 8 位 RGB。
- SDK 可处理对比度、高光、阴影、白/黑电平、饱和度、Color Blender 和 Color Grading；上游没有实现锐化、中频锐化、清晰度、自定义曲线。发现自定义曲线时默认报错。明确接受忽略曲线才能添加 `--allow-partial`；其他未实现的锐度参数也不会还原。相机型号/压缩格式如果不被 SDK 支持会失败，不回退到嵌入式预览。
- 实验 NX 模式按上游协议发送完整的 NP3 文件，禁止使用 RAW 预览并请求不放大。**渲染成功不等于滤镜成功**：版本不同可能会忽略未识别的边车。第一次使用或升级 NX Studio 时请按下方方法校验。
- `--timeout 300` 是单次渲染超时秒数。退出码 0 成功、1 转换失败、2 参数错误。若输出目录是 Linux 非本地文件系统，不支持硬链接时安全失败，不会覆盖原文件。Linux SDK 模式可尝试 `--wine /path/to/wine64 --renderer /path/to/nkfl-cli.exe`，兼容性取决于 Wine。
- 不依赖桌面 UI 操作，但未经验证不承诺 NX 模式在 Windows 服务会话或无显示驱动的机器上可运行。SDK 路径没有依赖桌面 GUI 的脚本逻辑。

## 验证，而不是只看有没有生成 JPG

在同一张照片用 NX Studio GUI 导出两个全尺寸 sRGB JPEG（其他设置一致）：A 用明显改变颜色的 NP3，B 关闭该风格。再用 CLI 渲染 A，目测肤色、色块、边缘和方向；也可运行：

```powershell
.\.venv\Scripts\python.exe verify-look.py studio.jpg gui-profile.jpg gui-neutral.jpg
```

它报告逐像素 RGB RMSE。结果应比中性图更接近目标参考，但更近不是逐像素等价的证明。两个参考几乎一样则测试无结论；尺寸不一致先检查方向、裁切和导出设置。

工具单测覆盖 CLI 帮助、两套后端调用契约（**替身后端**）、真实 Pillow JPEG 编解码、已存在路径保护、输入不变、非法/截断 NP3、自定义曲线处理、超时、后端错误与损坏输出。运行 `python -m unittest discover -s tests -v`。另用公开 978 字节真实 NP3 验证了解析器及曲线检测。单测命令从项目根目录执行 `python3 -m unittest discover -s tools/nx-jpeg/tests -v`，需要 Pillow。

## 依据

- [Nikon NX Studio：自定义 Picture Control](https://www.nikonimglib.com/nxstdo/onlinehelp/en/copy_custom_picture_controls_50.html)
- [Nikon Image SDK](https://sdk.nikonimaging.com/information/en/)、[nkfl-rs 说明](https://github.com/PkmX/nkfl-rs)、[固定版本源码](https://github.com/PkmX/nkfl-rs/tree/933683e)：后端开发基于 2025-11-13 SDK；如需自行构建，请先按上游要求从尼康合法取得 SDK。
- [SaveProcess 社区协议参考](https://github.com/gerard662/nikon-picture-control-matcher)：原作者演示的是 macOS；本包的 sidecar.py 适配其 MIT 许可实现（见 support/LICENSE.matcher.txt）。本工具与尼康无隶属关系。
