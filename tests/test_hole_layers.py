"""A loose hole can go on another layer, and attaching never resizes one.

The report: in a LightBurn SVG a snap hole sat on the blue layer with the
stitch holes, so it came in as a stitch hole. It couldn't be moved to the cut
layer, and setting it to 3 mm and then joining the holes to the piece resized
it to the others' 1 mm (a piece draws all its holes alike)."""

import math
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from leathercad.document import Document  # noqa: E402
from leathercad.geometry import Vec2  # noqa: E402
from leathercad.holes import LooseHole, hole_as_shape  # noqa: E402
from leathercad.layers import STITCH, Layer  # noqa: E402
from leathercad.shapes import (Circle, PathShape, Polygon,  # noqa: E402
                               Rectangle)
from leathercad.stitchsettings import StitchSettings  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def _win(doc):
    from leathercad_app.mainwindow import MainWindow
    win = MainWindow(doc)
    win.canvas.rebuild()
    win.canvas.resize(800, 600)
    return win


def _hole_items(c):
    from leathercad_app.items import HoleItem
    return [it for it in c.scene_obj.items() if isinstance(it, HoleItem)]


def _select_all(c):
    c.scene_obj.clearSelection()
    for it in c.scene_obj.items():
        if c._item_model(it) is not None:
            it.setSelected(True)


def _pick_layer(win, items, name):
    """Select ``items`` and choose ``name`` in Properties → Layer."""
    c, props = win.canvas, win.properties
    c.scene_obj.clearSelection()
    for it in items:
        it.setSelected(True)
    props.show_selection(items)
    idx = props.layer_combo.findData(name)
    assert idx >= 0
    props.layer_combo.setCurrentIndex(idx)


def test_a_hole_as_the_shape_it_cuts():
    p = Vec2(10, 20)
    rnd = hole_as_shape(LooseHole(point=p, hole_diameter=3.0, group_id="g"),
                        "Cut")
    assert isinstance(rnd, Circle) and rnd.rx == rnd.ry == 1.5
    assert (rnd.transform.x, rnd.transform.y) == (10, 20)
    assert rnd.layer == "Cut" and rnd.group_id == "g"
    slit = hole_as_shape(LooseHole(point=p, hole_style="slit",
                                   slit_length=2.0, slit_angle=30.0), "Cut")
    assert isinstance(slit, PathShape) and not slit.close_path
    a, b = (slit.transform.apply(q) for q in slit.points)
    assert abs((b - a).length() - 2.0) < 1e-9
    assert abs(math.degrees(math.atan2(b.y - a.y, b.x - a.x)) - 30.0) < 1e-9
    assert abs((a + b).x / 2 - 10) < 1e-9 and abs((a + b).y / 2 - 20) < 1e-9
    dia = hole_as_shape(LooseHole(point=p, hole_style="diamond",
                                  slit_length=2.0, slit_angle=0.0), "Score")
    assert isinstance(dia, Polygon) and dia.close_path and len(dia.points) == 4
    xs = [q.x for q in dia.points]
    ys = [q.y for q in dia.points]
    assert abs(max(xs) - min(xs) - 2.0) < 1e-9       # along the seam
    assert abs(max(ys) - min(ys) - 0.8) < 1e-9       # 0.4 of that across


def test_a_hole_moved_to_the_cut_layer_becomes_its_circle(qapp):
    doc = Document()
    doc.add_shape(Rectangle(width=60, height=40, layer="Cut"))
    snap = LooseHole(point=Vec2(5, 5), hole_diameter=3.0)
    other = LooseHole(point=Vec2(-20, 0))
    doc.add_hole(snap)
    doc.add_hole(other)
    win = _win(doc)
    props = win.properties
    item = [it for it in _hole_items(win.canvas) if it.hole is snap][0]
    props.show_selection([item])
    # a hole shows its layer, and none of a shape's name or opacity
    assert props.layer_combo.isVisibleTo(props)
    assert not props.piece_name.isVisibleTo(props)
    assert not props.opacity.isVisibleTo(props)
    assert props.layer_combo.currentData() == "Stitch"
    _pick_layer(win, [item], "Cut")
    assert win.doc.holes == [other]                 # only the one picked
    circles = [s for s in win.doc.shapes if isinstance(s, Circle)]
    assert len(circles) == 1
    circ = circles[0]
    assert circ.rx == 1.5 and circ.layer == "Cut"
    assert (circ.transform.x, circ.transform.y) == (5, 5)
    sel = win.canvas.selected_items()
    assert [it.model for it in sel] == [circ]       # the circle, selected
    win.undo()                                      # one step back
    assert len(win.doc.holes) == 2
    assert not any(isinstance(s, Circle) for s in win.doc.shapes)


def test_a_hole_moved_to_another_stitch_layer_stays_a_hole(qapp):
    doc = Document()
    doc.add_layer(Layer("Stitch 2", "#00aaff", STITCH))
    h = LooseHole(point=Vec2(0, 0))
    doc.add_hole(h)
    win = _win(doc)
    _pick_layer(win, _hole_items(win.canvas), "Stitch 2")
    assert win.doc.holes == [h] and h.layer == "Stitch 2"
    assert win.doc.shapes == []


def test_several_selected_holes_move_together(qapp):
    doc = Document()
    for i in range(3):
        doc.add_hole(LooseHole(point=Vec2(10 * i, 0), hole_diameter=3.0))
    win = _win(doc)
    _pick_layer(win, _hole_items(win.canvas), "Cut")
    assert win.doc.holes == [] and len(win.doc.shapes) == 3
    assert all(isinstance(s, Circle) and s.layer == "Cut"
               for s in win.doc.shapes)
    assert len(win.canvas.selected_items()) == 3
    win.undo()
    assert len(win.doc.holes) == 3 and win.doc.shapes == []


@pytest.mark.parametrize("how", ["attach", "join"])
def test_attaching_never_resizes_a_hole_of_another_size(qapp, how):
    from leathercad_app.items import HoleItem
    doc = Document()
    r = Rectangle(width=60, height=40, layer="Cut")
    doc.add_shape(r)
    snap = LooseHole(point=Vec2(0, 0), hole_diameter=3.0)   # first: it won
    doc.add_hole(snap)
    for x in (-20, -10, 10, 20):
        doc.add_hole(LooseHole(point=Vec2(x, 15), hole_diameter=1.0))
    win = _win(doc)
    c = win.canvas
    msgs = []
    c.statusMessage.connect(msgs.append)
    _select_all(c)
    if how == "attach":
        c.group_selected()                          # Ctrl+Shift+A
    else:
        c.join_selected()                           # Ctrl+J
    assert len(r.baked_holes) == 4 and r.stitch.hole_diameter == 1.0
    assert win.doc.holes == [snap] and snap.hole_diameter == 3.0
    still = [it.hole for it in c.selected_items() if isinstance(it, HoleItem)]
    assert still == [snap]
    assert "1 hole of another size (3.00 mm) stayed loose" in msgs[-1]


def test_a_stitched_piece_keeps_its_hole_size(qapp):
    """A piece with holes of its own sets the size: a loose hole of another
    size stays loose, one of its size joins them."""
    doc = Document()
    r = Rectangle(width=60, height=40, layer="Cut",
                  stitch=StitchSettings(pitch_mm=4.0, inset=3.0,
                                        hole_diameter=1.2))
    doc.add_shape(r)
    same = LooseHole(point=Vec2(0, 0), hole_diameter=1.2)
    other = LooseHole(point=Vec2(5, 0), hole_diameter=1.0)
    doc.add_hole(same)
    doc.add_hole(other)
    win = _win(doc)
    c = win.canvas
    _select_all(c)
    c.group_selected()
    assert win.doc.holes == [other] and r.stitch.hole_diameter == 1.2
    assert r.baked_holes and any(
        (r.transform.apply(h.point) - Vec2(0, 0)).length() < 1e-9
        for h in r.baked_holes)
