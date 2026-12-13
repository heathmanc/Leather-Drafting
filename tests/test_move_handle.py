"""The filled square in the middle of the selection moves all of it.

The request: "lightburn has a center handle that allow you to move the
group/shape. i'd like something like that. it puts a filled square in the
center" -- and "it still needs to be able to drag like it does now, this is
in addition to". So: whatever is selected has a square at its exact centre;
dragged, everything selected moves with it and the centre is what snaps. A
piece dragged by its outline moves, and snaps, as it always has."""

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from leathercad.geometry import Vec2  # noqa: E402
from leathercad.holes import LooseHole  # noqa: E402
from leathercad.shapes import (Circle, PathShape, Rectangle,  # noqa: E402
                               Transform)
from leathercad.stitchline import StitchLine  # noqa: E402

ZOOM = 4.0          # the reach that catches a point is 12 px = 3 mm


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def rig(qapp):
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    win = MainWindow(Document())
    win.resize(1300, 950)
    win.show()
    qapp.processEvents()
    c = win.canvas
    c.snap_to_grid = False
    c.commits = []
    c.commitRequested.connect(lambda: c.commits.append(1))

    def load(*shapes, holes=(), seams=()):
        for s in shapes:
            c.doc.add_shape(s)
        c.doc.holes.extend(holes)
        c.doc.stitch_lines.extend(seams)
        c.rebuild()
        c._zoom = ZOOM
        c._apply_zoom()
        c.centerOn(QPointF(40, 0))
        qapp.processEvents()
        return c
    yield load
    win.hide()


def _ev(c, kind, x, y, held=True, mods=Qt.NoModifier):
    vp = QPointF(c.mapFromScene(QPointF(x, y)))
    gp = QPointF(c.viewport().mapToGlobal(vp.toPoint()))
    btn = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    return QMouseEvent(kind, vp, gp, btn,
                       Qt.LeftButton if held else Qt.NoButton, mods)


def _click(c, x, y, mods=Qt.NoModifier):
    c.mousePressEvent(_ev(c, QEvent.MouseButtonPress, x, y, True, mods))
    c.mouseReleaseEvent(_ev(c, QEvent.MouseButtonRelease, x, y, False, mods))
    QApplication.processEvents()


def _drag(c, a, b, steps=8, mods=Qt.NoModifier):
    c.mousePressEvent(_ev(c, QEvent.MouseButtonPress, *a))
    for k in range(1, steps + 1):
        c.mouseMoveEvent(_ev(c, QEvent.MouseMove,
                             a[0] + (b[0] - a[0]) * k / steps,
                             a[1] + (b[1] - a[1]) * k / steps, True, mods))
    c.mouseReleaseEvent(_ev(c, QEvent.MouseButtonRelease, *b, False, mods))
    QApplication.processEvents()


def _items(c, *models):
    by = {id(c._item_model(it)): it for it in c._live}
    return [by[id(m)] for m in models]


def _select(c, *models):
    c.scene_obj.clearSelection()
    for it in _items(c, *models):
        it.setSelected(True)
    QApplication.processEvents()


def _rect(x, y, w=40.0, h=20.0, **kw):
    return Rectangle(width=w, height=h, layer="Cut",
                     transform=Transform(x, y), **kw)


def _guide(*pts):
    g = PathShape(points=[Vec2(*p) for p in pts], layer="Cut")
    g.construction = True
    return g


def _at(m):
    return (m.transform.x, m.transform.y)


def test_a_selected_piece_has_the_square_at_its_centre(rig):
    r = _rect(10, 5)
    c = rig(r)
    assert c._move_handle is None
    _select(c, r)
    h = c._move_handle
    assert h.isVisible() and (h.at.x, h.at.y) == pytest.approx((10, 5))
    c.scene_obj.clearSelection()
    QApplication.processEvents()
    assert c._move_handle is None


def test_dragging_the_square_moves_the_piece_once_committed(rig):
    r = _rect(0, 0)
    c = rig(r)
    _select(c, r)
    _drag(c, (0, 0), (33, 12))
    assert _at(r) == pytest.approx((33, 12), abs=0.3)
    h = c._move_handle
    assert (h.at.x, h.at.y) == pytest.approx(_at(r), abs=1e-9)
    assert len(c.commits) == 1
    assert _items(c, r)[0].isSelected()
    assert c._active_resize is None and c._group_drag is None


def test_the_centre_lands_exactly_on_a_construction_lines_middle(rig):
    """Pressed off the square's middle, let go off the guide's middle: the
    piece's centre is on it all the same."""
    g = _guide((60, -30), (80, 30))            # its middle: (70, 0)
    r = _rect(0, 0)
    c = rig(g, r)
    _select(c, r)
    _drag(c, (0.75, 0.5), (71.5, 1.5))
    assert _at(r) == pytest.approx((70, 0), abs=1e-9)


def test_a_slot_and_its_centre_line_are_held_by_the_slots_centre(rig):
    """The belt slot moved with the construction line through it: the line,
    longer one way than the other, doesn't pull the square off the slot."""
    target = _guide((60, -30), (80, 30))
    slot = _rect(0, 0, w=6, h=40, corner_radius=3)
    line = _guide((0, -60), (0, 25))
    c = rig(target, slot, line)
    _select(c, slot, line)
    h = c._move_handle
    assert (h.at.x, h.at.y) == pytest.approx((0, 0), abs=1e-9)
    _drag(c, (0, 0), (71, 1))
    assert _at(slot) == pytest.approx((70, 0), abs=1e-9)
    assert _at(line) == pytest.approx((70, 0), abs=1e-9)


def test_everything_selected_moves_together(rig):
    """Two pieces, a loose hole and a seam: all by the same amount, the
    seam's points written back."""
    a, b = _rect(0, 0), _rect(50, 10)
    hole = LooseHole(Vec2(25, 25), hole_diameter=3.0)
    seam = StitchLine(points=[Vec2(0, -20), Vec2(50, -20)])
    c = rig(a, b, holes=[hole], seams=[seam])
    _select(c, a, b, hole, seam)
    h = c._move_handle
    start = (h.at.x, h.at.y)
    assert start == pytest.approx((25, 2.5))   # -20..70 by -20..25
    _drag(c, start, (start[0] + 20, start[1] - 10))
    d = a.transform.x, a.transform.y
    assert d == pytest.approx((20, -10), abs=0.3)
    assert _at(b) == pytest.approx((50 + d[0], 10 + d[1]), abs=1e-9)
    assert (hole.point.x, hole.point.y) == pytest.approx(
        (25 + d[0], 25 + d[1]), abs=1e-9)
    assert (seam.points[1].x, seam.points[1].y) == pytest.approx(
        (50 + d[0], -20 + d[1]), abs=1e-9)
    assert len(c.commits) == 1


def test_a_group_moves_whole(rig):
    a, b = _rect(0, 0), _rect(50, 0)
    a.group_id = b.group_id = "g1"
    c = rig(a, b)
    _click(c, -20, 4)                          # a's left side: both
    h = c._move_handle
    assert (h.at.x, h.at.y) == pytest.approx((25, 0))
    _drag(c, (25, 0), (25, 30))
    assert _at(b)[1] == pytest.approx(30, abs=0.3)
    assert _at(b)[0] - _at(a)[0] == pytest.approx(50, abs=1e-9)
    assert _at(a)[1] == pytest.approx(_at(b)[1], abs=1e-9)


def test_dragged_by_its_outline_a_piece_moves_and_snaps_as_before(rig):
    """In addition to, not instead of: grabbed by its corner it still snaps
    by that corner, and the square comes along."""
    b, a = _rect(0, 0), _rect(80, 0)
    c = rig(b, a)
    _drag(c, (60, 10), (21, 11))               # a's top left -> b's top right
    assert _at(a) == pytest.approx((40, 0), abs=1e-9)
    h = c._move_handle
    assert (h.at.x, h.at.y) == pytest.approx((40, 0), abs=1e-9)
    assert len(c.commits) == 1


def test_a_ctrl_clicked_pair_still_drags_by_the_outline(rig):
    b, a, a2 = _rect(0, 0), _rect(80, 0), _rect(80, 40)
    c = rig(b, a, a2)
    _click(c, 95, 10)
    _click(c, 95, 50, Qt.ControlModifier)
    assert len(c.selected_items()) == 2
    _drag(c, (60, 10), (21, 11))
    assert _at(a) == pytest.approx((40, 0), abs=1e-9)
    assert _at(a2) == pytest.approx((40, 40), abs=1e-9)
    h = c._move_handle
    assert (h.at.x, h.at.y) == pytest.approx((40, 20), abs=1e-9)


def test_ctrl_held_while_dragging_moves_without_snapping(rig):
    g = _guide((60, -30), (80, 30))
    r = _rect(0, 0)
    c = rig(g, r)
    _select(c, r)
    _drag(c, (0, 0), (71.5, 1.5), mods=Qt.ControlModifier)
    assert _at(r) == pytest.approx((71.5, 1.5), abs=0.3)
    assert _at(r) != pytest.approx((70, 0), abs=0.5)


def test_with_node_snapping_off_it_moves_all_the_same(rig):
    a, b = _rect(0, 0), _rect(50, 0)
    c = rig(a, b)
    c.snap_to_nodes = False
    _select(c, a, b)
    _drag(c, (25, 0), (40, 12))
    assert _at(a) == pytest.approx((15, 12), abs=0.3)
    assert _at(b)[0] - _at(a)[0] == pytest.approx(50, abs=1e-9)
    assert len(c.commits) == 1


def test_a_click_that_wobbles_moves_nothing(rig):
    r = _rect(0.1, 0.1)
    c = rig(r)
    _select(c, r)
    _drag(c, (0, 0), (0.5, 0))                 # 2 px
    assert _at(r) == (0.1, 0.1)
    assert not c.commits and _items(c, r)[0].isSelected()


def test_a_click_on_the_square_picks_what_is_under_it(rig):
    strap = _rect(0, 0, w=100, h=40)
    slot = Circle(rx=1.0, ry=1.0, layer="Cut", transform=Transform(0, 0))
    c = rig(strap, slot)
    _select(c, strap)
    _click(c, 0, 0)
    assert [it.model for it in c.selected_items()] == [slot]


def test_ctrl_click_adds_what_is_under_the_square(rig):
    strap = _rect(0, 0, w=100, h=40)
    slot = Circle(rx=1.0, ry=1.0, layer="Cut", transform=Transform(0, 0))
    c = rig(strap, slot)
    _select(c, strap)
    _click(c, 0, 0, Qt.ControlModifier)
    assert {id(it.model) for it in c.selected_items()} == {
        id(strap), id(slot)}


def test_it_hides_while_the_piece_is_tiny_on_screen(rig):
    r = Circle(rx=1.5, ry=1.5, layer="Cut", transform=Transform(0, 0))
    c = rig(r)
    _select(c, r)                              # 12 px across
    assert not c._move_handle.isVisible()
    c._zoom = 20.0
    c._apply_zoom()
    assert c._move_handle.isVisible()


def test_it_is_not_there_while_editing_nodes(rig):
    p = PathShape(points=[Vec2(0, 0), Vec2(40, 0), Vec2(40, 30)], layer="Cut")
    c = rig(p)
    _select(c, p)
    assert c._move_handle is not None
    c.enter_vertex_edit(_items(c, p)[0])
    QApplication.processEvents()
    assert c._move_handle is None


def test_it_follows_a_nudge_a_resize_and_a_turn(rig):
    r = _rect(0, 0)
    c = rig(r)
    _select(c, r)
    c.nudge_selected(5, 0)
    assert c._move_handle.at.x == pytest.approx(5)
    grip = next(g for g in c._resize_handles
                if getattr(g, "grip", None) == (1, 0))
    grip._apply_resize(Vec2(45, 0))            # -15 .. 45
    assert c._move_handle.at.x == pytest.approx(15)
    c.rotate_selected(90)
    QApplication.processEvents()
    assert c._move_handle.at.x == pytest.approx(15)


def test_undo_in_the_middle_of_a_drag(rig):
    """The scene is rebuilt under the drag: no crash, nothing left armed."""
    r = _rect(0, 0)
    c = rig(r)
    _select(c, r)
    c.mousePressEvent(_ev(c, QEvent.MouseButtonPress, 0, 0))
    c.mouseMoveEvent(_ev(c, QEvent.MouseMove, 20, 0))
    c.rebuild()
    c.mouseMoveEvent(_ev(c, QEvent.MouseMove, 30, 0))
    c.mouseReleaseEvent(_ev(c, QEvent.MouseButtonRelease, 30, 0, False))
    QApplication.processEvents()
    assert c._group_drag is None and c._active_resize is None
    _select(c, r)
    at = _at(r)
    _drag(c, at, (at[0], 25))
    assert _at(r)[1] == pytest.approx(25, abs=0.3)
