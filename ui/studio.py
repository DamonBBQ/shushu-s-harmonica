from __future__ import annotations

from PySide6.QtCore import Qt, QSignalBlocker, QRunnable, QObject, QThreadPool, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox, QVBoxLayout,
)

from core.mapping import Arrangement, RANGES, STYLES, plan_performance
from core.midi_preprocess import preview_midi
from ui.audition import Audition
from ui.widgets import ComboBox, CheckBox, Timeline, clock_text


class _MidiReader(QObject):
    loaded = Signal(object, str)


class _ReadParts(QRunnable):
    def __init__(self, path, digest):
        super().__init__()
        self.path, self.digest = path, digest
        self.signals = _MidiReader()

    def run(self):
        try:
            parts = preview_midi(self.path, self.digest)
        except Exception as exc:
            self.signals.loaded.emit(None, str(exc))
        else:
            self.signals.loaded.emit(parts, '')


class Studio(QDialog):
    """Edit a draft. Nothing in the main player changes before Apply."""

    def __init__(self, parent, path, score, arrangement, speed, transpose, auto_fit):
        super().__init__(parent)
        self.setWindowTitle('试听与优化 · ' + score.name)
        self.resize(670, 490)
        self.path, self.score = path, score
        self.transpose, self.auto_fit = transpose, auto_fit
        self.raw = None
        self.reading = False
        self.waiting = False
        self.audio = Audition(self)
        self.audio.position.connect(self._position)
        self.audio.stopped.connect(self._stopped)
        self.finished.connect(self._finish)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        def row(*controls):
            line = QHBoxLayout()
            for control in controls:
                if control is None:
                    line.addStretch()
                elif isinstance(control, str):
                    line.addWidget(QLabel(control))
                else:
                    line.addWidget(control)
            layout.addLayout(line)

        self.stats = QLabel()
        self.stats.setObjectName('section')
        self.changes = QLabel()
        self.changes.setObjectName('hint')
        self.changes.setWordWrap(True)
        layout.addWidget(self.stats)
        layout.addWidget(self.changes)
        self.chart = Timeline()
        self.chart.colors = parent._colors
        layout.addWidget(self.chart, 1)
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setAccessibleName('试听位置')
        self.seek.setRange(0, 100000)
        self.seek.sliderPressed.connect(self._begin_seek)
        self.seek.sliderReleased.connect(self._end_seek)
        self.seek.valueChanged.connect(self._seek_changed)
        self.time = QLabel()
        row(self.seek, self.time)
        self.source = ComboBox()
        self.source.setAccessibleName('试听内容')
        if score.midi_analysis:
            self.source.addItem('原始 MIDI（多声部）', 'raw')
        self.source.addItem('提取的旋律' if score.midi_analysis else '原始简谱', 'melody')
        self.source.addItem('游戏按键计划', 'plan')
        self.source.setCurrentIndex(self.source.count() - 1)
        self.voice = ComboBox()
        self.voice.setAccessibleName('合成音色')
        self.voice.addItems(['口琴', '钢琴'])
        self.listen = QPushButton('试听')
        self.listen.clicked.connect(self._toggle)
        self.compare = QPushButton('A/B 切换')
        self.compare.setToolTip('在提取的旋律与按键计划之间切换，保持试听位置')
        self.compare.clicked.connect(self._compare)
        row(self.listen, self.source, self.voice, self.compare)
        self.message = QLabel()
        self.message.setObjectName('hint')
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        layout.addWidget(self.message)
        self.mode = ComboBox()
        self.style = ComboBox()
        for box, options, value, title in (
                (self.mode, RANGES, arrangement.mode, '音域'),
                (self.style, STYLES, arrangement.style, '风格')):
            box.setAccessibleName(title)
            for key, name in options.items():
                box.addItem(name, key)
            box.setCurrentIndex(box.findData(value))
        self.speed = QSpinBox()
        self.speed.setAccessibleName('试听和演奏速度')
        self.speed.setRange(50, 200)
        self.speed.setSuffix('%')
        self.speed.setValue(speed)
        row('音域', self.mode, '风格', self.style, '速度', self.speed)
        self.repair = CheckBox('修复密集短音')
        self.repair.setChecked(arrangement.repair)
        self.repair.setToolTip('将较弱的短音最多提前 24 毫秒，必要时缩短前一音，保持后续主音起拍')
        self.recommend = QPushButton()
        self.recommend.clicked.connect(lambda: self.speed.setValue(self.suggested))
        self.optimize = QPushButton('智能优化')
        self.optimize.clicked.connect(self._optimize)
        row(self.repair, None, self.recommend, self.optimize)
        self.hint = QLabel()
        self.hint.setObjectName('hint')
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        apply = QPushButton('应用到此曲')
        apply.setObjectName('primary')
        apply.clicked.connect(self.accept)
        row(None, cancel, apply)
        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)
        for box in (self.mode, self.style):
            box.currentIndexChanged.connect(self._update)
        self.repair.toggled.connect(self._update)
        self.speed.valueChanged.connect(self._update)
        self.source.currentIndexChanged.connect(self._switch)
        self.voice.currentIndexChanged.connect(self._switch)
        self.resume = False
        self._update()
        self._stopped('')
        self._position(max(0, self.first_attack() - .35))

    def _finish(self, _):
        self.waiting = False
        self.audio.stop()

    def first_attack(self):
        return self.score.events[0].start / self.factor if self.score.events else 0

    def _optimize(self):
        with QSignalBlocker(self.mode), QSignalBlocker(self.style), QSignalBlocker(self.repair):
            self.mode.setCurrentIndex(self.mode.findData('smart'))
            self.style.setCurrentIndex(self.style.findData('natural'))
            self.repair.setChecked(True)
        self._update()

    def _make_plan(self, percent):
        return plan_performance(self.score.events, self.transpose, self.auto_fit,
                                speed=percent / 100, arrangement=self.arrangement,
                                octave_only=bool(self.score.midi_analysis))

    def _update(self):
        playing = self.audio.sink is not None
        if playing:
            self.audio.stop()
        self.arrangement = Arrangement(self.mode.currentData(), self.style.currentData(),
                                       self.repair.isChecked())
        percent = self.speed.value()
        self.factor = percent / 100
        p = self.plan = self._make_plan(percent)
        self.chart.set_score(p.notes, self.score.length, self.factor, p)
        self.stats.setText(f'可演奏 {len(p.notes)} / {len(self.score.events)} 音')
        self.changes.setText(f'过密 {len(p.dense)}　越界 {len(p.outside)}　短音提前 {p.advanced}'
                             f'　局部换八度 {p.folded}　总移调 {p.applied:+d} 半音')
        self.suggested = percent
        best = len(p.notes)
        if p.dense:
            for lower in (100, 95, 90, 85, 80, 75, 65, 50):
                if lower >= percent:
                    continue
                candidate = self._make_plan(lower)
                if len(candidate.notes) > best:
                    best, self.suggested = len(candidate.notes), lower
                if not candidate.dense:
                    break
        self.recommend.setVisible(self.suggested != percent)
        self.recommend.setText(f'试用 {self.suggested}% · +{best - len(p.notes)} 音')
        note = {'original': 'MIDI 仅自动换八度，TXT 沿用原适配规则。',
                'smart': '优先保留音数，可能改变原调。',
                'full': '越界音单独换八度，可能改变旋律走向。'}[self.arrangement.mode]
        if not self.auto_fit:
            note = '主窗口已关闭自动适配，保留手动移调。' + (
                '越界音单独换八度。' if self.arrangement.mode == 'full' else '')
        self.hint.setText(note + ' 图上红点为过密跳过，三角为音域越界。')
        self._seek_changed()
        if playing:
            self._play()

    def _compare(self):
        key = 'melody' if self.source.currentData() == 'plan' else 'plan'
        self.source.setCurrentIndex(self.source.findData(key))

    def _switch(self):
        if self.audio.sink is not None or self.waiting:
            self._play()

    def _begin_seek(self):
        self.resume = self.audio.sink is not None
        self.audio.stop()

    def _end_seek(self):
        if self.resume:
            self._play()
        self.resume = False

    def _seek_changed(self):
        self._position(self.seek.value() * self.chart.duration / self.seek.maximum())
        if self.audio.sink is not None:
            self._play()

    def _position(self, seconds):
        duration = self.chart.duration
        self.cursor = min(duration, seconds)
        with QSignalBlocker(self.seek):
            self.seek.setValue(round(self.cursor * self.seek.maximum() / duration) if duration else 0)
        self.time.setText(f'{clock_text(self.cursor)} / {clock_text(duration)}')
        self.chart.set_elapsed(self.cursor)

    def _toggle(self):
        if self.audio.sink is None and not self.waiting:
            self._play()
        else:
            self.waiting = False
            self.audio.stop()

    def _loaded(self, parts, error):
        self.reading = False
        self.raw = parts
        if self.waiting:
            self.waiting = False
            if error:
                self._stopped(error)
            else:
                self._play()

    def _play(self):
        self.waiting = False
        self.audio.stop()
        source = self.source.currentData()
        if source == 'raw':
            if self.raw is None:
                self.waiting = True
                self.listen.setText('取消')
                self.message.setText('正在读取原始 MIDI 声部…')
                if not self.reading:
                    self.reading = True
                    job = _ReadParts(self.path, self.score.midi_analysis.source_sha256)
                    job.signals.loaded.connect(self._loaded)
                    QThreadPool.globalInstance().start(job)
                return
            events = self.raw
        elif source == 'melody':
            events = self.score.events
        else:
            events = self.plan.notes
        if not events:
            self._stopped('当前没有可试听的音符')
            return
        if self.cursor >= self.chart.duration - .001:
            self._position(0)
        self.listen.setText('暂停')
        self.audio.play(events, self.factor, self.voice.currentIndex() == 1,
                        self.cursor, self.chart.duration)

    def _stopped(self, message):
        self.listen.setText('试听')
        hint = '本地合成试听，不发送按键。音色与游戏有差异。'
        if self.score.midi_analysis:
            hint += '原始 MIDI 混合非打击乐声部。'
        self.message.setText(message or hint)
