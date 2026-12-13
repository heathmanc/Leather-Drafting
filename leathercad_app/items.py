"""QGraphicsItems that render leathercad model objects with live stitch holes.

Geometry is drawn in a *pre-translation* frame (rotation + mirror baked into the
path via ``Transform.apply_dir``) and positioned with ``setPos``. That composes
to exactly ``Transform.apply`` -- the same transform the exporters use -- so the
canvas is WYSIWYG with the laser output. Holes are computed on the local outline
(the chord-spacing engine is transform-invariant) and cached until geometry or
stitch settings change.
"""

from __future__ import annotations

import math
from typing import List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QPainterPath, QPainterPathStroker, QPen,
                           QPolygonF, QBrush, QFont, QTransform)
from PySide6.QtWidgets import (QGraphicsItem, QApplication,
                               QGraphicsSimpleTextItem)

# Click tolerance (mm) around an outline for selection/hit-testing: the pick
# zone is at most this wide...
OUTLINE_HIT_MM = 3.5
# ...and never wider than this many screen pixels either side of the line.
# Zoomed in, the zones of things drawn close together then pull apart: a
# fixed 3.5 mm band let a crossing line and two holes cover a 5 mm guide
# completely, at any zoom.
HIT_PX = 5.0

# A shape with no size -- a line whose ends are in one place, a circle with
# no radius -- draws nothing, and a band round its outline has no area: it
# could be neither seen nor picked, so it couldn't be deleted. All its
# points within NO_SIZE_MM of each other, it is drawn as a ring with a cross
# through it, DOT_PX (screen pixels) round, at any zoom, and picked by that.
NO_SIZE_MM = 0.01
DOT_PX = 6.0


def no_size_point(poly: QPolygonF) -> Optional[QPointF]:
    """Where a shape with no size sits (the middle of its outline ``poly``),
    or None when it has a size -- or no points at all."""
    if poly.size() == 0:
        return None
    r = poly.boundingRect()
    if r.width() > NO_SIZE_MM or r.height() > NO_SIZE_MM:
        return None
    return r.center()


def hit_half_width(canvas) -> float:
    """Half the width (mm) of the pick zone round a line at ``canvas``'s
    zoom: OUTLINE_HIT_MM / 2 at the usual zoom and further out, HIT_PX
    screen pixels either side once zoomed in."""
    zoom = float(getattr(canvas, "_zoom", 0.0) or 0.0) if canvas else 0.0
    if zoom <= 1e-9:
        return OUTLINE_HIT_MM / 2.0
    return min(OUTLINE_HIT_MM / 2.0, HIT_PX / zoom)


def _outline_hit_shape(poly: QPolygonF, closed: bool = False,
                       half: float = OUTLINE_HIT_MM / 2.0) -> QPainterPath:
    """A thin band around a polyline, so only the OUTLINE is clickable (not the
    filled interior). Lets you click inside a shape to reach what's behind it.
    ``half`` is the band's half-width (mm) -- see ``hit_half_width``."""
    path = QPainterPath()
    if poly.size() >= 2:
        path.addPolygon(poly)
        if closed and not poly.isClosed():
            path.closeSubpath()
    stroker = QPainterPathStroker()
    stroker.setWidth(2.0 * half)
    return stroker.createStroke(path)

from leathercad.geometry import Vec2
from leathercad.shapes import Shape
from leathercad.stitchline import StitchLine
from leathercad.stitching import stitch_shape_path, StitchResult, Hole
from leathercad.holes import LooseHole


def _holes_to_path(holes, style, diameter, slit_len, slit_angle) -> QPainterPath:
    """All of an item's stitch holes as ONE QPainterPath. Painting thousands
    of holes is then a single C++ draw call instead of a Python loop of
    drawEllipse -- the difference between 4 fps and realtime on big patterns."""
    import math
    path = QPainterPath()
    if style == "diamond":
        from leathercad.holes import diamond_points
        from leathercad.irons import DIAMOND_WIDTH_RATIO
        for h in holes:
            a, b, c, d = diamond_points(h.point, h.tangent, slit_len,
                                        slit_angle, DIAMOND_WIDTH_RATIO)
            path.moveTo(a.x, a.y)
            path.lineTo(b.x, b.y)
            path.lineTo(c.x, c.y)
            path.lineTo(d.x, d.y)
            path.closeSubpath()
    elif style == "slit":
        half = slit_len / 2.0
        ca = math.cos(math.radians(slit_angle))
        sa = math.sin(math.radians(slit_angle))
        for h in holes:
            dx = h.tangent.x * ca - h.tangent.y * sa
            dy = h.tangent.x * sa + h.tangent.y * ca
            path.moveTo(h.point.x - dx * half, h.point.y - dy * half)
            path.lineTo(h.point.x + dx * half, h.point.y + dy * half)
    else:
        r = diameter / 2.0
        for h in holes:
            path.addEllipse(QPointF(h.point.x, h.point.y), r, r)
    return path


def _draw_holes(painter, holes, style, diameter, slit_len, slit_angle):
    import math
    if style == "diamond":
        from leathercad.holes import diamond_points
        from leathercad.irons import DIAMOND_WIDTH_RATIO
        for h in holes:
            pts = diamond_points(h.point, h.tangent, slit_len, slit_angle,
                                 DIAMOND_WIDTH_RATIO)
            painter.drawPolygon(QPolygonF([QPointF(p.x, p.y) for p in pts]))
    elif style == "slit":
        half = slit_len / 2.0
        ca = math.cos(math.radians(slit_angle))
        sa = math.sin(math.radians(slit_angle))
        for h in holes:
            dx = h.tangent.x * ca - h.tangent.y * sa
            dy = h.tangent.x * sa + h.tangent.y * ca
            painter.drawLine(QPointF(h.point.x - dx * half, h.point.y - dy * half),
                             QPointF(h.point.x + dx * half, h.point.y + dy * half))
    else:
        r = diameter / 2.0
        for h in holes:
            painter.drawEllipse(QPointF(h.point.x, h.point.y), r, r)


# Zoomed out, a vertex that moves the stroke by less than half a pixel is
# invisible: the outline is then drawn from a copy simplified to this
# tolerance (mm) -- a traced import's 400-point pieces pan at twice the rate.
_LOD_TOL_MM = 0.3


def _decimate(poly: QPolygonF, tol: float) -> QPolygonF:
    """Ramer-Douglas-Peucker: the vertices of ``poly`` that matter at a
    tolerance of ``tol``; the ends always stay."""
    n = poly.size()
    if n < 3:
        return poly
    xs = [poly[i].x() for i in range(n)]
    ys = [poly[i].y() for i in range(n)]
    keep = [False] * n
    keep[0] = keep[-1] = True
    tol2 = tol * tol
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        ax, ay = xs[i], ys[i]
        dx, dy = xs[j] - ax, ys[j] - ay
        l2 = dx * dx + dy * dy
        best, bi = -1.0, -1
        for k in range(i + 1, j):
            px, py = xs[k] - ax, ys[k] - ay
            if l2 <= 1e-18:
                d2 = px * px + py * py
            else:
                cr = px * dy - py * dx
                d2 = cr * cr / l2
            if d2 > best:
                best, bi = d2, k
        if best > tol2:
            keep[bi] = True
            stack.append((i, bi))
            stack.append((bi, j))
    return QPolygonF([QPointF(xs[k], ys[k]) for k in range(n) if keep[k]])


def _qpoly(points: List[Vec2]) -> QPolygonF:
    return QPolygonF([QPointF(p.x, p.y) for p in points])


def _curve_middle(seg, steps: int = 16) -> Vec2:
    """The point halfway along a Bezier curve ``seg`` (cubic or quadratic),
    by its length: a point on the curve, found from ``steps`` chords."""
    c = seg.to_cubic() if hasattr(seg, "to_cubic") else seg
    pts = [c._at(k / steps) for k in range(steps + 1)]
    run = [0.0]
    for a, b in zip(pts, pts[1:]):
        run.append(run[-1] + (b - a).length())
    half = run[-1] / 2.0
    if half <= 1e-12:
        return pts[0]
    for k in range(1, steps + 1):
        if run[k] >= half:
            f = (half - run[k - 1]) / max(run[k] - run[k - 1], 1e-12)
            return c._at((k - 1 + f) / steps)
    return pts[-1]


def smooth_path(path) -> Optional[QPainterPath]:
    """A ``leathercad.path.Path`` as Qt curves: its arcs as arcs and its
    Beziers as Beziers, which Qt draws round at any zoom -- where the
    polyline they are flattened to (to 0.02 mm, a 5 mm circle in some
    twenty-five sides) shows its corners close up. None for a path of
    straight lines only: its polyline is all there is to it."""
    from leathercad.path import Arc, CubicBezier, QuadraticBezier
    segs = path.segments
    if not any(isinstance(s, (Arc, CubicBezier, QuadraticBezier))
               for s in segs):
        return None
    qp = QPainterPath()
    at = None
    for sg in segs:
        a = sg.start()
        if at is None or abs(a.x - at.x) > 1e-9 or abs(a.y - at.y) > 1e-9:
            qp.moveTo(a.x, a.y)
        _segment_to(qp, sg)
        at = sg.end()
    if path.closed:
        qp.closeSubpath()
    return qp


def _segment_to(qp: QPainterPath, sg) -> None:
    """Carry ``qp`` along one segment of a path, from where it is (the
    segment's start) to the segment's end, as the curve it is."""
    from leathercad.path import Arc, CubicBezier, QuadraticBezier
    if isinstance(sg, Arc) and sg.radius > 0:
        _arc_beziers(qp, sg.center.x, sg.center.y, sg.radius, sg.a0,
                     sg._sweep())
    elif isinstance(sg, CubicBezier):
        qp.cubicTo(sg.p1.x, sg.p1.y, sg.p2.x, sg.p2.y, sg.p3.x, sg.p3.y)
    elif isinstance(sg, QuadraticBezier):
        qp.quadTo(sg.p1.x, sg.p1.y, sg.p2.x, sg.p2.y)
    else:
        e = sg.end()
        qp.lineTo(e.x, e.y)


def _arc_beziers(qp: QPainterPath, cx: float, cy: float, r: float,
                 a0: float, sweep: float) -> None:
    """An arc of a circle as cubic Beziers of a quarter turn at most, from
    where ``qp`` is (the arc's start): within 0.03 % of the radius of the
    circle, and ending exactly where the arc ends. (Qt's own ``arcTo``
    puts the end of an arc that isn't whole quarters a few hundredths of a
    per cent of its radius off -- a step at the joint with what follows.)"""
    n = max(1, int(math.ceil(abs(sweep) / (0.5 * math.pi) - 1e-9)))
    d = sweep / n
    k = 4.0 / 3.0 * math.tan(d / 4.0)     # the handles' length, by radius
    for i in range(n):
        t0 = a0 + i * d
        t1 = t0 + d
        c0, s0 = math.cos(t0), math.sin(t0)
        c1, s1 = math.cos(t1), math.sin(t1)
        qp.cubicTo(cx + r * (c0 - k * s0), cy + r * (s0 + k * c0),
                   cx + r * (c1 + k * s1), cy + r * (s1 - k * c1),
                   cx + r * c1, cy + r * s1)


def _orientation(t) -> QTransform:
    """A shape's turn and mirror (not its place), as ``Transform.apply_dir``
    has them: mirrored across the upright, then turned."""
    th = math.radians(t.rotation)
    c, s = math.cos(th), math.sin(th)
    m = -1.0 if t.mirror_x else 1.0
    return QTransform(c * m, s * m, -s, c, 0.0, 0.0)


def _smooth_outline(model, path) -> Optional[QPainterPath]:
    """A shape's outline as Qt curves (see ``smooth_path``), turned and
    mirrored as the shape is but not moved -- as ``ShapeItem._outline``
    is. A circle or ellipse is an ellipse: its outline is built of
    straight sides, and has no arcs to keep. None for straight sides."""
    from leathercad.shapes import Ellipse
    if isinstance(model, Ellipse):
        qp = QPainterPath()
        qp.addEllipse(QPointF(0.0, 0.0), model.rx, model.ry)
    else:
        qp = smooth_path(path)
        if qp is None:
            return None
    return _orientation(model.transform).map(qp)


def _paint_backstitch(painter, result, settings) -> None:
    """Ring the reinforcement holes at each end of every OPEN run -- a seam,
    or each separately sewn stretch of a piece with unsewn edges or
    keep-outs -- in every row."""
    if settings is None or result is None or result.closed:
        return
    n = getattr(settings, "backstitch", 0)
    if n <= 0 or not result.holes:
        return
    ring = QPen(QColor(220, 40, 40), 0)
    ring.setCosmetic(True)
    painter.setPen(ring)
    painter.setBrush(Qt.NoBrush)
    seqs = (result.sequences() if hasattr(result, "sequences")
            else [list(range(len(result.holes)))])
    for seq in seqs:
        k = min(n, len(seq))
        for i in list(seq[:k]) + list(seq[-k:]):
            h = result.holes[i]
            painter.drawEllipse(QPointF(h.point.x, h.point.y), 1.4, 1.4)


class VertexHandle(QGraphicsItem):
    """A constant-size draggable handle for one editable node. Square = an
    on-path node; round/orange = an arc midpoint. Uses a NodeRef callback so
    lines, arcs, polygons and seams all edit through one mechanism."""

    SIZE = 4.0  # pixels (item ignores view transform)

    def __init__(self, node, owner, canvas):
        super().__init__()
        self.node = node
        self.owner = owner
        self.canvas = canvas
        self._dragged = False
        self._shift = False
        self._ctrl = False           # held: the node goes where it's put
        self._drag_start = None      # node world pos when the drag began
        # Place the handle BEFORE it reports geometry changes: with the flag
        # already set, this first setPos ran itemChange -> _sync_owner, which
        # threw away the owner's stitch holes on merely entering node edit.
        self.setPos(node.world.x, node.world.y)
        self.setFlags(
            QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemSendsGeometryChanges
            | QGraphicsItem.ItemIgnoresTransformations
        )
        self.setZValue(2000)

    def boundingRect(self) -> QRectF:
        s = self.SIZE + 4      # generous hit area so nodes are easy to grab
        return QRectF(-s, -s, 2 * s, 2 * s)

    def shape(self):
        p = QPainterPath()
        s = self.SIZE + 3
        p.addEllipse(QPointF(0, 0), s, s)
        return p

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        s = self.SIZE
        if getattr(self.node, "is_ctrl", False):   # bezier tangent handle
            painter.setPen(QPen(QColor(40, 170, 90), 1))
            painter.setBrush(QBrush(QColor(90, 210, 130)))
            r = s - 0.5
            painter.drawEllipse(QPointF(0, 0), r, r)
        elif self.node.is_mid:   # arc midpoint
            painter.setPen(QPen(QColor(210, 120, 0), 1))
            painter.setBrush(QBrush(QColor(255, 235, 200)))
            painter.drawEllipse(QPointF(0, 0), s, s)
        else:                  # on-path node
            painter.setPen(QPen(QColor(30, 110, 220), 1))
            painter.setBrush(QBrush(QColor(255, 255, 255)))
            painter.drawRect(QRectF(-s, -s, 2 * s, 2 * s))

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            event.ignore()      # right-click: the context menu, never a drag
            return
        if (event.modifiers() & Qt.AltModifier) and self.canvas is not None:
            self.canvas.delete_node(self)           # Alt-click removes the node
            event.accept()
            return
        self._shift = bool(event.modifiers() & Qt.ShiftModifier)
        self._ctrl = bool(event.modifiers() & Qt.ControlModifier)
        self._drag_start = QPointF(self.pos())      # where the node started
        if self.canvas is not None:
            self.canvas.begin_node_snap(self)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        # read Shift and Ctrl from the live event --
        # QApplication.keyboardModifiers() is unreliable mid-drag (notably on
        # macOS).
        self._shift = bool(event.modifiers() & Qt.ShiftModifier)
        self._ctrl = bool(event.modifiers() & Qt.ControlModifier)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self._shift = self._ctrl = False
        self._drag_start = None
        if self.canvas is not None:
            self.canvas.end_node_snap()
        if self._dragged and self.canvas is not None:
            self._dragged = False
            # During the drag we skipped the (expensive) stitch re-fit; do it
            # once now that the node has landed so the holes are correct.
            self._sync_owner(recompute_holes=True)
            # a dimension attached to the edited shape follows its new corner
            sid = getattr(getattr(self.owner, "model", None), "shape_id", None)
            if sid is not None:
                self.canvas.update_dimensions(only={sid})
            self.canvas.commitRequested.emit()

    def _sync_owner(self, recompute_holes: bool) -> None:
        sync = self.owner.sync_from_model
        try:
            sync(recompute_holes=recompute_holes)
        except TypeError:
            sync()          # owners without a recompute_holes arg

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange and self.canvas is not None:
            mods = QApplication.keyboardModifiers()
            shift = self._shift or bool(mods & Qt.ShiftModifier)
            # Shift constrains the node's MOVEMENT to 0 / 45 / 90 degrees from
            # where the drag began -- the same ortho lock as the drawing tools,
            # so an endpoint can be dragged straight up into a vertical
            # position (the old lock was relative to the far neighbour, so a
            # node that started well off-axis could never reach vertical).
            if getattr(self.node, "is_ctrl", False):
                # tangent handles move freely (no osnap)
                if shift and self._drag_start is not None:
                    return self.canvas._apply_ortho(self._drag_start, value)
                return value
            # a node snaps as a point being drawn does; Ctrl: no snapping
            return self.canvas.snap_vertex(
                value, start=self._drag_start, shift=shift,
                free=self._ctrl or bool(mods & Qt.ControlModifier))
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._dragged = True
            self.node.setter(Vec2(self.pos().x(), self.pos().y()))
            # Skip the stitch re-fit on every mouse-move -- it is by far the
            # heaviest work and made node dragging sluggish. We refresh the
            # outline cheaply now and re-fit the holes once on release.
            self._sync_owner(recompute_holes=False)
        return super().itemChange(change, value)


class ResizeHandle(QGraphicsItem):
    """A constant-size box-resize grip on a shape's bounding box. ``grip`` is a
    (gx, gy) pair in {-1, 0, 1}: corners scale both axes, edge midpoints one.
    Dragging keeps the opposite corner/edge pinned in world space (Illustrator /
    Fusion style) and resizes the shape's width/height (or rx/ry)."""

    SIZE = 3.5  # pixels (ignores view transform)

    def __init__(self, grip, owner, canvas):
        super().__init__()
        self.grip = grip                 # (gx, gy)
        self.owner = owner
        self.canvas = canvas
        self._dragged = False
        self._drag_base = None           # (hx, hy) when the drag began
        self._drag_slot = False          # a slot when the drag began
        self.setFlags(
            QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemSendsGeometryChanges
            | QGraphicsItem.ItemIgnoresTransformations
        )
        self.setZValue(2100)
        gx, gy = grip
        if gx and gy:
            self.setCursor(Qt.SizeFDiagCursor if gx == gy else Qt.SizeBDiagCursor)
        elif gx:
            self.setCursor(Qt.SizeHorCursor)
        else:
            self.setCursor(Qt.SizeVerCursor)
        self.reposition()

    # world position of this grip on the current shape box
    def _grip_world(self):
        t = self.owner.model.transform
        ext = self.owner.resize_extents()
        if ext is None:
            return None
        hx, hy = ext
        cx, cy = self.owner.resize_center()
        gx, gy = self.grip
        return t.apply(Vec2(cx + gx * hx, cy + gy * hy))

    def reposition(self):
        w = self._grip_world()
        if w is not None:
            self._syncing = True
            self.setPos(w.x, w.y)
            self._syncing = False

    def boundingRect(self) -> QRectF:
        s = self.SIZE + 4
        return QRectF(-s, -s, 2 * s, 2 * s)

    def shape(self):
        p = QPainterPath()
        s = self.SIZE + 3
        p.addRect(QRectF(-s, -s, 2 * s, 2 * s))
        return p

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        s = self.SIZE
        painter.setPen(QPen(QColor(30, 110, 220), 1))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        painter.drawRect(QRectF(-s, -s, 2 * s, 2 * s))

    def mousePressEvent(self, event):
        # Drive the resize by hand (below) instead of Qt's ItemIsMovable move --
        # the default mouseMoveEvent also drags every *selected* item, which
        # would translate the shape we're resizing. Just grab the mouse here.
        if event.button() != Qt.LeftButton:
            # a right-click's release goes to the context menu: arming a
            # resize (and its snapping) here would leave it armed for good
            event.ignore()
            return
        self._dragged = False
        # the box the drag starts from: a locked aspect keeps its proportions
        self._drag_base = self.owner.resize_extents()
        from leathercad.shapes import is_slot
        self._drag_slot = is_slot(getattr(self.owner, "model", None))
        if self.canvas is not None:
            self.canvas._active_resize = self
            if self.canvas.perfect_fit_applies(self.owner):
                self.canvas.end_node_snap()      # Perfect fit sizes it instead
            else:
                self.canvas.begin_node_snap(self)
            if getattr(self.canvas, "_resize_group", None):
                self.canvas._begin_group_resize(self.owner)
        event.accept()

    def mouseMoveEvent(self, event):
        if self.canvas is None:
            return
        # Perfect fit sizes the shape itself, so a node it lands near
        # doesn't get a say; otherwise the grip snaps to other nodes
        perfect = self.canvas.perfect_fit_applies(self.owner)
        world = (event.scenePos() if perfect
                 else self.canvas.snap_node(event.scenePos()))
        self._dragged = True
        # Shift locks the aspect ratio (Photoshop-style); the persistent
        # canvas.aspect_lock toggle inverts what Shift does.
        shift = bool(event.modifiers() & Qt.ShiftModifier)
        lock = bool(getattr(self.canvas, "aspect_lock", False)) != shift
        self._apply_resize(Vec2(world.x(), world.y()), lock)
        # the grip sits on the box the shape actually took -- the cursor for
        # a free corner, but a circle's diagonal, an edge's middle, a locked
        # aspect or a Perfect fit size can't follow it everywhere
        self.reposition()
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_base = None
        if self.canvas is not None:
            self.canvas.end_node_snap()
            self.canvas._active_resize = None
        if self._dragged and self.canvas is not None:
            self._dragged = False
            # holes were skipped for a smooth drag -- recompute them now
            self.owner.sync_from_model()
            self.canvas.resize_handle_moved(self)
            if getattr(self.canvas, "_resize_group", None):
                self.canvas._end_group_resize()
            self.canvas.commitRequested.emit()
        event.accept()

    def _apply_resize(self, grip_world: Vec2, lock: bool = False) -> None:
        owner = self.owner
        ext = owner.resize_extents()
        if ext is None:
            return
        hx, hy = ext
        cx, cy = owner.resize_center()
        t = owner.model.transform
        gx, gy = self.grip
        anchor_local = Vec2(cx - gx * hx, cy - gy * hy)   # opposite corner/edge
        anchor_world = t.apply(anchor_local)              # stays fixed
        g_local = t.inverse_apply(grip_world)
        hx_new = abs(g_local.x - anchor_local.x) / 2.0 if gx else hx
        hy_new = abs(g_local.y - anchor_local.y) / 2.0 if gy else hy
        # A locked aspect keeps the proportions the piece had when the drag
        # began -- not the ones it has now. With Perfect fit on, each side
        # is rounded to whole stitches as it goes, and a ratio re-read from
        # the rounded box after every move wandered off: a 2:1 piece dragged
        # out and back came back 78 x 54, and an edge grip never moved the
        # other side at all (each small step of it rounded away). Called
        # without a press (as the tests do), the box it has now.
        bx, by = self._drag_base or (hx, hy)
        if lock and bx > 1e-9 and by > 1e-9:
            # A corner follows whichever axis moved more; an edge grip
            # scales the free axis to match.
            if gx and gy:
                s = max(hx_new / bx, hy_new / by)
            elif gx:
                s = hx_new / bx
            else:
                s = hy_new / by
            hx_new, hy_new = bx * s, by * s
        from leathercad.shapes import Circle, is_slot
        # A slot keeps its round ends, its radius half its short side however
        # it's pulled (it kept the radius it was drawn with: pulled fatter it
        # turned into a rounded rectangle, and stayed one). Whether it is one
        # is read as the drag begins, so a rounded rectangle pulled through
        # half its short side keeps its own corners. Called without a press
        # (as the tests do), whether it is one now.
        slot = (self._drag_slot if self._drag_base is not None
                else is_slot(owner.model))
        if isinstance(owner.model, Circle):
            # A circle stays round, so a grip asks for ONE radius: an edge
            # grip its own axis, a corner grip the point on the box's
            # diagonal nearest the cursor -- the same answer however the
            # last move went. (Taking whichever axis had moved more from the
            # current radius flipped between the two on alternate moves, so
            # the circle flashed between two sizes as it was dragged.)
            if gx and gy:
                r = (hx_new + hy_new) / 2.0
            else:
                r = hx_new if gx else hy_new
            hx_new = hy_new = r
        hx_new = max(0.5, hx_new)
        hy_new = max(0.5, hy_new)
        fit = (self.canvas.perfect_fit_snap(owner, hx_new, hy_new, self.grip,
                                            lock=lock, slot=slot)
               if self.canvas is not None else None)
        if fit is not None:
            # Perfect fit: the nearest size at which every stitch gap is the
            # pitch -- a rounded rectangle's corners snap to a perfect radius
            hx_new, hy_new = fit.hx, fit.hy
            if fit.corner_radius is not None:
                owner.model.corner_radius = fit.corner_radius
        owner.set_resize_extents(hx_new, hy_new)
        if slot and fit is None:
            m = owner.model
            m.corner_radius = min(m.width, m.height) / 2.0
        # Keep the anchor (opposite corner) pinned. Pin against the box the
        # owner ACTUALLY produced -- an owner like text re-bakes uniformly to
        # different extents and a shifted centre, so using the requested values
        # would let the anchor drift (text appeared to scale from its middle).
        # For shapes the realized box equals the request, so this is a no-op.
        ext2 = owner.resize_extents() or (hx_new, hy_new)
        hx_a, hy_a = ext2
        cx2, cy2 = owner.resize_center()
        anchor_new = Vec2(cx2 - gx * hx_a, cy2 - gy * hy_a)
        o = anchor_world - t.apply_dir(anchor_new)
        t.x, t.y = o.x, o.y
        owner.sync_from_model(recompute_holes=False)   # smooth: holes on release
        if self.canvas is not None:
            self.canvas.resize_handle_moved(self)


def _glyph_path(text, family, size_mm, bold=False, italic=False, tracking=0.0,
                simplify=True):
    """Build the glyph outline for ``text`` and return ``(path, scale)``.

    With ``simplify`` (the default) the sub-shapes are unioned via
    ``QPainterPath.simplified()`` so stroking shows no internal seams -- but that
    also flattens the curves. Pass ``simplify=False`` to keep the raw cubic
    beziers (used by the bezier-outline export). ``scale`` converts font-point
    units to mm so the cap height comes out ``size_mm``. Always uses an explicit
    BUNDLED family (never a bare ``QFont()``, which on macOS resolves to the
    system UI font whose glyphs decompose into garbled vectors)."""
    from PySide6.QtGui import (QFont, QPainterPath, QFontMetricsF,
                               QFontDatabase)
    from . import fonts
    fam = family or fonts.default_family()
    if fam not in QFontDatabase.families():
        # a legacy sentinel ("Sans") or a font missing on this machine would
        # otherwise resolve to the OS system font -> garbled outlines; use the
        # bundled default instead.
        fam = fonts.default_family()
    font = QFont(fam)                    # explicit family: clean outlines
    # Never let Qt substitute a fallback font for missing glyphs -- on macOS the
    # fallback is the system UI font whose outlines are the garbled-vector source
    # this rework exists to avoid. Unsupported characters draw a .notdef box.
    font.setStyleStrategy(QFont.NoFontMerging)
    font.setStyleHint(QFont.SansSerif)
    font.setBold(bool(bold))
    font.setItalic(bool(italic))
    if tracking:                         # percent of em; 100 == normal
        font.setLetterSpacing(QFont.PercentageSpacing, 100.0 + float(tracking))
    font.setPointSizeF(100.0)
    fm = QFontMetricsF(font)
    cap = fm.capHeight() or fm.ascent() or 100.0
    scale = size_mm / cap
    path = QPainterPath()
    path.addText(0.0, 0.0, font, text or "")
    if simplify:
        # Union overlapping glyph sub-shapes so stroking shows no internal seams.
        path = path.simplified()
    return path, scale


def _flatten_cubic(out, p0, c1, c2, p3, flat):
    """Adaptively subdivide a cubic bezier (mm points) to chord flatness ``flat``,
    appending the intermediate + end points to ``out`` (``p0`` assumed already in
    ``out``)."""
    # distance of the control points from the p0->p3 chord
    ax, ay = p3[0] - p0[0], p3[1] - p0[1]
    d1 = abs((c1[0] - p3[0]) * ay - (c1[1] - p3[1]) * ax)
    d2 = abs((c2[0] - p3[0]) * ay - (c2[1] - p3[1]) * ax)
    if (d1 + d2) ** 2 <= flat * flat * (ax * ax + ay * ay) or flat <= 0:
        out.append(p3)
        return
    # de Casteljau split at t=0.5
    ab = ((p0[0] + c1[0]) / 2, (p0[1] + c1[1]) / 2)
    bc = ((c1[0] + c2[0]) / 2, (c1[1] + c2[1]) / 2)
    cd = ((c2[0] + p3[0]) / 2, (c2[1] + p3[1]) / 2)
    abc = ((ab[0] + bc[0]) / 2, (ab[1] + bc[1]) / 2)
    bcd = ((bc[0] + cd[0]) / 2, (bc[1] + cd[1]) / 2)
    m = ((abc[0] + bcd[0]) / 2, (abc[1] + bcd[1]) / 2)
    _flatten_cubic(out, p0, ab, abc, m, flat)
    _flatten_cubic(out, m, bcd, cd, p3, flat)


def bake_text_contours(text, family, size_mm, bold=False, italic=False,
                       tracking=0.0):
    """Convert a string into glyph outline contours (local mm, y-up), scaled so
    the cap height is ``size_mm``. Done here (Qt layer) so the engine stays
    Qt-free; the result is stored as plain polylines on the text model.

    ``_glyph_path`` unions the sub-shapes with ``simplified()``, which already
    flattens curves to line segments at the 100 pt build resolution (smooth at
    every practical size). The cubic branch below is a defensive fallback that
    flattens at ``~size_mm/40`` should any curve survive."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPainterPath
    path, scale = _glyph_path(text, family, size_mm, bold, italic, tracking)
    flat = max(1e-3, size_mm / 40.0)     # chord flatness in mm

    def mm(x, y):                        # font units (y-down) -> mm (y-up)
        return (x * scale, -y * scale)

    contours = []
    cur = None
    i = 0
    n = path.elementCount()
    while i < n:
        el = path.elementAt(i)
        if el.type == QPainterPath.MoveToElement:
            if cur and len(cur) >= 2:
                contours.append([Vec2(x, y) for x, y in cur])
            cur = [mm(el.x, el.y)]
            i += 1
        elif el.type == QPainterPath.LineToElement:
            cur.append(mm(el.x, el.y))
            i += 1
        elif el.type == QPainterPath.CurveToElement:
            # cubic: this element is control1, next two are control2 + endpoint
            c1 = mm(el.x, el.y)
            c2 = mm(path.elementAt(i + 1).x, path.elementAt(i + 1).y)
            p3 = mm(path.elementAt(i + 2).x, path.elementAt(i + 2).y)
            _flatten_cubic(cur, cur[-1], c1, c2, p3, flat)
            i += 3
        else:
            i += 1
    if cur and len(cur) >= 2:
        contours.append([Vec2(x, y) for x, y in cur])
    return contours


def text_bezier_contours(text, family, size_mm, bold=False, italic=False,
                         tracking=0.0):
    """The glyph outline as BEZIER contours (element lists), in local mm y-up.

    Each contour is a list of tuples: ``("M", x, y)``, ``("L", x, y)`` or
    ``("C", c1x, c1y, c2x, c2y, x, y)``. Used by break-apart to build editable
    node paths that preserve curves; the flat ``bake_text_contours`` output is
    what the model stores for export."""
    from PySide6.QtGui import QPainterPath
    path, scale = _glyph_path(text, family, size_mm, bold, italic, tracking,
                              simplify=False)

    def mm(x, y):
        return (x * scale, -y * scale)

    contours = []
    cur = None
    i = 0
    n = path.elementCount()
    while i < n:
        el = path.elementAt(i)
        if el.type == QPainterPath.MoveToElement:
            if cur:
                contours.append(cur)
            x, y = mm(el.x, el.y)
            cur = [("M", x, y)]
            i += 1
        elif el.type == QPainterPath.LineToElement:
            x, y = mm(el.x, el.y)
            cur.append(("L", x, y))
            i += 1
        elif el.type == QPainterPath.CurveToElement:
            c1x, c1y = mm(el.x, el.y)
            c2x, c2y = mm(path.elementAt(i + 1).x, path.elementAt(i + 1).y)
            px, py = mm(path.elementAt(i + 2).x, path.elementAt(i + 2).y)
            cur.append(("C", c1x, c1y, c2x, c2y, px, py))
            i += 3
        else:
            i += 1
    if cur:
        contours.append(cur)
    return contours


class TextItem(QGraphicsItem):
    """Engrave lettering: renders the baked glyph contours; movable/selectable."""

    def __init__(self, model, canvas=None):
        super().__init__()
        self.model = model
        self.canvas = canvas
        self.setFlags(
            QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemSendsGeometryChanges
        )
        self.setZValue(30)
        self._snap_offsets = [Vec2(0.0, 0.0)]     # replaced by bbox nodes in sync
        self._resize_base = None    # (baseline contours, baseline size) mid-drag
        self._needs_rebake = False  # a crisp re-bake is owed on the next full sync
        self.sync_from_model()

    def sync_from_model(self, recompute_holes=True):
        # ``recompute_holes`` is accepted for parity with ShapeItem so the shared
        # resize-handle system can call it; text has no holes, so it is ignored.
        # A full sync (the default, e.g. on resize-drag release) is where we pay
        # for one crisp re-bake -- during the drag we only cheaply scaled a
        # captured baseline, which is what stops the outlines strobing.
        if recompute_holes and self._needs_rebake:
            self._rebake()
            self._needs_rebake = False
            self._resize_base = None
        self.prepareGeometryChange()
        t = self.model.transform
        self._path = QPainterPath()
        for c in self.model.contours:
            if len(c) < 2:
                continue
            # orient through rotation + mirror (pre-translation), exactly like
            # ShapeItem, so the drawn glyphs compose with setPos() to match
            # world_contours()/export -- otherwise rotate/mirror do nothing on
            # screen while still affecting the laser output.
            o = [t.apply_dir(p) for p in c]
            self._path.moveTo(o[0].x, o[0].y)
            for p in o[1:]:
                self._path.lineTo(p.x, p.y)
            self._path.closeSubpath()
        self._color = QColor(self.canvas.layer_color(self.model.layer)
                             if self.canvas else "#888888")
        # Bounding-box snap points (4 corners, 4 edge midpoints, centre) so text
        # snaps BY a meaningful handle and is a snap TARGET for other objects --
        # not just the invisible baseline origin. Local (pre-orientation) points,
        # oriented through the transform exactly like ShapeItem's snap nodes.
        self._snap_typed_local = self._bbox_snap_nodes()
        node_locals = [p for p, _k in self._snap_typed_local]
        self._snap_local = node_locals
        self._snap_offsets = ([t.apply_dir(p) for p in node_locals]
                              or [Vec2(0.0, 0.0)])
        self._snap_offset_kinds = [k for _p, k in self._snap_typed_local]
        self.setPos(t.x, t.y)
        self.setOpacity(max(0.05, min(1.0, self.model.opacity)))
        r = self._path.boundingRect()
        self._brect = r.adjusted(-2, -2, 2, 2)
        self.update()

    def _bbox_snap_nodes(self):
        """``[(local_point, kind), ...]`` for the glyph bounding box: corners
        ('end'), edge midpoints ('mid') and centre ('center')."""
        box = self._local_bbox()
        if box is None:
            return []
        minx, miny, maxx, maxy = box
        cx, cy = (minx + maxx) / 2.0, (miny + maxy) / 2.0
        return [
            (Vec2(minx, miny), "end"), (Vec2(maxx, miny), "end"),
            (Vec2(maxx, maxy), "end"), (Vec2(minx, maxy), "end"),
            (Vec2(cx, miny), "mid"), (Vec2(maxx, cy), "mid"),
            (Vec2(cx, maxy), "mid"), (Vec2(minx, cy), "mid"),
            (Vec2(cx, cy), "center"),
        ]

    def world_snap_nodes(self):
        t = self.model.transform
        return [t.apply(p) for p in getattr(self, "_snap_local", [])]

    def world_snap_nodes_typed(self):
        t = self.model.transform
        return [(t.apply(p), kind)
                for p, kind in getattr(self, "_snap_typed_local", [])]

    def boundingRect(self):
        return self._brect

    def shape(self):
        st = QPainterPathStroker()
        st.setWidth(2.0 * hit_half_width(self.canvas))
        return st.createStroke(self._path)

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        sel = self.isSelected()
        pen = QPen(QColor(30, 140, 255) if sel else self._color)
        pen.setCosmetic(True)
        pen.setWidthF(self.canvas.outline_width(sel) if self.canvas else 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._path)

    @property
    def hole_count(self):
        return 0

    # -- box resize (drag-handle) support ------------------------------
    # Text plugs into the shared ResizeHandle/RotateHandle system: a corner drag
    # RE-BAKES the glyphs at the new cap height (crisp), not a cheap path scale.
    def _local_bbox(self):
        """(minx, miny, maxx, maxy) of the baked local contours, or None."""
        pts = [p for c in self.model.contours for p in c]
        if not pts:
            return None
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def resize_extents(self):
        """Local half-extents (hx, hy) of the glyph bounding box, or None."""
        box = self._local_bbox()
        if box is None:
            return None
        minx, miny, maxx, maxy = box
        return (maxx - minx) / 2.0, (maxy - miny) / 2.0

    def resize_center(self):
        """The local point the box grips are measured from. Text is baseline/left
        anchored (NOT origin-centred), so this must be the true bbox centre or the
        grips float off the glyphs."""
        box = self._local_bbox()
        if box is None:
            return 0.0, 0.0
        minx, miny, maxx, maxy = box
        return (minx + maxx) / 2.0, (miny + maxy) / 2.0

    def pivot_center(self):
        return self.resize_center()

    def set_resize_extents(self, hx: float, hy: float) -> None:
        """Decision D: RE-BAKE the lettering at the new cap height instead of
        scaling the flat contours. A font scales UNIFORMLY, so pick the uniform
        factor from whichever grip axis the user actually pulled (the one whose
        requested half-extent changed most) -- so any corner/edge handle resizes
        the text and it keeps its aspect. ``_apply_resize`` re-reads the realized
        box afterwards to keep the opposite corner pinned to the pull."""
        box = self._local_bbox()
        if box is None:
            return
        minx, miny, maxx, maxy = box
        w, h = maxx - minx, maxy - miny
        if w < 1e-9 or h < 1e-9:
            return
        # Capture the glyphs AND their box ONCE at drag start; the live preview is
        # then a cheap linear scale of that fixed baseline instead of a per-frame
        # re-bake (re-baking every mouse-move is what made the outlines strobe).
        if self._resize_base is None:
            self._resize_base = (
                [[Vec2(p.x, p.y) for p in c] for c in self.model.contours],
                self.model.size, w, h)
        base_contours, base_size, base_w, base_h = self._resize_base
        # Pick the scale against the FIXED baseline box, never the current
        # (already-scaled) one -- otherwise the dominant axis flips every frame
        # and the size oscillates (the jitter/double-vision on a plain text drag).
        sx = (2.0 * hx) / base_w
        sy = (2.0 * hy) / base_h
        s = sx if abs(sx - 1.0) >= abs(sy - 1.0) else sy   # dominant pulled axis
        self.model.size = max(0.5, base_size * s)
        k = self.model.size / base_size if base_size > 1e-9 else 1.0
        # Scale about the local origin -- exactly how a real re-bake grows the
        # glyphs from the pen baseline -- so the crisp re-bake owed on release
        # reproduces the same outline and the box does not jump.
        self.model.contours = [[Vec2(p.x * k, p.y * k) for p in c]
                               for c in base_contours]
        self._needs_rebake = True

    def _rebake(self) -> None:
        """Rebuild the model's stored contours from its text/font/size/style."""
        m = self.model
        m.contours = bake_text_contours(m.text, m.font_family, m.size,
                                        bold=m.bold, italic=m.italic,
                                        tracking=m.tracking)

    def mousePressEvent(self, event):
        if self.canvas is not None:
            if not self.canvas.press_select(self, event):   # locked layer
                event.ignore()
                return
            # only a left press starts a move: a right-click's release goes to
            # the context menu, so a drag armed here would never be ended
            if event.button() == Qt.LeftButton:
                self.canvas.begin_move_snap(self, event.scenePos())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.canvas is not None:
            self.canvas.end_move_snap()
            self.canvas.reassert_group_selection(self)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange and self.canvas is not None:
            return self.canvas.snap_move(self, value)
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.model.transform.x = self.pos().x()
            self.model.transform.y = self.pos().y()
            if self.canvas is not None:
                self.canvas.item_moved(self)
        elif change == QGraphicsItem.ItemSelectedHasChanged:
            if self.canvas is not None:
                self.canvas.selection_changed(self, bool(value))
        return super().itemChange(change, value)


class DimensionItem(QGraphicsItem):
    """A linear dimension annotation: extension lines, an offset dimension line
    with arrowheads, and the measured length as constant-size text. Selectable
    and deletable; never exported (it's an annotation)."""

    def __init__(self, dim, canvas=None):
        super().__init__()
        self.dim = dim
        self.canvas = canvas
        self.setFlags(QGraphicsItem.ItemIsSelectable)
        self.setZValue(40)
        self._label = QGraphicsSimpleTextItem(self)
        self._label.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        f = QFont()
        f.setPointSizeF(9.0)
        self._label.setFont(f)
        self.sync_from_model()

    def sync_from_model(self):
        self.prepareGeometryChange()
        a, b = self.dim.line_points()
        self._a, self._b = QPointF(a.x, a.y), QPointF(b.x, b.y)
        self._p1 = QPointF(self.dim.p1.x, self.dim.p1.y)
        self._p2 = QPointF(self.dim.p2.x, self.dim.p2.y)
        from . import units
        self._label.setText(self.dim.label(units.current()))
        self._label.setBrush(QColor(70, 70, 70))
        # anchor the label at the dim-line midpoint (constant screen size)
        br = self._label.boundingRect()
        self._label.setPos((a.x + b.x) / 2.0 - br.width() / 2.0 * 0,
                           (a.y + b.y) / 2.0)
        xs = [a.x, b.x, self.dim.p1.x, self.dim.p2.x]
        ys = [a.y, b.y, self.dim.p1.y, self.dim.p2.y]
        self._brect = QRectF(min(xs) - 6, min(ys) - 6,
                             max(xs) - min(xs) + 12, max(ys) - min(ys) + 12)
        self.update()

    def boundingRect(self):
        return self._brect

    def shape(self):
        return _outline_hit_shape(QPolygonF([self._a, self._b]), closed=False,
                                  half=hit_half_width(self.canvas))

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(30, 140, 255) if self.isSelected() else QColor(120, 120, 130))
        pen.setCosmetic(True)
        base = self.canvas.line_width if self.canvas else 1.0
        pen.setWidthF(base + (0.5 if self.isSelected() else 0.0))
        painter.setPen(pen)
        if getattr(self.dim, "measure", "linear") == "radius":
            # a leader from the centre out to the arc, arrow at the arc, and
            # a small cross on the centre
            painter.drawLine(self._p1, self._p2)
            self._arrow(painter, self._p2, self._p1)
            c = self._p1
            painter.drawLine(QPointF(c.x() - 1.5, c.y()), QPointF(c.x() + 1.5, c.y()))
            painter.drawLine(QPointF(c.x(), c.y() - 1.5), QPointF(c.x(), c.y() + 1.5))
            return
        painter.drawLine(self._p1, self._a)      # extension lines
        painter.drawLine(self._p2, self._b)
        painter.drawLine(self._a, self._b)       # dimension line
        self._arrow(painter, self._a, self._b)
        self._arrow(painter, self._b, self._a)

    def _arrow(self, painter, tip, tail):
        import math
        ang = math.atan2(tail.y() - tip.y(), tail.x() - tip.x())
        s = 2.4
        for da in (0.42, -0.42):
            painter.drawLine(tip, QPointF(tip.x() + s * math.cos(ang + da),
                                          tip.y() + s * math.sin(ang + da)))

    @property
    def hole_count(self):
        return 0

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemSelectedHasChanged and self.canvas is not None:
            self.canvas.selection_changed(self, bool(value))
        return super().itemChange(change, value)


class HoleItem(QGraphicsItem):
    """One individual (ungrouped) stitch hole: selectable, movable, deletable."""

    def __init__(self, hole: LooseHole, canvas=None):
        super().__init__()
        self.hole = hole
        self.canvas = canvas
        self.setFlags(
            QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemSendsGeometryChanges
        )
        self.setZValue(50)
        # A hole snaps by its single centre, exactly like a circle's centre.
        self._snap_offsets = [Vec2(0.0, 0.0)]
        self._snap_offset_kinds = ["center"]
        self._center_snap_priority = True
        self.sync_from_model()

    def sync_from_model(self):
        self.prepareGeometryChange()
        self._geom_cache = None
        self.setPos(self.hole.point.x, self.hole.point.y)
        self.update()

    def _geom(self):
        """(diameter, bounding rect, hit path) -- built once per diameter.
        Qt asks thousands of loose holes for their rect on every repaint and
        rubber-band move; constructing it each time was most of that cost."""
        d = self.hole.hole_diameter
        # a generous hit area so a small hole is easy to click -- 1.6 mm round
        # at the usual zoom, but no more than HIT_PX beyond the hole itself
        # once zoomed in, where it hid whatever ran close by. The rect stays
        # the largest it can be, so a zoom never has to re-index the item.
        r_max = max(1.6, d)
        zoom = float(getattr(self.canvas, "_zoom", 0.0) or 0.0)
        r = min(r_max, d / 2.0 + HIT_PX / zoom) if zoom > 1e-9 else r_max
        g = getattr(self, "_geom_cache", None)
        if g is None or g[0] != (d, r):
            p = QPainterPath()
            p.addEllipse(QPointF(0, 0), r, r)
            g = ((d, r), QRectF(-r_max - 1.0, -r_max - 1.0, 2 * r_max + 2.0,
                                2 * r_max + 2.0), p)
            self._geom_cache = g
        return g

    def boundingRect(self):
        return self._geom()[1]

    def shape(self):
        return self._geom()[2]

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        color = (self.canvas.layer_color(self.hole.layer)
                 if self.canvas else "#0066ff")
        pen = QPen(QColor(30, 140, 255) if self.isSelected() else QColor(color))
        pen.setCosmetic(True)
        pen.setWidthF(1.6 if self.isSelected() else 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        h = self.hole
        # draw the actual hole geometry, centred at the item origin
        centred = Hole(Vec2(0.0, 0.0), h.tangent)
        _draw_holes(painter, [centred], h.hole_style, h.hole_diameter,
                    h.slit_length, h.slit_angle)
        if self.isSelected():
            painter.setPen(QPen(QColor(30, 140, 255), 0, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            r = max(1.6, h.hole_diameter) + 0.6
            painter.drawEllipse(QPointF(0, 0), r, r)

    def mousePressEvent(self, event):
        if self.canvas is not None:
            if not self.canvas.press_select(self, event):   # locked layer
                event.ignore()
                return
            # only a left press starts a move: a right-click's release goes to
            # the context menu, so a drag armed here would never be ended
            if event.button() == Qt.LeftButton:
                self.canvas.begin_move_snap(self, event.scenePos())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.canvas is not None:
            self.canvas.end_move_snap()
            self.canvas.reassert_group_selection(self)

    def itemChange(self, change, value):
        # Magnetic centre snapping while dragging; free otherwise.
        if change == QGraphicsItem.ItemPositionChange and self.canvas is not None:
            return self.canvas.snap_move(self, value)
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.hole.point = Vec2(self.pos().x(), self.pos().y())
            if self.canvas is not None:
                self.canvas.item_moved(self)
        elif change == QGraphicsItem.ItemSelectedHasChanged:
            if self.canvas is not None:
                self.canvas.selection_changed(self, bool(value))
        return super().itemChange(change, value)

    @property
    def hole_count(self):
        return 1


class ShapeItem(QGraphicsItem):
    """Renders a model ``Shape`` (outline + stitch holes)."""

    def __init__(self, shape: Shape, canvas=None):
        super().__init__()
        self.model = shape
        self.canvas = canvas
        self._outline: QPolygonF = QPolygonF()
        # ... and as curves, for a shape with arcs or round: drawn round at
        # any zoom (None: the polyline is the outline)
        self._curve: Optional[QPainterPath] = None
        self._skipped = QPainterPath()
        self._holes: Optional[StitchResult] = None
        self._holes_path: Optional[QPainterPath] = None
        self._holes_pts: Optional[QPolygonF] = None
        self._holes_size_mm = 1.0
        self._brect = QRectF()
        self._color = QColor("#ff0000")
        self._world_outline_cache = None      # cached world-space outline (snap)
        self._world_outline_key = None
        self._geom_path = None       # the Path the outline / snap nodes came from
        self._geom_key = None        # (rotation, mirror) they were oriented by
        self._hit_shape = None       # stroked hit band, built on first hit test
        self._outline_lod = None     # simplified outline for zoomed-out paints
        self._closed = True
        self._dot = None             # where it sits, if it has no size
        self.setFlags(
            QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.sync_from_model()

    # -- model sync -----------------------------------------------------
    def sync_from_model(self, recompute_holes: bool = True) -> None:
        """Rebuild geometry + holes from the model and reposition.

        ``recompute_holes=False`` skips the (expensive) stitch fit -- used
        during a live resize drag so the outline stays smooth; the holes are
        recomputed once when the drag ends."""
        self.prepareGeometryChange()
        t = self.model.transform
        path = self.model.local_path()
        # The geometry half -- flattening, orienting, snap nodes, hit band --
        # only when the outline or its orientation changed. The model caches
        # its Path, so the same object coming back means nothing moved; a
        # stitch edit, a layer tick, a keep-out pass or an undo that put the
        # same piece back then skips straight to the stitching below.
        gkey = (round(t.rotation, 9), bool(t.mirror_x))
        if path is not self._geom_path or gkey != self._geom_key:
            # oriented (rotation+mirror), pre-translation -- matches Transform.apply
            local = path.flatten()
            oriented = [t.apply_dir(p) for p in local]
            self._outline = _qpoly(oriented)
            self._curve = _smooth_outline(self.model, path)
            self._closed = path.closed
            self._hit_shape = None
            self._outline_lod = None
            dot = no_size_point(self._outline)
            if not local:
                # every edge had no length, so the path dropped them all and
                # left no outline at all: it sits where its own points are
                # (a line's two ends in one place), or at its origin
                own = (getattr(self.model, "points", None)
                       or getattr(self.model, "nodes", None) or [])
                dot = no_size_point(
                    _qpoly([t.apply_dir(p) for p in own]) if own
                    else QPolygonF([QPointF(0.0, 0.0)]))
            if (dot is None) != (self._dot is None):
                from leathercad.shapes import PathShape, EditablePath
                line = isinstance(self.model, (PathShape, EditablePath))
                self.setToolTip("" if dot is None else (
                    ("A line with no length" if line
                     else "A shape with no size")
                    + ": nothing to cut. Select it and press Delete."))
            self._dot = dot
            # snap targets from REAL geometry (Fusion / LightBurn style):
            # endpoints, edge/arc midpoints, arc & shape centres and circle
            # quadrants -- not bounding-box corners, which don't sit on a
            # rounded / round outline.
            self._snap_typed_local = self._geometry_snap_nodes(path, local)
            node_locals = [p for p, _k in self._snap_typed_local]
            self._snap_local = node_locals
            self._snap_offsets = [t.apply_dir(p) for p in node_locals]
            self._snap_offset_kinds = [k for _p, k in self._snap_typed_local]
            # For a circle / ellipse the meaningful anchor is the centre (Fusion
            # / LightBurn lock a circle by its centre); its quadrants otherwise
            # steal the snap.  Flag it so the canvas prefers the centre while
            # dragging.
            from leathercad.shapes import Circle, Ellipse
            self._center_snap_priority = isinstance(self.model, (Circle, Ellipse))
            self._geom_path = path
            self._geom_key = gkey
        # the edges that aren't sewn, for a dotted marker over them
        self._skipped = QPainterPath()
        mask = getattr(self.model, "stitch_edges", None)
        st0 = self.model.stitch
        if (mask is not None and len(mask) == len(path.segments)
                and st0 is not None and st0.enabled and not all(mask)):
            skipped = QPainterPath()
            for flag, seg in zip(mask, path.segments):
                if flag:
                    continue
                a = seg.start()
                skipped.moveTo(a.x, a.y)
                _segment_to(skipped, seg)       # (an arc as an arc)
            self._skipped = _orientation(t).map(skipped)

        self._hole_locals = []          # local stitch-hole centres (set below)

        self._holes = None
        self._keep_used = ()            # the keep-outs this fit was made for
        st = self.model.stitch
        if self.model.baked_holes:
            # grouped/baked holes: local coords, oriented into pre-translation
            self._hole_locals = [Vec2(h.point.x, h.point.y)
                                 for h in self.model.baked_holes]
            oriented = [Hole(t.apply_dir(h.point), t.apply_dir(h.tangent))
                        for h in self.model.baked_holes]
            self._holes = StitchResult(holes=oriented)
        elif st is not None and st.enabled and recompute_holes:
            # from the true lines/arcs: exact inset, holes on the real arcs
            keep = None
            if self.canvas is not None:
                from leathercad.hardware import keepouts_for_shape
                keep = keepouts_for_shape(self.model, self.canvas.doc) or None
            self._keep_used = tuple(keep or ())
            res = stitch_shape_path(path, st,
                                    getattr(self.model, "stitch_edges", None),
                                    keep)
            self._hole_locals = [Vec2(h.point.x, h.point.y) for h in res.holes]
            # orient holes into the pre-translation frame
            oriented_holes = [Hole(t.apply_dir(h.point), t.apply_dir(h.tangent))
                              for h in res.holes]
            res.holes = oriented_holes
            self._holes = res

        # pre-batch the holes into one path (and their centres into one polygon
        # for the zoomed-out dot LOD) so paint() is a single draw call
        if self._holes and self._holes.count:
            style = st.hole_style if st else "round"
            if style in ("slit", "diamond"):
                # a mirrored piece reverses the slant sense, or its slits won't
                # register with the front (round holes are unaffected)
                from leathercad.holes import mirrored_slit_angle
                ang = mirrored_slit_angle(st.slit_angle,
                                          self.model.transform.mirror_x)
                self._holes_path = _holes_to_path(
                    self._holes.holes, style, 0.0,
                    st.slit_length, ang)
                self._holes_size_mm = st.slit_length
            else:
                self._holes_path = _holes_to_path(
                    self._holes.holes, "round",
                    st.hole_diameter if st else 1.0, 0.0, 0.0)
                self._holes_size_mm = st.hole_diameter if st else 1.0
            self._holes_pts = QPolygonF(
                [QPointF(h.point.x, h.point.y) for h in self._holes.holes])
        else:
            self._holes_path = None
            self._holes_pts = None

        if self.canvas is not None:
            self._color = QColor(self.canvas.layer_color(self.model.layer))
        self.setPos(t.x, t.y)
        self.setOpacity(max(0.05, min(1.0, self.model.opacity)))
        self._recompute_bounds()
        if self.canvas is not None and hasattr(self.canvas, "_set_cache_mode"):
            self.canvas._set_cache_mode(self)   # grown past the cache cap?
        self.update()

    def content_rect(self) -> QRectF:
        """The drawing itself in item coordinates -- outline, holes and the
        keep-out ring -- without the zoom-dependent stroke pad of
        ``boundingRect``; what 'fit to content' measures."""
        r = self._outline.boundingRect()
        if self._dot is not None:
            # no size: where its mark is (an outline with no points at all
            # measures as a box at the item's origin, not where it sits)
            r = QRectF(self._dot, self._dot)
        elif self._curve is not None:          # (a hair beyond the sides)
            r = r.united(self._curve.boundingRect())
        holes = getattr(self, "_holes_path", None)
        if holes is not None:
            # an outset puts the holes outside the outline (round a slot): a
            # cached item is cut off at its rect, so they must be in it
            r = r.united(holes.boundingRect())
        pad = 2.0
        if self._holes:
            pad += max(1.0, (self.model.stitch.hole_diameter
                             if self.model.stitch else 1.0))
        r_keep = float(getattr(self.model, "keepout", 0.0) or 0.0)
        if r_keep > 0:                  # the dashed keep-out ring, about (0, 0)
            r = r.united(QRectF(-r_keep, -r_keep, 2 * r_keep, 2 * r_keep))
        return r.adjusted(-pad, -pad, pad, pad)

    def _recompute_bounds(self) -> None:
        # the strokes are cosmetic (pixels), so zoomed out they are wide in
        # mm; a device-cached item is cut off at its rect, so allow for the
        # thickest one at the current zoom (refresh_pad keeps this current)
        self._stroke_pad = self._stroke_pad_mm()
        pad = self._stroke_pad
        self._brect = self.content_rect().adjusted(-pad, -pad, pad, pad)

    def _stroke_pad_mm(self) -> float:
        c = self.canvas
        if c is None:
            return 1.0
        zoom = max(float(getattr(c, "_zoom", 1.0)), 1e-6)
        widest = c.outline_width(True) + 1.5      # the unsewn-edge dots
        if self._dot is not None:                 # the mark of no size
            widest = max(widest, 2.0 * DOT_PX + c.outline_width(True))
        return (widest / 2.0 + 2.0) / zoom

    def refresh_pad(self) -> None:
        """Re-pad the bounding rect when the zoom changed enough that the
        cosmetic stroke no longer fits in it (called on every zoom)."""
        need = self._stroke_pad_mm()
        have = getattr(self, "_stroke_pad", None)
        if have is None or abs(need - have) > 0.25 * max(need, have, 0.5):
            self.prepareGeometryChange()
            self._recompute_bounds()

    # -- QGraphicsItem interface ---------------------------------------
    def boundingRect(self) -> QRectF:
        return self._brect

    def shape(self):
        # Only the outline is clickable (not the filled interior). Open paths
        # (lines, construction lines) get a straight band, not a closed sliver.
        # Stroked once per outline: a rubber band asks every item for this on
        # every mouse move.
        half = hit_half_width(self.canvas)
        dot = self._dot
        if dot is not None:
            # no size: no band to stroke -- its mark is what's picked, by a
            # click or a box, as wide on screen as it is drawn
            zoom = float(getattr(self.canvas, "_zoom", 0.0) or 0.0)
            half = max(half, DOT_PX / zoom if zoom > 1e-9 else 0.0)
        if self._hit_shape is None or getattr(self, "_hit_half", None) != half:
            if dot is not None:
                self._hit_shape = QPainterPath()
                self._hit_shape.addEllipse(dot, half, half)
            else:
                self._hit_shape = _outline_hit_shape(
                    self._outline, closed=getattr(self, "_closed", True),
                    half=half)
            self._hit_half = half          # rebuilt when a zoom changes it
        return self._hit_shape

    # -- the piece's own holes are part of it, for a click ------------------
    def _hole_size(self) -> float:
        """A hole's drawn size (mm): a round hole's diameter, a slit's or
        diamond's length."""
        st = self.model.stitch
        if st is None:
            return 1.0
        if st.hole_style in ("slit", "diamond"):
            return float(st.slit_length)
        return float(st.hole_diameter)

    def _hole_pick_radius(self) -> float:
        # as for a loose hole (HoleItem._geom): 1.6 mm round at the usual
        # zoom, no more than HIT_PX past the hole once zoomed in
        d = self._hole_size()
        zoom = float(getattr(self.canvas, "_zoom", 0.0) or 0.0)
        r_max = max(1.6, d)
        return min(r_max, d / 2.0 + HIT_PX / zoom) if zoom > 1e-9 else r_max

    def hole_at(self, p: QPointF):
        """The centre (item coordinates) of the piece's own stitch hole whose
        pick zone the item point ``p`` falls in -- the nearest, if several --
        or None."""
        res = self._holes
        if not res or not res.count:
            return None
        x, y = p.x(), p.y()
        best, best_d2 = None, self._hole_pick_radius() ** 2
        for h in res.holes:
            d2 = (h.point.x - x) ** 2 + (h.point.y - y) ** 2
            if d2 <= best_d2:
                best, best_d2 = h.point, d2
        return best

    def hole_distance(self, p: QPointF) -> float:
        """How far (mm) the item point ``p`` is from the nearest of the
        piece's own holes; 0 inside one."""
        res = self._holes
        if not res or not res.count:
            return float("inf")
        x, y = p.x(), p.y()
        d2 = min((h.point.x - x) ** 2 + (h.point.y - y) ** 2 for h in res.holes)
        return max(0.0, d2 ** 0.5 - self._hole_size() / 2.0)

    # A click (or hover) asks Qt about the one pixel under the pointer; a
    # rubber band only starts after a drag of several pixels.
    _CLICK_PX = 2.5

    def collidesWithPath(self, path, mode=Qt.IntersectsItemShape) -> bool:
        """A click on one of the piece's own holes is a click on the piece,
        so it can be picked up -- and snapped -- by a hole. Only the outline
        used to count. Qt finds what's under a click by asking each item
        whether the clicked pixel collides with it, so the holes are added
        here; a box drawn by a rubber band still goes by the outline alone
        (``shape()``), so a box over a piece's holes doesn't take the piece."""
        if super().collidesWithPath(path, mode):
            return True
        if mode != Qt.IntersectsItemShape or not self._holes:
            return False
        r = path.boundingRect()
        zoom = float(getattr(self.canvas, "_zoom", 0.0) or 0.0) or 1.0
        if max(r.width(), r.height()) > self._CLICK_PX / zoom:
            return False
        return self.hole_at(r.center()) is not None

    def contains(self, point: QPointF) -> bool:
        # the point-query twin of collidesWithPath: holes count
        if self.shape().contains(point):
            return True
        return self.hole_at(point) is not None

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        selected = self.isSelected()
        lod = option.levelOfDetailFromTransform(painter.worldTransform())
        # the outline follows the shape's own layer; the stitch holes follow the
        # stitch layer -- so hiding Cut hides the outline but keeps the blue holes
        outline_vis = (self.canvas._layer_visible(self.model.layer)
                       if self.canvas else True)
        holes_vis = self.canvas.stitch_layer_visible() if self.canvas else True
        # outline -- when selected, the outline itself recolours to the selection
        # blue (so a highlighted arc/line reads clearly, not just a bounding box)
        if getattr(self.model, "is_fold_line", False):
            # a score / fold line: dash-dot magenta so it reads as a crease, not
            # a cut edge (the 3D assembly preview folds the piece about it)
            pen = QPen(QColor(30, 140, 255) if selected else QColor(200, 60, 170))
            pen.setStyle(Qt.DashDotLine)
        elif getattr(self.model, "construction", False):
            pen = QPen(QColor(30, 140, 255) if selected else QColor(150, 150, 160))
            pen.setStyle(Qt.DashLine)
        elif selected:
            pen = QPen(QColor(30, 140, 255))
        else:
            pen = QPen(self._color)          # finished shape -> its layer colour
        pen.setCosmetic(True)
        w = self.canvas.outline_width(selected) if self.canvas else 1.0
        pen.setWidthF(w)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        poly = self._outline
        if self._dot is not None:
            # no size, so nothing would show: a ring with a cross through
            # it, the same size on screen at any zoom, so it can be found
            # and deleted
            if outline_vis:
                c = self._dot
                r = DOT_PX / max(lod, 1e-9)
                k = 0.7071 * r
                painter.drawEllipse(c, r, r)
                painter.drawLine(QPointF(c.x() - k, c.y() - k),
                                 QPointF(c.x() + k, c.y() + k))
                painter.drawLine(QPointF(c.x() - k, c.y() + k),
                                 QPointF(c.x() + k, c.y() - k))
        elif self._curve is not None:
            # arcs and circles as curves: round however far you zoom in
            if outline_vis:
                painter.drawPath(self._curve)
        else:
            if poly.size() > 48 and lod * _LOD_TOL_MM < 0.5:
                # zoomed out: no vertex of the simplified copy is half a
                # pixel off
                if self._outline_lod is None:
                    self._outline_lod = _decimate(poly, _LOD_TOL_MM)
                poly = self._outline_lod
            if outline_vis and poly.size() >= 2:
                painter.drawPolyline(poly)
        r_keep = float(getattr(self.model, "keepout", 0.0) or 0.0)
        if r_keep > 0 and (selected or getattr(self.model, "hardware", "")):
            # the stitch keep-out round a piece of hardware: a faint dashed
            # ring, so it's clear why the holes stop short of it
            kp = QPen(QColor(self.canvas.layer_color("Stitch"))
                      if self.canvas else QColor("#0066ff"))
            kp.setCosmetic(True)
            kp.setWidthF(1.0)
            kp.setStyle(Qt.DashLine)
            painter.setPen(kp)
            painter.drawEllipse(QPointF(0, 0), r_keep, r_keep)
            painter.setPen(pen)
        if (outline_vis and holes_vis and not self._skipped.isEmpty()
                and (selected or self.canvas is None
                     or getattr(self.canvas, "show_skipped_edges", True))):
            # an unsewn edge: a loose dotted line in the stitch colour, so
            # it's clear the holes stop there on purpose
            sp = QPen(QColor(self.canvas.layer_color("Stitch"))
                      if self.canvas else QColor("#0066ff"))
            sp.setCosmetic(True)
            sp.setWidthF(w + 1.5)
            sp.setStyle(Qt.DotLine)
            painter.setPen(sp)
            painter.drawPath(self._skipped)
            painter.setPen(pen)

        # holes
        if holes_vis and self._holes and self._holes.count:
            hp = QPen(QColor(self.canvas.layer_color("Stitch"))
                      if self.canvas else QColor("#0066ff"))
            hp.setCosmetic(True)
            hp.setWidthF(self.canvas.line_width if self.canvas else 1.0)
            painter.setBrush(Qt.NoBrush)
            st = self.model.stitch
            if self._holes_path is not None:
                # one pre-batched draw call for ALL holes. Zoomed out far
                # enough that a hole covers < ~2px, stroking antialiased
                # ellipses is wasted work -- a plain dot reads identically
                # and paints an order of magnitude faster.
                if (self._holes_pts is not None
                        and self._holes_size_mm * lod < 2.0):
                    hp.setWidthF(max(1.6, hp.widthF()))
                    painter.setPen(hp)
                    painter.drawPoints(self._holes_pts)
                else:
                    painter.setPen(hp)
                    painter.drawPath(self._holes_path)
            painter.setPen(hp)
            _paint_backstitch(painter, self._holes, st)

        # a dashed bounding box only for CLOSED shapes -- open segments (lines,
        # arcs from a broken-apart piece) are shown selected by their recoloured
        # outline instead, so you don't get a box floating around every corner.
        if selected and getattr(self, "_closed", True) and self._dot is None:
            sel = QPen(QColor(30, 140, 255), 0, Qt.DashLine)
            sel.setCosmetic(True)
            painter.setPen(sel)
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(self._outline.boundingRect())

    def mousePressEvent(self, event):
        if self.canvas is not None:
            if not self.canvas.press_select(self, event):   # locked layer
                event.ignore()
                return
            # only a left press starts a move: a right-click's release goes to
            # the context menu, so a drag armed here would never be ended
            if event.button() == Qt.LeftButton:
                self.canvas.begin_move_snap(self, event.scenePos())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.canvas is not None:
            self.canvas.end_move_snap()
            self.canvas.reassert_group_selection(self)

    def itemChange(self, change, value):
        # Magnetic node snapping while dragging; free otherwise.
        if change == QGraphicsItem.ItemPositionChange and self.canvas is not None:
            return self.canvas.snap_move(self, value)
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.model.transform.x = self.pos().x()
            self.model.transform.y = self.pos().y()
            if self.canvas is not None:
                self.canvas.item_moved(self)
        elif change == QGraphicsItem.ItemSelectedHasChanged:
            if self.canvas is not None:
                self.canvas.selection_changed(self, bool(value))
        return super().itemChange(change, value)

    @property
    def hole_count(self) -> int:
        return self._holes.count if self._holes else 0

    # -- editable nodes (for vertex editing) ---------------------------
    def _geometry_snap_nodes(self, path, local):
        """Meaningful snap points in local coords, as (Vec2, kind): endpoints,
        edge/arc midpoints, arc & shape centres, circle quadrants."""
        from leathercad.shapes import Circle, Ellipse
        from leathercad.path import Arc, CubicBezier, QuadraticBezier
        m = self.model
        typed = []
        if isinstance(m, (Circle, Ellipse)):
            typed.append((Vec2(0.0, 0.0), "center"))
            typed += [(Vec2(m.rx, 0.0), "quad"), (Vec2(-m.rx, 0.0), "quad"),
                      (Vec2(0.0, m.ry), "quad"), (Vec2(0.0, -m.ry), "quad")]
            return typed
        # Emit each vertex ONCE: consecutive segments share an endpoint, so
        # emitting both ends per segment made a third of the candidates
        # duplicates that the filter below then had to detect and discard. On a
        # traced import that dominated the whole scene rebuild.
        last_end = None
        for seg in path.segments:
            if isinstance(seg, Arc):
                mid = seg._point(seg.a0 + seg._sweep() / 2.0)
                typed += [(seg.start(), "end"), (mid, "mid"),
                          (seg.center, "center")]
                last_end = seg.end()
            elif isinstance(seg, (CubicBezier, QuadraticBezier)):
                # a curve's middle is on the curve, halfway along it -- the
                # middle of the straight line between its ends was offered,
                # out on the empty paper beside it
                typed += [(seg.start(), "end"), (_curve_middle(seg), "mid")]
                last_end = seg.end()
            else:
                a, b = seg.start(), seg.end()
                typed += [(a, "end"),
                          (Vec2(0.5 * (a.x + b.x), 0.5 * (a.y + b.y)), "mid")]
                last_end = b
        if last_end is not None:            # the final vertex (open path's tip;
            typed.append((last_end, "end"))  # on a closed one it dedupes away)
        if getattr(path, "closed", False) and local:      # geometric centre
            xs = [p.x for p in local]
            ys = [p.y for p in local]
            typed.append((Vec2(0.5 * (min(xs) + max(xs)),
                               0.5 * (min(ys) + max(ys))), "center"))
        # Drop any near-duplicates left (an arc's endpoint computed trigono-
        # metrically vs the same vertex from its neighbour; a closed path's last
        # vertex). Bucketed rather than rescanning everything kept so far -- the
        # naive O(n^2) scan cost ~43 s on a 177-piece traced DXF (52M distance
        # tests), most of the freeze when opening a detailed import.
        #
        # Cells are much coarser than the tolerance, so a point only has to look
        # in ONE cell unless it happens to sit within `tol` of a cell edge (then
        # its neighbour on that side too). Still exact -- anything within `tol`
        # is guaranteed to be in the cells checked -- but ~1 lookup per point
        # instead of a blanket 3x3 sweep.
        out = []
        seen = {}
        tol = 1e-6
        cell = tol * 64.0
        for p, k in typed:
            cx, cy = int(p.x // cell), int(p.y // cell)
            gxs, gys = [cx], [cy]
            if p.x - cx * cell < tol:
                gxs.append(cx - 1)
            elif (cx + 1) * cell - p.x < tol:
                gxs.append(cx + 1)
            if p.y - cy * cell < tol:
                gys.append(cy - 1)
            elif (cy + 1) * cell - p.y < tol:
                gys.append(cy + 1)
            dup = False
            for gx in gxs:
                for gy in gys:
                    for q in seen.get((gx, gy), ()):
                        if (p - q).length() < tol:
                            dup = True
                            break
                    if dup:
                        break
                if dup:
                    break
            if not dup:
                seen.setdefault((cx, cy), []).append(p)
                out.append((p, k))
        return out

    # -- box resize (drag-handle) support ------------------------------
    def _resize_points(self):
        """The local points a path-like shape box-resizes by (nodes + any arc /
        bezier control points), or None for non-path shapes. Polygons and open
        multi-point paths resize by their points; a 2-point line keeps its
        length/angle fields instead."""
        from leathercad.shapes import Polygon, PathShape, EditablePath
        sh = self.model
        if isinstance(sh, EditablePath):
            pts = list(sh.nodes)
            for e in sh.edges:
                for q in (e.mid, e.c1, e.c2):
                    if q is not None:
                        pts.append(q)
            return pts if len(pts) >= 2 else None
        if isinstance(sh, Polygon):
            return sh.points if len(sh.points) >= 3 else None
        if isinstance(sh, PathShape) and len(sh.points) >= 3:
            return sh.points          # a 2-point line is excluded (it's a line)
        return None

    def _resize_box(self):
        """(cx, cy, hx, hy) of the local point hull, or None."""
        pts = self._resize_points()
        if not pts:
            return None
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0,
                (max(xs) - min(xs)) / 2.0, (max(ys) - min(ys)) / 2.0)

    def resize_extents(self):
        """Local half-extents (hx, hy) of a box-resizable shape, or None.
        Rectangles resize by width/height, circles/ellipses by rx/ry, polygons
        and multi-point paths by their bounding box."""
        from leathercad.shapes import Rectangle, Circle, Ellipse
        sh = self.model
        if isinstance(sh, Rectangle):
            return sh.width / 2.0, sh.height / 2.0
        if isinstance(sh, (Circle, Ellipse)):
            return sh.rx, sh.ry
        box = self._resize_box()
        return (box[2], box[3]) if box is not None else None

    def resize_center(self):
        """The local point the box grips are measured from. Rect/circle/ellipse
        are centred on the origin; a path-like shape uses its bbox centre (its
        points aren't origin-centred, so the grips must follow it)."""
        from leathercad.shapes import Rectangle, Circle, Ellipse
        if isinstance(self.model, (Rectangle, Circle, Ellipse)):
            return 0.0, 0.0
        box = self._resize_box()
        return (box[0], box[1]) if box is not None else (0.0, 0.0)

    def pivot_center(self):
        """The local point the part turns / mirrors / arrays about: the
        middle of its outline, whatever shape it is (even a 2-point line,
        which has no resize box)."""
        from leathercad.shapes import Rectangle, Circle, Ellipse
        if isinstance(self.model, (Rectangle, Circle, Ellipse)):
            return 0.0, 0.0
        box = self._resize_box()
        if box is not None:
            return box[0], box[1]
        pts = self.model.local_path().flatten()
        if not pts:
            return 0.0, 0.0
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0

    def set_resize_extents(self, hx: float, hy: float) -> None:
        from leathercad.shapes import (Rectangle, Circle, Ellipse, Polygon,
                                        PathShape, EditablePath)
        from leathercad.shapes import scale_baked_holes
        sh = self.model
        hx = max(0.5, hx)
        hy = max(0.5, hy)
        # attached holes ride along with the outline (they used to stay put,
        # leaving the seam 20 mm inside a stretched piece)
        if isinstance(sh, Rectangle):
            scale_baked_holes(sh, 2.0 * hx / sh.width if sh.width > 1e-9 else 1.0,
                              2.0 * hy / sh.height if sh.height > 1e-9 else 1.0)
            sh.width, sh.height = 2.0 * hx, 2.0 * hy
            return
        if isinstance(sh, Circle):
            # a circle stays round: follow the axis being pulled (the larger
            # of the two meant an edge grip could only ever grow it)
            r = hx if abs(hx - sh.rx) >= abs(hy - sh.ry) else hy
            f = r / sh.rx if sh.rx > 1e-9 else 1.0
            scale_baked_holes(sh, f, f)
            sh.rx = sh.ry = r
            return
        if isinstance(sh, Ellipse):
            scale_baked_holes(sh, hx / sh.rx if sh.rx > 1e-9 else 1.0,
                              hy / sh.ry if sh.ry > 1e-9 else 1.0)
            sh.rx, sh.ry = hx, hy
            return
        box = self._resize_box()
        if box is None:
            return
        cx, cy, ohx, ohy = box
        sx = hx / ohx if ohx > 1e-9 else 1.0
        sy = hy / ohy if ohy > 1e-9 else 1.0

        def scaled(p):
            return Vec2(cx + sx * (p.x - cx), cy + sy * (p.y - cy))

        scale_baked_holes(sh, sx, sy, cx, cy)
        if isinstance(sh, EditablePath):
            sh.nodes = [scaled(p) for p in sh.nodes]
            for e in sh.edges:
                if e.mid is not None:
                    e.mid = scaled(e.mid)
                if e.c1 is not None:
                    e.c1 = scaled(e.c1)
                if e.c2 is not None:
                    e.c2 = scaled(e.c2)
        else:                              # Polygon or open PathShape
            sh.points = [scaled(p) for p in sh.points]
            cr = getattr(sh, "corner_radius", 0.0)
            if cr:
                sh.corner_radius = cr * min(sx, sy)

    def world_outline(self):
        """World-space outline points for snap/intersection use.

        Reuses the already-flattened ``self._outline`` (oriented, pre-transla-
        tion) and just adds the item's position -- so the snap machinery never
        re-flattens a shape's arcs. Cached and auto-invalidated: ``_outline`` is
        a fresh object after every ``sync_from_model``, and the position is part
        of the key, so a moved or edited shape rebuilds on next read."""
        p = self.pos()
        dx, dy = p.x(), p.y()
        key = (id(self._outline), round(dx, 6), round(dy, 6))
        if self._world_outline_key != key:
            self._world_outline_cache = [
                Vec2(pt.x() + dx, pt.y() + dy) for pt in self._outline]
            self._world_outline_key = key
        return self._world_outline_cache

    def world_snap_nodes(self):
        t = self.model.transform
        return [t.apply(p) for p in getattr(self, "_snap_local", [])]

    def world_snap_nodes_typed(self):
        t = self.model.transform
        out = [(t.apply(p), kind)
               for p, kind in getattr(self, "_snap_typed_local", [])]
        out += [(t.apply(p), "hole") for p in getattr(self, "_hole_locals", [])]
        return out

    def editable_nodes(self):
        from leathercad.shapes import Polygon, PathShape, EditablePath
        sh = self.model
        t = sh.transform
        out = []

        def neighbour(pts, i, closed):
            n = len(pts)
            if n < 2:
                return None
            j = i - 1 if i > 0 else (n - 1 if closed else 1)
            return t.apply(pts[j])          # world pos of the adjacent node

        if isinstance(sh, (Polygon, PathShape)):
            closed = getattr(sh, "close_path", False)
            for i in range(len(sh.points)):
                out.append(NodeRef(t.apply(sh.points[i]), self._set_point(i),
                                   ref=neighbour(sh.points, i, closed),
                                   index=i))
        elif isinstance(sh, EditablePath):
            for i in range(len(sh.nodes)):
                out.append(NodeRef(t.apply(sh.nodes[i]), self._set_epnode(i),
                                   ref=neighbour(sh.nodes, i, sh.closed),
                                   index=i))
            for k, e in enumerate(sh.edges):
                if e.kind == "arc" and e.mid is not None:
                    out.append(NodeRef(t.apply(e.mid), self._set_epmid(e),
                                       is_mid=True, edge=k))
                elif e.kind == "bezier":
                    if e.c1 is not None:
                        out.append(NodeRef(t.apply(e.c1), self._set_edge_c1(e),
                                           is_ctrl=True, edge=k))
                    if e.c2 is not None:
                        out.append(NodeRef(t.apply(e.c2), self._set_edge_c2(e),
                                           is_ctrl=True, edge=k))
        return out

    def path_topology(self):
        """(number of on-path nodes, closed) -- for node snapping."""
        sh = self.model
        if hasattr(sh, "nodes"):
            return len(sh.nodes), bool(sh.closed)
        if hasattr(sh, "points"):
            return len(sh.points), bool(getattr(sh, "close_path", False))
        return 0, False

    def _set_point(self, i):
        def s(world):
            self.model.points[i] = self.model.transform.inverse_apply(world)
        return s

    def _set_epnode(self, i):
        def s(world):
            sh = self.model
            new_local = sh.transform.inverse_apply(world)
            old = sh.nodes[i]
            dx, dy = new_local.x - old.x, new_local.y - old.y
            sh.nodes[i] = new_local
            # Move the bezier tangent handles attached to this anchor so the
            # curve translates with it (like every vector editor does).
            n, m = len(sh.nodes), len(sh.edges)
            e_out = sh.edges[i] if i < m else None            # node i -> i+1
            if (e_out is not None and e_out.kind == "bezier"
                    and e_out.c1 is not None):
                e_out.c1 = Vec2(e_out.c1.x + dx, e_out.c1.y + dy)
            j = i - 1 if i >= 1 else (m - 1 if sh.closed else None)   # edge -> i
            e_in = sh.edges[j] if (j is not None and 0 <= j < m) else None
            if (e_in is not None and e_in.kind == "bezier"
                    and e_in.c2 is not None):
                e_in.c2 = Vec2(e_in.c2.x + dx, e_in.c2.y + dy)
        return s

    def _set_epmid(self, edge):
        def s(world):
            edge.mid = self.model.transform.inverse_apply(world)
        return s

    def _set_edge_c1(self, edge):
        def s(world):
            edge.c1 = self.model.transform.inverse_apply(world)
        return s

    def _set_edge_c2(self, edge):
        def s(world):
            edge.c2 = self.model.transform.inverse_apply(world)
        return s


class RotateHandle(QGraphicsItem):
    """A rotation grip floating above the selected shape's box. Dragging it
    spins the shape's transform.rotation about its own origin, snapped to 1°
    (hold Shift for 15° detents). Drag is driven manually, like ResizeHandle,
    so Qt's item-move machinery never fights it."""

    SIZE = 4.5  # px (ignores view transform)
    OFFSET_PX = 22.0    # gap above the top-centre resize grip

    def __init__(self, owner, canvas):
        super().__init__()
        self.owner = owner
        self.canvas = canvas
        self.grip = ("rotate",)          # never equals a resize grip
        self._dragged = False
        self._start_rot = 0.0
        self._start_ang = 0.0
        self.setFlags(QGraphicsItem.ItemIgnoresTransformations)
        self.setZValue(2100)
        self.setCursor(Qt.OpenHandCursor)
        self.reposition()

    def _grip_world(self):
        owner = self.owner
        ext = owner.resize_extents()
        if ext is None:
            return None
        _hx, hy = ext
        cx, cy = owner.resize_center()
        t = owner.model.transform
        pad = self.OFFSET_PX / max(getattr(self.canvas, "_zoom", 3.0), 1e-6)
        return t.apply(Vec2(cx, cy + hy + pad))

    def reposition(self):
        w = self._grip_world()
        if w is not None:
            self.setPos(w.x, w.y)

    def boundingRect(self) -> QRectF:
        s = self.SIZE + 5
        return QRectF(-s, -s, 2 * s, 2 * s)

    def shape(self):
        p = QPainterPath()
        s = self.SIZE + 4
        p.addEllipse(QPointF(0, 0), s, s)
        return p

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        s = self.SIZE
        painter.setPen(QPen(QColor(30, 110, 220), 1.2))
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        painter.drawEllipse(QPointF(0, 0), s, s)
        painter.setBrush(QBrush(QColor(30, 110, 220)))
        painter.drawEllipse(QPointF(0, 0), 1.2, 1.2)

    # -- manual drag ------------------------------------------------------
    def _origin(self) -> Vec2:
        # the shape turns about its own centre -- not its transform origin,
        # which for a drawn line is the page origin (it swung across the page)
        t = self.owner.model.transform
        return t.apply(Vec2(*self.owner.pivot_center()))

    def mousePressEvent(self, event):
        import math
        if event.button() != Qt.LeftButton:
            event.ignore()      # right-click: the context menu, never a spin
            return
        o = self._origin()
        sp = event.scenePos()
        self._start_ang = math.degrees(math.atan2(sp.y() - o.y, sp.x() - o.x))
        self._start_rot = self.owner.model.transform.rotation
        self._dragged = False
        if self.canvas is not None:
            self.canvas._active_resize = self       # don't reposition me mid-drag
        self.setCursor(Qt.ClosedHandCursor)
        event.accept()

    def mouseMoveEvent(self, event):
        import math
        o = self._origin()
        sp = event.scenePos()
        ang = math.degrees(math.atan2(sp.y() - o.y, sp.x() - o.x))
        snap = 15.0 if (event.modifiers() & Qt.ShiftModifier) else 1.0
        rot = self._start_rot + (ang - self._start_ang)
        rot = round(rot / snap) * snap
        self.apply_rotation(rot)
        self._dragged = True
        event.accept()

    def apply_rotation(self, degrees_ccw: float) -> None:
        t = self.owner.model.transform
        lc = Vec2(*self.owner.pivot_center())
        pivot = t.apply(lc)
        t.rotation = ((degrees_ccw + 180.0) % 360.0) - 180.0
        now = t.apply(lc)                     # keep the centre where it was
        t.x += pivot.x - now.x
        t.y += pivot.y - now.y
        self.owner.sync_from_model()
        self.reposition()
        if self.canvas is not None:
            self.canvas.resize_handle_moved(self)

    def mouseReleaseEvent(self, event):
        self.setCursor(Qt.OpenHandCursor)
        if self.canvas is not None:
            self.canvas._active_resize = None
        if self._dragged and self.canvas is not None:
            self._dragged = False
            self.canvas.commitRequested.emit()
        event.accept()


def _alive(obj) -> bool:
    """True if the C++ object behind a PySide wrapper still exists."""
    try:
        import shiboken6
        return obj is not None and shiboken6.isValid(obj)
    except ImportError:  # pragma: no cover
        return obj is not None


class SelectionRotateHandle(RotateHandle):
    """The rotate grip for a multi-selection or a group: it floats above the
    selection's box and turns every selected item about the box centre as one
    rigid piece (positions swing round, orientations turn with them)."""

    def __init__(self, items, canvas):
        self.items = list(items)
        self._pivot = None
        self._base = None
        self._grip0 = None
        self._reposition_pending = False
        super().__init__(None, canvas)
        self._do_reposition()

    def _grip_world(self):
        box = self.canvas._selection_box([i for i in self.items if _alive(i)])
        if box is None:
            return None
        pad = self.OFFSET_PX * 1.6 / max(getattr(self.canvas, "_zoom", 3.0), 1e-6)
        # world +Y is up on screen, so the box's max-Y edge is its top
        return Vec2(box.center().x(), box.bottom() + pad)

    def reposition(self):
        # Many items each report their own move during a drag; measure the
        # selection once per event-loop turn rather than once per item.
        if self._reposition_pending:
            return
        self._reposition_pending = True
        QTimer.singleShot(0, self._do_reposition)

    def _do_reposition(self):
        self._reposition_pending = False
        if not _alive(self) or self.canvas._active_resize is self:
            return
        w = self._grip_world()
        if w is not None:
            self.setPos(w.x, w.y)

    def _origin(self) -> Vec2:
        return self._pivot

    def mousePressEvent(self, event):
        import math
        if event.button() != Qt.LeftButton:
            event.ignore()
            return
        live = [i for i in self.items if _alive(i)]
        box = self.canvas._selection_box(live)
        if box is None:
            event.ignore()
            return
        self._pivot = Vec2(box.center().x(), box.center().y())
        self._base = self.canvas._rotation_baseline(live)
        self._grip0 = Vec2(self.pos().x(), self.pos().y())
        sp = event.scenePos()
        self._start_ang = math.degrees(math.atan2(sp.y() - self._pivot.y,
                                                  sp.x() - self._pivot.x))
        self._start_rot = 0.0
        self._dragged = False
        self.canvas._active_resize = self
        self.setCursor(Qt.ClosedHandCursor)
        event.accept()

    def apply_rotation(self, degrees_ccw: float) -> None:
        import math
        self.canvas._apply_rotation(self._base, (self._pivot.x, self._pivot.y),
                                    degrees_ccw)
        a = math.radians(degrees_ccw)
        dx, dy = self._grip0.x - self._pivot.x, self._grip0.y - self._pivot.y
        self.setPos(self._pivot.x + dx * math.cos(a) - dy * math.sin(a),
                    self._pivot.y + dx * math.sin(a) + dy * math.cos(a))

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.canvas.geometryMovedSig.emit()
        # re-fit the grips to the turned selection -- after this event returns,
        # since that replaces this very handle
        QTimer.singleShot(0, self.canvas._refresh_resize_handles)


class MoveHandle(QGraphicsItem):
    """The filled square in the middle of the selection: drag it and
    everything selected moves together, with that middle -- the exact centre
    of the selection's box -- the point that snaps. (Dragged by its outline,
    a piece snaps by whichever of its points was nearest the press.)

    The move itself is the canvas's (begin_handle_move / handle_move_to);
    a plain click on the square goes to whatever is under it."""

    SIZE = 4.5      # px, half its side (ignores view transform)
    MIN_BOX_PX = 16.0   # a selection smaller than this on screen has none: it
    #                     would cover the piece, which is as easy to grab

    def __init__(self, items, canvas):
        super().__init__()
        self.items = list(items)
        self.canvas = canvas
        self.at = Vec2(0.0, 0.0)         # the centre, exactly
        self._box_mm = 0.0               # the longer side of the box
        self._press = None               # where the drag began (scene)
        self._from = None                # ...and the centre then
        self._dragging = False
        self._reposition_pending = False
        self.setFlags(QGraphicsItem.ItemIgnoresTransformations)
        self.setZValue(2101)             # over the resize grips
        self.setCursor(Qt.SizeAllCursor)
        self._do_reposition()

    def reposition(self) -> None:
        # many items each report their own move during a drag: measure the
        # selection once per event-loop turn rather than once per item
        if len(self.items) == 1:
            self._do_reposition()
        elif not self._reposition_pending:
            self._reposition_pending = True
            QTimer.singleShot(0, self._do_reposition)

    def _do_reposition(self) -> None:
        self._reposition_pending = False
        if not _alive(self) or self._press is not None:
            return
        box = self.canvas.move_box(self.items)
        self._box_mm = (0.0 if box is None
                        else max(box[2] - box[0], box[3] - box[1]))
        if box is not None:
            self.place(Vec2((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0))
        self.refresh_visible()

    def place(self, at: Vec2) -> None:
        self.at = at
        self.setPos(at.x, at.y)

    def refresh_visible(self) -> None:
        """Hide it while the selection is tiny on screen (after a zoom too)."""
        if self._press is None:
            self.setVisible(self._box_mm * self.canvas._zoom
                            >= self.MIN_BOX_PX)

    def boundingRect(self) -> QRectF:
        s = self.SIZE + 2
        return QRectF(-s, -s, 2 * s, 2 * s)

    def shape(self):
        p = QPainterPath()
        s = self.SIZE + 1.5
        p.addRect(QRectF(-s, -s, 2 * s, 2 * s))
        return p

    def paint(self, painter, option, widget=None):
        s = self.SIZE
        blue = QColor(30, 110, 220)
        if self._dragging:
            # hollow on the move: what it lands on shows through it
            painter.setPen(QPen(blue, 1))
            painter.setBrush(Qt.NoBrush)
        else:
            painter.setPen(QPen(QColor(255, 255, 255), 1))
            painter.setBrush(QBrush(blue))
        painter.drawRect(QRectF(-s, -s, 2 * s, 2 * s))

    # -- manual drag ------------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            event.ignore()      # right-click: the context menu
            return
        self._do_reposition()            # (a pending one would come too late)
        self._press = event.scenePos()
        self._from = self.at
        self._dragging = False
        self.canvas.begin_handle_move(self)
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press is None:
            return
        if not self._dragging:
            # a click that wobbles is still a click: nothing moves until the
            # pointer is clearly dragged
            if not self.canvas.past_click(event.scenePos(), self._press):
                return
            self._dragging = True
            self.update()
        d = event.scenePos() - self._press
        self.canvas.handle_move_to(
            self, QPointF(self._from.x + d.x(), self._from.y + d.y()),
            free=bool(event.modifiers() & Qt.ControlModifier))
        event.accept()

    def mouseReleaseEvent(self, event):
        self._press = None
        self._dragging = False
        self.canvas.end_handle_move(self)
        self.update()
        event.accept()


class NodeRef:
    """One editable node: its world position + a setter that takes a new world
    point and writes it back to the model (converting to local)."""

    __slots__ = ("world", "setter", "is_mid", "ref", "is_ctrl", "index", "edge")

    def __init__(self, world: Vec2, setter, is_mid: bool = False, ref=None,
                 is_ctrl: bool = False, index=None, edge=None):
        self.world = world
        self.setter = setter
        self.is_mid = is_mid
        self.ref = ref     # world pos of the adjacent node (for Shift-ortho)
        self.is_ctrl = is_ctrl   # a bezier tangent-control handle
        # where it sits on the path: an on-path node's own number, or the
        # edge an arc middle / bezier handle belongs to (edge k runs from
        # node k to node k+1) -- so node snapping knows its neighbours
        self.index = index
        self.edge = edge


class StitchLineItem(QGraphicsItem):
    """Renders a shared seam (StitchLine): the path plus its holes."""

    def __init__(self, line: StitchLine, canvas=None):
        super().__init__()
        self.line = line
        self.canvas = canvas
        self._poly = QPolygonF()
        self._holes: Optional[StitchResult] = None
        self._holes_path: Optional[QPainterPath] = None
        self._holes_pts: Optional[QPolygonF] = None
        self._holes_size_mm = 1.0
        self._brect = QRectF()
        self.setFlags(
            QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemIsMovable
            | QGraphicsItem.ItemSendsGeometryChanges
        )
        self.sync_from_model()

    def sync_from_model(self) -> None:
        # Paint relative to a base point and position the item with setPos, so
        # dragging follows the cursor smoothly (no mid-drag point mutation).
        self.prepareGeometryChange()
        pts = self.line.points
        self._base = Vec2(pts[0].x, pts[0].y) if pts else Vec2(0.0, 0.0)
        rel = [Vec2(p.x - self._base.x, p.y - self._base.y) for p in pts]
        self._poly = _qpoly(rel)
        keep = None
        if self.canvas is not None:
            from leathercad.hardware import keepouts_near
            keep = keepouts_near(pts, self.canvas.doc) or None
        self._keep_used = tuple(keep or ())
        self._holes = self.line.result(keep)
        self._rel_holes = [Hole(Vec2(h.point.x - self._base.x,
                                     h.point.y - self._base.y), h.tangent)
                           for h in self._holes.holes]
        # pre-batch the holes into one path (+ centres for the dot LOD) so
        # paint() is a single draw call
        st = self.line.settings
        if self._rel_holes:
            style = st.hole_style if st else "round"
            if style in ("slit", "diamond"):
                self._holes_path = _holes_to_path(
                    self._rel_holes, style, 0.0, st.slit_length, st.slit_angle)
                self._holes_size_mm = st.slit_length
            else:
                self._holes_path = _holes_to_path(
                    self._rel_holes, "round",
                    st.hole_diameter if st else 1.0, 0.0, 0.0)
                self._holes_size_mm = st.hole_diameter if st else 1.0
            self._holes_pts = QPolygonF(
                [QPointF(h.point.x, h.point.y) for h in self._rel_holes])
        else:
            self._holes_path = None
            self._holes_pts = None
        r = self._poly.boundingRect()
        self._brect = r.adjusted(-3, -3, 3, 3)
        self.setPos(self._base.x, self._base.y)
        self.update()

    def boundingRect(self) -> QRectF:
        return self._brect

    def shape(self):
        return _outline_hit_shape(self._poly, closed=self.line.closed,
                                  half=hit_half_width(self.canvas))

    def paint(self, painter, option, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        guide = QPen(QColor(120, 120, 120), 0, Qt.DotLine)
        guide.setCosmetic(True)
        painter.setPen(guide)
        if self._poly.size() >= 2:
            painter.drawPolyline(self._poly)
        hp = QPen(QColor(self.canvas.layer_color("Stitch"))
                  if self.canvas else QColor("#0066ff"))
        hp.setCosmetic(True)
        hp.setWidthF(self.canvas.line_width if self.canvas else 1.0)
        painter.setBrush(Qt.NoBrush)
        if self._holes_path is not None:
            lod = option.levelOfDetailFromTransform(painter.worldTransform())
            if (self._holes_pts is not None
                    and self._holes_size_mm * lod < 2.0):
                hp.setWidthF(max(1.6, hp.widthF()))
                painter.setPen(hp)
                painter.drawPoints(self._holes_pts)
            else:
                painter.setPen(hp)
                painter.drawPath(self._holes_path)
        painter.setPen(hp)
        _paint_backstitch(painter, StitchResult(holes=self._rel_holes,
                                                closed=self._holes.closed,
                                                rows=self._holes.rows,
                                                runs=self._holes.runs,
                                                layout=self._holes.layout),
                          self.line.settings)
        if self.isSelected() and self._poly.size() >= 2:
            # Highlight the seam itself, not a bounding box -- it is just a line.
            sel = QPen(QColor(30, 140, 255))
            sel.setCosmetic(True)
            sel.setWidthF((self.canvas.outline_width(True)
                           if self.canvas else 2.0) + 0.6)
            painter.setPen(sel)
            painter.drawPolyline(self._poly)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            if self.canvas is not None:
                self.canvas.item_moved(self)
        elif change == QGraphicsItem.ItemSelectedHasChanged:
            if self.canvas is not None:
                self.canvas.selection_changed(self, bool(value))
        return super().itemChange(change, value)

    def mousePressEvent(self, event):
        if self.canvas is not None:
            if not self.canvas.press_select(self, event):   # locked layer
                event.ignore()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.canvas is not None:
            self.canvas.bake_seam_moves()     # this seam + any group-mates
            self.canvas.reassert_group_selection(self)
        else:
            self._bake_move()

    def _bake_move(self) -> bool:
        """Bake the drag offset (setPos) into the seam points. True if it had
        moved. Shapes/holes/text write their position into the model as they
        move; a seam keeps its points and only an offset while dragged, so
        every moved seam -- including one dragged along as part of a group,
        which never gets a release of its own -- must be baked at drag end."""
        dx = self.pos().x() - self._base.x
        dy = self.pos().y() - self._base.y
        if abs(dx) > 1e-9 or abs(dy) > 1e-9:
            self.line.points = [Vec2(p.x + dx, p.y + dy) for p in self.line.points]
            self.line.corner_points = [Vec2(p.x + dx, p.y + dy)
                                       for p in self.line.corner_points]
            self.sync_from_model()
            return True
        return False

    @property
    def hole_count(self) -> int:
        return self._holes.count if self._holes else 0

    def editable_nodes(self):
        out = []
        for i in range(len(self.line.points)):
            p = self.line.points[i]
            out.append(NodeRef(Vec2(p.x, p.y), self._set_pt(i), index=i))
        return out

    def path_topology(self):
        """(number of on-path nodes, closed) -- for node snapping."""
        return len(self.line.points), bool(getattr(self.line, "closed", False))

    def _set_pt(self, i):
        def s(world):
            self.line.move_point(i, Vec2(world.x, world.y))
        return s
