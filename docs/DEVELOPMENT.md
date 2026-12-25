# 开发与打包

源码环境的安装命令见 [README](../README.md#安装方法)。数据模型、线程通信、输入保护和时序推导见 [设计文档](DESIGN.md)。

## 项目结构

```text
.
├── main.py                  # 程序入口
├── core/
│   ├── score.py             # MIDI / TXT 解析与单音化
│   ├── midi_preprocess.py   # MIDI 声部识别、元数据与缓存
│   ├── midi_adapt.py        # 整体八度适配与单音 MIDI 导出
│   ├── mapping.py           # 音高映射、移调与整体八度适配
│   ├── engine.py            # 演奏线程、时序和状态机
│   ├── input_backend.py     # Win32 输入、前台进程检测和测试后端
│   ├── hotkeys.py           # 全局热键
│   ├── update_service.py    # 分别汇总程序和曲库检测结果
│   ├── update_http.py       # HTTPS 来源检查、限额、取消和退避重试
│   ├── updater.py           # 联网曲库更新、校验和备份
│   ├── app_updater.py       # Release 检查、整包下载与安全暂存
│   └── version.py           # 应用统一版本号
├── ui/                      # 主窗口、置顶迷你浮窗和主题
├── scores/                  # 内置曲谱和 Git 归属清单
├── tools/                   # 曲谱生成工具
├── data/                    # 供生成工具使用的键位数据和速度资料
├── docs/                    # 文档和界面截图
├── tests/                   # 单元测试与测试曲谱
├── requirements.txt
└── build_exe.bat            # Windows 打包脚本
```

## Windows 32 位（x86）

在当前主分支安装 Python 3.10 的 Windows 32 位版本与 Python 启动器，再双击 `build_x86.bat`。脚本使用独立的 `.venv-x86`、PySide2 和 Qt 5.15，输出到 `dist-x86`。64 位仍使用 `build_exe.bat`。两个目录请勿混用。自动更新只接受和当前进程架构相同的包。

发布时先确认同版本的常规 Release 已存在，再推送 `x86-v版本号` 标签。32 位流程验证 PE32 架构、校验值、音频和启动后，向已有 Release 追加 x86 ZIP 与 SHA-256。不会替换原有包。

## 打包为 exe

双击 BAT 生成基础包，含本地试听和快速转谱。在命令提示符运行 `build_exe.bat --ai` 会额外打包离线音高模型。正式发布流程使用 `build_exe.bat --no-pause --ai`。模型与许可说明随程序存放在 `_internal/core/model`。发布前会用打包后的 EXE 执行 `--audio-self-test`，验证两种转谱方式和合成采样，随后检查窗口启动。详见[音频使用说明](AUDIO.md)。

在 Windows 上安装 64 位 Python，建议使用 3.12 和 Python 启动器。完整解压源码后，在解压目录双击 `build_exe.bat`。脚本优先使用 `.venv`，再尝试 `py` 启动器和 PATH 中的 Python。它会安装依赖、运行回归测试、用 PyInstaller 生成 EXE，然后按 `.git-scores.json` 整理内置曲库。

打包过程写入源码目录中的 `build_exe.log`。失败后窗口会停在错误信息处，并显示失败阶段及日志路径。通过命令行自动打包时，可用 `build_exe.bat --no-pause` 跳过等待。

脚本先在 `build/packaged/` 内生成新程序，验证构建内容并生成 ZIP 后，再合并上次打包目录中的本地曲谱。若目标目录已存在，先将其改名为 `dist/HarmonicaPlayer-backup-时间戳`。核对新程序和个人文件后，可自行清理旧备份。发布包只包含 EXE、运行库、版本标记和清单内曲谱。

输出文件位于 `dist\HarmonicaPlayer\HarmonicaPlayer.exe`。分发时保留整个 `HarmonicaPlayer` 目录，曲谱和 `.git-scores.json` 都放在 EXE 旁的 `scores/` 中。实奏时以管理员身份运行 EXE。

脚本从 `core/version.py` 读取版本，生成 `app-version.txt`，并输出应用内更新器要求的发布文件：

```text
dist\HarmonicaPlayer-<版本>-windows-x64.zip
dist\HarmonicaPlayer-<版本>-windows-x64.zip.sha256
```

运行 `python tools/publish_release.py --dry-run` 可在本地检查包名、版本标记和 SHA-256。正式发布时，脚本先上传 ZIP 和 `.sha256` 到对应版本的草稿，两份文件就绪后再发布。已发布的同名资产如需替换，请使用新版本号。应用内可选择下载完整包，也可以只同步曲库。 [曲库更新说明](LIBRARY.md#检查更新)

## 图片键位谱生成工具（历史资料）

`tools/build_from_image_tabs.py` 与 [图片曲谱键位版](图片曲谱_键位版.md) 仅保留作早期转录资料参考。当前 Git 曲库不再包含该工具生成的 TXT；如需复现，请在仓库外副本运行，避免重新写入 `scores/` 或覆盖现有曲库。

## 刷新界面截图

在仓库根目录运行 `python tools/capture_ui.py`，使用临时配置、Qt 离屏窗口和「仅测试」模式生成 `docs/images/` 中的主窗口、浮窗、试听、转谱和 MIDI 截图。脚本不注册热键，不发送按键。默认使用内置的《七里香》和《千本樱》，如曲库已更名，请同步更新脚本的选曲条件。

加上 `--check-updates` 会联网读取 GitHub 正式版本和曲库清单，成功后另存更新中心截图。加上 `--output 目录` 可以先预览到其他目录。提交前在浅色、深色、紧凑布局和浮窗收展状态下复查原图，运行测试检查文档图片路径与 PNG 文件。

## Windows 自动验证

[Windows x64 工作流](../.github/workflows/windows.yml)在主分支的程序、测试、曲库或打包配置变化时运行，也可以从 Actions 手动启动。Windows Server 2022 使用 Python 3.12 x64 执行 `build_exe.bat --no-pause`，校验 ZIP 和 SHA-256，并检查离屏 EXE 是否能保持运行 5 秒。成功的任务保留 7 天构建产物。主分支推送和手动构建只有读取权限。

### 发布 Windows 正式版

1. 修改 `core/version.py`，补充 `docs/releases/v<版本>.md` 和修订日志，推送主分支。
2. 检查 Windows 测试与打包结果。准备正式发布时，在已通过的提交上创建并推送对应的 `v主版本.次版本.修订号` 标签。
3. 标签触发 Windows 验证。只有标签推送且构建成功后，独立发布任务才会获得仓库写入权限。它读取同次构建产物，校验标签、说明、包内版本与 SHA-256，上传 ZIP 和校验文件后发布草稿。失败时先检查 Actions 日志，已发布的同名文件不会被替换。

## 测试与验证范围

安装依赖后，运行离线回归测试。

```bash
python -m unittest discover -s tests -v
```

测试覆盖曲谱解析、倍速可演奏性、MIDI 整体八度适配、单音 MIDI 导出、PPQ/SMPTE 时间基准（含 29.97 fps）、RIFF/RMID、缓存往返、CC64 延音与 CC120/121/123 通道模式生命周期、跨轨通道作用域、失焦暂停、急停、曲末休止、循环间隔、热键注册、浮窗选曲、透明度同步、每首歌偏好、Git/本地来源标记与筛选、新增/删除确认和缓存清理、在线曲库更新，以及 Release 版本检查、整包校验、安全解压、本地曲谱保留和更新界面流程。

扫描码识别、热键响应、无边框窗口中的浮窗焦点及不同进程名的匹配仍待 Windows 游戏实机验证。 [测试策略与记录](DESIGN.md#14-测试策略与记录)
