"""Rulers for the canvas (mm or inches) + drag-out guides.

Two thin widgets sit above and left of the canvas, painting adaptive mm (or
inch) ticks that track the canvas zoom/pan (they repaint whenever the canvas
viewport paints). The canvas grid is drawn on these same ticks (``ticks``),
so a grid line always meets the rulers at a tick. A marker follows the
cursor. Press-and-drag *out of a ruler* onto the canvas to drop a guide: the
top ruler drops a horizontal guide, the left ruler a vertical one -- guides
are ordinary construction lines (snappable along their whole body, never
exported, deletable like any shape).
"""

from __future__ import annotations

import math

from PySide6.QtCore import Qt, QEvent, QPointF, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .units import MM_PER_IN

THICKNESS = 22          # px

_BG = QColor(246, 246, 244)
_FG = QColor(110, 110, 112)
_TICK = QColor(150, 150, 152)
_MARK = QColor(30, 140, 255)


def _nice_step(px_per_mm: float, min_px: float = 46.0) -> float:
    """Smallest 1/2/5*10^k mm step whose labels are at least min_px apart."""
    step = 1.0
    while step * px_per_mm < min_px:
        for k in (2.0, 2.5, 2.0):
            step *= k
            if step * px_per_mm >= min_px:
                break
    return step


_INCH_STEPS = (1 / 32, 1 / 16, 1 / 8, 1 / 4, 1 / 2, 1.0, 2.0, 5.0, 10.0,
               20.0, 50.0, 100.0)


def _nice_step_in(px_per_in: float, min_px: float = 46.0) -> float:
    """Smallest of the usual inch divisions whose labels are min_px apart."""
    for step in _INCH_STEPS:
        if step * px_per_in >= min_px:
            return step
    return _INCH_STEPS[-1]


def tick_steps(px_per_mm: float, inches: bool) -> tuple[float, int]:
    """The rulers' numbered step, in mm, and how many parts the small ticks
    split it into. 1, 10, 100 ... and 5, 50 ... mm go in fifths; 2, 20, 200
    ... in quarters, so the small ticks land on round numbers (5 mm, not
    4 mm). An inch step goes in quarters, or fifths from 5" up (1", 2" ...)."""
    px_per_mm = max(float(px_per_mm), 1e-6)
    if inches:
        step = _nice_step_in(px_per_mm * MM_PER_IN)
        return step * MM_PER_IN, (5 if step in (5.0, 10.0, 50.0, 100.0) else 4)
    step = _nice_step(px_per_mm)
    lead = step / 10.0 ** math.floor(math.log10(step) + 1e-9)
    return step, (4 if abs(lead - 2.0) < 1e-6 else 5)


def ticks(lo: float, hi: float, px_per_mm: float,
          inches: bool) -> list[tuple[float, bool]]:
    """Every ruler tick from ``lo`` to ``hi`` mm, as (mm, numbered) pairs.
    The canvas grid draws a light line at each tick and a heavier one at
    each numbered tick, so the grid and the rulers always agree."""
    step, parts = tick_steps(px_per_mm, inches)
    small = step / parts
    first = math.ceil(lo / small - 1e-9)
    last = math.floor(hi / small + 1e-9)
    return [((i // parts) * step, True) if i % parts == 0 else (i * small, False)
            for i in range(first, last + 1)]


class Ruler(QWidget):
    def __init__(self, canvas, horizontal: bool, parent=None):
        super().__init__(parent)
        self.canvas = canvas
        self.horizontal = horizontal
        self._cursor_mm: float | None = None
        self._dragging = False
        if horizontal:
            self.setFixedHeight(THICKNESS)
        else:
            self.setFixedWidth(THICKNESS)
        self.setMouseTracking(True)
        canvas.viewport().installEventFilter(self)
        canvas.cursorMoved.connect(self._cursor_moved)

    # repaint in step with the canvas
    def eventFilter(self, obj, ev):
        if ev.type() in (QEvent.Paint, QEvent.Resize, QEvent.Wheel):
            self.update()
        return False

    def _cursor_moved(self, x: float, y: float):
        self._cursor_mm = x if self.horizontal else y
        self.update()

    # -- painting ---------------------------------------------------------
    def _offset(self) -> float:
        """How far the canvas viewport starts from this ruler's edge, in px:
        the canvas has a frame, so its viewport sits a pixel or so inside it,
        and a tick drawn at the viewport's position would be that much off."""
        top = self.window()
        d = (self.canvas.viewport().mapTo(top, QPointF(0, 0))
             - self.mapTo(top, QPointF(0, 0)))
        return d.x() if self.horizontal else d.y()

    def to_px(self, mm: float, offset: float | None = None) -> float:
        """Where ``mm`` falls along this ruler, in its own pixels -- exactly
        level with the canvas grid line (or cursor) at that mm. Unrounded,
        so a tick lands in the same pixel column (row) as the grid line."""
        t = self.canvas.viewportTransform()
        at = (t.map(QPointF(mm, 0.0)).x() if self.horizontal
              else t.map(QPointF(0.0, mm)).y())
        return at + (self._offset() if offset is None else offset)

    def paintEvent(self, ev):
        from .theme import RULER
        from . import units
        sw = RULER[getattr(self.canvas, "dark", False)]
        bg, fg, tick = sw["bg"], sw["fg"], sw["tick"]
        p = QPainter(self)
        p.fillRect(self.rect(), bg)
        p.setPen(QPen(tick, 1))
        c = self.canvas
        vp = c.viewport()
        # scene mm across the canvas
        if self.horizontal:
            a = c.mapToScene(0, 0).x()
            b = c.mapToScene(vp.width(), 0).x()
        else:
            a = c.mapToScene(0, 0).y()
            b = c.mapToScene(0, vp.height()).y()
        lo, hi = min(a, b), max(a, b)
        zoom = abs(c.transform().m11()) or 1.0      # px per mm, as the grid
        inches = units.is_inches()
        step, _parts = tick_steps(zoom, inches)
        off = self._offset()
        font = QFont()
        font.setPixelSize(9)
        p.setFont(font)

        # one numbered step either side, so a label cut by the edge still shows
        for t, numbered in ticks(lo - step, hi + step, zoom, inches):
            px = self.to_px(t, off)
            if not numbered:
                if self.horizontal:
                    p.drawLine(QPointF(px, THICKNESS - 5), QPointF(px, THICKNESS))
                else:
                    p.drawLine(QPointF(THICKNESS - 5, px), QPointF(THICKNESS, px))
                continue
            label = units.fmt_num(t, 3) if inches else f"{t:g}"
            if self.horizontal:
                p.drawLine(QPointF(px, THICKNESS - 10), QPointF(px, THICKNESS))
                p.setPen(QPen(fg, 1))
                p.drawText(QRectF(px + 2, 0, 60, THICKNESS - 8),
                           Qt.AlignLeft | Qt.AlignVCenter, label)
                p.setPen(QPen(tick, 1))
            else:
                p.drawLine(QPointF(THICKNESS - 10, px), QPointF(THICKNESS, px))
                p.setPen(QPen(fg, 1))
                p.save()
                p.translate(4, px - 2)
                p.rotate(-90)
                p.drawText(QRectF(0, 0, 60, THICKNESS - 8),
                           Qt.AlignLeft | Qt.AlignVCenter, label)
                p.restore()
                p.setPen(QPen(tick, 1))

        if self._cursor_mm is not None:
            p.setPen(QPen(_MARK, 1))
            px = self.to_px(self._cursor_mm, off)
            if self.horizontal:
                p.drawLine(QPointF(px, 0), QPointF(px, THICKNESS))
            else:
                p.drawLine(QPointF(0, px), QPointF(THICKNESS, px))
        p.end()

    # -- drag a guide out of the ruler --------------------------------------
    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._dragging = True
            self.setCursor(Qt.SplitVCursor if self.horizontal else Qt.SplitHCursor)

    def mouseReleaseEvent(self, ev):
        if not self._dragging:
            return
        self._dragging = False
        self.unsetCursor()
        vp = self.canvas.viewport()
        pos = vp.mapFromGlobal(ev.globalPosition().toPoint())
        if not vp.rect().contains(pos):
            return                    # released back on the ruler: no guide
        scene = self.canvas.mapToScene(pos)
        if self.horizontal:
            self.canvas.add_guide("h", scene.y())     # top ruler -> horizontal
        else:
            self.canvas.add_guide("v", scene.x())     # left ruler -> vertical
