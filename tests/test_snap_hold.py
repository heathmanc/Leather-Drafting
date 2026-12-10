"""A moved piece stays on what it snapped to when the mouse is let go.

The report: "sometimes when i move a shape when snapped onto node, when i
release the mouse, the piece shifts, not always, but enough to mess things
up sometimes ... like if i ctrl click 2 shape and move them, when i release
is when i see it happen."

Letting go of a mouse button nudges the pointer a pixel or few, and Qt
passes that on as one last move before the release. Each move snapped
afresh to whatever was nearest within reach, so with the pointer near the
edge of that reach the nudge took the piece -- and everything selected with
it -- off the corner it had snapped to, or onto a point beside it. Now what
it is snapped to holds it a little further out than the reach that caught
it, and another point takes over only once clearly nearer."""

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from leathercad.geometry import Vec2  # noqa: E402
from leathercad.shapes import PathShape, Rectangle, Transform  # noqa: E402

# a pointer position lands on a whole pixel: 1/3 mm at the zoom used here,
# where the reach that catches a point is 12 px = 4 mm, the hold 8 px more
ZOOM = 3.0
PX = 1.0 / ZOOM


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _rig(qapp, *shapes, centre=(80.0, -10.0)):
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    win = MainWindow(Document())
    win.resize(1200, 900)
    win.show()
    qapp.processEvents()
    c = win.canvas
    c.snap_to_grid = False
    for sh in shapes:
        c.doc.add_shape(sh)
    c.rebuild()
    c._zoom = ZOOM
    c._apply_zoom()
    c.centerOn(QPointF(*centre))
    qapp.processEvents()
    return win, c


def _ev(c, kind, x, y, held=True, mods=Qt.NoModifier):
    vp = QPointF(c.mapFromScene(QPointF(x, y)))
    gp = QPointF(c.viewport().mapToGlobal(vp.toPoint()))
    btn = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    return QMouseEvent(kind, vp, gp, btn,
                       Qt.LeftButton if held else Qt.NoButton, mods)


def _click(c, x, y, mods=Qt.NoModifier):
    c.mousePressEvent(_ev(c, QEvent.MouseButtonPress, x, y, True, mods))
    c.mouseReleaseEvent(_ev(c, QEvent.MouseButtonRelease, x, y, False, mods))


def _drag(c, grab, path, mods=Qt.NoModifier):
    """Press at ``grab``, move through ``path`` (scene points), let go at
    the last one -- as Qt delivers it: the nudge as the button comes up is
    the last move, and the release is where it left the pointer."""
    c.mousePressEvent(_ev(c, QEvent.MouseButtonPress, *grab, True, mods))
    for x, y in path:
        c.mouseMoveEvent(_ev(c, QEvent.MouseMove, x, y, True, mods))
    x, y = path[-1]
    c.mouseReleaseEvent(_ev(c, QEvent.MouseButtonRelease, x, y, False, mods))


# a: 60 x 40, dragged by its top-left corner (120, 20); the target is b's
# top-right corner (50, 30)
GRAB = (120.3, 19.7)
OFF = (GRAB[0] - 120.0, GRAB[1] - 20.0)


def _pointer(corner):
    """Where the pointer is when a's corner would be at ``corner``, free."""
    return (corner[0] + OFF[0], corner[1] + OFF[1])


def _towards(corner, steps=6):
    end = _pointer(corner)
    return [(GRAB[0] + (end[0] - GRAB[0]) * k / steps,
             GRAB[1] + (end[1] - GRAB[1]) * k / steps)
            for k in range(1, steps + 1)]


def _corner(a):
    return (a.transform.x - 30.0, a.transform.y + 20.0)


def _pieces():
    b = Rectangle(width=100, height=60, layer="Cut", transform=Transform(0, 0))
    a = Rectangle(width=60, height=40, layer="Cut",
                  transform=Transform(150, 0))
    return a, b


def test_let_go_with_the_pointer_nudged_off_it_stays_on_the_corner(qapp):
    """Snapped with the pointer 3 mm (9 px) off b's corner, the button let
    go with it nudged out to 4.4 mm -- past the 4 mm that catches a point.
    It used to come off the corner there: 4.4 mm out."""
    a, b = _pieces()
    win, c = _rig(qapp, b, a)
    try:
        _drag(c, GRAB, _towards((53.0, 30.0)) + [_pointer((54.4, 30.0))])
        assert _corner(a) == pytest.approx((50.0, 30.0), abs=1e-9)
    finally:
        win.hide()


def test_the_reach_that_catches_a_point_is_as_it_was(qapp):
    """Taken straight to 4.4 mm off the corner it is not caught there."""
    a, b = _pieces()
    win, c = _rig(qapp, b, a)
    try:
        _drag(c, GRAB, _towards((54.4, 30.0)))
        assert _corner(a)[0] == pytest.approx(54.4, abs=PX)
    finally:
        win.hide()


def test_two_shapes_ctrl_clicked_and_moved_stay_on_the_corner(qapp):
    """The report's case: two shapes picked with Ctrl+click and moved
    together, a's corner snapped onto b's, the button let go with the
    pointer nudged -- both used to jump 4.3 mm."""
    a, b = _pieces()
    other = Rectangle(width=40, height=30, layer="Cut",
                      transform=Transform(150, -60))
    win, c = _rig(qapp, b, a, other)
    try:
        _click(c, 150.0, 20.0, Qt.ControlModifier)       # a's top edge
        _click(c, 150.0, -75.0, Qt.ControlModifier)      # the other's bottom
        picked = {id(c._item_model(it)) for it in c.selected_items()}
        assert picked == {id(a), id(other)}
        _drag(c, GRAB, _towards((53.0, 30.0)) + [_pointer((54.4, 30.0))])
        assert _corner(a) == pytest.approx((50.0, 30.0), abs=1e-9)
        # the other came along by just as much
        assert other.transform.x == pytest.approx(a.transform.x, abs=1e-9)
        assert other.transform.y == pytest.approx(a.transform.y - 60.0,
                                                  abs=1e-9)
    finally:
        win.hide()


def test_pulled_clearly_away_it_comes_off(qapp):
    """Held only a little further than it was caught: taken 8 mm (24 px)
    off, it goes where the pointer puts it."""
    a, b = _pieces()
    win, c = _rig(qapp, b, a)
    try:
        _drag(c, GRAB, _towards((53.0, 30.0)) + [_pointer((58.0, 30.0))])
        assert _corner(a)[0] == pytest.approx(58.0, abs=PX)
        assert _corner(a)[1] == pytest.approx(30.0, abs=PX)
    finally:
        win.hide()


def test_a_point_close_by_takes_over_only_once_clearly_nearer(qapp):
    """Another corner 3 mm from b's: a nudge that leaves it a little
    nearer keeps the piece where it snapped (it used to hop across), and
    taken over to it, the piece goes onto it."""
    a, b = _pieces()
    near = Rectangle(width=10, height=10, layer="Cut",
                     transform=Transform(58, 35))          # a corner (53, 30)
    win, c = _rig(qapp, b, near, a)
    try:
        # on b's corner, then nudged to 1.8 mm from it, 1.2 mm from the other
        _drag(c, GRAB, _towards((51.0, 30.0)) + [_pointer((51.8, 30.0))])
        assert _corner(a) == pytest.approx((50.0, 30.0), abs=1e-9)
    finally:
        win.hide()
    a, b = _pieces()
    near = Rectangle(width=10, height=10, layer="Cut",
                     transform=Transform(58, 35))
    win, c = _rig(qapp, b, near, a)
    try:
        # on b's corner, then taken on to 0.2 mm from the other
        _drag(c, GRAB, _towards((51.0, 30.0)) + [_pointer((52.8, 30.0))])
        assert _corner(a) == pytest.approx((53.0, 30.0), abs=1e-9)
    finally:
        win.hide()


def _guide(a, b):
    """A construction line from ``a`` to ``b``, placed at its middle."""
    cx, cy = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    return PathShape(points=[Vec2(a[0] - cx, a[1] - cy),
                             Vec2(b[0] - cx, b[1] - cy)],
                     close_path=False, construction=True, layer="Cut",
                     transform=Transform(x=cx, y=cy))


def test_on_a_guide_line_a_nudge_off_it_leaves_it_on_the_line(qapp):
    """Landed on a construction line anywhere along it, the button let go
    with the pointer nudged to 4.6 mm off the line: still on it."""
    a, _b = _pieces()
    rail = _guide((100, -200), (100, 200))
    win, c = _rig(qapp, a, rail, centre=(110.0, 10.0))
    try:
        _drag(c, GRAB, _towards((101.9, 24.0)) + [_pointer((104.6, 24.0))])
        assert _corner(a)[0] == pytest.approx(100.0, abs=1e-9)
        assert _corner(a)[1] == pytest.approx(24.0, abs=PX)
    finally:
        win.hide()
