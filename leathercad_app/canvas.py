"""The drawing canvas: a millimetre-accurate, Y-up QGraphicsView.

Coordinates in the scene are millimetres. The view is Y-flipped so positive Y is
up (CAD convention) and matches the exporters. Tools create model shapes; the
selection/move tool drags items (which is how you overlay pieces to check fit).
"""

from __future__ import annotations

import copy
import math
from typing import List, Optional

import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtWidgets import QGraphicsSceneMouseEvent
from PySide6.QtGui import (QColor, QCursor, QPainter, QPen, QPainterPath,
                           QPixmap, QPolygonF, QTransform)
from PySide6.QtWidgets import (QGraphicsScene, QGraphicsView, QGraphicsPathItem,
                               QGraphicsItem, QGraphicsLineItem,
                               QGraphicsRectItem, QMenu)

from PySide6.QtGui import QPixmapCache

from leathercad.geometry import Vec2
from leathercad.document import Document
from leathercad.shapes import (copy_shape_attrs, Rectangle, Ellipse, Circle,
                               Polygon, PathShape,
                               EditablePath, Edge, Transform, arc_through)
from leathercad.assembly import carry_spot, keep_placement
from leathercad.stitchsettings import StitchSettings
from leathercad.stitchline import StitchLine
from leathercad.holes import LooseHole
from leathercad.stitching import (stitch_shape_path, holes_for_shape, Hole,
                                  StitchResult, flip_symmetry)
from . import units as U
from .valueboxes import ValueBoxes
from .items import (ShapeItem, StitchLineItem, VertexHandle, HoleItem,
                    ResizeHandle, RotateHandle, SelectionRotateHandle,
                    MoveHandle,
                    DimensionItem, TextItem,
                    bake_text_contours, DOT_PX)

try:
    import shiboken6

    def _alive(obj) -> bool:
        """True if the C++ object behind a PySide wrapper still exists."""
        return shiboken6.isValid(obj)
except Exception:  # pragma: no cover
    def _alive(obj) -> bool:
        return obj is not None


def _rings_meet(a, b, slack: float = 0.05) -> bool:
    """Do two closed rings overlap or touch? A vertex of either within
    ``slack`` of the other's outline or inside it, or two edges crossing.
    Only the part of each ring inside the two boxes' overlap is looked at,
    and edges are bucketed on a grid there, so a dense traced ring sitting
    in the bay of another (boxes overlapping, outlines apart) is answered in
    milliseconds rather than by testing every vertex against every edge."""
    from leathercad.geometry import point_in_polygon
    from leathercad.trim import _seg_intersect

    def box(r):
        return (min(p.x for p in r), min(p.y for p in r),
                max(p.x for p in r), max(p.y for p in r))

    ba, bb = box(a), box(b)
    if (ba[2] < bb[0] - slack or bb[2] < ba[0] - slack
            or ba[3] < bb[1] - slack or bb[3] < ba[1] - slack):
        return False
    ov = (max(ba[0], bb[0]) - slack, max(ba[1], bb[1]) - slack,
          min(ba[2], bb[2]) + slack, min(ba[3], bb[3]) + slack)
    cell = max((ov[2] - ov[0]) / 48.0, (ov[3] - ov[1]) / 48.0, 4.0 * slack)
    s2 = slack * slack

    def edges_in(r):
        n = len(r)
        out = []
        for k in range(n):
            u, v = r[k], r[(k + 1) % n]
            if (max(u.x, v.x) < ov[0] or min(u.x, v.x) > ov[2]
                    or max(u.y, v.y) < ov[1] or min(u.y, v.y) > ov[3]):
                continue
            out.append((u, v))
        return out

    def cells_of(u, v):
        ix0, ix1 = sorted((int(u.x // cell), int(v.x // cell)))
        iy0, iy1 = sorted((int(u.y // cell), int(v.y // cell)))
        return [(ix, iy) for ix in range(ix0, ix1 + 1) for iy in range(iy0, iy1 + 1)]

    def grid_of(edges):
        g: dict = {}
        for e in edges:
            for c in cells_of(*e):
                g.setdefault(c, []).append(e)
        return g

    def near_edge(p, grid):
        cx, cy = int(p.x // cell), int(p.y // cell)
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for u, v in grid.get((gx, gy), ()):
                    d = v - u
                    l2 = d.length_sq()
                    t = 0.0 if l2 <= 1e-18 else max(0.0, min(1.0, (p - u).dot(d) / l2))
                    q = u + d * t
                    if (p - q).length_sq() <= s2:
                        return True
        return False

    ea, eb = edges_in(a), edges_in(b)
    ga, gb = grid_of(ea), grid_of(eb)
    for ring, other, ob, og in ((a, b, bb, gb), (b, a, ba, ga)):
        inside_box = [p for p in ring
                      if ob[0] - slack <= p.x <= ob[2] + slack
                      and ob[1] - slack <= p.y <= ob[3] + slack]
        for p in inside_box:
            if near_edge(p, og):
                return True               # touching
        # a ring wholly inside the other has every vertex inside, so a sample
        # settles containment; a partial overlap shows up as crossing edges
        step = max(1, len(inside_box) // 32)
        for p in inside_box[::step]:
            if point_in_polygon(p, other):
                return True
    # crossing edges with no vertex inside (two bars making a plus)
    seen = set()
    for u, v in ea:
        for c in cells_of(u, v):
            for e in gb.get(c, ()):
                k = (id(u), id(e[0]))
                if k in seen:
                    continue
                seen.add(k)
                if _seg_intersect(u, v, e[0], e[1]) is not None:
                    return True
    return False


def _inherit_path(old, new) -> None:
    """Hand ``new`` (a shape just deserialised for an undo / redo) the cached
    ``Path`` of ``old`` when their geometry is identical, so the scene item
    that showed ``old`` sees the same Path object come back from
    ``local_path`` and keeps its outline, snap nodes and hit band."""
    if type(old) is not type(new):
        return
    lp = old.__dict__.get("_lp_cache")
    if lp is None:
        return
    try:
        if lp[0] == (lp[0][0], new.geometry_key()):
            new.__dict__["_lp_cache"] = lp
    except Exception:          # pragma: no cover - a key that won't compare
        pass


# tool modes
SELECT = "select"
RECT = "rect"
ROUNDED = "rounded"
ELLIPSE = "ellipse"
CIRCLE = "circle"
POLYGON = "polygon"
STITCHLINE = "stitchline"
HOLE = "hole"
SLOT = "slot"
SCORE = "score"
TRIM = "trim"
LINE = "line"
CONSTRUCTION = "construction"
MEASURE = "measure"
DIMENSION = "dimension"
TEXT = "text"
PEN = "pen"
FILLET = "fillet"        # click a corner to round it (Shift = chamfer)
EXTEND = "extend"        # click a line's end to grow it to the next outline
OFFSET = "offset"        # click a shape, move inside/outside, click to place
UNDERLAYCAL = "underlaycal"   # two clicks on the tracing image -> real distance
ARC3 = "arc3"            # 3-point arc: start, a point on the arc, then the end
ARCCENTER = "arccenter"  # centre arc: centre, start, end (sweeps CCW)
CIRCLE2 = "circle2"      # 2-point circle: two ends of a diameter
CIRCLE3 = "circle3"      # 3-point circle: through three points

_DRAG_TOOLS = (RECT, ROUNDED, ELLIPSE, CIRCLE, SLOT, LINE, CONSTRUCTION)
_ROUNDED_RATIO = 0.18      # rounded-rectangle tool: corner radius / short side
_POLY_TOOLS = (POLYGON, STITCHLINE, SCORE)
# multi-click primitives (each click drops a point; the shape finalises once it
# has enough points)
_MULTI_TOOLS = (ARC3, ARCCENTER, CIRCLE2, CIRCLE3)
_MULTI_NEED = {ARC3: 3, ARCCENTER: 3, CIRCLE2: 2, CIRCLE3: 3}
# the value boxes beside the cursor while drawing (valueboxes.py): what can
# be typed at each step -- (key, label, kind)
_VB_LINE = (("len", "Length", "length"), ("ang", "Angle", "angle"))
_VB_BOX = (("w", "Width", "length"), ("h", "Height", "length"))
_VB_CIRCLE = (("dia", "Diameter", "length"), ("rad", "Radius", "length"))
_VB_RADIUS = (("rad", "Radius", "length"),)
_VB_SWEEP = (("sweep", "Sweep", "angle"),)
_VB_DIST = (("dist", "Distance", "length"),)
# (tool, points already placed) -> prompt for the next click
_MULTI_HINT = {
    (ARC3, 1): "arc: click a point on the arc",
    (ARC3, 2): "arc: click the end point",
    (ARCCENTER, 1): "centre arc: click the start point (sets the radius) · "
                    "or type the radius",
    (ARCCENTER, 2): "centre arc: click the end point (sweeps counter-"
                    "clockwise) · or type the sweep in degrees",
    (CIRCLE2, 1): "circle: click the opposite end of the diameter · or type "
                  "the diameter",
    (CIRCLE3, 1): "circle: click the second point",
    (CIRCLE3, 2): "circle: click the third point",
}


def _typed_char(event) -> str:
    """The character a key press types into a value box, or "" (a key with
    Ctrl, Alt or Meta held is a shortcut, not typing)."""
    text = event.text()
    if not text or not text.isprintable():
        return ""
    if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier
                            | Qt.MetaModifier):
        return ""
    return text


class _LazyBezier:
    """A curve of an outline, as a trim piece only once it's needed: the
    piece samples the curve finely, too dear to do for every curve of a
    traced outline the first time the pointer comes near it. Its control
    points bound the curve, so their box says when it might be."""
    __slots__ = ("pts", "box", "_piece")

    def __init__(self, pts):
        self.pts = pts
        xs, ys = [p.x for p in pts], [p.y for p in pts]
        self.box = (min(xs), min(ys), max(xs), max(ys))
        self._piece = None

    def piece(self):
        if self._piece is None:
            from leathercad.trim import _piece_from
            self._piece = _piece_from("bezier", self.pts)
        return self._piece


_SNAP_LABEL = {"center": "centre", "end": "endpoint", "mid": "midpoint",
               "quad": "quadrant", "hole": "hole centre", "cross": "intersection",
               "align": "aligned", "grid": "", "edge": "on line"}

# How hard each kind of snap point pulls: a point's distance is multiplied by
# its weight and the lowest wins, so intersections, ends and centres catch
# from a little further than a midpoint or a circle's quarter point.
_SNAP_PRIO = {"cross": 0.5, "end": 0.55, "center": 0.55, "hole": 0.65,
              "mid": 0.9, "quad": 1.1}
# A node of an outline being dragged is after the outline's own points: a
# stitch hole catches it only when it is far nearer than any corner, end or
# crossing in reach (a corner's holes sit just inside it, so the old pull
# put a node meant for the corner on the hole).
_NODE_SNAP_PRIO = dict(_SNAP_PRIO, hole=2.0)


def _rev(seg):
    a, b, kind, mid = seg
    if kind == "bezier":
        mid = (mid[1], mid[0])          # (c1, c2) swap when reversed
    return (b, a, kind, mid)


def _chain_segments(segments, tol):
    """Greedily chain segments sharing endpoints (within tol). Returns
    (ordered chain, leftover segments).

    Each step attaches the CLOSEST free endpoint, not the first one within
    ``tol``: a flattened curve can start with a segment shorter than ``tol``
    (an exported ellipse began with a 0.55 mm piece), and taking the first
    match let a neighbour weld onto that piece's far end -- skipping it and
    leaving it behind as a stray, depending on selection order."""
    remaining = list(segments)
    chain = [remaining.pop(0)]

    def closest(pt):
        best = None
        for i, s in enumerate(remaining):
            for d, flip in (((s[0] - pt).length(), False),
                            ((s[1] - pt).length(), True)):
                if d < tol and (best is None or d < best[0]):
                    best = (d, i, flip)
        return best

    while True:                                   # grow the end
        hit = closest(chain[-1][1])
        if hit is None:
            break
        _d, i, flip = hit
        seg = remaining.pop(i)
        chain.append(_rev(seg) if flip else seg)
    while True:                                   # ...then the start
        hit = closest(chain[0][0])
        if hit is None:
            break
        _d, i, flip = hit
        seg = remaining.pop(i)
        # a segment ENDING at the chain start keeps its direction
        chain.insert(0, seg if flip else _rev(seg))
    return chain, remaining


def _rev_path(path):
    """A world (nodes, edges) open path, reversed (bezier handles swapped)."""
    nodes, edges = path
    return nodes[::-1], [Edge(e.kind, mid=e.mid, c1=e.c2, c2=e.c1)
                         for e in reversed(edges)]


def _merge_open(a, idx_a, b, idx_b):
    """Weld open world paths ``a`` (at its end node ``idx_a``) and ``b`` (at
    ``idx_b``): returns (nodes, edges, closed, junction node index)."""
    if idx_a == 0:
        a = _rev_path(a)                       # junction goes at A's end
    if idx_b != 0:
        b = _rev_path(b)                       # ...and at B's start
    (na, ea), (nb, eb) = a, b
    junction = Vec2((na[-1].x + nb[0].x) / 2.0, (na[-1].y + nb[0].y) / 2.0)
    nodes = na[:-1] + [junction] + nb[1:]
    edges = ea + eb
    # the far ends met too: a loop. Within a hair, not exactly -- pieces
    # trimmed to the same outline end a few thousandths apart.
    closed = (len(nodes) > 3
              and (nodes[0] - nodes[-1]).length() < _CLOSE_TOL)
    if closed:
        nodes[0] = Vec2((nodes[0].x + nodes[-1].x) / 2.0,
                        (nodes[0].y + nodes[-1].y) / 2.0)
        nodes = nodes[:-1]
    return nodes, edges, closed, len(na) - 1


#: mm: welded pieces whose far ends come this close close into a loop
_CLOSE_TOL = 0.05


def _editpath_from_world(nodes, edges, closed, base):
    """An EditablePath centred on its nodes, from world nodes/edges, taking
    everything but geometry (layer, stitch, group, guide flag...) from
    ``base``."""
    cx = sum(p.x for p in nodes) / len(nodes)
    cy = sum(p.y for p in nodes) / len(nodes)

    def loc(p):
        return Vec2(p.x - cx, p.y - cy) if p is not None else None
    ep = EditablePath(nodes=[loc(p) for p in nodes],
                      edges=[Edge(e.kind, mid=loc(e.mid), c1=loc(e.c1),
                                  c2=loc(e.c2)) for e in edges],
                      closed=closed, transform=Transform(x=cx, y=cy))
    copy_shape_attrs(base, ep)
    ep.stitch = base.stitch
    return ep


def _sharpen_at(ep, v):
    """Index of the node of ``ep`` at local point ``v`` (a polygon's vertex),
    first collapsing the arc that rounds that corner back onto ``v``."""
    for i, p in enumerate(ep.nodes):
        if (p - v).length() < 1e-9:
            return i
    n = len(ep.nodes)
    arcs = [j for j, e in enumerate(ep.edges)
            if e.kind == "arc" and e.mid is not None]
    if not arcs:
        return min(range(n), key=lambda i: (ep.nodes[i] - v).length())
    j = min(arcs, key=lambda j: (ep.edges[j].mid - v).length())
    k = (j + 1) % n                               # the arc runs node j -> k
    ep.nodes[j] = Vec2(v.x, v.y)
    del ep.edges[j]
    del ep.nodes[k]
    return j if k > j else j - 1


def _path_from_chain(chain, tol, layer):
    """Build a shape from an ordered chain of world-space segments."""
    nodes = [chain[0][0]]
    edges = []
    for a, b, kind, mid in chain:
        nodes.append(b)
        edges.append((kind, mid))
    closed = len(nodes) > 2 and (nodes[-1] - nodes[0]).length() < tol
    if closed:
        nodes = nodes[:-1]
    allpts = list(nodes)
    for k, m in edges:
        if k == "bezier":
            allpts += list(m)
        elif m is not None:
            allpts.append(m)
    cx = sum(p.x for p in allpts) / len(allpts)
    cy = sum(p.y for p in allpts) / len(allpts)
    def loc(p):
        return Vec2(p.x - cx, p.y - cy)
    local_nodes = [loc(p) for p in nodes]

    if any(k in ("arc", "bezier") for k, _ in edges):
        e_objs = [Edge("bezier", c1=loc(m[0]), c2=loc(m[1])) if k == "bezier"
                  else Edge(k, loc(m) if m is not None else None)
                  for k, m in edges]
        sh = EditablePath(nodes=local_nodes, edges=e_objs, closed=closed)
    elif closed:
        sh = Polygon(points=local_nodes, close_path=True, sharp_corners=True)
    else:
        sh = PathShape(points=local_nodes, close_path=False)
    sh.transform = Transform(x=cx, y=cy)
    sh.layer = layer
    return sh


#: how many near edges the junction ('cross'/'mid') osnaps will chew
#: through in one mouse move -- see _typed_candidates
_CROSS_EDGE_BUDGET = 300


def _point_polyline_dist(p: Vec2, poly) -> float:
    """Shortest distance from point ``p`` to a polyline (list of Vec2)."""
    best = float("inf")
    for i in range(len(poly) - 1):
        a, b = poly[i], poly[i + 1]
        ab = b - a
        d2 = ab.length_sq()
        t = 0.0 if d2 <= 1e-12 else max(0.0, min(1.0, (p - a).dot(ab) / d2))
        best = min(best, (a.lerp(b, t) - p).length())
    return best


def _point_in_poly(p: Vec2, poly) -> bool:
    """Ray-cast point-in-polygon test (poly is a list of Vec2)."""
    n = len(poly)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i].x, poly[i].y
        xj, yj = poly[j].x, poly[j].y
        if (yi > p.y) != (yj > p.y):
            x_cross = xi + (p.y - yi) * (xj - xi) / (yj - yi)
            if p.x < x_cross:
                inside = not inside
        j = i
    return inside


def _segment_shape(kind, wpts, layer):
    """Build a standalone open path for one segment, recentred on its own
    centroid so it has an independent transform for moving."""
    cx = sum(p.x for p in wpts) / len(wpts)
    cy = sum(p.y for p in wpts) / len(wpts)
    local = [Vec2(p.x - cx, p.y - cy) for p in wpts]
    if kind == "arc" and len(local) == 3:
        sh = EditablePath(nodes=[local[0], local[2]],
                          edges=[Edge("arc", local[1])], closed=False)
    elif kind == "bezier" and len(local) == 4:
        sh = EditablePath(nodes=[local[0], local[3]],
                          edges=[Edge("bezier", c1=local[1], c2=local[2])],
                          closed=False)
    else:
        sh = PathShape(points=[local[0], local[-1]], close_path=False)
    sh.transform = Transform(x=cx, y=cy)
    sh.layer = layer
    return sh


class Canvas(QGraphicsView):
    selectionChangedSig = Signal()
    documentChangedSig = Signal()
    # emitted synchronously on EVERY canvas move (documentChangedSig is
    # rate-limited during drags) -- for cheap must-not-go-stale listeners
    # like the Properties geometry fields
    geometryMovedSig = Signal()
    toolFinished = Signal()
    requestSelectTool = Signal()  # Esc with nothing in progress -> pointer
    cursorMoved = Signal(float, float)
    commitRequested = Signal()   # a discrete edit finished -> push undo snapshot
    statusMessage = Signal(str)  # transient hint (live dimensions while drawing)

    def __init__(self, document: Document):
        super().__init__()
        self.doc = document
        self.scene_obj = QGraphicsScene(self)
        # An effectively infinite canvas (Fusion-style). A small scene rect
        # CLAMPS view translation, which silently broke cursor-anchored zoom
        # (the correction pan hit the wall, so points near the view edge slid)
        # and made panning rubber-band at the boundary.
        self.scene_obj.setSceneRect(-100000, -100000, 200000, 200000)
        self.setScene(self.scene_obj)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setResizeAnchor(QGraphicsView.NoAnchor)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        # Rubber-band selects by item SHAPE (outline for shapes), so a box drawn
        # inside a shape selects only the holes there, not the shape itself.
        self.setRubberBandSelectionMode(Qt.IntersectsItemShape)

        self._zoom = 3.0  # px per mm
        self._move_handle = None     # the square that moves the selection
        self._apply_zoom()

        self.tool = SELECT
        # the stitching every new shape starts with: Properties > Stitching >
        # "Use for new shapes" replaces it, and the main window restores the
        # saved one at start-up
        self.new_stitch = StitchSettings(pitch_mm=3.85, inset=3.5)
        self._default_stitch = lambda: copy.deepcopy(self.new_stitch)
        self._current_layer = "Cut"
        self.fillet_radius: Optional[float] = None   # set by the toolbar box
        self.fillet_chamfer: bool = False            # Round vs Chamfer mode
        self.dark = False        # canvas swatches (paper/grid/axis), see theme.py
        self._underlay_item = None   # tracing photo behind the drawing
        self._cal_pts: List[QPointF] = []    # underlay calibration clicks

        # in-progress construction state
        self._start: Optional[QPointF] = None
        self._preview: Optional[QGraphicsPathItem] = None
        self._poly_pts: List[QPointF] = []
        # pen / bezier tool: anchor points + per-anchor out-handle offsets
        self._pen_pts: List[QPointF] = []
        self._pen_handles: List[Optional[QPointF]] = []
        self._pen_drag = False
        self._pen_hud: Optional[QGraphicsPathItem] = None
        self._pen_rmb = False    # a right-click just finished a pen curve
        # multi-click arc / circle tools: collected click points (scene coords)
        self._multi_pts: List[QPointF] = []
        self._moved_during_press = False
        self._suppress_commit = False
        self._suppress_next_release = False
        # value boxes beside the cursor while drawing: created on first use;
        # the last cursor point (snapped) and where it is in the view
        self._vb = None
        self._vb_cursor: Optional[QPointF] = None
        self._vb_view: Optional[QPoint] = None
        self._offset_cursor: Optional[Vec2] = None
        self.hole_tool_diameter = 4.0
        # drawing style: False = click first point, click second point (default);
        # True = press-drag-release. Tunable from the View menu.
        self.drag_to_draw = False
        self._handles: List[VertexHandle] = []
        self._edit_owner = None
        self._resize_handles = []
        self._active_resize = None   # handle currently being dragged
        # Hold strong Python refs to every scene item we create. PySide6 can
        # otherwise garbage-collect a live item's wrapper and free the C++
        # object while it is still selected -> crash in clearSelection().
        self._live = set()
        self._snap_cache = None   # static snap nodes captured at drag start
        self._snap_lines = None   # ...and the lines it lands on (_guide_lines)
        self._snap_held = None    # what a dragged piece sits on (snap_move)
        self._press_vp = None     # where a Select press was (viewport px)...
        self._release_dragged = False   # ...and whether its release is a drag
        self._vertex_snap = None  # a node drag's targets (see begin_node_snap)
        self._snap_grid = None    # same nodes bucketed for O(1) lookup
        self._snap_cell = 1.0     # grid cell size == snap threshold (mm)
        self._snap_idx = None     # scene-wide hover snap index (see _snap_index)
        self._xings_memo = None   # last _all_intersections answer (see there)
        self._selected_other = 0  # selected holes / seams / dimensions
        # shape items paint through a device-coordinate pixmap cache (see
        # _set_cache_mode); off only for the render-equivalence test
        self.item_cache = True
        # Qt's default pixmap cache (10 MB) holds a handful of screens; give
        # the item caches of a big drawing room, or they evict one another
        QPixmapCache.setCacheLimit(max(QPixmapCache.cacheLimit(), 192 * 1024))
        self._group_drag = None   # active move-group drag state
        self._moved_ids = set()   # shapes moved since the last refresh
        self._moved_items = set() # items moved since the last commit
        self._keepout_sig = frozenset()
        self._group_driving = False   # snap_move is repositioning members
        self._last_move_refresh = 0.0     # rate-limit for item_moved refresh
        self._move_refresh_pending = False
        # interactive Offset tool state (armed shape + live preview)
        self._offset_item = None          # the ShapeItem being offset
        self._offset_pts = []             # its world outline (flattened)
        self._offset_closed = True
        self._offset_dist = 0.0           # live signed distance (mm)
        self._offset_preview = None       # dashed QGraphicsPathItem
        self._nonmovable_members = []   # items we temporarily froze for a group drag
        self.line_width = 1.0     # on-screen outline stroke width (cosmetic px)
        # colour of the line/outline WHILE drawing (the live preview), for
        # visibility over a tracing photo. The finished shape reverts to its
        # layer colour -- this only tints the in-progress preview. None -> the
        # default bright blue.
        self.draw_color: Optional[QColor] = None
        self._default_preview_color = QColor(30, 140, 255)
        # when True, dragging a resize grip keeps the shape's aspect ratio;
        # holding Shift inverts it (so Shift always toggles aspect-lock).
        self.aspect_lock = False
        # Perfect fit: the resize grips, and the rectangle / circle / oval
        # tools, snap to sizes where every stitch gap is exactly the pitch
        # (leathercad.perfectfit). Off by default; a toolbar toggle.
        self.perfect_fit = False

        # snapping -- grid and node snapping toggle independently
        self.snap_to_nodes = True    # ends / midpoints / centres / intersections
        self.snap_to_grid = True
        self.snap_grid = 1.0         # mm
        self._snap_marker: Optional[QGraphicsPathItem] = None
        self._src_marker: Optional[QGraphicsPathItem] = None   # see snap_move
        self._node_hl: Optional[QGraphicsPathItem] = None
        self._trim_hover: Optional[QGraphicsPathItem] = None
        self._align_guides: List[QGraphicsLineItem] = []

        self._selchg_emit_pending = False
        self._selected_shapes = set()     # live tally for O(1) resize-grip test
        self._resize_group = []           # sibling items scaled with a group resize
        self._resize_group_base = None    # baseline snapshot captured on drag start
        self._suspend_move_refresh = False   # set during bulk creates (duplicate)
        self._selrot_pending = False
        self._multi_toggle = None       # (item, was_selected) on Ctrl-press
        self._had_keepouts = False
        self._sel_batch = 0             # >0 while selecting many at once
        self._grips_pending = False     # a deferred grip refresh is queued
        self.scene_obj.selectionChanged.connect(self._emit_selection_changed)

    # -- zoom / view ----------------------------------------------------
    def _apply_zoom(self) -> None:
        self.setTransform(QTransform().scale(self._zoom, -self._zoom))
        self._update_cache_modes()
        if self._move_handle is not None and _alive(self._move_handle):
            self._move_handle.refresh_visible()

    # A piece drawn larger than this on screen (px) paints directly: its
    # device cache would be viewport-sized, and a few of those thrash the
    # pixmap cache at high zoom, where direct painting is cheap anyway.
    _CACHE_MAX_PX = 1400

    def _set_cache_mode(self, it) -> None:
        """Device-coordinate pixmap cache for a shape item: panning and
        box-selecting then blit cached pixels instead of re-stroking every
        400-point traced outline (8-11 fps on a 150-piece import; now the
        refresh rate). Zooming re-renders, so the zoom-dependent hole dots
        stay right. Anything that changes how an item paints must call
        ``update()`` on the item, not just on the scene -- see
        ``_repaint_items``."""
        if not isinstance(it, ShapeItem) or not _alive(it):
            return
        r = it.boundingRect()
        big = max(r.width(), r.height()) * self._zoom > self._CACHE_MAX_PX
        mode = (QGraphicsItem.CacheMode.DeviceCoordinateCache
                if getattr(self, "item_cache", True) and not big
                else QGraphicsItem.CacheMode.NoCache)
        if it.cacheMode() != mode:
            it.setCacheMode(mode)

    def _update_cache_modes(self) -> None:
        for it in list(getattr(self, "_live", ())):
            if isinstance(it, ShapeItem) and _alive(it):
                it.refresh_pad()        # the cosmetic stroke's width in mm moved
                self._set_cache_mode(it)

    def _repaint_items(self) -> None:
        """Mark every drawing item dirty. A scene-wide update alone redraws a
        device-cached shape from its cached pixels, so a style change (line
        width, a colour) has to reach each item."""
        for it in list(self._live):
            if _alive(it):
                it.update()
        self.scene_obj.update()

    ZOOM_MIN = 0.05     # px per mm -- far enough out for a whole belt
    ZOOM_MAX = 120.0

    def wheelEvent(self, event):
        # Fusion-style zoom: the scene point under the cursor stays under the
        # cursor (zoom about the mouse, not the view centre).
        self.zoom_at(event.position().toPoint(),
                     1.0015 ** event.angleDelta().y())

    def zoom_at(self, view_pos, factor: float) -> None:
        old = self.mapToScene(view_pos)
        self._zoom = max(self.ZOOM_MIN, min(self.ZOOM_MAX, self._zoom * factor))
        self._apply_zoom()
        new = self.mapToScene(view_pos)
        delta = new - old
        self.translate(delta.x(), delta.y())

    def fit_to_content(self) -> None:
        rect, guides = QRectF(), QRectF()
        for it in self.scene_obj.items():
            # the drawing only: not the tracing photo, grips or previews, and
            # not construction guides -- a ruler guide spans the whole view,
            # so each one zoomed the view further out
            if not isinstance(it, (ShapeItem, StitchLineItem, HoleItem,
                                   TextItem, DimensionItem)):
                continue
            if not it.isVisible():
                continue
            # a shape's scene rect carries a zoom-dependent stroke pad (see
            # ShapeItem.refresh_pad); fit to the drawing itself, so fitting
            # twice gives the same view
            r = (it.mapRectToScene(it.content_rect()) if isinstance(it, ShapeItem)
                 else it.sceneBoundingRect())
            if isinstance(it, ShapeItem) and getattr(it.model, "construction",
                                                     False):
                guides = guides.united(r)
                continue
            rect = rect.united(r)
        if rect.isNull():
            rect = guides                 # nothing but guides: show those
        if rect.isNull():
            rect = QRectF(-50, -50, 100, 100)
        rect = rect.adjusted(-15, -15, 15, 15)
        vw = max(1, self.viewport().width())
        vh = max(1, self.viewport().height())
        self._zoom = max(self.ZOOM_MIN, min(self.ZOOM_MAX,
                                            min(vw / rect.width(),
                                                vh / rect.height())))
        self._apply_zoom()
        self.centerOn(rect.center())

    # -- snapping -------------------------------------------------------
    def _snap_candidates(self, exclude=None):
        """Snap points for a drag, minus the item(s) being dragged.

        Served from the cached index rather than re-deriving every item's nodes:
        that re-derivation was the whole cost of grabbing a piece (~138 ms on a
        dense import, i.e. a visible hitch on every single drag).

        Every point is kept, however busy the drawing: a drag buckets them by
        where they are (_build_snap_grid), so a mouse move looks only at the
        few near the point it moves. Above 6,000 points they used to be
        thinned to every Nth, and as a piece's points run corner, midpoint,
        corner, midpoint, ... an even N left some pieces none of their
        corners and others none of their midpoints, and which ones changed
        whenever anything else was moved: a piece dragged up to the one
        above it snapped only to the middles of that one's curve."""
        excl = exclude if isinstance(exclude, (set, list, tuple)) else {exclude}
        idx = self._snap_index()
        pts = []
        for it, own in idx["by_owner"].items():
            if it in excl:
                continue
            pts.extend(p for p, _kind in own)
        return pts

    def snap(self, pos: QPointF):
        """Return (snapped QPointF, is_node_snap). Pure -- no visuals."""
        p, vtx, _guides, _kind = self._smart_snap(pos)
        return p, vtx

    def _smart_snap(self, pos: QPointF):
        """Snap the cursor. Node snapping and grid snapping toggle
        independently: node snap catches ends / midpoints / centres /
        intersections (and alignment with them); grid snap rounds to the grid.
        With node snap on and grid snap off, points that aren't on a node stay
        free. Returns (snapped QPointF, is_node_snap, guides, kind) where kind is
        'center'|'end'|'mid'|'cross'|'align'|'grid'|None."""
        guides = []
        gridok = self.snap_to_grid and self.snap_grid > 0
        thr = 10.0 / self._zoom          # ~10 px in mm

        if self.snap_to_nodes:
            near = Vec2(pos.x(), pos.y())
            # only the cursor's own neighbourhood can win the direct snap; the
            # wider-reaching alignment pass is served separately (step 2) so
            # neither has to walk every node in the scene
            cands = self._typed_candidates(near, thr * 1.5,
                                           point_radius=thr * 1.5)

            # 1. direct point snap wins (end / midpoint / centre / intersection).
            # High-value osnaps (intersection, endpoint, centre, hole centre) are
            # made "stickier" with a priority weight so you don't have to hover
            # pixel-perfect on a centre to catch it over a closer quadrant/edge.
            best, best_score, best_d, best_kind = None, thr, thr, None
            for c, kind in cands:
                d = ((pos.x() - c.x) ** 2 + (pos.y() - c.y) ** 2) ** 0.5
                if d >= thr:
                    continue
                score = d * _SNAP_PRIO.get(kind, 1.0)
                if score < best_score:
                    best_score, best_d, best, best_kind = score, d, c, kind
            if best is not None:
                return QPointF(best.x, best.y), True, guides, best_kind

            # 1a. the line or arc being drawn goes through an outline right
            # here: end it exactly on that outline, anywhere along an edge
            # (only an edge's corners, midpoint and crossings with other
            # outlines used to snap, so a line or arc couldn't be ended on it)
            x = self._crossing_snap(near, thr)
            if x is not None:
                return QPointF(x.x, x.y), True, guides, "cross"

            # 1b. snap onto the body of a nearby construction/guide line -- the
            # "nearest point on line" osnap, so a diagonal guide is snappable
            # along its whole length, not just at its end/mid nodes.
            foot = self._nearest_on_guide(near, thr)
            if foot is not None:
                return QPointF(foot.x, foot.y), True, guides, "edge"

            # 2. alignment snap: lock x and/or y to an aligned KEY point (ends /
            # centres / midpoints) that's reasonably close -- not every stitch
            # hole or intersection, which would put guides everywhere.
            lim = 300.0 / self._zoom
            ax, ay = self._nearest_aligned(pos, near, lim, thr, cands)
            if ax is not None or ay is not None:
                g = self.snap_grid
                nx = ax.x if ax else (round(pos.x() / g) * g if gridok else pos.x())
                ny = ay.y if ay else (round(pos.y() / g) * g if gridok else pos.y())
                if ax is not None:
                    guides.append((ax, "v"))
                if ay is not None:
                    guides.append((ay, "h"))
                return QPointF(nx, ny), True, guides, "align"

        # 3. grid snap (only if enabled)
        if gridok:
            g = self.snap_grid
            return QPointF(round(pos.x() / g) * g, round(pos.y() / g) * g), \
                False, guides, "grid"

        # 4. free
        return pos, False, guides, None

    # -- spatial snap index ----------------------------------------------
    # Hovering used to re-gather every snap node and every outline segment in
    # the scene on EVERY mouse move: on a traced 177-piece DXF that was 77,815
    # points rebuilt per move (~240 ms) plus a full-scene edge scan (~150 ms),
    # so the cursor ran at ~2 fps. The scene is now indexed once and bucketed
    # into cells, so a move only looks at the cursor's neighbourhood.

    def _item_snap_sig(self, it):
        """One item's geometry + placement fingerprint, or None if it never
        snaps. ``ShapeItem._outline`` / ``_snap_typed_local`` are replaced
        wholesale by ``sync_from_model`` -- and kept as they are when nothing
        moved -- so their identity changes exactly when geometry does, the
        same trick ``world_outline`` relies on. The index pins the objects it
        fingerprinted, so a stale id can't be recycled underneath us and
        silently validate a dead entry."""
        if isinstance(it, ShapeItem):
            p = it.pos()
            t = it.model.transform
            # _holes is a fresh object on every sync, so a stitch-only edit
            # (pitch, an unsewn edge, a keep-out) re-indexes the hole points
            # even though the outline object is kept
            return (id(it._outline), len(it._outline),
                    id(getattr(it, "_snap_typed_local", None)),
                    id(getattr(it, "_holes", None)),
                    len(getattr(it, "_hole_locals", ())),
                    round(p.x(), 6), round(p.y(), 6),
                    round(getattr(t, "rotation", 0.0), 6),
                    bool(getattr(t, "mirror_x", False)))
        if isinstance(it, StitchLineItem):
            return (id(it.line.points), len(it.line.points))
        if isinstance(it, HoleItem):
            h = it.hole.point
            return (round(h.x, 6), round(h.y, 6))
        if isinstance(it, TextItem):
            p = it.pos()
            return (id(it), round(p.x(), 6), round(p.y(), 6))
        return None

    def _snap_signature(self):
        """``{id(item): (item, fingerprint)}`` for every visible item that
        snaps. Hidden layers don't snap (and toggling one changes it)."""
        sig = {}
        for it in self.scene_obj.items():
            if not it.isVisible():
                continue
            s = self._item_snap_sig(it)
            if s is not None:
                sig[id(it)] = (it, s)
        return sig

    # an edge spanning more cells than this is kept in a flat list every
    # query also scans, instead of being bucketed into all of them
    _SPREAD_CELLS = 64

    def _snap_index(self):
        """Snap points and outline edges, bucketed into a uniform grid.

        Rebuilt only when ``_snap_signature`` changes -- and when only some
        items changed (a drag, a nudge, a delete, a new piece) it is patched
        instead: those items' points and edges leave the grid and come back,
        the rest stay put. The full rebuild re-derived every item's world
        nodes and outline, 0.3-0.5 s on a big file, on the first press after
        any edit."""
        sig = self._snap_signature()
        idx = getattr(self, "_snap_idx", None)
        if idx is not None:
            old = idx["sig"]
            if old == sig:
                return idx
            changed = [oid for oid, rec in sig.items()
                       if oid not in old or old[oid][1] != rec[1]]
            gone = [oid for oid in old if oid not in sig]
            # a patch keeps the grid's cell size; once the drawing's extent
            # has outgrown (or shrunk under) it by half, rebuild instead
            cell_now = self._index_cell(sig)
            fits = 0.5 <= cell_now / idx["cell"] <= 2.0
            if fits and len(changed) + len(gone) <= max(16, len(sig) // 4):
                for oid in gone:
                    self._index_remove(idx, oid)
                for oid in changed:
                    self._index_remove(idx, oid)
                    self._index_insert(idx, sig[oid][0])
                self._index_finish(idx, sig)
                return idx
        Canvas._index_serial += 1
        idx = {"cell": self._index_cell(sig), "pgrid": {}, "egrid": {},
               "spread": [], "owners": {}, "gen": 0,
               "serial": Canvas._index_serial}
        for it, _s in sig.values():
            self._index_insert(idx, it)
        self._index_finish(idx, sig)
        self._snap_idx = idx
        return idx

    _index_serial = 0        # every full build gets a fresh number (memo keys)

    @staticmethod
    def _index_cell(sig) -> float:
        """Cell size from the content's own extent: ~256 cells across, clamped."""
        xs, ys = [], []
        for it, _s in sig.values():
            r = it.sceneBoundingRect()
            xs.extend((r.left(), r.right()))
            ys.extend((r.top(), r.bottom()))
        if not xs:
            return 1.0
        span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
        return min(50.0, max(0.5, span / 256.0))

    @staticmethod
    def _item_snap_nodes(it):
        """(typed snap points, outline polyline) of one item, world space."""
        own, poly = None, None
        if isinstance(it, (ShapeItem, TextItem)):
            own = it.world_snap_nodes_typed()
        elif isinstance(it, StitchLineItem):
            own = [(p, "end") for p in it.line.points]
        elif isinstance(it, HoleItem):
            own = [(it.hole.point, "center")]
        if isinstance(it, ShapeItem):
            poly = it.world_outline()
        elif isinstance(it, StitchLineItem):
            poly = [Vec2(p.x, p.y) for p in it.line.points]
        return own or [], poly

    def _index_insert(self, idx, it) -> None:
        own, poly = self._item_snap_nodes(it)
        cell = idx["cell"]
        oid = id(it)
        pgrid, egrid = idx["pgrid"], idx["egrid"]
        pcells = []
        for entry in own:
            p = entry[0]
            c = (int(p.x // cell), int(p.y // cell))
            pgrid.setdefault(c, []).append(entry)
            pcells.append(c)
        edges, ecells, spread = [], [], []
        if poly and len(poly) >= 2:
            for k in range(len(poly) - 1):
                a, b = poly[k], poly[k + 1]
                e = (a, b, oid)
                edges.append(e)
                ix0, ix1 = sorted((int(a.x // cell), int(b.x // cell)))
                iy0, iy1 = sorted((int(a.y // cell), int(b.y // cell)))
                if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > self._SPREAD_CELLS:
                    spread.append(e)    # always considered; kept rare by design
                    continue
                for ix in range(ix0, ix1 + 1):
                    for iy in range(iy0, iy1 + 1):
                        egrid.setdefault((ix, iy), []).append(e)
                        ecells.append((ix, iy))
        idx["spread"].extend(spread)
        idx["owners"][oid] = {
            "item": it, "pts": own, "edges": edges, "pcells": pcells,
            "ecells": ecells, "spread": bool(spread),
            # pin the objects whose ids the signature fingerprinted
            "refs": (getattr(it, "_outline", None),
                     getattr(it, "_snap_typed_local", None),
                     getattr(it, "_holes", None),
                     getattr(getattr(it, "line", None), "points", None)),
        }

    def _index_remove(self, idx, oid) -> None:
        rec = idx["owners"].pop(oid, None)
        if rec is None:
            return
        pgrid, egrid = idx["pgrid"], idx["egrid"]
        mine = {id(e) for e in rec["pts"]}
        for c in set(rec["pcells"]):
            lst = [e for e in pgrid.get(c, ()) if id(e) not in mine]
            if lst:
                pgrid[c] = lst
            else:
                pgrid.pop(c, None)
        for c in set(rec["ecells"]):
            lst = [e for e in egrid.get(c, ()) if e[2] != oid]
            if lst:
                egrid[c] = lst
            else:
                egrid.pop(c, None)
        if rec["spread"]:
            idx["spread"] = [e for e in idx["spread"] if e[2] != oid]

    def _index_finish(self, idx, sig) -> None:
        """The flat views over the grid: every point and edge, the per-owner
        map (drag exclusion) and the alignment arrays -- the alignment pass
        wants the nearest point sharing the cursor's x (or y) anywhere within
        reach, a cross-shaped query a disc-shaped grid can't serve, so they
        are sorted once and bisected."""
        pts, edges, by_owner = [], [], {}
        for rec in idx["owners"].values():
            pts.extend(rec["pts"])
            edges.extend(rec["edges"])
            if rec["pts"]:
                by_owner[rec["item"]] = rec["pts"]
        align = [(p, k) for p, k in pts if k not in ("hole", "cross")]
        axs = sorted(align, key=lambda t: t[0].x)
        ays = sorted(align, key=lambda t: t[0].y)
        idx.update(sig=sig, pts=pts, edges=edges, axs=axs,
                   axv=[t[0].x for t in axs], ays=ays,
                   ayv=[t[0].y for t in ays], by_owner=by_owner)
        idx["gen"] += 1

    def _nearest_aligned(self, pos, near: Vec2, lim: float, thr: float,
                         extra):
        """Nearest alignment partner in x and in y: the point whose x (or y)
        matches the cursor's most closely, within ``thr``, and itself no farther
        than ``lim`` away. Walks outward from a bisection instead of scanning
        every node in the scene."""
        import bisect
        idx = self._snap_index()
        px, py = pos.x(), pos.y()
        best = [None, None]                 # (x-aligned, y-aligned)
        bestd = [thr, thr]
        for axis, (vals, items, cur) in enumerate(
                ((idx["axv"], idx["axs"], px), (idx["ayv"], idx["ays"], py))):
            i = bisect.bisect_left(vals, cur)
            lo, hi = i - 1, i
            while True:
                cand = None
                dl = abs(cur - vals[lo]) if lo >= 0 else None
                dh = abs(vals[hi] - cur) if hi < len(vals) else None
                if dl is None and dh is None:
                    break
                if dh is None or (dl is not None and dl <= dh):
                    cand, d = items[lo], dl
                    lo -= 1
                else:
                    cand, d = items[hi], dh
                    hi += 1
                if d >= bestd[axis]:        # sorted: nothing closer remains
                    break
                if (cand[0] - near).length() <= lim:
                    bestd[axis], best[axis] = d, cand[0]
        # per-move candidates (junction midpoints) aren't in the index
        for c, kind in extra:
            if kind in ("hole", "cross") or (c - near).length() > lim:
                continue
            if abs(c.x - px) < bestd[0]:
                bestd[0], best[0] = abs(c.x - px), c
            if abs(c.y - py) < bestd[1]:
                bestd[1], best[1] = abs(c.y - py), c
        return best[0], best[1]

    @staticmethod
    def _cells_for(near: Vec2, radius: float, cell: float):
        """Grid cells covering the query circle, or None if it covers so much
        that scanning the whole index is cheaper."""
        ix0, ix1 = int((near.x - radius) // cell), int((near.x + radius) // cell)
        iy0, iy1 = int((near.y - radius) // cell), int((near.y + radius) // cell)
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 4096:
            return None
        return [(ix, iy)
                for ix in range(ix0, ix1 + 1) for iy in range(iy0, iy1 + 1)]

    def _indexed_points(self, near: Vec2, radius, idx=None):
        """Snap points whose cell is within ``radius`` (a superset -- every
        caller already filters by exact distance). ``radius=None`` -> all."""
        idx = idx if idx is not None else self._snap_index()
        if radius is None:
            return idx["pts"]
        cells = self._cells_for(near, radius, idx["cell"])
        if cells is None:
            return idx["pts"]
        pgrid = idx["pgrid"]
        out = []
        for c in cells:
            out.extend(pgrid.get(c, ()))
        return out

    def _indexed_edges(self, near: Vec2, radius: float, idx=None):
        """Candidate outline edges near ``near`` (a superset, de-duplicated)."""
        idx = idx if idx is not None else self._snap_index()
        cells = self._cells_for(near, radius, idx["cell"])
        if cells is None:
            return idx["edges"]
        egrid = idx["egrid"]
        out, seen = list(idx["spread"]), set()
        for c in cells:
            for e in egrid.get(c, ()):
                k = id(e)
                if k not in seen:
                    seen.add(k)
                    out.append(e)
        return out

    def _typed_candidates(self, near: Vec2, radius: float, point_radius=None,
                          idx=None):
        """All snap targets as (Vec2, kind): shape nodes (typed), seam points,
        hole centres, nearby outline intersections ('cross') and the midpoints
        of the sub-segments those intersections carve out ('mid').

        ``point_radius`` bounds the node candidates (``None`` = the whole
        scene); ``radius`` bounds the intersection work, as before. ``idx``:
        an index to look in instead of the scene's (a node drag's, without
        the shape being edited)."""
        if idx is None:
            idx = self._snap_index()      # resolve ONCE for the whole query
        out = list(self._indexed_points(near, point_radius, idx))
        edges = self._edges_near(near, radius, idx)
        # Zoomed out over dense artwork the snap radius can swallow thousands of
        # segments, and junction osnaps stop being meaningful there anyway (you
        # can't see, let alone aim at, individual crossings). Keep the closest
        # few so the osnap still works on whatever is actually under the cursor,
        # and the cost stays bounded instead of running to seconds per move.
        if len(edges) > _CROSS_EDGE_BUDGET:
            edges = sorted(
                edges, key=lambda e: _point_polyline_dist(near, [e[0], e[1]])
            )[:_CROSS_EDGE_BUDGET]
        out.extend((x, "cross")
                   for x in self._intersection_candidates(edges, near, radius,
                                                          idx))
        # cutters=None -> each edge looks up only the edges sharing its own
        # cells, which is where a crossing could possibly be
        out.extend((p, "mid")
                   for p in self._split_midpoints(edges, None, near, radius,
                                                  idx))
        return out

    def _all_edges(self):
        """Every outline segment (a, b, owner) in the scene. Served from the
        cached snap index, so callers no longer rebuild it per mouse move (and
        it no longer has to stop at an arbitrary 4000-segment cap to stay
        responsive -- the index makes the full set cheap)."""
        return self._snap_index()["edges"]

    @staticmethod
    def _is_guide_item(it) -> bool:
        """Whether a point snaps onto ``it`` anywhere along it (the 'nearest'
        osnap): a construction line or ruler guide, an open line, a seam.
        Not a closed outline -- that would fire all over solid pieces."""
        if isinstance(it, ShapeItem):
            m = it.model
            return bool(getattr(m, "construction", False) or (
                isinstance(m, PathShape)
                and not getattr(m, "close_path", False)))
        return isinstance(it, StitchLineItem)

    def _nearest_on_guide(self, near: Vec2, radius: float, exclude=None):
        """Nearest point on a construction line or open guide line within
        ``radius`` (the 'nearest' osnap). Skips closed shape outlines so it
        doesn't fire all over solid pieces -- only guides/lines -- and
        ``exclude`` (the shape whose node is being dragged). A hidden layer's
        lines don't snap, as its points don't."""
        best, best_d = None, radius
        for it in self.scene_obj.items():
            if (it is exclude or not it.isVisible()
                    or not self._is_guide_item(it)):
                continue
            if isinstance(it, ShapeItem):
                poly = [Vec2(p.x, p.y) for p in it.model.world_polyline()[0]]
            else:
                poly = [Vec2(p.x, p.y) for p in it.line.points]
            for k in range(len(poly) - 1):
                a, b = poly[k], poly[k + 1]
                ab = b - a
                d2 = ab.length_sq()
                if d2 <= 1e-12:
                    continue
                t = max(0.0, min(1.0, (near - a).dot(ab) / d2))
                foot = a.lerp(b, t)
                d = (foot - near).length()
                if d < best_d:
                    best_d, best = d, foot
        return best

    def _guide_lines(self, exclude):
        """The lines a dragged piece or grip lands on anywhere along (see
        _is_guide_item), taken once at the press: ``(snap index, ids of
        their items)``, without ``exclude`` -- an item, or the set being
        dragged -- or None when there are none. Read by _foot_on_lines.
        (The index leaves hidden layers out; whatever it re-indexes during
        the drag belongs to the dragged items, which aren't in the ids.)"""
        excl = exclude if isinstance(exclude, (set, list, tuple)) else {exclude}
        idx = self._snap_index()
        ids = frozenset(oid for oid, rec in idx["owners"].items()
                        if rec["item"] not in excl
                        and self._is_guide_item(rec["item"]))
        return (idx, ids) if ids else None

    def _foot_on_lines(self, p: Vec2, radius: float, lines):
        """The nearest point within ``radius`` of ``p`` on ``lines`` (from
        _guide_lines), or None."""
        if lines is None:
            return None
        idx, ids = lines
        best, best_d = None, radius
        for a, b, oid in self._indexed_edges(p, radius, idx):
            if oid not in ids:
                continue
            ab = b - a
            d2 = ab.length_sq()
            if d2 <= 1e-12:
                continue
            t = max(0.0, min(1.0, (p - a).dot(ab) / d2))
            foot = a.lerp(b, t)
            d = (foot - p).length()
            if d < best_d:
                best_d, best = d, foot
        return best

    # -- where the line or arc being drawn crosses an outline ---------------
    def _drawing_from(self):
        """What the point about to be placed will end, while something is
        being drawn: ``("ray", a)`` -- a straight segment from ``a`` (a line,
        a polyline's or pen path's next segment, a measure, the dashed line
        to an arc's or circle's second point); ``("circle", p, q)`` -- the
        circle through ``p``, ``q`` and the point (a 3-point arc's end, a
        3-point circle's last point); ``("ring", c, r)`` -- a centre arc's
        end, on its circle. None when the point starts something."""
        t = self.tool
        if self._chain_tool():               # a line's, polygon's, seam's
            return ("ray", self._poly_pts[-1]) if self._poly_pts else None
        if t in (LINE, CONSTRUCTION, MEASURE, DIMENSION):
            return ("ray", self._start) if self._start is not None else None
        if t == PEN:
            if not self._pen_pts or self._pen_drag:
                return None
            if self._pen_handles and self._pen_handles[-1] is not None:
                return None                  # a curve leaves the last anchor
            return ("ray", self._pen_pts[-1])
        pts = self._multi_pts if t in _MULTI_TOOLS else None
        if not pts:
            return None
        if len(pts) == 1:
            return ("ray", pts[0])
        if t in (ARC3, CIRCLE3):
            return ("circle", pts[0], pts[1])
        if t == ARCCENTER:
            c, s = pts[0], pts[1]
            return ("ring", c, math.hypot(s.x() - c.x(), s.y() - c.y()))
        return None

    def _crossing_snap(self, near: Vec2, thr: float):
        """The point within ``thr`` of the cursor ``near`` where the line or
        arc being drawn goes through another outline, so it can be ended
        exactly on an edge anywhere along it. A 3-point arc's end lands where
        the arc it shows crosses the edge, so it keeps the curve it showed; a
        centre arc's end, where its circle does. None when nothing is being
        drawn or nothing is crossed nearby."""
        g = self._drawing_from()
        if g is None:
            return None
        from leathercad.trim import _Piece
        if g[0] == "ray":
            return self._ray_crossing(Vec2(g[1].x(), g[1].y()), near, thr)
        if g[0] == "circle":
            p, q = Vec2(g[1].x(), g[1].y()), Vec2(g[2].x(), g[2].y())
            cr = arc_through(p, q, near)
            if cr is None:
                return None
            c, r = cr[0], cr[1]
            focus, avoid = near, (p, q)
        else:                                          # "ring"
            c, r = Vec2(g[1].x(), g[1].y()), g[2]
            v = near - c
            if v.length() <= 1e-9:
                return None
            focus, avoid = c + v * (r / v.length()), ()
        if r <= 1e-9:
            return None
        # that circle, a little way either side of the end
        th = math.atan2(focus.y - c.y, focus.x - c.x)
        dth = min(0.9 * math.pi, 2.0 * thr / r)

        def on(ang):
            return Vec2(c.x + r * math.cos(ang), c.y + r * math.sin(ang))

        drawn = _Piece("arc", on(th - dth), on(th + dth), on(th))
        return self._drawn_crossing(drawn, focus, thr, avoid)

    def _ray_crossing(self, a: Vec2, p: Vec2, thr: float, idx=None):
        """Where the straight line from ``a`` through ``p``, and on a little
        past it, crosses an outline within ``thr`` of ``p`` -- or None. (A
        crossing right on ``a``, where it starts, doesn't count.)"""
        from leathercad.trim import _Piece
        d = p - a
        n = d.length()
        if n <= 1e-9:
            return None
        drawn = _Piece("line", a, a + d * ((n + 2.0 * thr) / n))
        return self._drawn_crossing(drawn, p, thr, avoid=(a,), idx=idx)

    def _drawn_crossing(self, drawn, focus: Vec2, thr: float, avoid=(),
                        idx=None):
        """The point nearest ``focus``, within ``thr``, where the trim piece
        ``drawn`` crosses another outline or seam -- on the outline's true
        lines, arcs and curves (as Trim cuts), not its flattened copy, so a
        line ended on a curve lies on it. Points within a hair of ``avoid``
        (where the drawing started) don't count. None if there's none.
        ``idx``: the index to look in, when not the scene's."""
        from leathercad.trim import _cross, _in_box
        if idx is None:
            idx = self._snap_index()
        owners = idx["owners"]
        best, best_d, seen = None, thr, set()
        for _a, _b, oid in self._edges_near(focus, thr, idx):
            if oid in seen:
                continue
            seen.add(oid)
            rec = owners.get(oid)
            if rec is None:
                continue
            for piece in self._true_pieces(rec["item"]):
                if not _in_box(focus, piece.box, thr):
                    continue
                if isinstance(piece, _LazyBezier):
                    piece = piece.piece()
                for _f, x in _cross(piece, drawn):
                    d = (x - focus).length()
                    if d < best_d and all((x - v).length() > 1e-6
                                          for v in avoid):
                        best, best_d = x, d
        return best

    def _true_pieces(self, it):
        """``it``'s outline as its true lines, arcs and curves (world-space
        trim pieces). Built once, and again only when the item changes: a
        traced curve's pieces are too dear to rebuild on every mouse move."""
        from leathercad.trim import _Piece, _piece_from
        fp = self._item_snap_sig(it)
        cache = getattr(self, "_piece_cache", None)
        if cache is None:
            cache = self._piece_cache = {}
        hit = cache.get(id(it))
        if hit is not None and hit[0] is it and hit[1] == fp:
            return hit[2]
        pieces = []
        if isinstance(it, ShapeItem):
            for k, pts in self._segments_world(it.model):
                if len(pts) < 2:
                    continue
                if k == "bezier":            # built when the pointer nears it
                    if max((q - pts[0]).length() for q in pts) > 1e-9:
                        pieces.append(_LazyBezier(list(pts)))
                    continue
                pc = _piece_from(k, list(pts))
                if pc.length > 1e-9:
                    pieces.append(pc)
        elif isinstance(it, StitchLineItem):
            pts = [Vec2(p.x, p.y) for p in it.line.points]
            if getattr(it.line, "closed", False) and len(pts) > 2:
                pts.append(pts[0])
            pieces = [pc for pc in (_Piece("line", pts[i], pts[i + 1])
                                    for i in range(len(pts) - 1))
                      if pc.length > 1e-9]
        if len(cache) > 512:
            cache.clear()
        cache[id(it)] = (it, fp, pieces)
        return pieces

    def _edges_near(self, near: Vec2, radius: float, idx=None):
        """Outline edges (a, b, owner) within ``radius`` of ``near``. Same exact
        distance test as before -- the index just narrows what has to be tested
        from every segment in the scene to the cursor's own cells."""
        return [e for e in self._indexed_edges(near, radius, idx)
                if _point_polyline_dist(near, [e[0], e[1]]) <= radius]

    def _intersection_candidates(self, edges, near: Vec2, radius: float,
                                 idx=None):
        """Points where two different outlines cross near the cursor.

        Each near edge is only tested against the edges sharing its own grid
        cells rather than against every other near edge: on a dense import the
        all-pairs version was ~2.3M tests (seconds) when zoomed out. Nothing is
        lost -- an intersection within ``radius`` puts BOTH edges within
        ``radius``, so both are in ``edges``, and two segments can only cross
        inside a cell they share. Results are de-duplicated by position."""
        from leathercad.trim import _seg_intersect
        found = {}
        for e in edges:
            a, b, owner = e
            for c, d, o2 in self._cutters_for_edge(e, idx):
                if o2 == owner:
                    continue                       # same object
                x = _seg_intersect(a, b, c, d)
                if x is not None and (x - near).length() <= radius:
                    found[(round(x.x, 9), round(x.y, 9))] = x
        return list(found.values())

    def _cutters_for_edge(self, e, idx=None):
        """Edges that could possibly cross ``e`` -- i.e. those sharing one of its
        grid cells. Two segments can only intersect where their boxes overlap,
        so this loses nothing, but it stops every near edge being tested against
        the whole neighbourhood (118 x 4528 = 534k pointless tests, ~1.1 s, on a
        dense traced import -- and it was returning nothing at all).

        Pass ``idx`` when calling this in a loop: re-resolving the index per
        edge re-validates the whole-scene signature every time, which on its own
        cost ~1.2 s per mouse move."""
        idx = idx if idx is not None else self._snap_index()
        cell, egrid = idx["cell"], idx["egrid"]
        a, b, _o = e
        ix0, ix1 = sorted((int(a.x // cell), int(b.x // cell)))
        iy0, iy1 = sorted((int(a.y // cell), int(b.y // cell)))
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 256:
            return idx["edges"]
        out, seen = list(idx["spread"]), set()
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                for o in egrid.get((ix, iy), ()):
                    k = id(o)
                    if k not in seen:
                        seen.add(k)
                        out.append(o)
        return out

    def _split_midpoints(self, edges, cutters, near: Vec2, radius: float,
                         idx=None):
        """Midpoints of the pieces an edge (near the cursor) is cut into by every
        other outline in the scene -- e.g. a line bisected by a construction line
        gives you the 1/4 and 3/4 points, snappable even when you hover on the
        sub-segment far from the crossing (the junctions are real 'nodes').

        ``cutters=None`` looks each edge's possible cutters up in the spatial
        index instead of testing it against a flat list."""
        from leathercad.trim import _seg_intersect
        out = []
        for a, b, owner in edges:
            ab = b - a
            length2 = ab.length_sq()
            if length2 <= 1e-12:
                continue
            ts = [0.0, 1.0]
            for c, d, o2 in (self._cutters_for_edge((a, b, owner), idx)
                             if cutters is None else cutters):
                if o2 == owner:
                    continue
                x = _seg_intersect(a, b, c, d)
                if x is None:
                    continue
                t = (x - a).dot(ab) / length2
                if 1e-6 < t < 1 - 1e-6:
                    ts.append(t)
            if len(ts) <= 2:                       # nothing cut this edge
                continue
            ts = sorted(set(round(t, 6) for t in ts))
            for i in range(len(ts) - 1):
                p = a.lerp(b, 0.5 * (ts[i] + ts[i + 1]))
                if (p - near).length() <= radius:
                    out.append(p)
        return out

    def _all_intersections(self, exclude=None):
        """Every point where two different outlines cross, for the move / node
        drag snap cache.

        Found through the hover snap index: each edge is tested only against
        the edges sharing one of its grid cells (two segments can only cross
        inside a cell they share), exactly as the drawing-time osnap does. A
        press on a stack of traced pieces cost 1.8-3.2 s of all-pairs tests
        -- and above 3,000 points gave up and found nothing; now it's
        milliseconds and nothing is skipped. Only outlines in (or near) the
        view are searched: a drag can only snap under the cursor, and the
        cursor is in the view. Memoised until an item moves or the view
        changes, so a click to select pays once."""
        from leathercad.trim import _seg_intersect
        excl = exclude if isinstance(exclude, (set, list, tuple)) else {exclude}
        excl_ids = frozenset(id(it) for it in excl if it is not None)
        idx = self._snap_index()
        vp = self.viewport().rect()
        bound = None
        if vp.width() >= 64 and vp.height() >= 64:
            vr = self.mapToScene(vp).boundingRect()
            pad = 0.5 * max(vr.width(), vr.height())
            vr = vr.adjusted(-pad, -pad, pad, pad)
            bound = (vr.left(), vr.top(), vr.right(), vr.bottom())
        key = (idx["serial"], idx["gen"], excl_ids,
               tuple(round(v, 3) for v in bound) if bound else None)
        memo = self._xings_memo
        if memo is not None and memo[0] == key:
            return list(memo[1])
        found = {}
        for e in idx["edges"]:
            a, b, owner = e
            if owner in excl_ids:
                continue
            ax0, ax1 = (a.x, b.x) if a.x <= b.x else (b.x, a.x)
            ay0, ay1 = (a.y, b.y) if a.y <= b.y else (b.y, a.y)
            if bound is not None and (ax1 < bound[0] or ax0 > bound[2]
                                      or ay1 < bound[1] or ay0 > bound[3]):
                continue
            for c, d, o2 in self._cutters_for_edge(e, idx):
                # same outline; a pair is tested from its lower-id owner
                if o2 == owner or o2 < owner or o2 in excl_ids:
                    continue
                if (max(c.x, d.x) < ax0 or min(c.x, d.x) > ax1
                        or max(c.y, d.y) < ay0 or min(c.y, d.y) > ay1):
                    continue                       # boxes disjoint
                x = _seg_intersect(a, b, c, d)
                if x is not None:
                    found[(round(x.x, 9), round(x.y, 9))] = x
        out = list(found.values())
        self._xings_memo = (key, out)
        return list(out)

    def _show_align_guides(self, guides):
        # ensure two reusable dashed line items
        while len(self._align_guides) < len(guides):
            ln = QGraphicsLineItem()
            ln.setZValue(998)
            pen = QPen(QColor(255, 120, 0, 200), 0, Qt.DashLine)
            pen.setCosmetic(True)
            ln.setPen(pen)
            self.scene_obj.addItem(ln)
            self._align_guides.append(ln)
        big = 100000.0
        for i, ln in enumerate(self._align_guides):
            if i < len(guides):
                target, axis = guides[i]
                if axis == "v":
                    ln.setLine(target.x, target.y - big, target.x, target.y + big)
                else:
                    ln.setLine(target.x - big, target.y, target.x + big, target.y)
                ln.setVisible(True)
            else:
                ln.setVisible(False)

    def _clear_align_guides(self):
        for ln in self._align_guides:
            ln.setVisible(False)

    # marker glyph per snap kind: square=end, circle=centre, diamond=midpoint,
    # X=intersection, small dot=grid, plus-with-ring for alignment.
    def _glyph_path(self, pt, kind, r):
        path = QPainterPath()
        xa, ya = getattr(pt, "x"), getattr(pt, "y")
        x = xa() if callable(xa) else xa          # QPointF (method) or Vec2 (attr)
        y = ya() if callable(ya) else ya
        if kind == "center":
            path.addEllipse(QPointF(x, y), r, r)
        elif kind == "hole":                      # small ring (stitch hole)
            path.addEllipse(QPointF(x, y), r * 0.7, r * 0.7)
        elif kind in ("mid", "quad"):             # diamond
            path.moveTo(x, y - r); path.lineTo(x + r, y)
            path.lineTo(x, y + r); path.lineTo(x - r, y); path.closeSubpath()
        elif kind == "cross":                     # X
            path.moveTo(x - r, y - r); path.lineTo(x + r, y + r)
            path.moveTo(x - r, y + r); path.lineTo(x + r, y - r)
        elif kind == "grid":
            path.addEllipse(QPointF(x, y), r * 0.35, r * 0.35)
        else:                                     # 'end' / default: square
            path.addRect(x - r, y - r, 2 * r, 2 * r)
        return path

    def crosshair_cursor(self) -> QCursor:
        """A precision '+' cursor with a white halo so it stays visible over a
        busy tracing photo (the plain OS crosshair is a thin black line that
        vanishes on dark or noisy images). Built once, cached."""
        cur = getattr(self, "_crosshair_cur", None)
        if cur is not None:
            return cur
        S = 29
        pm = QPixmap(S, S)
        pm.fill(Qt.transparent)
        pr = QPainter(pm)
        pr.setRenderHint(QPainter.Antialiasing, False)
        c = S // 2
        gap = 3                       # small hole at the centre so the exact
        arm = c - 2                   # point is never covered
        segs = [((c, 1), (c, c - gap)), ((c, c + gap), (c, S - 2)),
                ((1, c), (c - gap, c)), ((c + gap, c), (S - 2, c))]
        # white halo underneath, dark line on top
        for width, col in ((3.0, QColor(255, 255, 255, 230)),
                           (1.0, QColor(20, 20, 20, 255))):
            pen = QPen(col, width)
            pr.setPen(pen)
            for (x0, y0), (x1, y1) in segs:
                pr.drawLine(x0, y0, x1, y1)
        pr.end()
        cur = QCursor(pm, c, c)       # hotspot dead centre
        self._crosshair_cur = cur
        return cur

    def _show_snap_marker(self, pt: QPointF, kind):
        if not kind:
            if self._snap_marker is not None:
                self._snap_marker.setVisible(False)
            return
        if self._snap_marker is None:
            self._snap_marker = QGraphicsPathItem()
            self._snap_marker.setZValue(1000)
            self.scene_obj.addItem(self._snap_marker)
        r = 6.0 / self._zoom
        path = QPainterPath() if kind == "align" else self._glyph_path(pt, kind, r)
        if kind in ("align", "grid"):             # crosshair through the point
            path.moveTo(pt.x() - r * 1.6, pt.y()); path.lineTo(pt.x() + r * 1.6, pt.y())
            path.moveTo(pt.x(), pt.y() - r * 1.6); path.lineTo(pt.x(), pt.y() + r * 1.6)
        self._snap_marker.setPath(path)
        color = QColor(150, 150, 150) if kind == "grid" else QColor(255, 120, 0)
        pen = QPen(color, 2.0)          # thicker so it reads over a tracing photo
        pen.setCosmetic(True)
        self._snap_marker.setPen(pen)
        self._snap_marker.setBrush(Qt.NoBrush)
        self._snap_marker.setVisible(True)

    def _show_snap_nodes(self, cursor: QPointF):
        """Faintly mark the snap targets near the cursor so you can see where a
        click will land (circle centres, midpoints, ends, intersections)."""
        if not self.snap_to_nodes:
            self._hide_snap_nodes()
            return
        near = Vec2(cursor.x(), cursor.y())
        hl = 60.0 / self._zoom
        self._mark_snap_nodes(near, self._typed_candidates(near, hl,
                                                           point_radius=hl))

    def _mark_snap_nodes(self, near: Vec2, cands, skip=None) -> None:
        """Faintly mark the targets ``cands`` -- (point, kind) -- that are
        within reach of the hints around ``near``; none on ``skip`` (where a
        dragged node started: it doesn't snap back there)."""
        hl = 60.0 / self._zoom
        r = 3.0 / self._zoom
        path = QPainterPath()
        seen = set()
        for pt, kind in cands:
            if (pt - near).length() > hl:
                continue
            if skip is not None and (pt - skip).length_sq() <= 0.25:
                continue
            key = (round(pt.x, 2), round(pt.y, 2), kind)
            if key in seen:
                continue
            seen.add(key)
            path.addPath(self._glyph_path(pt, kind, r))
        if self._node_hl is None:
            self._node_hl = QGraphicsPathItem()
            self._node_hl.setZValue(996)
            self.scene_obj.addItem(self._node_hl)
        self._node_hl.setPath(path)
        pen = QPen(QColor(255, 150, 40, 190), 0)
        pen.setCosmetic(True)
        self._node_hl.setPen(pen)
        self._node_hl.setBrush(Qt.NoBrush)
        self._node_hl.setVisible(True)

    def _hide_snap_nodes(self):
        if self._node_hl is not None:
            self._node_hl.setVisible(False)

    def _hide_snap_marker(self):
        self._hide_snap_nodes()
        if self._snap_marker is not None:
            self._snap_marker.setVisible(False)
        self._clear_align_guides()

    # -- magnetic node snapping while dragging shapes -------------------
    def _restore_group_movability(self) -> None:
        """Re-enable ItemIsMovable on any items a group drag temporarily froze.
        Self-healing: called at the start of every drag so a leftover frozen
        member (e.g. if a release was missed) can always be moved again."""
        for m in self._nonmovable_members:
            if _alive(m):
                m.setFlag(QGraphicsItem.ItemIsMovable, True)
        self._nonmovable_members = []

    def begin_move_snap(self, item, press: Optional[QPointF] = None) -> None:
        """Arm magnetic snapping for a drag of ``item`` pressed at scene point
        ``press``: the targets (other shapes' nodes and intersections, and
        the construction lines and other lines it can land on anywhere
        along) once, and the ONE point of the item that will snap to them
        -- its node nearest where it was grabbed (see _grab_source)."""
        self._move_src = self._move_src_kind = None
        self._move_src_said = False
        self._snap_lines = None
        self._snap_held = None
        # Don't fight the node-edit lock: the item being edited stays frozen so a
        # stray press on its body can't drag it out from under its handles.
        if self._edit_owner is not None and item is self._edit_owner:
            return
        # capture other shapes' nodes (+ their intersections) once, at drag start
        self._restore_group_movability()
        self._group_drag = None
        if _alive(item):
            item.setFlag(QGraphicsItem.ItemIsMovable, True)   # leader always moves
        # Always move the WHOLE group, driven by group_id -- never by the live
        # selection, which Qt's press/release timing can leave partial (that was
        # the "moved the coin and left the label behind" bug). Pull in every
        # scene item sharing the leader's group and keep them highlighted.
        sel = list(self.selected_items())
        gid = getattr(self._item_model(item), "group_id", None)
        if gid:
            have = set(sel)
            for it in self.scene_obj.items():
                mm = self._item_model(it)
                if (mm is not None and getattr(mm, "group_id", None) == gid
                        and it not in have):
                    it.setSelected(True)
                    sel.append(it)
                    have.add(it)
        if not self.snap_to_nodes:
            # Qt drags every selected+movable item by the same delta, so a rigid
            # group moves together natively once all members are selected (above).
            self._snap_cache = None
            return
        if len(sel) <= 1:
            self._arm_move_targets(item)
            self._move_src, self._move_src_kind = self._grab_source(
                item, getattr(item, "_snap_offsets", None),
                getattr(item, "_snap_offset_kinds", None), press, item.pos())
            self._grab_by_hole(item, press, item.pos())
            return
        # A move-group is being dragged: snap the whole group by its leader (the
        # pressed item) and move the other members to match. Exclude every group
        # member from the targets so the group can't snap to itself, and drive
        # the members by hand (Qt would otherwise move each by the raw delta,
        # ignoring the snap and distorting the group).
        self._arm_move_targets(set(sel))
        leader = item
        members = [it for it in sel if it is not leader]
        lp = leader.pos()
        offsets = []
        for m in sel:
            mp = m.pos()
            bx, by = mp.x() - lp.x(), mp.y() - lp.y()
            for o in getattr(m, "_snap_offsets", None) or [Vec2(0.0, 0.0)]:
                offsets.append(Vec2(bx + o.x, by + o.y))
        # the point grabbed by, from all of the group's nodes...
        self._move_src, self._move_src_kind = self._grab_source(
            leader, offsets, None, press, lp)
        # ...while the every-node fallback (no grab point) would scan a huge
        # multi-select's thousands of nodes on every mouse move -- thin them;
        # group snapping degrades gracefully
        if len(offsets) > 600:
            offsets = offsets[::len(offsets) // 600 + 1]
        self._group_drag = {
            "leader": leader,
            "members": members,
            "leader_start": QPointF(lp),
            "starts": {id(m): QPointF(m.pos()) for m in members},
            "offsets": offsets,
        }
        self._grab_by_hole(leader, press, lp)
        for m in members:
            m.setFlag(QGraphicsItem.ItemIsMovable, False)
        self._nonmovable_members = list(members)

    def _arm_move_targets(self, exclude) -> None:
        """Take what a drag can land on, once, without ``exclude`` (the item
        or the set being dragged)."""
        self._snap_cache = (self._snap_candidates(exclude=exclude)
                            + self._all_intersections(exclude=exclude))
        self._build_snap_grid()
        self._snap_lines = self._guide_lines(exclude=exclude)

    # -- the square in the middle of the selection (items.MoveHandle) ------
    def move_box(self, items):
        """The box whose middle the move handle sits on: that of the pieces,
        seams, holes and lettering in ``items``. Construction lines count
        only when there is nothing else -- a slot picked with the long guide
        drawn through it is held by the slot's centre."""
        live = [it for it in items if _alive(it)]
        real = [it for it in live if not (
            isinstance(it, ShapeItem)
            and getattr(it.model, "construction", False))]
        return self._unit_bounds(real or live, bake=False)

    def _show_move_handle(self) -> None:
        # dimensions follow what they measure: nothing to move by hand
        items = [it for it in self._selection_with_groups()
                 if not isinstance(it, DimensionItem)]
        h = self._move_handle
        if (h is not None and _alive(h) and items
                and set(h.items) == set(items)):
            h.reposition()
            return
        self._clear_move_handle()
        if items:
            self._move_handle = MoveHandle(items, self)
            self.scene_obj.addItem(self._move_handle)

    def _clear_move_handle(self) -> None:
        h, self._move_handle = self._move_handle, None
        if h is not None and _alive(h) and h.scene() is not None:
            self.scene_obj.removeItem(h)

    def past_click(self, a: QPointF, b: QPointF) -> bool:
        """Whether two scene points are further apart on screen than a click
        wobbles (see _CLICK_SLOP_PX)."""
        return ((abs(a.x() - b.x()) + abs(a.y() - b.y())) * self._zoom
                > self._CLICK_SLOP_PX + 1e-6)

    def begin_handle_move(self, handle) -> None:
        """Arm a move of the whole selection by its middle: a group drag (see
        begin_move_snap) led by the handle, its centre the one point that
        snaps."""
        self._restore_group_movability()
        self._active_resize = handle       # the grips wait until it's let go
        self._moved_during_press = False
        self._snap_held = None
        self._snap_cache = self._snap_grid = self._snap_lines = None
        members = [it for it in handle.items if _alive(it)]
        self._move_src, self._move_src_kind = Vec2(0.0, 0.0), "center"
        self._move_src_said = True         # (it has its own message)
        self._group_drag = {
            "leader": handle,
            "members": members,
            "leader_start": QPointF(handle.at.x, handle.at.y),
            "starts": {id(m): QPointF(m.pos()) for m in members},
            "offsets": [Vec2(0.0, 0.0)],
        }
        if self.snap_to_nodes:
            self._arm_move_targets(set(members))
            self.statusMessage.emit(
                "Moves by its centre: the centre snaps to points and "
                "construction lines · hold Ctrl to move without snapping")

    def handle_move_to(self, handle, value: QPointF, free: bool = False
                       ) -> None:
        """Take the selection's middle to ``value`` (or to what it snaps to,
        unless ``free``)."""
        gd = self._group_drag
        if gd is None or gd["leader"] is not handle:
            return                         # (the drag was cut off: an undo)
        if free or not self.snap_to_nodes or self._snap_cache is None:
            self._snap_held = None
            self._show_src_marker(None, None)
            self._hide_snap_marker()
            pos = value
            self._drive_group(pos)
        else:
            pos = self.snap_move(handle, value)      # (moves them too)
        handle.place(Vec2(pos.x(), pos.y()))
        lead = next((m for m in gd["members"] if _alive(m)), None)
        if lead is not None:
            self.item_moved(lead)          # reported once, for all of them

    def end_handle_move(self, handle) -> None:
        self.end_move_snap()
        if self._active_resize is handle:
            self._active_resize = None
        if _alive(handle):
            handle.reposition()

    def _drive_group(self, to: QPointF) -> None:
        """Move the members of the group being dragged by as much as its
        leader moves in going to ``to``."""
        gd = self._group_drag
        dx = to.x() - gd["leader_start"].x()
        dy = to.y() - gd["leader_start"].y()
        # members' item_moved is suppressed while we drive them: the
        # leader reports the move once, instead of N status/panel
        # refreshes per mouse move
        self._group_driving = True
        try:
            for m in gd["members"]:
                if _alive(m):
                    st = gd["starts"][id(m)]
                    m.setPos(st.x() + dx, st.y() + dy)
        finally:
            self._group_driving = False

    def _click_through(self, vp) -> None:
        """A plain click on the move handle: it means the thing under the
        handle (a slot in the middle of a selected strap), if there is one."""
        cands = self.pick_candidates(vp, through_grips=True)
        if cands:
            self.scene_obj.clearSelection()
            cands[0].setSelected(True)
            self.select_group_of(cands[0])

    # A round thing grabbed this close (px) to a point on its rim snaps by
    # that point; grabbed anywhere else it snaps by its centre.
    _RIM_GRAB_PX = 10.0
    # A construction line grabbed this close (px, about a centimetre on
    # screen) to a point -- an end, its middle, a point of a piece grouped
    # with it -- snaps by that point; grabbed further along it, by the spot
    # it was grabbed at. It was the rim's 10 px: zoomed in to centre a slot
    # on a guide, a line across the slot grabbed a millimetre off its middle
    # snapped by that spot -- the spot landed on the guide's middle, the
    # slot's centre a millimetre beside it, the snap mark looking right.
    _GUIDE_GRAB_PX = 40.0
    # A moved piece snapped onto a point (or a line) stays on it until the
    # pointer is this much (px) further off than the reach that caught it;
    # another point takes it only once this much nearer (see snap_move).
    _SNAP_HOLD_PX = 8.0
    _SNAP_SWITCH_PX = 4.0
    # A press let go within this many pixels (across plus down) of where it
    # was pressed is a click, however the hand wobbled; any further, a drag
    # -- even one that a snap held still (see mouseReleaseEvent).
    _CLICK_SLOP_PX = 3

    def _grab_source(self, item, offsets, kinds, press, origin):
        """The one point of a dragged item (or move-group) that snaps:
        ``(offset from origin, kind)`` of its snap node nearest the grab
        point ``press``. Every node used to be tried against every target on
        each move, so the shape jumped to whichever pair happened to line up
        -- often a far corner, a long way from the pointer. A circle, oval or
        hole snaps by its centre unless it was grabbed right on a rim point.
        A construction line grabbed along it, away from its points (further
        than _GUIDE_GRAB_PX), snaps by the spot grabbed (kind ``"line"``):
        its nearest point could be far from the pointer, so it seemed to
        snap to nothing.
        ``(None, None)`` without a grab point: every node is tried, as
        before."""
        if press is None or not offsets:
            return None, None
        px, py = press.x() - origin.x(), press.y() - origin.y()
        d2, i = min(((o.x - px) ** 2 + (o.y - py) ** 2, j)
                    for j, o in enumerate(offsets))
        kind = kinds[i] if kinds and i < len(kinds) else None
        near = (self._RIM_GRAB_PX / max(self._zoom, 1e-6)) ** 2
        if kinds and getattr(item, "_center_snap_priority", False):
            if kind != "center" and d2 > near:
                ci = next((j for j, k in enumerate(kinds) if k == "center"),
                          None)
                if ci is not None:
                    i, kind = ci, "center"
        elif (d2 > (self._GUIDE_GRAB_PX / max(self._zoom, 1e-6)) ** 2
              and self._is_open_guide(item)):
            spot = self._grabbed_spot(item, press)
            if spot is not None:
                return Vec2(spot.x - origin.x(), spot.y - origin.y()), "line"
        return offsets[i], kind

    @staticmethod
    def _is_open_guide(item) -> bool:
        """A construction line or ruler guide (an open one: a closed
        construction outline -- a sheet, a hardware footprint -- is held by
        its corners like a piece)."""
        return (isinstance(item, ShapeItem)
                and bool(getattr(item.model, "construction", False))
                and not getattr(item, "_closed", True))

    @staticmethod
    def _grabbed_spot(item, press: QPointF):
        """The point of ``item``'s line nearest the press ``press`` (scene
        coordinates), or None."""
        poly = item.world_outline()
        p = Vec2(press.x(), press.y())
        best, best_d = None, float("inf")
        for k in range(len(poly) - 1):
            a, b = poly[k], poly[k + 1]
            ab = b - a
            d2 = ab.length_sq()
            t = 0.0 if d2 <= 1e-12 else max(0.0, min(1.0,
                                                      (p - a).dot(ab) / d2))
            foot = a.lerp(b, t)
            d = (foot - p).length()
            if d < best_d:
                best_d, best = d, foot
        return best

    def _grab_by_hole(self, item, press, origin) -> None:
        """Pressed on one of the piece's own stitch holes: that hole is the
        handle, so its centre is what snaps. (Its holes used to be no part
        of a piece's click area at all.) Grabbed by its outline, a piece
        still snaps by its nearest corner, end, midpoint or centre."""
        if press is None or not hasattr(item, "hole_at"):
            return
        c = item.hole_at(item.mapFromScene(press))
        if c is not None:
            lp = item.mapToScene(QPointF(c.x, c.y))
            self._move_src = Vec2(lp.x() - origin.x(), lp.y() - origin.y())
            self._move_src_kind = "hole"

    def _move_src_name(self, item) -> str:
        kind = getattr(self, "_move_src_kind", None)
        if kind == "end":
            return "corner" if getattr(item, "_closed", False) else "end"
        return {"mid": "midpoint", "center": "centre",
                "quad": "quarter point"}.get(kind, "nearest point")

    def _show_src_marker(self, pt: Optional[QPointF], kind) -> None:
        """A faint mark on the dragged item's snapping point, so it's plain
        which point will land on a target."""
        m = getattr(self, "_src_marker", None)
        if m is None or not _alive(m):
            self._src_marker = None      # none yet, or freed by a rebuild
        if pt is None:
            if self._src_marker is not None:
                self._src_marker.setVisible(False)
            return
        if self._src_marker is None:
            self._src_marker = QGraphicsPathItem()
            self._src_marker.setZValue(999)
            self.scene_obj.addItem(self._src_marker)
            pen = QPen(QColor(255, 150, 40, 200), 1.5)
            pen.setCosmetic(True)
            self._src_marker.setPen(pen)
            self._src_marker.setBrush(Qt.NoBrush)
        self._src_marker.setPath(self._glyph_path(
            pt, {"quad": "mid"}.get(kind, kind or "end"), 4.5 / self._zoom))
        self._src_marker.setVisible(True)

    def _build_snap_grid(self) -> None:
        """Bucket the drag snap cache into threshold-sized cells. Each mouse
        move then checks the 3x3 neighbourhood of every dragged node instead
        of the whole cache -- the difference between a beachball and a live
        drag when both the selection and the scene are big."""
        cell = 12.0 / self._zoom
        grid: dict = {}
        for s in (self._snap_cache or []):
            grid.setdefault((int(s.x // cell), int(s.y // cell)), []).append(s)
        self._snap_cell = cell
        self._snap_grid = grid

    def _cache_near(self, x: float, y: float, radius: float):
        """The drag's snap targets (``_snap_cache``) that can be within
        ``radius`` of (x, y): those in the cells of its grid the circle
        reaches, or all of them when it has no grid."""
        grid = self._snap_grid
        if grid is None:
            return self._snap_cache or ()
        cell = self._snap_cell
        n = max(1, int(math.ceil(radius / cell)))
        ix, iy = int(x // cell), int(y // cell)
        out = []
        for gx in range(ix - n, ix + n + 1):
            for gy in range(iy - n, iy + n + 1):
                out.extend(grid.get((gx, gy), ()))
        return out

    def end_move_snap(self) -> None:
        self._restore_group_movability()
        self._group_drag = None
        self._snap_cache = None
        self._snap_grid = None
        self._snap_lines = None
        self._snap_held = None
        self._move_src = self._move_src_kind = None
        self._show_src_marker(None, None)
        self._hide_snap_marker()
        self.bake_seam_moves()

    def bake_seam_moves(self) -> bool:
        """Write every moved seam's drag offset into its points (see
        StitchLineItem._bake_move). Called at the end of every drag, whichever
        item was grabbed, so a seam moved as part of a group is saved where it
        is drawn -- it used to snap back on the next undo / save / reload."""
        moved = False
        for it in self.scene_obj.items():
            if isinstance(it, StitchLineItem) and it._bake_move():
                moved = True
        if moved and not self._moved_during_press:
            self._emit_commit()          # a drag the view didn't see commit
        return moved

    def snap_move(self, item, value: QPointF) -> QPointF:
        """Snap a dragged shape so the point it was grabbed by lands on a
        nearby node -- or, with none in reach, anywhere along a nearby
        construction line or other line, as a point being drawn does."""
        if not self.snap_to_nodes or self._snap_cache is None:
            return value
        # Only the item the mouse is actually dragging snaps. Positions set by
        # code -- the scene rebuild after undo/redo, align/distribute, typed
        # coordinates -- must land exactly where they are put: with stale drag
        # state left behind, a rebuild used to pull parts onto old snap
        # targets, so undo put them "where they never were".
        if self.scene_obj.mouseGrabberItem() is not item:
            return value
        gd = self._group_drag
        if gd is not None and item is not gd["leader"]:
            return value          # members are driven from the leader (below)
        # threshold frozen at drag start (== the grid cell), so the 3x3-cell
        # lookup below is guaranteed to cover it
        thr = self._snap_cell if self._snap_grid is not None else 12.0 / self._zoom
        vx, vy = value.x(), value.y()
        grid = self._snap_grid

        def _best(cand_offsets):
            # (position, target, how far off it, the offset that lands on it)
            bd, bp, bt, bo = thr, None, None, None
            for off in cand_offsets:
                nx, ny = vx + off.x, vy + off.y
                if grid is not None:
                    ix, iy = int(nx // thr), int(ny // thr)
                    near = []
                    for gx in (ix - 1, ix, ix + 1):
                        for gy in (iy - 1, iy, iy + 1):
                            near.extend(grid.get((gx, gy), ()))
                else:
                    near = self._snap_cache
                for s in near:
                    d = ((nx - s.x) ** 2 + (ny - s.y) ** 2) ** 0.5
                    if d < bd:
                        bd, bp, bt, bo = (d, QPointF(s.x - off.x, s.y - off.y),
                                          s, off)
            return bp, bt, bd, bo

        src = getattr(self, "_move_src", None)
        if src is not None:
            offsets = [src]          # only the point it was grabbed by snaps
        elif gd is not None:
            offsets = gd["offsets"]           # group nodes, relative to leader
        else:
            offsets = getattr(item, "_snap_offsets", None)
        if not offsets:
            return value

        best = best_target = best_off = None
        best_d = thr
        # Circles / ellipses lock by their centre first: try centre-only, and
        # only fall back to quadrants if the centre finds no target in range.
        if (src is None and gd is None
                and getattr(item, "_center_snap_priority", False)):
            kinds = getattr(item, "_snap_offset_kinds", [])
            centre = [o for o, k in zip(offsets, kinds) if k == "center"]
            if centre:
                best, best_target, best_d, best_off = _best(centre)
        if best is None:
            best, best_target, best_d, best_off = _best(offsets)
        # What it is snapped to holds it: a point it sits on keeps it until
        # the pointer is _SNAP_HOLD_PX further off than the reach that
        # caught it, and another point takes it only once clearly nearer.
        # Letting go of the mouse nudges the pointer a few pixels -- Qt
        # passes that on as one last move -- and that nudge used to pull the
        # piece, or everything selected with it, just off the corner it had
        # snapped to (or onto a stitch hole beside it).
        held = self._snap_held
        zoom = max(self._zoom, 1e-6)
        hold = self._SNAP_HOLD_PX / zoom
        if held is not None and held[0] == "point":
            t, off = held[1], held[2]
            d_held = math.hypot(vx + off.x - t.x, vy + off.y - t.y)
            same = (best_target is not None
                    and abs(best_target.x - t.x) < 1e-9
                    and abs(best_target.y - t.y) < 1e-9
                    and abs(best_off.x - off.x) < 1e-9
                    and abs(best_off.y - off.y) < 1e-9)
            if d_held <= thr + hold and not same:
                # (two points closer together than twice the margin can
                # still be told apart: it shrinks to half their distance)
                margin = (0.0 if best_target is None else
                          min(self._SNAP_SWITCH_PX / zoom,
                              0.5 * math.hypot(best_target.x - t.x,
                                               best_target.y - t.y)))
                if best is None or best_d > d_held - margin:
                    best = QPointF(t.x - off.x, t.y - off.y)
                    best_target, best_d, best_off = t, d_held, off
        kind = "end"
        if best is None and src is not None:
            # no point in reach: it lands on a construction line (or another
            # line) anywhere along it. Only a line's ends, middle and
            # crossings used to catch a moved piece, so a piece taken to a
            # guide snapped to nothing. On a line already, it stays on one
            # the same _SNAP_HOLD_PX further out.
            reach = thr + (hold if held is not None and held[0] == "edge"
                           else 0.0)
            foot = self._foot_on_lines(Vec2(vx + src.x, vy + src.y), reach,
                                       self._snap_lines)
            if foot is not None:
                best = QPointF(foot.x - src.x, foot.y - src.y)
                best_target, kind = foot, "edge"
        if best is None:
            self._snap_held = None
        elif kind == "edge":
            self._snap_held = ("edge",)
        else:
            self._snap_held = ("point", best_target, best_off)

        if src is not None and not getattr(self, "_move_src_said", True):
            self._move_src_said = True
            if self._move_src_kind == "hole":
                self.statusMessage.emit(
                    "Snaps by the centre of the hole you grabbed it by (grab "
                    "the outline to snap by a corner, end or midpoint)")
            elif self._move_src_kind == "line":
                self.statusMessage.emit(
                    "Snaps by the spot on the construction line you grabbed "
                    "(grab near its end or middle to snap by that)")
            else:
                self.statusMessage.emit(
                    f"Snaps by its {self._move_src_name(item)}: the point "
                    "nearest where you grabbed it (grab near another point to "
                    "snap by that one)")
        if best is None:
            if self._snap_marker is not None:
                self._snap_marker.setVisible(False)
            best = value
            if src is not None:
                self._show_src_marker(QPointF(vx + src.x, vy + src.y),
                                      self._move_src_kind)
        else:
            self._show_src_marker(None, None)
            self._show_snap_marker(QPointF(best_target.x, best_target.y), kind)
        if gd is not None:                    # drag the rest of the group along
            self._drive_group(best)
        return best

    # -- snapping while editing nodes ------------------------------------
    # A dragged node snaps the way a point being drawn does (_smart_snap):
    # onto other shapes' corners, ends, midpoints, centres, crossings and
    # holes; onto another outline anywhere along it, where the node's own
    # edge meets it (as a line being drawn is ended on an edge); onto a guide
    # line; else onto the grid. Shift locks it to 0 / 45 / 90 degrees from
    # where it started and still catches an outline it meets; Ctrl leaves it
    # free. The targets near it are marked as it moves, and the status bar
    # names the one it's on. (It used to catch only points, nearest first --
    # a corner's stitch hole as soon as a corner -- with nothing shown until
    # it caught, a curve's "middle" off the curve, Shift and the grid
    # ignored.)
    def begin_node_snap(self, handle) -> None:
        """Arm snapping for a drag of ``handle``: a node of the shape being
        edited (see snap_vertex), or a box-resize grip, which snaps to other
        shapes' nodes and onto construction lines (see snap_node)."""
        self._vertex_snap = None
        self._snap_lines = None
        if getattr(handle, "node", None) is not None:
            self._snap_cache = None
            self._begin_vertex_snap(handle)
            return
        if not self.snap_to_nodes:
            self._snap_cache = None
            return
        start = handle.pos()
        # snap to OTHER objects (and their intersections), not the shape
        # being resized
        owner = getattr(handle, "owner", None)
        cands = (self._snap_candidates(exclude=owner)
                 + self._all_intersections(exclude=owner))
        self._snap_cache = [c for c in cands
                            if (c.x - start.x()) ** 2 + (c.y - start.y()) ** 2 > 0.25]
        # bucketed, as a moved piece's are: a busy drawing's every point is
        # a target, and a scan of them all on each move would lag the grip
        self._build_snap_grid()
        # the lines it lands on along them: not those it stretches -- a
        # group resize scales the whole group, its own guides with it
        resized = {owner}
        gid = getattr(self._item_model(owner), "group_id", None)
        if gid and self._resize_group:
            resized.update(
                it for it in self.scene_obj.items()
                if getattr(self._item_model(it), "group_id", None) == gid)
        self._snap_lines = self._guide_lines(exclude=resized)

    def _begin_vertex_snap(self, handle) -> None:
        """What a node drag snaps to, taken once at the press: the snap
        index without the shape being edited -- its outline moves with the
        node, so it is no target, and isn't re-indexed on every move -- that
        shape's own other nodes, and the nodes either side of this one (its
        edges run from them, for the crossings)."""
        owner = getattr(handle, "owner", None)
        p = handle.pos()
        st = {"owner": owner, "start": Vec2(p.x(), p.y()), "idx": None,
              "own": [], "rays": []}
        if self.snap_to_nodes:
            st["idx"] = self._index_without(self._snap_index(), owner)
            st["own"] = self._own_node_targets_typed(handle)
            st["rays"] = self._node_neighbours(handle)
        self._vertex_snap = st

    @staticmethod
    def _index_without(idx, item):
        """A view of the snap index ``idx`` without ``item``'s points and
        edges. The index itself is left as it is: only the lists that held
        them are copied."""
        oid = id(item)
        rec = idx["owners"].get(oid) if item is not None else None
        if rec is None:
            return idx
        mine = {id(e) for e in rec["pts"]}
        pgrid = dict(idx["pgrid"])
        for c in set(rec["pcells"]):
            keep = [e for e in pgrid.get(c, ()) if id(e) not in mine]
            if keep:
                pgrid[c] = keep
            else:
                pgrid.pop(c, None)
        egrid = dict(idx["egrid"])
        for c in set(rec["ecells"]):
            keep = [e for e in egrid.get(c, ()) if e[2] != oid]
            if keep:
                egrid[c] = keep
            else:
                egrid.pop(c, None)
        sub = dict(idx)
        sub.update(pgrid=pgrid, egrid=egrid,
                   spread=[e for e in idx["spread"] if e[2] != oid],
                   pts=[e for e in idx["pts"] if id(e) not in mine],
                   edges=[e for e in idx["edges"] if e[2] != oid],
                   owners={k: v for k, v in idx["owners"].items() if k != oid},
                   by_owner={k: v for k, v in idx["by_owner"].items()
                             if k is not item})
        return sub

    def _node_neighbours(self, handle):
        """Where the on-path nodes either side of ``handle``'s node are (its
        edges run from them to it). Empty for an arc's middle or a curve's
        handle."""
        node = getattr(handle, "node", None)
        owner = getattr(handle, "owner", None)
        topo = getattr(owner, "path_topology", None)
        if (node is None or topo is None or node.is_mid
                or getattr(node, "is_ctrl", False) or node.index is None):
            return []
        n, closed = topo()
        if n < 2:
            return []
        i = node.index
        want = {k % n for k in (i - 1, i + 1) if closed or 0 <= k < n} - {i}
        out = []
        for h in self._handles:
            hn = getattr(h, "node", None)
            if (h is handle or hn is None or getattr(h, "owner", None) is not owner
                    or hn.is_mid or getattr(hn, "is_ctrl", False)):
                continue
            if hn.index in want:
                p = h.pos()
                out.append(Vec2(p.x(), p.y()))
        return out

    def _own_node_targets(self, handle):
        """The shape's own other nodes a node can snap to (see
        _own_node_targets_typed)."""
        return [p for p, _k in self._own_node_targets_typed(handle)]

    def _own_node_targets_typed(self, handle):
        """``[(point, kind)]``: the shape being edited is no target, but its
        own OTHER nodes are fair game -- an arc's middle node onto a node
        elsewhere on the same outline (a bookmark welded into one path had
        nothing left to snap to), an open path's end onto its start. Never
        the nodes this drag would collapse onto -- a node's neighbours, the
        middles of the arcs either side of it, or the two ends of the arc
        whose middle is dragged."""
        node = getattr(handle, "node", None)
        owner = getattr(handle, "owner", None)
        topo = getattr(owner, "path_topology", None)
        if node is None or topo is None or getattr(node, "is_ctrl", False):
            return []
        n, closed = topo()
        m = n if closed else n - 1                 # edges: k runs k -> k+1
        if n < 2:
            return []
        if node.is_mid:
            if node.edge is None:
                return []
            skip_nodes = {node.edge, (node.edge + 1) % n}
            skip_edges = {node.edge}
        else:
            i = node.index
            if i is None:
                return []
            skip_nodes = {i}
            skip_edges = set()
            for k in (i - 1, i + 1):
                if closed or 0 <= k < n:
                    skip_nodes.add(k % n)
            for k in (i - 1, i):                    # the edges into / out of i
                if closed or 0 <= k < m:
                    skip_edges.add(k % m if m else k)
        out = []
        for h in self._handles:
            hn = getattr(h, "node", None)
            if (h is handle or hn is None or getattr(h, "owner", None) is not owner
                    or getattr(hn, "is_ctrl", False)):
                continue                  # bezier handles aren't on the path
            if hn.is_mid:
                if hn.edge is None or hn.edge in skip_edges:
                    continue
            elif hn.index is None or hn.index in skip_nodes:
                continue
            p = h.pos()
            out.append((Vec2(p.x(), p.y()), "mid" if hn.is_mid else "end"))
        return out

    def snap_vertex(self, value: QPointF, start: Optional[QPointF] = None,
                    shift: bool = False, free: bool = False) -> QPointF:
        """Where a node of the shape being edited goes when dragged to
        ``value``. ``start``: where the drag began -- Shift (``shift``)
        locks the movement to 0 / 45 / 90 degrees from it; ``free``: Ctrl,
        exactly where it's put. A node moved by code, with no press arming
        the snap, goes where it's put (Shift's lock aside)."""
        st = self._vertex_snap
        if st is None:
            if shift and start is not None:
                return self._apply_ortho(start, value)
            return value
        if start is None:
            start = QPointF(st["start"].x, st["start"].y)
        near = Vec2(value.x(), value.y())
        cands = None
        if not free and st["idx"] is not None:
            hl = 60.0 / self._zoom              # the hints' reach, as drawing's
            cands = (self._typed_candidates(near, hl, point_radius=hl,
                                            idx=st["idx"])
                     + st["own"])
        pos, kind = (value, None) if free else self._vertex_point(st, value,
                                                                  cands or ())
        if shift:
            op = self._apply_ortho(start, value)
            if pos != value:
                # the length from the snapped point (a node, the grid): its
                # projection on the locked ray, as when drawing
                ux, uy = op.x() - start.x(), op.y() - start.y()
                n = math.hypot(ux, uy)
                if n > 1e-9:
                    ux, uy = ux / n, uy / n
                    t = (pos.x() - start.x()) * ux + (pos.y() - start.y()) * uy
                    op = QPointF(start.x() + ux * t, start.y() + uy * t)
            pos, kind = op, None
            if cands is not None:
                # still caught where the locked line meets an outline
                x = self._ray_crossing(Vec2(start.x(), start.y()),
                                       Vec2(op.x(), op.y()),
                                       10.0 / self._zoom, st["idx"])
                if x is not None:
                    pos, kind = QPointF(x.x, x.y), "cross"
        if cands is None:
            self._hide_snap_nodes()
        else:
            self._mark_snap_nodes(near, cands, skip=st["start"])
        self._show_snap_marker(pos, kind)
        self.statusMessage.emit(_SNAP_LABEL.get(kind, "") if kind else "")
        return pos

    def _vertex_point(self, st, value: QPointF, cands):
        """``(where, kind)`` for a node dragged to ``value``, Shift aside --
        or ``(value, None)``. ``cands``: the snap points near it."""
        thr = 10.0 / self._zoom
        if st["idx"] is not None:
            near = Vec2(value.x(), value.y())
            start = st["start"]
            # 1. a point: the strongest pull within reach wins (see
            # _NODE_SNAP_PRIO). Where the node started doesn't hold it.
            best, best_score, best_kind = None, float("inf"), None
            for c, kind in cands:
                d = (c - near).length()
                if d >= thr or (c - start).length_sq() <= 0.25:
                    continue
                score = d * _NODE_SNAP_PRIO.get(kind, 1.0)
                if score < best_score:
                    best, best_score, best_kind = c, score, kind
            if best is not None:
                return QPointF(best.x, best.y), best_kind
            # 2. where one of its own edges meets another outline
            x = self._vertex_edge_crossing(st, near, thr)
            if x is not None:
                return QPointF(x.x, x.y), "cross"
            # 3. anywhere along a guide line
            foot = self._nearest_on_guide(near, thr, exclude=st["owner"])
            if foot is not None and (foot - start).length_sq() > 0.25:
                return QPointF(foot.x, foot.y), "edge"
        # 4. the grid
        if self.snap_to_grid and self.snap_grid > 0:
            g = self.snap_grid
            return (QPointF(round(value.x() / g) * g, round(value.y() / g) * g),
                    "grid")
        return value, None

    def _vertex_edge_crossing(self, st, near: Vec2, thr: float):
        """Where one of the dragged node's edges -- from the node beside it,
        through ``near`` -- crosses another outline within ``thr``: the node
        lands on that outline, anywhere along it, the way the end of a line
        being drawn does. The nearest such point, or None."""
        best, best_d = None, thr
        for a in st["rays"]:
            x = self._ray_crossing(a, near, thr, st["idx"])
            if x is None or (x - st["start"]).length_sq() <= 0.25:
                continue
            d = (x - near).length()
            if d < best_d:
                best, best_d = x, d
        return best

    def snap_node(self, value: QPointF) -> QPointF:
        """Where a resize grip dragged to ``value`` snaps: the nearest of
        the other shapes' nodes within reach -- or, with none, anywhere
        along a construction line or other line. (A node being edited goes
        through snap_vertex.)"""
        if self._vertex_snap is not None:
            return self.snap_vertex(value)
        if not self.snap_to_nodes or self._snap_cache is None:
            return value
        thr = 10.0 / self._zoom
        best = None
        best_d = thr
        for s in self._cache_near(value.x(), value.y(), thr):
            d = ((value.x() - s.x) ** 2 + (value.y() - s.y) ** 2) ** 0.5
            if d < best_d:
                best_d = d
                best = QPointF(s.x, s.y)
        if best is not None:
            self._show_snap_marker(best, "end")
            return best
        foot = self._foot_on_lines(Vec2(value.x(), value.y()), thr,
                                   self._snap_lines)
        if foot is not None:
            best = QPointF(foot.x, foot.y)
            self._show_snap_marker(best, "edge")
            return best
        self._hide_snap_marker()
        return value

    def end_node_snap(self) -> None:
        node_drag = self._vertex_snap is not None
        self._snap_cache = None
        self._snap_grid = None
        self._snap_lines = None
        self._vertex_snap = None
        self._hide_snap_marker()
        if node_drag:
            self.statusMessage.emit("")      # the snap it named is gone

    def mousePressEvent(self, event):
        if event.button() == Qt.MiddleButton:
            self._pan_last = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if self.tool == PEN and event.button() == Qt.RightButton:
            # right-click finishes an open curve (a standard pen-tool finish, and
            # more reliable than a double-click, which needs two clicks to land on
            # the same pixel within the double-click time to register).
            self._pen_rmb = True          # swallow the context menu that follows
            self._finish_pen(closed=False)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            self._pen_rmb = False
        self._suppress_next_release = False   # clear any stale flag
        raw = self.mapToScene(event.position().toPoint())
        if self.tool == TRIM:
            if event.button() == Qt.LeftButton:
                self._do_trim(Vec2(raw.x(), raw.y()))
            event.accept()
            return
        if self.tool == FILLET:
            if event.button() == Qt.LeftButton:
                self._do_fillet(Vec2(raw.x(), raw.y()))
            event.accept()
            return
        if self.tool == EXTEND:
            if event.button() == Qt.LeftButton:
                self._do_extend(Vec2(raw.x(), raw.y()))
            event.accept()
            return
        if self.tool == OFFSET:
            if event.button() == Qt.LeftButton:
                if self._offset_item is None:
                    self._arm_offset(Vec2(raw.x(), raw.y()))
                    self._vb_view = event.position().toPoint()
                    if not self.hasFocus():       # the boxes take the keys
                        self.setFocus(Qt.MouseFocusReason)
                else:
                    self._commit_offset()
            elif event.button() == Qt.RightButton:
                self._cancel_offset()
            self._vb_sync()
            event.accept()
            return
        if self.tool == UNDERLAYCAL:
            if event.button() == Qt.LeftButton:
                self._cal_pts.append(QPointF(raw))
                if len(self._cal_pts) >= 2:
                    p1, p2 = self._cal_pts[0], self._cal_pts[1]
                    self._cal_pts = []
                    self._clear_preview()
                    self._hide_snap_marker()
                    from .prompts import ask_length
                    real, ok = ask_length(
                        self, "Calibrate tracing image",
                        "Real distance between your two clicks",
                        100.0, 0.1, 5000.0, 2)
                    if ok and self.calibrate_underlay(p1, p2, real):
                        self.statusMessage.emit(
                            "Tracing image scaled — 1 mm on screen is now "
                            "1 mm in real life")
                    self.toolFinished.emit()
                else:
                    # anchor a live rubber line at the first click
                    self._preview = QGraphicsPathItem()
                    pen = QPen(self.preview_color(), 2, Qt.DashLine)
                    pen.setCosmetic(True)
                    self._preview.setPen(pen)
                    self.scene_obj.addItem(self._preview)
                    self._show_snap_marker(QPointF(raw.x(), raw.y()), "end")
                    self.statusMessage.emit(
                        "Calibrate: now click the SECOND point of the known "
                        "distance")
            event.accept()
            return
        pos = raw
        free = bool(event.modifiers() & Qt.ControlModifier)   # Ctrl: no snap
        if self.tool != SELECT:
            if not free:
                pos, _v = self.snap(pos)
            pos, _o, _k = self._maybe_ortho(raw, pos, event)
        if self.tool == SELECT:
            self._select_press(event)          # the item the click means
            return
        if event.button() == Qt.LeftButton:
            if self.tool == PEN:
                # click near the first anchor closes the path; otherwise drop a
                # new anchor and start a (possible) handle drag off it.
                if (len(self._pen_pts) >= 2
                        and self._near(pos, self._pen_pts[0])):
                    self._finish_pen(closed=True)
                else:
                    self._pen_pts.append(pos)
                    self._pen_handles.append(None)
                    self._pen_drag = True
                    self._update_pen_preview(raw, dragging=True)
                event.accept()
                return
            if not self.hasFocus():
                # what is typed next goes into the value boxes, not to
                # whatever field had the keyboard before
                self.setFocus(Qt.MouseFocusReason)
            self._vb_view = event.position().toPoint()
            self._vb_cursor = QPointF(pos)
            self._place_point(self._vb_constrain(pos), click=True, free=free)
            self._vb_sync()
        event.accept()

    def _place_point(self, pos: QPointF, click: bool = False,
                     free: bool = False) -> None:
        """What a left click at ``pos`` does with the current drawing tool
        (all but Pen, Trim, Fillet, Extend and Offset, which have their own):
        the next point of a line, polygon or seam, of an arc or circle, a
        box's first or second corner, a hole... Enter places the point the
        value boxes give the same way. ``click``: it is a mouse press, whose
        release is then swallowed when it finishes a shape; ``free``: Ctrl
        is held -- a click on a line's start point doesn't close it."""
        if self.tool in _MULTI_TOOLS:
            if (self.tool == ARCCENTER and len(self._multi_pts) == 2
                    and (self._vb_value("sweep") or 0.0) < 0.0):
                # a sweep typed below zero turns clockwise: the same arc,
                # drawn counter-clockwise from its other end
                self._multi_pts[1], pos = pos, self._multi_pts[1]
            self._multi_pts.append(pos)
            if len(self._multi_pts) >= _MULTI_NEED[self.tool]:
                self._finalize_multi()
            else:
                self._update_multi_preview(pos)
            return
        if self.tool == HOLE:
            self._place_hole(pos)
        elif self.tool == TEXT:
            self._place_text(pos)
        elif self.tool in (MEASURE, DIMENSION):
            # two clicks: first sets the start, second finishes (or, with
            # Drag to draw on, a press-drag-release does it in one)
            if self._start is None:
                self._start = pos
                self._preview = QGraphicsPathItem()
                pen = QPen(self.preview_color(), 2, Qt.DashLine)
                pen.setCosmetic(True)
                self._preview.setPen(pen)
                self.scene_obj.addItem(self._preview)
            else:
                self._suppress_next_release = click
                self._finish_measure_like(pos)
        elif self._chain_tool():
            pts = self._poly_pts
            if (self.tool in (LINE, POLYGON) and len(pts) >= 2 and not free
                    and self._near(pos, pts[0])):
                self._finalize_poly(closed=True)    # back on the start: close
            else:
                pts.append(pos)
                self._update_poly_preview(pos)
        elif self.tool in _DRAG_TOOLS:
            if not self.drag_to_draw and self._start is not None:
                # click-to-place: this is the second click -> finish. Swallow
                # the release that follows: the view would otherwise get an
                # unpaired release that leaves the new shape un-grabbable
                # until you reselect it.
                start = self._start
                self._start = None
                self._clear_preview()
                self._suppress_next_release = click
                self._finalize_drag(start, pos)
                self._hide_snap_marker()
            else:
                # begin (drag-mode press, or first click of click-to-place)
                self._start = pos
                self._preview = QGraphicsPathItem()
                pen = QPen(self.preview_color(), 2, Qt.DashLine)
                pen.setCosmetic(True)
                self._preview.setPen(pen)
                self.scene_obj.addItem(self._preview)

    def _measure_text(self, a: QPointF, b: QPointF) -> str:
        import math
        dx, dy = b.x() - a.x(), b.y() - a.y()
        dist = (dx * dx + dy * dy) ** 0.5
        ang = math.degrees(math.atan2(dy, dx))
        from . import units as U
        return (f"length {U.fmt(dist)}   ∠ {ang:.1f}°   "
                f"(dx {U.fmt_num(dx)}, dy {U.fmt_num(dy)})")

    def _finish_measure_like(self, pos: QPointF) -> None:
        """Second point of a Measure / Dimension: report or create it."""
        start = self._start
        self._start = None
        self._clear_preview()
        if self.tool == MEASURE:
            self._show_measure(start, pos)
        else:
            self._add_dimension(start, pos)
        self._hide_snap_marker()

    def _show_measure(self, a: QPointF, b: QPointF) -> None:
        # drop back to Select FIRST: its hint used to overwrite the result in
        # the same click, so the distance was only ever readable while hovering
        self.toolFinished.emit()
        self.statusMessage.emit(self._measure_text(a, b))

    def _add_dimension(self, a: QPointF, b: QPointF) -> None:
        from leathercad.dimension import Dimension
        dim = Dimension(p1=Vec2(a.x(), a.y()), p2=Vec2(b.x(), b.y()),
                        offset=8.0, layer="Dimension",
                        a_ref=self._dim_attach(a), b_ref=self._dim_attach(b))
        self.doc.dimensions.append(dim)
        item = self._add_item(DimensionItem(dim, self))
        self.scene_obj.clearSelection()         # selected, like any new object
        item.setSelected(True)
        self.documentChangedSig.emit()
        self._emit_commit()
        self.toolFinished.emit()
        self.statusMessage.emit(self._measure_text(a, b)
                                + "   (arrow keys nudge the dimension)")

    def cancel_in_progress(self) -> None:
        """Abandon whatever the current tool has half-drawn: a first corner,
        polygon / seam / pen points, arc or calibration clicks, and their
        dashed previews. Used when the tool changes under them."""
        self._cancel_poly()
        self._cancel_pen()
        self._cancel_multi()
        self._cal_pts = []
        self._start = None
        self._clear_preview()
        self._hide_snap_marker()
        self._vb_sync()

    def take_last_created(self):
        """The item the last tool action created (and forget it) -- what a
        finished tool hands the Properties panel to focus."""
        item = getattr(self, "_last_created", None)
        self._last_created = None
        return item if (item is not None and _alive(item)) else None

    def _dim_attach(self, world: QPointF):
        """If ``world`` sits on a shape's snap node, return (shape_id, u, v) --
        fractional position in that shape's bounding box -- so the dimension
        endpoint tracks the shape through moves and resizes."""
        tol = 1.5
        best, best_d = None, tol
        for it in self.scene_obj.items():
            if not isinstance(it, ShapeItem):
                continue
            for n in it.world_snap_nodes():
                d = ((n.x - world.x()) ** 2 + (n.y - world.y()) ** 2) ** 0.5
                if d < best_d:
                    best_d, best = d, it
        if best is None:
            return None
        minx, miny, maxx, maxy = best.model.bounds()
        w = (maxx - minx) or 1e-9
        h = (maxy - miny) or 1e-9
        return (best.model.shape_id, (world.x() - minx) / w,
                (world.y() - miny) / h)

    def _dim_world(self, ref, fallback: Vec2, by_id=None) -> Vec2:
        if not ref:
            return fallback
        sid, u, v = ref
        if by_id is not None:
            sh = by_id.get(sid)
        else:
            sh = next((s for s in self.doc.shapes if s.shape_id == sid), None)
        if sh is None:
            return fallback
        minx, miny, maxx, maxy = sh.bounds()
        return Vec2(minx + u * (maxx - minx), miny + v * (maxy - miny))

    def update_dimensions(self, only=None) -> None:
        """Recompute associative dimension endpoints from their shapes (called
        after a move/resize) and refresh the dimension items' geometry + label.
        ``only`` -- shape ids that moved: dimensions anchored elsewhere are
        left alone (re-anchoring every dimension on every mouse move halved
        the drag frame rate with twenty of them)."""
        dims = list(getattr(self.doc, "dimensions", []))
        if not dims:
            return
        by_id = {s.shape_id: s for s in self.doc.shapes}
        touched = set()
        for dm in dims:
            if not (dm.a_ref or dm.b_ref):
                continue
            if only is not None and not (
                    (dm.a_ref and dm.a_ref[0] in only)
                    or (dm.b_ref and dm.b_ref[0] in only)):
                continue
            p1 = self._dim_world(dm.a_ref, dm.p1, by_id)
            p2 = self._dim_world(dm.b_ref, dm.p2, by_id)
            if p1 != dm.p1 or p2 != dm.p2:
                dm.p1, dm.p2 = p1, p2
                touched.add(id(dm))
        for it in self.scene_obj.items():
            if isinstance(it, DimensionItem) and (only is None
                                                  or id(it.dim) in touched):
                it.sync_from_model()

    def _place_text(self, pos: QPointF) -> None:
        from PySide6.QtWidgets import QInputDialog
        from leathercad.text import TextShape
        text, ok = QInputDialog.getText(self, "Text", "Lettering:")
        if not ok or not text.strip():
            self.toolFinished.emit()
            return
        size = getattr(self, "text_size", 8.0)
        from . import fonts
        family = fonts.default_family()
        contours = bake_text_contours(text, family, size)
        tx = TextShape(text=text,
                       contours=[[Vec2(p.x, p.y) for p in c] for c in contours],
                       size=size, font_family=family,
                       transform=Transform(x=pos.x(), y=pos.y()),
                       layer="Engrave" if self.doc.layer("Engrave") else self._current_layer)
        self.doc.texts.append(tx)
        item = self._add_item(TextItem(tx, self))
        self.scene_obj.clearSelection()
        item.setSelected(True)
        self._last_created = item
        self.documentChangedSig.emit()
        self._emit_commit()
        self.toolFinished.emit()

    def rebake_text(self, model) -> None:
        """Re-bake a text model's stored contours from its current string / font /
        size / style. Kept here so the model stays Qt-free (baking needs Qt)."""
        model.contours = bake_text_contours(
            model.text, model.font_family, model.size,
            bold=model.bold, italic=model.italic, tracking=model.tracking)

    def edit_text_item(self, item) -> None:
        """Open the text edit dialog on a TextItem and apply the result live
        (re-bakes the glyph contours), committed to history."""
        from .textdialog import TextEditDialog
        m = item.model
        dlg = TextEditDialog(m, self)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return
        v = dlg.values()
        m.text = v["text"]
        m.font_family = v["font_family"]
        m.size = v["size"]
        m.bold = v["bold"]
        m.italic = v["italic"]
        m.tracking = v["tracking"]
        self.rebake_text(m)
        item.sync_from_model()
        self.refresh_item(item)
        self.selectionChangedSig.emit()
        self._emit_commit()

    def _apply_ortho(self, start: QPointF, pos: QPointF) -> QPointF:
        """Constrain ``pos`` to a 0 / 45 / 90 degree ray from ``start`` (Shift)."""
        dx, dy = pos.x() - start.x(), pos.y() - start.y()
        length = (dx * dx + dy * dy) ** 0.5
        if length < 1e-9:
            return pos
        step = math.pi / 4.0
        ang = round(math.atan2(dy, dx) / step) * step
        return QPointF(start.x() + length * math.cos(ang),
                       start.y() + length * math.sin(ang))

    def _ortho_anchor(self) -> QPointF | None:
        """The point ortho locks are measured from for the current tool."""
        if self._start is not None and self.tool in (LINE, CONSTRUCTION):
            return self._start
        if self._poly_pts and self._chain_tool():
            return self._poly_pts[-1]
        return None

    def _ortho_edge_snap(self, anchor: QPointF, op: QPointF):
        """Ortho + object snap: when locked to an ortho ray, snap the point to
        where that ray CROSSES a nearby outline / guide edge (e.g. a vertical
        cut line while you draw horizontally), on its true lines, arcs and
        curves. Returns a QPointF or None."""
        if not self.snap_to_nodes:
            return None
        x = self._ray_crossing(Vec2(anchor.x(), anchor.y()),
                               Vec2(op.x(), op.y()), 10.0 / self._zoom)
        return QPointF(x.x, x.y) if x is not None else None

    def _maybe_ortho(self, raw: QPointF, pos: QPointF, event):
        """Return (pos, applied, kind): lock to 0/45/90 from the anchor when
        Shift held. While locked, still snap to where the ortho ray crosses a
        nearby edge, so you can e.g. draw horizontally onto a vertical cut
        line; ``kind`` is 'cross' when such a snap took, else None."""
        if not (event.modifiers() & Qt.ShiftModifier):
            return pos, False, None
        anchor = self._ortho_anchor()
        if anchor is None:
            return pos, False, None
        op = self._apply_ortho(anchor, raw)
        if pos != raw:
            # take the LENGTH from the snapped point (grid, node...): its
            # projection on the locked ray -- the raw cursor gave 40.471 mm
            # on a 1 mm grid
            ux, uy = op.x() - anchor.x(), op.y() - anchor.y()
            n = math.hypot(ux, uy)
            if n > 1e-9:
                ux, uy = ux / n, uy / n
                t = (pos.x() - anchor.x()) * ux + (pos.y() - anchor.y()) * uy
                op = QPointF(anchor.x() + ux * t, anchor.y() + uy * t)
        if not event.modifiers() & Qt.ControlModifier:     # Ctrl: no snap
            crossed = self._ortho_edge_snap(anchor, op)
            if crossed is not None:
                return crossed, True, "cross"
        return op, True, None

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MiddleButton and hasattr(self, "_pan_last"):
            delta = event.position() - self._pan_last
            self._pan_last = event.position()
            self.translate(delta.x() / self._zoom, -delta.y() / self._zoom)
            return
        raw = self.mapToScene(event.position().toPoint())
        self.cursorMoved.emit(raw.x(), raw.y())
        if self.tool == TRIM:
            self._hide_snap_marker()
            self._update_trim_hover(Vec2(raw.x(), raw.y()))
            super().mouseMoveEvent(event)
            return
        if self.tool == OFFSET:
            self._hide_snap_marker()
            if self._offset_item is not None:
                self._offset_cursor = Vec2(raw.x(), raw.y())
                self._vb_view = event.position().toPoint()
                self._vb_sync()
                self._update_offset_preview(self._offset_cursor)
                self._vb_place()
            super().mouseMoveEvent(event)
            return
        if self.tool == UNDERLAYCAL and self._cal_pts:
            # live rubber line + on-screen distance from the first calibration
            # click, so it's obvious where the pointer and the span are
            a = self._cal_pts[0]
            if self._preview is not None and _alive(self._preview):
                path = QPainterPath()
                path.moveTo(a)
                path.lineTo(raw)
                self._preview.setPath(path)
            self._show_snap_marker(QPointF(raw.x(), raw.y()), "end")
            d = ((raw.x() - a.x()) ** 2 + (raw.y() - a.y()) ** 2) ** 0.5
            self.statusMessage.emit(
                f"Calibrate: {U.fmt(d)} on screen · click the SECOND point")
            super().mouseMoveEvent(event)
            return
        pos = raw
        if self.tool != SELECT:
            free = bool(event.modifiers() & Qt.ControlModifier)
            if free:
                # Ctrl: the point goes exactly where the cursor is
                pos, guides, kind = raw, [], None
            else:
                pos, vtx, guides, kind = self._smart_snap(raw)
            pos, applied, okind = self._maybe_ortho(raw, pos, event)  # 0/45/90
            if applied:
                guides, kind = [], okind
            if not free and self._chain_closes_at(pos):
                pos, guides, kind = QPointF(self._poly_pts[0]), [], "end"
            self._show_align_guides(guides)
            if free:
                self._hide_snap_nodes()
            else:
                self._show_snap_nodes(raw)
            self._show_snap_marker(pos, kind)
            self.statusMessage.emit(_SNAP_LABEL.get(kind, ""))
            self._vb_cursor = QPointF(pos)
            self._vb_view = event.position().toPoint()
            self._vb_sync()
        else:
            self._hide_snap_marker()
        if self.tool == PEN and self._pen_pts:
            if self._pen_drag and (event.buttons() & Qt.LeftButton):
                a = self._pen_pts[-1]                 # pull a free tangent handle
                self._pen_handles[-1] = QPointF(raw.x() - a.x(), raw.y() - a.y())
                self._update_pen_preview(None, dragging=True)
                self.statusMessage.emit("drag to shape the curve · release for a corner")
            else:
                self._update_pen_preview(pos, dragging=False)
                self.statusMessage.emit(
                    f"{len(self._pen_pts)} pts · click to add, drag to curve · "
                    "right-click / Enter to finish, click start to close")
        elif self.tool != SELECT:
            self._update_draw_preview(pos)
        super().mouseMoveEvent(event)

    def _update_draw_preview(self, pos: QPointF) -> None:
        """The dashed preview of the shape being drawn and its figures in the
        status bar and the value boxes, for the cursor at ``pos`` (snapped):
        what the next click -- or Enter -- would make, held to whatever has
        been typed."""
        cur = pos
        pos = self._vb_constrain(pos)
        if (self._preview is not None and self._start is not None
                and self.tool in (MEASURE, DIMENSION)):
            path = QPainterPath()
            path.moveTo(self._start)
            path.lineTo(pos)
            self._preview.setPath(path)
            self.statusMessage.emit(self._measure_text(self._start, pos))
        elif self._preview is not None and self._start is not None:
            # Perfect fit: the rubber band shows the perfect size the shape
            # will take (the cursor itself stays free)
            end, fit = self._perfect_draw(self._start, pos)
            self._preview.setPath(self._preview_path(
                self._start, end,
                fit.corner_radius if fit is not None else None))
            dx = pos.x() - self._start.x()
            dy = pos.y() - self._start.y()
            w, h = abs(dx), abs(dy)
            if fit is not None:
                kind = ("rect" if self.tool in (RECT, ROUNDED) else
                        "circle" if self.tool == CIRCLE else "oval")
                self.statusMessage.emit(self._perfect_fit_text(
                    kind, fit, self._default_stitch()))
            elif self.tool in (CIRCLE,):
                r = math.hypot(w, h)          # through the cursor
                self.statusMessage.emit(f"ø {U.fmt(2 * r)}   r {U.fmt(r)}")
            elif self.tool in (LINE, CONSTRUCTION):
                self.statusMessage.emit(self._length_text(dx, dy))
            else:
                self.statusMessage.emit(f"{U.fmt_num(w)} × {U.fmt(h)}")
        elif self.tool in _MULTI_TOOLS and self._multi_pts:
            self._update_multi_preview(pos)
            self.statusMessage.emit(_MULTI_HINT.get(
                (self.tool, len(self._multi_pts)), ""))
        elif self._poly_pts and self._chain_tool():
            self._update_poly_preview(pos)
            last = self._poly_pts[-1]
            text = (self._length_text(pos.x() - last.x(), pos.y() - last.y())
                    + f"   ({len(self._poly_pts)} pts)")
            if self._chain_closes_at(pos):
                text += " · click to close"
            elif self.tool == LINE:
                text += " · Enter or Esc ends the line, its start closes it"
            self.statusMessage.emit(text)
        self._vb_update_live(cur)
        self._vb_place()

    @staticmethod
    def _length_text(dx: float, dy: float) -> str:
        """A segment's length and angle, for the status bar."""
        ang = math.degrees(math.atan2(dy, dx)) if (dx or dy) else 0.0
        return f"length {U.fmt(math.hypot(dx, dy))}   ∠ {ang:.1f}°"

    def _chain_closes_at(self, pos: QPointF) -> bool:
        """Whether a click at ``pos`` would close the line or polygon being
        drawn: it is on the start point (Ctrl aside) and nothing is typed."""
        pts = self._poly_pts
        return (self.tool in (LINE, POLYGON) and self._chain_tool()
                and len(pts) >= 2 and not self._vb_any()
                and self._near(pos, pts[0]))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MiddleButton:
            self.setCursor(Qt.ArrowCursor)
            return
        if self._suppress_next_release:      # release of a click-to-place finish
            self._suppress_next_release = False
            event.accept()
            return
        if self.tool == PEN:
            if self._pen_drag:
                self._pen_drag = False
                h = self._pen_handles[-1] if self._pen_handles else None
                if h is not None and (h.x() ** 2 + h.y() ** 2) ** 0.5 < 2.0 / self._zoom:
                    self._pen_handles[-1] = None     # negligible pull -> corner
                self._update_pen_preview(None, dragging=False)
            event.accept()
            return
        raw = self.mapToScene(event.position().toPoint())
        pos = raw
        if self.tool != SELECT:
            if not event.modifiers() & Qt.ControlModifier:
                pos, _v = self.snap(raw)
            # the same Shift lock the preview showed while dragging
            pos, _o, _k = self._maybe_ortho(raw, pos, event)
        # In drag mode, releasing finishes the shape. In click-to-place mode the
        # release after the first click does nothing (the second click finishes).
        if (self.drag_to_draw and self._preview is not None
                and self._start is not None and self.tool in _DRAG_TOOLS):
            self.scene_obj.removeItem(self._preview)
            self._preview = None
            start, self._start = self._start, None
            self._finalize_drag(start, pos)
            self._hide_snap_marker()
            event.accept()
            return
        if (self.drag_to_draw and self._start is not None
                and self.tool in (MEASURE, DIMENSION)):
            # Measure / Dimension used to be impossible with Drag to draw on:
            # the release fell into the shape finaliser and threw the start
            # away. A real drag finishes here; a plain click waits for the
            # second click, as the hint says.
            dx, dy = pos.x() - self._start.x(), pos.y() - self._start.y()
            if math.hypot(dx, dy) > 4.0 / max(self._zoom, 1e-6):
                self._finish_measure_like(pos)
            event.accept()
            return
        pend, self._click_pick = getattr(self, "_click_pick", None), None
        # A drag is the pointer moving, not something moving: a selection
        # dragged and held still by what it snapped to used to be taken for
        # a plain click -- and the item behind the pointer got selected (or
        # a Ctrl-pressed item deselected) as it was let go.
        pressed_at, self._press_vp = getattr(self, "_press_vp", None), None
        self._release_dragged = (
            pressed_at is not None
            and (event.position().toPoint() - pressed_at).manhattanLength()
            > self._CLICK_SLOP_PX)
        on_square = isinstance(self.scene_obj.mouseGrabberItem(), MoveHandle)
        super().mouseReleaseEvent(event)
        if (on_square and event.button() == Qt.LeftButton
                and not self._moved_during_press
                and not self._release_dragged):
            self._click_through(event.position().toPoint())
        if (pend is not None and event.button() == Qt.LeftButton
                and not self._moved_during_press
                and not self._release_dragged and _alive(pend)):
            # a plain click inside a multi-selection (the press went to a
            # selected item so that a drag would move them all): the click
            # itself means the nearest item, on its own
            self.scene_obj.clearSelection()
            pend.setSelected(True)
            self.select_group_of(pend)
        self._release_dragged = False
        if event.button() == Qt.LeftButton and self._moved_during_press:
            self._moved_during_press = False
            self._emit_commit()

    def mouseDoubleClickEvent(self, event):
        if self._chain_tool() and self._poly_pts:
            self._finalize_poly()
            self._vb_sync()
            event.accept()
            return
        if self.tool == PEN and self._pen_pts:
            self._finish_pen(closed=False)   # double-click ends an open curve
            event.accept()
            return
        if self.tool == SELECT:
            pos = self.mapToScene(event.position().toPoint())
            # already node-editing: a double-click on an edge inserts a node
            if self._edit_owner is not None and self.insert_node_at(
                    Vec2(pos.x(), pos.y())):
                event.accept()
                return
            it = self.pick_item(event.position().toPoint())
            if isinstance(it, (ResizeHandle, RotateHandle, MoveHandle)):
                # The selection box's grips sit right on a curve's ends and
                # extremes -- exactly where you double-click to edit it -- and
                # are a fixed size on screen, so on a short or flat curve, or
                # zoomed out, they cover most of it. They have no double-click
                # action of their own: look through them to whatever is
                # beneath, else to the shape they belong to.
                under = self.pick_candidates(event.position().toPoint(),
                                             through_grips=True)
                it = (under[0] if under
                      else getattr(it, "owner", None) or it)
            # double-click a text -> open its edit dialog (string / font / style)
            towner = it
            while towner is not None and not isinstance(towner, TextItem):
                towner = towner.parentItem()
            if isinstance(towner, TextItem):
                self.edit_text_item(towner)
                event.accept()
                return
            owner = it
            while owner is not None and not isinstance(owner, (ShapeItem, StitchLineItem)):
                owner = owner.parentItem()
            if isinstance(owner, StitchLineItem) or (
                    isinstance(owner, ShapeItem)
                    and isinstance(owner.model,
                                   (Polygon, PathShape, EditablePath))):
                self.enter_vertex_edit(owner)
                event.accept()
                return
            # nothing to edit: Qt treats the second click as a press on the
            # topmost item -- give it to the nearest one, as the first was
            top = self.itemAt(event.position().toPoint())
            if (isinstance(it, self._PICKABLE) and _alive(it)
                    and top is not None and it is not top):
                z = it.zValue()
                it.setZValue(1e9)
                try:
                    super().mouseDoubleClickEvent(event)
                finally:
                    if _alive(it):
                        it.setZValue(z)
                return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event):
        # Right-click finishes a pen curve instead of opening the menu. Handle it
        # here too (not just in mousePressEvent) because some platforms deliver
        # the context-menu event on the press -- and swallow the menu that the
        # just-finished right-click would otherwise pop after we switch to Select.
        if self.tool == PEN or self._pen_rmb:
            self._pen_rmb = False
            if self._pen_pts:
                self._finish_pen(closed=False)
            event.accept()
            return
        if self._drawing_in_progress():
            # half-way through a shape: finish it or cancel it, as Fusion's
            # right-click OK / Cancel (it used to open the editing menu and
            # leave the shape hanging)
            self._draw_menu(event)
            event.accept()
            return
        # select the item under the cursor if it isn't already selected (the
        # nearest one, as a left-click picks it)
        it = self.pick_item(event.pos())
        if hasattr(it, "grip") and hasattr(it, "owner"):
            it = it.owner          # a resize grip sits on the edge midpoint
        owner = it
        while owner is not None and not isinstance(
                owner, (ShapeItem, StitchLineItem, HoleItem, TextItem)):
            owner = owner.parentItem()
        if owner is not None and not owner.isSelected():
            self.scene_obj.clearSelection()
            owner.setSelected(True)

        sel = self.selected_items()
        shapes = [i for i in sel if isinstance(i, ShapeItem)]
        texts = [i for i in sel if isinstance(i, TextItem)]
        holes = [i for i in sel if isinstance(i, HoleItem)]
        can_group = len(shapes) == 1 and bool(holes)
        can_ungroup = any(
            isinstance(i, StitchLineItem)
            or (isinstance(i, ShapeItem)
                and (i.model.baked_holes
                     or (i.model.stitch and i.model.stitch.enabled)))
            for i in sel)

        can_nodes = len(shapes) == 1
        parametric = can_nodes and not isinstance(
            shapes[0].model, (Polygon, PathShape, EditablePath))

        menu = QMenu(self)
        a_seltool = None
        if self.tool != SELECT:          # a drawing tool stays on: a way out
            a_seltool = menu.addAction("Back to the Select tool (Esc)")
            menu.addSeparator()
        # -- node editing: the clicked node / edge of the path being edited
        node_item, node_idx, edge_idx, edge_kind = None, None, None, None
        if self._edit_owner is not None and _alive(self._edit_owner) \
                and isinstance(self._edit_owner.model, EditablePath):
            ep = self._edit_owner.model
            wp = self.mapToScene(event.pos())
            local = ep.transform.inverse_apply(Vec2(wp.x(), wp.y()))
            tol = 10.0 / max(self._zoom, 1e-6)
            if ep.nodes:
                k = min(range(len(ep.nodes)),
                        key=lambda i: (ep.nodes[i] - local).length())
                if (ep.nodes[k] - local).length() <= tol:
                    node_item, node_idx = self._edit_owner, k
            if node_idx is None and ep.edges:
                from leathercad.modify import nearest_on_edge
                best = min(((nearest_on_edge(ep, i, local)[2], i)
                            for i in range(len(ep.edges))), default=None)
                if best is not None and best[0] <= tol:
                    node_item, edge_idx = self._edit_owner, best[1]
                    e = ep.edges[edge_idx]
                    edge_kind = ("arc" if e.kind == "arc" and e.mid is not None
                                 else "bezier" if e.kind == "bezier"
                                 and e.c1 is not None else "line")
        a_nrm = a_brk = a_line = a_arc = a_bez = None
        if node_item is not None:
            if node_idx is not None:
                a_nrm = menu.addAction("Remove node (keep the curve)")
                ep = node_item.model
                a_brk = menu.addAction("Open the path here" if ep.closed
                                       else "Split the path here")
                a_brk.setEnabled(ep.closed or 0 < node_idx < len(ep.nodes) - 1)
            else:
                a_line = menu.addAction("Make this edge straight")
                a_arc = menu.addAction("Make this edge an arc")
                a_bez = menu.addAction("Make this edge a curve")
                {"line": a_line, "arc": a_arc, "bezier": a_bez}[edge_kind] \
                    .setEnabled(False)
            menu.addSeparator()
        # -- a radius dimension on the arc / circle under the cursor
        a_rdim = None
        rdim = None
        if isinstance(owner, ShapeItem):
            wp = self.mapToScene(event.pos())
            rdim = self._arc_under(owner.model, Vec2(wp.x(), wp.y()))
            if rdim is not None:
                a_rdim = menu.addAction("Radius dimension")
        a_mgroup = menu.addAction("Group (move together)")
        a_mgroup.setEnabled(len(sel) >= 2)
        a_mungroup = menu.addAction("Ungroup (move group)")
        a_mungroup.setEnabled(self.selection_has_group())
        menu.addSeparator()
        a_group = menu.addAction("Group holes into shape")
        a_group.setEnabled(can_group)
        a_ungroup = menu.addAction("Ungroup stitching → individual holes")
        a_ungroup.setEnabled(can_ungroup)
        a_nodes = menu.addAction("Convert to editable nodes"
                                 if parametric else "Edit nodes")
        a_nodes.setEnabled(can_nodes)
        a_break = menu.addAction("Break apart into segments")
        a_break.setEnabled(bool(shapes) or bool(texts))
        a_join = menu.addAction("Join / weld segments")
        a_join.setEnabled(len(shapes) >= 2)
        a_offset = menu.addAction("Offset / seam allowance…")
        a_offset.setEnabled(bool(shapes))
        # mark an open line as a fold/score line for the 3D assembly preview
        line_like = (len(shapes) == 1
                     and not shapes[0].model.local_path().closed)
        is_fold = line_like and shapes[0].model.is_fold_line
        a_fold = menu.addAction("Unmark fold line" if is_fold
                                else "Mark as fold line")
        a_fold.setEnabled(line_like)
        # the leather the chosen pieces are cut from: what the 3D assembly
        # preview stacks and folds them as thick as
        leather = self._leather_items(shapes)
        a_thick = menu.addAction("Leather thickness…")
        a_thick.setEnabled(bool(leather))
        a_thick.setToolTip("How thick the leather of a closed piece is, for "
                           "the 3D assembly preview")
        # which edge of a stitched piece was right-clicked: sew it or not
        edge_item, edge_idx, edge_on = None, None, True
        edge_tip = ""
        if (isinstance(owner, ShapeItem) and owner.model.stitch is not None
                and owner.model.stitch.enabled and not owner.model.baked_holes):
            from leathercad.shapes import segment_index_at, stitched_edge_flags
            if isinstance(owner.model, Ellipse):      # Circle too
                # the rim is one edge drawn as dozens of facets: toggling one
                # facet opens a 2 mm gap, not a quarter of the ring
                edge_tip = ("A circle's rim is a single edge. Convert it to "
                            "nodes first (Ctrl+K) to sew it in parts.")
            else:
                wp = self.mapToScene(event.pos())
                edge_idx = segment_index_at(owner.model, Vec2(wp.x(), wp.y()),
                                            12.0 / max(self._zoom, 1e-6))
                if edge_idx is not None:
                    edge_item = owner
                    edge_on = stitched_edge_flags(owner.model)[edge_idx]
        a_edge = menu.addAction("Stitch this edge" if not edge_on
                                else "Don't stitch this edge")
        a_edge.setEnabled(edge_item is not None)
        if edge_tip:
            a_edge.setToolTip(edge_tip)
        a_keep = menu.addAction("Stitch keep-out…")
        a_keep.setEnabled(bool(shapes))
        a_keep.setToolTip("Stitch holes keep this far from the shape's centre "
                          "(hardware gets one automatically)")
        a_alledges = menu.addAction("Stitch all edges")
        a_alledges.setEnabled(bool(
            shapes and any(getattr(i.model, "stitch_edges", None) is not None
                           and not all(i.model.stitch_edges)
                           for i in shapes)))
        menu.addSeparator()
        a_union = menu.addAction("Union (merge shapes)")
        a_union.setEnabled(len(shapes) >= 2)
        a_subtract = menu.addAction("Subtract (bottom − top)")
        a_subtract.setEnabled(len(shapes) >= 2)
        a_intersect = menu.addAction("Intersect")
        a_intersect.setEnabled(len(shapes) >= 2)
        menu.addSeparator()
        a_dup = menu.addAction("Duplicate")
        a_dup.setEnabled(bool(shapes))
        a_back = menu.addAction("Make back piece (mirror)")
        a_back.setEnabled(bool(shapes))
        a_del = menu.addAction("Delete")
        a_del.setEnabled(bool(sel))
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen is a_seltool:
            self.requestSelectTool.emit()
        elif chosen is a_nrm:
            self.remove_node_index(node_item, node_idx)
        elif chosen is a_brk:
            self.break_path_at_node(node_item, node_idx)
        elif chosen in (a_line, a_arc, a_bez):
            self.convert_edge_kind(node_item, edge_idx,
                                   {a_line: "line", a_arc: "arc",
                                    a_bez: "bezier"}[chosen])
        elif chosen is a_rdim:
            self.add_radius_dimension(*rdim)
        elif chosen is a_mgroup:
            self.make_group()
        elif chosen is a_mungroup:
            self.ungroup_group()
        elif chosen is a_group:
            self.group_selected()
        elif chosen is a_ungroup:
            self.ungroup_selected()
        elif chosen is a_nodes:
            self.convert_to_nodes()
        elif chosen is a_break:
            self.break_apart_selected()
        elif chosen is a_join:
            self.join_selected()
        elif chosen is a_offset:
            dist, ok = self._ask_offset_distance()
            if ok:
                self.offset_selected(dist)
        elif chosen is a_fold:
            self.toggle_fold_line(shapes[0])
        elif chosen is a_thick:
            from .prompts import ask_length
            cur = float(getattr(leather[0].model, "thickness", 0.0) or 0.0)
            what = ("this piece's leather is" if len(leather) == 1 else
                    f"the leather of these {len(leather)} pieces is")
            t, ok = ask_length(
                self, "Leather thickness", "Thickness", cur, 0.0, 12.0, 2,
                hint=f"How thick {what}: the 3D assembly preview stacks and "
                     "folds a piece at its thickness. 0 = not set: the "
                     "preview gives it one when the piece is put on a stack.")
            if ok:
                self.set_thickness(leather, t)
        elif chosen is a_edge:
            self.toggle_stitch_edge(edge_item, edge_idx)
        elif chosen is a_alledges:
            self.stitch_all_edges(shapes)
        elif chosen is a_keep:
            from .prompts import ask_length
            cur = max((float(getattr(i.model, "keepout", 0.0) or 0.0)
                       for i in shapes), default=0.0)
            r, ok = ask_length(
                self, "Stitch keep-out", "Keep-out radius", cur, 0.0, 500.0, 2,
                hint="Stitch holes keep this far from the shape's centre "
                     "(the cap or flange of a piece of hardware plus "
                     "clearance). 0 = none.")
            if ok:
                self.set_keepout(shapes, r)
        elif chosen is a_union:
            self.boolean_selected("union")
        elif chosen is a_subtract:
            self.boolean_selected("difference")
        elif chosen is a_intersect:
            self.boolean_selected("intersection")
        elif chosen is a_dup:
            self.duplicate_selected()
        elif chosen is a_back:
            self.make_back_piece_selected()
        elif chosen is a_del:
            self.delete_selected()

    def event(self, e):
        t = e.type()
        if (t == QEvent.ShortcutOverride and self._vb_active()
                and self._vb_takes(e)):
            # while the value boxes show, what is typed goes into them: "25"
            # used to switch to the 2-point circle and the centre arc and
            # throw the line away, and Backspace deleted the last shape
            e.accept()
            return True
        if (t == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab)
                and self._vb_active()):
            self.keyPressEvent(e)            # Tab moves box, not focus
            return True
        return super().event(e)

    def keyPressEvent(self, event):
        if self._vb_active() and self._vb_key(event):
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            if self.tool == LINE and self._chain_tool() \
                    and self._chain_points() >= 2:
                # Esc ends a line and keeps what was drawn, as in Fusion; a
                # second Esc goes back to Select
                self._finalize_poly()
                self._vb_sync()
                return
            # Esc cancels whatever is in progress; a second Esc (nothing in
            # progress) drops back to the pointer/Select tool.
            busy = (bool(self._poly_pts) or bool(self._pen_pts)
                    or bool(self._multi_pts) or bool(self._cal_pts)
                    or self._offset_item is not None
                    or self._start is not None or bool(self._handles))
            self._cancel_drawing()
            self.clear_vertex_handles()
            if not busy and self.tool != SELECT:
                self.requestSelectTool.emit()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self._poly_pts:
                self._finalize_poly()
            elif self._pen_pts:
                self._finish_pen(closed=False)
            self._vb_sync()
        elif event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up,
                             Qt.Key_Down) and self.selected_items():
            # nudge: 1 mm, Shift 10 mm, Ctrl 0.1 mm -- or 1/16, 1/2 and 1/64 in
            # with inches showing (world Y is up on screen)
            step = U.nudge_step(bool(event.modifiers() & Qt.ShiftModifier),
                                bool(event.modifiers() & Qt.ControlModifier))
            dx = {Qt.Key_Left: -step, Qt.Key_Right: step}.get(event.key(), 0.0)
            dy = {Qt.Key_Down: -step, Qt.Key_Up: step}.get(event.key(), 0.0)
            self.nudge_selected(dx, dy)
            event.accept()
        else:
            super().keyPressEvent(event)

    def _cancel_drawing(self) -> None:
        """Drop whatever the tool has half-drawn (Esc, or Cancel on the
        right-click menu): the tool stays on."""
        self._cancel_poly()
        self._cancel_pen()
        self._cancel_multi()
        self._cancel_offset()
        if self._cal_pts:                # drop the calibration rubber line
            self._cal_pts = []
            self._clear_preview()
            self._hide_snap_marker()
        if self._start is not None:      # cancel an in-progress click-draw
            self._start = None
            self._clear_preview()
            self._hide_snap_marker()
            self.statusMessage.emit("")
        self._vb_sync()

    def _draw_menu_entries(self) -> list:
        """The right-click menu while a shape is half-drawn: ``[(text,
        enabled, what it does)]``."""
        out = []
        if self._chain_tool() and self._poly_pts:
            n = self._chain_points()
            if self.tool == LINE:
                out.append(("Finish line", n >= 2,
                            lambda: self._finalize_poly()))
                out.append(("Close outline", n >= 3,
                            lambda: self._finalize_poly(closed=True)))
            elif self.tool == POLYGON:
                out.append(("Finish polygon", n >= 3,
                            lambda: self._finalize_poly()))
            else:
                out.append(("Finish", n >= 2, lambda: self._finalize_poly()))
        out.append(("Cancel", True, self._cancel_drawing))
        return out

    def _draw_menu(self, event) -> None:
        menu = QMenu(self)
        acts = []
        for text, enabled, do in self._draw_menu_entries():
            act = menu.addAction(text)
            act.setEnabled(enabled)
            acts.append((act, do))
        chosen = menu.exec(event.globalPos())
        for act, do in acts:
            if chosen is act:
                do()
        self._vb_sync()

    def _drawing_in_progress(self) -> bool:
        """Whether a shape is half-drawn (a pen curve aside, which a
        right-click finishes)."""
        return (bool(self._poly_pts) or bool(self._multi_pts)
                or bool(self._cal_pts) or self._offset_item is not None
                or self._start is not None)

    def _chain_points(self) -> int:
        """How many different points the line / polygon / seam has."""
        n, last = 0, None
        for p in self._poly_pts:
            if last is None or math.hypot(p.x() - last.x(),
                                          p.y() - last.y()) > 1e-6:
                n += 1
            last = p
        return n

    # -- value boxes: sizes typed while drawing ----------------------------
    def _chain_tool(self) -> bool:
        """Whether the tool draws a chain of points: a polygon, score line
        or seam, and a line (one joined path) unless Drag to draw is on."""
        return self.tool in _POLY_TOOLS or (self.tool == LINE
                                            and not self.drag_to_draw)

    def _vb_specs(self) -> tuple:
        """The value boxes for where the current tool is, or ()."""
        t = self.tool
        if self._chain_tool():
            return _VB_LINE if self._poly_pts else ()
        if self.drag_to_draw and t in _DRAG_TOOLS:
            return ()          # one press-drag-release: no time to type
        if self._start is not None:
            if t in (LINE, CONSTRUCTION):
                return _VB_LINE
            if t in (RECT, ROUNDED, ELLIPSE, SLOT):
                return _VB_BOX
            if t == CIRCLE:
                return _VB_CIRCLE
            return ()
        n = len(self._multi_pts)
        if t == CIRCLE2 and n == 1:
            return _VB_CIRCLE
        if t == ARCCENTER and n == 1:
            return _VB_RADIUS
        if t == ARCCENTER and n == 2:
            return _VB_SWEEP
        if t == OFFSET and self._offset_item is not None:
            return _VB_DIST
        return ()

    def _vb_anchor(self) -> Optional[QPointF]:
        """The point the boxes measure from: a chain's last point, a box's
        first corner, a circle's centre or first end, an arc's centre."""
        if self._chain_tool() and self._poly_pts:
            return self._poly_pts[-1]
        if self._start is not None:
            return self._start
        if self._multi_pts:
            return self._multi_pts[0]
        return None

    def _vb_active(self) -> bool:
        return self._vb is not None and bool(self._vb.fields)

    def _vb_any(self) -> bool:
        """Whether a typed value holds the shape being drawn."""
        return self._vb_active() and self._vb.any_value()

    def _vb_value(self, key: str) -> Optional[float]:
        return self._vb.value(key) if self._vb_active() else None

    def _vb_sync(self) -> None:
        """Show the boxes for the step the tool is at, new ones (and what
        was typed dropped) when the step changes; hide them when there are
        none."""
        specs = self._vb_specs()
        if not specs:
            if self._vb is not None and self._vb.fields:
                self._vb.clear()
            return
        a = self._vb_anchor()
        stage = (self.tool, specs, len(self._poly_pts), len(self._multi_pts),
                 id(self._offset_item) if self._offset_item is not None
                 else 0, None if a is None else (a.x(), a.y()))
        if self._vb is None:
            self._vb = ValueBoxes(self)
        self._vb.dark = self.dark
        if self._vb.stage != stage:
            self._vb.set_fields(specs, stage)
            if self.tool != OFFSET:
                self._vb_update_live(self._vb_cursor if self._vb_cursor
                                     is not None else a)
            self._vb_place()

    def _vb_place(self) -> None:
        """Put the boxes beside the cursor."""
        if not self._vb_active():
            return
        at = self._vb_view
        if at is None:
            a = self._vb_anchor()
            at = self.mapFromScene(a) if a is not None else QPoint(40, 40)
        self._vb.place_near(at)

    def _vb_constrain(self, pos: QPointF) -> QPointF:
        """The point a click at ``pos`` places, held to what is typed: a
        length along the mouse's direction, an angle with the mouse's
        length along it, a width and height towards the mouse, a diameter
        or radius, a sweep. ``pos`` itself when nothing is typed."""
        if not self._vb_any():
            return pos
        a = self._vb_anchor()
        if a is None:
            return pos
        vb, keys = self._vb, self._vb.keys()
        dx, dy = pos.x() - a.x(), pos.y() - a.y()
        n = math.hypot(dx, dy)
        ux, uy = (dx / n, dy / n) if n > 1e-9 else (1.0, 0.0)
        if "len" in keys:
            length, ang = vb.value("len"), vb.value("ang")
            if ang is not None:
                ux = math.cos(math.radians(ang))
                uy = math.sin(math.radians(ang))
                if length is None:       # the mouse's length along the angle
                    length = max(0.0, dx * ux + dy * uy)
            elif length is None:
                length = n
            return QPointF(a.x() + length * ux, a.y() + length * uy)
        if "w" in keys:
            w, h = vb.value("w"), vb.value("h")
            sx = -1.0 if dx < 0 else 1.0       # towards the mouse
            sy = -1.0 if dy < 0 else 1.0
            return QPointF(a.x() + sx * (abs(dx) if w is None else w),
                           a.y() + sy * (abs(dy) if h is None else h))
        if "dia" in keys:
            dia, rad = vb.value("dia"), vb.value("rad")
            size = dia if dia is not None else 2.0 * rad
            d = size / 2.0 if self.tool == CIRCLE else size  # 2-point: ends
            return QPointF(a.x() + d * ux, a.y() + d * uy)
        if "rad" in keys:                       # a centre arc's start
            r = vb.value("rad")
            return QPointF(a.x() + r * ux, a.y() + r * uy)
        if "sweep" in keys and len(self._multi_pts) >= 2:
            s = self._multi_pts[1]
            r = math.hypot(s.x() - a.x(), s.y() - a.y())
            a0 = math.atan2(s.y() - a.y(), s.x() - a.x())
            a1 = a0 + math.radians(vb.value("sweep"))
            return QPointF(a.x() + r * math.cos(a1), a.y() + r * math.sin(a1))
        return pos

    def _vb_update_live(self, cursor: Optional[QPointF]) -> None:
        """What the boxes show where nothing is typed: the sizes the next
        click would give with the cursor at ``cursor``."""
        if not self._vb_active() or cursor is None:
            return
        a = self._vb_anchor()
        if a is None:
            return
        vb, keys = self._vb, self._vb.keys()
        t = self._vb_constrain(cursor)
        dx, dy = t.x() - a.x(), t.y() - a.y()
        n = math.hypot(dx, dy)
        if "len" in keys:
            vb.set_live("len", n)
            if n > 1e-9:
                vb.set_live("ang", math.degrees(math.atan2(dy, dx)))
        elif "w" in keys:
            vb.set_live("w", abs(dx))
            vb.set_live("h", abs(dy))
        elif "dia" in keys:
            dia = 2.0 * n if self.tool == CIRCLE else n
            vb.set_live("dia", dia)
            vb.set_live("rad", dia / 2.0)
        elif "rad" in keys:
            vb.set_live("rad", n)
        elif "sweep" in keys and len(self._multi_pts) >= 2:
            s = self._multi_pts[1]
            a0 = math.atan2(s.y() - a.y(), s.x() - a.x())
            a1 = math.atan2(dy, dx)
            sweep = math.degrees((a1 - a0) % (2 * math.pi))
            vb.set_live("sweep", sweep if sweep > 1e-9 else 360.0)

    def _vb_takes(self, event) -> bool:
        """Whether a key is one the value boxes take while they show."""
        return (event.key() in (Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_Tab,
                                Qt.Key_Backtab, Qt.Key_Return, Qt.Key_Enter,
                                Qt.Key_Escape)
                or bool(_typed_char(event)))

    def _vb_key(self, event) -> bool:
        """A key pressed while the value boxes show: typing, Tab / Shift+
        Tab, Backspace, Delete, Enter, and Esc when something is typed.
        True if it was theirs."""
        vb, key = self._vb, event.key()
        if key in (Qt.Key_Tab, Qt.Key_Backtab):
            if not vb.keep_active():
                self._vb_unreadable()
                return True
            back = (key == Qt.Key_Backtab
                    or bool(event.modifiers() & Qt.ShiftModifier))
            vb.move_active(-1 if back else 1)
            self._vb_refresh()
            return True
        if key == Qt.Key_Backspace:
            vb.backspace()
            self._vb_refresh()
            return True
        if key == Qt.Key_Delete:
            vb.clear_active()
            self._vb_refresh()
            return True
        if key == Qt.Key_Escape:
            if vb.unkeep_all():          # first Esc: back to the mouse
                self._vb_refresh()
                return True
            return False
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if not vb.keep_active():
                self._vb_unreadable()
                return True
            self._vb_enter()
            return True
        ch = _typed_char(event)
        if ch:
            vb.type_text(ch)
            self._vb_refresh()
            return True
        return False

    def _vb_enter(self) -> None:
        """Enter with the value boxes showing: place the point they give
        (what is typed, the mouse for the rest). With nothing typed a
        line, polygon or seam is finished instead, and anything else placed
        where the mouse is."""
        if not self._vb.any_value() and self._poly_pts:
            self._finalize_poly()
            self._vb_sync()
            return
        if self.tool == OFFSET:
            self._commit_offset()
            self._vb_sync()
            return
        cur = self._vb_cursor if self._vb_cursor is not None \
            else self._vb_anchor()
        if cur is None:
            return
        self._place_point(self._vb_constrain(cur))
        self._vb_sync()
        if self._vb_cursor is not None:
            self._update_draw_preview(self._vb_cursor)

    def _vb_refresh(self) -> None:
        """After a key: the preview, the status bar and the boxes follow
        what is typed, with the mouse where it was."""
        if self.tool == OFFSET:
            if self._offset_item is not None \
                    and self._offset_cursor is not None:
                self._update_offset_preview(self._offset_cursor)
            self._vb_place()
            return
        cur = self._vb_cursor if self._vb_cursor is not None \
            else self._vb_anchor()
        if cur is not None:
            self._update_draw_preview(cur)

    def _vb_unreadable(self) -> None:
        f = self._vb.fields[self._vb.active]
        self.statusMessage.emit(
            f"Can't use “{(f.text or '').strip()}” for the {f.label.lower()}"
            " — type a number, a sum (12*2), a unit (1/2in) or a parameter"
            + ("" if f.kind == "angle" else ", above zero"))

    # -- preview helpers ------------------------------------------------
    def _preview_path(self, a: QPointF, b: QPointF,
                      radius: Optional[float] = None) -> QPainterPath:
        """The rubber-band outline of a two-point tool; ``radius`` is a
        rounded rectangle's corner radius when Perfect fit has chosen one."""
        path = QPainterPath()
        x0, y0 = min(a.x(), b.x()), min(a.y(), b.y())
        w, h = abs(b.x() - a.x()), abs(b.y() - a.y())
        if self.tool in (ELLIPSE, CIRCLE):
            if self.tool == CIRCLE:
                s = math.hypot(w, h)
                path.addEllipse(a.x() - s, a.y() - s, 2 * s, 2 * s)
            else:
                path.addEllipse(x0, y0, w, h)
        elif self.tool == ROUNDED:
            r = min(w, h) * _ROUNDED_RATIO if radius is None else radius
            path.addRoundedRect(x0, y0, w, h, r, r)
        elif self.tool == SLOT:
            r = min(w, h) / 2.0
            path.addRoundedRect(x0, y0, w, h, r, r)
        elif self.tool in (LINE, CONSTRUCTION):
            path.moveTo(a)
            path.lineTo(b)
        else:
            path.addRect(x0, y0, w, h)
        return path

    def _update_poly_preview(self, cur: QPointF) -> None:
        if self._preview is None:
            self._preview = QGraphicsPathItem()
            pen = QPen(self.preview_color(), 2, Qt.DashLine)
            pen.setCosmetic(True)
            self._preview.setPen(pen)
            self.scene_obj.addItem(self._preview)
        path = QPainterPath()
        pts = self._poly_pts + [cur]
        path.moveTo(pts[0])
        for p in pts[1:]:
            path.lineTo(p)
        self._preview.setPath(path)

    def _clear_preview(self) -> None:
        if self._preview is not None:
            self.scene_obj.removeItem(self._preview)
            self._preview = None

    # -- finalize creation ---------------------------------------------
    def _finalize_drag(self, a: QPointF, b: QPointF) -> bool:
        """Create the shape for a two-point tool. False when the input was
        refused (then the status line says why and must be left alone)."""
        w, h = abs(b.x() - a.x()), abs(b.y() - a.y())
        if w < 1 and h < 1:
            self.statusMessage.emit(
                "Too small to be a shape — the two points are on top of "
                "each other")
            return False
        if self.tool in (RECT, ROUNDED, ELLIPSE, SLOT) and (w < 0.5 or h < 0.5):
            # a flat box -- a shape with no height (and stitch holes!) --
            # comes from a mis-click along a line, not from wanting it
            self.statusMessage.emit(
                "Too thin to be a shape — drag out both a width and a height")
            return False
        # Perfect fit: the far corner moves to the perfect size the preview
        # showed (checked above on the real drag, so a mis-click is still one)
        b, fit = self._perfect_draw(a, b)
        if fit is not None:
            w, h = abs(b.x() - a.x()), abs(b.y() - a.y())
        cx, cy = (a.x() + b.x()) / 2, (a.y() + b.y()) / 2
        if self.tool == RECT:
            if fit is not None:
                w, h = 2.0 * fit.hx, 2.0 * fit.hy      # exact, not via b
            sh = Rectangle(width=w, height=h,
                           transform=Transform(x=cx, y=cy),
                           stitch=self._default_stitch(), layer=self._current_layer)
        elif self.tool == ROUNDED:
            r = min(w, h) * _ROUNDED_RATIO
            if fit is not None:
                w, h, r = 2.0 * fit.hx, 2.0 * fit.hy, fit.corner_radius
            sh = Rectangle(width=w, height=h, corner_radius=r,
                           transform=Transform(x=cx, y=cy),
                           stitch=self._default_stitch(), layer=self._current_layer)
        elif self.tool == CIRCLE:
            s = math.hypot(w, h)       # the circle passes through the click
            if fit is not None:
                s = fit.hx
            sh = Circle(rx=s, ry=s, transform=Transform(x=a.x(), y=a.y()),
                        stitch=self._default_stitch(), layer=self._current_layer)
        elif self.tool == ELLIPSE:
            rx, ry = (fit.hx, fit.hy) if fit is not None else (w / 2, h / 2)
            sh = Ellipse(rx=rx, ry=ry, transform=Transform(x=cx, y=cy),
                         stitch=self._default_stitch(), layer=self._current_layer)
        elif self.tool == SLOT:
            sh = Rectangle(width=w, height=h, corner_radius=min(w, h) / 2.0,
                           transform=Transform(x=cx, y=cy),
                           layer=self._current_layer)  # slot: cut only, no stitch
        elif self.tool == LINE:
            sh = PathShape(points=[Vec2(a.x() - cx, a.y() - cy),
                                   Vec2(b.x() - cx, b.y() - cy)],
                           close_path=False, transform=Transform(x=cx, y=cy),
                           layer=self._current_layer)
        elif self.tool == CONSTRUCTION:
            # a guide that ends exactly where you snapped -- no overshoot.
            sh = PathShape(points=[Vec2(a.x() - cx, a.y() - cy),
                                   Vec2(b.x() - cx, b.y() - cy)],
                           close_path=False, transform=Transform(x=cx, y=cy),
                           layer=self._current_layer)
            sh.construction = True
        else:
            return False
        self.add_shape(sh)
        self.toolFinished.emit()
        return True

    def _place_hole(self, pos: QPointF) -> None:
        d = self.hole_tool_diameter
        sh = Circle(rx=d / 2, ry=d / 2, transform=Transform(x=pos.x(), y=pos.y()),
                    layer=self._current_layer)  # hardware hole: cut only
        self.add_shape(sh)
        self.toolFinished.emit()

    def _finalize_poly(self, closed: bool = False) -> None:
        """Make the shape of a chain of points: a polygon, score line or
        seam, or a line -- one joined path, or a closed piece (stitched, as
        a polygon) when ``closed``: its start point was clicked again."""
        pts = list(self._poly_pts)
        # a double-click on the last vertex repeats it; identical neighbours
        # add nothing to the shape (and gave a zero-length seam)
        dedup: list = []
        for p in pts:
            if not dedup or math.hypot(p.x() - dedup[-1].x(),
                                       p.y() - dedup[-1].y()) > 1e-6:
                dedup.append(p)
        pts = dedup
        if not pts:
            self._poly_pts = []
            self._clear_preview()
            return
        closed = closed or self.tool == POLYGON
        degenerate = len(pts) < (3 if closed else 2)
        if closed and not degenerate:
            area = 0.0
            for i in range(len(pts)):
                a, b = pts[i], pts[(i + 1) % len(pts)]
                area += a.x() * b.y() - b.x() * a.y()
            degenerate = abs(area) < 1.0             # all in a line
        if degenerate:
            # too little to make the shape: keep what was clicked and say so
            # (a 2-point "polygon" was a zero-area outline with doubled holes,
            # a repeated click a zero-length seam)
            self._poly_pts = pts
            self._update_poly_preview(pts[-1])
            self.statusMessage.emit(
                "A polygon needs three corners that aren't in a line — keep "
                "clicking, or Esc to cancel" if self.tool == POLYGON else
                "A closed outline needs three corners that aren't in a line "
                "— keep clicking, or Esc to cancel" if closed else
                "Two different points are needed — keep clicking, or Esc to "
                "cancel")
            return
        self._poly_pts = []
        self._clear_preview()
        if closed:              # a polygon, or a line closed on its start
            cx = sum(p.x() for p in pts) / len(pts)
            cy = sum(p.y() for p in pts) / len(pts)
            local = [Vec2(p.x() - cx, p.y() - cy) for p in pts]
            sh = Polygon(points=local, close_path=True, sharp_corners=True,
                         transform=Transform(x=cx, y=cy),
                         stitch=self._default_stitch(), layer=self._current_layer)
            self.add_shape(sh)
        elif self.tool == LINE:
            # one joined path, a cut line (two points: what the Line tool
            # always made, with Length and Angle in Properties)
            cx = sum(p.x() for p in pts) / len(pts)
            cy = sum(p.y() for p in pts) / len(pts)
            sh = PathShape(points=[Vec2(p.x() - cx, p.y() - cy) for p in pts],
                           close_path=False, transform=Transform(x=cx, y=cy),
                           layer=self._current_layer)
            self.add_shape(sh)
        elif self.tool == SCORE:
            score_layer = "Score" if self.doc.layer("Score") else self._current_layer
            sh = PathShape(points=[Vec2(p.x(), p.y()) for p in pts],
                           close_path=False, transform=Transform(),
                           layer=score_layer)  # fold / skive / decoration line
            self.add_shape(sh)
        else:  # STITCHLINE
            from leathercad.stitchline import turning_points
            seam_pts = [Vec2(p.x(), p.y()) for p in pts]
            # the iron and holes new shapes stitch with (it used to be a fixed
            # 3.85 mm, whatever spacing the pattern was being punched at); a
            # seam is the stitch line itself, never inset
            st = self._default_stitch()
            st.enabled, st.inset, st.fit = True, 0.0, "endpoints"
            sl = StitchLine(points=seam_pts,
                            corner_points=turning_points(seam_pts),
                            closed=False, settings=st)
            self.add_stitch_line(sl)
        self.toolFinished.emit()

    def _cancel_poly(self) -> None:
        self._poly_pts = []
        self._clear_preview()

    # -- pen / bezier tool ---------------------------------------------
    def _near(self, a: QPointF, b: QPointF) -> bool:
        tol = 6.0 / max(self._zoom, 1e-6)      # ~6 px in mm
        return ((a.x() - b.x()) ** 2 + (a.y() - b.y()) ** 2) ** 0.5 < tol

    def _bez_seg(self, path: QPainterPath, a: QPointF, ha, b: QPointF, hb) -> None:
        """Append the a->b segment: a cubic bezier when either endpoint has a
        tangent handle, else a straight line. ``ha``/``hb`` are out-handle
        offsets; b's *incoming* control point is the mirror of its out handle."""
        if ha is None and hb is None:
            path.lineTo(b)
            return
        c1x = a.x() + (ha.x() if ha is not None else 0.0)
        c1y = a.y() + (ha.y() if ha is not None else 0.0)
        c2x = b.x() - (hb.x() if hb is not None else 0.0)
        c2y = b.y() - (hb.y() if hb is not None else 0.0)
        path.cubicTo(c1x, c1y, c2x, c2y, b.x(), b.y())

    def _update_pen_preview(self, cursor: Optional[QPointF], dragging: bool) -> None:
        pts, handles = self._pen_pts, self._pen_handles
        if not pts:
            return
        curve = QPainterPath()
        curve.moveTo(pts[0])
        for i in range(1, len(pts)):
            self._bez_seg(curve, pts[i - 1], handles[i - 1], pts[i], handles[i])
        # tentative segment to the cursor while hovering (not dragging a handle)
        if not dragging and cursor is not None and pts:
            a, ha = pts[-1], handles[-1]
            self._bez_seg(curve, a, ha, cursor, None)
        if self._preview is None:
            self._preview = QGraphicsPathItem()
            pen = QPen(self.preview_color(), 2, Qt.DashLine)
            pen.setCosmetic(True)
            self._preview.setPen(pen)
            self.scene_obj.addItem(self._preview)
        self._preview.setPath(curve)

        # HUD: tangent handle line + control dots for the anchor being dragged
        hud = QPainterPath()
        if dragging and handles and handles[-1] is not None:
            a, ho = pts[-1], handles[-1]
            p_in = QPointF(a.x() - ho.x(), a.y() - ho.y())
            p_out = QPointF(a.x() + ho.x(), a.y() + ho.y())
            hud.moveTo(p_in)
            hud.lineTo(p_out)
            r = 1.2 / self._zoom
            for p in (p_in, p_out):
                hud.addEllipse(p, r, r)
        if self._pen_hud is None:
            self._pen_hud = QGraphicsPathItem()
            hpen = QPen(QColor(30, 140, 255), 0)
            hpen.setCosmetic(True)
            self._pen_hud.setPen(hpen)
            self.scene_obj.addItem(self._pen_hud)
        self._pen_hud.setPath(hud)

    def _clear_pen_hud(self) -> None:
        if self._pen_hud is not None:
            self.scene_obj.removeItem(self._pen_hud)
            self._pen_hud = None

    def _finish_pen(self, closed: bool) -> None:
        pts = list(self._pen_pts)
        handles = list(self._pen_handles)
        self._pen_pts = []
        self._pen_handles = []
        self._pen_drag = False
        self._clear_pen_hud()
        self._clear_preview()
        self._hide_snap_marker()
        self.statusMessage.emit("")
        # drop a trailing near-duplicate anchor (e.g. from a finishing dbl-click)
        while len(pts) >= 2 and self._near(pts[-1], pts[-2]):
            pts.pop()
            handles.pop()
        if len(pts) < 2:
            self.toolFinished.emit()
            return
        cx = sum(p.x() for p in pts) / len(pts)
        cy = sum(p.y() for p in pts) / len(pts)
        anchors = [Vec2(p.x() - cx, p.y() - cy) for p in pts]
        outs = [Vec2(h.x(), h.y()) if h is not None else None for h in handles]
        ep = EditablePath.from_bezier(anchors, outs, closed=closed)
        ep.transform = Transform(x=cx, y=cy)
        ep.layer = self._current_layer
        ep.stitch = self._default_stitch()
        self.add_shape(ep)
        self.toolFinished.emit()

    def _cancel_pen(self) -> None:
        self._pen_pts = []
        self._pen_handles = []
        self._pen_drag = False
        self._clear_pen_hud()
        self._clear_preview()

    # -- arc / circle (multi-click) tools -------------------------------
    @staticmethod
    def _arc_path(start: QPointF, through: QPointF, end: QPointF):
        """The arc through three points, as a ``Path`` in world space."""
        ep = EditablePath(nodes=[Vec2(start.x(), start.y()), Vec2(end.x(), end.y())],
                          edges=[Edge("arc", Vec2(through.x(), through.y()))],
                          closed=False)                 # identity transform -> world
        return ep.local_path()

    def _arc_preview(self, path: QPainterPath, start: QPointF,
                     through: QPointF, end: QPointF) -> bool:
        """Add the arc through three points to ``path`` as a true curve,
        round at any zoom. False (and nothing added) when they are in a
        line, with no arc through them."""
        from .items import smooth_path
        arc = smooth_path(self._arc_path(start, through, end))
        if arc is None:
            return False
        path.addPath(arc)
        return True

    def _centre_arc_through(self, centre: QPointF, start: QPointF, end: QPointF):
        """For a centre arc: the start/end points snapped to the radius circle and
        a through-point at the mid of the CCW sweep. Returns (s, thru, e) as
        QPointF, or None if degenerate."""
        r = math.hypot(start.x() - centre.x(), start.y() - centre.y())
        if r < 1e-6:
            return None
        a0 = math.atan2(start.y() - centre.y(), start.x() - centre.x())
        a1 = math.atan2(end.y() - centre.y(), end.x() - centre.x())
        sweep = (a1 - a0) % (2 * math.pi)               # CCW from start to end
        if sweep < 1e-6:
            sweep = 2 * math.pi
        am = a0 + sweep / 2.0
        s = QPointF(centre.x() + r * math.cos(a0), centre.y() + r * math.sin(a0))
        e = QPointF(centre.x() + r * math.cos(a1), centre.y() + r * math.sin(a1))
        thru = QPointF(centre.x() + r * math.cos(am), centre.y() + r * math.sin(am))
        return s, thru, e

    def _update_multi_preview(self, cursor: QPointF) -> None:
        pts = self._multi_pts
        path = QPainterPath()
        tool = self.tool
        if tool == CIRCLE2 and len(pts) == 1:
            a, b = pts[0], cursor
            cx, cy = (a.x() + b.x()) / 2, (a.y() + b.y()) / 2
            r = math.hypot(b.x() - a.x(), b.y() - a.y()) / 2.0
            path.addEllipse(QPointF(cx, cy), r, r)
        elif tool == CIRCLE3:
            if len(pts) == 1:
                path.moveTo(pts[0]); path.lineTo(cursor)
            elif len(pts) == 2:
                cr = arc_through(Vec2(pts[0].x(), pts[0].y()),
                                 Vec2(pts[1].x(), pts[1].y()),
                                 Vec2(cursor.x(), cursor.y()))
                if cr:
                    c, r = cr[0], cr[1]
                    path.addEllipse(QPointF(c.x, c.y), r, r)
                else:
                    path.moveTo(pts[0]); path.lineTo(pts[1]); path.lineTo(cursor)
        elif tool == ARC3:
            if len(pts) == 1:
                path.moveTo(pts[0]); path.lineTo(cursor)
            elif len(pts) == 2:              # start and a point on it placed:
                # the arc from the start, through that point, ending at the
                # cursor -- the arc the next click makes. (This used to treat
                # the second click as the END, so the preview bent the wrong
                # way and a point snapped onto looked like it became the end.)
                if not self._arc_preview(path, pts[0], pts[1], cursor):
                    path.moveTo(pts[0]); path.lineTo(pts[1]); path.lineTo(cursor)
        elif tool == ARCCENTER:
            if len(pts) == 1:                            # centre placed -> radius
                r = math.hypot(cursor.x() - pts[0].x(), cursor.y() - pts[0].y())
                path.addEllipse(pts[0], r, r)
                path.moveTo(pts[0]); path.lineTo(cursor)
            elif len(pts) == 2:                          # centre, start -> sweep
                tri = self._centre_arc_through(pts[0], pts[1], cursor)
                if tri:
                    s, thru, e = tri
                    self._arc_preview(path, s, thru, e)
        if self._preview is None:
            self._preview = QGraphicsPathItem()
            pen = QPen(self.preview_color(), 2, Qt.DashLine)
            pen.setCosmetic(True)
            self._preview.setPen(pen)
            self.scene_obj.addItem(self._preview)
        self._preview.setPath(path)

    def _finalize_multi(self) -> None:
        pts = list(self._multi_pts)
        tool = self.tool
        self._multi_pts = []
        self._clear_preview()
        self._hide_snap_marker()
        self.statusMessage.emit("")
        sh = None
        if tool == CIRCLE2 and len(pts) == 2:
            a, b = pts
            cx, cy = (a.x() + b.x()) / 2, (a.y() + b.y()) / 2
            r = math.hypot(b.x() - a.x(), b.y() - a.y()) / 2.0
            if r > 1e-3:
                sh = Circle(rx=r, ry=r, transform=Transform(x=cx, y=cy),
                            stitch=self._default_stitch(), layer=self._current_layer)
        elif tool == CIRCLE3 and len(pts) == 3:
            cr = arc_through(Vec2(pts[0].x(), pts[0].y()),
                             Vec2(pts[1].x(), pts[1].y()),
                             Vec2(pts[2].x(), pts[2].y()))
            if cr:
                c, r = cr[0], cr[1]
                sh = Circle(rx=r, ry=r, transform=Transform(x=c.x, y=c.y),
                            stitch=self._default_stitch(), layer=self._current_layer)
        elif tool == ARC3 and len(pts) == 3:
            # points placed as start, a point on the arc, end
            sh = self._make_arc_shape(pts[0], pts[2], pts[1])
        elif tool == ARCCENTER and len(pts) == 3:
            tri = self._centre_arc_through(pts[0], pts[1], pts[2])
            if tri:
                s, thru, e = tri
                sh = self._make_arc_shape(s, e, thru)
        if sh is not None:
            self.add_shape(sh)
        self.toolFinished.emit()

    def _make_arc_shape(self, start: QPointF, end: QPointF, through: QPointF):
        """A standalone arc as an EditablePath (kept editable, not flattened).
        Returns None if the three points are collinear."""
        if arc_through(Vec2(start.x(), start.y()), Vec2(through.x(), through.y()),
                       Vec2(end.x(), end.y())) is None:
            return None
        allp = [start, end, through]
        cx = sum(p.x() for p in allp) / 3.0
        cy = sum(p.y() for p in allp) / 3.0
        nodes = [Vec2(start.x() - cx, start.y() - cy),
                 Vec2(end.x() - cx, end.y() - cy)]
        edges = [Edge("arc", Vec2(through.x() - cx, through.y() - cy))]
        return EditablePath(nodes=nodes, edges=edges, closed=False,
                            transform=Transform(x=cx, y=cy),
                            stitch=self._default_stitch(), layer=self._current_layer)

    def _cancel_multi(self) -> None:
        self._multi_pts = []
        self._clear_preview()

    # -- vertex editing -------------------------------------------------
    def enter_vertex_edit(self, owner) -> None:
        self.clear_vertex_handles()
        self.clear_resize_handles()
        self._edit_owner = owner
        # Lock the shape while editing so clicks hit the node handles, not the
        # shape (which would drag the whole outline and leave nodes behind).
        owner.setFlag(QGraphicsItem.ItemIsMovable, False)
        for node in owner.editable_nodes():
            h = VertexHandle(node, owner, self)
            self.scene_obj.addItem(h)
            self._handles.append(h)

    def clear_vertex_handles(self) -> None:
        if self._edit_owner is not None and _alive(self._edit_owner):
            self._edit_owner.setFlag(QGraphicsItem.ItemIsMovable, True)
        for h in self._handles:
            self.scene_obj.removeItem(h)
        self._handles = []
        self._edit_owner = None

    # -- box resize handles --------------------------------------------
    def show_resize_handles(self, owner, group=None) -> None:
        """Put 8 box-resize grips (4 corners + 4 edge midpoints) on ``owner``.

        ``group`` is the list of sibling items (e.g. a template's engraved
        labels) that should scale and reposition together with ``owner`` -- the
        grips wrap the primary outline and the whole group resizes as one."""
        self.clear_resize_handles()
        if owner is None or owner.resize_extents() is None:
            return
        self._resize_group = list(group or [])
        grips = [(-1, -1), (0, -1), (1, -1), (1, 0),
                 (1, 1), (0, 1), (-1, 1), (-1, 0)]
        for g in grips:
            h = ResizeHandle(g, owner, self)
            self.scene_obj.addItem(h)
            self._resize_handles.append(h)
        if not self._resize_group:
            rot = RotateHandle(owner, self)      # spin grip above the box
            self.scene_obj.addItem(rot)
            self._resize_handles.append(rot)

    def clear_resize_handles(self) -> None:
        for h in self._resize_handles:
            self.scene_obj.removeItem(h)
        self._resize_handles = []
        self._clear_move_handle()
        self._active_resize = None
        self._resize_group = []
        self._resize_group_base = None

    # -- perfect fit (see leathercad.perfectfit) --------------------------
    def perfect_fit_applies(self, owner) -> bool:
        """Whether a grip on ``owner`` snaps to perfect sizes right now."""
        if not self.perfect_fit or isinstance(owner, TextItem):
            return False
        from leathercad.perfectfit import can_fit
        model = getattr(owner, "model", None)
        return model is not None and can_fit(model)

    def perfect_fit_snap(self, owner, hx: float, hy: float, grip,
                         lock: bool = False, slot=None):
        """With Perfect fit on: the perfect size nearest what a grip asks of
        ``owner`` (half-extents), told on the status line -- or None, to
        resize freely (the status line says why, when it's worth saying).
        ``lock``: the aspect is locked, so the size asked for is the piece
        scaled whole, whichever grip asked. ``slot``: whether it was a slot
        when the drag began (None: whether it is one now)."""
        if not self.perfect_fit or isinstance(owner, TextItem):
            return None
        model = getattr(owner, "model", None)
        if model is None:
            return None
        from leathercad.perfectfit import fit_shape
        gx, gy = grip
        # an oval pulled by one side finds the length of that side alone;
        # locked, it's scaled whole, so it keeps its proportions exactly
        axis = "both" if (lock or (gx and gy)) else ("x" if gx else "y")
        fit = fit_shape(model, hx, hy, axis, slot=slot)
        if fit is None:
            why = self._perfect_fit_refusal(model)
            if why:
                self.statusMessage.emit(why)
            return None
        kind = ("rect" if isinstance(model, Rectangle) else
                "circle" if isinstance(model, Circle) else "oval")
        self.statusMessage.emit(self._perfect_fit_text(kind, fit, model.stitch))
        return fit

    @staticmethod
    def _perfect_fit_refusal(model) -> str:
        st = getattr(model, "stitch", None)
        stitched = st is not None and st.enabled
        if isinstance(model, (Rectangle, Ellipse)):
            if not stitched:
                return ("Perfect fit: this piece isn't stitched, so it resizes "
                        "freely")
            if getattr(model, "baked_holes", None):
                return ("Perfect fit: this piece's holes are attached, so it "
                        "resizes freely")
            return ("Perfect fit: this piece's stitching can't be made exact "
                    "(an edge is left unsewn), so it resizes freely")
        if stitched:
            return ("Perfect fit snaps stitched rectangles, circles and ovals "
                    "— this outline resizes freely")
        return ""

    @staticmethod
    def _perfect_fit_text(kind: str, fit, st) -> str:
        """The status line for a perfect size: what it is, and the pitch and
        inset it is perfect for."""
        def ln(mm, unit=True):
            t = U.fmt_num(mm, None if U.is_inches() else 4)
            if "." in t:
                t = t.rstrip("0").rstrip(".")
            return f"{t} {U.current()}" if unit else t

        if kind == "rect":
            size = f"{ln(2 * fit.hx, False)} × {ln(2 * fit.hy)}"
            if (fit.corner_gaps and fit.corner_radius is not None
                    and min(fit.hx, fit.hy) <= fit.corner_radius + 1e-6):
                # a slot: two round ends, each two corners
                size += (f" slot, round ends ({2 * fit.corner_gaps} gaps "
                         "round each)")
            elif fit.corner_gaps:
                each = "gap" if fit.corner_gaps == 1 else "gaps"
                size += (f", corners R {ln(fit.corner_radius)} "
                         f"({fit.corner_gaps} {each} each)")
            else:
                size += ", square stitch corners"
        elif kind == "circle":
            size = f"ø {ln(2 * fit.hx)}"
        else:
            size = f"{ln(2 * fit.hx, False)} × {ln(2 * fit.hy)} oval"
        inset = float(st.inset or 0.0)
        edge = (f"at a {ln(-inset)} outset" if inset < 0
                else f"at a {ln(inset)} inset")
        return (f"Perfect fit: {size} · {fit.holes} holes, every gap "
                f"{ln(st.pitch_mm)} {edge}")

    def perfect_fit_selected(self) -> None:
        """Edit > Snap to perfect fit: each selected stitched rectangle,
        circle and oval takes the perfect size nearest its own, about its
        centre -- what a nudge of a Perfect fit grip does, for a whole
        selection at once (and with the toggle off too)."""
        from leathercad.perfectfit import fit_shape
        shapes = [it for it in self.selected_items()
                  if isinstance(it, ShapeItem) and _alive(it)]
        if not shapes:
            self.statusMessage.emit("Select the pieces to snap to a perfect fit")
            return
        done = []
        for it in shapes:
            ext = it.resize_extents()
            fit = fit_shape(it.model, ext[0], ext[1]) if ext else None
            if fit is None:
                continue
            if fit.corner_radius is not None:
                it.model.corner_radius = fit.corner_radius
            it.set_resize_extents(fit.hx, fit.hy)
            it.sync_from_model()
            done.append((it, fit))
        if not done:
            self.statusMessage.emit(
                self._perfect_fit_refusal(shapes[0].model)
                or "Perfect fit snaps stitched rectangles, circles and ovals")
            return
        self.update_dimensions()
        self._reposition_resize_handles()
        self.geometryMovedSig.emit()
        self.documentChangedSig.emit()
        self._emit_commit()
        if len(done) == 1:
            it, fit = done[0]
            m = it.model
            kind = ("rect" if isinstance(m, Rectangle) else
                    "circle" if isinstance(m, Circle) else "oval")
            self.statusMessage.emit(self._perfect_fit_text(kind, fit, m.stitch))
        else:
            left = len(shapes) - len(done)
            self.statusMessage.emit(
                f"Snapped {len(done)} pieces to a perfect fit"
                + (f" — {left} other{'s' if left != 1 else ''} can't be "
                   "(only stitched rectangles, circles and ovals)"
                   if left else ""))

    def _perfect_draw(self, a: QPointF, b: QPointF):
        """With Perfect fit on and the rectangle, rounded-rectangle, circle
        or oval tool: ``(b, fit)`` with ``b`` moved so the shape drawn from
        ``a`` comes out a perfect size for the new-shape pitch and inset.
        ``(b, None)`` otherwise, or when no perfect size is near."""
        if not self.perfect_fit or self.tool not in (RECT, ROUNDED, CIRCLE,
                                                     ELLIPSE):
            return b, None
        if self._vb_any():            # a size typed is the size wanted
            return b, None
        from leathercad import perfectfit as pf
        st = self._default_stitch()
        if st is None or not st.enabled or not st.pitch_mm > 0:
            return b, None
        p, i = float(st.pitch_mm), float(st.inset or 0.0)   # < 0: outset
        dx, dy = b.x() - a.x(), b.y() - a.y()
        w, h = abs(dx), abs(dy)
        sx = 1.0 if dx >= 0 else -1.0
        sy = 1.0 if dy >= 0 else -1.0
        if self.tool in (RECT, ROUNDED):
            r0 = _ROUNDED_RATIO * min(w, h) if self.tool == ROUNDED else 0.0
            fit = pf.fit_rectangle(w, h, r0, p, i, st.corner_style)
            return QPointF(a.x() + sx * 2 * fit.hx, a.y() + sy * 2 * fit.hy), fit
        even = st.symmetry in ("vertical", "horizontal")
        if self.tool == CIRCLE:
            r = math.hypot(w, h)
            if r < 1e-6:
                return b, None
            fit = pf.fit_circle(r, p, i, st.start_offset, even)
            if fit is None:
                return b, None
            k = fit.hx / r
            return QPointF(a.x() + dx * k, a.y() + dy * k), fit
        fit = pf.fit_ellipse(w / 2.0, h / 2.0, p, i, "both", st.start_offset,
                             even)
        if fit is None:
            return b, None
        return QPointF(a.x() + sx * 2 * fit.hx, a.y() + sy * 2 * fit.hy), fit

    def resize_handle_moved(self, dragged) -> None:
        # the shape geometry changed: move the sibling grips to the new box and
        # keep the Properties fields in step (also refreshes any snap caches).
        if self._resize_group:
            self._apply_group_resize(dragged.owner)
        for h in self._resize_handles:
            if h is not dragged:
                h.reposition()
        if self._move_handle is not None and _alive(self._move_handle):
            self._move_handle.reposition()
        self.update_dimensions()        # attached dimensions follow the grip
        self.documentChangedSig.emit()

    # -- group-aware resize (outline + engraved labels move/scale together) --
    @staticmethod
    def _primary_box_world(primary):
        """The primary outline's box centre and half-extents, in world mm
        (group resize only runs when the outline is un-rotated)."""
        t = primary.model.transform
        cx, cy = primary.resize_center()
        hx, hy = primary.resize_extents()
        c = t.apply(Vec2(cx, cy))
        return (c.x, c.y), (hx, hy)

    @staticmethod
    def _local_center(contours):
        pts = [p for c in contours for p in c]
        if not pts:
            return 0.0, 0.0
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0

    def _member_baseline(self, it):
        """Snapshot the scalable state of one group member for absolute
        (baseline-relative) rescaling during the drag."""
        import copy
        from leathercad.shapes import (Rectangle, Ellipse, Polygon, PathShape,
                                        EditablePath)
        if isinstance(it, HoleItem):
            return {"pt": it.hole.point}
        if isinstance(it, StitchLineItem):
            it._bake_move()
            return {"pts": list(it.line.points),
                    "cps": list(it.line.corner_points)}
        m = it.model
        base = {"x": m.transform.x, "y": m.transform.y}
        if isinstance(it, TextItem):
            base["size"] = m.size
            base["contours"] = [[Vec2(p.x, p.y) for p in c] for c in m.contours]
            base["lc"] = self._local_center(m.contours)
        elif isinstance(m, Rectangle):
            from leathercad.shapes import is_slot
            base["width"] = m.width
            base["height"] = m.height
            base["corner_radius"] = m.corner_radius
            base["slot"] = is_slot(m)
        elif isinstance(m, Ellipse):        # Circle is an Ellipse subclass
            base["rx"] = m.rx
            base["ry"] = m.ry
        elif isinstance(m, (Polygon, PathShape, EditablePath)):
            # node shapes scale through WORLD space, so a rotated member
            # stretches along the group's axes, not its own
            base["t"] = copy.deepcopy(m.transform)
            base["geom"] = copy.deepcopy(
                (m.nodes, m.edges) if isinstance(m, EditablePath) else m.points)
            base["corner_radius"] = getattr(m, "corner_radius", 0.0)
        if getattr(m, "baked_holes", None):
            base["baked"] = copy.deepcopy(m.baked_holes)   # they stretch too
        return base

    def _begin_group_resize(self, primary) -> None:
        if not self._resize_group:
            self._resize_group_base = None
            return
        pc, ph = self._primary_box_world(primary)
        # every member of the group -- seams and loose holes too, not only
        # the selected outlines -- so nothing is left behind by a stretch
        gid = primary.model.group_id
        group = [it for it in self._live if it is not primary and _alive(it)
                 and gid is not None
                 and getattr(self._item_model(it), "group_id", None) == gid]
        members = [(it, self._member_baseline(it)) for it in group]
        self._resize_group_base = (pc, ph, members)

    def _end_group_resize(self) -> None:
        # crisp re-bake of any scaled labels now that the drag has landed
        base = self._resize_group_base
        for it in ([i for i, _b in base[2]] if base else self._resize_group):
            if _alive(it):
                it.sync_from_model()
        self._resize_group_base = None

    def _apply_group_resize(self, primary) -> None:
        import copy
        import math
        from leathercad.shapes import Rectangle, Ellipse, EditablePath
        if self._resize_group_base is None:
            self._begin_group_resize(primary)
            return
        (pc0x, pc0y), (phx0, phy0), members = self._resize_group_base
        (pc1x, pc1y), (phx1, phy1) = self._primary_box_world(primary)
        sx = phx1 / phx0 if phx0 > 1e-9 else 1.0
        sy = phy1 / phy0 if phy0 > 1e-9 else 1.0
        s_uni = math.sqrt(max(sx * sy, 1e-9))
        # the stretch happens along the PRIMARY's axes (a rotated group
        # stretches along its own length, not the page's)
        th = math.radians(getattr(primary.model.transform, "rotation", 0.0))
        ct, st_ = math.cos(th), math.sin(th)

        def scaled(p):
            dx, dy = p.x - pc0x, p.y - pc0y
            lx, ly = dx * ct + dy * st_, -dx * st_ + dy * ct   # into the frame
            lx, ly = lx * sx, ly * sy
            return Vec2(pc1x + lx * ct - ly * st_, pc1y + lx * st_ + ly * ct)

        def axes_for(m):
            # a member turned 90 deg to the primary stretches the other way
            rot = getattr(m.transform, "rotation", 0.0)
            diff = (rot - math.degrees(th) + 90.0) % 180.0 - 90.0
            return (sy, sx) if abs(diff) > 45.0 else (sx, sy)

        for it, base in members:
            if not _alive(it):
                continue
            if isinstance(it, HoleItem):
                it.hole.point = scaled(base["pt"])
                it.sync_from_model()
                continue
            if isinstance(it, StitchLineItem):
                it.line.points = [scaled(q) for q in base["pts"]]
                it.line.corner_points = [scaled(q) for q in base["cps"]]
                it.sync_from_model()
                continue
            m = it.model
            if isinstance(it, TextItem):
                # map the label's CENTRE through the box scale, keep the glyphs
                # uniform, and cheaply scale the cached contours (no per-frame
                # re-bake -> no strobe; the crisp re-bake happens on release).
                lc0x, lc0y = base["lc"]
                c0x, c0y = base["x"] + lc0x, base["y"] + lc0y
                nc = scaled(Vec2(c0x, c0y))
                ncx, ncy = nc.x, nc.y
                m.size = max(0.5, base["size"] * s_uni)
                m.contours = [[Vec2(p.x * s_uni, p.y * s_uni) for p in c]
                              for c in base["contours"]]
                it._needs_rebake = True
                m.transform.x = ncx - lc0x * s_uni
                m.transform.y = ncy - lc0y * s_uni
            else:
                from leathercad.shapes import map_baked_holes
                o = scaled(Vec2(base["x"], base["y"]))
                m.transform.x, m.transform.y = o.x, o.y
                mx, my = axes_for(m)
                if "baked" in base:
                    m.baked_holes = copy.deepcopy(base["baked"])
                if isinstance(m, Rectangle):
                    m.width = base["width"] * mx
                    m.height = base["height"] * my
                    m.corner_radius = (min(m.width, m.height) / 2.0
                                       if base["slot"]      # round ends kept
                                       else base["corner_radius"] * min(sx, sy))
                    map_baked_holes(m, lambda p: Vec2(p.x * mx, p.y * my),
                                    lambda v: Vec2(v.x * mx, v.y * my))
                elif isinstance(m, Ellipse):
                    if isinstance(m, Circle):
                        k = math.sqrt(max(mx * my, 1e-9))
                        m.rx = m.ry = base["rx"] * k
                        map_baked_holes(m, lambda p: Vec2(p.x * k, p.y * k),
                                        lambda v: v)
                    else:
                        m.rx = base["rx"] * mx
                        m.ry = base["ry"] * my
                        map_baked_holes(m, lambda p: Vec2(p.x * mx, p.y * my),
                                        lambda v: Vec2(v.x * mx, v.y * my))
                elif "geom" in base:
                    bt, t = base["t"], m.transform

                    def remap(p):
                        return t.inverse_apply(scaled(bt.apply(p)))

                    def remap_dir(v):
                        w = bt.apply_dir(v)
                        return t.inverse_apply_dir(
                            scaled(Vec2(pc0x + w.x, pc0y + w.y))
                            - Vec2(pc1x, pc1y))
                    if isinstance(m, EditablePath):
                        nodes, edges = copy.deepcopy(base["geom"])
                        m.nodes = [remap(p) for p in nodes]
                        for e in edges:
                            for attr in ("mid", "c1", "c2"):
                                q = getattr(e, attr)
                                if q is not None:
                                    setattr(e, attr, remap(q))
                        m.edges = edges
                    else:
                        m.points = [remap(p) for p in base["geom"]]
                    if base["corner_radius"]:
                        m.corner_radius = base["corner_radius"] * min(sx, sy)
                    map_baked_holes(m, remap, remap_dir)
            it.sync_from_model(recompute_holes=False)

    # -- tracked scene item lifetime -----------------------------------
    def _add_item(self, item):
        self.scene_obj.addItem(item)
        self._live.add(item)
        self._set_cache_mode(item)
        return item

    def _remove_item(self, item) -> None:
        # Deselect first so the item is never freed while still in the scene's
        # selection set (the cause of the clearSelection use-after-free crash).
        if item.isSelected():
            item.setSelected(False)
        self._live.discard(item)
        self.scene_obj.removeItem(item)

    # -- document <-> scene --------------------------------------------
    def _detach_reusable_shape_items(self) -> dict:
        """Take the ShapeItems whose shape is still in the document out of the
        scene before it is cleared, keyed by shape id, so ``rebuild`` can hand
        them their new model instead of making them again. When the new
        model's geometry is unchanged the item keeps its outline, snap nodes
        and hit band (``_inherit_path``) and only re-reads its stitching, a
        cache hit -- an undo used to rebuild every item from scratch. They go
        back in document order, so stacking is unchanged."""
        wanted = {sh.shape_id for sh in self.doc.shapes}
        keep = {}
        for it in list(self._live):
            if not (isinstance(it, ShapeItem) and _alive(it)):
                continue
            sid = it.model.shape_id
            if sid in wanted and sid not in keep:
                keep[sid] = it
                self.scene_obj.removeItem(it)
        return keep

    def rebuild(self) -> None:
        """Rebuild all items from the document (after open/load/undo). Shape
        items are reused where the shape is still there (see
        ``_detach_reusable_shape_items``); everything else is recreated."""
        # any drag in flight refers to items about to be freed: drop its state
        # so nothing placed below is snapped against stale targets
        self.end_move_snap()
        grabber = self.scene_obj.mouseGrabberItem()
        if grabber is not None and _alive(grabber):
            # a drag interrupted by undo / redo: let Qt finish it -- that is
            # where it forgets the dragged items' start positions -- before
            # the items it refers to are reused or freed, or the next drag
            # of a reused item would jump by the stale offset
            ev = QGraphicsSceneMouseEvent(QEvent.GraphicsSceneMouseRelease)
            ev.setButton(Qt.LeftButton)
            ev.setButtons(Qt.NoButton)
            try:
                self.scene_obj.sendEvent(grabber, ev)
            except Exception:            # pragma: no cover - defensive
                pass
            if self.scene_obj.mouseGrabberItem() is not None:
                self.scene_obj.mouseGrabberItem().ungrabMouse()
        self.scene_obj.clearSelection()   # drop selection before freeing items
        self.selectionChangedSig.emit()   # let panels release their item refs
        keep = self._detach_reusable_shape_items()
        self.scene_obj.clear()
        self._live.clear()
        self._selected_other = 0
        self._underlay_item = None        # freed by scene.clear()
        self._preview = None
        self._pen_hud = None
        # a shape half-drawn when the document is swapped (undo / redo /
        # open) is abandoned: its preview overlays were just freed, and a
        # kept first click would anchor the next shape somewhere unseen
        self._start = None
        self._poly_pts = []
        self._pen_pts = []
        self._pen_handles = []
        self._pen_drag = False
        self._multi_pts = []
        self._cal_pts = []
        self._snap_marker = None
        self._node_hl = None
        self._src_marker = None          # freed with the scene, like the rest
        self._nest_sheet_item = None
        self._piece_cache = {}
        self._trim_hover = None
        self._align_guides = []
        self._handles = []
        self._resize_handles = []
        self._move_handle = None
        self._edit_owner = None
        self._group_drag = None
        self._nonmovable_members = []
        # any in-flight offset preview was freed by scene.clear(); drop the
        # stale wrappers so a later mouse-move rebuilds them instead of crashing
        self._offset_preview = None
        self._offset_item = None
        self._offset_pts = []
        self._snap_idx = None          # items are gone; drop the stale index
        self._xings_memo = None
        from leathercad.stitching import set_cache_capacity
        set_cache_capacity(len(self.doc.shapes) + len(self.doc.stitch_lines))
        # creating an item positions it, which reports a "move"; one
        # dimension / status refresh at the end instead of one per item
        self._suspend_move_refresh = True
        try:
            for sh in self.doc.shapes:
                it = keep.pop(sh.shape_id, None)
                if it is not None:
                    _inherit_path(it.model, sh)
                    it.model = sh
                    self._add_item(it)
                    it.sync_from_model()
                else:
                    self._add_item(ShapeItem(sh, self))
            for sl in self.doc.stitch_lines:
                self._add_item(StitchLineItem(sl, self))
            for h in self.doc.holes:
                self._add_item(HoleItem(h, self))
            for dm in getattr(self.doc, "dimensions", []):
                self._add_item(DimensionItem(dm, self))
            for tx in getattr(self.doc, "texts", []):
                self._add_item(TextItem(tx, self))
        finally:
            self._suspend_move_refresh = False
        self._moved_ids = set()
        self._moved_items = set()
        self._keepout_sig = self._keepout_signature()
        self.update_dimensions()
        self._rebuild_underlay()
        self.apply_layer_visibility()
        self.documentChangedSig.emit()

    def convert_circles_to_holes(self) -> None:
        """Reclassify the selected circle shapes as loose stitch holes (for
        imported drawings where holes arrive as plain circles). A closed
        outline that runs round a circle counts too: a circle an older
        import (or another program) brought in as a many-sided polygon."""
        from leathercad.holes import LooseHole
        from leathercad.importers import round_ring
        circles = []                       # (item, centre, radius)
        for it in self.selected_items():
            if not isinstance(it, ShapeItem):
                continue
            m = it.model
            if isinstance(m, Circle):
                circles.append((it, m.transform.apply(Vec2(0.0, 0.0)), m.rx))
                continue
            pts, _corners, closed = m.world_polyline()
            fit = round_ring(pts, corners_only=True) if closed else None
            if fit is not None:
                circles.append((it, fit[0], fit[1]))
        if not circles:
            self.statusMessage.emit(
                "Select the circle(s) you want to become stitch holes")
            return
        self._suppress_commit = True
        for it, c, r in circles:
            m = it.model
            lh = LooseHole(point=Vec2(c.x, c.y), hole_diameter=2.0 * r,
                           group_id=m.group_id)
            self.doc.holes.append(lh)
            self.doc.remove_shape(m)
            self._remove_item(it)
            self._add_item(HoleItem(lh, self))
        self._suppress_commit = False
        self.statusMessage.emit(
            f"{len(circles)} circle(s) are now stitch holes — to attach them, "
            "select everything and press Ctrl+Shift+A (each goes to the "
            "piece it's inside)")
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()

    def move_holes_to_layer(self, items, layer: str) -> None:
        """Put the loose holes ``items`` (HoleItems) on ``layer``. On another
        stitch layer they stay holes. On any other layer a hole is no stitch
        hole any more, so it becomes the shape it cuts -- a round hole a
        circle of its diameter (see ``hole_as_shape``), where it was: a snap
        hole that came in with the stitch holes goes on the cut layer this
        way. One undo step; the new shapes end up selected."""
        from leathercad.holes import hole_as_shape
        holes = [it for it in items if isinstance(it, HoleItem) and _alive(it)]
        if not holes or self.doc.layer(layer) is None:
            return
        n = len(holes)
        s = "s" if n != 1 else ""
        if self._layer_role(layer) == "stitch":
            for it in holes:
                it.hole.layer = layer
                it.update()
            self.apply_layer_visibility()
            self.documentChangedSig.emit()
            self._emit_commit()
            self.statusMessage.emit(f"{n} hole{s} moved to {layer}")
            return
        made = []
        prev = self._suppress_commit
        self._suppress_commit = True
        try:
            for it in holes:
                sh = hole_as_shape(it.hole, layer)
                self.doc.remove_hole(it.hole)
                self._remove_item(it)
                made.append(self._add_item(ShapeItem(self.doc.add_shape(sh),
                                                     self)))
        finally:
            self._suppress_commit = prev
        self.apply_layer_visibility()
        self.scene_obj.clearSelection()
        self._set_selected_many(made)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit(
            f"{n} hole{s} moved to {layer} — "
            + ("it is a shape there now, not a stitch hole" if n == 1 else
               "they are shapes there now, not stitch holes"))

    # -- node add / delete (in node-edit mode) ---------------------------
    @staticmethod
    def _nearest_segment(pts, closed, target: Vec2):
        """(index, projection, dist) of the segment of ``pts`` nearest target.
        Segment i joins pts[i] -> pts[i+1] (wrapping when closed)."""
        best = (None, None, float("inf"))
        n = len(pts)
        m = n if closed else n - 1
        for i in range(m):
            a, b = pts[i], pts[(i + 1) % n]
            ab = b - a
            denom = ab.length_sq()
            t = 0.0 if denom < 1e-12 else max(
                0.0, min(1.0, (target - a).dot(ab) / denom))
            proj = a.lerp(b, t)
            d = (proj - target).length()
            if d < best[2]:
                best = (i, proj, d)
        return best

    def insert_node_at(self, world: Vec2) -> bool:
        """Double-click an edge while node-editing: add a vertex there."""
        it = self._edit_owner
        if it is None or not _alive(it):
            return False
        thr = 10.0 / max(self._zoom, 1e-6)
        if isinstance(it, StitchLineItem):
            pts = it.line.points
            i, proj, d = self._nearest_segment(pts, it.line.closed, world)
            if i is None or d > thr:
                return False
            pts.insert(i + 1, proj)
        elif isinstance(it, ShapeItem):
            from leathercad.shapes import edge_mask_snapshot, remap_stitch_edges
            sh = it.model
            local = sh.transform.inverse_apply(world)
            edges_before = edge_mask_snapshot(sh)   # unsewn edges survive
            if isinstance(sh, (Polygon, PathShape)):
                closed = bool(getattr(sh, "close_path", False))
                i, proj, d = self._nearest_segment(sh.points, closed, local)
                if i is None or d > thr:
                    return False
                sh.points.insert(i + 1, proj)
                mask = getattr(sh, "corner_mask", None)
                if mask is not None and len(mask) == len(sh.points) - 1:
                    mask.insert(i + 1, False)    # a node on an edge: no corner
            elif isinstance(sh, EditablePath):
                from leathercad.modify import nearest_on_edge, split_edge_at
                # any edge -- line, arc or bezier -- split where you clicked,
                # keeping its kind so the outline stays exactly as it was
                best = None
                for i in range(len(sh.edges)):
                    f, _q, d = nearest_on_edge(sh, i, local)
                    if best is None or d < best[2]:
                        best = (i, f, d)
                if best is None or best[2] > thr:
                    return False
                if not split_edge_at(sh, best[0], best[1]):
                    self.statusMessage.emit("There's already a node there")
                    return False
            else:
                return False
            remap_stitch_edges(sh, edges_before)
        else:
            return False
        it.sync_from_model()
        self.enter_vertex_edit(it)        # rebuild handles incl. the new one
        self.statusMessage.emit(
            "Node added — drag it, Alt-click a node to delete it")
        self.documentChangedSig.emit()
        self._emit_commit()
        return True

    def delete_node(self, handle) -> bool:
        """Alt-click a node handle: remove that vertex (an arc's midpoint
        handle straightens the arc into a line)."""
        it = handle.owner
        if not _alive(it):
            return False
        world = Vec2(handle.pos().x(), handle.pos().y())
        if isinstance(it, StitchLineItem):
            pts = it.line.points
            if len(pts) <= 2:
                self.statusMessage.emit("A seam needs at least two points")
                return False
            idx = min(range(len(pts)),
                      key=lambda i: (pts[i] - world).length())
            it.line.remove_point(idx)
        elif isinstance(it, ShapeItem):
            from leathercad.shapes import edge_mask_snapshot, remap_stitch_edges
            sh = it.model
            local = sh.transform.inverse_apply(world)
            edges_before = edge_mask_snapshot(sh)   # unsewn edges survive
            if isinstance(sh, (Polygon, PathShape)):
                closed = bool(getattr(sh, "close_path", False))
                if len(sh.points) <= (3 if closed else 2):
                    self.statusMessage.emit("Can't remove any more nodes")
                    return False
                idx = min(range(len(sh.points)),
                          key=lambda i: (sh.points[i] - local).length())
                sh.points.pop(idx)
                mask = getattr(sh, "corner_mask", None)
                if mask is not None and len(mask) == len(sh.points) + 1:
                    mask.pop(idx)
            elif isinstance(sh, EditablePath):
                if getattr(handle.node, "is_ctrl", False):
                    self.statusMessage.emit(
                        "Drag the green handles to reshape — delete the "
                        "anchor node instead")
                    return False
                if handle.node.is_mid:    # straighten the arc into a line
                    edge = min((e for e in sh.edges
                                if e.kind == "arc" and e.mid is not None),
                               key=lambda e: (e.mid - local).length(),
                               default=None)
                    if edge is None:
                        return False
                    edge.kind = "line"
                    edge.mid = None
                else:
                    n = len(sh.nodes)
                    if n <= (3 if sh.closed else 2):
                        self.statusMessage.emit("Can't remove any more nodes")
                        return False
                    idx = min(range(n),
                              key=lambda i: (sh.nodes[i] - local).length())
                    m = len(sh.edges)
                    sh.nodes.pop(idx)
                    if sh.closed:
                        sh.edges.pop(idx % m)
                        sh.edges[(idx - 1) % len(sh.edges)] = Edge("line")
                    elif idx == 0:
                        sh.edges.pop(0)
                    elif idx == n - 1:
                        sh.edges.pop(-1)
                    else:
                        sh.edges.pop(idx)
                        sh.edges[idx - 1] = Edge("line")
            else:
                return False
            remap_stitch_edges(sh, edges_before)
        else:
            return False
        it.sync_from_model()
        self.enter_vertex_edit(it)
        self.statusMessage.emit("Node removed")
        self.documentChangedSig.emit()
        self._emit_commit()
        return True

    # -- area / leather usage --------------------------------------------
    def area_report(self, usable_pct: float = 75.0) -> str:
        """Material usage: area of every closed cut piece (leather is sold by
        the square foot), selection-scoped like the other reports."""
        from leathercad.offset import signed_area
        sel = self.selected_items()
        pool = sel if sel else list(self.scene_obj.items())
        rows = []
        total_mm2 = 0.0
        for it in pool:
            if not isinstance(it, ShapeItem):
                continue
            sh = it.model
            if getattr(sh, "construction", False):
                continue
            lyr = self.doc.layer(sh.layer)
            if lyr is not None and getattr(lyr, "role", "cut") != "cut":
                continue
            pts, _c, closed = sh.world_polyline()
            from leathercad.pieces import closes
            if not (closed or closes(pts)) or len(pts) < 4:
                continue              # (a piece drawn as an open loop counts)
            ring = pts[:-1] if (pts[0] - pts[-1]).length() < 1e-9 else pts
            a = abs(signed_area(ring))
            total_mm2 += a
            b = sh.bounds()
            rows.append(f"{sh.name or type(sh).__name__}:  "
                        f"{U.fmt_num(b[2] - b[0], 0 if not U.is_inches() else None)}"
                        f"×{U.fmt(b[3] - b[1], 0 if not U.is_inches() else None)}"
                        f" · {U.fmt_area(a)}")
        if not rows:
            return "No closed cut pieces to measure."
        sqft = total_mm2 / 92903.04
        usable = max(usable_pct, 1.0) / 100.0
        buy = sqft / usable
        scope = "selection" if sel else "whole pattern"
        rows += ["", f"Total ({scope}): {U.fmt_area(total_mm2)}  =  {sqft:.2f} sq ft",
                 f"Buy ≈ {buy:.2f} sq ft of leather "
                 f"(assuming {usable_pct:g}% of the hide is usable)"]
        return "\n".join(rows)

    # -- extend a line to the next outline --------------------------------
    def _do_extend(self, world: Vec2) -> None:
        """Click near an open path's end: grow it until it meets an outline."""
        pick = 15.0 / max(self._zoom, 1e-6)
        best = None
        best_d = pick
        for it in self.scene_obj.items():
            if (not isinstance(it, ShapeItem) or not it.isVisible()
                    or self.item_locked(it)):
                continue
            sh = it.model
            if isinstance(sh, (Polygon, PathShape)):
                if getattr(sh, "close_path", False) or len(sh.points) < 2:
                    continue
                pts = sh.points
            elif isinstance(sh, EditablePath):
                if sh.closed or len(sh.nodes) < 2:
                    continue
                pts = sh.nodes
            else:
                continue
            t = sh.transform
            for idx in (0, len(pts) - 1):
                w = t.apply(pts[idx])
                d = ((w.x - world.x) ** 2 + (w.y - world.y) ** 2) ** 0.5
                if d < best_d:
                    best_d, best = d, (it, idx)
        if best is None:
            self.statusMessage.emit(
                "Extend: click the END of a line/path to grow it to the next "
                "outline")
            return
        it, idx = best
        sh = it.model
        pts = sh.points if isinstance(sh, (Polygon, PathShape)) else sh.nodes
        t = sh.transform
        end = t.apply(pts[idx])
        # An end that is an arc or a curve carries on along its TANGENT as a
        # new straight edge. Moving its end node instead re-bent the curve
        # through the old midpoint / handles (an R10 arc became R64.8).
        curved = None
        if isinstance(sh, EditablePath) and sh.edges:
            from leathercad.shapes import arc_through
            ei = 0 if idx == 0 else len(sh.nodes) - 2
            e = sh.edges[ei]
            a, b = sh.nodes[ei], sh.nodes[ei + 1]
            tip = a if idx == 0 else b
            arc = (arc_through(a, e.mid, b)
                   if e.kind == "arc" and e.mid is not None else None)
            if arc is not None:
                # exact: square to the radius, the way the arc is running
                c, _r, _a0, _a1, ccw = arc
                rad = tip - c
                tan = Vec2(-rad.y, rad.x) if ccw else Vec2(rad.y, -rad.x)
                curved = t.apply_dir(tan if idx else tan * -1.0)
            elif e.kind == "bezier" and e.c1 is not None and e.c2 is not None:
                # a cubic leaves its end along the line from its handle
                for h in ((e.c1, e.c2, b) if idx == 0 else (e.c2, e.c1, a)):
                    if (tip - h).length() > 1e-9:
                        curved = t.apply_dir(tip - h)
                        break
        if curved is not None:
            d = curved
        else:
            nb = t.apply(pts[1] if idx == 0 else pts[-2])
            d = Vec2(end.x - nb.x, end.y - nb.y)
        if d.length() < 1e-9:
            return
        d = d.normalized()
        # Run into the other outlines' TRUE lines, arcs and curves: stopping
        # on their flattened polygons left the end a hair inside a curve.
        from leathercad.trim import Cutter, first_hit
        cutters = []
        for other in self.scene_obj.items():
            if (other is it or not isinstance(other, ShapeItem)
                    or not other.isVisible()):
                continue                  # don't stop at hidden geometry
            segs = self._segments_world(other.model)
            if segs:
                cutters.append(Cutter(segs,
                                      closed=other.model.local_path().closed))
        got = first_hit(end, d, cutters)
        hit, hit_d = (got[1], got[0]) if got is not None else (None, 0.0)
        if hit is None:
            self.statusMessage.emit(
                "Nothing to extend to in that direction")
            return
        if curved is not None:
            from leathercad.shapes import Edge
            if idx == 0:
                sh.nodes.insert(0, t.inverse_apply(hit))
                sh.edges.insert(0, Edge("line"))
            else:
                sh.nodes.append(t.inverse_apply(hit))
                sh.edges.append(Edge("line"))
        else:
            pts[idx] = t.inverse_apply(hit)
        it.sync_from_model()
        self.statusMessage.emit(f"Extended {U.fmt(hit_d)} to the outline")
        self.documentChangedSig.emit()
        self._emit_commit()

    # -- tracing underlay ------------------------------------------------
    def set_underlay(self, path: str) -> bool:
        """Place a reference photo behind the drawing (traceable, never
        exported). Starts at ~200 mm wide, half opacity, position locked."""
        from PySide6.QtGui import QPixmap
        pm = QPixmap(path)
        if pm.isNull():
            self.statusMessage.emit("Couldn't load that image")
            return False
        scale = 200.0 / max(pm.width(), 1)
        self.doc.underlay = {"path": path, "x": -100.0,
                             "y": pm.height() * scale / 2.0,
                             "scale": scale, "opacity": 0.5, "visible": True}
        self._rebuild_underlay()
        self._emit_commit()
        return True

    def _rebuild_underlay(self) -> None:
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QGraphicsPixmapItem
        if self._underlay_item is not None:
            self.scene_obj.removeItem(self._underlay_item)
            self._underlay_item = None
        u = getattr(self.doc, "underlay", None)
        if not u:
            return
        pm = QPixmap(u["path"])
        if pm.isNull():
            return                        # image moved/deleted: skip quietly
        item = QGraphicsPixmapItem(pm)
        item.setZValue(-1000)             # always behind the drawing
        item.setOpacity(float(u.get("opacity", 0.5)))
        item.setVisible(bool(u.get("visible", True)))
        s = float(u.get("scale", 1.0))
        # flip Y so the photo reads upright in our Y-up world
        item.setTransform(QTransform().scale(s, -s))
        item.setPos(float(u.get("x", 0.0)), float(u.get("y", 0.0)))
        item.setTransformationMode(Qt.SmoothTransformation)
        self.scene_obj.addItem(item)
        self._underlay_item = item

    def underlay_config(self, **kw) -> None:
        """Update underlay settings (opacity / visible / locked / remove)."""
        u = getattr(self.doc, "underlay", None)
        if u is None:
            return
        if kw.pop("remove", False):
            self.doc.underlay = None
            self._rebuild_underlay()
            self._emit_commit()
            return
        u.update({k: v for k, v in kw.items() if k in
                  ("opacity", "visible", "x", "y", "scale")})
        it = self._underlay_item
        if it is not None:
            it.setOpacity(float(u.get("opacity", 0.5)))
            it.setVisible(bool(u.get("visible", True)))
        self._emit_commit()

    def calibrate_underlay(self, p1: QPointF, p2: QPointF,
                           real_mm: float) -> bool:
        """Two clicked scene points a known real distance apart -> rescale the
        photo so that distance measures true, keeping p1 pinned."""
        u = getattr(self.doc, "underlay", None)
        it = self._underlay_item
        if u is None or it is None or real_mm <= 0:
            return False
        measured = ((p2.x() - p1.x()) ** 2 + (p2.y() - p1.y()) ** 2) ** 0.5
        if measured < 1e-6:
            return False
        f = real_mm / measured
        u["scale"] = float(u.get("scale", 1.0)) * f
        # keep the first clicked point fixed while scaling about the item origin
        u["x"] = p1.x() - f * (p1.x() - float(u.get("x", 0.0)))
        u["y"] = p1.y() - f * (p1.y() - float(u.get("y", 0.0)))
        self._rebuild_underlay()
        self._emit_commit()
        return True

    def place_shapes(self, shapes, texts=(), stitch_lines=(), holes=()) -> list:
        """Add shapes (+ optional texts, drawn seams and loose holes, e.g. a
        saved part with its seam) centred in the current view, as one undoable
        step, and select them."""
        shapes = list(shapes)
        texts = list(texts)
        stitch_lines = list(stitch_lines)
        holes = list(holes)
        if not shapes and not texts and not stitch_lines and not holes:
            return []
        bs = [sh.bounds() for sh in shapes] + [t.bounds() for t in texts]
        for sl in stitch_lines:
            if sl.points:
                bs.append((min(p.x for p in sl.points), min(p.y for p in sl.points),
                           max(p.x for p in sl.points), max(p.y for p in sl.points)))
        for h in holes:
            bs.append((h.point.x, h.point.y, h.point.x, h.point.y))
        cx = (min(b[0] for b in bs) + max(b[2] for b in bs)) / 2.0
        cy = (min(b[1] for b in bs) + max(b[3] for b in bs)) / 2.0
        target = self.mapToScene(self.viewport().rect().center())
        dx, dy = target.x() - cx, target.y() - cy
        self._suppress_commit = True
        items = []
        for sh in shapes:
            sh.transform.x += dx
            sh.transform.y += dy
            self.doc.add_shape(sh)
            items.append(self._add_item(ShapeItem(sh, self)))
        for tx in texts:
            tx.transform.x += dx
            tx.transform.y += dy
            self.doc.texts.append(tx)
            items.append(self._add_item(TextItem(tx, self)))
        for sl in stitch_lines:
            sl.points = [Vec2(p.x + dx, p.y + dy) for p in sl.points]
            sl.corner_points = [Vec2(p.x + dx, p.y + dy) for p in sl.corner_points]
            self.doc.add_stitch_line(sl)
            items.append(self._add_item(StitchLineItem(sl, self)))
        for h in holes:
            h.point = Vec2(h.point.x + dx, h.point.y + dy)
            self.doc.add_hole(h)
            items.append(self._add_item(HoleItem(h, self)))
        self._suppress_commit = False
        self.scene_obj.clearSelection()
        for it in items:
            it.setSelected(True)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()
        return items

    def thread_report(self, thickness_mm: float = 3.0,
                      tail_mm: float = 150.0) -> str:
        """Estimated saddle-stitch thread for the selected stitched items (or
        everything stitched, when nothing is selected)."""
        from leathercad.thread import estimate_thread
        from leathercad.stitching import holes_for_shape
        format_length = U.fmt_long           # m / cm, or ft / in
        from leathercad.stitchsettings import StitchSettings

        sel = self.selected_items()
        pool = sel if sel else list(self.scene_obj.items())
        rows = []
        total = 0.0
        for it in pool:
            if isinstance(it, ShapeItem):
                res = holes_for_shape(it.model, self.doc)
                if not res.count:
                    continue
                st = it.model.stitch or StitchSettings()
                name = it.model.name or type(it.model).__name__
            elif isinstance(it, StitchLineItem):
                res = it.line.result(self._seam_keepouts(it.line))
                if not res.count:
                    continue
                st = it.line.settings
                name = it.line.name or "Seam"
            else:
                continue
            est = estimate_thread(res, st, thickness_mm, tail_mm)
            total += est["thread_mm"]
            extra = "  (double row)" if est["rows"] == 2 else ""
            rows.append(f"{name}:  {est['holes']} holes · seam "
                        f"{format_length(est['seam_mm'])} → thread ≈ "
                        f"{format_length(est['thread_mm'])}{extra}")
        if not rows:
            return ("Nothing stitched here yet — enable Stitching on a piece "
                    "or draw a seam first.")
        scope = "selection" if sel else "whole pattern"
        rows += ["", f"Total ({scope}): ≈ {format_length(total)} of thread",
                 f"(assumes {U.fmt(thickness_mm)} total leather stack and "
                 f"{U.fmt(tail_mm)} needle tails per run — cut generously)"]
        return "\n".join(rows)

    # -- node-edit commands (right-click while editing nodes) -------------
    def remove_node_index(self, item, idx: int) -> None:
        """Remove node ``idx`` of the path being edited, keeping the outline's
        character (two arcs on a circle stay one arc, curves stay curved)."""
        from leathercad.modify import remove_node
        from leathercad.shapes import edge_mask_snapshot, remap_stitch_edges
        ep = item.model
        edges_before = edge_mask_snapshot(ep)
        if not remove_node(ep, idx):
            self.statusMessage.emit("Can't remove any more nodes")
            return
        remap_stitch_edges(ep, edges_before)   # unsewn edges survive
        item.sync_from_model()
        self.enter_vertex_edit(item)
        self.statusMessage.emit("Node removed")
        self.documentChangedSig.emit()
        self._emit_commit()

    def convert_edge_kind(self, item, idx: int, kind: str) -> None:
        from leathercad.modify import convert_edge
        if not convert_edge(item.model, idx, kind):
            return
        item.sync_from_model()
        self.enter_vertex_edit(item)
        self.statusMessage.emit(
            {"line": "Edge straightened", "arc": "Edge is an arc — drag its "
             "midpoint", "bezier": "Edge is a curve — drag the green handles"}
            [kind])
        self.documentChangedSig.emit()
        self._emit_commit()

    def break_path_at_node(self, item, idx: int) -> None:
        """Open a closed path at a node, or split an open one in two."""
        from leathercad.modify import break_path_at
        parts = break_path_at(item.model, idx)
        if not parts:
            self.statusMessage.emit("Can't break the path at an end node")
            return
        self.clear_vertex_handles()
        self._suppress_commit = True
        self.doc.remove_shape(item.model)
        self._remove_item(item)
        made = [self._add_item(ShapeItem(self.doc.add_shape(p), self))
                for p in parts]
        self._suppress_commit = False
        self.scene_obj.clearSelection()
        for m in made:
            m.setSelected(True)
        self.statusMessage.emit("Path opened" if len(parts) == 1
                                else "Path split in two")
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()

    # -- radius dimensions --------------------------------------------------
    def _arc_under(self, sh, world: Vec2):
        """(centre, point on the arc) of the arc / circle edge of ``sh`` under
        ``world``, or None."""
        from leathercad.path import Arc
        from leathercad.shapes import Circle as _Circle, segment_index_at
        t = sh.transform
        tol = 12.0 / max(self._zoom, 1e-6)
        if isinstance(sh, _Circle) and abs(sh.rx - sh.ry) < 1e-9:
            c = t.apply(Vec2(0.0, 0.0))
            d = (world - c).length()
            if abs(d - sh.rx) <= tol and d > 1e-9:
                return c, c + (world - c) * (sh.rx / d)
            return None
        i = segment_index_at(sh, world, tol)
        if i is None:
            return None
        sg = sh.local_path().segments[i]
        if not isinstance(sg, Arc) or sg.radius <= 1e-9:
            return None
        c = t.apply(sg.center)
        d = (world - c).length()
        if d < 1e-9:
            return None
        return c, c + (world - c) * (sg.radius / d)

    def add_radius_dimension(self, centre: Vec2, on_arc: Vec2) -> None:
        from leathercad.dimension import Dimension
        dim = Dimension(p1=centre, p2=on_arc, layer="Dimension",
                        measure="radius")
        self.doc.dimensions.append(dim)
        self._add_item(DimensionItem(dim, self))
        from . import units as U
        self.statusMessage.emit(f"Radius {U.fmt(dim.length())}")
        self.documentChangedSig.emit()
        self._emit_commit()

    # -- copy along a path -------------------------------------------------
    def array_along_path(self, count: int, spacing: float = 0.0,
                         follow: bool = True) -> bool:
        """Copy the selection ``count`` times along a selected open path or
        guide (the rail): ``spacing`` mm apart from its start, or spread
        evenly along it when 0; ``follow`` turns each copy to the rail's
        direction. The originals stay. False if no rail is selected."""
        from leathercad.stitching import Polyline
        sel = list(self.selected_items())
        rail = None

        def rail_rank(it):
            # a construction guide is the rail; failing one, the longest
            # open path (two plain lines used to pick whichever was drawn
            # first, so a 100 mm edge got copied along a 10 mm stub)
            m = it.model
            return (1 if getattr(m, "construction", False) else 0,
                    Polyline([Vec2(p.x, p.y)
                              for p in m.world_polyline()[0]]).length)

        for it in sel:
            m = self._item_model(it)
            if isinstance(it, ShapeItem) and not m.local_path().closed \
                    and len(m.world_polyline()[0]) >= 2:
                if rail is None or rail_rank(it) > rail_rank(rail):
                    rail = it
        if rail is None or count < 1:
            self.statusMessage.emit(
                "Copy along path: select the pieces AND an open path or "
                "guide to copy them along")
            return False
        others = [it for it in sel if it is not rail]
        if not others:
            return False
        pts = [Vec2(p.x, p.y) for p in rail.model.world_polyline()[0]]
        poly = Polyline(pts)
        if poly.length <= 1e-9:
            return False
        b = self._unit_bounds(others)
        if b is None:
            return False
        c0 = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        if spacing > 0:
            stations = [i * spacing for i in range(count)
                        if i * spacing <= poly.length + 1e-9]
        else:
            stations = ([0.0] if count == 1 else
                        [poly.length * i / (count - 1) for i in range(count)])
        made = []
        skipped = 0
        self._suppress_commit = True
        self._suspend_move_refresh = True
        try:
            for s in stations:
                p = poly.point_at(s)
                ang = 0.0
                if follow:
                    tg = poly.tangent_at(min(s, poly.length - 1e-6))
                    ang = math.degrees(math.atan2(tg.y, tg.x))
                if math.hypot(p.x - c0[0], p.y - c0[1]) < 0.05:
                    skipped += 1          # a clone on top of the original
                    continue              # (turned or not): a double cut
                groups = {}
                for it in others:
                    m = self._clone_item(it, translate=(p.x - c0[0], p.y - c0[1]),
                                         pivot=c0, pos_angle=ang,
                                         orient_angle=ang, groups=groups)
                    if m:
                        made.append(m)
        finally:
            self._suspend_move_refresh = False
            self._suppress_commit = False
        self._finish_array(made)
        n_copies = len(stations) - skipped
        self.statusMessage.emit(
            f"Copied {len(others)} item(s) {n_copies} times along the "
            f"{'guide' if getattr(rail.model, 'construction', False) else 'path'}"
            + (" — the copy that would have landed on the original was "
               "skipped" if skipped else ""))
        return True

    def toggle_stitch_edge(self, item, idx: int) -> None:
        """Sew / don't sew edge ``idx`` of a stitched piece. The holes stop
        at the inset corner where an unsewn edge begins -- a pocket's open
        mouth, a flap edge that's folded, not stitched."""
        from leathercad.shapes import stitched_edge_flags
        m = item.model
        flags = stitched_edge_flags(m)
        if not (0 <= idx < len(flags)):
            return
        flags[idx] = not flags[idx]
        m.stitch_edges = None if all(flags) else flags
        self.refresh_item(item)
        self.geometryMovedSig.emit()
        n_on = sum(flags)
        self.statusMessage.emit(
            "Stitching all edges again" if all(flags) else
            f"Stitching {n_on} of {len(flags)} edges — right-click an edge "
            "to change it, or 'Stitch all edges'")
        self.commitRequested.emit()

    def stitch_all_edges(self, items) -> None:
        changed = False
        for it in items:
            if getattr(it.model, "stitch_edges", None) is not None:
                it.model.stitch_edges = None
                it.sync_from_model()
                changed = True
        if changed:
            self.update_dimensions()
            self.geometryMovedSig.emit()
            self.documentChangedSig.emit()
            self.commitRequested.emit()

    def toggle_fold_line(self, item) -> None:
        """Mark / unmark an open line as a fold (score) line, which the 3D
        assembly preview folds the piece about. A fold line starts as a
        90° fold to the front."""
        m = item.model
        if m.is_fold_line:
            m.fold_dir = ""
        else:
            m.fold_dir = "front"
            if not m.fold_angle:
                m.fold_angle = 90.0
        self.refresh_item(item)
        self.statusMessage.emit(
            "Marked as fold line — View → 3D assembly preview folds the "
            "piece along it" if m.is_fold_line else "Fold line unmarked")
        self.commitRequested.emit()

    def seam_mate_report(self) -> str:
        """Compare the two selected stitched items (shapes or seams): pieces
        sewn together MUST have the same hole count, or assembly fails."""
        from leathercad.stitching import holes_for_shape
        picks = []
        for it in self.selected_items():
            if isinstance(it, ShapeItem):
                res = holes_for_shape(it.model, self.doc)
                if res.count:
                    nm = it.model.name or type(it.model).__name__
                    picks.append((nm, res))
            elif isinstance(it, StitchLineItem):
                res = it.line.result(self._seam_keepouts(it.line))
                if res.count:
                    picks.append((it.line.name or "Seam", res))
        if len(picks) != 2:
            return ("Select exactly TWO stitched items (pieces or seams) "
                    "to compare — e.g. a body and its gusset.")
        out = []
        counts = []
        for name, res in picks:
            gaps = res.chord_spacings()
            length = res.seam_length()          # along one row, every run
            counts.append(res.count)
            if gaps:
                rows = " (2 rows)" if getattr(res, "rows", 1) == 2 else ""
                out.append(f"{name}:  {res.count} holes{rows} ·"
                           f" seam ≈ {length:.1f} mm ·"
                           f" spacing {min(gaps):.2f}–{max(gaps):.2f} mm")
            else:
                out.append(f"{name}:  {res.count} hole")
        diff = abs(counts[0] - counts[1])
        if diff == 0:
            out += ["", "✓ Hole counts MATCH — these seams will sew together."]
        else:
            out += ["", f"✗ Hole counts differ by {diff} — the pieces will NOT "
                        "line up stitch-for-stitch. Match the seam lengths, or "
                        "use one shared Stitch line (seam) so both pieces get "
                        "identical holes."]
        return "\n".join(out)

    def add_guide(self, orientation: str, coord: float) -> ShapeItem:
        """Drop a ruler guide: a long construction line at x (``'v'``) or y
        (``'h'``) = ``coord``. Guides snap along their whole body, never export
        and delete like any shape."""
        rect = self.mapToScene(self.viewport().rect()).boundingRect()
        span = max(rect.width(), rect.height()) * 2 + 200
        if orientation == "h":
            a = Vec2(rect.center().x() - span / 2 - 0, 0.0)
            b = Vec2(rect.center().x() + span / 2, 0.0)
            t = Transform(x=0.0, y=coord)
            pts = [Vec2(a.x, 0.0), Vec2(b.x, 0.0)]
        else:
            t = Transform(x=coord, y=0.0)
            pts = [Vec2(0.0, rect.center().y() - span / 2),
                   Vec2(0.0, rect.center().y() + span / 2)]
        sh = PathShape(points=pts, close_path=False, transform=t,
                       layer=self._current_layer)
        sh.construction = True
        return self.add_shape(sh)

    def _do_fillet(self, world: Vec2) -> None:
        """Round (or, in Chamfer mode, bevel) the corner nearest the click, at
        the radius set in the toolbar. Works on a vertex inside one shape AND
        across two separate lines/paths whose ends meet at the click -- those
        are welded into one path first (the draw-two-lines-then-round-the-corner
        workflow)."""
        from leathercad.modify import fillet_vertex, chamfer_vertex, to_editable
        chamfer = bool(getattr(self, "fillet_chamfer", False))

        pick = 15.0 / max(self._zoom, 1e-6)       # generous ~15 px pick radius
        cands = []                                # (dist, item, idx, world pos)
        for it in self.scene_obj.items():
            if not isinstance(it, ShapeItem):
                continue
            sh = it.model
            if getattr(sh, "construction", False) or self.item_locked(it):
                continue                          # guides aren't fillet targets
            if isinstance(sh, (Polygon, PathShape)):
                pts = sh.points
            elif isinstance(sh, EditablePath):
                pts = sh.nodes
            else:
                continue
            t = sh.transform
            for i, p in enumerate(pts):
                w = t.apply(p)
                d = ((w.x - world.x) ** 2 + (w.y - world.y) ** 2) ** 0.5
                if d < pick:
                    cands.append((d, it, i, w))
        if not cands:
            self.statusMessage.emit(
                "Fillet: click a corner of a polygon / path, or the point "
                "where two line ends meet. (For a whole rectangle, set its "
                "Corner radius in Properties.)")
            return
        cands.sort(key=lambda c: c[0])
        _d, it, idx, wpos = cands[0]
        if not self.fillet_radius:
            self.fillet_radius = 6.0              # sane default, never a popup

        from leathercad.shapes import edge_mask_snapshot, remap_stitch_edges
        sh = it.model
        edges_before = edge_mask_snapshot(sh)     # unsewn edges survive
        ep_probe = to_editable(sh)
        if (ep_probe is not None and ep_probe is not sh
                and getattr(sh, "corner_radius", 0.0) > 1e-9):
            # A rounded polygon comes across with its corners as arcs, so the
            # clicked vertex isn't a node any more: find it, and if its corner
            # is rounded, take the arc back to the sharp vertex -- the new
            # radius replaces the old one there; every other corner keeps its
            idx = _sharpen_at(ep_probe, sh.points[idx])
        endpoint = (ep_probe is not None and not ep_probe.closed
                    and idx in (0, len(ep_probe.nodes) - 1))
        if endpoint:
            # an open end: look for another open end meeting it -> weld + round
            partner = self._fillet_partner(it, idx, wpos, cands)
            if partner is not None:
                self._fillet_across(it, idx, partner, chamfer)
                return
            # ... or this path's OWN other end: the last corner of an outline
            # welded together from pieces corner by corner. Close it there.
            if self._fillet_close_self(it, chamfer):
                return
            self.statusMessage.emit(
                "Fillet: this is a loose end — bring another line's end to "
                "this point (they snap), then click their corner")
            return

        ep = ep_probe
        if ep is None:
            return
        if ep is not sh:                          # Polygon/PathShape -> editable
            self.doc.shapes[self.doc.shapes.index(sh)] = ep
            self._remove_item(it)
            it = self._add_item(ShapeItem(ep, self))
        if not chamfer and not ep.closed:
            import copy as _copy
            got = fillet_vertex(_copy.deepcopy(ep), idx, self.fillet_radius)
            if got and got < self.fillet_radius * (1 - 1e-4):
                path = self._fillet_open_path(ep)
                reach = self._reach_further([it], path[0], path[1], False,
                                            idx, got)
                if len(reach[0]) > 1:          # a continuing piece helped
                    self._finish_fillet(reach[0], reach[1], reach[2],
                                        reach[3], reach[4], chamfer, ep)
                    return
        # a piece lying in a stack keeps its leather where it lay, as a notch
        # subtracted from it does: rounding a corner moves its box
        lay = copy.deepcopy(ep) if ep.placed is not None else None
        done = (chamfer_vertex if chamfer else fillet_vertex)(
            ep, idx, self.fillet_radius)
        if done and lay is not None:
            carry_spot(lay, ep)
        if not done:
            self.statusMessage.emit(
                "That corner can't be bevelled — a chamfer needs a straight "
                "edge on both sides" if chamfer else
                "There's no corner to round there (it's an open end, or the "
                "outline already runs smoothly through that point)")
            return
        remap_stitch_edges(ep, edges_before)
        it.sync_from_model()
        if not it.isSelected():
            # a polygon just became an editable path: keep it the selection
            # so Properties doesn't go blank mid-workflow
            self.scene_obj.clearSelection()
            it.setSelected(True)
        self._fillet_done_msg(chamfer, done)
        self.documentChangedSig.emit()
        self._emit_commit()

    def _fillet_done_msg(self, chamfer: bool, used=True) -> None:
        asked = self.fillet_radius

        def mm_or_in(v, spec="g"):
            return U.fmt(v) if U.is_inches() else f"{v:{spec}} mm"
        if (not chamfer and not isinstance(used, bool)
                and abs(used - asked) > 1e-3 * max(1.0, asked)):
            self.statusMessage.emit(
                f"Filleted at {mm_or_in(used, '.2f')} — the largest that fits "
                f"this corner ({mm_or_in(asked)} needs more room along a side: "
                f"past its middle, or past the end of a piece that doesn't "
                f"continue end-to-end)")
            return
        self.statusMessage.emit(
            f"{'Chamfered' if chamfer else 'Filleted'} at "
            f"{mm_or_in(asked)} — keep clicking corners "
            "(radius / mode in the toolbar)")

    def _fillet_open_path(self, sh):
        """An OPEN shape as world-space ``(nodes, edges)`` -- straight, arc and
        bezier edges alike (arc midpoints / bezier handles carried into world
        space) -- so two pieces meeting at a corner can be welded and rounded.
        None for closed or non-path shapes."""
        if getattr(sh, "construction", False):
            return None
        t = sh.transform
        if isinstance(sh, (Polygon, PathShape)):
            if getattr(sh, "close_path", False):
                return None
            nodes = [t.apply(p) for p in sh.points]
            edges = [Edge("line") for _ in range(len(nodes) - 1)]
        elif isinstance(sh, EditablePath):
            if sh.closed:
                return None
            nodes = [t.apply(p) for p in sh.nodes]
            edges = [Edge(e.kind,
                          mid=t.apply(e.mid) if e.mid is not None else None,
                          c1=t.apply(e.c1) if e.c1 is not None else None,
                          c2=t.apply(e.c2) if e.c2 is not None else None)
                     for e in sh.edges]
        else:
            return None
        if len(nodes) < 2 or len(edges) != len(nodes) - 1:
            return None
        return nodes, edges

    def _fillet_partner(self, it, idx, wpos, cands):
        """Another shape's open END within a hair of ``wpos`` -> (item, idx)."""
        tol = max(0.75, 8.0 / max(self._zoom, 1e-6))     # snap slop, in mm
        for _d, jt, j, w in cands:
            if jt is it or jt.model.layer != it.model.layer:
                continue          # never weld a cut line into a score line
            path = self._fillet_open_path(jt.model)
            if path is None or j not in (0, len(path[0]) - 1):
                continue
            if ((w.x - wpos.x) ** 2 + (w.y - wpos.y) ** 2) ** 0.5 <= tol:
                return jt, j
        return None

    def _fillet_close_self(self, it, chamfer: bool) -> bool:
        """An open path whose two ends meet (within the weld slop) at the
        clicked corner: close it into a loop there and round that corner.
        Each fillet across two pieces welds them, so the fourth corner of a
        four-piece outline is one path's start meeting its own end -- it
        used to be refused as a loose end. False if the ends don't meet."""
        path = self._fillet_open_path(it.model)
        if path is None:
            return False
        nodes, edges = path
        tol = max(0.75, 8.0 / max(self._zoom, 1e-6))     # as _fillet_partner
        if (len(nodes) < 3 or (nodes[0] - nodes[-1]).length() > tol):
            return False
        if len(nodes) == 3 and all(e.kind == "line" for e in edges):
            return False                  # out and back along one line
        junction = Vec2((nodes[0].x + nodes[-1].x) / 2.0,
                        (nodes[0].y + nodes[-1].y) / 2.0)
        # n-1 nodes and the same n-1 edges: the last edge now closes the loop
        self._finish_fillet([it], [junction] + nodes[1:-1], edges, True, 0,
                            chamfer, it.model)
        return True

    def _fillet_across(self, it_a, idx_a, partner, chamfer: bool) -> None:
        """Weld two open paths at their meeting ends and round that corner.
        Either may hold arcs / beziers already (e.g. an earlier fillet)."""
        it_b, idx_b = partner
        a = self._fillet_open_path(it_a.model)
        b = self._fillet_open_path(it_b.model)
        if a is None or b is None:
            self.statusMessage.emit(
                "Those paths can't be welded automatically — join them with "
                "Ctrl+J first, then fillet")
            return
        nodes, edges, closed, corner = _merge_open(a, idx_a, b, idx_b)
        self._finish_fillet([it_a, it_b], nodes, edges, closed, corner,
                            chamfer, it_a.model)

    _REACH_TOL = 0.05     # mm: pieces this close end-to-end continue a side

    def _reach_further(self, items, nodes, edges, closed, corner, got):
        """A fillet came out smaller than asked because a side ran out at a
        free end. If another open piece continues from that end (end to end),
        weld it in and try again -- repeatedly, keeping a weld only if it lets
        the radius grow. Returns (items, nodes, edges, closed, corner, got)."""
        from leathercad.modify import fillet_vertex
        want = self.fillet_radius
        used_items = list(items)
        while not closed and got < want * (1 - 1e-4):
            better = None
            for end in (0, len(nodes) - 1):
                for jt in self.scene_obj.items():
                    if not isinstance(jt, ShapeItem) or jt in used_items:
                        continue
                    if jt.model.layer != items[0].model.layer:
                        continue
                    q = self._fillet_open_path(jt.model)
                    if q is None:
                        continue
                    for qi in (0, len(q[0]) - 1):
                        if (q[0][qi] - nodes[end]).length() > self._REACH_TOL:
                            continue
                        if end == len(nodes) - 1:
                            m = _merge_open((nodes, edges), end, q, qi)
                            k = corner
                        else:
                            m = _merge_open(q, qi, (nodes, edges), 0)
                            k = corner + m[3]
                        trial = _editpath_from_world(m[0], m[1], m[2],
                                                     items[0].model)
                        r = fillet_vertex(trial, k, want)
                        if r and r > got + 1e-6 and (better is None
                                                     or r > better[-1]):
                            better = (jt, m[0], m[1], m[2], k, r)
            if better is None:
                break
            jt, nodes, edges, closed, corner, got = better
            used_items.append(jt)
        return used_items, nodes, edges, closed, corner, got

    def _finish_fillet(self, items, nodes, edges, closed, corner, chamfer,
                       base) -> None:
        """Round (or bevel) ``corner`` of the world path made of ``items``'
        shapes, reaching into continuing pieces if the radius needs it, and
        replace those shapes with the one resulting path."""
        import copy
        from leathercad.modify import fillet_vertex, chamfer_vertex
        if not chamfer:
            probe = _editpath_from_world(nodes, edges, closed, base)
            got = fillet_vertex(probe, corner, self.fillet_radius)
            if got:
                items, nodes, edges, closed, corner, got = \
                    self._reach_further(items, nodes, edges, closed, corner,
                                        got)
        ep = _editpath_from_world(nodes, edges, closed, base)
        self._distribute_holes([old.model for old in items], [ep])
        for old in items:
            self.doc.remove_shape(old.model)
            self._remove_item(old)
        self.doc.add_shape(ep)
        item = self._add_item(ShapeItem(ep, self))
        done = (chamfer_vertex if chamfer else fillet_vertex)(
            ep, corner, self.fillet_radius)
        # welded from a piece that lies in a stack, it lies there still, its
        # leather where it lay (measured on the outline as it is rounded)
        keep_placement([base] + [old.model for old in items], [ep])
        item.sync_from_model()
        self.scene_obj.clearSelection()
        item.setSelected(True)
        if done:
            self._fillet_done_msg(chamfer, done)
        else:
            self.statusMessage.emit(
                "Paths welded into one, but that corner couldn't be "
                "rounded (do they meet in a straight line?)")
        self.documentChangedSig.emit()
        self._emit_commit()

    def boolean_selected(self, op: str) -> None:
        """Union / difference / intersection of the selected closed shapes.
        The BOTTOM shape (lowest z) is the subject: Subtract removes the upper
        shapes from it, Illustrator "Minus Front" style. The result keeps the
        subject's layer and stitch settings; extra rings (disjoint parts or
        cutouts left by a swallowed cutter) become their own shapes."""
        import copy as _copy
        from leathercad.boolean import combine
        from leathercad.offset import signed_area

        ordered = []
        for it in self.selected_items():
            if not isinstance(it, ShapeItem):
                continue
            pts, _c, closed = it.model.world_polyline()
            if not closed or len(pts) < 4:
                continue
            ring = pts[:-1] if (pts[0] - pts[-1]).length() < 1e-9 else pts
            ordered.append((self.doc.shapes.index(it.model), it, ring))
        if len(ordered) < 2:
            self.statusMessage.emit(
                "Select two or more CLOSED shapes for a boolean operation")
            return
        ordered.sort(key=lambda x: x[0])          # bottom-most first

        # Shapes that don't meet the subject take no part: a far cutter used
        # to be deleted anyway, a far shape unioned lost its stitching, and
        # intersecting two separate pieces deleted both. "Meet" is geometric
        # (overlap or touch), not a bounding-box test -- a small square in
        # the bay of a tilted one shares its box and nothing else.
        rings = [o[2] for o in ordered]
        met: dict = {}

        def meets(i, j):
            key = (min(i, j), max(i, j))
            if key not in met:
                met[key] = _rings_meet(rings[i], rings[j])
            return met[key]

        if op == "union":
            # a chain counts: a shape that reaches the subject through other
            # shapes is merged too
            keep = {0}
            grown = True
            while grown:
                grown = False
                for k in range(1, len(ordered)):
                    if k not in keep and any(meets(k, j) for j in keep):
                        keep.add(k)
                        grown = True
        else:
            # a cutter that never meets the subject changes nothing
            keep = {0} | {k for k in range(1, len(ordered)) if meets(0, k)}
        far = [o for k, o in enumerate(ordered) if k not in keep]
        if far:
            names = {"union": "merge", "difference": "subtract",
                     "intersection": "intersect"}
            if len(far) == len(ordered) - 1:
                self.statusMessage.emit(
                    f"Nothing to {names.get(op, op)}: the shapes don't "
                    "overlap or touch the bottom one")
                return
            ordered = [o for o in ordered if o not in far]
            self.statusMessage.emit(
                f"{len(far)} shape(s) don't touch the bottom one and were "
                "left alone")
        base = ordered[0][1].model
        result = combine(op, [ring for _i, _it, ring in ordered])
        # Which result vertices are real corners: the inputs' own corners
        # (sharp corners, a rounded corner's tangent points) wherever they
        # survive, and the new points where two outlines cross -- if the
        # outline really turns there. Facets of a flattened curve are neither.
        from leathercad.shapes import _is_real_corner
        in_pts, in_corners = {}, set()
        for k, (_i, it, ring) in enumerate(ordered):
            for p in ring:
                in_pts.setdefault((p.x, p.y), set()).add(k)
            t = it.model.transform
            for cp in it.model.local_path().corner_points:
                w = t.apply(cp)
                in_corners.add((round(w.x, 6), round(w.y, 6)))

        def on_other(p, own):
            # an input vertex lying on ANOTHER input's outline is where the two
            # meet -- a crossing that happens to land on a vertex
            for k, (_i, _it, other) in enumerate(ordered):
                if k in own:
                    continue
                if _point_polyline_dist(p, other + other[:1]) < 1e-6:
                    return True
            return False

        def corner_mask(ring):
            n = len(ring)
            out = []
            for i, p in enumerate(ring):
                if (round(p.x, 6), round(p.y, 6)) in in_corners:
                    out.append(True)
                elif (p.x, p.y) in in_pts and not on_other(p, in_pts[(p.x, p.y)]):
                    out.append(False)
                else:
                    out.append(_is_real_corner(ring[i - 1], p,
                                               ring[(i + 1) % n]))
            return out
        # Shapes that met only within the slack (a hair's gap, a corner
        # touch) may come back from combine() exactly as they went in: that
        # is nothing to do, not a result to swap in -- a union used to turn
        # them into polygons and strip one's stitching, a difference deleted
        # the cutter, an intersection deleted both.
        in_areas = sorted(abs(signed_area(r)) for _i, _it, r in ordered)
        out_areas = sorted(abs(signed_area(r)) for r in result)

        def same(xs, ys):
            return (len(xs) == len(ys)
                    and all(abs(x - y) <= 1e-6 * max(1.0, x) for x, y in zip(xs, ys)))
        names = {"union": "merge", "difference": "subtract",
                 "intersection": "intersect"}
        subject_area = [abs(signed_area(ordered[0][2]))]
        noop = (not result
                or (op == "union" and same(in_areas, out_areas))
                or (op == "difference" and same(subject_area, out_areas)))
        if noop:
            self.statusMessage.emit(
                f"Nothing to {names.get(op, op)}: the shapes only touch, so "
                "they were left as they are")
            return
        keep_stitch = _copy.deepcopy(base.stitch)
        layer, opacity = base.layer, base.opacity
        for _i, it, _r in ordered:
            self.doc.remove_shape(it.model)
            self._remove_item(it)
        result.sort(key=lambda r: -abs(signed_area(r)))
        first_item = None
        made = []
        for k, ring in enumerate(result):
            cx = sum(p.x for p in ring) / len(ring)
            cy = sum(p.y for p in ring) / len(ring)
            local = [Vec2(p.x - cx, p.y - cy) for p in ring]
            sh = Polygon(points=local, close_path=True, sharp_corners=True,
                         corner_mask=corner_mask(ring),
                         transform=Transform(x=cx, y=cy))
            copy_shape_attrs(base, sh)        # group, name, guide flag...
            sh.stitch = keep_stitch if k == 0 else None
            sh.layer, sh.opacity = layer, opacity
            made.append(sh)
        # the biggest part is the piece it was in its stack; what is cut
        # away takes no place with it, and a merged piece keeps the place
        # of whichever of its parts had one
        keep_placement([it.model for _i, it, _r in ordered] if op == "union"
                       else [base], made)
        self._distribute_holes([it.model for _i, it, _r in ordered], made)
        for k, sh in enumerate(made):
            self.doc.add_shape(sh)
            item = self._add_item(ShapeItem(sh, self))
            if k == 0:
                first_item = item
        self.scene_obj.clearSelection()
        if first_item is not None:
            first_item.setSelected(True)
        self.documentChangedSig.emit()
        self._emit_commit()
        verb = {"union": "Merged", "difference": "Subtracted",
                "intersection": "Intersected"}.get(op, op)
        self.statusMessage.emit(
            f"{verb} {len(ordered)} shapes into {len(made)}"
            + (f" (the shapes that didn't touch were left alone)" if far
               else ""))

    def add_shape(self, shape) -> ShapeItem:
        self.doc.add_shape(shape)
        item = self._add_item(ShapeItem(shape, self))
        self.scene_obj.clearSelection()
        item.setSelected(True)
        self._last_created = item
        self.documentChangedSig.emit()
        self._emit_commit()
        return item

    def add_stitch_line(self, line) -> StitchLineItem:
        self.doc.add_stitch_line(line)
        item = self._add_item(StitchLineItem(line, self))
        # select it, like any new shape -- the previous selection stayed, so
        # typing into Properties edited the wrong object
        self.scene_obj.clearSelection()
        item.setSelected(True)
        self._last_created = item
        self.documentChangedSig.emit()
        self._emit_commit()
        return item

    def selected_items(self):
        return [it for it in self.scene_obj.selectedItems()
                if isinstance(it, (ShapeItem, StitchLineItem, HoleItem,
                                   DimensionItem, TextItem))]

    def delete_selected(self) -> None:
        items = self.selected_items()
        if not items:
            return
        # Bucket the models to drop by identity, then rebuild each document
        # list in a single pass. Per-item doc.remove_*() does an ``in`` scan +
        # list.remove() -- O(N) each, so deleting M of N holes was O(M*N) (the
        # 20 s stall on a 20k-hole document).
        del_shapes, del_lines, del_holes = set(), set(), set()
        del_dims, del_texts = set(), set()
        for it in items:
            if isinstance(it, ShapeItem):
                del_shapes.add(id(it.model))
            elif isinstance(it, StitchLineItem):
                del_lines.add(id(it.line))
            elif isinstance(it, DimensionItem):
                del_dims.add(id(it.dim))
            elif isinstance(it, TextItem):
                del_texts.add(id(it.model))
            else:  # HoleItem
                del_holes.add(id(it.hole))
        if del_shapes:
            self.doc.shapes = [s for s in self.doc.shapes
                               if id(s) not in del_shapes]
        if del_lines:
            self.doc.stitch_lines = [l for l in self.doc.stitch_lines
                                     if id(l) not in del_lines]
        if del_holes:
            self.doc.holes = [h for h in self.doc.holes
                              if id(h) not in del_holes]
        if del_dims:
            self.doc.dimensions = [d for d in self.doc.dimensions
                                   if id(d) not in del_dims]
        if del_texts:
            self.doc.texts = [t for t in self.doc.texts
                              if id(t) not in del_texts]
        for it in items:
            self._remove_item(it)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()

    def duplicate_selected(self) -> None:
        """Copy the selection 8 mm down-right. A selected group comes out as a
        NEW group of its own (moves and selects together, separate from the
        original); its text labels are copied with it."""
        new_items = []
        groups = {}
        self._suppress_commit = True
        # Positioning each freshly-created item fires item_moved -> a full
        # document refresh (dimension re-anchor + total_holes scene scan); doing
        # that per item is O(N^2). Suspend it and refresh once at the end.
        self._suspend_move_refresh = True
        try:
            for it in self.selected_items():
                m = self._clone_item(it, translate=(8.0, -8.0), groups=groups)
                if m is not None:
                    new_items.append(m)
        finally:
            self._suppress_commit = False
            self._suspend_move_refresh = False
        self.scene_obj.clearSelection()
        for it in new_items:
            it.setSelected(True)
        if new_items:
            self.documentChangedSig.emit()
            self._emit_commit()

    # -- array (grid / circular duplication) ---------------------------
    def _clone_item(self, it, translate=(0.0, 0.0), pivot=None,
                    pos_angle=0.0, orient_angle=0.0, groups=None):
        """Clone one selectable item, rotating its POSITION around ``pivot`` by
        ``pos_angle`` degrees (if given), optionally rotating its ORIENTATION by
        ``orient_angle``, then translating. Fresh ids.

        ``groups`` maps an original group id to the id its copies share: pass
        one dict per COPY of the selection, so a duplicated group comes out as
        a group of its own (not ungrouped, and not merged into the original).
        Ungrouped items stay ungrouped."""
        if groups is None:
            groups = {}

        def regroup(gid):
            if gid is None:
                return None
            if gid not in groups:
                groups[gid] = _sid("group")
            return groups[gid]
        import copy
        import math
        from leathercad.geometry import Vec2
        from leathercad.shapes import _next_id as _sid
        from leathercad.holes import _next_id as _hid
        from leathercad.stitchline import _next_id as _lid

        def place(p):
            x, y = p.x, p.y
            if pivot is not None and abs(pos_angle) > 1e-12:
                a = math.radians(pos_angle)
                dx, dy = x - pivot[0], y - pivot[1]
                x = pivot[0] + dx * math.cos(a) - dy * math.sin(a)
                y = pivot[1] + dx * math.sin(a) + dy * math.cos(a)
            return Vec2(x + translate[0], y + translate[1])

        def spin(v):
            if abs(orient_angle) < 1e-12:
                return v
            a = math.radians(orient_angle)
            return Vec2(v.x * math.cos(a) - v.y * math.sin(a),
                        v.x * math.sin(a) + v.y * math.cos(a))

        def carry(t, local_centre):
            # move the part by its CENTRE (its origin can be far away -- a
            # drawn line's is the page origin, so a circular array that left
            # copies unturned stacked them all on the original), turning it
            # about that centre by orient_angle
            c0 = t.apply(local_centre)
            c1 = place(c0)
            o = spin(Vec2(t.x - c0.x, t.y - c0.y))
            t.x, t.y = c1.x + o.x, c1.y + o.y
            t.rotation += orient_angle

        if isinstance(it, ShapeItem):
            sh = copy.deepcopy(it.model)
            carry(sh.transform, Vec2(*it.pivot_center()))
            sh.shape_id = _sid("shape")
            sh.group_id = regroup(it.model.group_id)
            # another piece of the same leather, but not yet put together
            # with anything: one place in a stack is one piece's
            sh.placed = None
            self.doc.add_shape(sh)
            return self._add_item(ShapeItem(sh, self))
        if isinstance(it, HoleItem):
            lh = copy.deepcopy(it.hole)
            lh.point = place(lh.point)
            lh.tangent = spin(lh.tangent)
            lh.hole_id = _hid()
            lh.group_id = regroup(it.hole.group_id)
            self.doc.holes.append(lh)
            return self._add_item(HoleItem(lh, self))
        if isinstance(it, StitchLineItem):
            it._bake_move()                  # copy it from where it's drawn
            sl = copy.deepcopy(it.line)
            sl.points = [place(p) for p in sl.points]
            sl.line_id = _lid()
            sl.group_id = regroup(it.line.group_id)
            self.doc.add_stitch_line(sl)
            return self._add_item(StitchLineItem(sl, self))
        if isinstance(it, TextItem):     # lettering (e.g. a group's label)
            tx = copy.deepcopy(it.model)
            carry(tx.transform, Vec2(*it.pivot_center()))
            tx.text_id = _sid("text")
            tx.group_id = regroup(it.model.group_id)
            self.doc.texts.append(tx)
            return self._add_item(TextItem(tx, self))
        return None

    def array_grid(self, rows: int, cols: int, dx: float, dy: float) -> None:
        """Duplicate the selection into a rows x cols grid (the original stays
        at cell 0,0); dx / dy are the world spacings in mm."""
        sel = list(self.selected_items())
        if not sel or rows < 1 or cols < 1:
            return
        made = []
        self._suppress_commit = True
        for r in range(rows):
            for cc in range(cols):
                if r == 0 and cc == 0:
                    continue
                groups = {}                   # each cell's copy: own groups
                for it in sel:
                    m = self._clone_item(it, translate=(cc * dx, r * dy),
                                         groups=groups)
                    if m:
                        made.append(m)
        self._suppress_commit = False
        self._finish_array(made)

    def array_circular(self, count: int, cx: float, cy: float,
                       total_deg: float = 360.0, rotate_items: bool = True) -> None:
        """Duplicate the selection ``count`` times around (cx, cy). A full 360°
        spreads ``count`` copies evenly; a partial arc spans the copies across
        ``total_deg``. ``rotate_items`` also spins each copy to face out."""
        sel = list(self.selected_items())
        if not sel or count < 2:
            return
        full = abs(total_deg % 360.0) < 1e-6 and abs(total_deg) > 1e-6
        step = total_deg / count if full else total_deg / (count - 1)
        made = []
        self._suppress_commit = True
        for k in range(1, count):
            ang = step * k
            groups = {}                       # each copy: its own groups
            for it in sel:
                m = self._clone_item(it, pivot=(cx, cy), pos_angle=ang,
                                     orient_angle=ang if rotate_items else 0.0,
                                     groups=groups)
                if m:
                    made.append(m)
        self._suppress_commit = False
        self._finish_array(made)

    def _finish_array(self, made) -> None:
        self.scene_obj.clearSelection()
        for m in made:
            m.setSelected(True)
        if made:
            self.documentChangedSig.emit()
            self._emit_commit()

    def selection_size(self):
        """(width, height) of the current selection's model bounds -- what
        an array's default spacing is built from."""
        b = self._unit_bounds([it for it in self.selected_items() if _alive(it)])
        if b is None:
            return 0.0, 0.0
        return max(0.0, b[2] - b[0]), max(0.0, b[3] - b[1])

    def selection_center(self):
        """World centroid of the current selection's bounding box (array pivot
        default)."""
        items = self.selected_items()
        xs, ys = [], []
        for it in items:
            if isinstance(it, ShapeItem):
                x0, y0, x1, y1 = it.model.bounds()
                xs += [x0, x1]
                ys += [y0, y1]
            elif isinstance(it, HoleItem):
                xs.append(it.hole.point.x)
                ys.append(it.hole.point.y)
            elif isinstance(it, StitchLineItem):
                xs += [p.x for p in it.line.points]
                ys += [p.y for p in it.line.points]
        if not xs:
            return 0.0, 0.0
        return 0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys))

    def _ask_offset_distance(self):
        from .prompts import ask_length
        return ask_length(
            self, "Offset / seam allowance", "Distance", 3.0, -100.0, 100.0, 2,
            hint="Positive = outward (a seam allowance), negative = inward.")

    def offset_selected(self, dist: float) -> None:
        """Offset each selected shape's outline by ``dist`` mm (>0 outward / seam
        allowance, <0 inward) as a NEW shape on the same layer. Circles and
        (rounded) rectangles stay parametric; other outlines become polygons."""
        from leathercad.offset import offset_shape
        if abs(dist) < 1e-9:
            return
        made = []
        self._suppress_commit = True
        for it in self._shape_items():
            sh = offset_shape(it.model, dist)
            if sh is None:
                continue
            self.doc.add_shape(sh)
            made.append(self._add_item(ShapeItem(sh, self)))
        self._suppress_commit = False
        self.scene_obj.clearSelection()
        for m in made:
            m.setSelected(True)
        if made:
            self.documentChangedSig.emit()
            self._emit_commit()

    # -- interactive Offset tool ----------------------------------------
    _OFFSET_HINT = ("Offset: move the cursor inside / outside · click to "
                    "place · or type the distance and press Enter · Esc "
                    "cancels")

    def _arm_offset(self, p: Vec2) -> None:
        """First click of the Offset tool: pick the shape under the cursor and
        start the live inside/outside preview."""
        vp = self.mapFromScene(QPointF(p.x, p.y))
        target = None
        for it in self.items(vp):
            if isinstance(it, ShapeItem):
                target = it
                break
        if target is None:
            self.statusMessage.emit("Offset: click a shape's outline")
            return
        wpts, _corners, closed = target.model.world_polyline()
        if len(wpts) < 2:
            return
        self._offset_item = target
        self._offset_pts = [Vec2(q.x, q.y) for q in wpts]
        self._offset_closed = closed
        self._update_offset_preview(p)

    def _signed_offset_dist(self, p: Vec2) -> float:
        """Distance from ``p`` to the armed outline; sign picks the side
        (>0 outward / right of travel, <0 inward / left)."""
        from leathercad.geometry import point_in_polygon
        pts = self._offset_pts
        best_d2, best_i, best_t = float("inf"), 0, 0.0
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            dx, dy = b.x - a.x, b.y - a.y
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 < 1e-12 else max(0.0, min(1.0, ((p.x - a.x) * dx
                                                          + (p.y - a.y) * dy) / L2))
            qx, qy = a.x + t * dx, a.y + t * dy
            d2 = (p.x - qx) ** 2 + (p.y - qy) ** 2
            if d2 < best_d2:
                best_d2, best_i, best_t = d2, i, t
        dist = best_d2 ** 0.5
        if self._offset_closed:
            return -dist if point_in_polygon(p, pts) else dist
        a, b = pts[best_i], pts[best_i + 1]
        cross = (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x)
        return -dist if cross > 0 else dist    # right of travel = positive

    def _update_offset_preview(self, p: Vec2) -> None:
        from leathercad.offset import offset_closed, offset_open
        dist = self._signed_offset_dist(p)
        if self.snap_to_grid and self.snap_grid > 0:      # honour grid steps
            dist = round(dist / self.snap_grid) * self.snap_grid
        if self._vb_active():
            self._vb.set_live("dist", abs(dist))
            typed = self._vb_value("dist")
            if typed is not None:
                # a typed distance, on the side the mouse is
                dist = math.copysign(abs(typed), dist if dist else 1.0)
        self._offset_dist = dist
        out = (offset_closed(self._offset_pts, dist) if self._offset_closed
               else offset_open(self._offset_pts, dist))
        path = QPainterPath()
        if len(out) >= 2:
            path.moveTo(out[0].x, out[0].y)
            for q in out[1:]:
                path.lineTo(q.x, q.y)
        # Recreate if the C++ item was freed underneath us (e.g. a rebuild /
        # scene.clear() while an offset was mid-flight) -- a dead wrapper is not
        # None, so the plain ``is None`` check would sail past into a crash.
        if self._offset_preview is None or not _alive(self._offset_preview):
            self._offset_preview = QGraphicsPathItem()
            pen = QPen(QColor(30, 140, 255), 0, Qt.DashLine)
            pen.setCosmetic(True)
            self._offset_preview.setPen(pen)
            self._offset_preview.setZValue(997)
            self.scene_obj.addItem(self._offset_preview)
        self._offset_preview.setPath(path)
        if self._offset_closed:
            side = "outward" if dist > 0 else "inward"
        else:
            side = "to the right of travel" if dist > 0 else "to the left of travel"
        what = ("another guide" if getattr(self._offset_item.model, "construction",
                                           False) else "a copy")
        self.statusMessage.emit(
            f"Offset {U.fmt(abs(dist))} {side} · click to place {what} · "
            f"Enter = type an exact distance · Esc cancels")

    def _commit_offset(self, dist: Optional[float] = None) -> None:
        from leathercad.offset import offset_shape
        it = self._offset_item
        d = self._offset_dist if dist is None else dist
        self._cancel_offset()
        if it is None or not _alive(it) or abs(d) < 1e-9:
            return
        sh = offset_shape(it.model, d)
        if sh is None:
            self.statusMessage.emit(
                "Offset: too far inward — the shape would collapse")
            return
        self.doc.add_shape(sh)
        new_item = self._add_item(ShapeItem(sh, self))
        self.scene_obj.clearSelection()
        new_item.setSelected(True)
        self.documentChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit(self._OFFSET_HINT)

    def _cancel_offset(self) -> None:
        if self._offset_preview is not None:
            self.scene_obj.removeItem(self._offset_preview)
            self._offset_preview = None
        self._offset_item = None
        self._offset_pts = []
        self._offset_dist = 0.0

    # -- generated parts: insert centred in the view ---------------------
    def insert_generated(self, shapes=(), stitch_lines=(),
                         group: bool = False) -> None:
        """Add generated model objects, centred on the current view, selected
        and committed as one undo step. ``group=True`` welds them into a
        move-group (e.g. a zip window + its stitch ring travel together)."""
        from leathercad.shapes import _next_id as _nid
        xs, ys = [], []
        for sh in shapes:
            b = sh.bounds()
            xs += [b[0], b[2]]
            ys += [b[1], b[3]]
        for sl in stitch_lines:
            xs += [p.x for p in sl.points]
            ys += [p.y for p in sl.points]
        if not xs:
            return
        target = self.mapToScene(self.viewport().rect().center())
        dx = target.x() - 0.5 * (min(xs) + max(xs))
        dy = target.y() - 0.5 * (min(ys) + max(ys))
        gid = (_nid("group")
               if group and len(shapes) + len(stitch_lines) > 1 else None)
        made = []
        self._suppress_commit = True
        for sh in shapes:
            sh.transform.x += dx
            sh.transform.y += dy
            if gid:
                sh.group_id = gid
            self.doc.add_shape(sh)
            made.append(self._add_item(ShapeItem(sh, self)))
        for sl in stitch_lines:
            sl.points = [Vec2(p.x + dx, p.y + dy) for p in sl.points]
            sl.corner_points = [Vec2(p.x + dx, p.y + dy)
                                for p in sl.corner_points]
            if gid:
                sl.group_id = gid
            self.doc.add_stitch_line(sl)
            made.append(self._add_item(StitchLineItem(sl, self)))
        self._suppress_commit = False
        self.scene_obj.clearSelection()
        for m in made:
            m.setSelected(True)
        self.documentChangedSig.emit()
        self._emit_commit()

    # -- user parameters: re-drive bound fields --------------------------
    def apply_param_bindings(self) -> list:
        """Re-evaluate every parameter-bound shape field (Document.bindings)
        against the current parameter values and push the results into the
        models. Returns a list of human-readable problems (bad expressions);
        an empty list means everything applied cleanly."""
        from leathercad.expr import evaluate
        doc = self.doc
        if not doc.bindings:
            return []
        try:
            vals = doc.param_values()
        except ValueError as e:
            return [str(e)]
        by_id = {sh.shape_id: sh for sh in doc.shapes}
        errors, changed = [], False
        for key, expr in list(doc.bindings.items()):
            sid, _, field = key.rpartition(":")
            sh = by_id.get(sid)
            if sh is None:                       # shape was deleted
                doc.bindings.pop(key, None)
                continue
            try:
                v = float(evaluate(expr, vals))
            except Exception as e:
                errors.append(f"{sh.name or sid} · {field} = {expr}: {e}")
                continue
            if self._set_bound_field(sh, field, v):
                changed = True
        if changed:
            self.rebuild()
            self.documentChangedSig.emit()
        return errors

    @staticmethod
    def _set_bound_field(sh, field: str, v: float) -> bool:
        t = sh.transform
        if field == "x":
            t.x = v
        elif field == "y":
            t.y = v
        elif field == "rot":
            t.rotation = v
        elif field in ("w", "h") and hasattr(sh, "width"):
            from leathercad.shapes import is_slot
            slot = is_slot(sh)
            setattr(sh, "width" if field == "w" else "height", v)
            if slot:                         # a slot keeps its round ends
                sh.corner_radius = min(sh.width, sh.height) / 2.0
        elif field == "corner" and hasattr(sh, "corner_radius"):
            sh.corner_radius = v
        elif field == "rx" and hasattr(sh, "rx"):
            sh.rx = v
            if isinstance(sh, Circle):          # a circle has ONE radius
                sh.ry = v
        elif field == "ry" and hasattr(sh, "ry"):
            sh.ry = v
        elif field == "d" and isinstance(sh, Circle):   # a circle's diameter
            sh.rx = sh.ry = v / 2.0
        elif field == "pitch" and sh.stitch is not None:
            sh.stitch.pitch_mm = v
        elif field == "inset" and sh.stitch is not None:
            sh.stitch.inset = v
        elif field in ("len", "ang"):           # a line: its first end stays
            from leathercad.shapes import set_straight_line
            return set_straight_line(sh, **({"length": v} if field == "len"
                                            else {"angle_deg": v}))
        else:
            return False
        return True

    # -- nesting: pack pieces onto a leather sheet ----------------------
    # -- nesting ----------------------------------------------------------
    # gap kept on top of the one asked for: outlines are flattened curves, so
    # the true curves could sit a hair inside the gap
    _NEST_SLACK = 0.05

    def _nest_candidates(self):
        """The pieces a nest packs: the selected shapes, else every shape
        (never guides)."""
        cand = [it for it in self._shape_items()
                if not getattr(it.model, "construction", False)]
        if not cand:
            cand = [it for it in self.scene_obj.items()
                    if isinstance(it, ShapeItem)
                    and not getattr(it.model, "construction", False)]
        return cand

    def _nest_sheet_shape(self):
        """The sheet an earlier nest drew (a construction rectangle called
        "Sheet"), the latest one, or None."""
        from leathercad.nesting import drawn_sheet
        return drawn_sheet(self.doc)

    def _nest_plan(self, cand, sheet_w, sheet_h, *, margin, spacing,
                   allow_rotate, progress=None, smallest=False, keep=True,
                   budget=None):
        """Group ``cand`` as pieces (a move-group is one; a slot, the loose
        holes, seams, lettering and fold lines on a piece go with it) and
        lay them out many ways, keeping the best -- moving nothing yet.

        The sheet is the one an earlier nest drew, if there is one, else it
        sits at the min corner of what's being nested. Pieces not being
        nested that lie on it stay where they are, and nothing is laid on
        them. On an earlier sheet, with ``keep``, the pieces being nested
        that are already on it stay put too and only the rest are fitted
        round them -- a piece dragged off goes back into a gap instead of
        the whole sheet being redone -- unless that leaves some out and
        laying the whole lot out afresh gets more on. ``smallest`` finds the
        smallest sheet that takes every piece instead, ``sheet_w`` x
        ``sheet_h`` at most.

        ``budget``: seconds of trying (None: the default for the mode; 0:
        every try, whatever it takes). Returns a dict -- groups, placements,
        unplaced, sheet (x, y, w, h), kept (groups left where they are),
        tries, cover (the share of the sheet the pieces on it take up),
        existing (the earlier sheet), redone (laid out afresh, the pieces on
        the sheet moved after all) -- or None when there's nothing to
        pack."""
        from leathercad.nesting import (NestPiece, cell_for_gap, group_pieces,
                                        leather_area, nest_best, nest_smallest,
                                        sheet_packer)
        from leathercad.pieces import closes, on_cut_layer
        cut_test = on_cut_layer(self.doc)
        groups, _left = group_pieces(
            [it.model for it in cand], self.doc.holes, self.doc.stitch_lines,
            getattr(self.doc, "texts", []), is_cut=cut_test)
        if not groups:
            return None
        existing = self._nest_sheet_shape()
        if existing is not None:
            b = existing.bounds()
            sx, sy = b[0], b[1]
        else:
            sx = min(g.bbox[0] for g in groups)
            sy = min(g.bbox[1] for g in groups)
        gap = spacing + self._NEST_SLACK
        cell = cell_for_gap(gap)
        rect = (sx, sy, sx + sheet_w, sy + sheet_h)
        if budget is None:
            budget = 2.5 if smallest else 1.5
        budget = budget or None

        def meets(b, r):
            return b[0] < r[2] and r[0] < b[2] and b[1] < r[3] and r[1] < b[3]

        # what isn't being nested but lies on the sheet: nothing lands on it
        others = []
        cand_ids = {id(it.model) for it in cand}
        for sh in self.doc.shapes:
            if getattr(sh, "construction", False) or id(sh) in cand_ids:
                continue
            if meets(sh.bounds(), rect):
                pts, _c, closed = sh.world_polyline()
                pts = [Vec2(p.x, p.y) for p in pts]
                closed = bool(closed) or (cut_test(sh) and closes(pts))
                others.append((pts, closed))
        kept = []
        if keep and existing is not None and not smallest:
            probe = sheet_packer(sheet_w, sheet_h, margin=margin, spacing=gap,
                                 cell=cell, sheet_x=sx, sheet_y=sy)
            probe.block_outlines(others)
            room = (sx + margin - 0.5, sy + margin - 0.5,
                    sx + sheet_w - margin + 0.5, sy + sheet_h - margin + 0.5)

            def biggest(k):
                b = groups[k].bbox
                return -(b[2] - b[0]) * (b[3] - b[1])
            for i in sorted(range(len(groups)), key=biggest):
                b = groups[i].bbox
                if not (b[0] >= room[0] and b[1] >= room[1]
                        and b[2] <= room[2] and b[3] <= room[3]):
                    continue
                if probe.collides(groups[i].outlines):
                    continue              # on top of another: it moves
                kept.append(i)
                probe.block_outlines(groups[i].outlines)

        every = [NestPiece(key=i, outlines=g.outlines, allow_rotate=allow_rotate)
                 for i, g in enumerate(groups)]
        masks: dict = {}                  # each piece rasterised once
        redone = False
        if smallest:
            res = nest_smallest(every, margin=margin, spacing=gap, cell=cell,
                                sheet_x=sx, sheet_y=sy, max_w=sheet_w,
                                max_h=sheet_h, obstacles=others, budget=budget,
                                progress=progress)
            tries = res.tries
            sheet = res.sheet
        else:
            kept_set = set(kept)
            loose = [p for p in every if p.key not in kept_set]
            stay = others + [o for i in kept for o in groups[i].outlines]
            res = nest_best(loose, sheet_w, sheet_h, margin=margin,
                            spacing=gap, cell=cell, sheet_x=sx, sheet_y=sy,
                            obstacles=stay, budget=budget, progress=progress,
                            mask_cache=masks)
            tries = res.tries
            if kept and res.unplaced:
                # the gaps round the pieces left where they were don't take
                # every piece: lay the lot out afresh, and take that when it
                # gets more on
                fresh = nest_best(every, sheet_w, sheet_h, margin=margin,
                                  spacing=gap, cell=cell, sheet_x=sx,
                                  sheet_y=sy, obstacles=others, budget=budget,
                                  progress=progress, mask_cache=masks)
                tries += fresh.tries
                if len(fresh.placements) > len(res.placements) + len(kept):
                    res, kept, redone = fresh, [], True
            sheet = (sx, sy, sheet_w, sheet_h)
        on_sheet = kept + [pl.key for pl in res.placements]
        area = sheet[2] * sheet[3]
        leather = sum(leather_area(groups[i].outlines) for i in on_sheet)
        final = (sheet[0], sheet[1], sheet[0] + sheet[2], sheet[1] + sheet[3])

        def box(pts):
            return (min(p.x for p in pts), min(p.y for p in pts),
                    max(p.x for p in pts), max(p.y for p in pts))
        also = [o for o in others if o[0] and meets(box(o[0]), final)]
        if also:
            leather += leather_area(also)
        cover = leather / area if area > 0 else 0.0
        return {"groups": groups, "placements": res.placements,
                "unplaced": res.unplaced, "sheet": sheet, "kept": kept,
                "tries": tries, "cover": min(1.0, cover),
                "existing": existing, "redone": redone}

    def _nest_move(self, groups, placements, cand) -> None:
        """Move every member of every placed group as a rigid unit -- models
        first, then their scene items, re-positioned in place (a rebuild of
        the whole scene took ~25 s after a big nest): a shifted piece is
        just moved, a turned one re-oriented (its stitching is a cache hit),
        and the riders re-read their moved models."""
        item_of = {id(it.model): it for it in cand}
        turned, rider_ids, moved = set(), set(), []

        def turn(t, pl):
            t.rotation = ((t.rotation + pl.degrees + 180) % 360) - 180
        for pl in placements:
            g = groups[pl.key]
            for sh in g.shapes:
                t = sh.transform
                p = pl.apply(Vec2(t.x, t.y))
                t.x, t.y = p.x, p.y
                if pl.turns:
                    turn(t, pl)
                    turned.add(id(sh))
                it = item_of.get(id(sh))
                if it is not None:
                    moved.append(it)
            for tx in g.texts:
                t = tx.transform
                p = pl.apply(Vec2(t.x, t.y))
                t.x, t.y = p.x, p.y
                if pl.turns:
                    turn(t, pl)
            for h in g.holes:
                h.point = pl.apply(h.point)
                h.tangent = pl.turn(h.tangent)
            for sl in g.seams:
                sl.points = [pl.apply(q) for q in sl.points]
                sl.corner_points = [pl.apply(q) for q in sl.corner_points]
            rider_ids.update(id(x) for x in g.riders())
        self._sync_moved(moved, turned, rider_ids)

    def _sync_moved(self, items, turned, rider_ids) -> None:
        self._suspend_move_refresh = True
        try:
            for it in items:
                if not _alive(it):
                    continue
                if id(it.model) in turned:
                    it.sync_from_model()
                else:
                    t = it.model.transform
                    it.setPos(t.x, t.y)
            if rider_ids:
                for it in list(self._live):
                    m = self._item_model(it)
                    if m is not None and id(m) in rider_ids and _alive(it):
                        it.sync_from_model()
        finally:
            self._suspend_move_refresh = False
        self._move_refresh()

    @staticmethod
    def _nest_names(groups, keys, most=6) -> str:
        names = [groups[k].shapes[0].name or f"piece {k + 1}" for k in keys]
        if len(names) > most:
            names = names[:most] + [f"{len(names) - most} more"]
        return ", ".join(names)

    def _nest_report(self, plan, spacing, allow_rotate, smallest=False) -> str:
        groups, placements = plan["groups"], plan["placements"]
        kept, unplaced = plan["kept"], plan["unplaced"]
        _sx, _sy, sw, sh = plan["sheet"]
        n = len(groups)
        s = "s" if n != 1 else ""
        placed = len(placements) + len(kept)
        size = f"{U.fmt_num(sw)} × {U.fmt(sh)}"
        if smallest and not unplaced:
            head = f"Smallest sheet found: {size} — all {n} piece{s} on it."
        else:
            head = f"Placed {placed} of {n} piece{s} on the {size} sheet"
            head += (f" ({len(kept)} left where they were)." if kept else ".")
        lines = [head]
        if plan.get("redone"):
            lines.append("Laid out afresh: the gaps round the pieces already "
                         "on the sheet couldn't take them all.")
        if placements:
            lines.append(f"Best of {plan['tries']} layouts tried; the pieces "
                         f"take up {plan['cover']:.0%} of the sheet, "
                         f"{U.fmt(spacing)} apart.")
        if unplaced:
            lines.append("Didn't fit: " + self._nest_names(groups, unplaced)
                         + ".")
        turned = [pl for pl in placements if pl.turns]
        if allow_rotate and turned:
            shown = turned[:6]
            what = ", ".join(
                f"{groups[pl.key].shapes[0].name or f'piece {pl.key + 1}'} "
                f"{pl.degrees}°" for pl in shown)
            if len(turned) > len(shown):
                what += f", {len(turned) - len(shown)} more"
            lines.append(f"Turned: {what} — check grain direction before "
                         "cutting.")
        return "\n".join(lines)

    def _nest_nothing(self, plan, spacing, allow_rotate, smallest) -> str:
        """Nothing placed: say what didn't fit, and why it might not."""
        groups = plan["groups"]
        what = self._nest_names(groups, plan["unplaced"]) or "the pieces"
        if smallest:
            return (f"No sheet up to the size given takes {what} — try a "
                    "bigger one, a smaller margin, or allow rotation.")
        return (f"There's no room on the sheet for {what} — try a bigger "
                "sheet, a smaller margin or gap, or allow rotation.")

    def _add_sheet(self, sx, sy, sheet_w, sheet_h, existing=None) -> None:
        """The sheet itself, as a construction rectangle -- the earlier one
        moved and resized, when the nest went onto it."""
        from leathercad.shapes import Rectangle as _Rect
        if existing is not None and existing in self.doc.shapes:
            existing.width, existing.height = sheet_w, sheet_h
            existing.transform.x = sx + sheet_w / 2.0
            existing.transform.y = sy + sheet_h / 2.0
            for it in self._live:
                if getattr(it, "model", None) is existing and _alive(it):
                    it.sync_from_model()
            return
        sheet = _Rect(name="Sheet", width=sheet_w, height=sheet_h,
                      transform=Transform(x=sx + sheet_w / 2.0,
                                          y=sy + sheet_h / 2.0),
                      layer="Cut")
        sheet.construction = True
        self.doc.add_shape(sheet)
        self._add_item(ShapeItem(sheet, self))

    def nest_selected(self, sheet_w: float, sheet_h: float, *,
                      margin: float = 5.0, spacing: float = 3.0,
                      allow_rotate: bool = True, progress=None,
                      smallest: bool = False, keep: bool = True,
                      budget=None) -> str:
        """Pack the selected shapes (or ALL shapes if nothing is selected)
        onto a sheet_w x sheet_h mm sheet, using their real outlines, trying
        many layouts and keeping the best (see _nest_plan). Anything on a
        piece (slots, hardware holes, loose stitch holes, seams, lettering,
        fold lines) rides along; pieces are never kept together -- not when
        they overlap, nor when they share a move-group (see group_pieces).
        Draws the sheet as a construction rectangle and returns a report.

        ``progress(done, total)`` counts the layouts tried; returning False
        cancels, and nothing is moved."""
        from leathercad.nesting import NestCancelled
        cand = self._nest_candidates()
        if not cand:
            return "Nothing to nest — draw or select some pieces first."
        try:
            plan = self._nest_plan(cand, sheet_w, sheet_h, margin=margin,
                                   spacing=spacing, allow_rotate=allow_rotate,
                                   progress=progress, smallest=smallest,
                                   keep=keep, budget=budget)
        except NestCancelled:
            return "Nesting cancelled — nothing was moved."
        if plan is None:
            return "Nothing to nest — draw or select some pieces first."
        if not plan["placements"] and not plan["kept"]:
            return self._nest_nothing(plan, spacing, allow_rotate, smallest)
        self._nest_move(plan["groups"], plan["placements"], cand)
        self._add_sheet(*plan["sheet"], existing=plan["existing"])
        self.documentChangedSig.emit()
        self._emit_commit()
        return self._nest_report(plan, spacing, allow_rotate, smallest)

    # -- nesting with a preview: the pieces move for a look, then stay or go
    # back. The first preview notes where everything was; every later one
    # starts again from there, so changing the sheet never compounds.
    def nest_preview(self, sheet_w: float, sheet_h: float, *,
                     margin: float = 5.0, spacing: float = 8.0,
                     allow_rotate: bool = True, smallest: bool = False,
                     keep: bool = True, budget=None, progress=None) -> str:
        """Lay the pieces out on the sheet on screen, as ``nest_selected``
        would, without making it an edit yet: ``nest_apply`` keeps it (one
        undo step), ``nest_cancel`` puts every piece back. Returns the
        report. ``progress(done, total)`` counts the layouts tried."""
        pv = getattr(self, "_nest_pv", None)
        if pv is None:
            cand = self._nest_candidates()
            if not cand:
                return "Nothing to nest — draw or select some pieces first."
            pv = self._nest_pv = {"cand": cand, "snap": self._nest_snapshot(),
                                  "sheet": None, "args": None}
        else:
            self._nest_restore()
        plan = self._nest_plan(pv["cand"], sheet_w, sheet_h, margin=margin,
                               spacing=spacing, allow_rotate=allow_rotate,
                               smallest=smallest, keep=keep, budget=budget,
                               progress=progress)
        pv["args"] = None
        if plan is None:
            return "Nothing to nest — draw or select some pieces first."
        self._suppress_commit = True
        try:
            self._nest_move(plan["groups"], plan["placements"], pv["cand"])
        finally:
            self._suppress_commit = False
        sx, sy, sw, sh = plan["sheet"]
        if sw > 0 and sh > 0:
            self._show_nest_sheet(sx, sy, sw, sh)
            pv["args"] = (sx, sy, sw, sh, plan["existing"])
        if not plan["placements"] and not plan["kept"]:
            return self._nest_nothing(plan, spacing, allow_rotate, smallest)
        return self._nest_report(plan, spacing, allow_rotate, smallest)

    def nest_previewing(self) -> bool:
        return getattr(self, "_nest_pv", None) is not None

    def nest_preview_rect(self):
        """The sheet and every piece being nested, as one scene rectangle
        (to frame the preview), or None."""
        pv = getattr(self, "_nest_pv", None)
        if pv is None:
            return None
        rect = QRectF()
        sheet = getattr(self, "_nest_sheet_item", None)
        if sheet is not None and _alive(sheet):
            rect = sheet.rect()
        for it in pv["cand"]:
            if _alive(it):
                rect = rect.united(it.mapRectToScene(it.content_rect()))
        return None if rect.isNull() else rect

    def nest_apply(self) -> bool:
        """Keep the previewed layout: the sheet is drawn as a construction
        rectangle and the whole nest is one undo step."""
        pv = getattr(self, "_nest_pv", None)
        if pv is None:
            return False
        self._hide_nest_sheet()
        self._nest_pv = None
        if pv["args"] is None:
            return False
        sx, sy, sw, sh, existing = pv["args"]
        self._add_sheet(sx, sy, sw, sh, existing=existing)
        self.documentChangedSig.emit()
        self._emit_commit()
        return True

    def nest_cancel(self) -> None:
        """Put every piece back where it was before the preview."""
        if getattr(self, "_nest_pv", None) is None:
            return
        self._nest_restore()
        self._hide_nest_sheet()
        self._nest_pv = None

    def _nest_snapshot(self):
        """Where everything a nest can move is now."""
        d = self.doc
        return {"shapes": [(sh, sh.transform.x, sh.transform.y,
                            sh.transform.rotation) for sh in d.shapes],
                "holes": [(h, h.point, h.tangent) for h in d.holes],
                "seams": [(sl, list(sl.points), list(sl.corner_points))
                          for sl in d.stitch_lines],
                "texts": [(tx, tx.transform.x, tx.transform.y,
                           tx.transform.rotation)
                          for tx in getattr(d, "texts", [])]}

    def _nest_restore(self) -> None:
        pv = getattr(self, "_nest_pv", None)
        if pv is None:
            return
        snap = pv["snap"]
        turned, moved_ids, riders = set(), set(), set()
        for sh, x, y, rot in snap["shapes"]:
            t = sh.transform
            if (t.x, t.y, t.rotation) != (x, y, rot):
                if t.rotation != rot:
                    turned.add(id(sh))
                t.x, t.y, t.rotation = x, y, rot
                moved_ids.add(id(sh))
        for h, pt, tg in snap["holes"]:
            if h.point is not pt or h.tangent is not tg:
                h.point, h.tangent = pt, tg
                riders.add(id(h))
        for sl, pts, corners in snap["seams"]:
            if sl.points != pts:
                sl.points, sl.corner_points = list(pts), list(corners)
                riders.add(id(sl))
        for tx, x, y, rot in snap["texts"]:
            t = tx.transform
            if (t.x, t.y, t.rotation) != (x, y, rot):
                t.x, t.y, t.rotation = x, y, rot
                riders.add(id(tx))
        items = [it for it in pv["cand"]
                 if _alive(it) and id(it.model) in moved_ids]
        self._suppress_commit = True
        try:
            self._sync_moved(items, turned, riders)
        finally:
            self._suppress_commit = False

    def _show_nest_sheet(self, sx, sy, w, h) -> None:
        it = getattr(self, "_nest_sheet_item", None)
        if it is None or not _alive(it):
            it = QGraphicsRectItem()
            pen = QPen(QColor(255, 130, 0), 1.5, Qt.DashLine)
            pen.setCosmetic(True)
            it.setPen(pen)
            it.setBrush(QColor(255, 160, 40, 18))
            it.setZValue(-50)
            self.scene_obj.addItem(it)
            self._nest_sheet_item = it
        it.setRect(QRectF(sx, sy, w, h))
        it.setVisible(True)

    def _hide_nest_sheet(self) -> None:
        it = getattr(self, "_nest_sheet_item", None)
        if it is not None and _alive(it):
            self.scene_obj.removeItem(it)
        self._nest_sheet_item = None

    def fit_rect(self, rect: QRectF, pad: float = 15.0) -> None:
        """Zoom and centre the view on the scene rectangle ``rect``."""
        rect = rect.adjusted(-pad, -pad, pad, pad)
        vw = max(1, self.viewport().width())
        vh = max(1, self.viewport().height())
        self._zoom = max(self.ZOOM_MIN, min(self.ZOOM_MAX,
                                            min(vw / max(rect.width(), 1e-6),
                                                vh / max(rect.height(), 1e-6))))
        self._apply_zoom()
        self.centerOn(rect.center())

    def make_back_piece_selected(self) -> None:
        """Duplicate each selected shape as its mirror image -- the matching
        back piece you laser from the reverse side. The mirror keeps every hole
        registered with the front hole-for-hole, so the two pieces stitch
        together back-to-back. The copy is placed just to the right."""
        import copy
        from leathercad.shapes import _next_id
        from leathercad.holes import _next_id as _next_hole_id
        new_items = []
        self._suppress_commit = True
        for it in self._shape_items():
            sh = copy.deepcopy(it.model)
            sh.transform.mirror_x = not sh.transform.mirror_x
            # place the mirrored copy flush to the right of the original
            o_minx, o_miny, o_maxx, o_maxy = it.model.bounds()
            m_minx, _, _, _ = sh.bounds()
            sh.transform.x += (o_maxx + 20.0) - m_minx
            sh.shape_id = _next_id("shape")
            sh.group_id = None
            sh.placed = None        # a new piece: in no stack yet
            if sh.name:
                sh.name = sh.name + " (back)"
            new_items.append(self.add_shape(sh))
            # Mirror any LOOSE holes that live inside this shape too, registered
            # to the mirrored copy (baked holes already ride with the shape).
            ot, mt = it.model.transform, sh.transform
            poly = [Vec2(p.x, p.y) for p in it.model.world_polyline()[0]]
            for h in list(self.doc.holes):
                if len(poly) >= 3 and not _point_in_poly(h.point, poly):
                    continue
                if len(poly) < 3:
                    continue
                local = ot.inverse_apply(h.point)
                ltan = ot.inverse_apply_dir(h.tangent)
                nh = copy.deepcopy(h)
                nh.hole_id = _next_hole_id()
                nh.group_id = None
                nh.point = mt.apply(local)
                nh.tangent = mt.apply_dir(ltan)
                # the mirror reverses the slant sense of a slit/diamond hole
                nh.slit_angle = -nh.slit_angle
                self.doc.holes.append(nh)
                new_items.append(self._add_item(HoleItem(nh, self)))
        self._suppress_commit = False
        self.scene_obj.clearSelection()
        for it in new_items:
            it.setSelected(True)
        if new_items:
            self._emit_commit()

    def _emit_commit(self) -> None:
        if not self._suppress_commit:
            if self._move_refresh_pending:
                # the trailing coalesced refresh: run it now, so the snapshot
                # about to be taken holds the dimensions where they ended up
                self._flush_move_refresh()
            for it in self._moved_items:
                if _alive(it):
                    # a device-cached item moved by a fraction of a pixel is
                    # blitted at its old sub-pixel phase: repaint it in place
                    it.update()
            self._refresh_keepout_dependents()
            self._refit_moved_near_keepouts()
            self.commitRequested.emit()

    def _refit_moved_near_keepouts(self) -> None:
        """A stitched piece or seam that MOVED since the last commit re-fits
        its holes when the hardware near it is not what it was fitted for:
        dragged under a snap, the seam parts round it; dragged away, the
        holes come back. Nudges and typed moves re-sync anyway; a mouse drag
        only repositions the item, and the pass above looks at hardware that
        moved, not at pieces. Nothing is computed when the file has no
        hardware at all."""
        moved, self._moved_items = self._moved_items, set()
        if not moved or not self._keepout_sig:
            return
        from leathercad.hardware import keepouts_for_shape, keepouts_near
        for it in moved:
            if not _alive(it):
                continue
            if isinstance(it, ShapeItem):
                st = it.model.stitch
                if st is None or not st.enabled or it.model.baked_holes:
                    continue
                keep = tuple(keepouts_for_shape(it.model, self.doc))
            elif isinstance(it, StitchLineItem):
                keep = tuple(keepouts_near(it.line.points, self.doc))
            else:
                continue
            if keep != getattr(it, "_keep_used", ()):
                it.sync_from_model()

    def _seam_keepouts(self, line):
        from leathercad.hardware import keepouts_near
        return keepouts_near(line.points, self.doc)

    def _keepout_signature(self):
        from leathercad.hardware import keepouts_in
        return frozenset((round(c.x, 6), round(c.y, 6), round(r, 6))
                         for c, r in keepouts_in(self.doc))

    def _refresh_keepout_dependents(self) -> None:
        """Hardware moved, placed or removed: re-stitch what keeps clear of
        it -- only that. A piece that moved re-fits itself on release, so this
        pass has work to do only when a keep-out itself appeared, moved or
        went, and then only for the stitching its circle can reach. (It used
        to re-sync every stitched item on every commit once a single snap was
        in the file: 1-3 s per edit on a traced import.)"""
        sig = self._keepout_signature()
        old = getattr(self, "_keepout_sig", frozenset())
        if sig == old:
            return
        self._keepout_sig = sig
        changed = sig ^ old
        for it in list(self._live):
            if not _alive(it):
                continue
            if isinstance(it, ShapeItem):
                st = it.model.stitch
                if st is None or not st.enabled or it.model.baked_holes:
                    continue
            elif not isinstance(it, StitchLineItem):
                continue
            b = it.sceneBoundingRect()          # a superset of the outline
            x0, y0, x1, y1 = b.left(), b.top(), b.right(), b.bottom()
            if any(x0 - r <= x <= x1 + r and y0 - r <= y <= y1 + r
                   for x, y, r in changed):
                it.sync_from_model()

    def set_keepout(self, items, radius: float) -> None:
        """Give the selected shapes a stitch keep-out of ``radius`` mm about
        their origin (0 removes it); nearby stitching re-flows round them."""
        for it in items:
            if isinstance(it, ShapeItem):
                it.model.keepout = max(0.0, float(radius))
                it.sync_from_model()
        self.documentChangedSig.emit()
        self._emit_commit()

    def _leather_items(self, items) -> list:
        """Those of ``items`` that are pieces of leather: closed outlines
        on a cut layer, which have a thickness."""
        from leathercad.assembly import is_outline
        return [it for it in items if isinstance(it, ShapeItem)
                and is_outline(self.doc, it.model)]

    def set_thickness(self, items, thickness: float) -> None:
        """Give the selected pieces of leather a thickness of ``thickness``
        mm, as one undo step (0 takes it off: not set). A fold line, a slit
        or anything else that is no closed outline on a cut layer is passed
        over. The thinnest leather it takes is the 3D preview's own, 0.2
        mm, and the thickest 12 mm, as in Properties."""
        t = min(12.0, max(0.0, float(thickness)))
        if 0.0 < t < 0.2:
            t = 0.2
        pieces = self._leather_items(items)
        if not pieces:
            return
        for it in pieces:
            it.model.thickness = t
        self.selectionChangedSig.emit()     # Properties shows it at once
        self.documentChangedSig.emit()
        self._emit_commit()

    # -- align / distribute --------------------------------------------
    def _shape_items(self):
        return [it for it in self.selected_items() if isinstance(it, ShapeItem)]

    def _selection_with_groups(self):
        """Every selected item plus the rest of any group it belongs to --
        what a nudge, scale or flip acts on."""
        sel = [it for it in self.selected_items() if _alive(it)
               and self._item_model(it) is not None]
        gids = {getattr(self._item_model(it), "group_id", None) for it in sel}
        gids.discard(None)
        out = list(sel)
        if gids:
            seen = set(id(it) for it in out)
            for it in self._live:
                if (_alive(it) and id(it) not in seen
                        and getattr(self._item_model(it), "group_id",
                                    None) in gids):
                    out.append(it)
        return out

    def _bake_seams(self, items) -> None:
        for it in items:
            if isinstance(it, StitchLineItem):
                it._bake_move()

    def nudge_selected(self, dx: float, dy: float) -> None:
        """Move the selection (with its groups) by (dx, dy) mm."""
        items = self._selection_with_groups()
        # dimensions have no group / model but can be nudged off the line
        # they measure
        items += [it for it in self.selected_items()
                  if isinstance(it, DimensionItem) and _alive(it)]
        if not items or (abs(dx) < 1e-12 and abs(dy) < 1e-12):
            if not items:
                self.statusMessage.emit("Select something to move")
            return
        self._bake_seams(items)
        self._suspend_move_refresh = True
        try:
            self._move_unit(items, dx, dy)
        finally:
            self._suspend_move_refresh = False
        self.update_dimensions()
        self._reposition_resize_handles()
        self.geometryMovedSig.emit()
        self.documentChangedSig.emit()
        self._emit_commit()

    def scale_selected(self, sx: float, sy: Optional[float] = None,
                       pivot=None) -> None:
        """Scale the selection by ``sx`` (and ``sy``, default the same) about
        ``pivot`` (default: the selection's centre). Sizes, positions, holes,
        seams and labels all scale; stitch pitch and inset are physical and
        stay as set."""
        from leathercad.shapes import map_baked_holes, scale_baked_holes
        sy = sx if sy is None else sy
        items = self._selection_with_groups()
        if not items or sx <= 0 or sy <= 0:
            if not items:
                self.statusMessage.emit("Select something to scale")
            return
        self._bake_seams(items)
        b = self._unit_bounds(items)          # model bounds, not pen margins
        if b is None:
            return
        px, py = pivot if pivot is not None else ((b[0] + b[2]) / 2,
                                                  (b[1] + b[3]) / 2)

        def scaled(p):
            return Vec2(px + (p.x - px) * sx, py + (p.y - py) * sy)

        def scaled_dir(v):
            return Vec2(v.x * sx, v.y * sy)

        self._suspend_move_refresh = True
        try:
            for it in items:
                if isinstance(it, HoleItem):
                    it.hole.point = scaled(it.hole.point)
                elif isinstance(it, StitchLineItem):
                    ln = it.line
                    ln.points = [scaled(p) for p in ln.points]
                    ln.corner_points = [scaled(p) for p in ln.corner_points]
                elif isinstance(it, TextItem):
                    m = it.model
                    o = scaled(Vec2(m.transform.x, m.transform.y))
                    m.transform.x, m.transform.y = o.x, o.y
                    k = math.sqrt(sx * sy)
                    m.size = max(0.5, m.size * k)
                    m.contours = [[Vec2(p.x * k, p.y * k) for p in c]
                                  for c in m.contours]
                    it._needs_rebake = True
                elif isinstance(it, ShapeItem):
                    m = it.model
                    t = m.transform
                    if isinstance(m, (Polygon, PathShape, EditablePath)):
                        # node shapes scale through world space, so a rotated
                        # one stretches along the page axes like the rest
                        def remap(p):
                            return t.inverse_apply(scaled(t.apply(p)))

                        def remap_dir(v):
                            return t.inverse_apply_dir(
                                scaled_dir(t.apply_dir(v)))
                        if isinstance(m, EditablePath):
                            m.nodes = [remap(p) for p in m.nodes]
                            for e in m.edges:
                                for attr in ("mid", "c1", "c2"):
                                    q = getattr(e, attr)
                                    if q is not None:
                                        setattr(e, attr, remap(q))
                        else:
                            m.points = [remap(p) for p in m.points]
                        if getattr(m, "corner_radius", 0.0):
                            m.corner_radius *= min(sx, sy)
                        map_baked_holes(m, remap, remap_dir)   # holes ride along
                        it.sync_from_model()
                        continue
                    # parametric: size in its own frame, origin through world.
                    # Each local axis grows by how much the page scaling
                    # stretches it: the length of (sx cos a, sy sin a), and
                    # of (sx sin a, sy cos a). (The sum of the two parts,
                    # used before, made a uniform x2 of a piece turned 30°
                    # x2.7.) Off the page axes and not uniform, it's the
                    # nearest a rectangle or oval comes to the sheared box.
                    a = math.radians(t.rotation)
                    c, s = math.cos(a), math.sin(a)
                    lx = math.hypot(sx * c, sy * s)   # local x axis' stretch
                    ly = math.hypot(sx * s, sy * c)
                    o = scaled(Vec2(t.x, t.y))
                    t.x, t.y = o.x, o.y
                    if isinstance(m, Circle):
                        k = math.sqrt(lx * ly)
                        scale_baked_holes(m, k, k)
                    else:
                        scale_baked_holes(m, lx, ly)   # attached holes too
                    if isinstance(m, Rectangle):
                        from leathercad.shapes import is_slot
                        slot = is_slot(m)
                        m.width *= lx
                        m.height *= ly
                        m.corner_radius = (min(m.width, m.height) / 2.0
                                           if slot     # round ends kept
                                           else m.corner_radius * min(lx, ly))
                    elif isinstance(m, Circle):
                        m.rx = m.ry = m.rx * math.sqrt(lx * ly)
                    elif isinstance(m, Ellipse):
                        m.rx *= lx
                        m.ry *= ly
                it.sync_from_model()
        finally:
            self._suspend_move_refresh = False
        self.update_dimensions()
        self._refresh_resize_handles(now=True)
        self.geometryMovedSig.emit()
        self.documentChangedSig.emit()
        self._emit_commit()

    def resize_box(self):
        """The model box (min x, min y, max x, max y), in mm, of what a
        typed size resizes: the selection with the rest of its groups.
        None when nothing that can be resized is selected (a dimension
        alone isn't). (Not ``selection_size``: that one is the Array's,
        and measures only what's selected, which is what it copies.)"""
        items = self._selection_with_groups()
        return self._unit_bounds(items, bake=False) if items else None

    def resize_selection_to(self, width: Optional[float] = None,
                            height: Optional[float] = None,
                            keep_ratio: bool = False,
                            origin=(0, 0)) -> bool:
        """Resize the selection (with its groups) to a typed ``width``
        and/or ``height`` in mm, as one undo step. ``origin`` is the point
        of its box that stays put, ``(gx, gy)`` each -1, 0 or 1: (0, 0) the
        centre, (-1, 1) the top left corner (y runs up the page), (1, 0)
        the middle of the right side. A size not given stays as it is --
        or, with ``keep_ratio``, changes in proportion; a lone circle or
        lettering always keeps its own. It scales as Scale does: holes,
        seams and labels go with it, the stitch pitch and inset stay. A
        typed size wins over Perfect fit, as it does when drawing. True if
        anything changed."""
        b = self.resize_box()
        if b is None:
            self.statusMessage.emit("Select something to resize")
            return False
        size = (b[2] - b[0], b[3] - b[1])
        for want, have, what in ((width, size[0], "width"),
                                 (height, size[1], "height")):
            if want is None:
                continue
            if want <= 0.0:
                self.statusMessage.emit(f"A {what} has to be more than 0")
                return False
            if have <= 1e-9:
                self.statusMessage.emit(
                    f"That has no {what} to resize: it's flat that way")
                return False
        sx = width / size[0] if width is not None else None
        sy = height / size[1] if height is not None else None
        if sx is None and sy is None:
            return False
        items = self._selection_with_groups()
        round_only = len(items) == 1 and (
            isinstance(items[0], TextItem)
            or (isinstance(items[0], ShapeItem)
                and isinstance(items[0].model, Circle)))
        if keep_ratio or round_only:
            sx = sy = sx if sx is not None else sy
        else:
            sx = 1.0 if sx is None else sx
            sy = 1.0 if sy is None else sy
        if abs(sx - 1.0) < 1e-12 and abs(sy - 1.0) < 1e-12:
            return False
        gx, gy = origin

        def point_of(box):
            return ((box[0] + box[2]) / 2.0 + gx * (box[2] - box[0]) / 2.0,
                    (box[1] + box[3]) / 2.0 + gy * (box[3] - box[1]) / 2.0)

        px, py = point_of(b)
        self._suppress_commit = True          # one undo step for it all
        try:
            self.scale_selected(sx, sy, pivot=(px, py))
            # Most pieces come out exactly the box asked for. A piece
            # turned off the page axes and stretched one way, lettering, or
            # a circle among other pieces only nearly so: the point chosen
            # is put back exactly where it was.
            items = self._selection_with_groups()
            nb = self._unit_bounds(items)
            if nb is not None:
                qx, qy = point_of(nb)
                if abs(px - qx) > 1e-7 or abs(py - qy) > 1e-7:
                    self._suspend_move_refresh = True
                    try:
                        self._move_unit(items, px - qx, py - qy)
                    finally:
                        self._suspend_move_refresh = False
                    self.update_dimensions()
                    self._reposition_resize_handles()
                    self.geometryMovedSig.emit()
                    self.documentChangedSig.emit()
        finally:
            self._suppress_commit = False
        self._emit_commit()
        if self.perfect_fit and nb is not None:
            from leathercad.perfectfit import can_fit
            if any(can_fit(getattr(it, "model", None)) for it in items
                   if not isinstance(it, TextItem)):
                # Perfect fit is on, and would have snapped a grip on this:
                # say why it didn't
                def ln(mm):
                    t = U.fmt_num(mm, None if U.is_inches() else 4)
                    return t.rstrip("0").rstrip(".") if "." in t else t
                self.statusMessage.emit(
                    f"Resized to {ln(nb[2] - nb[0])} × {ln(nb[3] - nb[1])} "
                    f"{U.current()}, as typed: a typed size wins over "
                    "Perfect fit. Edit ▸ Snap to perfect fit takes it to "
                    "the nearest perfect size.")
        return True

    def mirror_selected(self, axis_point=None, axis_deg: float = 90.0,
                        exclude=()) -> None:
        """Mirror the selection in place across the line through
        ``axis_point`` (default: the selection's centre) at ``axis_deg``
        (90 = a vertical axis: flip left-right; 0 = horizontal: flip
        top-bottom). Every item stays registered with the others; slits
        keep their slant sense, so the result sews back-to-back."""
        items = [it for it in self._selection_with_groups()
                 if it not in exclude]
        if not items:
            self.statusMessage.emit("Select something to flip")
            return
        self._bake_seams(items)
        b = self._unit_bounds(items)
        if b is None:
            return
        cx, cy = axis_point if axis_point is not None else (
            (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        phi = math.radians(axis_deg)
        ux, uy = math.cos(phi), math.sin(phi)

        def refl(p):            # reflect a point across the axis line
            dx, dy = p.x - cx, p.y - cy
            along = dx * ux + dy * uy
            return Vec2(cx + 2 * along * ux - dx, cy + 2 * along * uy - dy)

        def refl_dir(v):
            along = v.x * ux + v.y * uy
            return Vec2(2 * along * ux - v.x, 2 * along * uy - v.y)

        from leathercad.holes import mirrored_slit_angle
        self._suspend_move_refresh = True
        try:
            for it in items:
                if isinstance(it, HoleItem):
                    h = it.hole
                    h.point = refl(h.point)
                    h.tangent = refl_dir(h.tangent)
                    h.slit_angle = mirrored_slit_angle(h.slit_angle, True)
                elif isinstance(it, StitchLineItem):
                    ln = it.line
                    ln.points = [refl(p) for p in ln.points]
                    ln.corner_points = [refl(p) for p in ln.corner_points]
                    ln.settings.slit_angle = mirrored_slit_angle(
                        ln.settings.slit_angle, True)
                else:
                    # F_phi . R(theta) . M(m) = R(2 phi - theta + 180) . M(!m)
                    t = it.model.transform
                    o = refl(Vec2(t.x, t.y))
                    t.x, t.y = o.x, o.y
                    t.rotation = ((2 * axis_deg - t.rotation + 180.0 + 180.0)
                                  % 360.0) - 180.0
                    t.mirror_x = not t.mirror_x
                it.sync_from_model()
        finally:
            self._suspend_move_refresh = False
        self.update_dimensions()
        self._refresh_resize_handles(now=True)
        self.geometryMovedSig.emit()
        self.documentChangedSig.emit()
        self._emit_commit()

    def mirror_across_selected_line(self) -> bool:
        """Use a selected 2-point line / guide as the mirror axis for the
        rest of the selection. False if no such line is selected."""
        axis = None
        for it in self.selected_items():
            if (isinstance(it, ShapeItem) and isinstance(it.model, PathShape)
                    and len(it.model.points) == 2
                    and not it.model.close_path):
                axis = it
                break
        if axis is None:
            return False
        a = axis.model.transform.apply(axis.model.points[0])
        b = axis.model.transform.apply(axis.model.points[1])
        if (b - a).length() < 1e-9:
            return False
        deg = math.degrees(math.atan2(b.y - a.y, b.x - a.x))
        self.mirror_selected((a.x, a.y), deg, exclude=(axis,))
        return True

    # -- layer locking ----------------------------------------------------
    def _layer_locked(self, name: str) -> bool:
        lyr = self.doc.layer(name)
        return bool(lyr.locked) if lyr else False

    def item_locked(self, it) -> bool:
        """True if ``it`` sits on a locked layer: it can't be selected,
        moved or edited (it still shows, snaps and bounds trims)."""
        m = self._item_model(it)
        layer = getattr(m, "layer", None)
        return bool(layer) and self._layer_locked(layer)

    def _arrange_units(self):
        """The selection as units that move rigidly: each group is ONE unit
        with all its members (outlines, seams, holes, labels), and each
        ungrouped outline or label is its own. Aligning outline by outline
        tore groups apart and left their seams and holes behind."""
        units, order = {}, []
        for it in self.selected_items():
            m = self._item_model(it)
            if m is None and not isinstance(it, DimensionItem):
                continue
            gid = getattr(m, "group_id", None)
            if gid:
                key = ("g", gid)
            else:
                # an ungrouped outline, label, loose hole, seam or dimension
                # is its own unit (holes and seams used to be skipped, so
                # Align moved the outlines and left the seam behind)
                key = ("i", id(it))
            if key not in units:
                units[key] = []
                order.append(key)
            if key[0] == "i":
                units[key].append(it)
        for key in order:
            if key[0] == "g":
                units[key] = [it for it in self._live if _alive(it)
                              and getattr(self._item_model(it), "group_id",
                                          None) == key[1]]
        return [units[k] for k in order if units[k]]

    def _unit_bounds(self, unit, bake: bool = True):
        """The model box of ``unit``'s items (min x, min y, max x, max y),
        or None. A dragged seam's offset is baked into its points first,
        unless ``bake`` is False -- a look only, mid-drag: it's measured
        where it shows."""
        xs, ys = [], []
        for it in unit:
            if isinstance(it, ShapeItem):
                b = it.model.bounds()
                xs += [b[0], b[2]]
                ys += [b[1], b[3]]
            elif isinstance(it, HoleItem):
                xs.append(it.hole.point.x)
                ys.append(it.hole.point.y)
            elif isinstance(it, StitchLineItem):
                dx = dy = 0.0
                if bake:
                    it._bake_move()
                else:
                    dx = it.pos().x() - it._base.x
                    dy = it.pos().y() - it._base.y
                xs += [p.x + dx for p in it.line.points]
                ys += [p.y + dy for p in it.line.points]
            elif isinstance(it, TextItem):
                for c in it.model.world_contours():
                    xs += [p.x for p in c]
                    ys += [p.y for p in c]
            elif isinstance(it, DimensionItem):
                for p in (it.dim.p1, it.dim.p2):
                    xs.append(p.x)
                    ys.append(p.y)
        if not xs:
            return None
        return min(xs), min(ys), max(xs), max(ys)

    def _move_unit(self, unit, dx: float, dy: float) -> None:
        if abs(dx) < 1e-12 and abs(dy) < 1e-12:
            return
        for it in unit:
            if isinstance(it, (ShapeItem, TextItem)):
                it.model.transform.x += dx
                it.model.transform.y += dy
            elif isinstance(it, HoleItem):
                p = it.hole.point
                it.hole.point = Vec2(p.x + dx, p.y + dy)
            elif isinstance(it, StitchLineItem):
                ln = it.line
                ln.points = [Vec2(p.x + dx, p.y + dy) for p in ln.points]
                ln.corner_points = [Vec2(p.x + dx, p.y + dy)
                                    for p in ln.corner_points]
            elif isinstance(it, DimensionItem):
                d = it.dim
                if (d.a_ref or d.b_ref) and d.measure != "radius":
                    # attached: its ends stay on the shape, so the nudge
                    # moves the dimension LINE away from (or toward) what it
                    # measures -- the one thing a user wants to move
                    nrm = d.normal()
                    d.offset += dx * nrm.x + dy * nrm.y
                else:
                    d.p1 = Vec2(d.p1.x + dx, d.p1.y + dy)
                    d.p2 = Vec2(d.p2.x + dx, d.p2.y + dy)
            it.sync_from_model()

    def align_selected(self, mode: str) -> None:
        units = [(u, self._unit_bounds(u)) for u in self._arrange_units()]
        units = [(u, b) for u, b in units if b is not None]
        if len(units) < 2:
            self.statusMessage.emit(
                "Align needs two or more things selected (a group counts "
                "as one)")
            return
        horiz = mode in ("left", "hcenter", "right")
        lo, hi = (0, 2) if horiz else (1, 3)
        if mode in ("left", "bottom"):
            target = min(b[lo] for _, b in units)

            def edge(b):
                return b[lo]
        elif mode in ("right", "top"):
            target = max(b[hi] for _, b in units)

            def edge(b):
                return b[hi]
        else:
            target = sum((b[lo] + b[hi]) / 2 for _, b in units) / len(units)

            def edge(b):
                return (b[lo] + b[hi]) / 2
        self._suspend_move_refresh = True
        try:
            for u, b in units:
                d = target - edge(b)
                self._move_unit(u, d if horiz else 0.0, 0.0 if horiz else d)
        finally:
            self._suspend_move_refresh = False
        self.update_dimensions()
        self._refresh_resize_handles()
        self.documentChangedSig.emit()
        self._emit_commit()

    def distribute_selected(self, horizontal: bool) -> None:
        units = [(u, self._unit_bounds(u)) for u in self._arrange_units()]
        units = [(u, b) for u, b in units if b is not None]
        if len(units) < 3:
            self.statusMessage.emit(
                "Distribute needs three or more things selected (the outer "
                "two stay put)")
            return
        lo, hi = (0, 2) if horizontal else (1, 3)

        def center(b):
            return (b[lo] + b[hi]) / 2

        units.sort(key=lambda ub: center(ub[1]))
        first, last = center(units[0][1]), center(units[-1][1])
        step = (last - first) / (len(units) - 1)
        self._suspend_move_refresh = True
        try:
            for i, (u, b) in enumerate(units[1:-1], start=1):
                d = first + step * i - center(b)
                self._move_unit(u, d if horizontal else 0.0,
                                0.0 if horizontal else d)
        finally:
            self._suspend_move_refresh = False
        self.update_dimensions()
        self._refresh_resize_handles()
        self.documentChangedSig.emit()
        self._emit_commit()

    # -- rotate the selection as a whole --------------------------------
    def _rotatable_selection(self):
        return [it for it in self.selected_items()
                if isinstance(it, (ShapeItem, HoleItem, StitchLineItem,
                                   TextItem))]

    @staticmethod
    def _selection_box(items):
        """Scene rect around ``items`` (None if empty)."""
        rect = None
        for it in items:
            r = it.sceneBoundingRect()
            rect = r if rect is None else rect.united(r)
        return rect

    def _rotation_baseline(self, items):
        """Snapshot what a rotation changes, so a drag can re-rotate from the
        start every frame instead of accumulating rounding."""
        base = []
        for it in items:
            if not _alive(it):
                continue
            if isinstance(it, StitchLineItem):
                it._bake_move()
                m = it.line
                base.append((it, (list(m.points), list(m.corner_points))))
            elif isinstance(it, HoleItem):
                base.append((it, (it.hole.point, it.hole.tangent)))
            else:
                t = it.model.transform
                base.append((it, (t.x, t.y, t.rotation)))
        return base

    def _apply_rotation(self, base, pivot, deg) -> None:
        """Rotate every item in ``base`` by ``deg`` (CCW) about ``pivot``: its
        position swings round the pivot and its own orientation turns by the
        same angle, so the selection turns as one rigid piece."""
        import math
        a = math.radians(deg)
        c, s = math.cos(a), math.sin(a)
        px, py = pivot

        def turn(p):
            dx, dy = p.x - px, p.y - py
            return Vec2(px + dx * c - dy * s, py + dx * s + dy * c)

        def spin(v):
            return Vec2(v.x * c - v.y * s, v.x * s + v.y * c)

        self._suspend_move_refresh = True
        try:
            for it, b in base:
                if not _alive(it):
                    continue
                if isinstance(it, StitchLineItem):
                    it.line.points = [turn(p) for p in b[0]]
                    it.line.corner_points = [turn(p) for p in b[1]]
                elif isinstance(it, HoleItem):
                    it.hole.point = turn(b[0])
                    it.hole.tangent = spin(b[1])
                else:
                    t = it.model.transform
                    o = turn(Vec2(b[0], b[1]))
                    t.x, t.y = o.x, o.y
                    t.rotation = ((b[2] + deg + 180.0) % 360.0) - 180.0
                it.sync_from_model()
        finally:
            self._suspend_move_refresh = False
        self.update_dimensions()
        self.documentChangedSig.emit()

    def rotate_selected(self, deg: float) -> None:
        """Rotate the whole selection ``deg`` degrees CCW about its centre."""
        items = self._rotatable_selection()
        box = self._selection_box(items)
        if box is None or abs(deg) < 1e-12:
            if box is None:
                self.statusMessage.emit("Select something to rotate")
            return
        pivot = (box.center().x(), box.center().y())
        self._apply_rotation(self._rotation_baseline(items), pivot, deg)
        self._refresh_resize_handles()
        self.geometryMovedSig.emit()
        self._emit_commit()

    def item_moved(self, item) -> None:
        self._moved_items.add(item)     # re-fit near hardware on commit
        if self._suspend_move_refresh:
            return      # bulk op (duplicate/array): one refresh happens at end
        self._moved_during_press = True
        m = self._item_model(item)
        sid = getattr(m, "shape_id", None)
        if sid is not None:
            self._moved_ids.add(sid)        # dimensions on it re-anchor
        if self._group_driving:
            return      # a driven group member; the drag leader reports once
        # Cheap must-stay-fresh work runs on every move: the resize grips
        # track the shape, and the Properties geometry fields re-sync so a
        # later _apply can never write a stale position back.
        self._reposition_resize_handles()
        self.geometryMovedSig.emit()
        # The full refresh (dimension re-anchoring, status bar, layer combo,
        # window title) is heavier than a frame. First move of a burst runs
        # it synchronously; the rest coalesce into one trailing refresh, so
        # dragging 100 selected shapes costs one refresh per frame, not 100.
        now = time.monotonic()
        if now - self._last_move_refresh >= 0.03:
            self._last_move_refresh = now
            self._move_refresh()
        elif not self._move_refresh_pending:
            self._move_refresh_pending = True
            QTimer.singleShot(40, self._flush_move_refresh)

    def _move_refresh(self) -> None:
        moved = self._moved_ids
        self._moved_ids = set()
        self.update_dimensions(only=moved or None)
        self.documentChangedSig.emit()

    def _flush_move_refresh(self) -> None:
        self._move_refresh_pending = False
        self._last_move_refresh = time.monotonic()
        self._move_refresh()

    def selection_changed(self, item=None, selected=None) -> None:
        # Maintain an O(1) tally of selected ShapeItems so a big multi-select
        # doesn't rebuild a filtered Python list per member (the O(N^2) lock).
        # TextItem is tracked too: it plugs into the shared resize/rotate grips
        # (it exposes resize_extents/resize_center/set_resize_extents), so a lone
        # selected text gets box handles just like a shape.
        if item is not None and selected is not None:
            if isinstance(item, (ShapeItem, TextItem)):
                if selected:
                    self._selected_shapes.add(item)
                else:
                    self._selected_shapes.discard(item)
            else:
                # loose holes, seams, dimensions: counted too, so a band over
                # 2,000 ungrouped holes settles its grips once, like a group
                self._selected_other = max(
                    0, self._selected_other + (1 if selected else -1))
        if self._edit_owner is not None and not self._edit_owner.isSelected():
            self.clear_vertex_handles()
        self._refresh_resize_handles()
        self._emit_selection_changed()

    def _emit_selection_changed(self) -> None:
        """Coalesce properties-panel rebuilds.

        Every selected item fires an ``ItemSelectedHasChanged`` event, and the
        scene emits ``selectionChanged`` once per item too, so a large
        multi-select (rubber-band, Select All, duplicate) would otherwise
        rebuild the panel O(N) times -- O(N^2) work that locked the UI.
        Collapse a burst into a single emit on the next event-loop turn."""
        if self._selchg_emit_pending:
            return
        self._selchg_emit_pending = True
        QTimer.singleShot(0, self._flush_selection_emit)

    def _flush_selection_emit(self) -> None:
        self._selchg_emit_pending = False
        self.selectionChangedSig.emit()

    def _refresh_resize_handles(self, now: bool = False) -> None:
        """Show box-resize grips when exactly one resizable shape is selected
        and we're not in vertex-edit mode; otherwise hide them.

        Every selected item reports its own selection change, and sizing the
        grips for a group scans the whole selection -- so a burst of changes
        (a group of 2000 selected by one click took 48 s) is settled once:
        batched selections refresh at their end, and any other burst of a
        multi-selection once, on the next event-loop turn."""
        # (a small group with a hole or a seam in it still refreshes at once,
        # as before; the other-item count only matters when it's a flood)
        if not now and (self._sel_batch or len(self._selected_shapes) > 2
                        or self._selected_other > 50):
            if not self._sel_batch and not self._grips_pending:
                self._grips_pending = True
                QTimer.singleShot(0, self._flush_grips)
            return
        self._refresh_grips()
        if now:
            self._show_selection_rotate()     # settled: place it right away
        else:
            self._queue_selection_rotate()

    def _refresh_grips(self) -> None:
        if self._edit_owner is not None:
            self.clear_resize_handles()
            return
        # O(1): consult the maintained set instead of building a filtered list
        # per member (the old comprehension was the O(N^2) multi-select lock).
        # Only prune/validate near a single selection -- when many are selected
        # we clear the grips regardless, so a stale entry there is harmless and
        # scanning the whole set would resurrect the O(N) cost.
        if len(self._selected_shapes) <= 2:
            self._selected_shapes = {it for it in self._selected_shapes
                                     if _alive(it) and it.isSelected()}
        if len(self._selected_shapes) == 1:
            it = next(iter(self._selected_shapes))
            if it.resize_extents() is not None:
                self.show_resize_handles(it)
                return
        primary, members = self._group_resize_target()
        if primary is not None:
            self.show_resize_handles(primary, group=members)
            return
        self.clear_resize_handles()

    def _flush_grips(self) -> None:
        self._grips_pending = False
        if self._active_resize is not None:
            return          # mid-drag: rebuilding the grips would kill the drag
        self._refresh_resize_handles(now=True)

    def _set_selected_many(self, items, want: bool = True) -> None:
        """Select / deselect ``items`` as ONE change: the grips are worked
        out once at the end, not once per item."""
        self._sel_batch += 1
        try:
            for it in items:
                if _alive(it) and it.isSelected() != want:
                    it.setSelected(want)
        finally:
            self._sel_batch -= 1
        if not self._sel_batch:
            self._refresh_resize_handles(now=True)

    def _queue_selection_rotate(self) -> None:
        # once per burst of selection changes, not once per selected item
        if not self._selrot_pending:
            self._selrot_pending = True
            QTimer.singleShot(0, self._show_selection_rotate)

    def _show_selection_rotate(self) -> None:
        """Give a multi-selection (or a group) one rotate grip that turns it
        all about its centre. A lone shape keeps its own grip. And whatever
        is selected gets the square in its middle that moves it."""
        self._selrot_pending = False
        if self._edit_owner is not None or self._active_resize is not None:
            return
        self._show_move_handle()
        items = self._rotatable_selection()
        if len(items) < 2:
            return
        keep = []
        for h in self._resize_handles:
            if isinstance(h, SelectionRotateHandle):
                if set(h.items) == set(items):
                    return                    # already showing this one
            elif isinstance(h, RotateHandle):
                pass                          # one shape's grip: not for all
            else:
                keep.append(h)
                continue
            self.scene_obj.removeItem(h)
        h = SelectionRotateHandle(items, self)
        self.scene_obj.addItem(h)
        self._resize_handles = keep + [h]

    def _group_resize_target(self):
        """If the selection is exactly one group, return ``(primary, members)``:
        the outline to hang the grips on plus the siblings that scale with it.
        Otherwise ``(None, [])``."""
        sel = {it for it in self._selected_shapes
               if _alive(it) and it.isSelected()}
        if len(sel) < 2:
            return None, []
        gids = {getattr(self._item_model(it), "group_id", None) for it in sel}
        if len(gids) != 1 or None in gids:
            return None, []
        shapes = [it for it in sel if isinstance(it, ShapeItem)
                  and it.resize_extents() is not None]
        if not shapes:
            return None, []
        # the largest outline is the frame the user thinks of as "the object"
        primary = max(shapes, key=lambda it: (lambda e: e[0] * e[1])(
            it.resize_extents()))
        members = [it for it in sel if it is not primary]
        return primary, members

    def _reposition_resize_handles(self) -> None:
        # never reposition the handle the user is actively dragging -- that
        # would snap it back to the pre-resize box and fight the drag.
        for h in self._resize_handles:
            if h is self._active_resize:
                continue
            if _alive(h) and (h.owner is None or _alive(h.owner)):
                h.reposition()
        if self._move_handle is not None and _alive(self._move_handle):
            self._move_handle.reposition()

    def refresh_item(self, item) -> None:
        if item is None or not _alive(item):
            return
        item.sync_from_model()
        self._reposition_resize_handles()
        self.update_dimensions()
        self.documentChangedSig.emit()

    def refresh_all(self) -> None:
        for it in self.scene_obj.items():
            if isinstance(it, (ShapeItem, StitchLineItem)):
                it.sync_from_model()
        self.apply_layer_visibility()

    def recolor_layer(self, name: str, color: str) -> None:
        """A layer's colour changed: repaint what sits on it. Colour is read
        at paint time (holes, seams) or cached per item (outlines, text), so
        no geometry or stitching needs recomputing -- refresh_all did, at
        1-30 s a click on a big file."""
        lyr = self.doc.layer(name)
        if lyr is not None:
            lyr.color = color
        for it in self.scene_obj.items():
            m = self._item_model(it)
            if m is None:
                continue
            if getattr(m, "layer", None) == name and hasattr(it, "_color"):
                it._color = QColor(color)
            it.update()
        self.scene_obj.update()

    def outline_width(self, selected: bool = False) -> float:
        """Cosmetic stroke width for outlines / lines (user-tunable)."""
        return self.line_width + (0.8 if selected else 0.0)

    def set_line_width(self, w: float) -> None:
        self.line_width = max(0.2, w)
        # the width is read in paint(); nothing else marks the items dirty, so
        # invalidate them now or the change wouldn't show until the next
        # unrelated redraw (a click, a zoom, a move) -- and a device-cached
        # item wouldn't show it at all
        self._repaint_items()

    def preview_color(self) -> QColor:
        """Colour for the in-progress drawing preview (user's draw colour, or a
        bright default)."""
        return self.draw_color or self._default_preview_color

    def set_draw_color(self, color) -> None:
        """Set the WHILE-DRAWING preview colour (None -> bright default). Only
        tints the live preview; finished shapes keep their layer colour."""
        self.draw_color = QColor(color) if color is not None else None
        # recolour a preview that's currently on screen
        if self._preview is not None and _alive(self._preview):
            pen = self._preview.pen()
            pen.setColor(self.preview_color())
            self._preview.setPen(pen)
        for it in self.scene_obj.items():
            if hasattr(it, "update"):
                it.update()

    def _layer_visible(self, name: str) -> bool:
        lyr = self.doc.layer(name)
        return lyr.visible if lyr else True

    def stitch_layer_visible(self) -> bool:
        """Visibility of the stitch layer -- the blue stitch holes a shape draws
        belong to it, not to the shape's own (cut) layer."""
        for lyr in self.doc.layers:
            if getattr(lyr, "role", None) == "stitch" or lyr.name == "Stitch":
                return lyr.visible
        return True

    def apply_layer_visibility(self) -> None:
        """Show/hide each scene item according to its layer's ``visible`` flag.
        A shape stays visible if EITHER its outline layer is on, OR it carries
        stitch holes and the stitch layer is on -- so hiding Cut still lets its
        blue stitching show (and vice-versa)."""
        stitch_vis = self.stitch_layer_visible()
        for it in self.scene_obj.items():
            if isinstance(it, ShapeItem):
                outline_vis = self._layer_visible(it.model.layer)
                has_holes = bool(it._holes and it._holes.count)
                vis = outline_vis or (has_holes and stitch_vis)
                it.update()            # re-evaluate which parts to draw
            elif isinstance(it, StitchLineItem):
                vis = self._layer_visible(it.line.layer)
            elif isinstance(it, HoleItem):
                vis = self._layer_visible(it.hole.layer)
            elif isinstance(it, TextItem):
                vis = self._layer_visible(it.model.layer)
            else:
                continue
            if not vis and it.isSelected():
                it.setSelected(False)      # don't leave hidden items selected
            it.setVisible(vis)
            locked = self.item_locked(it)
            if locked and it.isSelected():
                it.setSelected(False)
            it.setFlag(QGraphicsItem.ItemIsSelectable, not locked)
            if it is not self._edit_owner:
                it.setFlag(QGraphicsItem.ItemIsMovable, not locked)

    def layer_color(self, name: str) -> str:
        lyr = self.doc.layer(name)
        return lyr.color if lyr else "#0066ff"

    def total_holes(self) -> int:
        n = 0
        for it in self.scene_obj.items():
            if isinstance(it, (ShapeItem, StitchLineItem, HoleItem)):
                n += it.hole_count
        return n

    # -- ungroup: shape/seam stitching -> individual holes -------------
    def symmetry_report_selected(self) -> str:
        """Report whether the selected shape's holes are flip-symmetric, so
        a piece cut twice, one turned over, lines up back-to-back: each hole
        has a partner where the flip puts it. The flip is about the piece's
        own axes through the middle of its OUTLINE -- taken about the middle
        of the holes, holes that had all slid off centre together passed --
        and each flip is named as the piece lies in the drawing: turned a
        quarter turn, its own left-right flip reads top to bottom (it was
        named for the piece as first drawn, whichever way it was turned)."""
        shapes = [it for it in self.selected_items() if isinstance(it, ShapeItem)]
        if len(shapes) != 1:
            return "Select a single shape with stitching to check."
        sh = shapes[0].model
        if sh.baked_holes:
            local = [h.point for h in sh.baked_holes]
        elif sh.stitch and sh.stitch.enabled:
            local = [h.point for h in stitch_shape_path(
                sh.local_path(), sh.stitch,
                getattr(sh, "stitch_edges", None)).holes]
        else:
            return "This shape has no stitch holes to check."
        if not local:
            return "This shape has no stitch holes to check."
        outline = sh.local_path().flatten() or local
        xs = [p.x for p in outline]
        ys = [p.y for p in outline]
        mid = Vec2((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)
        # its own upright axis lies across the drawing a quarter turn round
        across = 45.0 < sh.transform.rotation % 180.0 < 135.0
        lr, tb = ("horizontal", "vertical") if across else ("vertical",
                                                             "horizontal")

        def line(axis, label):
            ok, off, un = flip_symmetry(local, axis, mid)
            if ok:
                return f"• {label}: SYMMETRIC ✓"
            return (f"• {label}: not symmetric — {un} of {len(local)} holes off "
                    f"by up to {U.fmt(off)}")

        tip = ("These holes are attached to the piece, so Stitching → "
               "Symmetry can't move them." if sh.baked_holes else
               f"Tip: set Stitching → Symmetry to force it ({lr} for left ↔ "
               f"right, {tb} for top ↔ bottom), if the shape itself is "
               "symmetric about that axis.")
        return (f"Back-to-back / flip symmetry ({len(local)} holes):\n\n"
                + line(lr, "Flip left ↔ right") + "\n"
                + line(tb, "Flip top ↔ bottom") + "\n\n" + tip)

    def _shape_world_holes(self, sh):
        """(StitchResult in world coords, style) for a shape's current holes,
        or (None, None) if it has none."""
        if sh.baked_holes:
            res = StitchResult(holes=[
                Hole(sh.transform.apply(h.point), sh.transform.apply_dir(h.tangent))
                for h in sh.baked_holes])
            return res, (sh.stitch or StitchSettings())
        if sh.stitch and sh.stitch.enabled:
            # the same holes the canvas draws (local fit, then transformed)
            return holes_for_shape(sh, self.doc), sh.stitch
        return None, None

    @staticmethod
    def _distribute_holes(sources, targets) -> None:
        """Hand the attached holes of ``sources`` (old shapes) to ``targets``
        (the shapes a command rebuilt them into), each hole -- unmoved -- to
        the target whose outline passes nearest it. Trim, join, booleans...
        used to drop attached holes altogether."""
        targets = [t for t in targets if t is not None]
        if not targets:
            return
        outlines = [[Vec2(p.x, p.y) for p in t.world_polyline()[0]]
                    for t in targets]
        for src in sources:
            for h in (src.baked_holes or []):
                w = src.transform.apply(h.point)
                wt = src.transform.apply_dir(h.tangent)
                k = min(range(len(targets)),
                        key=lambda i: _point_polyline_dist(w, outlines[i]))
                t = targets[k]
                t.baked_holes = list(t.baked_holes or []) + [
                    Hole(t.transform.inverse_apply(w),
                         t.transform.inverse_apply_dir(wt))]

    def ungroup_selected(self) -> None:
        """Explode selected shapes'/seams' holes into individual, directly
        selectable/deletable holes (auto-spacing is turned off)."""
        made = []
        self._suppress_commit = True
        # every new HoleItem's first setPos reports a "move": with 2,600 of
        # them that was 2,600 Properties readouts -- one refresh at the end
        self._suspend_move_refresh = True
        try:
            for it in list(self.selected_items()):
                if isinstance(it, ShapeItem):
                    sh = it.model
                    res, style = self._shape_world_holes(sh)
                    if res and res.count:
                        made += self._explode(res, style, sh.group_id,
                                              sh.transform.mirror_x)
                        sh.baked_holes = None
                        if sh.stitch:
                            sh.stitch.enabled = False
                        it.sync_from_model()
                elif isinstance(it, StitchLineItem):
                    it._bake_move()          # holes go where the seam is drawn
                    res = it.line.result(self._seam_keepouts(it.line))
                    if res.count:
                        made += self._explode(res, it.line.settings,
                                              it.line.group_id)
                        self.doc.remove_stitch_line(it.line)
                        self._remove_item(it)
        finally:
            self._suppress_commit = False
            self._suspend_move_refresh = False
        if made:
            self.scene_obj.clearSelection()
            self._set_selected_many(made)
            self._move_refresh()
            self.documentChangedSig.emit()
            self._emit_commit()
            self.statusMessage.emit(
                f"Exploded into {len(made)} loose holes — move or delete them "
                "one by one; to put them back, select everything and press "
                "Ctrl+Shift+A (each goes to the piece it's inside)")
        else:
            self.statusMessage.emit(
                "Nothing to explode: the selection has no stitch holes")

    def _explode(self, res, style, group_id=None, mirrored=False):
        """Loose holes for ``res``. ``group_id`` keeps them in the group of
        the shape / seam they came from, so they still move with the piece.
        ``mirrored``: they came off a mirrored piece, whose slits slant the
        other way -- keep them slanting as they were drawn."""
        from leathercad.holes import mirrored_slit_angle
        slit_angle = mirrored_slit_angle(style.slit_angle, mirrored)
        items = []
        for h in res.holes:
            lh = LooseHole(
                point=h.point, tangent=h.tangent,
                hole_style=style.hole_style, hole_diameter=style.hole_diameter,
                slit_length=style.slit_length, slit_angle=slit_angle,
                layer="Stitch", group_id=group_id)
            self.doc.add_hole(lh)
            items.append(self._add_item(HoleItem(lh, self)))
        return items

    # -- convert a parametric shape into editable nodes ----------------
    def convert_to_nodes(self) -> None:
        """Turn the selected parametric shape (rect/rounded/ellipse/circle) into
        a Polygon/PathShape whose nodes you can drag, then show its nodes."""
        shapes = [it for it in self.selected_items() if isinstance(it, ShapeItem)]
        if len(shapes) != 1:
            self.statusMessage.emit("Select one shape to convert to nodes")
            return
        it = shapes[0]
        sh = it.model
        if isinstance(sh, (Polygon, PathShape, EditablePath)):
            self.enter_vertex_edit(it)   # already has nodes
            return

        if isinstance(sh, Rectangle) and sh.corner_radius <= 0:
            hw, hh = sh.width / 2.0, sh.height / 2.0
            new = Polygon(points=[Vec2(-hw, -hh), Vec2(hw, -hh),
                                  Vec2(hw, hh), Vec2(-hw, hh)],
                          close_path=True, sharp_corners=True)
        elif isinstance(sh, Rectangle):                 # rounded rect: keep arcs
            new = EditablePath.from_rounded_rect(sh.width, sh.height, sh.corner_radius)
        elif isinstance(sh, Ellipse) and abs(sh.rx - sh.ry) < 1e-9:  # circle: exact arcs
            new = EditablePath.from_ellipse(sh.rx, sh.ry)
        else:                                           # true ellipse etc: flatten
            path = sh.local_path()
            pts = path.flatten()
            closed = path.closed
            if closed and len(pts) > 1 and (pts[0] - pts[-1]).length() < 1e-9:
                pts = pts[:-1]
            new = PathShape(points=[Vec2(p.x, p.y) for p in pts], close_path=closed)
        # preserve everything else (name, guide flag, fold, group...)
        new.transform = sh.transform
        copy_shape_attrs(sh, new, holes=True)
        new.stitch = sh.stitch
        new.shape_id = sh.shape_id      # dimensions attached to it stay attached

        idx = self.doc.shapes.index(sh)
        self.doc.shapes[idx] = new
        self._remove_item(it)
        new_item = self._add_item(ShapeItem(new, self))
        self.scene_obj.clearSelection()
        new_item.setSelected(True)
        self.enter_vertex_edit(new_item)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()

    # -- break a shape into individually movable segments --------------
    # -- trim: cut the segment under the cursor back to its intersections ---
    def _trim_targets(self):
        return [it for it in self._live
                if isinstance(it, ShapeItem) and _alive(it) and it.isVisible()
                and not self.item_locked(it)]

    def _entity_for_trim(self, click: Vec2):
        """The ShapeItem whose outline passes nearest ``click`` (within a few
        px), or None."""
        best, best_d = None, float("inf")
        tol = 12.0 / max(self._zoom, 1e-3)     # ~12 px in mm
        for it in self._trim_targets():
            r = it.sceneBoundingRect()
            if (click.x < r.left() - tol or click.x > r.right() + tol
                    or click.y < r.top() - tol or click.y > r.bottom() + tol):
                continue                      # nowhere near this one
            # the outline as drawn (cached on the item)
            d = _point_polyline_dist(click, it.world_outline())
            if d < best_d:
                best_d, best = d, it
        return best if (best is not None and best_d <= tol) else None

    def _trim_cutters(self, exclude):
        """Every other outline / seam near ``exclude``, as cutters holding
        their TRUE lines, arcs and curves -- cutting against the flattened
        outline put each cut on a chord, a hair inside a curve, and left a
        nub where two curves cross at a shallow angle."""
        from leathercad.trim import Cutter, TOUCH_TOL
        near = None
        if exclude is not None:
            m = 2.0 * TOUCH_TOL + 0.5
            near = exclude.sceneBoundingRect().adjusted(-m, -m, m, m)
        cutters = []
        for it in self._live:
            if it is exclude or not _alive(it) or not it.isVisible():
                continue                  # a hidden layer cuts nothing
            if near is not None and not it.sceneBoundingRect().intersects(near):
                continue                  # too far away to cut it
            if isinstance(it, ShapeItem):
                segs = self._segments_world(it.model)
                if segs:
                    cutters.append(Cutter(segs,
                                          closed=it.model.local_path().closed))
            elif isinstance(it, StitchLineItem):
                poly = [Vec2(p.x, p.y) for p in it.line.points]
                if len(poly) >= 2:        # a closed seam cuts along its
                    cutters.append(Cutter.from_polyline(   # closing edge too
                        poly, closed=bool(getattr(it.line, "closed", False))))
        return cutters

    def _update_trim_hover(self, click: Vec2) -> None:
        """Highlight, in red, the span the Trim tool would remove for this pick."""
        from leathercad.trim import removed_cell_polyline
        it = self._entity_for_trim(click)
        poly = None
        if it is not None:
            segs = self._segments_world(it.model)
            if segs:
                closed = it.model.local_path().closed
                # cut from the outline as drawn, so the red lies ON the line
                poly = removed_cell_polyline(segs, self._trim_cutters(it),
                                             click, closed,
                                             display=it.world_outline())
        if not poly or len(poly) < 2:
            self._clear_trim_hover()
            return
        if self._trim_hover is None:
            self._trim_hover = QGraphicsPathItem()
            self._trim_hover.setZValue(999)
            self.scene_obj.addItem(self._trim_hover)
        path = QPainterPath()
        path.moveTo(poly[0].x, poly[0].y)
        for p in poly[1:]:
            path.lineTo(p.x, p.y)
        pen = QPen(QColor(230, 40, 40), 3.2)
        pen.setCosmetic(True)
        self._trim_hover.setPath(path)
        self._trim_hover.setPen(pen)
        self._trim_hover.setVisible(True)

    def _clear_trim_hover(self) -> None:
        if self._trim_hover is not None:
            self._trim_hover.setVisible(False)

    def _do_trim(self, click: Vec2) -> None:
        import copy
        from leathercad.trim import trim as _trim
        it = self._entity_for_trim(click)
        if it is None:
            self.statusMessage.emit("Trim: click on part of an outline to cut")
            return
        model = it.model
        segs = self._segments_world(model)
        if not segs:
            return
        closed = model.local_path().closed
        result = _trim(segs, self._trim_cutters(it), click, closed)

        self._suppress_commit = True
        self.doc.remove_shape(model)
        self._remove_item(it)
        made = []
        if result:
            for chain in result:
                conv = [(pts[0], pts[-1], kind,
                         (pts[1], pts[2]) if kind == "bezier"
                         else (pts[1] if kind == "arc" and len(pts) >= 3
                               else None))
                        for kind, pts in chain]
                # never re-close what was trimmed open: a loop with a small
                # span cut out ends a hair apart, and Join's 0.6 mm closed it
                # back up (the span came straight back)
                sh = _path_from_chain(conv, 1e-9, model.layer)
                # still a guide / fold / group member / named part
                copy_shape_attrs(model, sh)
                self.doc.add_shape(sh)
                made.append(self._add_item(ShapeItem(sh, self)))
            # cut in two, the longer run is the piece in its stack
            keep_placement([model], [m.model for m in made])
            self._distribute_holes([model], [m.model for m in made])
            for m in made:
                m.sync_from_model()
        self._suppress_commit = False

        self.scene_obj.clearSelection()
        for m in made:
            m.setSelected(True)
        self._clear_trim_hover()
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit("Trimmed" if result else "Removed (nothing crossed it)")

    def break_apart_selected(self) -> None:
        """Explode selected shapes into one open path per edge (lines and arcs),
        each recentred with its own transform so you can move them separately."""
        sel = self.selected_items()
        shapes = [it for it in sel if isinstance(it, ShapeItem)]
        texts = [it for it in sel if isinstance(it, TextItem)]
        if not shapes and not texts:
            self.statusMessage.emit(
                "Break apart: select an outline (or lettering) to split into "
                "its edges")
            return
        made = []
        self._suppress_commit = True
        for it in shapes:
            segs = self._segments_world(it.model)
            if len(segs) <= 1:
                continue
            # keep the stitching: bake the shape's holes into individual holes
            # (they stay exactly where they are) before splitting the outline.
            res, style = self._shape_world_holes(it.model)
            if res and res.count:
                made += self._explode(res, style, it.model.group_id,
                                      mirrored=it.model.transform.mirror_x)
            edges = []
            for kind, wpts in segs:
                new = _segment_shape(kind, wpts, it.model.layer)
                copy_shape_attrs(it.model, new)
                new.stitch = None             # its holes are loose holes now
                self.doc.add_shape(new)
                edges.append(new)
                made.append(self._add_item(ShapeItem(new, self)))
            # one edge, the longest, keeps the piece's place in its stack
            # for Join to give back to the outline
            keep_placement([it.model], edges)
            self.doc.remove_shape(it.model)
            self._remove_item(it)
        # A text explodes into one editable node path per glyph contour (decision
        # C): each closed outline becomes a Polygon on the same layer, so the
        # letters can be node-edited like any other shape.
        for it in texts:
            for contour in it.model.world_contours():
                pts = [Vec2(p.x, p.y) for p in contour]
                if (len(pts) >= 2
                        and (pts[0] - pts[-1]).length() < 1e-6):
                    pts = pts[:-1]           # drop the duplicated closing point
                if len(pts) < 3:
                    continue
                poly = Polygon(points=pts, close_path=True, sharp_corners=True,
                               transform=Transform(), layer=it.model.layer)
                self.doc.add_shape(poly)
                made.append(self._add_item(ShapeItem(poly, self)))
            self.doc.texts.remove(it.model)
            self._remove_item(it)
        self._suppress_commit = False
        if made:
            self.scene_obj.clearSelection()
            for m in made:
                m.setSelected(True)
            self.documentChangedSig.emit()
            self.selectionChangedSig.emit()
            self._emit_commit()
            self.statusMessage.emit(
                f"Broke {len(shapes) + len(texts)} into {len(made)} pieces "
                "(stitch holes are loose holes now — select it all and "
                "Ctrl+J joins it back, holes and all)")
        else:
            self.statusMessage.emit(
                "Nothing to break apart: single lines and text with no "
                "outlines stay as they are")

    # -- join / weld segments back into a continuous path --------------
    def join_selected(self, tol: float = 0.6) -> None:
        """Chain selected pieces whose endpoints coincide into continuous
        paths (arcs preserved). Disconnected pieces form separate paths.

        Only OPEN, CUT-layer segments are joined. Score / engrave / stitch
        pieces and already-closed shapes (circles, finished outlines) are left
        untouched, so selecting the whole document welds only the loose cut
        edges -- never a guide or a fold line, and never a standalone relief
        hole. Each welded path keeps the name and group of the piece that
        makes up most of it.

        Loose holes in the selection then go back to the piece they lie
        inside (see ``_hole_homes``): break a stitched part apart, select it
        all and Join, and it comes back whole with its holes attached. One
        undo step for the lot."""
        picked = self.selected_items()
        sel = [it for it in picked if isinstance(it, ShapeItem)]
        holes = [it for it in picked if isinstance(it, HoleItem)]
        shapes = [it for it in sel if self._is_open_cut(it.model)]
        if len(shapes) < 2:
            if holes:
                self._join_holes_home(sel, holes, [], None)
            elif len(sel) >= 2:
                self.statusMessage.emit(
                    "Join welds open Cut segments — select 2+ of them")
            else:
                self.statusMessage.emit("Select 2+ open cut segments to join")
            return
        layer = shapes[0].model.layer
        # collect every edge as a world-space segment (a, b, kind, mid), and
        # which piece it is an edge of (by its two ends, either way round)
        segs = []
        owner = {}

        def ends(seg):
            a, b = seg[0], seg[1]
            return tuple(sorted(((round(a.x, 6), round(a.y, 6)),
                                 (round(b.x, 6), round(b.y, 6)))))

        for it in shapes:
            for kind, wpts in self._segments_world(it.model):
                if kind == "arc":
                    seg = (wpts[0], wpts[2], "arc", wpts[1])
                elif kind == "bezier":
                    seg = (wpts[0], wpts[3], "bezier", (wpts[1], wpts[2]))
                else:
                    seg = (wpts[0], wpts[1], "line", None)
                segs.append(seg)
                owner.setdefault(ends(seg), it.model)
        made, pieces = [], []
        remaining = segs
        welded = False
        while remaining:
            chain, remaining = _chain_segments(remaining, tol)
            welded = welded or len(chain) > 1
            made.append(_path_from_chain(chain, tol, layer))
            # the pieces of the path, the one that makes up most of it first
            share = {}
            for seg in chain:
                src = owner.get(ends(seg))
                if src is not None:
                    share[id(src)] = (share.get(id(src), (0.0, src))[0]
                                      + (seg[1] - seg[0]).length(), src)
            pieces.append([src for _l, src in sorted(
                share.values(), key=lambda v: -v[0])]
                or [shapes[0].model])
        if not welded and len(made) == len(shapes):
            # no two ends met: nothing changes (rebuilding the same pieces
            # under new ids pushed an undo step that undid nothing)
            nothing = (f"Nothing to join: no two ends meet within {tol:g} mm "
                       "— move the pieces so their ends touch")
            if holes:
                self._join_holes_home(sel, holes, [], nothing)
            else:
                self.statusMessage.emit(nothing)
            return
        # each welded path is still what most of it was -- its name, its
        # group -- and stitched if its pieces were (Join dropped stitching).
        # (Every path took the first piece's, so one guide or fold line in
        # the selection made the whole outline one.)
        for m, its in zip(made, pieces):
            copy_shape_attrs(its[0], m)
            stitched = next((s for s in its if s.stitch is not None), its[0])
            m.stitch = copy.deepcopy(stitched.stitch)
        self._leather_home([it.model for it in shapes], made, tol)
        self._distribute_holes([it.model for it in shapes], made)

        self._suppress_commit = True
        for it in shapes:
            self.doc.remove_shape(it.model)
            self._remove_item(it)
        items = [self._add_item(ShapeItem(self.doc.add_shape(m), self))
                 for m in made]
        self._suppress_commit = False
        joined = (f"Joined {len(shapes)} pieces into {len(made)} path"
                  f"{'s' if len(made) != 1 else ''}")
        if holes:
            # the welded paths stand in for the pieces they were made from
            others = [it for it in sel if it not in shapes]
            self._join_holes_home(items + others, holes, items, joined)
            return
        self.scene_obj.clearSelection()
        for m in items:
            m.setSelected(True)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit(joined)

    def _leather_home(self, sources, made, tol: float) -> None:
        """After a weld, each path among ``made`` is still the leather its
        pieces were: the thickness, the leather and the place in a stack of
        a source go to the path its own line runs along. A path holds one
        of each: the first source's that has it, in the order of the
        drawing -- but a place comes with the name, the thickness and the
        leather of the source it is taken from (none, if that one has
        none), and where that leather lay it stays
        (``assembly.carry_spot``)."""
        for m in made:
            m.placed, m.thickness, m.leather = None, 0.0, ""
        lines = [m.world_polyline()[0] for m in made]
        order = {id(s): i for i, s in enumerate(self.doc.shapes)}
        for src in sorted(sources, key=lambda s: order.get(id(s), 0)):
            placed = getattr(src, "placed", None) is not None
            if not (placed or src.thickness > 0.0 or src.leather):
                continue
            segs = self._segments_world(src)
            if not segs:
                continue
            kind, wpts = segs[0]              # a point on its first edge
            on = (wpts[1] if kind == "arc" and len(wpts) == 3 else wpts[0]
                  if kind == "bezier" else
                  Vec2((wpts[0].x + wpts[-1].x) / 2.0,
                       (wpts[0].y + wpts[-1].y) / 2.0))
            near = [(_point_polyline_dist(on, ln), k)
                    for k, ln in enumerate(lines) if len(ln) >= 2]
            if not near or min(near)[0] > tol + 0.05:
                continue
            m = made[min(near)[1]]
            if placed and m.placed is None:
                # the place comes with the name, thickness and leather it
                # had: the piece is the one in the stack, not a helper line
                carry_spot(src, m)
                m.name = src.name
                m.thickness = float(src.thickness or 0.0)
                m.leather = src.leather or ""
                continue
            if m.placed is not None:
                continue                  # it is the placed piece's leather
            if src.thickness > 0.0 and not m.thickness > 0.0:
                m.thickness = src.thickness
            if src.leather and not m.leather:
                m.leather = src.leather

    def _join_holes_home(self, parts, holes, welded, joined) -> None:
        """Join's second half: the selected loose ``holes`` go back to the
        piece among ``parts`` they lie inside. ``welded`` are the paths the
        first half made (``joined`` its message, or why nothing was welded);
        sends the signals and the one undo step for both halves."""
        homes, loose = self._hole_homes(holes, parts)
        odd = self._keep_one_size(homes)
        notes = self._attach_homes(homes)
        none_inside = ("none of the selected holes is inside a selected piece"
                       if not odd else
                       "nothing attached: " + self._odd_text(odd)[0].lower()
                       + self._odd_text(odd)[1:])
        if not homes and not welded:
            self.scene_obj.clearSelection()
            self._set_selected_many(odd)
            self.statusMessage.emit(
                (joined + " · " if joined else "")
                + none_inside[0].upper() + none_inside[1:]
                + ("" if odd else " — nothing attached"))
            return
        self.scene_obj.clearSelection()
        keep = list(welded) + [it for it in homes if it not in welded]
        self._set_selected_many(keep + loose + odd)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()
        bits = [joined] if welded else []
        bits.append(self._attached_text(homes, loose, notes, odd) if homes
                    else none_inside)
        if joined and not welded:
            bits.append(joined)               # why no segments were welded
        msg = bits[0] + "".join(
            " — " + b[0].lower() + b[1:] for b in bits[1:])
        self.statusMessage.emit(msg[0].upper() + msg[1:])

    def _layer_role(self, name: str) -> str:
        lyr = self.doc.layer(name)
        return lyr.role if lyr is not None else "cut"

    def _is_open_cut(self, m) -> bool:
        """True for an OPEN cut-layer segment -- the only thing join welds.
        Excludes score/engrave/stitch layers, already-closed shapes
        (circles, ellipses, rectangles, closed polygons / paths), and guides
        and fold lines: they are no edge of a piece. A group pulled them into
        the selection with the outline, and the welded outline came out a
        guide (or a fold line) like them."""
        if self._layer_role(m.layer) != "cut":
            return False
        if getattr(m, "construction", False) or getattr(m, "is_fold_line",
                                                       False):
            return False
        if isinstance(m, (Circle, Ellipse, Rectangle)):
            return False
        return not (getattr(m, "closed", False)
                    or getattr(m, "close_path", False))

    def _segments_world(self, sh):
        """Return [(kind, [world points]), ...] -- 'line' has [a,b], 'arc'
        has [a, mid, b], 'bezier' has [a, c1, c2, b]."""
        t = sh.transform
        segs = []
        if isinstance(sh, EditablePath):
            n = len(sh.nodes)
            for i in range(len(sh.edges)):
                a = sh.nodes[i]
                b = sh.nodes[(i + 1) % n]
                e = sh.edges[i]
                if e.kind == "arc" and e.mid is not None:
                    segs.append(("arc", [t.apply(a), t.apply(e.mid), t.apply(b)]))
                elif (e.kind == "bezier" and e.c1 is not None
                      and e.c2 is not None):
                    # kept a curve -- it was taken as the straight chord
                    segs.append(("bezier", [t.apply(a), t.apply(e.c1),
                                            t.apply(e.c2), t.apply(b)]))
                else:
                    segs.append(("line", [t.apply(a), t.apply(b)]))
        elif isinstance(sh, Polygon) and sh.corner_radius > 1e-9:
            from leathercad.modify import to_editable
            return self._segments_world(to_editable(sh))   # its real arcs
        elif isinstance(sh, (Polygon, PathShape)):
            pts = sh.points
            n = len(pts)
            rng = n if getattr(sh, "close_path", False) else n - 1
            for i in range(rng):
                segs.append(("line", [t.apply(pts[i]), t.apply(pts[(i + 1) % n])]))
        elif isinstance(sh, Rectangle) and sh.corner_radius <= 0:
            hw, hh = sh.width / 2.0, sh.height / 2.0
            c = [Vec2(-hw, -hh), Vec2(hw, -hh), Vec2(hw, hh), Vec2(-hw, hh)]
            for i in range(4):
                segs.append(("line", [t.apply(c[i]), t.apply(c[(i + 1) % 4])]))
        elif isinstance(sh, Rectangle):
            ep = EditablePath.from_rounded_rect(sh.width, sh.height, sh.corner_radius)
            ep.transform = sh.transform
            return self._segments_world(ep)
        elif isinstance(sh, Ellipse) and abs(sh.rx - sh.ry) < 1e-9:
            ep = EditablePath.from_ellipse(sh.rx, sh.ry)
            ep.transform = sh.transform
            return self._segments_world(ep)
        else:  # true ellipse / other: flatten into straight segments
            pts = sh.local_path().flatten()
            for i in range(len(pts) - 1):
                segs.append(("line", [t.apply(pts[i]), t.apply(pts[i + 1])]))
        return segs

    # -- group: individual holes -> baked into a shape -----------------
    #: mm: a hole inside no selected piece still goes to one whose outline
    #: passes this close (holes along an open line, or right on an edge)
    _ATTACH_NEAR = 1.0

    def group_selected(self) -> None:
        """Attach the selected loose holes to the selected piece(s), unmoved,
        so they move with it. With ONE piece selected every hole goes to it.
        With several, each hole goes back to the piece it lies inside: after
        exploding the stitching, select everything and attach once, instead
        of a piece and its own holes at a time. Holes inside none of them
        stay loose (and stay selected)."""
        sel = self.selected_items()
        shapes = [it for it in sel if isinstance(it, ShapeItem)]
        holes = [it for it in sel if isinstance(it, HoleItem)]
        if not shapes or not holes:
            self.statusMessage.emit(
                "Attach holes: select the holes and the piece(s) they belong "
                "to — with several pieces, each hole goes to the piece it's "
                "inside")
            return
        if len(shapes) == 1:
            homes, loose = {shapes[0]: list(holes)}, []
        else:
            homes, loose = self._hole_homes(holes, shapes)
            if not homes:
                self.statusMessage.emit(
                    "None of the selected holes is inside a selected piece — "
                    "nothing attached")
                return
        odd = self._keep_one_size(homes)
        if not homes:
            self.scene_obj.clearSelection()
            self._set_selected_many(odd)
            self.statusMessage.emit(
                "Nothing attached: " + self._odd_text(odd)[0].lower()
                + self._odd_text(odd)[1:])
            return
        notes = self._attach_homes(homes)
        self.scene_obj.clearSelection()
        self._set_selected_many(list(homes) + loose + odd)
        self.documentChangedSig.emit()
        self.selectionChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit(self._attached_text(homes, loose, notes, odd))

    def _hole_homes(self, holes, shapes):
        """Where each loose hole belongs: ``({piece item: [hole items]},
        [hole items with no home])``. A hole goes to the piece it lies
        inside -- the innermost when pieces nest (a pocket laid on a panel)
        -- or, inside none, to a piece whose outline passes within
        ``_ATTACH_NEAR`` of it. Only cut-layer pieces take holes, never a
        guide or a score / engrave shape."""
        from leathercad.geometry import point_in_polygon
        from leathercad.offset import signed_area
        parts = []
        for it in shapes:
            m = it.model
            if (getattr(m, "construction", False)
                    or self._layer_role(m.layer) != "cut"):
                continue
            pts = it.world_outline()
            if len(pts) < 2:
                continue
            closed = bool(m.local_path().closed)
            box = (min(p.x for p in pts), min(p.y for p in pts),
                   max(p.x for p in pts), max(p.y for p in pts))
            area = abs(signed_area(pts)) if closed else 0.0
            parts.append((it, pts, closed, area, box))
        near = self._ATTACH_NEAR
        homes, loose = {}, []
        for h in holes:
            p = h.hole.point
            best, best_area = None, None
            for it, pts, closed, area, box in parts:
                if (closed and box[0] <= p.x <= box[2]
                        and box[1] <= p.y <= box[3]
                        and (best is None or area < best_area)
                        and point_in_polygon(p, pts)):
                    best, best_area = it, area
            if best is None:                  # inside none: on an outline?
                best_d = near
                for it, pts, closed, area, box in parts:
                    if not (box[0] - near <= p.x <= box[2] + near
                            and box[1] - near <= p.y <= box[3] + near):
                        continue
                    d = _point_polyline_dist(p, pts)
                    if d <= best_d:
                        best, best_d = it, d
            if best is None:
                loose.append(h)
            else:
                homes.setdefault(best, []).append(h)
        return homes, loose

    def _attach_homes(self, homes):
        """Attach each piece's holes (``{piece item: [hole items]}``);
        returns the notes worth showing. No signals or undo step -- the
        caller sends those once."""
        notes = []
        prev = self._suppress_commit
        self._suppress_commit = True
        try:
            for it, hs in homes.items():
                note = self._attach_holes_to(it, hs)
                if note and note not in notes:
                    notes.append(note)
        finally:
            self._suppress_commit = prev
        return notes

    def _attach_holes_to(self, shape_item, holes):
        """Bake the loose ``holes`` (HoleItems) into ``shape_item``'s piece,
        unmoved. Returns a note when they take on the piece's own hole style,
        else None."""
        sh = shape_item.model
        had_holes = bool(sh.baked_holes)
        baked = list(sh.baked_holes) if sh.baked_holes else []
        if not baked and sh.stitch is not None and sh.stitch.enabled:
            # Attached holes take over from live stitching, so carry the
            # stitching's own holes across first -- attaching one hole used to
            # leave the piece with just that hole, its seam gone.
            live = holes_for_shape(sh, self.doc)
            baked = [Hole(sh.transform.inverse_apply(h.point),
                          sh.transform.inverse_apply_dir(h.tangent))
                     for h in live.holes]
            had_holes = bool(baked)
        for h in holes:
            local = sh.transform.inverse_apply(h.hole.point)
            tan = sh.transform.inverse_apply_dir(h.hole.tangent)
            baked.append(Hole(local, tan))
            self.doc.remove_hole(h.hole)
            self._remove_item(h)
        sh.baked_holes = baked
        # baked holes render in the shape's stitch STYLE, so adopt the grouped
        # holes' style (round / slit + sizes) -- otherwise slit holes baked
        # into a round-stitched shape would come out round, and vice versa.
        # (Only when the piece had no holes of its own: its stitching keeps
        # its style -- one style covers all of a piece's holes.)
        h0 = holes[0].hole
        note = None
        if sh.stitch is None:
            sh.stitch = StitchSettings(enabled=False)
        if not had_holes:
            from leathercad.holes import mirrored_slit_angle
            sh.stitch.hole_style = h0.hole_style
            sh.stitch.hole_diameter = h0.hole_diameter
            sh.stitch.slit_length = h0.slit_length
            # a mirrored piece draws its slits slanted the other way: store
            # the angle so they come out slanting as the loose holes did
            sh.stitch.slit_angle = mirrored_slit_angle(h0.slit_angle,
                                                       sh.transform.mirror_x)
            # and the spacing they were punched at, not a default 3.85 mm
            # (what the details page and Properties say the piece is at)
            from leathercad.irons import measured_pitch, nearest_pitch
            m = measured_pitch([h.hole for h in holes])
            if m is not None:
                sh.stitch.pitch_mm = nearest_pitch(m)
        elif any(h.hole.hole_style != sh.stitch.hole_style for h in holes):
            note = (f"the holes take this piece's {sh.stitch.hole_style} "
                    "style")
        shape_item.sync_from_model()
        return note

    #: mm: holes this close in size are the same size (an imported hole's
    #: fitted diameter is a hair off; real sizes are 0.1 mm or more apart)
    _SAME_SIZE = 0.05

    @staticmethod
    def _hole_size(style: str, h) -> float:
        """A hole's size: a round one's diameter, a slit's or diamond's
        length (``h`` a LooseHole or a piece's StitchSettings)."""
        return h.hole_diameter if style == "round" else h.slit_length

    def _keep_one_size(self, homes) -> list:
        """Take out of ``homes`` ({piece item: [hole items]}) the holes of
        another size than the piece's holes will have, and return them. A
        piece draws all its holes alike, so attaching them quietly resized
        them -- a 3 mm snap hole among 1 mm stitch holes came out 1 mm, or
        all of them 3 mm when it happened to be first. The size is the
        piece's own when it has holes, else the one most of the holes share.
        Each piece's list is left with a hole of that size first."""
        from collections import Counter
        odd = []
        for it, hs in list(homes.items()):
            sh = it.model
            st = sh.stitch
            if st is not None and (sh.baked_holes or st.enabled):
                ref = (st.hole_style, self._hole_size(st.hole_style, st))
            else:
                n = Counter((h.hole.hole_style,
                             round(self._hole_size(h.hole.hole_style, h.hole),
                                   2)) for h in hs)
                ref = min(n, key=lambda k: (-n[k], k[1]))
            same, other_style = [], []
            for h in hs:
                hl = h.hole
                if hl.hole_style != ref[0]:
                    other_style.append(h)    # takes the piece's style (noted)
                elif abs(self._hole_size(ref[0], hl) - ref[1]) > self._SAME_SIZE:
                    odd.append(h)
                else:
                    same.append(h)
            if same or other_style:
                homes[it] = same + other_style
            else:
                del homes[it]
        return odd

    @staticmethod
    def _odd_text(odd) -> str:
        n = len(odd)
        sizes = sorted({round(Canvas._hole_size(h.hole.hole_style, h.hole), 2)
                        for h in odd})
        return (f"{n} hole{'s' if n != 1 else ''} of another size ("
                + ", ".join(U.fmt(v) for v in sizes)
                + ") stayed loose (still selected), as a piece's holes are "
                "all one size — for a hole to cut rather than stitch, pick a "
                "cut layer under Layer in Properties")

    @staticmethod
    def _attached_text(homes, loose, notes, odd=()) -> str:
        n = sum(len(hs) for hs in homes.values())
        k = len(homes)
        msg = (f"Attached {n} hole{'s' if n != 1 else ''} to "
               + ("the piece" if k == 1 else f"{k} pieces"))
        if loose:
            msg += (f" — {len(loose)} not inside any selected piece stayed "
                    "loose (still selected)")
        if odd:
            msg += " — " + Canvas._odd_text(odd)
        if notes:
            msg += " — " + "; ".join(notes)
        return msg

    # -- move-groups (select & move several items as one) --------------
    @staticmethod
    def _item_model(item):
        """The model object backing a scene item (shape / hole / seam / text)."""
        if isinstance(item, ShapeItem):
            return item.model
        if isinstance(item, HoleItem):
            return item.hole
        if isinstance(item, StitchLineItem):
            return item.line
        if isinstance(item, TextItem):
            return item.model
        return None

    def make_group(self) -> None:
        """Tag every selected item with a shared group_id so they select and
        move together (a real group, distinct from welding/baking)."""
        sel = self.selected_items()
        if len(sel) < 2:
            self.statusMessage.emit("Group: select two or more items")
            return
        from leathercad.shapes import _next_id
        gid = _next_id("group")
        for it in sel:
            m = self._item_model(it)
            if m is not None:
                m.group_id = gid
        self.documentChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit(
            f"Grouped {len(sel)} items — they now select and move together "
            "(Ctrl+Shift+G ungroups)")

    def ungroup_group(self) -> None:
        """Clear move-group membership from the selected items' groups."""
        gids = {self._item_model(it).group_id for it in self.selected_items()
                if self._item_model(it) is not None}
        gids.discard(None)
        if not gids:
            self.statusMessage.emit("Nothing selected is in a group")
            return
        n = 0
        for it in self.scene_obj.items():
            m = self._item_model(it)
            if m is not None and getattr(m, "group_id", None) in gids:
                m.group_id = None
                n += 1
        self.documentChangedSig.emit()
        self._emit_commit()
        self.statusMessage.emit(f"Ungrouped {n} items")

    def selection_has_group(self) -> bool:
        return any(getattr(self._item_model(it), "group_id", None)
                   for it in self.selected_items())

    # -- which item a click means ------------------------------------------
    # Every item has a pick zone a little wider than what it draws, so a thin
    # line or a 1 mm hole is easy to hit. Where zones overlap, Qt hands the
    # click to whichever item is on top -- so a guide running between two
    # holes, with a line crossing its middle, was covered end to end by
    # their zones and could not be selected at all. A click now goes to the
    # item whose drawn line or hole is NEAREST the pointer (ties to the top
    # one), and Alt+click steps on to the next item under the pointer.
    _PICKABLE = (ShapeItem, StitchLineItem, HoleItem, TextItem, DimensionItem)
    _GRIPS = (VertexHandle, ResizeHandle, RotateHandle, MoveHandle)

    @staticmethod
    def _seg_dist(px, py, ax, ay, bx, by) -> float:
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        if l2 <= 1e-18:
            return math.hypot(px - ax, py - ay)
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
        return math.hypot(px - (ax + t * dx), py - (ay + t * dy))

    def _poly_dist(self, lp: QPointF, polys, closed: bool) -> float:
        px, py = lp.x(), lp.y()
        best = float("inf")
        for poly in polys:
            n = poly.size()
            if n == 1:
                best = min(best, math.hypot(px - poly[0].x(), py - poly[0].y()))
            last = n if closed and n > 2 else n - 1
            for i in range(last):
                a, b = poly[i], poly[(i + 1) % n]
                best = min(best, self._seg_dist(px, py, a.x(), a.y(),
                                                b.x(), b.y()))
        return best

    def _pick_distance(self, it, sp: QPointF) -> float:
        """How far (mm) the scene point ``sp`` is from what ``it`` actually
        draws: its outline, its line, its hole, its letters."""
        if isinstance(it, HoleItem):
            c = it.pos()
            return max(0.0, math.hypot(sp.x() - c.x(), sp.y() - c.y())
                       - it.hole.hole_diameter / 2.0)
        lp = it.mapFromScene(sp)
        if isinstance(it, ShapeItem) and it._dot is not None:
            # a shape with no size is drawn as a mark DOT_PX round: on it
            # is on it, as on a line
            c = it._dot
            return max(0.0, math.hypot(lp.x() - c.x(), lp.y() - c.y())
                       - DOT_PX / max(self._zoom, 1e-6))
        if isinstance(it, ShapeItem):          # its outline, or its own holes
            return min(self._poly_dist(lp, [it._outline],
                                       bool(getattr(it, "_closed", True))),
                       it.hole_distance(lp))
        if isinstance(it, StitchLineItem):
            return self._poly_dist(lp, [it._poly], bool(it.line.closed))
        if isinstance(it, DimensionItem):
            return self._poly_dist(lp, [QPolygonF([it._a, it._b])], False)
        if isinstance(it, TextItem):
            return self._poly_dist(lp, it._path.toSubpathPolygons(), False)
        return float("inf")

    def pick_candidates(self, vp, *, through_grips: bool = False) -> list:
        """The items a click at viewport point ``vp`` could mean, best first:
        nearest drawn geometry, then topmost. Empty when a grip or node
        handle is on top (it always takes the click) -- unless
        ``through_grips``, which looks past them -- or nothing pickable is
        under the pointer."""
        under = self.items(vp)
        if through_grips:
            under = [i for i in under if not isinstance(i, self._GRIPS)]
        if not under or isinstance(under[0], self._GRIPS):
            return []
        sp = self.mapToScene(vp)
        tol = 0.5 / max(self._zoom, 1e-6)       # half a pixel: a tie
        seen, scored = set(), []
        for order, it in enumerate(under):
            owner = it
            while owner is not None and not isinstance(owner, self._PICKABLE):
                owner = owner.parentItem()
            if (owner is None or id(owner) in seen or not _alive(owner)
                    or not owner.flags() & QGraphicsItem.ItemIsSelectable):
                continue                         # locked layer, decoration
            seen.add(id(owner))
            scored.append((self._pick_distance(owner, sp), order, owner))
        if not scored:
            return []
        out = []
        while scored:                            # nearest; ties to the top
            dmin = min(d for d, _o, _it in scored)
            pick = min((s for s in scored if s[0] <= dmin + tol),
                       key=lambda s: s[1])
            out.append(pick[2])
            scored.remove(pick)
        return out

    def pick_item(self, vp):
        """The single item a click at ``vp`` means -- see pick_candidates --
        or whatever is on top when that has no opinion (a grip, nothing)."""
        cands = self.pick_candidates(vp)
        return cands[0] if cands else self.itemAt(vp)

    def _select_press(self, event) -> None:
        """A press with the Select tool: hand it to the item the click
        means. Qt gives it to the topmost one under the pointer, so the
        chosen item is lifted to the top just for the press (it then owns
        the drag) and put back."""
        vp = event.position().toPoint()
        self._press_vp = QPoint(vp)        # a click or a drag? (the release)
        # Ctrl / Shift / Alt pick among the things drawn here: the square in
        # the middle of the selection doesn't stand in the way of that
        past = (bool(event.modifiers() & (Qt.ControlModifier
                                          | Qt.ShiftModifier
                                          | Qt.AltModifier))
                and isinstance(next(iter(self.items(vp)), None), MoveHandle))
        cands = self.pick_candidates(vp, through_grips=past)
        if (len(cands) > 1 and not cands[0].isSelected()
                and not event.modifiers() & (Qt.ControlModifier
                                             | Qt.ShiftModifier
                                             | Qt.AltModifier)):
            # Two things just as near -- a centre line drawn along a guide:
            # the one already selected is the one meant. The topmost used
            # to win, so a press on a selected line took the guide under it.
            # (Ctrl / Shift add to the selection: there it's the other.)
            sp = self.mapToScene(vp)
            tol = 0.5 / max(self._zoom, 1e-6)
            d0 = self._pick_distance(cands[0], sp)
            for k in range(1, len(cands)):
                if self._pick_distance(cands[k], sp) > d0 + tol:
                    break
                if cands[k].isSelected():
                    cands.insert(0, cands.pop(k))
                    break
        self._click_pick = None
        target = None
        say = None
        if cands and event.button() == Qt.LeftButton:
            target = cands[0]
            mods = event.modifiers()
            if mods & Qt.AltModifier and len(cands) > 1:
                target = self._next_pick(vp, cands)
            else:
                if (not mods & (Qt.ControlModifier | Qt.ShiftModifier)
                        and not target.isSelected()
                        and len(self.selected_items()) > 1):
                    sel = [c for c in cands if c.isSelected()]
                    if sel:
                        # pressing inside a multi-selection drags all of it;
                        # if it turns out a plain click, the release selects
                        # the nearest item instead (see mouseReleaseEvent)
                        self._click_pick = target
                        target = sel[0]
                if len(cands) > 1:
                    self._pick_cycle = (QPointF(vp), [id(c) for c in cands], 0)
            if len(cands) > 1 and self._click_pick is None:
                say = target
        if target is None or target is self.items(vp)[0]:
            super().mousePressEvent(event)
        else:
            z = target.zValue()
            target.setZValue(1e9)
            try:
                super().mousePressEvent(event)
            finally:
                if _alive(target):
                    target.setZValue(z)
        if say is not None:
            self._say_pick(say, cands)

    def _next_pick(self, vp, cands):
        """Alt+click: the item after the one picked last time at this spot
        (wrapping round), or the second-nearest on a first Alt+click."""
        cyc = getattr(self, "_pick_cycle", None)
        ids = [id(c) for c in cands]
        i = 0
        if cyc is not None:
            p, last_ids, last_i = cyc
            near = abs(p.x() - vp.x()) <= 4 and abs(p.y() - vp.y()) <= 4
            if near and set(last_ids) == set(ids) and last_i < len(last_ids):
                cur = last_ids[last_i]
                i = ids.index(cur) if cur in ids else 0
        nxt = (i + 1) % len(cands)
        self._pick_cycle = (QPointF(vp), ids, nxt)
        return cands[nxt]

    def _say_pick(self, picked, cands) -> None:
        names = {ShapeItem: "shape", StitchLineItem: "seam", HoleItem: "hole",
                 TextItem: "lettering", DimensionItem: "dimension"}

        def name(it):
            m = getattr(it, "model", None)
            if isinstance(it, ShapeItem) and m is not None:
                if getattr(m, "construction", False):
                    return "construction line"
                if isinstance(m, PathShape) and len(m.points) == 2:
                    return "line"
                return {"rectangle": "rectangle", "circle": "circle",
                        "ellipse": "ellipse"}.get(getattr(m, "kind", ""),
                                                  "shape")
            return names.get(type(it), "item")

        self.statusMessage.emit(
            f"Selected the {name(picked)} — {len(cands)} things here; "
            "Alt+click for the next one")

    def press_select(self, item, event=None) -> bool:
        """Left-press selection. Make ``item`` (plus its move-group) the current
        selection, clearing any previous selection FIRST -- unless Ctrl/Shift is
        held for multi-select, or the item is already selected (so an existing
        multi-selection can still be dragged as one).

        Doing this on the press, before the drag begins, is what stops a
        previously-selected item from being dragged along with a freshly-pressed
        one: Qt commits its own press-selection only after our handlers run, so
        without this the stale selection is still live when the group-drag setup
        (begin_move_snap) samples it.
        """
        self._moved_during_press = False
        if self.item_locked(item):
            return False                       # a locked layer: look, don't touch
        mods = event.modifiers() if event is not None else Qt.NoModifier
        multi = bool(mods & (Qt.ControlModifier | Qt.ShiftModifier))
        # Ctrl/Shift-click toggles; on release Qt toggles just the clicked
        # item, which half-selected a group -- reassert_group_selection then
        # applies the toggle to the whole group
        self._multi_toggle = (item, item.isSelected()) if multi else None
        if not multi and not item.isSelected():
            self.scene_obj.clearSelection()
            if _alive(item):
                item.setSelected(True)
        self.select_group_of(item)
        return True

    def reassert_group_selection(self, item) -> None:
        """After a plain click (no drag), Qt re-selects ONLY the pressed item on
        release, dropping the rest of its group from the highlight. Restore the
        whole group so a template always reads (and behaves) as one object."""
        toggle, self._multi_toggle = self._multi_toggle, None
        if (self._moved_during_press or getattr(self, "_release_dragged", False)
                or not _alive(item)):
            return              # (a drag: Qt left the selection as it was)
        gid = getattr(self._item_model(item), "group_id", None)
        if toggle is not None and toggle[0] is item:
            want = not toggle[1]                 # select / deselect it ALL
            members = [item]
            if gid:
                members = [it for it in self.scene_obj.items()
                           if getattr(self._item_model(it), "group_id",
                                      None) == gid]
            self._set_selected_many(members, want)
            return
        if not item.isSelected() or not gid:
            return
        self._set_selected_many([
            it for it in self.scene_obj.items()
            if getattr(self._item_model(it), "group_id", None) == gid])

    def select_group_of(self, item) -> None:
        """On pressing a grouped item, select the whole group (itself included)
        so Qt's multi-item drag moves every member together. Driven by the mouse
        press -- NOT by selection_changed, whose cascade would re-select members
        while Qt is trying to deselect them (leaving the group 'stuck')."""
        # While node-editing an item, pressing it (a click on the line/outline
        # body, or a near-miss on a node handle) must NOT re-enable its
        # movability -- that would let the whole item drag away and leave its
        # node handles stranded behind it.
        if self._edit_owner is not None and item is self._edit_owner:
            return
        # heal any member a previous group drag left frozen, and make sure the
        # item now being pressed can move (runs on every item's press)
        self._restore_group_movability()
        if _alive(item):
            item.setFlag(QGraphicsItem.ItemIsMovable, True)
        m = self._item_model(item)
        gid = getattr(m, "group_id", None) if m is not None else None
        if not gid:
            return
        self._set_selected_many([
            it for it in self.scene_obj.items()
            if getattr(self._item_model(it), "group_id", None) == gid])

    # -- grid -----------------------------------------------------------
    def set_dark_theme(self, dark: bool) -> None:
        self.dark = bool(dark)
        if self._vb is not None:
            self._vb.dark = self.dark
            self._vb.update()
        self.viewport().update()

    def drawBackground(self, painter, rect):
        from .theme import CANVAS
        sw = CANVAS[getattr(self, "dark", False)]
        painter.fillRect(rect, sw["bg"])
        # The grid is drawn on the rulers' own ticks: a light line at every
        # small tick, a heavier one at every numbered tick, in mm or inches
        # as the rulers are. The step adapts to the zoom (ticks stay >= ~9 px
        # apart), so zooming far out never draws thousands of lines. Drawn
        # without antialiasing, like the rulers, so each line is one crisp
        # pixel in the very column (row) of its ruler tick.
        from . import units
        from .rulers import ticks
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        minor = QPen(sw["minor"], 0)
        minor.setCosmetic(True)
        major = QPen(sw["major"], 0)
        major.setCosmetic(True)
        zoom = abs(self.transform().m11()) or 1.0          # px per mm
        inches = units.is_inches()
        for x, numbered in ticks(rect.left(), rect.right(), zoom, inches):
            painter.setPen(major if numbered else minor)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        for y, numbered in ticks(rect.top(), rect.bottom(), zoom, inches):
            painter.setPen(major if numbered else minor)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        axis = QPen(sw["axis"], 0)
        axis.setCosmetic(True)
        painter.setPen(axis)
        painter.drawLine(QPointF(rect.left(), 0), QPointF(rect.right(), 0))
        painter.drawLine(QPointF(0, rect.top()), QPointF(0, rect.bottom()))
        painter.restore()
