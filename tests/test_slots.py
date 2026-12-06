"""A slot stays a slot: round ends, however it is resized.

A slot is a rectangle whose corner radius is half its short side -- the Slot
tool draws one so -- or more, which is drawn as half. Its radius was a number
like any rounded rectangle's, so a slot pulled fatter kept it and turned into
a rounded rectangle, and pulled back it stayed one. Now a slot's radius goes
with its short side whatever resizes it: a grip, a group stretched round it,
Scale, a typed size or a parameter. A rounded rectangle keeps its own.
"""

import os

import pytest

from leathercad import perfectfit as pf
from leathercad.shapes import Circle, Rectangle, Transform, is_slot
from leathercad.stitching import holes_for_shape
from leathercad.stitchsettings import StitchSettings


def _round_ends(sh) -> bool:
    return abs(sh.corner_radius - min(sh.width, sh.height) / 2.0) < 1e-9


def test_what_is_a_slot():
    assert is_slot(Rectangle(width=40, height=6, corner_radius=3))
    assert is_slot(Rectangle(width=6, height=40, corner_radius=3))   # upright
    # a radius bigger than half the short side is drawn as half: round ends
    # (a slot made thinner before slots kept theirs)
    assert is_slot(Rectangle(width=40, height=4, corner_radius=3))
    assert not is_slot(Rectangle(width=40, height=8, corner_radius=3))
    assert not is_slot(Rectangle(width=40, height=6))
    assert not is_slot(Circle(rx=3, ry=3))


def test_a_slot_made_thinner_before_snaps_as_a_slot():
    sh = Rectangle(width=40, height=4, corner_radius=3,
                   stitch=StitchSettings(pitch_mm=3.85, inset=-3.5))
    fit = pf.fit_shape(sh, 20.0, 2.0)
    sh.width, sh.height = 2 * fit.hx, 2 * fit.hy
    sh.corner_radius = fit.corner_radius
    assert _round_ends(sh)
    gaps = holes_for_shape(sh).chord_spacings()
    assert max(abs(g - 3.85) for g in gaps) < 1e-3


# -- the app ----------------------------------------------------------------
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def win(qapp):
    from PySide6.QtCore import QRectF
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    w = MainWindow(Document())
    w.resize(1300, 900)
    w.show()
    qapp.processEvents()
    c = w.canvas
    c.snap_to_grid = c.snap_to_nodes = False
    c.fit_rect(QRectF(-60, -60, 120, 120))      # grips a few mm apart, apart
    s = w._settings()
    saved = s.value("perfectFit", None)
    w.act_perfect_fit.setChecked(False)
    yield w
    if saved is None:
        s.remove("perfectFit")
    else:
        s.setValue("perfectFit", saved)
    w.hide()


def _add(c, sh):
    sh.layer = "Cut"
    return c.add_shape(sh)


def _drag(qapp, c, item, grip, *moves):
    """With the mouse: press ``item``'s ``grip`` (gx, gy), move it by each
    (dx, dy) of ``moves`` in turn -- all one drag -- and let go."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    from leathercad_app.items import ResizeHandle
    c.scene_obj.clearSelection()
    c.press_select(item)
    qapp.processEvents()
    h = next(g for g in c._resize_handles
             if isinstance(g, ResizeHandle) and g.grip == grip)
    vpw = c.viewport()
    x, y = h.pos().x(), h.pos().y()
    assert c.itemAt(c.mapFromScene(QPointF(x, y))) is h

    def ev(kind, dx, dy, btn, btns):
        pt = QPointF(c.mapFromScene(QPointF(x + dx, y + dy)))
        QApplication.sendEvent(vpw, QMouseEvent(kind, pt, vpw.mapToGlobal(pt),
                                                btn, btns, Qt.NoModifier))
        qapp.processEvents()
    ev(QEvent.MouseButtonPress, 0, 0, Qt.LeftButton, Qt.LeftButton)
    for dx, dy in moves:
        ev(QEvent.MouseMove, dx, dy, Qt.NoButton, Qt.LeftButton)
    ev(QEvent.MouseButtonRelease, *moves[-1], Qt.LeftButton, Qt.NoButton)


def test_a_slot_pulled_thinner_and_fatter_keeps_its_round_ends(win, qapp):
    c = win.canvas
    slot = Rectangle(width=40, height=6, corner_radius=3)
    item = _add(c, slot)
    _drag(qapp, c, item, (0, 1), (0, -0.5), (0, -1.5))       # thinner
    assert slot.height == pytest.approx(4.5, abs=0.25) and _round_ends(slot)
    _drag(qapp, c, item, (0, 1), (0, 4), (0, 9))             # then fatter
    assert slot.height == pytest.approx(13.5, abs=0.25) and _round_ends(slot)
    # the end pulled in past its height: an upright slot, then long again
    _drag(qapp, c, item, (1, 0), (-20, 0), (-33, 0))
    assert slot.width == pytest.approx(7.0, abs=0.25) and _round_ends(slot)
    assert slot.corner_radius == pytest.approx(3.5, abs=0.15)
    _drag(qapp, c, item, (1, 0), (40, 0))
    assert slot.width == pytest.approx(47.0, abs=0.25) and _round_ends(slot)
    assert slot.corner_radius == pytest.approx(6.75, abs=0.15)
    # a corner grip, both ways at once
    _drag(qapp, c, item, (1, 1), (-10, -5))
    assert _round_ends(slot)


def test_a_rounded_rectangle_keeps_its_own_corners(win, qapp):
    """Pulled thinner than its corners and back in one drag, a rounded
    rectangle has its radius still: it isn't a slot for passing through
    half its short side."""
    c = win.canvas
    box = Rectangle(width=30, height=20, corner_radius=6)
    item = _add(c, box)
    _drag(qapp, c, item, (0, 1), (0, -6), (0, -12), (0, -6), (0, 0))
    assert box.height == pytest.approx(20.0, abs=0.25)
    assert box.corner_radius == 6.0
    _drag(qapp, c, item, (0, 1), (0, 10))
    assert box.corner_radius == 6.0


def test_perfect_fit_keeps_a_slot_round_and_a_rounded_rectangle_rounded(
        win, qapp):
    c = win.canvas
    st = dict(pitch_mm=3.85, inset=3.5)
    win.act_perfect_fit.setChecked(True)
    # a slot made thinner before slots kept their round ends
    slot = Rectangle(width=40, height=4, corner_radius=3,
                     stitch=StitchSettings(pitch_mm=3.85, inset=-3.5),
                     transform=Transform(x=0, y=-30))
    item = _add(c, slot)
    _drag(qapp, c, item, (0, 1), (0, 3), (0, 6))
    assert _round_ends(slot)
    gaps = holes_for_shape(slot).chord_spacings()
    assert max(abs(g - 3.85) for g in gaps) < 1e-3
    # a rounded rectangle pulled down to its corners -- where it is a slot's
    # shape -- and out again, in one drag, keeps its perfect radius
    box = Rectangle(width=60, height=40, corner_radius=6,
                    stitch=StitchSettings(**st), transform=Transform(x=0, y=20))
    item = _add(c, box)
    c.scene_obj.clearSelection()
    c.press_select(item)
    c.perfect_fit_selected()
    r = box.corner_radius
    assert not is_slot(box)
    _drag(qapp, c, item, (0, 1), (0, -30), (0, -38), (0, -10), (0, 0))
    assert box.corner_radius == pytest.approx(r)
    assert not is_slot(box)
    win.act_perfect_fit.setChecked(False)


def test_a_slot_in_a_stretched_group_keeps_its_round_ends(win, qapp):
    c = win.canvas
    back = Rectangle(width=100, height=60, corner_radius=8)
    slot = Rectangle(width=40, height=6, corner_radius=3,
                     transform=Transform(x=0, y=15))
    back_item = _add(c, back)
    slot_item = _add(c, slot)
    for it in (back_item, slot_item):
        it.setSelected(True)
    c.make_group()
    # the group stretched to half its width: the slot with it
    _drag(qapp, c, back_item, (1, 0), (-25, 0), (-50, 0))
    assert back.width == pytest.approx(50.0, abs=0.25)
    assert back.corner_radius == 8.0           # a rounded rectangle's own
    assert slot.width == pytest.approx(20.0, abs=0.25)
    assert slot.height == 6.0 and _round_ends(slot)


def test_scale_keeps_a_slot(win, qapp):
    c = win.canvas
    slot = Rectangle(width=40, height=6, corner_radius=3)
    item = _add(c, slot)
    c.scene_obj.clearSelection()
    c.press_select(item)
    c.scale_selected(1.0, 2.5)                   # taller only
    assert slot.height == pytest.approx(15.0) and _round_ends(slot)
    c.scale_selected(0.25, 1.0)                  # shorter than it is high
    assert slot.width == pytest.approx(10.0) and _round_ends(slot)
    box = Rectangle(width=40, height=30, corner_radius=5,
                    transform=Transform(x=0, y=40))
    c.scene_obj.clearSelection()
    c.press_select(_add(c, box))
    c.scale_selected(1.0, 2.0)
    assert box.corner_radius == pytest.approx(5.0)   # the smaller stretch


def test_a_typed_size_keeps_a_slot_and_a_typed_radius_wins(win, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    c = win.canvas
    slot = Rectangle(width=40, height=6, corner_radius=3)
    item = _add(c, slot)
    c.scene_obj.clearSelection()
    c.press_select(item)
    qapp.processEvents()
    props = win.properties

    def type_(spin, text):
        spin.setFocus()
        spin.selectAll()
        QTest.keyClicks(spin, text)
        QTest.keyClick(spin, Qt.Key_Return)
        qapp.processEvents()
    type_(props.h, "10")
    assert slot.height == 10.0 and slot.corner_radius == 5.0
    assert props.corner.value() == 5.0               # the box says so
    type_(props.w, "8")                               # now upright
    assert slot.corner_radius == 4.0
    type_(props.corner, "1")                          # a radius typed: kept
    assert slot.corner_radius == 1.0 and not is_slot(slot)
    type_(props.h, "30")
    assert slot.corner_radius == 1.0


def test_a_parameter_sizing_a_slot_keeps_it_round(win):
    c = win.canvas
    doc = win.doc
    slot = Rectangle(width=40, height=6, corner_radius=3)
    _add(c, slot)
    doc.params = {"H": "6mm"}
    doc.bindings[f"{slot.shape_id}:h"] = "H"
    doc.params = {"H": "12mm"}
    assert c.apply_param_bindings() == []
    slot = doc.shapes[-1]
    assert slot.height == pytest.approx(12.0) and _round_ends(slot)
