"""SVG + DXF import: geometry fidelity, units, Y-flip, and export roundtrips."""

import math
import os

import pytest

from leathercad.document import Document
from leathercad.geometry import Vec2
from leathercad.importers import import_svg, import_dxf, import_file
from leathercad.shapes import Rectangle, Circle, Polygon, PathShape, Transform
from leathercad import export


def _w(sh):
    b = sh.bounds()
    return b[2] - b[0], b[3] - b[1]


def test_svg_basic_shapes_scale_and_flip(tmp_path):
    svg = """<svg xmlns='http://www.w3.org/2000/svg' width='100mm' height='60mm'
                  viewBox='0 0 100 60'>
      <rect x='0' y='0' width='40' height='20'/>
      <circle cx='70' cy='50' r='6'/>
      <line x1='0' y1='55' x2='30' y2='55'/>
    </svg>"""
    p = tmp_path / "a.svg"
    p.write_text(svg)
    shapes = import_svg(str(p))
    assert len(shapes) == 3
    rect = shapes[0]
    assert isinstance(rect, Polygon) and rect.close_path
    assert tuple(round(v, 3) for v in _w(rect)) == (40.0, 20.0)   # 1 unit = 1 mm
    # SVG y-down flips: the rect (top of the SVG) ends up ABOVE the circle
    circ = shapes[1]
    assert rect.bounds()[1] > circ.bounds()[1]
    assert isinstance(shapes[2], PathShape)                       # open line


def test_svg_px_units_convert_to_mm(tmp_path):
    # 96 px wide document mapped to 96 px viewBox -> 1 px = 25.4/96 mm
    svg = """<svg xmlns='http://www.w3.org/2000/svg' width='96px' height='96px'
                  viewBox='0 0 96 96'><rect x='0' y='0' width='96' height='96'/></svg>"""
    p = tmp_path / "px.svg"
    p.write_text(svg)
    w, h = _w(import_svg(str(p))[0])
    assert abs(w - 25.4) < 1e-6 and abs(h - 25.4) < 1e-6


def test_svg_path_beziers_arcs_and_transforms(tmp_path):
    svg = """<svg xmlns='http://www.w3.org/2000/svg' width='100mm' viewBox='0 0 100 100'>
      <g transform='translate(10,10)'>
        <path d='M 0 0 c 10 0 10 20 0 20 l -20 0 z'/>
      </g>
      <path d='M 50 50 A 10 10 0 0 1 70 50'/>
    </svg>"""
    p = tmp_path / "b.svg"
    p.write_text(svg)
    shapes = import_svg(str(p))
    closed = [s for s in shapes if getattr(s, "close_path", False)]
    opened = [s for s in shapes if not getattr(s, "close_path", True)]
    assert len(closed) == 1 and len(opened) == 1
    assert len(closed[0].points) > 10             # the cubic was flattened
    aw, ah = _w(opened[0])
    assert abs(aw - 20.0) < 0.1                   # arc spans its endpoints
    assert 9.0 < ah <= 10.05                      # ...and bulges ~the radius


def test_svg_roundtrip_through_our_exporter(tmp_path):
    doc = Document()
    doc.add_shape(Rectangle(width=60, height=40, transform=Transform(x=0, y=0),
                            layer="Cut"))
    svg = tmp_path / "rt.svg"
    export.export_svg(doc, str(svg))
    shapes = import_svg(str(svg))
    assert len(shapes) == 1
    w, h = _w(shapes[0])
    assert abs(w - 60) < 0.01 and abs(h - 40) < 0.01
    assert shapes[0].close_path


def test_dxf_roundtrip_through_our_exporter(tmp_path):
    doc = Document()
    doc.add_shape(Rectangle(width=60, height=40, transform=Transform(x=0, y=0),
                            layer="Cut"))
    doc.add_shape(Circle(rx=5, ry=5, transform=Transform(x=100, y=0),
                         layer="Cut"))
    dxf = tmp_path / "rt.dxf"
    export.export_dxf(doc, str(dxf))
    shapes = import_dxf(str(dxf))
    assert len(shapes) == 2
    w, h = _w(shapes[0])
    assert abs(w - 60) < 0.01 and abs(h - 40) < 0.01
    assert shapes[0].close_path
    cw, ch = _w(shapes[1])
    assert abs(cw - 10) < 0.05 and abs(ch - 10) < 0.05      # the o5 circle


def test_dxf_entities_and_bulge(tmp_path):
    def pair(c, v):
        return f"{c}\n{v}\n"
    body = (pair(0, "SECTION") + pair(2, "ENTITIES")
            + pair(0, "LINE") + pair(10, 0) + pair(20, 0)
            + pair(11, 30) + pair(21, 0)
            + pair(0, "CIRCLE") + pair(10, 50) + pair(20, 0) + pair(40, 4)
            + pair(0, "ARC") + pair(10, 80) + pair(20, 0) + pair(40, 10)
            + pair(50, 0) + pair(51, 90)
            # semicircular bulge: 2-vertex LWPOLYLINE, bulge 1
            + pair(0, "LWPOLYLINE") + pair(90, 2) + pair(70, 0)
            + pair(10, 100) + pair(20, 0) + pair(42, 1)
            + pair(10, 120) + pair(20, 0)
            + pair(0, "ENDSEC") + pair(0, "EOF"))
    p = tmp_path / "e.dxf"
    p.write_text(body)
    shapes = import_dxf(str(p))
    kinds = sorted(type(s).__name__ for s in shapes)
    assert kinds == ["Circle", "PathShape", "PathShape", "PathShape"]
    bulge = [s for s in shapes if isinstance(s, PathShape)][-1]
    bw, bh = _w(bulge)
    assert abs(bw - 20) < 0.05 and abs(bh - 10) < 0.05      # true semicircle


def _pair(c, v):
    return f"{c}\n{v}\n"


def _dxf(tmp_path, name, entities, header="", blocks=""):
    body = (header + blocks
            + _pair(0, "SECTION") + _pair(2, "ENTITIES") + entities
            + _pair(0, "ENDSEC") + _pair(0, "EOF"))
    p = tmp_path / name
    p.write_text(body)
    return str(p)


def test_dxf_negative_extrusion_is_mirrored_to_world(tmp_path):
    """A (0,0,-1) extrusion is an OCS whose X axis is FLIPPED -- CAD tools
    (Rhino especially) write it for anything drawn or mirrored from the back.
    Ignoring it lands those entities mirrored against everything else, which
    is what a "jumbled" import looks like."""
    # an L: (0,0) -> (10,0) -> (10,5), with the flipped normal
    flipped = (_pair(0, "LWPOLYLINE") + _pair(90, 3) + _pair(70, 0)
               + _pair(10, 0) + _pair(20, 0)
               + _pair(10, 10) + _pair(20, 0)
               + _pair(10, 10) + _pair(20, 5)
               + _pair(210, 0) + _pair(220, 0) + _pair(230, -1))
    # a reference line at the SAME world x range, in plain world coords
    ref = (_pair(0, "LINE") + _pair(10, 0) + _pair(20, 20)
           + _pair(11, 10) + _pair(21, 20))
    shapes = import_dxf(_dxf(tmp_path, "ocs.dxf", flipped + ref))
    poly = [s for s in shapes if isinstance(s, (Polygon, PathShape))
            and len(s.points) > 2][0]
    line = [s for s in shapes if s is not poly][0]
    # mirrored, the L spans x in [-10, 0] while the line spans [0, 10]:
    # together they cover 20 mm. Unmirrored they'd overlap and span only 10.
    lo = min(poly.bounds()[0], line.bounds()[0])
    hi = max(poly.bounds()[2], line.bounds()[2])
    assert abs((hi - lo) - 20.0) < 1e-6


def test_dxf_spline_is_flattened(tmp_path):
    """Rhino exports freeform curves as SPLINE; without NURBS evaluation they
    vanish from the import entirely."""
    ctrl = [(0, 0), (10, 20), (30, 20), (40, 0)]        # a cubic Bezier
    ent = (_pair(0, "SPLINE") + _pair(70, 8) + _pair(71, 3)
           + _pair(72, 8) + _pair(73, 4)
           + "".join(_pair(40, k) for k in (0, 0, 0, 0, 1, 1, 1, 1))
           + "".join(_pair(10, x) + _pair(20, y) + _pair(30, 0)
                     for x, y in ctrl))
    shapes = import_dxf(_dxf(tmp_path, "sp.dxf", ent))
    assert len(shapes) == 1
    w, h = _w(shapes[0])
    assert abs(w - 40.0) < 0.1                  # spans its end control points
    assert abs(h - 15.0) < 0.2                  # cubic peak = 3/4 of 20
    assert len(shapes[0].points) > 8            # actually flattened, not a chord


def _spline(ctrl, knots, colour, weights=None, degree=3):
    """A SPLINE entity as LightBurn writes one: clamped, and its closed flag
    unset even when the curve closes."""
    weights = weights or [1] * len(ctrl)
    return (_pair(0, "SPLINE") + _pair(8, "Layer_1") + _pair(62, colour)
            + _pair(70, 0) + _pair(71, degree) + _pair(72, len(knots))
            + _pair(73, len(ctrl)) + _pair(74, 0)
            + "".join(_pair(40, k) for k in knots)
            + "".join(_pair(41, w) for w in weights)
            + "".join(_pair(10, x) + _pair(20, y) + _pair(30, 0)
                      for x, y in ctrl))


def _straight_spline(corners, colour):
    """A closed outline of straight pieces as ONE cubic spline -- LightBurn's
    way: each piece a Bezier with its handles on the line, joined at triple
    knots."""
    ring = list(corners) + [corners[0]]
    ctrl = [ring[0]]
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        ctrl += [(ax + (bx - ax) / 3, ay + (by - ay) / 3),
                 (ax + 2 * (bx - ax) / 3, ay + 2 * (by - ay) / 3), (bx, by)]
    n = len(corners)
    knots = [0] * 4 + [k for k in range(1, n) for _ in range(3)] + [n] * 4
    return _spline(ctrl, knots, colour)


# two of LightBurn's stitch holes, exactly as it writes them to a DXF: a
# circle is a cubic SPLINE of four Bezier arcs -- or six, once edited
_LB_DXF_HOLE_4 = ([(211.75034, 198.99945), (211.75034, 199.2756),
                   (211.52646, 199.49945), (211.25034, 199.49945),
                   (210.97415, 199.49951), (210.75021, 199.27563),
                   (210.75015, 198.99945), (210.75021, 198.72327),
                   (210.97415, 198.49939), (211.25034, 198.49945),
                   (211.52646, 198.49945), (211.75034, 198.7233),
                   (211.75034, 198.99945)],
                  [0, 0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 4])
_LB_DXF_HOLE_6 = ([(243.25015, 199.49945), (243.11755, 199.49945),
                   (242.99042, 199.44675), (242.89667, 199.35297),
                   (242.80298, 199.25919), (242.75034, 199.13202),
                   (242.75037, 198.99945), (242.75034, 198.86688),
                   (242.80298, 198.73972), (242.89667, 198.64594),
                   (242.99042, 198.55215), (243.11755, 198.49945),
                   (243.25015, 198.49945), (243.52631, 198.49942),
                   (243.75024, 198.72327), (243.75027, 198.99945),
                   (243.75024, 199.27563), (243.52631, 199.49948),
                   (243.25015, 199.49945)],
                  [0, 0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 4, 5, 5, 5,
                   6, 6, 6, 6])


def _lightburn_dxf(tmp_path):
    header = (_pair(0, "SECTION") + _pair(2, "HEADER")
              + _pair(9, "$INSUNITS") + _pair(70, 4) + _pair(0, "ENDSEC"))
    ents = (_spline(*_LB_DXF_HOLE_4, colour=5)        # ACI 5: blue
            + _spline(*_LB_DXF_HOLE_6, colour=5)
            + _straight_spline([(205, 195), (250, 195), (250, 205),
                                (205, 205)], colour=1))      # red
    return _dxf(tmp_path, "lightburn.dxf", ents, header=header)


def test_dxf_spline_outline_keeps_every_corner(tmp_path):
    """LightBurn writes a whole outline -- corners, straight edges and all --
    as one spline. Sampling it evenly cut across its corners (the straight
    edges leaned) and left circles lumpy 16-gons. Every corner must be a
    point of the import, with nothing added along the straight edges."""
    teeth = [(60 - 2 * i, 12 if i % 2 else 10) for i in range(31)]
    corners = [(0, 0), (60, 0)] + teeth
    shapes = import_dxf(_dxf(tmp_path, "teeth.dxf",
                             _straight_spline(corners, colour=1)))
    assert len(shapes) == 1 and shapes[0].close_path
    got = [shapes[0].transform.apply(p) for p in shapes[0].points]
    assert len(got) == len(corners)
    for x, y in corners:
        assert min((g - Vec2(x, y)).length() for g in got) < 1e-6


def test_dxf_spline_circles_are_circles(tmp_path):
    shapes = import_dxf(_lightburn_dxf(tmp_path),
                        color_layers={"#0066ff": "Stitch", "#ff0000": "Cut"})
    holes = [s for s in shapes if isinstance(s, Circle)]
    assert len(holes) == 2 and len(shapes) == 3
    assert all(h.layer == "Stitch" and abs(h.rx - 0.5) < 1e-3 for h in holes)
    a, b = sorted(holes, key=lambda h: h.transform.x)
    assert abs((b.transform.x - a.transform.x) - 32.0) < 1e-3
    outline = [s for s in shapes if not isinstance(s, Circle)][0]
    assert outline.layer == "Cut" and len(outline.points) == 4
    # a true NURBS circle (rational, as Rhino writes one) is one too
    w = math.sqrt(0.5)
    ring = [(10, 0), (10, 10), (0, 10), (-10, 10), (-10, 0), (-10, -10),
            (0, -10), (10, -10), (10, 0)]
    nurbs = _spline(ring, [0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 4], colour=7,
                    weights=[1, w, 1, w, 1, w, 1, w, 1], degree=2)
    shapes = import_dxf(_dxf(tmp_path, "nurbs.dxf", nurbs))
    assert len(shapes) == 1 and isinstance(shapes[0], Circle)
    assert abs(shapes[0].rx - 10.0) < 1e-6


def test_dxf_ellipse_uses_ratio_and_rotation(tmp_path):
    """ELLIPSE: centre + major-axis vector + minor/major ratio."""
    ent = (_pair(0, "ELLIPSE") + _pair(10, 100) + _pair(20, 0) + _pair(30, 0)
           + _pair(11, 20) + _pair(21, 0) + _pair(31, 0) + _pair(40, 0.5)
           + _pair(41, 0) + _pair(42, 2 * math.pi))
    shapes = import_dxf(_dxf(tmp_path, "el.dxf", ent))
    assert len(shapes) == 1
    w, h = _w(shapes[0])
    assert abs(w - 40.0) < 0.1 and abs(h - 20.0) < 0.1      # 2*20 by 2*10


def test_dxf_block_insert_is_expanded_with_rotation(tmp_path):
    """Geometry parked in BLOCKS and placed by INSERT used to vanish."""
    blocks = (_pair(0, "SECTION") + _pair(2, "BLOCKS")
              + _pair(0, "BLOCK") + _pair(2, "PART")
              + _pair(10, 0) + _pair(20, 0)
              + _pair(0, "LINE") + _pair(10, 0) + _pair(20, 0)
              + _pair(11, 10) + _pair(21, 0)
              + _pair(0, "ENDBLK") + _pair(0, "ENDSEC"))
    ent = (_pair(0, "INSERT") + _pair(2, "PART")
           + _pair(10, 5) + _pair(20, 5) + _pair(50, 90))
    shapes = import_dxf(_dxf(tmp_path, "ins.dxf", ent, blocks=blocks))
    assert len(shapes) == 1                     # the block's line came through
    w, h = _w(shapes[0])
    assert abs(w) < 1e-6 and abs(h - 10.0) < 1e-6   # rotated 90: now vertical


def test_dxf_insert_is_scaled_once_not_twice(tmp_path):
    """An INSERT's placement is built in its own coordinate space, so the
    document's unit scale must be composed on top exactly once -- applying it
    to the insertion point as well flings block contents far off the pattern."""
    hdr = (_pair(0, "SECTION") + _pair(2, "HEADER")
           + _pair(9, "$INSUNITS") + _pair(70, 1)       # inches
           + _pair(0, "ENDSEC"))
    blocks = (_pair(0, "SECTION") + _pair(2, "BLOCKS")
              + _pair(0, "BLOCK") + _pair(2, "LOGO")
              + _pair(10, 0) + _pair(20, 0)
              + _pair(0, "CIRCLE") + _pair(10, 0) + _pair(20, 0) + _pair(40, 0.5)
              + _pair(0, "ENDBLK") + _pair(0, "ENDSEC"))
    # a 4x2 in panel with the logo inserted at (3, 1) in
    ent = (_pair(0, "LWPOLYLINE") + _pair(90, 4) + _pair(70, 1)
           + _pair(10, 0) + _pair(20, 0) + _pair(10, 4) + _pair(20, 0)
           + _pair(10, 4) + _pair(20, 2) + _pair(10, 0) + _pair(20, 2)
           + _pair(0, "INSERT") + _pair(2, "LOGO") + _pair(10, 3) + _pair(20, 1))
    shapes = import_dxf(_dxf(tmp_path, "ins2.dxf", ent, header=hdr,
                             blocks=blocks))
    circ = [s for s in shapes if isinstance(s, Circle)][0]
    assert abs(circ.transform.x - 3 * 25.4) < 1e-6      # not 3 * 25.4 * 25.4
    assert abs(circ.transform.y - 1 * 25.4) < 1e-6
    assert abs(circ.rx - 0.5 * 25.4) < 1e-6
    # and it lands INSIDE the panel, not thousands of mm away
    panel = [s for s in shapes if isinstance(s, Polygon)][0]
    x0, y0, x1, y1 = panel.bounds()
    assert x0 < circ.transform.x < x1 and y0 < circ.transform.y < y1


def test_dxf_insunits_scales_inches_to_mm(tmp_path):
    """A model built in inches must not import 25.4x too small."""
    def doc(units):
        hdr = (_pair(0, "SECTION") + _pair(2, "HEADER")
               + _pair(9, "$INSUNITS") + _pair(70, units) + _pair(0, "ENDSEC"))
        ent = (_pair(0, "LINE") + _pair(10, 0) + _pair(20, 0)
               + _pair(11, 1) + _pair(21, 0)
               + _pair(0, "CIRCLE") + _pair(10, 5) + _pair(20, 0) + _pair(40, 1))
        return import_dxf(_dxf(tmp_path, f"u{units}.dxf", ent, header=hdr))

    for units, mm in ((1, 25.4), (4, 1.0), (5, 10.0), (0, 1.0)):
        shapes = doc(units)
        line = [s for s in shapes if isinstance(s, PathShape)][0]
        circ = [s for s in shapes if isinstance(s, Circle)][0]
        assert abs(_w(line)[0] - mm) < 1e-6      # the 1-unit line
        assert abs(circ.rx - mm) < 1e-6          # radii scale too


def test_dxf_parser_resyncs_after_a_stray_line(tmp_path):
    """A DXF is strictly code line / value line. One stray line used to swap
    the two for the whole rest of the file, turning it into noise."""
    a = (_pair(0, "LINE") + _pair(10, 0) + _pair(20, 0)
         + _pair(11, 30) + _pair(21, 0))
    b = (_pair(0, "LINE") + _pair(10, 0) + _pair(20, 50)
         + _pair(11, 40) + _pair(21, 50))
    shapes = import_dxf(_dxf(tmp_path, "sync.dxf", a + "\n" + b))
    assert len(shapes) == 2                      # the one AFTER the junk survives
    assert abs(_w(shapes[1])[0] - 40.0) < 1e-6   # ...with its real geometry


def test_dxf_polygon_mesh_is_skipped(tmp_path):
    """A POLYLINE flagged as a 3D mesh isn't a contour -- importing its raw
    vertices would scatter junk across the pattern."""
    mesh = (_pair(0, "POLYLINE") + _pair(70, 64)
            + _pair(0, "VERTEX") + _pair(10, 0) + _pair(20, 0)
            + _pair(0, "VERTEX") + _pair(10, 9) + _pair(20, 9)
            + _pair(0, "SEQEND"))
    real = (_pair(0, "LINE") + _pair(10, 0) + _pair(20, 0)
            + _pair(11, 10) + _pair(21, 0))
    shapes = import_dxf(_dxf(tmp_path, "mesh.dxf", mesh + real))
    assert len(shapes) == 1


def test_dxf_layer_name_maps_to_our_layers(tmp_path):
    """Rhino users organise by layer, so honour a layer literally named
    Cut/Stitch/Score/Engrave when no colour mapping matched."""
    ent = (_pair(0, "LINE") + _pair(8, "Score") + _pair(10, 0) + _pair(20, 0)
           + _pair(11, 10) + _pair(21, 0)
           + _pair(0, "LINE") + _pair(8, "RandomName") + _pair(10, 0)
           + _pair(20, 5) + _pair(11, 10) + _pair(21, 5))
    layers = [s.layer for s in import_dxf(_dxf(tmp_path, "ly.dxf", ent))]
    assert layers == ["Score", "Cut"]


def test_import_file_dispatch_and_reject(tmp_path):
    with pytest.raises(ValueError):
        import_file(str(tmp_path / "x.txt"))


def test_gui_import_adds_shapes(tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from leathercad_app.mainwindow import MainWindow
    QApplication.instance() or QApplication([])

    svg = """<svg xmlns='http://www.w3.org/2000/svg' width='50mm' viewBox='0 0 50 50'>
      <rect x='5' y='5' width='30' height='20'/></svg>"""
    p = tmp_path / "in.svg"
    p.write_text(svg)
    win = MainWindow(Document())
    assert win.import_path(str(p)) == 1
    assert len(win.doc.shapes) == 1
    assert win._unsaved_changes                    # import is an edit


def test_circle_elements_import_as_real_circles(tmp_path):
    """<circle> becomes a parametric Circle (5 snap nodes), not a dense
    polygon -- the fix for laggy dragging after importing stitched SVGs."""
    svg = """<svg xmlns='http://www.w3.org/2000/svg' width='100mm' viewBox='0 0 100 100'>
      <circle cx='20' cy='20' r='6'/>
      <g transform='rotate(30)'><ellipse cx='60' cy='20' rx='8' ry='4'/></g>
    </svg>"""
    p = tmp_path / "c.svg"
    p.write_text(svg)
    shapes = import_svg(str(p))
    kinds = sorted(type(s).__name__ for s in shapes)
    assert "Circle" in kinds                        # axis-aligned: parametric
    assert "Polygon" in kinds                       # rotated: safe fallback
    circ = [s for s in shapes if isinstance(s, Circle)][0]
    assert abs(circ.rx - 6.0) < 1e-6


# Two stitch holes exactly as LightBurn exports them (from a real file): a
# circle is a <path> of Bezier arcs -- four, or six once it has been edited --
# mirrored by its transform, on its blue C01 layer; the outline is red C02.
_LB_HEAD = ("<svg xmlns='http://www.w3.org/2000/svg' width='371.498mm' "
            "height='260.000mm' viewBox='-505.498810 173.000031 371.497772 "
            "259.999969'>")
_LB_STYLE = ("stroke-width:0.050000mm;stroke-linecap:round;"
             "stroke-linejoin:round;fill:none")
_LB_HOLE_4 = ("M413.998596,264.000031C413.998596,263.723877,414.222473,"
              "263.500031,414.498596,263.500031C414.77478,263.500031,414.998657,"
              "263.723877,414.998688,264.000031C414.998657,264.276184,414.77478,"
              "264.500031,414.498596,264.500031C414.222473,264.500031,413.998596,"
              "264.276184,413.998596,264.000031z")
_LB_HOLE_6 = ("M417.99881,264.000031C417.998779,263.723938,418.222534,263.500092,"
              "418.498596,263.500031C418.631226,263.500031,418.758362,263.552704,"
              "418.852142,263.646484C418.945923,263.740234,418.998596,263.867432,"
              "418.998566,264.000031C418.998596,264.132629,418.945923,264.259827,"
              "418.852142,264.353577C418.758362,264.447357,418.631226,264.500031,"
              "418.498596,264.500031C418.222534,264.499969,417.998779,264.276123,"
              "417.99881,264.000031z")


def _lightburn_svg(tmp_path):
    def path(colour, d):
        return (f"<path transform='matrix(-1,0,0,1,0,0)' "
                f"style='stroke:{colour};{_LB_STYLE}' d='{d}'/>")
    p = tmp_path / "lightburn.svg"
    p.write_text(_LB_HEAD
                 + path("#0000ff", _LB_HOLE_4) + path("#0000ff", _LB_HOLE_6)
                 + path("#ff0000", "M405,255L425,255L425,275L405,275z")
                 + "</svg>")
    return p


def _bezier_circle(cx, cy, r):
    """A circle as four cubic quarter-arcs, the way most programs draw one."""
    k = 0.5522847498 * r
    return (f"M{cx + r},{cy} C{cx + r},{cy + k} {cx + k},{cy + r} {cx},{cy + r} "
            f"C{cx - k},{cy + r} {cx - r},{cy + k} {cx - r},{cy} "
            f"C{cx - r},{cy - k} {cx - k},{cy - r} {cx},{cy - r} "
            f"C{cx + k},{cy - r} {cx + r},{cy - k} {cx + r},{cy} Z")


def test_lightburn_circles_import_as_real_circles(tmp_path):
    """LightBurn writes no <circle>: each hole is a closed path of Bezier
    arcs. They must come in as real circles -- they arrived as 16-sided
    polygons, which "Circles -> stitch holes" couldn't take."""
    shapes = import_svg(str(_lightburn_svg(tmp_path)),
                        color_layers={"#0000ff": "Stitch", "#ff0000": "Cut"})
    holes = [s for s in shapes if isinstance(s, Circle)]
    assert len(holes) == 2 and len(shapes) == 3
    assert all(h.layer == "Stitch" for h in holes)
    assert all(abs(h.rx - 0.5) < 1e-3 and h.rx == h.ry for h in holes)
    # 4 mm apart, level, and mirrored into place like the outline
    (a, b) = sorted(holes, key=lambda h: h.transform.x)
    assert abs((b.transform.x - a.transform.x) - 4.0) < 1e-3
    assert abs(b.transform.y - a.transform.y) < 1e-3
    outline = [s for s in shapes if isinstance(s, Polygon)][0]
    x0, y0, x1, y1 = outline.bounds()
    # mirrored, the outline runs -425..-405 and the 418.5 hole is the left
    # one, 6.5 in (unmirrored it would be 9.5); 275 - 264 = 11 up from y0
    assert abs((a.transform.x - x0) - 6.5014) < 1e-3
    assert abs((a.transform.y - y0) - 11.0) < 1e-3


def test_drawn_circles_and_what_is_not_one(tmp_path):
    svg = ("<svg xmlns='http://www.w3.org/2000/svg' width='200mm' "
           "viewBox='0 0 200 200'>"
           # a circle in arcs (Inkscape's way) -> a circle
           "<path d='M 30 20 A 10 10 0 0 1 10 20 A 10 10 0 0 1 30 20 Z'/>"
           # a rotated <circle> is still a circle
           "<g transform='rotate(30)'><circle cx='60' cy='20' r='5'/></g>"
           # these are not circles and stay polygons:
           # an octagon -- its corners on a circle, its edges straight
           "<path d='M 110 20 L 107.07 27.07 L 100 30 L 92.93 27.07 L 90 20 "
           "L 92.93 12.93 L 100 10 L 107.07 12.93 Z'/>"
           # a circle squashed 1 % by its transform: an ellipse
           f"<path transform='scale(1,0.99)' d='{_bezier_circle(140, 20, 10)}'/>"
           # a rounded square: curved corners, straight sides
           "<path d='M 170 10 L 180 10 C 185 10 190 15 190 20 L 190 30 "
           "C 190 35 185 40 180 40 L 170 40 C 165 40 160 35 160 30 L 160 20 "
           "C 160 15 165 10 170 10 Z'/>"
           # a circle traced twice round
           f"<path d='{_bezier_circle(20, 80, 10)[:-1]}"
           f"{_bezier_circle(20, 80, 10)[_bezier_circle(20, 80, 10).index('C'):]}'/>"
           # three quarters of a circle, left open
           "<path d='M 70 80 A 10 10 0 1 1 60 70'/>"
           "</svg>")
    p = tmp_path / "round.svg"
    p.write_text(svg)
    shapes = import_svg(str(p))
    circles = [s for s in shapes if isinstance(s, Circle)]
    assert sorted(round(c.rx, 4) for c in circles) == [5.0, 10.0]
    assert sum(isinstance(s, Polygon) for s in shapes) == 4
    assert sum(isinstance(s, PathShape) for s in shapes) == 1


def test_svg_stroke_colors_map_to_layers(tmp_path):
    svg = """<svg xmlns='http://www.w3.org/2000/svg' width='100mm' viewBox='0 0 100 100'>
      <rect x='0' y='0' width='40' height='20' stroke='#ff0000'/>
      <circle cx='60' cy='10' r='2' stroke='#0066FF'/>
      <g stroke='#00aa00'><line x1='0' y1='50' x2='30' y2='50'/></g>
      <path d='M 0 70 L 20 70' style='stroke:#888888'/>
    </svg>"""
    p = tmp_path / "cl.svg"
    p.write_text(svg)
    cl = {"#ff0000": "Cut", "#0066ff": "Stitch", "#00aa00": "Score",
          "#888888": "Engrave"}
    layers = [s.layer for s in import_svg(str(p), color_layers=cl)]
    assert layers == ["Cut", "Stitch", "Score", "Engrave"]


def test_dxf_aci_colors_map_to_layers(tmp_path):
    def pair(c, v):
        return f"{c}\n{v}\n"
    body = (pair(0, "SECTION") + pair(2, "ENTITIES")
            + pair(0, "CIRCLE") + pair(62, 5) + pair(10, 0) + pair(20, 0)
            + pair(40, 2)
            + pair(0, "LINE") + pair(62, 1) + pair(10, 10) + pair(20, 0)
            + pair(11, 40) + pair(21, 0)
            + pair(0, "ENDSEC") + pair(0, "EOF"))
    p = tmp_path / "aci.dxf"
    p.write_text(body)
    cl = {"#0066ff": "Stitch", "#ff0000": "Cut"}
    shapes = import_dxf(str(p), color_layers=cl)
    assert sorted(s.layer for s in shapes) == ["Cut", "Stitch"]


def test_stitched_export_reimports_as_holes(tmp_path):
    """The golden roundtrip: export a stitched piece to SVG, import it back --
    the outline returns as a shape and every blue hole circle returns as a
    real LooseHole (classified by colour), not a dense red polygon."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from leathercad_app.mainwindow import MainWindow
    from leathercad.stitchsettings import StitchSettings
    QApplication.instance() or QApplication([])

    src = Document()
    src.add_shape(Rectangle(width=60, height=40, transform=Transform(x=0, y=0),
                            stitch=StitchSettings(pitch_mm=4.0, inset=3.0),
                            layer="Cut"))
    svg = tmp_path / "stitched.svg"
    export.export_svg(src, str(svg))

    win = MainWindow(Document())
    n = win.import_path(str(svg))
    assert n > 10
    assert len(win.doc.shapes) == 1                 # just the outline
    assert len(win.doc.holes) > 20                  # every hole classified
    assert all(h.layer == "Stitch" for h in win.doc.holes)
    assert abs(win.doc.holes[0].hole_diameter - 1.0) < 0.05


def test_convert_circles_to_holes_command():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from leathercad_app.mainwindow import MainWindow
    from leathercad_app.items import ShapeItem
    QApplication.instance() or QApplication([])

    doc = Document()
    doc.add_shape(Circle(rx=0.6, ry=0.6, transform=Transform(x=5, y=5),
                         layer="Cut"))
    doc.add_shape(Rectangle(width=30, height=20, transform=Transform(x=0, y=0),
                            layer="Cut"))
    win = MainWindow(doc)
    c = win.canvas
    c.rebuild()
    for it in c.scene_obj.items():
        if isinstance(it, ShapeItem):
            it.setSelected(True)
    c.convert_circles_to_holes()                    # circles only; rect stays
    assert len(win.doc.shapes) == 1
    assert len(win.doc.holes) == 1
    h = win.doc.holes[0]
    assert (round(h.point.x, 3), round(h.point.y, 3)) == (5.0, 5.0)
    assert abs(h.hole_diameter - 1.2) < 1e-6


@pytest.mark.parametrize("fmt", ["svg", "dxf"])
def test_lightburn_holes_import_as_stitch_holes(tmp_path, fmt):
    """Blue is LightBurn's C01 and our Stitch layer: the circles LightBurn
    drew there come in as real stitch holes, as our own SVG's do -- from its
    SVG or its DXF alike."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from leathercad_app.mainwindow import MainWindow
    QApplication.instance() or QApplication([])

    src = _lightburn_svg(tmp_path) if fmt == "svg" else _lightburn_dxf(tmp_path)
    win = MainWindow(Document())
    assert win.import_path(str(src)) == 3
    assert len(win.doc.shapes) == 1                 # the red outline
    assert len(win.doc.holes) == 2
    assert all(abs(h.hole_diameter - 1.0) < 1e-3 for h in win.doc.holes)


def test_convert_circles_to_holes_takes_round_polygons():
    """A hole an older import brought in as a 16-sided polygon converts as a
    circle does; an octagon, a tiny hexagon and a rectangle stay shapes."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from leathercad_app.mainwindow import MainWindow
    from leathercad_app.items import ShapeItem
    QApplication.instance() or QApplication([])

    def ngon(n, r, x, y):
        pts = [Vec2(r * math.cos(2 * math.pi * i / n),
                    r * math.sin(2 * math.pi * i / n)) for i in range(n)]
        return Polygon(points=pts, close_path=True, layer="Stitch",
                       transform=Transform(x=x, y=y))

    doc = Document()
    doc.add_shape(ngon(16, 0.5, 5, 5))     # a 1 mm hole, as imported before
    doc.add_shape(ngon(8, 10, 40, 40))     # its edges cut 0.76 mm inside
    doc.add_shape(ngon(6, 0.5, 20, 5))     # fewer than 8 corners
    doc.add_shape(Rectangle(width=30, height=20, transform=Transform(x=0, y=0),
                            layer="Cut"))
    win = MainWindow(doc)
    c = win.canvas
    c.rebuild()
    for it in c.scene_obj.items():
        if isinstance(it, ShapeItem):
            it.setSelected(True)
    c.convert_circles_to_holes()
    assert len(win.doc.holes) == 1 and len(win.doc.shapes) == 3
    h = win.doc.holes[0]
    assert (round(h.point.x, 3), round(h.point.y, 3)) == (5.0, 5.0)
    assert abs(h.hole_diameter - 1.0) < 1e-3
