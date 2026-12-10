"""A shape with no size can be seen, picked and deleted.

The report: "show lines with no length so i can delete". Eight lines whose
two ends were in one place had sat in a drawing unseen: nothing was drawn
for them, and a click or a box went straight through them -- the band round
an outline that picks it had no area, and the path behind them, having
dropped every edge of no length, had no points at all. They were still in
it: the 1:1 PDF listed them as a piece, eight of it, 0 x 0 mm.

Now such a shape -- a line of no length, a circle of no radius, a path of
no points -- is drawn as a ring with a cross through it, the same size on
screen at any zoom, and that mark is what a click or a box picks."""

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from leathercad.geometry import Vec2  # noqa: E402
from leathercad.shapes import (Circle, PathShape, Rectangle,  # noqa: E402
                               Transform)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _rig(qapp, *shapes, zoom=2.0, centre=(0.0, 0.0)):
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    win = MainWindow(Document())
    win.resize(1000, 800)
    win.show()
    qapp.processEvents()
    c = win.canvas
    for sh in shapes:
        c.doc.add_shape(sh)
    c.rebuild()
    c._zoom = zoom
    c._apply_zoom()
    c.centerOn(QPointF(*centre))
    qapp.processEvents()
    return win, c


def _item(c, shape):
    from leathercad_app.items import ShapeItem
    return next(it for it in c.scene_obj.items()
                if isinstance(it, ShapeItem) and it.model is shape)


def _send(c, kind, vp, held):
    v = c.viewport()
    btn = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    QApplication.sendEvent(v, QMouseEvent(
        kind, QPointF(vp), QPointF(v.mapToGlobal(QPointF(vp))), btn,
        Qt.LeftButton if held else Qt.NoButton, Qt.NoModifier))
    QApplication.processEvents()


def _line_of_no_length(x, y):
    """A line drawn with both ends in one place, at (x, y)."""
    return PathShape(points=[Vec2(0.0, 0.0), Vec2(0.0, 0.0)],
                     close_path=False, layer="Cut", transform=Transform(x, y))


def test_a_line_of_no_length_is_marked_where_it_is(qapp):
    stray = _line_of_no_length(30.0, -20.0)
    win, c = _rig(qapp, stray)
    try:
        it = _item(c, stray)
        assert it._dot is not None
        at = it.mapToScene(it._dot)
        assert (at.x(), at.y()) == pytest.approx((30.0, -20.0))
        assert "no length" in it.toolTip()
        assert "Delete" in it.toolTip()
        # its mark is drawn: the layer's red, round where it is
        img = c.viewport().grab().toImage()
        vp = c.mapFromScene(at)
        red = sum(1 for dx in range(-9, 10) for dy in range(-9, 10)
                  if (lambda q: q.red() > 180 and q.green() < 120
                      and q.blue() < 120)(img.pixelColor(vp.x() + dx,
                                                         vp.y() + dy)))
        assert red >= 12
    finally:
        win.hide()


def test_a_box_round_it_picks_it_and_it_can_be_deleted(qapp):
    stray = _line_of_no_length(30.0, -20.0)
    piece = Rectangle(width=40, height=30, layer="Cut",
                      transform=Transform(-40, 0))
    win, c = _rig(qapp, stray, piece)
    try:
        a = c.mapFromScene(QPointF(20.0, -10.0))
        b = c.mapFromScene(QPointF(40.0, -30.0))
        _send(c, QEvent.MouseButtonPress, a, True)
        for k in range(1, 11):
            _send(c, QEvent.MouseMove,
                  QPointF(a.x() + (b.x() - a.x()) * k / 10,
                          a.y() + (b.y() - a.y()) * k / 10), True)
        _send(c, QEvent.MouseButtonRelease, b, False)
        assert [c._item_model(i) for i in c.selected_items()] == [stray]
        c.delete_selected()
        assert stray not in c.doc.shapes
        assert piece in c.doc.shapes
    finally:
        win.hide()


def test_a_click_on_its_mark_picks_it(qapp):
    stray = _line_of_no_length(30.0, -20.0)
    win, c = _rig(qapp, stray)
    try:
        vp = c.mapFromScene(QPointF(30.0, -20.0))
        on_ring = QPointF(vp.x() + 5, vp.y())     # 5 px off its middle
        _send(c, QEvent.MouseButtonPress, on_ring, True)
        _send(c, QEvent.MouseButtonRelease, on_ring, False)
        assert [c._item_model(i) for i in c.selected_items()] == [stray]
    finally:
        win.hide()


def test_the_mark_is_the_same_size_on_screen_at_any_zoom(qapp):
    stray = _line_of_no_length(0.0, 0.0)
    win, c = _rig(qapp, stray, zoom=0.25)
    try:
        it = _item(c, stray)
        far_out = it.shape().boundingRect().width() * c._zoom
        c._zoom = 8.0
        c._apply_zoom()
        qapp.processEvents()
        close_in = it.shape().boundingRect().width() * c._zoom
        assert far_out == pytest.approx(close_in, rel=0.05)
        assert close_in >= 10.0                        # pixels across
        # and its box holds it, however far out
        assert it.boundingRect().width() * c._zoom >= close_in
    finally:
        win.hide()


def test_a_circle_of_no_radius_and_a_path_of_no_points_are_marked(qapp):
    dot = Circle(rx=0.0, ry=0.0, layer="Cut", transform=Transform(10, 10))
    empty = PathShape(points=[], close_path=False, layer="Cut",
                      transform=Transform(-15, 5))
    win, c = _rig(qapp, dot, empty)
    try:
        for shape, where in ((dot, (10.0, 10.0)), (empty, (-15.0, 5.0))):
            it = _item(c, shape)
            assert it._dot is not None
            at = it.mapToScene(it._dot)
            assert (at.x(), at.y()) == pytest.approx(where)
        assert "no size" in _item(c, dot).toolTip()
    finally:
        win.hide()


def test_its_mark_is_where_its_points_are_and_inside_its_box(qapp):
    """Both ends in one place away from the line's own origin: the mark
    is there, and the item's box (what is repainted) holds all of it."""
    stray = PathShape(points=[Vec2(12.0, -7.0), Vec2(12.0, -7.0)],
                      close_path=False, layer="Cut",
                      transform=Transform(30.0, -20.0))
    win, c = _rig(qapp, stray)
    try:
        it = _item(c, stray)
        at = it.mapToScene(it._dot)
        assert (at.x(), at.y()) == pytest.approx((42.0, -27.0))
        assert it.boundingRect().contains(it.shape().boundingRect())
    finally:
        win.hide()


def test_a_short_line_that_has_a_length_is_drawn_as_a_line(qapp):
    short = PathShape(points=[Vec2(0.0, 0.0), Vec2(0.5, 0.0)],
                      close_path=False, layer="Cut", transform=Transform(0, 0))
    win, c = _rig(qapp, short)
    try:
        it = _item(c, short)
        assert it._dot is None
        assert it.toolTip() == ""
    finally:
        win.hide()
