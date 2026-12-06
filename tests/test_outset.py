"""Stitching round the outside of an outline: a negative inset is an outset.

A belt loop slot is cut out of a piece, so its holes can't go inside it --
they go in the leather around it. The stitch line of an outset is the true
offset outside the outline (a round end stays concentric, a sharp corner is
mitred, a concave one trimmed), a second row goes further out, and Perfect
fit snaps the slot to sizes where every gap is the pitch, keeping it a slot.
"""

import math
import os

import pytest

from leathercad import perfectfit as pf
from leathercad.geometry import Vec2, point_in_polygon
from leathercad.offset import offset_closed_inward
from leathercad.shapes import Circle, Polygon, Rectangle, Transform
from leathercad.stitching import holes_for_shape, stitch_shape_path
from leathercad.stitchsettings import StitchSettings


def _slot(w=40.0, h=6.0, **st):
    return Rectangle(width=w, height=h, corner_radius=min(w, h) / 2.0,
                     stitch=StitchSettings(**st) if st else None)


def _from_slot(p, w, h):
    """How far ``p`` is from the outline of a ``w`` x ``h`` slot at the
    origin (outside it: positive)."""
    half = (max(w, h) - min(w, h)) / 2.0          # the straight's half-length
    if w >= h:
        d = math.hypot(max(abs(p.x) - half, 0.0), p.y)
    else:
        d = math.hypot(p.x, max(abs(p.y) - half, 0.0))
    return d - min(w, h) / 2.0


def _from_box(p, w, h):
    """How far ``p`` is outside a ``w`` x ``h`` rectangle at the origin."""
    return math.hypot(max(abs(p.x) - w / 2.0, 0.0), max(abs(p.y) - h / 2.0, 0.0))


def _rows(res):
    """The holes of each row, row 0 first."""
    if not res.layout:
        return [[h.point for h in res.holes]]
    out = {}
    for r, idxs in res.layout:
        out.setdefault(r, []).extend(res.holes[i].point for i in idxs)
    return [out[r] for r in sorted(out)]


def _gaps(points):
    n = len(points)
    return [(points[(i + 1) % n] - points[i]).length() for i in range(n)]


# -- the stitch line --------------------------------------------------------
def test_an_outset_puts_every_hole_that_far_outside_a_slot():
    sh = _slot(pitch_mm=3.85, inset=-4.0)
    res = stitch_shape_path(sh.local_path(), sh.stitch)
    assert res.count == 30
    for h in res.holes:
        # round the ends too: on the true circle, 4 mm out
        assert _from_slot(h.point, 40, 6) == pytest.approx(4.0, abs=1e-6)
    assert max(abs(h.point.x) for h in res.holes) == pytest.approx(24.0)
    assert max(abs(h.point.y) for h in res.holes) == pytest.approx(7.0)
    # the same slot inset puts them inside it, where the slot is cut away
    inside = stitch_shape_path(sh.local_path(), StitchSettings(
        pitch_mm=3.85, inset=1.0))
    assert all(_from_slot(h.point, 40, 6) < 0 for h in inside.holes)


def test_an_outset_rectangle_keeps_a_hole_on_each_mitred_corner():
    sh = Rectangle(width=40, height=6,
                   stitch=StitchSettings(pitch_mm=4.0, inset=-4.0))
    pts = [h.point for h in stitch_shape_path(sh.local_path(), sh.stitch).holes]
    for cx in (-24.0, 24.0):
        for cy in (-7.0, 7.0):
            assert min((p - Vec2(cx, cy)).length() for p in pts) < 1e-9
    assert all(_from_box(p, 40, 6) >= 4.0 - 1e-9 for p in pts)
    assert max(_gaps(pts)) == pytest.approx(4.0)     # 48 x 14: whole pitches
    assert min(_gaps(pts)) == pytest.approx(3.5)     # (the ends: 14 / 4)


def test_an_outset_circle_stays_concentric():
    sh = Circle(rx=5.0, ry=5.0, stitch=StitchSettings(pitch_mm=3.85,
                                                      inset=-4.0))
    res = stitch_shape_path(sh.local_path(), sh.stitch)
    assert res.count >= 14
    for h in res.holes:
        # (a circle is drawn as a fine polygon: its offset is a hair off the
        # true circle at the polygon's corners, inset or out)
        assert h.point.length() == pytest.approx(9.0, abs=0.03)


def test_an_outset_round_a_concave_corner_keeps_its_distance():
    # an L: its inside corner's outset loops back on itself, and is trimmed
    pts = [Vec2(0, 0), Vec2(30, 0), Vec2(30, 10), Vec2(10, 10), Vec2(10, 30),
           Vec2(0, 30)]
    sh = Polygon(points=pts, close_path=True,
                 stitch=StitchSettings(pitch_mm=3.85, inset=-4.0))
    holes = [h.point for h in stitch_shape_path(sh.local_path(),
                                                sh.stitch).holes]
    assert len(holes) > 20

    def from_l(p):
        best = float("inf")
        for a, b in zip(pts, pts[1:] + pts[:1]):
            d = b - a
            t = max(0.0, min(1.0, (p - a).dot(d) / d.dot(d)))
            best = min(best, (p - (a + d * t)).length())
        return best
    for p in holes:
        assert not point_in_polygon(p, pts)
        assert from_l(p) >= 4.0 - 1e-6
    # the trimmed inside corner is itself a hole: (14, 14)
    assert min((p - Vec2(14, 14)).length() for p in holes) < 1e-6


def test_a_second_row_goes_further_out_not_into_the_slot():
    sh = _slot(pitch_mm=3.85, inset=-4.0, rows=2, row_spacing=3.0)
    res = stitch_shape_path(sh.local_path(), sh.stitch)
    first, second = _rows(res)
    assert res.rows == 2 and len(second) > len(first)   # longer round
    for p in first:
        assert _from_slot(p, 40, 6) == pytest.approx(4.0, abs=1e-6)
    for p in second:
        # 3 mm further out: along the sides exactly, round the ends on the
        # offset of the line through the first row's holes (its chords)
        assert 4.0 + 0.9 * 3.0 <= _from_slot(p, 40, 6) <= 7.2
    assert max(abs(p.y) for p in second) == pytest.approx(10.0)
    # an inset piece's second row still goes in
    box = Rectangle(width=60, height=40, stitch=StitchSettings(
        pitch_mm=4.0, inset=4.0, rows=2, row_spacing=3.0))
    first, second = _rows(stitch_shape_path(box.local_path(), box.stitch))
    assert max(abs(p.x) for p in second) == pytest.approx(23.0)
    assert max(abs(p.y) for p in second) == pytest.approx(13.0)


def test_an_unsewn_edge_ends_the_outset_at_its_mitred_corners():
    sh = Rectangle(width=40, height=20,
                   stitch=StitchSettings(pitch_mm=4.0, inset=-4.0, rows=2,
                                         row_spacing=3.0))
    sh.stitch_edges = [True, True, True, False]      # the left side open
    res = stitch_shape_path(sh.local_path(), sh.stitch, sh.stitch_edges)
    first, second = _rows(res)
    left = sorted((p for p in first if p.x < -23.9), key=lambda p: p.y)
    assert [(p.x, p.y) for p in left] == [(pytest.approx(-24.0),
                                           pytest.approx(-14.0)),
                                          (pytest.approx(-24.0),
                                           pytest.approx(14.0))]
    assert all(_from_box(p, 40, 20) >= 4.0 - 1e-6 for p in first)
    assert second and all(_from_box(p, 40, 20) >= 7.0 - 1e-6 for p in second)


def test_offset_closed_inward_still_leaves_a_negative_distance_alone():
    ring = [Vec2(0, 0), Vec2(10, 0), Vec2(10, 10), Vec2(0, 10)]
    assert offset_closed_inward(ring, -2.0) == ring


# -- Perfect fit ---------------------------------------------------------------
def test_the_belt_loop_slot_snaps_to_its_perfect_size():
    # 40 x 6 at a 4 mm outset, a 3.85 mm iron: three gaps round each corner
    # of the stitch line (six round each end) and nine along each side
    sh = _slot(pitch_mm=3.85, inset=-4.0)
    fit = pf.fit_shape(sh, 20.0, 3.0)
    R = -4.0 + 3.85 / (2 * math.sin(math.pi / 12))
    assert fit.corner_radius == pytest.approx(R)
    assert (2 * fit.hx, 2 * fit.hy) == (pytest.approx(2 * R + 9 * 3.85),
                                        pytest.approx(2 * R))
    assert (fit.corner_gaps, fit.side_gaps, fit.holes) == (3, (9, 0), 30)
    sh.width, sh.height, sh.corner_radius = (2 * fit.hx, 2 * fit.hy,
                                             fit.corner_radius)
    res = holes_for_shape(sh)
    assert res.count == 30
    assert max(abs(g - 3.85) for g in res.chord_spacings()) < 1e-3


@pytest.mark.parametrize("pitch", [3.0, 3.85, 4.0])
@pytest.mark.parametrize("outset", [1.0, 2.5, 4.0, 6.0])
@pytest.mark.parametrize("style", ["auto", "midpoint", "straddle"])
def test_outset_slots_snap_exact_and_stay_slots(pitch, outset, style):
    for w, h in ((40, 6), (38, 5), (25, 4), (60, 12), (6, 40)):
        sh = _slot(w, h, pitch_mm=pitch, inset=-outset, corner_style=style)
        fit = pf.fit_shape(sh, w / 2.0, h / 2.0)
        sh.width, sh.height, sh.corner_radius = (2 * fit.hx, 2 * fit.hy,
                                                 fit.corner_radius)
        assert pf.is_slot(sh)                       # round ends still
        assert (sh.width >= sh.height) == (w >= h)  # the same way round
        res = holes_for_shape(sh)
        assert res.count == fit.holes
        assert max(abs(g - pitch) for g in res.chord_spacings()) < 1e-3


def test_a_slot_pulled_fatter_stays_a_slot():
    sh = _slot(pitch_mm=3.85, inset=-4.0)
    fit = pf.fit_shape(sh, 20.0, 7.0)            # the short side pulled out
    assert fit.corner_radius == pytest.approx(fit.hy)
    assert fit.hy > 5.0 and fit.side_gaps[1] == 0


@pytest.mark.parametrize("pitch", [3.0, 3.85])
@pytest.mark.parametrize("outset", [1.0, 4.0])
def test_outset_rectangles_and_circles_snap_exact(pitch, outset):
    for w, h, r in ((40, 20, 0), (40, 20, 3), (33, 17, 6), (10, 7, 0),
                    (3, 3, 0), (1, 1, 0.2)):
        sh = Rectangle(width=w, height=h, corner_radius=r,
                       stitch=StitchSettings(pitch_mm=pitch, inset=-outset))
        fit = pf.fit_shape(sh, w / 2.0, h / 2.0)
        assert fit.hx > 0 and fit.hy > 0 and fit.corner_radius >= 0
        sh.width, sh.height, sh.corner_radius = (2 * fit.hx, 2 * fit.hy,
                                                 fit.corner_radius)
        res = holes_for_shape(sh)
        assert res.count == fit.holes
        assert max(abs(g - pitch) for g in res.chord_spacings()) < 1e-3
    for r in (0.3, 2.0, 5.0, 12.3):
        sh = Circle(rx=r, ry=r, stitch=StitchSettings(pitch_mm=pitch,
                                                      inset=-outset))
        fit = pf.fit_shape(sh, r, r)
        assert fit.hx > 0
        sh.rx = sh.ry = fit.hx
        res = holes_for_shape(sh)
        assert res.count == fit.holes
        assert max(abs(g - pitch) for g in res.chord_spacings()) < 2e-3


def test_an_outset_corner_radius_is_never_nothing():
    p, out = 3.85, -4.0
    assert pf.snap_corner_radius(0.0, p, out) == (0.0, 0)   # sharp: as is
    for r in (0.05, 0.4, 0.8, 1.2, 2.0, 3.0):
        R, n = pf.snap_corner_radius(r, p, out)
        assert R >= 0.0
        if n:
            assert R == pytest.approx(pf.corner_radius(n, p, out)) and R > 0


def test_what_a_slot_is_cut_out_of():
    """A slot drawn inside a piece is a hole cut out of it; one drawn apart,
    nearly as big as the outline it lies in, in a cutout's waste or only in
    an outline that isn't cut, is a piece of its own."""
    from leathercad.document import Document
    from leathercad.pieces import cut_out_of
    from leathercad.shapes import Placement

    def slot(x, y, w=40.0, h=6.0, **kw):
        sh = _slot(w, h)
        sh.transform = Transform(x=x, y=y, **kw)
        sh.layer = "Cut"
        return sh

    def box(x, y, w, h, layer="Cut", r=0.0, **kw):
        return Rectangle(width=w, height=h, corner_radius=r, layer=layer,
                         transform=Transform(x=x, y=y, **kw))
    doc = Document()
    back, loop = box(0, 0, 100, 60, r=8), slot(0, 15)
    strap = slot(0, 100)
    outer, lining = slot(0, -100, 120, 20), slot(0, -100, 118, 18)
    panel, window, fob = box(300, 0, 200, 100), box(300, 0, 80, 40), \
        slot(300, 0)
    panel2, pocket, pocket_slot = box(600, 0, 200, 100), box(600, 0, 80, 50), \
        slot(600, 10)
    pocket.placed = Placement(of="stack1", order=2)     # put on its panel
    guide, guided = box(0, 300, 100, 60, layer="Score"), slot(0, 300)
    turned, turned_slot = (box(-300, 0, 100, 60, rotation=30),
                           slot(-300, 0, 6, 40, rotation=30))
    for sh in (back, loop, strap, outer, lining, panel, window, fob, panel2,
               pocket, pocket_slot, guide, guided, turned, turned_slot):
        doc.add_shape(sh)
    assert cut_out_of(doc, loop) is back
    assert cut_out_of(doc, turned_slot) is turned
    assert cut_out_of(doc, window) is panel             # any cutout
    assert cut_out_of(doc, pocket_slot) is pocket       # a piece on a stack
    for apart in (back, strap, lining, fob, guided):
        assert cut_out_of(doc, apart) is None


# -- the app ------------------------------------------------------------------
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def win(qapp):
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    w = MainWindow(Document())
    s = w._settings()
    saved = (s.value("perfectFit", None), s.value("newShapeStitch", None))
    yield w
    for key, val in zip(("perfectFit", "newShapeStitch"), saved):
        if val is None:
            s.remove(key)
        else:
            s.setValue(key, val)
    w.hide()


def _add(c, shape):
    from leathercad_app.items import ResizeHandle
    item = c.add_shape(shape)
    c.scene_obj.clearSelection()
    item.setSelected(True)
    c.selection_changed()
    grips = {g.grip: g for g in c.scene_obj.items()
             if isinstance(g, ResizeHandle)}
    return item, grips


def _type(qapp, spin, text):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    spin.setFocus()
    spin.selectAll()
    QTest.keyClicks(spin, text)
    QTest.keyClick(spin, Qt.Key_Return)
    qapp.processEvents()


def test_typing_a_negative_inset_stitches_round_the_slot(win, qapp):
    c = win.canvas
    sh = _slot(pitch_mm=3.85, inset=3.5)
    sh.transform = Transform(x=100, y=50)
    sh.layer = "Cut"
    item, _grips = _add(c, sh)
    props = win.properties
    props.show_selection([item])
    assert props._stitch_form.isRowVisible(props.inset)
    _type(qapp, props.inset, "-4")
    assert sh.stitch.inset == -4.0
    assert props.inset.text() == "-4 mm"
    holes = item._holes.holes
    assert len(holes) == 30
    for h in holes:                       # item coordinates: about the centre
        assert _from_slot(h.point, 40, 6) == pytest.approx(4.0, abs=1e-6)
    # every hole is inside what the item draws (a cached item is cut off at
    # its rect, and its outline alone is 4 mm short all round)
    rect = item.boundingRect()
    for h in holes:
        assert rect.contains(h.point.x, h.point.y)


def test_perfect_fit_snaps_an_outset_slot_and_says_so(win):
    c = win.canvas
    sh = _slot(pitch_mm=3.85, inset=-4.0)
    sh.layer = "Cut"
    item, grips = _add(c, sh)
    msgs = []
    c.statusMessage.connect(msgs.append)
    win.act_perfect_fit.setChecked(True)
    grips[(1, 0)]._apply_resize(Vec2(31.3, 0))       # pull the end out
    item.sync_from_model()
    assert pf.is_slot(sh)
    assert holes_for_shape(sh).count == pf.fit_shape(
        sh, sh.width / 2, sh.height / 2).holes
    assert max(abs(g - 3.85) for g in holes_for_shape(sh).chord_spacings()) < 1e-3
    assert "4 mm outset" in msgs[-1] and "slot" in msgs[-1]
    win.act_perfect_fit.setChecked(False)
    # and Edit > Snap to perfect fit, with the toggle off
    other = _slot(pitch_mm=3.85, inset=-4.0)
    other.transform = Transform(x=0, y=60)
    other.layer = "Cut"
    _add(c, other)
    c.perfect_fit_selected()
    assert (other.width, other.height) == (pytest.approx(41.52526, abs=1e-4),
                                           pytest.approx(6.87526, abs=1e-4))
    assert (other.transform.x, other.transform.y) == (0, 60)


def test_a_slot_cut_out_of_a_piece_starts_stitched_round_the_outside(
        win, qapp):
    """Ticking Stitching on a slot drawn inside a piece gives the new-shape
    iron at an outset as far out as new shapes are stitched in; a slot
    drawn apart -- a strap, a fob: a piece of its own -- and anything else
    still start with the built-in stitching, holes inside."""
    from PySide6.QtCore import QPointF
    from leathercad_app import canvas as cm
    from leathercad_app.items import ShapeItem
    c = win.canvas
    c.new_stitch = StitchSettings(pitch_mm=4.0, inset=3.0,
                                  punch_style="french", hole_style="slit")
    c.add_shape(Rectangle(width=100, height=60, corner_radius=8,
                          layer="Cut"))                  # the back
    c.tool = cm.SLOT
    c._finalize_drag(QPointF(-20, -3), QPointF(20, 3))     # the Slot tool
    slot = win.doc.shapes[-1]
    assert pf.is_slot(slot) and slot.stitch is None        # cut only, still

    def item_of(sh):
        return next(it for it in c.scene_obj.items()
                    if isinstance(it, ShapeItem) and it.model is sh)
    props = win.properties
    props.show_selection([item_of(slot)])
    assert props.inset.value() == -3.0                    # shown before ticking
    props.g_stitch.setChecked(True)
    qapp.processEvents()
    st = slot.stitch
    assert (st.enabled, st.inset, st.pitch_mm, st.punch_style) == (
        True, -3.0, 4.0, "french")
    assert c.new_stitch.inset == 3.0                       # not changed
    holes = holes_for_shape(slot).holes
    assert holes and all(_from_slot(h.point, 40, 6) == pytest.approx(
        3.0, abs=1e-6) for h in holes)
    # a typed inset still wins
    _type(qapp, props.inset, "-5")
    assert slot.stitch.inset == -5.0
    # a slot drawn apart is a strap: its holes go inside it, as before
    c._finalize_drag(QPointF(-20, 97), QPointF(20, 103))
    strap = win.doc.shapes[-1]
    assert pf.is_slot(strap) and strap.stitch is None
    props.show_selection([item_of(strap)])
    assert props.inset.value() == StitchSettings().inset > 0
    props.g_stitch.setChecked(True)
    qapp.processEvents()
    assert strap.stitch.inset == StitchSettings().inset
    assert strap.stitch.pitch_mm == StitchSettings().pitch_mm
    # a piece that isn't a slot starts inside, as before
    box = Rectangle(width=60, height=40, transform=Transform(x=0, y=180),
                    layer="Cut")
    box_item, _grips = _add(c, box)
    props.show_selection([box_item])
    props.g_stitch.setChecked(True)
    qapp.processEvents()
    assert box.stitch.inset == StitchSettings().inset > 0


def test_a_slot_moved_into_a_piece_is_stitched_round_the_outside(win, qapp):
    """What Stitching shows before it's ticked, and so what ticking gives,
    goes with where the slot lies now: drawn apart, inside it; moved into a
    piece, round the outside; moved out again, inside."""
    c = win.canvas
    c.new_stitch = StitchSettings(pitch_mm=4.0, inset=3.0)
    c.add_shape(Rectangle(width=100, height=60, layer="Cut"))
    slot = _slot()
    slot.transform = Transform(x=0, y=100)
    slot.layer = "Cut"
    item, _grips = _add(c, slot)
    props = win.properties
    props.show_selection([item])
    inside = StitchSettings().inset
    assert props.inset.value() == inside
    c.nudge_selected(0, -85)                       # into the piece
    assert props.inset.value() == -3.0
    c.nudge_selected(0, 85)                        # out again
    assert props.inset.value() == inside
    c.nudge_selected(0, -85)
    props.g_stitch.setChecked(True)
    qapp.processEvents()
    assert (slot.stitch.inset, slot.stitch.pitch_mm) == (-3.0, 4.0)
    c.nudge_selected(0, 85)                        # stitched: kept as it is
    assert slot.stitch.inset == -3.0 and props.inset.value() == -3.0


def test_ticking_several_slots_stitches_each_its_own_way(win, qapp):
    """Stitching ticked on a slot in a piece and a strap at once: holes
    round the one, inside the other, whichever leads the selection."""
    c = win.canvas
    c.new_stitch = StitchSettings(pitch_mm=4.0, inset=3.0)
    c.add_shape(Rectangle(width=100, height=60, layer="Cut"))
    for lead in (0, 1):
        inner, strap = _slot(), _slot()
        inner.transform = Transform(x=0, y=15 - 10 * lead)
        strap.transform = Transform(x=0, y=100 + 20 * lead)
        inner.layer = strap.layer = "Cut"
        items = [c.add_shape(inner), c.add_shape(strap)]
        if lead:
            items.reverse()
        c.scene_obj.clearSelection()
        win.properties.show_selection(items)
        win.properties.g_stitch.setChecked(True)
        qapp.processEvents()
        assert inner.stitch.inset == -3.0 and inner.stitch.enabled
        assert strap.stitch.inset == StitchSettings().inset
        assert strap.stitch.enabled


def test_an_outset_is_kept_for_new_shapes(win):
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    c = win.canvas
    sh = _slot(pitch_mm=3.85, inset=-4.0)
    sh.layer = "Cut"
    item, _grips = _add(c, sh)
    win.properties.show_selection([item])
    win.properties.use_for_new.click()
    assert c._default_stitch().inset == -4.0
    said = win.statusBar().currentMessage()
    assert "mm outset" in said and "inset" not in said
    again = MainWindow(Document())
    assert again.canvas.new_stitch.inset == -4.0      # and next time
    again.hide()
