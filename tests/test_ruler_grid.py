"""The canvas grid and the rulers agree: every grid line meets the rulers at a
tick, in the very same pixel column (top ruler) or row (left ruler), in
millimetres and in inches, at any zoom -- and the ticks fall on round numbers.
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from leathercad.document import Document  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def win(qapp):
    from leathercad_app import units
    from leathercad_app.mainwindow import MainWindow
    w = MainWindow(Document())
    w.resize(900, 600)
    w.show()
    qapp.processEvents()
    yield w
    units.set_current("mm")
    w.close()


@pytest.mark.parametrize("zoom, inches, numbered, small", [
    (3.0, False, 20.0, 5.0),        # 20 mm in quarters: 5 mm, not 4 mm
    (6.0, False, 10.0, 2.0),
    (15.0, False, 5.0, 1.0),
    (1.5, False, 50.0, 10.0),
    (30.0, False, 2.0, 0.5),
    (60.0, False, 1.0, 0.2),
    (0.3, False, 200.0, 50.0),
    (3.0, True, 1.0, 1 / 4),        # inches
    (6.0, True, 1 / 2, 1 / 8),
    (15.0, True, 1 / 8, 1 / 32),
    (1.5, True, 2.0, 1 / 2),
    (0.6, True, 5.0, 1.0),          # 5" in fifths: 1", not 1.25"
    (0.3, True, 10.0, 2.0),
])
def test_ruler_ticks_fall_on_round_numbers(zoom, inches, numbered, small):
    from leathercad_app.rulers import tick_steps
    step, parts = tick_steps(zoom, inches)
    unit = 25.4 if inches else 1.0
    assert step / unit == pytest.approx(numbered)
    assert step / parts / unit == pytest.approx(small)


@pytest.mark.parametrize("inches", [False, True])
def test_ticks_and_grid_lines_never_crowd(inches):
    """From the farthest zoom out to the closest in, numbered ticks stay a
    label's width apart and the small ticks (= grid lines) stay ~9 px apart."""
    from leathercad_app.canvas import Canvas
    from leathercad_app.rulers import tick_steps, ticks
    zoom = Canvas.ZOOM_MIN
    while zoom <= Canvas.ZOOM_MAX:
        step, parts = tick_steps(zoom, inches)
        assert step * zoom >= 46.0 - 1e-9
        assert step / parts * zoom >= 9.0
        marks = ticks(-100.0, 100.0, zoom, inches)
        numbered = [t for t, n in marks if n]
        assert all(abs(t / step - round(t / step)) < 1e-9 for t in numbered)
        assert len(marks) <= 200.0 * zoom / 9.0 + 2
        zoom *= 1.13


def _lines(img, along, across, bg, horizontal):
    """Pixels on one row (horizontal=True) or column that aren't ``bg``."""
    if horizontal:
        return {x for x in along if img.pixel(x, across) != bg}
    return {y for y in along if img.pixel(across, y) != bg}


@pytest.mark.parametrize("unit, zoom, centre", [
    ("mm", 3.0, (60.0, 0.0)),
    ("mm", 3.37, (61.37, 23.91)),     # off-pixel zoom and pan
    ("mm", 9.9, (61.37, 23.91)),
    ("mm", 40.0, (60.0, 0.0)),
    ("in", 3.0, (61.37, 23.91)),
    ("in", 6.0, (60.0, 0.0)),
    ("in", 15.0, (61.37, 23.91)),
])
def test_every_grid_line_meets_a_ruler_tick(win, qapp, unit, zoom, centre):
    """Rendered, not computed: each vertical grid line is in the same pixel
    column as a tick on the top ruler and each horizontal one in the same
    row as a tick on the left ruler -- and there's no tick without a line.
    (The rulers used to be drawn a pixel off, and the grid was always in
    10 mm squares whatever the rulers showed.)"""
    from leathercad_app import units
    from leathercad_app.rulers import THICKNESS
    from leathercad_app.theme import CANVAS, RULER
    units.set_current(unit)
    c = win.canvas
    c._zoom = zoom
    c._apply_zoom()
    c.centerOn(QPointF(*centre))
    qapp.processEvents()
    img = win.grab().toImage()
    vp = c.viewport()
    o = vp.mapTo(win, QPoint(0, 0))
    xs = range(o.x(), o.x() + vp.width())
    ys = range(o.y(), o.y() + vp.height())
    bg = CANVAS[False]["bg"].rgb()
    # grid lines are >= 9 px apart, so of three neighbouring rows (columns)
    # one crosses no line running its way: that one shows only the others
    my, mx = o.y() + vp.height() // 2, o.x() + vp.width() // 2
    grid_x = min((_lines(img, xs, y, bg, True) for y in range(my, my + 3)), key=len)
    grid_y = min((_lines(img, ys, x, bg, False) for x in range(mx, mx + 3)), key=len)
    rbg = RULER[False]["bg"].rgb()
    top = win.ruler_h.mapTo(win, QPoint(0, 0)).y() + THICKNESS - 2
    left = win.ruler_v.mapTo(win, QPoint(0, 0)).x() + THICKNESS - 2
    tick_x = _lines(img, xs, top, rbg, True)
    tick_y = _lines(img, ys, left, rbg, False)
    assert len(grid_x) > 10 and len(grid_y) > 10
    assert grid_x == tick_x
    assert grid_y == tick_y


def test_the_ruler_corner_names_the_unit(win):
    """The box where the rulers meet said "mm" even with the rulers in inches."""
    from leathercad_app import units
    from leathercad_app.mainwindow import MainWindow
    win._set_units("mm")
    assert win._ruler_corner.text() == "mm"
    win._set_units("in")
    assert win._ruler_corner.text() == "in"
    units.set_current("mm")                 # a fresh start: inches are saved
    again = MainWindow(Document())
    try:
        assert units.is_inches()
        assert again._ruler_corner.text() == "in"
    finally:
        again.close()
        win._set_units("mm")
    assert win._ruler_corner.text() == "mm"
