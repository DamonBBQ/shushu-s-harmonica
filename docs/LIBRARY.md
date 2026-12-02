# 曲库管理

当前内置 77 个 MIDI 和 2 个 TXT 曲谱（《富士山下》《我好想你》）。

## 新增、删除与筛选

在主窗口左侧点击「新增歌曲…」选择文件，也可以把 `.txt`、`.mid`、`.midi`、`.mdi` 或 `.rmi` 文件拖入窗口，或手动放入程序旁的 `scores/` 目录后点击「刷新」。程序导入时会复制文件，遇到已有同名文件会在日志中提示并保留原文件。MIDI 类后缀只用于选择解析器，实际内容仍会检查 `MThd` 或 RIFF/RMID 文件头，避免把其他格式误当成 MIDI。

曲库列表用 `[Git]` 和 `[本地]` 标出来源，并显示两类曲目数量。可在搜索框按歌曲名、歌手或文件名查找，也可筛选「Git 内置」或「本地曲目」；迷你浮窗同步显示当前筛选结果与来源标记。新增歌曲后会自动回到「全部来源」，方便立即选中刚导入的文件。

曲库按文件名中的歌手信息自动分组，同一歌手达到 3 首时集中显示。主窗口和迷你浮窗都可点击歌手名称展开或收起。搜索、按来源筛选及查看收藏时，命中的曲目会自动展开，并显示命中数和总数，例如「1/12 首」。

点击歌曲右侧的爱心收藏或取消收藏。已收藏曲目可在「我喜欢的歌曲」选项卡查看，收藏会保存在本机。

选中曲目后可点击「删除」、按 `Delete` 或使用右键菜单删除。程序会先确认，并明确提示文件来源和影响：本地曲目删除后不会从网络恢复；Git 内置曲目删除后，下次「检查更新」可能会重新下载。删除会同步刷新主窗口与迷你浮窗，并清理该文件的解析缓存。演奏、更新、导出或切歌过程中，曲库管理按钮会暂时锁定。

自制简谱和 MIDI 的文件要求见 [曲谱与演奏规则](SCORE_FORMAT.md)。准备好曲谱后，按 [演奏与操作](PLAYBACK.md) 试奏。

MIDI 复制到曲库后会在后台自动预处理：拆分候选声部、选择旋律、按绝对时间合并轨道事件并处理跨轨 CC64 延音踏板与 CC120/121/123 通道模式控制消息，并修复可延长的短音。近同拍和弦会结合力度、音区和前后旋律连续性选择主音，其余候选保留用于手动切轨与缓存校验。文件大小限制为 64 MiB，RIFF/RMID 中的 MIDI 数据会先提取再解析；支持 PPQ 和 SMPTE（24/25/29.97/30 fps）时间基准，SMPTE 使用固定帧时钟，BPM 仅作元数据。结果缓存到系统 AppData 目录，算法版本升级后旧缓存自动失效。程序不会修改原始 MIDI，也不会在 `scores/` 中生成衍生 MIDI 或缓存文件。曲谱信息下方显示所选声部和置信度；点击「MIDI 声部…」可手动指定轨道/通道、恢复自动识别或使用旧版合并模式。手动选择按文件 SHA-256 保存，文件内容变化后自动失效。点击「MIDI 适配/导出…」可查看时间基准、BPM、拍号、调号、起音与复调分析，选择自动或固定整体八度，并将当前旋律导出为保留原时间基准的单轨单音 MIDI；超范围音符的起点仍参与前音截断，避免导出时吞掉应保留的休止。导出文件必须放在 `scores/` 之外，原始 MIDI 不会被修改。

## 检查更新

1. 点击曲库上方的「检查更新」。Windows 打包版优先读取 GitHub 最新 Release，发现更高版本时通过官方 Release Asset API 下载完整程序包，避免 `github.com` 文件下载域名超时。
2. 完整更新包按文件大小和 SHA-256 校验，并检查 EXE、运行依赖、版本标记、ZIP 路径及内置曲库清单所列文件。下载中断时会自动重试，失败后清理半包。确认安装后，程序退出，由 Windows PowerShell 助手备份旧目录、替换为新目录并重启。
3. 完整更新保留清单外的本地曲谱和既有备份；本地同名文件会从新 Git 清单移除，以后仍按本地曲目保护。Git 清单内的内置曲谱使用新包版本。播放速度、移调、浮窗位置等 QSettings 设置不受影响。
4. 如果程序检查失败，日志会记录原因，播放器随后继续检查曲库。没有可用的新程序包时，也会读取 GitHub `main` 分支的 `scores/`，显示新增、变更或远端已移除的 Git 曲目。确认后下载并核对 Git blob 校验值，再逐首试解析。被替换或删除的原文件备份到 `scores/.update-backups/`。清单请求和逐文件下载遇到连接重置、超时、不完整响应或可重试 HTTP 状态时最多尝试 3 次，并依次等待 1、2 秒。

`scores/.git-scores.json` 记录 Git 内置曲目。清单内的同名曲谱会随更新覆盖，远端已移除的 Git 曲目会从清单和曲库中删除。清单外的同名本地谱会被跳过或保留，日志中会列出这些曲目。新增的 Git 曲谱安装后会自动登记。编辑内置曲目时，可另存为不同文件名以保留自己的版本。

源码运行模式只更新曲谱，不会覆盖源码目录。旧版 v1.0 需先手动安装一次 v1.1.0 或更高版本，才能使用完整程序自动更新。 [Windows 打包步骤](DEVELOPMENT.md#打包为-exe) · [更新器的校验和回滚](DESIGN.md#64-联网曲库更新)

## 调研过的社区项目

- [口琴工坊](https://github.com/2776525655/delta-force-harmonica-tool)：Python/Tkinter，分析了 MIDI 轨道、RMI、SMPTE 与速度映射；采用自定义限制许可，未复制其代码。
- [DeltaHarmonicaPlayer](https://github.com/hcst06/DeltaHarmonicaPlayer)：C#/WinForms、MIT，参考其轨道与通道联合评分、短和弦窗口和发布包 SHA-256 校验思路。
- [HarmonicaScript](https://github.com/LianZiZhou/HarmonicaScript)：C#/Avalonia、MIT，参考其近同拍和弦处理、按响度或音高选音、短音过滤和移调联动思路。
- [MeowField MIDI Library](https://github.com/Tsundeer/MeowField_MidiLibrary) 与 [三角洲社区曲谱](https://github.com/JikoSchnee/delta-harmonica-macro)：作为 MIDI/曲谱数据源参考入口；使用前仍需逐项核对许可、旋律与节奏。

这些项目均不是游戏官方实现。优化只改善文件解析与演奏计划，不改变游戏的反作弊规则或使用风险。

## MIDI 时间基准标准与参考实现

- [MIDI Association Standard MIDI Files（RP-001）](https://midi.org/standard-midi-files/)：核对 MThd 的 16 位 division、SMPTE 符号帧率编码与每帧 tick 数；[Oracle Java Sound 时序说明](https://docs.oracle.com/javase/8/docs/technotes/guides/sound/programmer_guide/chapter11.html)用于交叉验证绝对帧时钟不受 tempo 影响。
- [mido `d261ee4`](https://github.com/mido/mido/blob/d261ee41db32717fb73dfaa14162159fb6529ef5/mido/midifiles/midifiles.py#L102-L113)，[MIT 许可证](https://github.com/mido/mido/blob/d261ee41db32717fb73dfaa14162159fb6529ef5/LICENSE)：核对 SMF 文件头与 mido 对负 division 的保留能力。其 `tick2second` 面向 PPQN/tempo，因此本项目的 SMPTE 时钟自行实现，未复制代码。
- [pretty_midi `0df351f`](https://github.com/craffel/pretty-midi/blob/0df351ff2949ef80e788343e952fe15e473f0cde/pretty_midi/pretty_midi.py#L91-L185)，[MIT 许可证](https://github.com/craffel/pretty-midi/blob/0df351ff2949ef80e788343e952fe15e473f0cde/LICENSE.txt)：核对 resolution 与 tick scale 的 PPQN 假设，确认不能直接用于 SMPTE 时长换算；仅借鉴标准语义，未复制代码。
- [mido `7313549` 的 `merge_tracks`](https://github.com/mido/mido/blob/7313549206d95ab8e14d24f91b502fac0264a8e2/mido/midifiles/tracks.py)，[MIT 许可证](https://github.com/mido/mido/blob/7313549206d95ab8e14d24f91b502fac0264a8e2/LICENSE)：按绝对 tick 稳定合并消息，作为导出边界回归的排序参照；未复制代码。
- [pretty_midi `0df351f` 的 `PrettyMIDI.write`](https://github.com/craffel/pretty-midi/blob/0df351ff2949ef80e788343e952fe15e473f0cde/pretty_midi/pretty_midi.py#L1398-L1538)，[MIT 许可证](https://github.com/craffel/pretty-midi/blob/0df351ff2949ef80e788343e952fe15e473f0cde/LICENSE.txt)：按每个音符自身终点生成 note-off，并明确同 tick 消息优先级；用于设计丢弃音起点与休止保留测试，未复制代码。
- [MIDI Association Control Change 表](https://midi.org/midi-1-0-control-change-messages/)核对 CC120 All Sound Off、CC121 Reset All Controllers、CC123 All Notes Off 的名称与固定数据值 0；[MIDI 1.0 Detailed Specification 4.2.1 镜像](http://www.hamptonsailer.com/Synth/MIDI_1-0_Detailed_Specification_96-1-4.pdf)第 24–25 页与附录 A-5 用于核对活动音、延音和踏板状态的不同生命周期。
- [mido 1.3.3 `ports.py`](https://github.com/mido/mido/blob/7313549206d95ab8e14d24f91b502fac0264a8e2/mido/ports.py#L40-L59)，[MIT 许可证](https://github.com/mido/mido/blob/7313549206d95ab8e14d24f91b502fac0264a8e2/LICENSE)：其 reset 发送 CC123、panic 发送 CC120，作为控制编号与通道范围的交叉参考；不跟踪文件中的音符，未复制代码。
- [pretty_midi 0.2.11](https://github.com/craffel/pretty-midi/blob/646f7d3b938ba8216f9dd5c4d3f23d017fa0d22e/pretty_midi/pretty_midi.py#L280-L440)，[MIT 许可证](https://github.com/craffel/pretty-midi/blob/646f7d3b938ba8216f9dd5c4d3f23d017fa0d22e/LICENSE.txt)：核对 velocity 为 0 的 note_on 语义及 CC120/121/123 的保留方式，仅借鉴标准语义，未复制代码。
- [FluidSynth v2.4.7 通道模式处理](https://github.com/FluidSynth/fluidsynth/blob/45f2a79f4265dcc4f98cfbafdb10727fb1c0d411/src/synth/fluid_synth.c#L1791-L1838)与 [CC121 回归测试](https://github.com/FluidSynth/fluidsynth/blob/45f2a79f4265dcc4f98cfbafdb10727fb1c0d411/test/test_synth_reset_cc.c)确认 CC121 必须释放被踏板保持的音；[问题 #1049](https://github.com/FluidSynth/fluidsynth/issues/1049)记录了只清踏板造成的反例。该项目为 LGPL-2.1+，本项目未复制或修改其代码。
- RIFF/RMID 的奇数 chunk 补零与 `data` 子块提取参考 [RIFF 规范镜像](https://www.aelius.com/njh/wavemetatools/doc/riffmci.pdf)和 [Drumstick RMID 文档](https://drumstick.sourceforge.io/docs/group__RMID.html)；仓库测试使用按规范生成的明确样本，不执行第三方远端代码。

## 当前曲谱版本

- 12 月 1 日新增 17 首单音轨 MIDI，提供同曲异版。可在播放器中检查曲库更新，也可在 GitHub 查看这批文件。 [单音轨目录](../单音轨/)
- 《单音轨花海》将 16 个越界的 MIDI 音量控制值修正为 127，保留原始音符和时值。
- 《新宝岛》先前修复了 16 个越界的控制器数据字节，并移除了 20 字节尾部冗余。
- TXT 仅保留《富士山下》和《我好想你》，其余旧 TXT 已从 Git 曲库移除。
