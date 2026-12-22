from __future__ import annotations

import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from core import neural, separation
from ui.widgets import CheckBox, ComboBox


class Converter(QThread):
    progress = Signal(int)

    def __init__(self, parent, path, center, use_model, isolate):
        super().__init__(parent)
        self.path, self.center, self.use_model = path, center, use_model
        self.isolate = isolate
        self.cancel = threading.Event()
        self.result = self.error = None

    def run(self):
        try:
            from core.transcribe import transcribe
            with TemporaryDirectory() as temp:
                path = (separation.vocals(self.path, Path(temp), self.cancel)
                        if self.isolate else self.path)
                self.result = transcribe(path, center=self.center, neural=self.use_model,
                                         cancel=self.cancel, progress=self.progress.emit)
        except Exception as exc:
            self.error = str(exc)


class AudioImport(QDialog):
    def __init__(self, parent, path):
        super().__init__(parent)
        self.path = path
        self.worker = None
        self.setWindowTitle('音频转谱')
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        self.mode = ComboBox()
        self.mode.setAccessibleName('转谱方式')
        if neural.available():
            self.mode.addItem('离线 AI · 主旋律识别', True)
        self.mode.addItem('快速识别 · 清唱或独奏', False)
        title = QLabel()
        title.setObjectName('section')
        title.setTextFormat(Qt.PlainText)
        title.setText(self.fontMetrics().elidedText(path.name, Qt.ElideMiddle, 370))
        layout.addWidget(title)
        layout.addWidget(self.mode)
        self.center = CheckBox('提取中央声部（仅立体声）')
        layout.addWidget(self.center)
        self.isolate = CheckBox('AI 人声分离（首次联网下载模型，音频保留在本机）')
        self.isolate.setVisible(separation.available())
        self.isolate.toggled.connect(self._isolation)
        layout.addWidget(self.isolate)
        tip = QLabel('全程在本机处理。中央声部可减弱左右伴奏，也可能保留鼓和低音。'
                     '建议用 10 分钟以内的清晰人声或独奏，混音结果需要试听核对。')
        tip.setWordWrap(True)
        tip.setObjectName('hint')
        layout.addWidget(tip)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        self.status = QLabel('将生成新的单音轨 MIDI，保留原音频。')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.cancel = QPushButton('取消')
        self.cancel.clicked.connect(self.reject)
        self.start = QPushButton('开始转谱')
        self.start.clicked.connect(self._start)
        self.save = QPushButton('加入曲库')
        self.save.clicked.connect(self.accept)
        self.save.setObjectName('primary')
        self.save.setEnabled(False)
        row.addWidget(self.cancel)
        row.addStretch()
        row.addWidget(self.start)
        row.addWidget(self.save)
        layout.addLayout(row)
        self.center.toggled.connect(lambda: self.save.setEnabled(False))
        self.mode.currentIndexChanged.connect(lambda: self.save.setEnabled(False))

    def _isolation(self, enabled):
        self.save.setEnabled(False)
        self.center.setEnabled(not enabled)
        if enabled:
            self.center.setChecked(False)

    def _start(self):
        self.progress.setValue(0)
        self.status.setText('正在分离人声，首次使用需下载模型…' if self.isolate.isChecked() else '正在分析音高和节拍…')
        for widget in (self.start, self.save, self.center, self.mode, self.isolate):
            widget.setEnabled(False)
        if self.worker:
            self.worker.deleteLater()
        self.worker = Converter(self, self.path, self.center.isChecked(), self.mode.currentData(),
                                self.isolate.isChecked())
        self.worker.progress.connect(self.progress.setValue)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _finished(self):
        if self.worker.cancel.is_set():
            super().reject()
            return
        for widget in (self.start, self.center, self.mode, self.isolate):
            widget.setEnabled(True)
        self.center.setEnabled(not self.isolate.isChecked())
        result = self.worker.result
        if result is None:
            self.status.setText('转谱失败　' + self.worker.error)
            return
        tempo = f'约 {result.bpm} BPM' if result.bpm else '节拍不确定，保留原时值'
        self.status.setText(f'{tempo}　识别 {result.detected} 音　写入 {result.written} 音')
        self.save.setEnabled(True)

    def reject(self):
        if self.worker and self.worker.isRunning():
            self.worker.cancel.set()
            self.status.setText('正在取消…')
            self.cancel.setEnabled(False)
        else:
            super().reject()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
