"""Edit > Check back-to-back symmetry: whether a piece's holes line up when
it is cut twice and one is turned over.

Each flip is named as the piece lies in the drawing: a piece turned a
quarter turn flips top to bottom about its own upright axis. (The check
named both for the piece as first drawn, so a pocket symmetric left to
right, turned 90 degrees to lie along a panel's bottom, read as symmetric
top to bottom and not left to right.) And the flip is about the middle of
the piece's outline: holes that have all slid off centre together don't
line up when it's turned over, though about their own middle they passed.
"""

import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from leathercad.geometry import Vec2  # noqa: E402
from leathercad.shapes import Rectangle, Transform  # noqa: E402
from leathercad.stitching import Hole  # noqa: E402
from leathercad.stitchsettings import StitchSettings  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def canvas(qapp):
    from leathercad.document import Document
    from leathercad_app.mainwindow import MainWindow
    w = MainWindow(Document())
    yield w.canvas
    w.hide()


def _pocket(rotation=0.0, mirror=False, slid=0.0):
    """A 60 x 40 pocket open at the top: holes 4 mm in along its bottom and
    up both sides, attached -- symmetric about its own upright axis, not
    top to bottom. ``slid``: every hole moved that far along it."""
    holes = [Vec2(x, -16.0) for x in range(-25, 26, 5)]
    holes += [Vec2(s * 26.0, y) for s in (-1, 1) for y in range(-10, 16, 5)]
    sh = Rectangle(width=60, height=40, layer="Cut",
                   transform=Transform(x=0, y=0, rotation=rotation,
                                       mirror_x=mirror))
    sh.stitch = StitchSettings(enabled=False)
    sh.baked_holes = [Hole(Vec2(p.x + slid, p.y), Vec2(1.0, 0.0))
                      for p in holes]
    return sh


def _report(canvas, sh):
    item = canvas.add_shape(sh)
    canvas.scene_obj.clearSelection()
    item.setSelected(True)
    text = canvas.symmetry_report_selected()
    lines = {ln[2:].split(":")[0]: ln for ln in text.splitlines()
             if ln.startswith("• ")}
    return (lines["Flip left ↔ right"].endswith("SYMMETRIC ✓"),
            lines["Flip top ↔ bottom"].endswith("SYMMETRIC ✓"), text)


@pytest.mark.parametrize("rotation, mirror, upright", [
    (0, False, True), (180, False, True), (90, False, False),
    (270, False, False), (-90, False, False), (90, True, False),
    (180, True, True), (30, False, True), (120, False, False)])
def test_a_turned_piece_names_its_flips_as_it_lies(canvas, rotation, mirror,
                                                    upright):
    lr, tb, _text = _report(canvas, _pocket(rotation, mirror))
    assert (lr, tb) == ((True, False) if upright else (False, True))


def test_holes_slid_off_centre_are_not_symmetric(canvas):
    lr, tb, text = _report(canvas, _pocket(slid=0.11))
    assert not lr and not tb
    assert "off by up to 0.22 mm" in text
    # about their own middle they matched: what the check used to say
    from leathercad.stitching import flip_symmetry
    sh = _pocket(slid=0.11)
    assert flip_symmetry([h.point for h in sh.baked_holes], "vertical")[0]


def test_the_tip_names_the_symmetry_setting_for_each_flip(canvas):
    """Stitching > Symmetry is the piece's own axis: for a piece turned a
    quarter turn, horizontal is the one that makes it left to right."""
    box = Rectangle(width=60, height=40, layer="Cut",
                    stitch=StitchSettings(pitch_mm=4.0, inset=3.0),
                    transform=Transform(x=0, y=0, rotation=90))
    lr, tb, text = _report(canvas, box)
    assert lr and tb
    assert "horizontal for left ↔ right, vertical for top ↔ bottom" in text
    _lr, _tb, text = _report(canvas, _pocket())
    assert "attached to the piece" in text and "Tip" not in text
