"""Centring a piece on construction lines.

The report: "on the top piece with the belt holes, i drafted to construction
lines. i am moving as a group, the right belt hole and the center
construction line ... to where the angled construction line is and centering
it on that node. when i release, everything shifts a small amount" -- "this
happens with mid point snapping with construction lines. this is why my
holes didn't line up" -- "also, sometimes after releasing a click the item
behind gets selected".

* A construction line grabbed further than 10 px from its ends and middle
  snapped by the spot grabbed, so a guide could be laid through a point
  anywhere along it. Zoomed in to centre a slot, a line across the slot
  grabbed a millimetre off its middle snapped by that spot: the spot landed
  on the other guide's middle, the slot's centre a millimetre beside it,
  with the snap mark looking right. Now within 40 px of a point it snaps by
  the point.
* A press inside a multi-selection nearer something unselected goes to the
  selection (so a drag moves it all) and, if it turns out a click, selects
  the nearer thing. "A click" was "nothing moved" -- and a drag that a snap
  held still moves nothing, so letting it go selected the thing behind. A
  click is now a release within 3 px of the press.
* Two things just as near -- the slot's centre line lying on the guide --
  went to the topmost, so a press on the selected centre line took the guide
  under it. A plain press now keeps the one already selected."""

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from leathercad.geometry import Vec2  # noqa: E402
from leathercad.shapes import Circle, PathShape, Rectangle, Transform  # noqa: E402

ZOOM = 20.0                      # zoomed in to centre: 1 px = 0.05 mm


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _rig(qapp, *shapes, centre=(10.0, 0.0)):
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


def _guide(a, b, **kw):
    cx, cy = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    return PathShape(points=[Vec2(a[0] - cx, a[1] - cy),
                             Vec2(b[0] - cx, b[1] - cy)],
                     close_path=False, construction=True, layer="Cut",
                     transform=Transform(x=cx, y=cy), **kw)


def _slot(x, y, **kw):
    return Rectangle(width=7.0, height=47.0, corner_radius=3.5, layer="Cut",
                     transform=Transform(x, y), **kw)


def _send(c, kind, x, y, held=True, mods=Qt.NoModifier):
    vp = QPointF(c.mapFromScene(QPointF(x, y)))
    v = c.viewport()
    btn = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    QApplication.sendEvent(v, QMouseEvent(
        kind, vp, QPointF(v.mapToGlobal(vp.toPoint())), btn,
        Qt.LeftButton if held else Qt.NoButton, mods))
    QApplication.processEvents()


def _click(c, x, y, mods=Qt.NoModifier):
    _send(c, QEvent.MouseButtonPress, x, y, True, mods)
    _send(c, QEvent.MouseButtonRelease, x, y, False, mods)


def _select(c, *models):
    c.scene_obj.clearSelection()
    for it in c.scene_obj.items():
        if c._item_model(it) in models:
            it.setSelected(True)
    QApplication.processEvents()


def _selected(c):
    return {id(c._item_model(it)) for it in c.selected_items()}


def test_a_line_across_a_slot_grabbed_off_its_middle_snaps_by_its_middle(qapp):
    """The slot and its centre line, grabbed on the line 0.8 mm (16 px)
    off its middle, let go with the middle 0.5 mm from the other guide's
    middle: the middle is on it. It used to snap by the spot grabbed -- 0.3
    mm from the guide's middle, so it caught first -- leaving the slot's
    centre 0.8 mm beside it."""
    slot = _slot(20.0, 0.0)
    across = _guide((16.5, 0.0), (23.5, 0.0))
    rail = _guide((-15.0, -0.5), (15.0, -0.5))      # its middle (0, -0.5)
    win, c = _rig(qapp, slot, across, rail)
    try:
        _select(c, slot, across)
        grab = (19.2, 0.0)
        end = (-0.3, -0.5)          # the middle 0.5 mm right of the rail's
        _send(c, QEvent.MouseButtonPress, *grab)
        for k in range(1, 9):
            _send(c, QEvent.MouseMove, grab[0] + (end[0] - grab[0]) * k / 8,
                  grab[1] + (end[1] - grab[1]) * k / 8)
        _send(c, QEvent.MouseButtonRelease, *end, held=False)
        assert (across.transform.x, across.transform.y) == (
            pytest.approx(0.0, abs=1e-9), pytest.approx(-0.5, abs=1e-9))
        assert (slot.transform.x, slot.transform.y) == (
            pytest.approx(0.0, abs=1e-9), pytest.approx(-0.5, abs=1e-9))
    finally:
        win.hide()


def test_a_guide_grabbed_far_from_its_points_still_snaps_by_the_spot(qapp):
    """(As before: further than 40 px from any point, the spot grabbed.)"""
    line = _guide((0.0, 0.0), (20.0, 0.0))          # 400 px long here
    post = Circle(rx=1.0, ry=1.0, layer="Cut", transform=Transform(5.0, -3.0))
    win, c = _rig(qapp, line, post)
    try:
        grab = (4.0, 0.0)            # 80 px from its end, 120 from its middle
        _send(c, QEvent.MouseButtonPress, *grab)
        assert c._move_src_kind == "line"
        end = (5.1, -2.95)           # the spot to the circle's centre
        for k in range(1, 7):
            _send(c, QEvent.MouseMove, grab[0] + (end[0] - grab[0]) * k / 6,
                  grab[1] + (end[1] - grab[1]) * k / 6)
        _send(c, QEvent.MouseButtonRelease, *end, held=False)
        # the spot grabbed, 4 mm along it, is on the circle's centre
        assert (line.transform.x - 10.0 + 4.0, line.transform.y) == (
            pytest.approx(5.0, abs=1e-9), pytest.approx(-3.0, abs=1e-9))
    finally:
        win.hide()


def test_a_drag_a_snap_held_still_does_not_select_what_is_behind(qapp):
    """The slot and its centre line selected, sitting on a circle's centre;
    a guide runs a hair (1 px) beside the centre line, so a press there is
    nearer the guide. Dragged 8 px and held on the centre by the snap,
    nothing moved -- and letting go selected the guide."""
    slot = _slot(0.0, 0.0)
    across = _guide((-3.5, 0.0), (3.5, 0.0))
    mark = Circle(rx=1.0, ry=1.0, layer="Cut", transform=Transform(0.0, 0.0))
    beside = _guide((-20.0, 0.05), (20.0, 0.05))
    win, c = _rig(qapp, slot, across, mark, beside, centre=(0.0, 0.0))
    try:
        _select(c, slot, across)
        press = (1.0, 0.05)          # clear of the square in the middle
        vp = c.mapFromScene(QPointF(*press))
        assert c._item_model(c.pick_candidates(vp)[0]) is beside
        _send(c, QEvent.MouseButtonPress, *press)
        for dx in (2, 4, 6, 8):
            _send(c, QEvent.MouseMove, press[0] + dx / ZOOM, press[1])
        _send(c, QEvent.MouseButtonRelease, press[0] + 8 / ZOOM, press[1],
              held=False)
        assert (slot.transform.x, slot.transform.y) == (0.0, 0.0)
        assert _selected(c) == {id(slot), id(across)}
        # (a plain click there still means the guide)
        _click(c, *press)
        assert _selected(c) == {id(beside)}
    finally:
        win.hide()


def test_a_press_on_a_selected_line_lying_on_a_guide_keeps_the_line(qapp):
    """The centre line lies along the guide, the guide drawn later (on
    top): a click on the selected centre line used to select the guide."""
    across = _guide((-3.5, 0.0), (3.5, 0.0))
    rail = _guide((-15.0, 0.0), (15.0, 0.0))        # drawn after: on top
    win, c = _rig(qapp, across, rail, centre=(0.0, 0.0))
    try:
        _select(c, across)
        _click(c, 1.0, 0.0)
        assert _selected(c) == {id(across)}
        # with nothing selected the top one is picked, as before ...
        c.scene_obj.clearSelection()
        _click(c, 1.0, 0.0)
        assert _selected(c) == {id(rail)}
        # ... and Ctrl+click adds the one not yet selected
        _select(c, across)
        _click(c, 1.0, 0.0, Qt.ControlModifier)
        assert _selected(c) == {id(across), id(rail)}
    finally:
        win.hide()
