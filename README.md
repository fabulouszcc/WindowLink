# WindowLink

Mac 和 Windows 局域网窗口远控试用版。两台电脑运行同一个程序，可以同时共享本机窗口和操作对方的窗口。

## 安装

**安装联网预览版**　从 [GitHub Releases](https://github.com/fabulouszcc/WindowLink/releases) 下载对应系统的安装包。Windows x64 运行 EXE，在安装期间保持联网。macOS 13 或更高版本的 Apple 芯片 Mac 打开 DMG，将 WindowLink 拖入「应用程序」，首次启动时选择「下载安装」。两端均自动获取并校验运行环境，完成后可离线进行局域网远控。Windows 需要系统自带的 curl.exe（Windows 10 1803 起提供）。预览版尚无 Windows 发布者签名或 Apple 公证。

### 从源码运行

推荐 Python 3.11 或更高版本。macOS 也可使用系统 Python 3.9。使用 macOS 13+ 或 Windows 10/11 的图形桌面。

macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m windowlink
```

Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m windowlink
```

在项目目录运行以下命令可创建桌面入口。双击桌面的 WindowLink 图标即可启动。macOS 安装器还会把程序与运行环境复制到本用户的应用支持目录，更新源码后再运行一次安装命令即可。Windows 快捷方式指向当前安装目录，移动后需重新创建。

macOS 用 `.venv/bin/python -m windowlink.install_desktop`。安装器通过 Xcode Command Line Tools 构建本机启动器，再将应用签名，让系统能按 WindowLink 的身份管理权限。Windows PowerShell 用 `.\.venv\Scripts\python.exe -m windowlink.install_desktop`。Windows 安装器使用系统的 .NET Framework 编译器构建带图标的 WindowLink.exe，并创建桌面和开始菜单入口。

启动后，主面板从 Mac 菜单栏或 Windows 通知区域的 WindowLink 图标打开。关闭主面板会收起窗口，已打开的远端窗口与本机共享仍继续运行。托盘菜单可打开「设置」、切换远端窗口或退出 WindowLink。

「设置 → 开机自启动」默认关闭。开启后，WindowLink 在当前用户登录系统时从托盘启动。

## 双向试跑

1. 在同一局域网的两台电脑上启动 WindowLink。在「对方设备」输入对方地址并连接。
2. 首次连接时，被控端显示一个随机 4 位配对码。把它输入发起连接的设备即可配对，配对码有效期 2 分钟，最多试错 3 次。
3. 配对后的设备可以查看并操作本机窗口。主控端会显示窗口列表，双击即可打开，以后使用同一地址连接时无需重新配对。两端重启后也会保留配对。
4. 如需撤销，在被控端点击「设置 → 撤销所有入站配对」。旧连接会立即失去访问权限，再连时需要重新配对。
5. 「串流诊断」显示实际编解码路径、最新一秒的画面帧率和传输码率。两端支持分段计时时，悬停在「单帧处理」即可查看等待同一窗口、采集和视频编码的耗时。拖动查看窗口边缘或角时，窗口按远端画面比例缩放，重开后恢复上次大小。历史保存在主控端，并按设备、应用和窗口标题区分。新标题使用该应用最近一次尺寸。关闭本机查看窗口时，远端原窗口保持打开。

「共享剪贴板」默认关闭。从旧版本升级后也需要按连接授权。发起方在「设置 → 共享与权限」选择「本机连接」下的对方地址并勾选开关，接收方为相应的「对方连接」勾选开关。此连接随后可双向同步新复制的纯文本和位图，图片以 PNG 传输并保留透明度。勾选前已有的剪贴板内容不会补发。文本上限为 1 MiB，图片上限为 24 MiB 和约 1680 万像素。

接收连接需要允许专用网络入站 TCP 47680。Mac 桌面版首次启动会打开「Mac 共享权限」。点击「打开系统设置」调用所选权限的 macOS 授权流程，再在对应页面开启 WindowLink 的开关。录屏用于共享画面，辅助功能用于远端键鼠。WindowLink 检测到当前进程获得权限后，对应行会显示「已添加」。录屏授权后如有系统提示，请退出并重新打开。随时可从「设置 → 检查系统权限」查看或继续设置。首次连接固定对端的 TLS 证书，设备凭据在本机用户目录持久保存。请仅与可信局域网设备配对。

## 界面与串流

参考 [Sunshine 基地版](https://github.com/AlkaidLab/foundation-sunshine) 的控制面板和诊断入口，桌面控制台用顶部搜索、左侧导航和概览卡片组织。概览显示本机共享、已配对设备和当前串流，详情在「对方设备」「本机共享」「串流诊断」中。窗口列表和独立窗口图标叠加 Windows 或苹果来源标识。读取不到原应用图标时显示来源图标。

macOS 14 及以上使用 ScreenCaptureKit 持续采集最新帧，macOS 13 使用系统截图兼容路径，Windows 使用 PrintWindow。「自动选编码」优先协商两端支持的硬编与硬解。Mac 用 VideoToolbox 编码 H.264 4:2:0，常态下直接使用 ScreenCaptureKit 采集的 NV12 像素。有被控端输入法候选框时继续合成后编码。兼容 NVIDIA 显卡的 Windows 优先用 NVENC 编码 H.264 4:2:0，也可与支持对应硬解的主控端协商 HEVC 4:2:0。

关闭「自动选编码」可使用软件 H.264 RGB 4:4:4，保留彩色小字的色度分辨率。硬件编解码不可用时也会回退到该模式。连接旧版本时继续支持逐帧请求和 JPEG 的 Zstandard 差分。重连、编码模式或尺寸变化时，串流从关键帧开始。

画面通过已认证的 HTTPS 连接持续推送。主机以 60 FPS 为活动画面的调度目标，接收线程解码，界面取最新的已解码帧。画面静止一秒后，主机降低采集频率，只发保活消息。画面和输入各用自己的连接。

安装版在 Windows 任务栏和 MyDockFinder 中按远端应用显示图标，并叠加来源系统标记。当前 macOS Dock 使用 WindowLink 的应用身份，可从其 Dock 菜单切换已打开的远端窗口。按远端应用建立独立 Dock 身份、启动远端已安装应用、菜单和对话框同步、远端尺寸重排、设备发现都还需要实现。窗口最小化、录屏权限不足、GPU 加速或受保护内容可能影响捕获。

### 后台操作

在「设置」勾选「后台控制」后，输入使用主控端输入法，点击和文本发往目标窗口。Mac 通过辅助功能调用按钮动作、编辑文本和滚动，Windows 向窗口及其子控件发送鼠标和键盘消息。后台支持取决于应用公开的辅助功能或处理窗口消息的方式。自绘画布、游戏、最小化窗口和其他虚拟桌面需要分别验证。

### 输入法

查看器默认使用被控端输入法。打开远端编辑窗口后，用远端当前的输入源打字。输入法的候选框会叠在当前远程画面内，可以用数字键、方向键和空格选词。macOS 自带拼音已通过双机选词验证。Windows 候选窗能否叠加取决于安装的输入法和系统是否允许捕获候选窗。查看窗口内按 Ctrl+Alt+Space 可请求激活远端窗口并切换输入源。Mac 上此快捷键按 ⌘⌥Space。输入源切换依赖被控系统的快捷键设置。

使用被控端输入法时，点击远程画面会将目标切到前台，再把点击送到你选中的位置。

## 构建与验证

- 运行 `python -m unittest discover -s tests -v` 验证配对、撤销、剪贴板授权和串流协议。GitHub Actions 在 macOS 和 Windows 上运行同一组测试。
- Windows 使用安装了依赖的 x64 虚拟环境运行 `python tools/release/build_windows.py <makensis.exe> <输出.exe>`。
- macOS 使用装有依赖的独立 ARM64 Python 运行 `python tools/release/build_macos.py <独立 Python 目录> <输出.dmg>`。安装依赖时用 `-c tools/release/macos-constraints.txt` 保留 macOS 13 的依赖版本。
- 联网版使用 `python tools/release/build_macos.py --online <输出.dmg>` 或 `python tools/release/build_windows.py --online <NSIS 3.11 的 makensis.exe> <输出.exe>`。固定下载清单位于 `tools/release/online`。

打包脚本会检查待发布文件中的本机路径和常见凭据标记。第三方依赖版本、构建来源和安装包发布状态见 [第三方组件与发布记录](THIRD_PARTY_NOTICES.md)。

## 许可证

WindowLink 的原创源码和构建脚本按 GNU 通用公共许可证第 3 版或任何后续版本（`GPL-3.0-or-later`）授权，完整条款见 [LICENSE](LICENSE)。第三方组件继续适用各自的许可证。
