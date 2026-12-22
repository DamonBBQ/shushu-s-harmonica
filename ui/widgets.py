"""Small, resolution-independent controls shared by the two player windows."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QLabel, QProgressBar, QSizePolicy, QStyle, QStyleOptionButton, QToolTip,
)

from .theme import LIGHT


class ElidedLabel(QLabel):
    """Retain the accessible name and tooltip when a title is too long."""

    def __init__(self):
        super().__init__()
        self._full_text = ''
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_full_text(self, text: str) -> None:
        if text == self._full_text:
            return
        self._full_text = text
        self.setAccessibleName(text)
        self.setToolTip(text)
        self._refresh_text()

    def _refresh_text(self) -> None:
        self.setText(self.fontMetrics().elidedText(
            self._full_text, Qt.ElideRight, max(0, self.contentsRect().width())))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_text()


class ComboBox(QComboBox):
    """Supply a visible disclosure arrow even when the system style omits it."""

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(self.width() - 16, self.height() / 2)
        painter.setPen(QPen(self.palette().text().color(), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolyline(QPolygonF([QPointF(-4, -2), QPointF(0, 2), QPointF(4, -2)]))
        painter.end()


class CheckBox(QCheckBox):
    """Use a check mark in both themes, regardless of the host OS palette."""

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(rect.topLeft())
        colors = getattr(self.window(), '_colors', LIGHT)
        ink = QColor(colors.accent if self.isEnabled() else colors.secondary)
        if self.hasFocus():
            p.setPen(QPen(ink, 1))
            p.drawRoundedRect(QRectF(-2, -2, 22, 22), 6, 6)
        if self.isChecked():
            p.setBrush(ink)
        else:
            ink = QColor(colors.secondary)
        p.setPen(QPen(ink, 1.6))
        p.drawRoundedRect(QRectF(1, 1, 16, 16), 4, 4)
        if self.isChecked():
            p.setPen(QPen(QColor(colors.panel), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPolyline(QPolygonF([QPointF(4.5, 9), QPointF(8, 12.5), QPointF(14, 5.5)]))
        p.end()


def symbol(name: str, color: str, disabled: str | None = None) -> QIcon:
    """Draw icons at high resolution without an icon font or external resources."""
    image = QPixmap(96, 96)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(4, 4)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    if name == 'logo':
        p.drawRoundedRect(QRectF(0, 0, 24, 24), 6, 6)
        p.setBrush(Qt.white)
        for i, height in enumerate((6, 11, 16, 9, 5)):
            p.drawRoundedRect(QRectF(4 + i * 3.5, 12 - height / 2, 2, height), 1, 1)
    elif name in ('previous', 'next', 'play'):
        if name == 'previous':
            p.translate(24, 0)
            p.scale(-1, 1)
        if name != 'play':
            p.drawRoundedRect(QRectF(17, 4, 3, 16), 1, 1)
            p.translate(-2, 0)
        p.drawPolygon(QPolygonF([QPointF(6, 3), QPointF(20, 12), QPointF(6, 21)]))
    elif name == 'pause':
        for x in (5, 14):
            p.drawRoundedRect(QRectF(x, 4, 5, 16), 1, 1)
    elif name == 'stop':
        p.drawRoundedRect(QRectF(5, 5, 14, 14), 2, 2)
    elif name == 'mini':
        p.drawRoundedRect(QRectF(10, 10, 9, 6), 1, 1)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color), 2))
        p.drawRoundedRect(QRectF(2, 4, 20, 15), 3, 3)
    elif name == 'search':
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color), 2, Qt.SolidLine, Qt.RoundCap))
        p.drawEllipse(QRectF(3, 3, 13, 13))
        p.drawLine(14, 14, 21, 21)
    p.end()
    icon = QIcon(image)
    if disabled:
        icon.addPixmap(symbol(name, disabled).pixmap(96, 96), QIcon.Disabled)
    return icon


def clock_text(seconds: float) -> str:
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f'{minutes:02d}:{seconds:02d}'


class Timeline(QProgressBar):
    """The height of a bar is the count of playable onsets in its time bin."""

    def __init__(self):
        super().__init__()
        self.setObjectName('trackProgress')
        self.setAccessibleName('演奏进度')
        hint = '每根柱子表示一段时间内可演奏的音符数量，空白表示没有新音起奏。'
        self.setAccessibleDescription(hint)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(44)
        self.setMaximumHeight(104)
        self.colors = LIGHT
        self.bins = []
        self.set_score([], 0, 1)

    def sizeHint(self):
        return QSize(320, 72)

    def minimumSizeHint(self):
        return QSize(100, 44)

    def set_score(self, notes, length: float, speed: float, plan=None) -> None:
        length = max(length, notes[-1].start + notes[-1].duration if notes else 0)
        self.duration = length / speed
        # QProgressBar takes a signed C++ int. Some long MIDI rests exceed that in ms.
        self.setRange(0, max(1, round(min(self.duration, 2_000_000) * 1000)))
        self.setValue(0)
        count = min(96, max(8, len(notes)))
        self.bins = [0] * count
        self.markers = [[0, 0] for _ in range(count)]
        if length > 0:
            if plan:
                for kind, starts in enumerate((plan.dense, plan.outside)):
                    for start in starts:
                        self.markers[min(count - 1, max(0, int(start / length * count)))][kind] += 1
            for note in notes:
                index = int(note.start / length * count)
                self.bins[min(count - 1, max(0, index))] += 1
        self.setAccessibleDescription(
            f'总时长 {clock_text(self.duration)}，可演奏 {len(notes)} 音。柱高代表各时间段的起音数。')
        self.update()

    def set_elapsed(self, seconds: float):
        fraction = min(1, max(0, seconds / self.duration)) if self.duration else 0
        self.setValue(round(self.maximum() * fraction))

    def mouseMoveEvent(self, event):
        if self.duration:
            index = max(0, min(len(self.bins) - 1, int(event.position().x() / self.width() * len(self.bins))))
            duration = self.duration / len(self.bins)
            label = (f'{clock_text(index * duration)} – {clock_text((index + 1) * duration)}'
                     if duration >= 1 else f'{index * duration:.2f} – {(index + 1) * duration:.2f} 秒')
            dense, outside = self.markers[index]
            QToolTip.showText(event.globalPosition().toPoint(),
                              f'{label} · {self.bins[index]} 音 · 过密 {dense} · 越界 {outside}', self)
        super().mouseMoveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        width = self.width()
        height = self.height() - 8
        elapsed = width * self.value() / self.maximum()
        step = width / len(self.bins)
        bar = min(12, step * .68)
        peak = max(1, max(self.bins))
        chart_height = height - (18 if any(b for _, b in self.markers)
                                 else 10 if any(a for a, _ in self.markers) else 0)
        for i, count in enumerate(self.bins):
            if not count:
                continue
            middle = (i + .5) * step
            h = max(2, count / peak * chart_height)
            p.setBrush(QColor(self.colors.secondary if middle <= elapsed else self.colors.accent))
            p.drawRoundedRect(QRectF(middle - bar / 2, height - h, bar, h), bar / 2, bar / 2)
        for i, (dense, outside) in enumerate(self.markers):
            x = (i + .5) * step
            if dense:
                p.setBrush(QColor(self.colors.danger))
                p.drawEllipse(QPointF(x, 4), 3, 3)
            if outside:
                p.setBrush(QColor(self.colors.warning))
                p.drawPolygon([QPointF(x-4, 16), QPointF(x, 9), QPointF(x+4, 16)])
        p.setBrush(QColor(self.colors.line))
        p.drawRoundedRect(QRectF(0, height + 4, width, 4), 2, 2)
        if elapsed > 0:
            p.setBrush(QColor(self.colors.accent))
            p.drawRoundedRect(QRectF(0, height + 4, elapsed, 4), 2, 2)
            x = min(width - 1, max(1, elapsed))
            p.setPen(QPen(QColor(self.colors.panel), 5))
            p.drawLine(QPointF(x, 1), QPointF(x, height + 6))
            p.setPen(QPen(QColor(self.colors.text), 2))
            p.drawLine(QPointF(x, 1), QPointF(x, height + 6))
        p.end()
