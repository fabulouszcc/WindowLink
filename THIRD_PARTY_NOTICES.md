# 第三方组件与发布记录

WindowLink 的原创源码和构建脚本采用 [GPL-3.0-or-later](LICENSE)。

## 0.1.1 联网预览版

DMG 和 EXE 包含 WindowLink 程序、原生启动器、安装脚本和许可证。Windows 安装器使用 NSIS 3.11 的 zlib 压缩，随程序提供 NSIS 的 COPYING。macOS 首次启动从 Astral 的 python-build-standalone 发行页下载 CPython。Windows 安装期间从 python.org 下载嵌入式 CPython。两个平台都从 PyPI 下载原始 wheel，使用前校验锁定的 SHA-256。下载后的依赖保留上游文件和许可。各平台的下载地址和摘要见 [macOS 清单](tools/release/online/macos-arm64.json) 和 [Windows 清单](tools/release/online/windows-x64.json)。

以下记录针对此前单独制作的本地离线测试包。

## 视频组件

PyAV 自身源码采用 BSD-3-Clause。PyPI wheel 同时带有 FFmpeg、x264、x265 和其他编解码库。

| 组件 | macOS ARM64 | Windows x64 |
| --- | --- | --- |
| PyAV wheel | `av-15.1.0-cp313-cp313-macosx_13_0_arm64.whl` | `av-19.0.2-cp312-abi3-win_amd64.whl` |
| wheel SHA-256 | `2f77853c3119c59d1bff4214ccbe46e3133eccff85ed96adee51c68684443f4e` | `3ce5a1d7b916d13c16ac58f1756f0fee4af2d53f02bc1403e18550b50d375a22` |
| FFmpeg | 7.1.1，vendor 标签 `7.1.1-6` | 9.0.2，vendor 标签 `9.0.2-1` |
| x264 源码提交 | `32c3b801191522961102d4bea292cdb61068d0dd` | `b35605ace3ddf7c1a5d67a2eb553f034aef41d55` |
| x265 | 4.1 | 4.3 |

- macOS 来源。 [PyPI 发布记录](https://pypi.org/project/av/15.1.0/#files) · [PyAV 标签源码](https://github.com/PyAV-Org/PyAV/tree/v15.1.0) · [vendor 清单](https://github.com/PyAV-Org/PyAV/blob/v15.1.0/scripts/ffmpeg-7.1.json) · [FFmpeg 和编码库源码清单](https://github.com/PyAV-Org/pyav-ffmpeg/blob/7.1.1-6/scripts/build-ffmpeg.py)
- Windows 来源。 [PyPI 发布记录](https://pypi.org/project/av/19.0.2/#files) · [PyAV 标签源码](https://github.com/PyAV-Org/PyAV/tree/v19.0.2) · [vendor 清单](https://github.com/PyAV-Org/PyAV/blob/v19.0.2/scripts/ffmpeg-latest.json) · [FFmpeg 和编码库源码清单](https://github.com/PyAV-Org/pyav-ffmpeg/blob/9.0.2-1/scripts/pkg.py) · [Windows vendor 构建记录](https://github.com/PyAV-Org/pyav-ffmpeg/actions/runs/35461333227)

两个测试安装包中的 FFmpeg 均链接 `libx264` 和 `libx265`。上游补丁修改了 FFmpeg 配置阶段对这两个库的许可证检查，发布记录说明构建可按 GPL 路径分发。WindowLink 按 GPL 路径准备公开发布材料。 [上游发布记录](https://github.com/PyAV-Org/pyav-ffmpeg/releases/tag/7.1.1-6) · [macOS 构建补丁](https://github.com/PyAV-Org/pyav-ffmpeg/blob/7.1.1-6/patches/ffmpeg.patch) · [Windows 构建补丁](https://github.com/PyAV-Org/pyav-ffmpeg/blob/9.0.2-1/patches/ffmpeg.patch) · [FFmpeg 许可证](https://ffmpeg.org/doxygen/trunk/md_LICENSE.html)

## 桌面运行时

| 组件 | macOS ARM64 | Windows x64 | 源码来源 |
| --- | --- | --- | --- |
| Python | CPython 3.13.18 | CPython 3.14.7 | [macOS 独立构建](https://github.com/astral-sh/python-build-standalone/releases/tag/20261201) · [Windows CPython 版本源码](https://github.com/python/cpython/tree/v3.14.7) |
| PySide6 Essentials、Shiboken6 和 Qt | 6.10.3 | 6.12.1 | [Qt for Python](https://code.qt.io/cgit/pyside/pyside-setup.git/) · [Qt 版本源码](https://download.qt.io/archive/qt/) |
| Pillow | 11.3.0 | 13.0.0 | [Pillow](https://github.com/python-pillow/Pillow) |
| cryptography | 50.0.2 | 50.0.2 | [cryptography](https://github.com/pyca/cryptography) |
| zstandard | 0.25.0 | 0.25.0 | [python-zstandard](https://github.com/indygreg/python-zstandard) |
| 系统接口绑定 | PyObjC 11.1 | pywin32 312 | [PyObjC](https://github.com/ronaldoussoren/pyobjc) · [pywin32](https://github.com/mhammond/pywin32) |
| 安装器 | macOS 磁盘映像 | NSIS 3.11 | [NSIS 源码与许可证](https://nsis.sourceforge.io/Download) |

Qt 分发还需核对 wheel 内的实际 Qt 模块、插件及第三方许可声明，并对应到构建使用的 Qt 源码和补丁。上表的项目链接用于追溯版本。 [Qt 许可说明](https://www.qt.io/development/open-source-lgpl-obligations)

## 安装包发布状态

源代码归档包含 WindowLink 源码、构建脚本、测试和许可证声明。0.1.1 的 EXE 和 DMG 是本地测试构建。公开分发安装包时，发布页还须提供或依条款提供实际携带库的对应源码、补丁、构建材料和许可声明。 [GPLv3 第 6 节](https://www.gnu.org/licenses/gpl-3.0.html#section6) · [FFmpeg 对应源码说明](https://ffmpeg.org/legal.html)

仍需归档和验证的材料：

- Windows vendor 的 `deps` 构建归档仍在 GitHub Actions 列出，匿名下载 API 要求认证。另外需核对安装包内 `libgcc_s_seh-1`、`libstdc++-6`、`libwinpthread-1` 三个运行库的对应 MSYS2 包版本和许可声明。 [构建归档](https://github.com/PyAV-Org/pyav-ffmpeg/actions/runs/35461333227#artifacts) · [运行库复制逻辑](https://github.com/PyAV-Org/pyav-ffmpeg/blob/9.0.2-1/scripts/build-ffmpeg.py)
- macOS 历史构建的源码 URL 和散列可从标签脚本查到，需逐项下载和验证。两个平台的 Qt wheel 都还需把实际模块与对应源码、补丁和许可声明核齐。 [macOS 源码清单](https://github.com/PyAV-Org/pyav-ffmpeg/blob/7.1.1-6/scripts/build-ffmpeg.py) · [Qt 许可要求](https://www.qt.io/development/open-source-lgpl-obligations)
