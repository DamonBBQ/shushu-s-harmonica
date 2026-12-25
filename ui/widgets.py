"""Small, resolution-independent controls shared by the two player windows."""

from __future__ import annotations

from ui.qt import mouse_pos, global_pos
from ui.qt import QPointF, QRectF, QSize, Qt
from ui.qt import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from ui.qt import (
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
    elif name in ('restore', 'list', 'headphones', 'refresh', 'add', 'download'):
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if name == 'restore':
            for _ in range(2):
                p.drawLine(4, 20, 10, 14)
                p.drawLine(4, 14, 4, 20)
                p.drawLine(4, 20, 10, 20)
                p.translate(24, 24)
                p.rotate(180)
        elif name == 'list':
            for y in (5, 12, 19):
                p.drawPoint(3, y)
                p.drawLine(8, y, 21, y)
        elif name == 'headphones':
            p.drawArc(QRectF(3, 3, 18, 18), 0, 180 * 16)
            for x in (3, 16):
                p.drawRoundedRect(QRectF(x, 12, 5, 8), 2, 2)
        elif name == 'refresh':
            p.drawArc(QRectF(4, 4, 16, 16), 55 * 16, 285 * 16)
            p.drawPolyline(QPolygonF([QPointF(9, 3), QPointF(16.5, 5), QPointF(13, 11)]))
        elif name == 'add':
            p.drawLine(4, 12, 20, 12)
            p.drawLine(12, 4, 12, 20)
        elif name == 'download':
            p.drawLine(12, 3, 12, 15)
            p.drawPolyline(QPolygonF([QPointF(7, 10), QPointF(12, 15), QPointF(17, 10)]))
            p.drawLine(4, 20, 20, 20)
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
            index = max(0, min(len(self.bins) - 1, int(mouse_pos(event).x() / self.width() * len(self.bins))))
            duration = self.duration / len(self.bins)
            label = (f'{clock_text(index * duration)} – {clock_text((index + 1) * duration)}'
                     if duration >= 1 else f'{index * duration:.2f} – {(index + 1) * duration:.2f} 秒')
            dense, outside = self.markers[index]
            QToolTip.showText(global_pos(event),
                              f'{label} · {self.bins[index]} 音 · 过密 {dense} · 越界 {outside}', self)
        super().mouseMoveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        width, height = self.width(), self.height()
        elapsed = width * self.value() / self.maximum()
        step = width / len(self.bins)
        bar = min(10, step * .61)
        peak = max(1, max(self.bins))
        dense_row = any(a for a, _ in self.markers)
        outside_row = any(b for _, b in self.markers)
        top = 8 * (dense_row + outside_row)
        chart_height = height - top - 12
        colors = self.colors
        pending = QColor(colors.accent)
        pending.setAlpha(172)
        for i, (count, (dense, outside)) in enumerate(zip(self.bins, self.markers)):
            x = (i + .5) * step
            if count:
                h = max(3, count / peak * chart_height)
                p.setBrush(QColor(colors.accent) if x <= elapsed else pending)
                p.drawRoundedRect(QRectF(x - bar / 2, top + (chart_height - h) / 2, bar, h),
                                  bar / 2, bar / 2)
            if dense:
                p.setBrush(QColor(colors.danger))
                p.drawEllipse(QPointF(x, 3), 1.8, 1.8)
            if outside:
                p.setBrush(QColor(colors.warning))
                p.drawPolygon(QPolygonF([QPointF(x-2.5, top-2), QPointF(x, top-7), QPointF(x+2.5, top-2)]))
        p.setBrush(QColor(colors.line))
        p.drawRoundedRect(QRectF(0, height - 6, width, 3), 1.5, 1.5)
        if elapsed > 0:
            p.setBrush(QColor(colors.accent))
            p.drawRoundedRect(QRectF(0, height - 6, elapsed, 3), 1.5, 1.5)
            x = min(width - 4, max(4, elapsed))
            p.drawEllipse(QPointF(x, height - 4.5), 4, 4)
            p.setPen(QPen(QColor(colors.panel), 4))
            p.drawLine(QPointF(x, top), QPointF(x, height - 10))
            p.setPen(QPen(QColor(colors.text), 1.5))
            p.drawLine(QPointF(x, top), QPointF(x, height - 10))
        p.end()
