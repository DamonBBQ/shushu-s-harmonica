"""A short-buffer preview independent of the game input backend."""
from __future__ import annotations

from ui.qt import QT5
from ui.qt import QObject, QTimer, Signal

from core.preview import Synth


class Audition(QObject):
    position = Signal(float)
    stopped = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self._pump)
        self.sink = None

    def stop(self, message=''):
        self.timer.stop()
        if self.sink is not None:
            self.sink.reset()
            self.sink.deleteLater()
            self.sink = None
        self.stopped.emit(message)

    def play(self, events, speed, piano, position, duration):
        self.stop()
        try:
            if QT5:
                from PySide2.QtMultimedia import QAudio, QAudioDeviceInfo, QAudioFormat, QAudioOutput as QAudioSink
                self.idle, self.stopped_state = QAudio.IdleState, QAudio.StoppedState
                device = QAudioDeviceInfo.defaultOutputDevice()
            else:
                from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
                device = QMediaDevices.defaultAudioOutput()
            if device.isNull():
                raise RuntimeError('未检测到可用的声音输出设备')
            fmt = QAudioFormat()
            if QT5:
                fmt.setCodec('audio/pcm')
                fmt.setByteOrder(QAudioFormat.LittleEndian)
                fmt.setSampleSize(16)
                fmt.setSampleType(QAudioFormat.SignedInt)
            else:
                fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            fmt.setChannelCount(2)
            fmt.setSampleRate(48000)
            if not device.isFormatSupported(fmt):
                fmt.setSampleRate(44100)
            if not device.isFormatSupported(fmt):
                raise RuntimeError('设备不支持 44.1 或 48 kHz 立体声')
            self.rate = fmt.sampleRate()
            self.synth = Synth(events, speed, piano, self.rate)
            self.synth.seek(position)
            self.end = round(duration * self.rate)
            self.offset = position
            self.sink = QAudioSink(device, fmt, self)
            self.sink.setBufferSize(self.rate * 4 // 8)
            self.output = self.sink.start()
            if self.output is None:
                raise RuntimeError('音频设备启动失败')
            self.pending = b''
            self.timer.start()
            self._pump()
        except Exception as error:
            self.stop(str(error))

    def _pump(self):
        try:
            sink = self.sink
            state = sink.state() if QT5 else sink.state().name
            if state == (self.stopped_state if QT5 else 'StoppedState'):
                self.stop('音频设备已停止')
                return
            self.position.emit(self.offset + sink.processedUSecs() / 1_000_000)
            available = sink.bytesFree()
            if not self.pending:
                left = self.end - self.synth.frame
                if left <= 0:
                    if state == (self.idle if QT5 else 'IdleState'):
                        self.position.emit(self.end / self.rate)
                        self.stop()
                    return
                frames = min(available // 4, self.rate // 10, left)
                if frames <= 0:
                    return
                self.pending = self.synth.render(frames).repeat(2).tobytes()
            written = self.output.write(self.pending[:available])
            if written < 0:
                raise RuntimeError('输出设备不可用')
            self.pending = self.pending[written:]
        except Exception as error:
            self.stop(str(error))
