"""Resolution independent player art. The same drawing is used on both windows."""
from __future__ import annotations

from functools import lru_cache
import random
from zlib import crc32

from ui.qt import QColor, QPainter, QPainterPath, QPen, QPixmap, QPointF, QRectF, Qt, QtGui, QWidget
from .theme import DARK, LIGHT

# Sky, mist, sun, distant hills, near hills, shore.
_DAY = ('#B6DDD7', '#FFF5DE', '#FF955B', '#97C8BF', '#4C9A90', '#135857')
_NIGHT = ('#12344A', '#618981', '#FFEDC0', '#326376', '#1B4752', '#102F3A')
_COVERS = (
    _DAY, _NIGHT,
    ('#FFB493', '#FFEBC2', '#FFF7D4', '#E7967C', '#B65952', '#713A48'),
    ('#AAA8D6', '#F9D2CA', '#FFF3BF', '#AA82A6', '#625784', '#35385F'),
    ('#80BDE6', '#EDF7FF', '#FFF9E2', '#6DA8D1', '#2E72A7', '#143F68'),
    ('#F5D189', '#FFF3D7', '#FF875C', '#D7AE70', '#97704D', '#563E39'),
    ('#9BC6AE', '#E4F2BF', '#FFF7BE', '#8AB797', '#48806B', '#1D504E'),
    ('#E7ACBE', '#FFE9E1', '#FFF5DB', '#D38793', '#A45372', '#6A395F'),
)


def _gradient(y, height, top, bottom):
    gradient = QtGui.QLinearGradient(0, y, 0, y + height)
    gradient.setColorAt(0, QColor(top))
    gradient.setColorAt(1, QColor(bottom))
    return QtGui.QBrush(gradient)


def _landscape(p, width, height, palette, seed, *, small=False):
    """Draw in units of 100 high, with an invariant sun and boat aspect ratio."""
    p.save()
    p.scale(height / 100, height / 100)
    w = width * 100 / height
    sky, mist, sun, far, hills, ink = palette
    rng = random.Random(seed)
    p.setPen(Qt.NoPen)
    p.fillRect(QRectF(0, 0, w, 100), _gradient(0, 65, sky, mist))
    cx = rng.uniform(25, 75) if small else .73 * w
    cy = rng.uniform(21, 44) if small else 34
    radius = 16 if small else 11
    p.setBrush(QColor(sun))
    p.drawEllipse(QPointF(cx, cy), radius, radius)

    # Successive ridges fade to the waterline. Their silhouettes are deterministic.
    for level, color in enumerate((far, hills, ink)):
        y = 65 + level * 3
        path = QPainterPath(QPointF(0, y))
        step = 14 if small else 21
        last = 45
        for x in range(0, int(w) + step, step):
            valley = max(0, 1 - abs(cx - x) / (w * .24))
            high = 11 + level * 13 + rng.random() * 23 + valley * 21
            if not small and abs(x - cx) < 30:
                high = max(high, 47 - .43 * abs(x - cx))
            if not small and level == 2:
                high = min(74, high + 9)
            for k in range(1, 13):
                path.lineTo(x + step * (k / 12 - 1), last + (high - last) * k / 12 + rng.uniform(-1, 1))
            last = high
        path.lineTo(w, y)
        path.closeSubpath()
        p.setBrush(_gradient(y - 30, 36, color, mist if level < 2 else hills))
        p.drawPath(path)
    p.fillRect(QRectF(0, 71, w, 29), _gradient(71, 31, mist, far))
    for i in range(64):
        y = rng.uniform(71, 99)
        x = cx + rng.uniform(-10, 10) if i < 24 else rng.uniform(0, w)
        p.setPen(QPen(QColor(sun if i < 24 else mist), rng.uniform(.3, 1)))
        p.drawLine(QPointF(x, y), QPointF(x + rng.uniform(2, 12), y))
    if not small:
        p.setPen(QPen(QColor(sun if palette == _NIGHT else ink), .9, Qt.SolidLine, Qt.RoundCap))
        for x, y, size in ((cx + 25, 20, 3.6), (cx + 17, 24, 2.2), (cx + 29, 26, 2.3)):
            bird = QPainterPath(QPointF(x - size, y - size / 2))
            bird.quadTo(x - .8, y - 1, x, y + 1)
            bird.quadTo(x + .6, y - 1, x + size, y - size * .7)
            p.setBrush(Qt.NoBrush)
            p.drawPath(bird)
        x = cx + 8
        boat = QPainterPath(QPointF(x - 11, 83))
        boat.quadTo(x, 85, x + 10, 82)
        boat.lineTo(x + 6, 85.5)
        boat.lineTo(x - 7, 85.5)
        boat.closeSubpath()
        p.fillPath(boat, QColor(ink))
        p.drawLine(QPointF(x + 3, 84), QPointF(x + 2, 66))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#FFFBEB'))
        p.drawPolygon(QtGui.QPolygonF([QPointF(x + 1, 67), QPointF(x + 2, 81), QPointF(x - 7, 81)]))
        p.drawPolygon(QtGui.QPolygonF([QPointF(x + 4, 72), QPointF(x + 9, 80), QPointF(x + 4, 81)]))
    p.restore()


def cover(title: str) -> QPixmap:
    return _cover_image(crc32(title.encode('utf-8')) % 128)


@lru_cache(maxsize=128)
def _cover_image(variant: int) -> QPixmap:
    """Bound the cache independently of the number of songs and repaints."""
    image = QPixmap(96, 96)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, 96, 96), 18, 18)
    p.setClipPath(clip)
    _landscape(p, 96, 96, _COVERS[(variant ^ (variant >> 3)) % len(_COVERS)], variant, small=True)
    p.end()
    return image


class Panorama(QWidget):
    """Keep a quiet, solid reading surface on the left of the landscape."""
    colors = LIGHT
    _cache_key = None

    def paintEvent(self, event):
        w, h, ratio = self.width(), self.height(), self.devicePixelRatioF()
        key = (w, h, ratio, self.colors)
        if self._cache_key != key:
            self._image = QPixmap(round(w * ratio), round(h * ratio))
            self._image.setDevicePixelRatio(ratio)
            self._image.fill(Qt.transparent)
            p = QPainter(self._image)
            p.setRenderHint(QPainter.Antialiasing)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(0, 0, w, h), 14, 14)
            p.setClipPath(clip)
            night = self.colors == DARK
            _landscape(p, w, h, _NIGHT if night else _DAY, 41)
            fade = QtGui.QLinearGradient(0, 0, w, 0)
            base = QColor('#203B3A' if night else '#E5F3EE')
            fade.setColorAt(.38, base)
            base.setAlpha(0)
            fade.setColorAt(.71, base)
            p.fillRect(QRectF(0, 0, w, h), QtGui.QBrush(fade))
            p.end()
            self._cache_key = key
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._image)
        painter.end()
