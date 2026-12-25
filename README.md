# shushu-s-harmonica

三角洲行动 PC 口琴自动演奏器 · `v2.1.0`

## 主窗口

![浅色主窗口，显示曲库、当前曲目、音符密度和演奏设置](docs/images/main-light.png)

默认跟随系统，也可以在右上角切换外观。查看[浅色原图](docs/images/main-light.png) · [深色原图](docs/images/main-dark.png) · [小屏布局](docs/images/compact.png)。

## 置顶迷你浮窗

<img src="docs/images/mini-light.png" alt="浅色迷你浮窗，选曲和透明度可直接操作" width="364"> <img src="docs/images/mini-playing.png" alt="深色迷你浮窗，播放中显示进度、暂停和急停" width="364">

按 `F11` 收起或展开主窗口。点击「选曲」打开[曲目列表](docs/images/picker-dark.png)，拖动底部滑块调整透明度。图片未加载时可[打开截图目录](docs/images/)。

## 安装方法

### Windows 打包版

[下载 v2.1.0 Windows 32 位（x86）](https://github.com/DamonBBQ/shushu-s-harmonica/releases/download/v2.1.0/HarmonicaPlayer-2.1.0-windows-x86.zip) · [下载 v2.1.0 Windows x64 完整包](https://github.com/DamonBBQ/shushu-s-harmonica/releases/download/v2.1.0/HarmonicaPlayer-2.1.0-windows-x64.zip) · [版本说明与 SHA-256](https://github.com/DamonBBQ/shushu-s-harmonica/releases/tag/v2.1.0)。无需安装 Python。

请按 Windows 系统类型选包，两种版本分目录安装。将程序解压到独立文件夹，使 `HarmonicaPlayer.exe` 和 `scores/` 位于同一目录。右键 EXE，选择「以管理员身份运行」。 [Windows 打包步骤](docs/DEVELOPMENT.md#打包为-exe)

### Windows 源码运行

安装 Python 3.12，在仓库页面点「Code → Download ZIP」下载并解压源码。在「开始」菜单搜索 PowerShell，选择「以管理员身份运行」。将下方第一行换成包含 `main.py` 的实际目录。 [下载 Python](https://www.python.org/downloads/windows/)

```powershell
Set-Location -LiteralPath 'C:\实际解压路径\shushu-s-harmonica-main'
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
.\.venv\Scripts\python.exe .\main.py
```

以后启动时，在管理员 PowerShell 中进入项目目录并执行最后一条命令。

### macOS / Linux（仅测试）

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py
```

## 注意事项

- 从 v1.5.9 或更早版本升级，建议先将个人导出文件移出旧安装目录。旧更新器可能整体替换该目录。
- Windows 游戏内实奏前，确认启动日志显示「运行权限：管理员」，并验证急停热键 `Shift+F8`。
- 初次使用请先开启「仅测试」确认曲谱进度，再打开游戏里的口琴界面开始实奏。
- 点击「检查更新」进入[更新中心](docs/LIBRARY.md#检查更新)，可单独同步曲库或安装 Windows 新版。启动检查默认关闭。
- 游戏使用 ACE 反作弊，模拟输入可能触发账号处罚。请评估风险，本项目用于个人学习与音乐练习。

## 详细文档

- [试听、演奏优化与音频转谱](docs/AUDIO.md) · A/B 对照、风格、丢音诊断和离线 AI。
- [演奏与操作](docs/PLAYBACK.md) · 播放、热键、置顶浮窗与排查。
- [曲库管理](docs/LIBRARY.md) · 新增、删除、Git/本地来源筛选、在线更新和曲谱版本。
- [曲谱与演奏规则](docs/SCORE_FORMAT.md) · TXT、MIDI、键位、移调和时序。
- [开发与打包](docs/DEVELOPMENT.md) · 项目结构、Windows 打包和测试。
- [界面审查](docs/UI.md) · 双模式截图、字号、间距与对比度实测。
- [设计文档](docs/DESIGN.md) · 程序架构、输入保护和调度实现。
- [修订日志](docs/CHANGELOG.md) · 历次更新。
