"""Dockable panels: shape/stitch properties and the layer manager."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QFormLayout, QGroupBox, QDoubleSpinBox, QCheckBox,
    QComboBox, QSlider, QLabel, QPushButton, QListWidget, QListWidgetItem,
    QHBoxLayout, QColorDialog, QSpinBox, QAbstractSpinBox, QLineEdit,
)

from leathercad.stitchsettings import StitchSettings
from leathercad.geometry import Vec2
from leathercad.shapes import Rectangle, Ellipse, Circle, Polygon, PathShape
from leathercad.layers import Layer, ROLES
from .items import ShapeItem, StitchLineItem, HoleItem, DimensionItem, TextItem
from .mathspin import MathSpinBox, NoWheelComboBox, NoWheelSpinBox

try:
    import shiboken6

    def _alive(obj) -> bool:
        return obj is not None and shiboken6.isValid(obj)
except Exception:  # pragma: no cover
    def _alive(obj) -> bool:
        return obj is not None


# Geometry fields keep 4 decimals (0.1 micron): a QDoubleSpinBox rounds every
# value -- typed or computed from an expression -- to its decimals, and 2 was
# not enough to hit an exact pitch round a corner (R10.5328 came out R10.53).
# Trailing zeros are hidden, so 191.06 still reads 191.06, not 191.0600.
_GEOM_DECIMALS = 4


class _OrNotSet(MathSpinBox):
    """A length, or Not set (its lowest value)."""

    def valueFromText(self, text: str) -> float:   # noqa: N802
        if text.strip().lower().startswith("not") or not text.strip():
            return self.minimum()
        return super().valueFromText(text)


def _spin(lo, hi, step=1.0, decimals=2, suffix=" mm",
          cls=MathSpinBox) -> QDoubleSpinBox:
    s = cls()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    s.setDecimals(decimals)
    s.trim_zeros = decimals > 2
    s.setSuffix(suffix)
    if suffix == " mm":
        from . import units
        s.physical = True
        units.register_spin(s)
    s.setButtonSymbols(QAbstractSpinBox.NoButtons)
    s.setKeyboardTracking(False)
    return s


def _kept(spin, cur: float) -> float:
    """The spinbox's value, or ``cur`` unchanged if the box still shows ``cur``
    as loaded. _apply writes every field back whenever any one changes; without
    this, editing (say) the layer would snap the position to the 4-decimal
    display and nudge the shape off whatever was drawn to meet it."""
    step = 0.5 * 10.0 ** -spin.decimals()
    if abs(spin.value() - round(cur, spin.decimals())) < step:
        return cur
    return spin.value()


# Tooltips for the stitch controls: what each one does, in the words of the
# guide's table, so the panel itself says what an option will and won't do.
_TIPS = {
    "punch": ("The pricking-iron style, which sets the hole SHAPE:\n"
              "Round = round holes (pick a diameter below).\n"
              "Oblique = a flat, shallow-slanted slit (≈ 22°).\n"
              "French = a finer, steeper slit (≈ 42°) — the Blanchard look; "
              "same slit, different default length and slant.\n"
              "Diamond = a lozenge, angled like the awl."),
    "pitch_combo": ("Stitch spacing — the standard iron ladder, each with its "
                    "SPI. Pick Custom… to type any value (math works: "
                    "25.4/7)."),
    "pitch": ("The exact pitch in use. Shown whenever the stored value is not "
              "one of the presets."),
    "inset": ("How far the stitch line sits in from the cut edge. The holes "
              "follow the true offset of the outline, so a rounded corner "
              "stays concentric. Type a negative number for an outset: the "
              "stitch line runs that far OUTSIDE the outline — round a belt "
              "loop slot or any cutout, with the holes in the leather around "
              "it. Closed outlines only — a drawn seam or an open path IS "
              "the stitch line."),
    "fit": ("Fit to corners & ends: the pitch is nudged to the nearest "
            "whole-hole count so a hole lands on every corner and both ends "
            "(check the readout for how far it moved).\n"
            "Exact pitch: march at precisely the pitch and let the last gap "
            "fall where it may."),
    "hole_dia_combo": ("Round holes only — the hole's own diameter, "
                       "independent of the spacing. Custom… to type one."),
    "hole_dia": "The exact hole diameter in use.",
    "slit_len": "Length of each slit / diamond (the tooth size). Rescaled "
                "when you pick a pitch preset; a typed value stays.",
    "slit_angle": "Slant of each slit / diamond off the stitch line.",
    "rows": ("2 (double) adds a second row of holes for a saddle-stitched "
             "strap, rung-aligned along the straights. On a closed outline "
             "the fitted row stays at the inset and the second row sits the "
             "row spacing further in (further out round an outset); a drawn "
             "seam gets a row either side. "
             "Where the inner row would pinch at a corner it is thinned, "
             "never closer than ¾ of the pitch."),
    "row_spacing": "Distance between the two rows.",
    "backstitch": ("Marks N holes at each END of an open run as the "
                   "backstitch zone — markers only, no extra holes are cut. "
                   "A closed outline has no ends, so it is not offered there."),
    "symmetry": ("Force the holes to be mirror-symmetric about the shape's "
                 "vertical or horizontal centre axis so a flipped piece lines "
                 "up back-to-back. Closed outlines only, and only an outline "
                 "that is itself symmetric about that axis can comply — the "
                 "readout widens when the fit had to give."),
    "corners": ("How holes sit on a rounded corner's arc (closed outlines "
                "only; every corner's holes stay symmetric about its apex):\n"
                "auto — tries each strategy, keeps the one closest to your "
                "pitch.\nmidpoint — a hole on the apex.\nstraddle — an even "
                "pair around a bare apex, when that fits without crowding; "
                "holes are never forced closer than ¾ of the pitch, so a "
                "corner too short for that is fitted freely instead."),
}
_CLOSED_ONLY = "\n\nNot available here: this is an open path, not a closed outline."


def _is_line(sh) -> bool:
    """A straight 2-point open path: a line or construction line, or a
    straight segment left by Trim, Join or Break apart."""
    from leathercad.shapes import straight_line_ends
    return straight_line_ends(sh) is not None


def _line_len_ang(sh):
    import math
    from leathercad.shapes import straight_line_ends
    p0, p1 = straight_line_ends(sh)
    return (math.hypot(p1.x - p0.x, p1.y - p0.y),
            math.degrees(math.atan2(p1.y - p0.y, p1.x - p0.x)))


class PropertiesPanel(QWidget):
    committed = Signal()   # a discrete edit finished -> caller pushes undo state
    # Stitching > Use for new shapes: carries the piece's StitchSettings
    useForNewShapes = Signal(object)

    def __init__(self, canvas):
        super().__init__()
        self.canvas = canvas
        self._item = None
        self._multi = []          # the other selected items an edit also hits
        self._dirty = set()       # widgets changed since the selection loaded
        self._loading = False
        self._build()
        self.setEnabled(False)

    # -- construction ---------------------------------------------------
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        # A clearer frame around each group -- the Fusion default hairline is
        # nearly invisible. A mid grey with alpha reads on both light and dark.
        self.setStyleSheet("""
            QGroupBox {
                border: 1px solid rgba(140, 142, 148, 0.85);
                border-radius: 5px;
                margin-top: 9px;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 8px;
                padding: 0 4px;
            }
        """)

        # Transform
        self.g_transform = QGroupBox("Transform")
        f = QFormLayout(self.g_transform)
        self.pos_x = _spin(-100000, 100000, 1.0, _GEOM_DECIMALS)
        self.pos_y = _spin(-100000, 100000, 1.0, _GEOM_DECIMALS)
        self.rot = _spin(-360, 360, 1.0, 1, " °")
        self.mirror = QCheckBox("Mirror (laser from back)")
        f.addRow("X", self.pos_x)
        f.addRow("Y", self.pos_y)
        f.addRow("Rotation", self.rot)
        f.addRow("", self.mirror)
        root.addWidget(self.g_transform)

        # Rectangle geometry
        self.g_rect = QGroupBox("Rectangle")
        fr = QFormLayout(self.g_rect)
        self.w = _spin(0.1, 100000, 1.0, _GEOM_DECIMALS)
        self.h = _spin(0.1, 100000, 1.0, _GEOM_DECIMALS)
        self.corner = _spin(0.0, 100000, 0.5, _GEOM_DECIMALS)
        fr.addRow("Width", self.w)
        fr.addRow("Height", self.h)
        fr.addRow("Corner radius", self.corner)
        root.addWidget(self.g_rect)

        # Ellipse geometry
        self.g_ellipse = QGroupBox("Ellipse")
        fe = QFormLayout(self.g_ellipse)
        self.rx = _spin(0.1, 100000, 1.0, _GEOM_DECIMALS)
        self.ry = _spin(0.1, 100000, 1.0, _GEOM_DECIMALS)
        fe.addRow("Radius X", self.rx)
        fe.addRow("Radius Y", self.ry)
        root.addWidget(self.g_ellipse)

        # Circle geometry: ONE radius (editing an ellipse's two radii on a
        # circle quietly turned it into an oval that the grips, Scale and
        # Offset then re-rounded in different ways)
        self.g_circle = QGroupBox("Circle")
        fc = QFormLayout(self.g_circle)
        self.circ_r = _spin(0.05, 100000, 1.0, _GEOM_DECIMALS)
        self.circ_d = _spin(0.1, 200000, 1.0, _GEOM_DECIMALS)
        fc.addRow("Radius", self.circ_r)
        fc.addRow("Diameter", self.circ_d)
        root.addWidget(self.g_circle)

        # Polygon geometry
        self.g_poly = QGroupBox("Polygon")
        fp = QFormLayout(self.g_poly)
        self.poly_radius = _spin(0.0, 100000, 0.5, _GEOM_DECIMALS)
        self.poly_info = QLabel("-")
        fp.addRow("Corner radius", self.poly_radius)
        fp.addRow("Points", self.poly_info)
        root.addWidget(self.g_poly)

        # Line geometry (a 2-point path): length + angle, first point pinned
        self.g_line = QGroupBox("Line")
        fl = QFormLayout(self.g_line)
        self.line_len = _spin(0.01, 100000, 1.0, _GEOM_DECIMALS)
        self.line_angle = _spin(-360, 360, 1.0, 1, " °")
        fl.addRow("Length", self.line_len)
        fl.addRow("Angle", self.line_angle)
        root.addWidget(self.g_line)

        # Text / lettering (editable): applied live, re-bakes the glyph contours
        self.g_text = QGroupBox("Text")
        ft = QFormLayout(self.g_text)
        self.text_str = QLineEdit()
        self.text_font = NoWheelComboBox()
        from PySide6.QtGui import QFontDatabase
        self.text_font.addItems(QFontDatabase.families())
        self.text_size = _spin(0.5, 1000.0, 1.0, 1)
        self.text_tracking = _spin(-50.0, 200.0, 1.0, 1, " %")
        self.text_bold = QCheckBox("Bold")
        self.text_italic = QCheckBox("Italic")
        ft.addRow("String", self.text_str)
        ft.addRow("Font", self.text_font)
        ft.addRow("Cap height", self.text_size)
        ft.addRow("Tracking", self.text_tracking)
        ft.addRow("", self.text_bold)
        ft.addRow("", self.text_italic)
        root.addWidget(self.g_text)

        # Appearance
        self.g_appear = QGroupBox("Appearance")
        fa = QFormLayout(self.g_appear)
        self.layer_combo = NoWheelComboBox()
        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(10, 100)
        # what the piece is called: its label on a printed pattern, its line
        # in the PDF's piece list and in the nesting report
        self.piece_name = QLineEdit()
        self.piece_name.setPlaceholderText("e.g. Front panel")
        self.piece_name.setToolTip("The piece's name: printed on it in a 1:1 "
                                   "PDF and listed on the details page")
        fa.addRow("Name", self.piece_name)
        fa.addRow("Layer", self.layer_combo)
        fa.addRow("Opacity", self.opacity)
        self.keepout = _spin(0.0, 500.0, 0.5, 2)
        self.keepout.setToolTip(
            "Stitch holes keep this far from the shape's centre: the cap or "
            "flange of a piece of hardware plus clearance. 0 = none.")
        fa.addRow("Stitch keep-out", self.keepout)
        # the leather a piece is cut from: what it is as thick as when
        # the pieces are put together in the 3D assembly preview
        self.thickness = _spin(0.0, 12.0, 0.1, _GEOM_DECIMALS, cls=_OrNotSet)
        self.thickness.setSpecialValueText("Not set")
        self.thickness.setToolTip(
            "How thick this piece's leather is: the 3D assembly preview "
            "stacks and folds it at this thickness. Not set (0) = the "
            "preview gives it one when the piece is put on a stack.")
        fa.addRow("Leather thickness", self.thickness)
        self._appear_form = fa
        root.addWidget(self.g_appear)

        # Stitching
        self.g_stitch = QGroupBox("Stitching")
        self.g_stitch.setCheckable(True)
        fs = QFormLayout(self.g_stitch)
        self._stitch_form = fs
        # Punch = style + pitch. Style picks the hole SHAPE; pitch (the standard
        # ladder, shared across makers) is the primary selector. Round holes add
        # a diameter selector. ``_cur_hole_style`` is the low-level render/export
        # primitive (round | slit | diamond) the style maps to.
        self._cur_hole_style = "round"
        self._path_rows_vis = True     # pitch/fit/... shown (hidden for baked)
        self.punch_style = NoWheelComboBox()
        for key in ("round", "oblique", "french", "diamond"):
            self.punch_style.addItem(key.capitalize(), key)
        self.pitch_combo = NoWheelComboBox()
        self._build_pitch_combo()
        self.pitch = _spin(0.5, 50, 0.05, _GEOM_DECIMALS)
        self.hole_dia_combo = NoWheelComboBox()
        self._build_dia_combo()
        self.inset = _spin(-100, 100, 0.5, _GEOM_DECIMALS)   # < 0: an outset
        # Two fits, because only two exist: the engine reads the path's own
        # closedness, so the old 'endpoints' / 'closed' entries were the same
        # thing as 'auto' on every shape (they still load as 'auto').
        self.fit = NoWheelComboBox()
        self.fit.addItem("Fit to corners & ends", "auto")
        self.fit.addItem("Exact pitch (last gap floats)", "none")
        self.hole_dia = _spin(0.1, 10, 0.1, _GEOM_DECIMALS)
        self.slit_len = _spin(0.2, 10, 0.1, _GEOM_DECIMALS)
        self.slit_angle = _spin(-89, 89, 1.0, 1, " °")
        self.rows = NoWheelComboBox()
        self.rows.addItems(["1 (single)", "2 (double)"])
        self.row_spacing = _spin(0.5, 20, 0.5, _GEOM_DECIMALS)
        self.backstitch = NoWheelSpinBox()
        self.backstitch.setRange(0, 8)
        self.backstitch.setSuffix(" holes")
        self.backstitch.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.symmetry = NoWheelComboBox()
        self.symmetry.addItems(["none", "vertical", "horizontal"])
        self.corner_style = NoWheelComboBox()
        self.corner_style.addItems(["auto", "midpoint", "straddle"])
        for wdg, key in ((self.punch_style, "punch"),
                         (self.pitch_combo, "pitch_combo"), (self.pitch, "pitch"),
                         (self.inset, "inset"), (self.fit, "fit"),
                         (self.hole_dia_combo, "hole_dia_combo"),
                         (self.hole_dia, "hole_dia"), (self.slit_len, "slit_len"),
                         (self.slit_angle, "slit_angle"), (self.rows, "rows"),
                         (self.row_spacing, "row_spacing"),
                         (self.backstitch, "backstitch"),
                         (self.symmetry, "symmetry"),
                         (self.corner_style, "corners")):
            wdg.setToolTip(_TIPS[key])
        fs.addRow("Punch", self.punch_style)
        fs.addRow("Pitch", self.pitch_combo)
        fs.addRow("Exact pitch", self.pitch)        # the box shows its unit
        fs.addRow("Inset from edge", self.inset)
        fs.addRow("Fit", self.fit)
        fs.addRow("Hole ø", self.hole_dia_combo)
        fs.addRow("Exact hole ø", self.hole_dia)
        fs.addRow("Slit length", self.slit_len)
        fs.addRow("Slit angle", self.slit_angle)
        fs.addRow("Rows", self.rows)
        fs.addRow("Row spacing", self.row_spacing)
        fs.addRow("Backstitch", self.backstitch)
        fs.addRow("Symmetry", self.symmetry)
        fs.addRow("Corners", self.corner_style)
        # which edges are sewn (set by right-clicking an edge on the canvas)
        self.edges_label = QLabel("all")
        self.edges_reset = QPushButton("Stitch all")
        self.edges_reset.setToolTip(
            "Sew every edge again. To leave an edge unsewn (a pocket's open "
            "mouth), right-click that edge on the canvas → Don't stitch this "
            "edge.")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.edges_label, 1)
        row.addWidget(self.edges_reset)
        self.edges_row = QWidget()
        self.edges_row.setLayout(row)
        fs.addRow("Edges sewn", self.edges_row)
        self.edges_reset.clicked.connect(self._stitch_all_edges)
        # this piece's punch, pitch and inset become what every new shape
        # starts with (the main window saves them for next time)
        self.use_for_new = QPushButton("Use for new shapes")
        self.use_for_new.setToolTip(
            "Make this piece's punch, pitch, inset and fit the stitching every "
            "new shape starts with — now and next time you open Stitch Hero.\n"
            "With Perfect fit on, new rectangles, circles and ovals then snap "
            "to sizes that are exact for this pitch and inset.")
        self.use_for_new.clicked.connect(self._use_for_new_shapes)
        fs.addRow("", self.use_for_new)
        root.addWidget(self.g_stitch)

        self.readout = QLabel("")
        self.readout.setWordWrap(True)
        # palette-based so it stays readable in both light and dark themes
        self.readout.setStyleSheet("color: palette(mid);")
        root.addWidget(self.readout)
        root.addStretch(1)

        # wire up: valueChanged does live preview; editingFinished commits undo
        for wdg in (self.pos_x, self.pos_y, self.rot, self.w, self.h,
                    self.corner, self.rx, self.ry, self.circ_r, self.circ_d,
                    self.poly_radius, self.line_len, self.line_angle,
                    self.pitch, self.inset, self.hole_dia, self.slit_len,
                    self.slit_angle):
            wdg.valueChanged.connect(self._apply)
            wdg.editingFinished.connect(self._commit)
        self.keepout.valueChanged.connect(self._apply)
        self.keepout.editingFinished.connect(self._commit)
        self.thickness.valueChanged.connect(self._apply)
        self.thickness.editingFinished.connect(self._commit)
        self.row_spacing.valueChanged.connect(self._apply)
        self.row_spacing.editingFinished.connect(self._commit)
        self.backstitch.valueChanged.connect(self._apply)
        self.backstitch.editingFinished.connect(self._commit)
        self.rows.currentIndexChanged.connect(self._apply_commit)
        self.symmetry.currentIndexChanged.connect(self._apply_commit)
        self.corner_style.currentIndexChanged.connect(self._apply_commit)
        self.mirror.stateChanged.connect(self._apply_commit)
        self.opacity.valueChanged.connect(self._apply)
        self.opacity.sliderReleased.connect(self._commit)
        # a keyboard step or a click in the groove is a finished edit too --
        # only a handle drag waits for the release
        self.opacity.valueChanged.connect(self._opacity_stepped)
        self._focus_pending = False
        self.layer_combo.currentIndexChanged.connect(self._apply_commit)
        self.piece_name.editingFinished.connect(self._name_edited)
        self.fit.currentIndexChanged.connect(self._apply_commit)
        self.g_stitch.toggled.connect(self._apply_commit)
        self.punch_style.currentIndexChanged.connect(self._on_punch_style)
        self.pitch_combo.currentIndexChanged.connect(self._on_pitch_combo)
        self.hole_dia_combo.currentIndexChanged.connect(self._on_dia_combo)
        # Text: live preview on change; commit when the field is done being edited.
        self.text_str.textEdited.connect(self._apply)
        self.text_str.editingFinished.connect(self._commit)
        self.text_size.valueChanged.connect(self._apply)
        self.text_size.editingFinished.connect(self._commit)
        self.text_tracking.valueChanged.connect(self._apply)
        self.text_tracking.editingFinished.connect(self._commit)
        self.text_font.currentIndexChanged.connect(self._apply_commit)
        self.text_bold.stateChanged.connect(self._apply_commit)
        self.text_italic.stateChanged.connect(self._apply_commit)

    # -- selection ------------------------------------------------------
    def set_layers(self, layers):
        cur = self.layer_combo.currentData()
        self._loading = True
        self.layer_combo.clear()
        for lyr in layers:
            self.layer_combo.addItem(lyr.name, lyr.name)
        idx = self.layer_combo.findData(cur)
        if idx >= 0:
            self.layer_combo.setCurrentIndex(idx)
        self._loading = False

    def show_selection(self, items):
        items = [it for it in items if _alive(it)]
        self._multi = []
        self._dirty = set()
        if len(items) > 1:
            # Several things at once: shapes, seams and holes share the
            # stitching / hole fields, and shapes the layer and opacity.
            # The first shape leads; only the fields you then CHANGE are
            # written to the rest, so their other settings stay as they are.
            kinds = {type(it) for it in items}
            if kinds <= {ShapeItem, StitchLineItem, HoleItem}:
                lead = next((it for it in items if isinstance(it, ShapeItem)),
                            items[0])
                self._item = lead
                self._multi = [it for it in items if it is not lead]
                self.setEnabled(True)
                self._populate()
                for g in (self.g_transform, self.g_rect, self.g_ellipse,
                          self.g_circle, self.g_poly, self.g_line, self.g_text):
                    g.setVisible(False)
                n_sh = sum(isinstance(it, ShapeItem) for it in items)
                self.readout.setText(
                    f"<b>{len(items)} items selected</b> — a field you change "
                    "applies to all of them"
                    + (f" ({n_sh} shapes)" if n_sh != len(items) else ""))
                self._focus_pending = False
                return
        if len(items) != 1:
            self._item = None
            self.setEnabled(False)
            self.readout.setText(
                f"{len(items)} items selected" if items else "No selection")
            self._focus_pending = False
            return
        self._item = items[0]
        self.setEnabled(True)
        self._populate()
        if self._focus_pending:
            self._focus_pending = False
            self.focus_primary_dimension()

    def _populate(self):
        self._loading = True
        it = self._item
        is_shape = isinstance(it, ShapeItem)
        is_hole = isinstance(it, HoleItem)
        is_stitchline = isinstance(it, StitchLineItem)
        is_text = isinstance(it, TextItem)
        is_baked = is_shape and bool(it.model.baked_holes)
        self.g_rect.setVisible(False)
        self.g_ellipse.setVisible(False)
        self.g_circle.setVisible(False)
        self.g_poly.setVisible(False)
        self.g_line.setVisible(False)
        self.g_text.setVisible(is_text)
        # text and dimensions have no stitch properties
        self.g_stitch.setVisible(not is_text and not isinstance(it, DimensionItem))
        # a hole has a layer (pick a cut layer and it becomes the circle it
        # cuts) but none of a shape's name, opacity, keep-out or thickness
        self.g_appear.setVisible(is_shape or is_hole)
        for w in (self.piece_name, self.opacity):
            self._appear_form.setRowVisible(w, is_shape)
        if is_hole:
            self._appear_form.setRowVisible(self.keepout, False)
            self._appear_form.setRowVisible(self.thickness, False)
        self.g_transform.setVisible(is_shape)
        # Auto-spaced shapes AND drawn seams expose the pitch / fit controls.
        self._set_path_rows_visible((is_shape and not is_baked) or is_stitchline)
        # A drawn seam is the stitch line itself -- it is never inset.
        if is_stitchline:
            self._stitch_form.setRowVisible(self.inset, False)
        # only a shape's stitching makes sense for new shapes (a seam's inset
        # is always 0; attached / loose holes don't fit at all)
        self._stitch_form.setRowVisible(self.use_for_new,
                                        is_shape and not is_baked)
        self.g_stitch.setCheckable(is_shape and not is_baked)

        if is_hole:
            self.g_stitch.setTitle("Hole")
            idx = self.layer_combo.findData(it.hole.layer)
            if idx >= 0:
                self.layer_combo.setCurrentIndex(idx)
            self._load_hole_style(it.hole)
            self._loading = False
            self._update_readout()
            return

        # editable lettering: string / font / size / style / tracking
        if is_text:
            m = it.model
            self.text_str.setText(m.text)
            # select the model's family, or the bundled default when it is empty
            # / not installed -- never index 0, which would silently rewrite the
            # typeface to some unrelated font on the next edit.
            from .fonts import default_family
            i = self.text_font.findText(m.font_family or default_family())
            if i < 0:
                i = self.text_font.findText(default_family())
            self.text_font.setCurrentIndex(max(0, i))
            self.text_size.setValue(m.size)
            self.text_tracking.setValue(m.tracking)
            self.text_bold.setChecked(m.bold)
            self.text_italic.setChecked(m.italic)
            self._loading = False
            self._update_readout()
            return

        # a dimension is a read-only annotation (no stitch/geometry properties)
        if isinstance(it, DimensionItem):
            self._sync_edges_row()           # never a leftover 'Edges sewn'
            self._loading = False
            self._update_readout()
            return

        if is_shape:
            sh = it.model
            self.keepout.setValue(float(getattr(sh, "keepout", 0.0) or 0.0))
            # shown for hardware (or anything already given one); any shape
            # can get one from right-click -> Stitch keep-out…
            self._appear_form.setRowVisible(
                self.keepout, bool(getattr(sh, "hardware", ""))
                or float(getattr(sh, "keepout", 0.0) or 0.0) > 0)
            # shown for leather: closed outlines on a cut layer (with
            # several things selected, if any of them is one)
            pieces = self._leather()
            self.thickness.setValue(
                float(getattr(pieces[0], "thickness", 0.0) or 0.0)
                if pieces else 0.0)
            self._appear_form.setRowVisible(self.thickness, bool(pieces))
            self.pos_x.setValue(sh.transform.x)
            self.pos_y.setValue(sh.transform.y)
            self.rot.setValue(sh.transform.rotation)
            self.mirror.setChecked(sh.transform.mirror_x)
            self.piece_name.setText(getattr(sh, "name", "") or "")
            self.opacity.setValue(int(sh.opacity * 100))
            idx = self.layer_combo.findData(sh.layer)
            if idx >= 0:
                self.layer_combo.setCurrentIndex(idx)
            if isinstance(sh, Rectangle):
                self.g_rect.setVisible(True)
                self.w.setValue(sh.width)
                self.h.setValue(sh.height)
                self.corner.setValue(sh.corner_radius)
            elif isinstance(sh, Circle):
                self.g_circle.setVisible(True)
                self.circ_r.setValue(sh.rx)
                self.circ_d.setValue(2.0 * sh.rx)
            elif isinstance(sh, Ellipse):
                self.g_ellipse.setVisible(True)
                self.rx.setValue(sh.rx)
                self.ry.setValue(sh.ry)
            elif isinstance(sh, Polygon):
                self.g_poly.setVisible(True)
                self.poly_radius.setValue(sh.corner_radius)
                self.poly_info.setText(str(len(sh.points)))
            elif _is_line(sh):
                self.g_line.setVisible(True)
                length, ang = _line_len_ang(sh)
                self.line_len.setValue(length)
                self.line_angle.setValue(ang)
            if is_baked:
                self.g_stitch.setTitle(f"Holes (grouped · {len(sh.baked_holes)})")
                self._load_hole_style(sh.stitch or StitchSettings())
            else:
                self.g_stitch.setTitle("Stitching")
                st = sh.stitch
                self.g_stitch.setChecked(bool(st and st.enabled))
                # (shows what ticking Stitching gives: a slot, an outset)
                self._load_stitch(st or self._fresh_stitch(sh, enabled=False))
        else:  # StitchLine
            st = it.line.settings
            self.g_stitch.setTitle("Seam stitching")
            self.g_stitch.setChecked(True)
            self._load_stitch(st)
        self._sync_edges_row()
        self._sync_closed_rows()
        self._loading = False
        self._update_readout()

    def sync_geometry_fields(self):
        """Reload the position / size fields from the live model without firing
        _apply. Called when the shape is moved or resized on the canvas so the
        spinboxes never go stale -- otherwise the next _apply (e.g. toggling
        Stitching) would write an old position back and the shape would jump."""
        it = self._item
        if not isinstance(it, ShapeItem) or not _alive(it):
            return
        self._loading = True
        try:
            sh = it.model
            self.pos_x.setValue(sh.transform.x)
            self.pos_y.setValue(sh.transform.y)
            self.rot.setValue(sh.transform.rotation)
            self.mirror.setChecked(sh.transform.mirror_x)
            if isinstance(sh, Rectangle):
                self.w.setValue(sh.width)
                self.h.setValue(sh.height)
                self.corner.setValue(sh.corner_radius)
            elif isinstance(sh, Circle):
                self.circ_r.setValue(sh.rx)
                self.circ_d.setValue(2.0 * sh.rx)
            elif isinstance(sh, Ellipse):
                self.rx.setValue(sh.rx)
                self.ry.setValue(sh.ry)
            elif _is_line(sh):
                length, ang = _line_len_ang(sh)
                self.line_len.setValue(length)
                self.line_angle.setValue(ang)
            from leathercad.shapes import is_slot
            if is_slot(sh) and sh.stitch is None and not sh.baked_holes:
                # what ticking Stitching gives a slot -- holes round it or
                # in it -- goes with whether it now lies in a piece
                self._load_stitch(self._fresh_stitch(sh, enabled=False))
        finally:
            self._loading = False
        self._update_readout()

    def _sync_closed_rows(self):
        """Offer only the options the engine will read for this item. Inset,
        Corners and Symmetry act on a closed outline; Backstitch marks the two
        ENDS of an open run. Each used to sit there live on every item,
        changing nothing -- the 'useless dropdowns'."""
        it = self._item
        if not self._path_rows_vis or not _alive(it):
            return
        if isinstance(it, ShapeItem):
            try:
                path_closed = bool(it.model.local_path().closed)
            except Exception:
                path_closed = True
            res = it._holes
            self._stitch_form.setRowVisible(self.inset, path_closed)
        elif isinstance(it, StitchLineItem):
            path_closed = bool(it.line.closed)
            res = getattr(it, "_holes", None)
        else:
            return
        # an unsewn edge or a keep-out turns a closed outline into open runs
        result_closed = (res.closed if (res is not None and res.count)
                         else path_closed)
        for wdg, key in ((self.corner_style, "corners"),
                         (self.symmetry, "symmetry")):
            wdg.setEnabled(path_closed)
            wdg.setToolTip(_TIPS[key] + ("" if path_closed else _CLOSED_ONLY))
        self._stitch_form.setRowVisible(self.backstitch, not result_closed)

    def _set_path_rows_visible(self, vis: bool):
        # every control that governs where holes GO (as opposed to how they
        # look). Hidden for baked/grouped holes and loose holes, whose
        # positions are fixed -- only the appearance rows (style / ø / slit)
        # stay. Symmetry and Corners belong here too: they only steer the
        # auto-distribution, so they'd do nothing on baked holes.
        self._path_rows_vis = vis
        for w in (self.pitch_combo, self.inset,
                  self.fit, self.rows, self.row_spacing, self.backstitch,
                  self.symmetry, self.corner_style):
            self._stitch_form.setRowVisible(w, vis)
        self._sync_hole_vis()          # the mm entry boxes depend on this too

    def _sync_hole_vis(self):
        """Round holes show the Hole ø dropdown; slit/diamond show slit
        length/angle. The exact mm entry boxes appear only when their dropdown
        is on 'Custom…' -- otherwise the number duplicates the dropdown."""
        slit = self._cur_hole_style in ("slit", "diamond")
        self._stitch_form.setRowVisible(self.hole_dia_combo, not slit)
        self._stitch_form.setRowVisible(self.slit_len, slit)
        self._stitch_form.setRowVisible(self.slit_angle, slit)
        # The dropdown claims a value within 0.02 mm as its preset (25.4/7.5
        # must read as the 7.5 SPI iron) -- but the exact box stays visible
        # whenever the real number differs from the preset's label, so a
        # typed 3.86 is never shown as plain "3.85".
        pitch_custom = not self._matches_preset(self.pitch_combo,
                                                self.pitch.value())
        self._stitch_form.setRowVisible(self.pitch,
                                        self._path_rows_vis and pitch_custom)
        dia_custom = not self._matches_preset(self.hole_dia_combo,
                                              self.hole_dia.value())
        self._stitch_form.setRowVisible(self.hole_dia, (not slit) and dia_custom)

    @staticmethod
    def _matches_preset(combo, value: float) -> bool:
        data = combo.currentData()
        return data is not None and abs(float(data) - value) < 5e-5

    def _load_punch(self, hole_style, punch_style, pitch):
        """Point the style + pitch selectors at a saved hole (shared by shapes,
        seams and loose holes)."""
        self._cur_hole_style = hole_style
        style = self._infer_punch_style(hole_style, punch_style)
        i = self.punch_style.findData(style)
        self.punch_style.setCurrentIndex(i if i >= 0 else 0)
        self._select_preset(self.pitch_combo, pitch)

    def _load_hole_style(self, g):
        self._load_punch(g.hole_style, getattr(g, "punch_style", ""),
                         getattr(g, "pitch_mm", self.pitch.value()))
        self.hole_dia.setValue(g.hole_diameter)
        self._select_preset(self.hole_dia_combo, g.hole_diameter)
        self.slit_len.setValue(g.slit_length)
        self.slit_angle.setValue(g.slit_angle)
        self._sync_hole_vis()

    def _use_for_new_shapes(self):
        it = self._item
        if not _alive(it) or not isinstance(it, ShapeItem):
            return
        st = getattr(it.model, "stitch", None)
        if st is not None:
            self.useForNewShapes.emit(st)

    def _stitch_all_edges(self):
        it = self._item
        if isinstance(it, ShapeItem) and _alive(it):
            self.canvas.stitch_all_edges([it])
            self.show_selection([it])

    def _sync_edges_row(self):
        """'Edges sewn: 3 of 4' with its reset button, only when a stitched
        shape leaves some edges unsewn."""
        it = self._item
        show = False
        if isinstance(it, ShapeItem) and _alive(it):
            from leathercad.shapes import stitched_edge_flags
            m = it.model
            st = m.stitch
            if (st is not None and st.enabled and not m.baked_holes
                    and getattr(m, "stitch_edges", None) is not None):
                flags = stitched_edge_flags(m)
                if not all(flags):
                    self.edges_label.setText(f"{sum(flags)} of {len(flags)}")
                    show = True
        self._stitch_form.setRowVisible(self.edges_row, show)

    def _fresh_stitch(self, sh, enabled: bool = True) -> StitchSettings:
        """The stitching a shape with none starts with when Stitching is
        ticked. A slot cut out of a piece -- drawn inside it, as a belt
        loop's slot is -- has its holes in the leather round it: it starts
        with the new-shape stitching (your iron) at an outset as far out as
        new shapes are stitched in. Anything else, a slot that is a piece of
        its own (a strap, a fob) among them, starts with the built-in
        stitching, holes inside, as it always has."""
        from leathercad.pieces import cut_out_of
        from leathercad.shapes import is_slot
        if is_slot(sh) and cut_out_of(self.canvas.doc, sh) is not None:
            st = self.canvas._default_stitch()
            st.inset = -abs(float(st.inset or 0.0))
            st.enabled = enabled
            return st
        return StitchSettings(enabled=enabled)

    def _load_stitch(self, st: StitchSettings):
        self.pitch.setValue(st.pitch_mm)
        self.inset.setValue(st.inset)
        # 'endpoints' / 'closed' from older files are the fitted mode too
        self.fit.setCurrentIndex(1 if st.fit == "none" else 0)
        self._load_punch(st.hole_style, getattr(st, "punch_style", ""),
                         st.pitch_mm)
        self.hole_dia.setValue(st.hole_diameter)
        self._select_preset(self.hole_dia_combo, st.hole_diameter)
        self.slit_len.setValue(st.slit_length)
        self.slit_angle.setValue(st.slit_angle)
        self.rows.setCurrentIndex(1 if getattr(st, "rows", 1) == 2 else 0)
        self.row_spacing.setValue(getattr(st, "row_spacing", 3.0))
        self.backstitch.setValue(getattr(st, "backstitch", 0))
        i = self.symmetry.findText(getattr(st, "symmetry", "none"))
        self.symmetry.setCurrentIndex(i if i >= 0 else 0)
        i = self.corner_style.findText(getattr(st, "corner_style", "auto"))
        self.corner_style.setCurrentIndex(i if i >= 0 else 0)
        self._sync_hole_vis()
        self._stitch_form.setRowVisible(self.row_spacing, self.rows.currentIndex() == 1)

    # -- punch: style + pitch (+ diameter for round) --------------------
    @staticmethod
    def _infer_punch_style(hole_style, punch_style=""):
        """Best display style for a saved hole: trust an explicit oblique/french
        punch, otherwise read it off the render primitive (old files predate the
        punch field, so a stale 'round' punch on a slit hole is ignored)."""
        if hole_style == "round":
            return "round"
        if hole_style == "diamond":
            return "diamond"
        return punch_style if punch_style in ("oblique", "french") else "oblique"

    def _build_pitch_combo(self):
        from leathercad.irons import STANDARD_PITCHES, mm_to_spi
        self.pitch_combo.blockSignals(True)
        self.pitch_combo.clear()
        for p in STANDARD_PITCHES:
            self.pitch_combo.addItem(f"{p:g} mm  ({mm_to_spi(p):.1f} SPI)",
                                     round(p, 4))
        self.pitch_combo.addItem("Custom…", None)
        self.pitch_combo.blockSignals(False)

    def _build_dia_combo(self):
        from leathercad.irons import ROUND_DIAMETERS
        self.hole_dia_combo.blockSignals(True)
        self.hole_dia_combo.clear()
        for d in ROUND_DIAMETERS:
            self.hole_dia_combo.addItem(f"{d:g} mm", round(d, 4))
        self.hole_dia_combo.addItem("Custom…", None)
        self.hole_dia_combo.blockSignals(False)

    @staticmethod
    def _select_preset(combo, value):
        for i in range(combo.count()):
            data = combo.itemData(i)
            if data is not None and abs(float(data) - value) < 0.02:
                combo.setCurrentIndex(i)
                return
        combo.setCurrentIndex(combo.count() - 1)          # Custom…

    def _apply_style_geometry(self, style):
        """Set the hole primitive + default hole dimensions for a punch style,
        and re-sync the dimension dropdowns to match."""
        from leathercad.irons import geometry_for
        geom = geometry_for(style, self.pitch.value())
        self._cur_hole_style = geom["hole_style"]
        if style == "round":
            self.hole_dia.setValue(geom["hole_diameter"])
            self._select_preset(self.hole_dia_combo, self.hole_dia.value())
        else:
            self.slit_len.setValue(geom["slit_length"])
            self.slit_angle.setValue(geom["slit_angle"])

    def _on_punch_style(self):
        if self._loading:
            return
        style = self.punch_style.currentData()
        self._loading = True
        self._apply_style_geometry(style)         # new hole shape, keep pitch
        self._sync_hole_vis()
        self._loading = False
        self._apply()
        self._commit()

    def _on_pitch_combo(self):
        if self._loading:
            return
        from leathercad.irons import geometry_for
        data = self.pitch_combo.currentData()
        self._loading = True
        if data is not None:
            self.pitch.setValue(float(data))
            # rescale the slit/diamond length to the new pitch (keep the slant)
            if self._cur_hole_style in ("slit", "diamond"):
                self.slit_len.setValue(
                    geometry_for(self.punch_style.currentData(), float(data))
                    ["slit_length"])
        self._sync_hole_vis()             # reveal/hide the "Custom" mm box
        self._loading = False
        if data is not None:
            self._apply()
            self._commit()
        else:
            self.pitch.setFocus()         # Custom… -> let them type

    def _on_dia_combo(self):
        if self._loading:
            return
        data = self.hole_dia_combo.currentData()
        self._loading = True
        if data is not None:
            self.hole_dia.setValue(float(data))
        self._sync_hole_vis()
        self._loading = False
        if data is not None:
            self._apply()
            self._commit()
        else:
            self.hole_dia.setFocus()

    def _commit(self):
        if not self._loading and _alive(self._item):
            self.committed.emit()

    def _opacity_stepped(self):
        if not self.opacity.isSliderDown():
            self._commit()

    def request_focus_after_show(self):
        """The next time a selection is shown, put the keyboard in its primary
        size field. A tool that has just finished asks for this: the panel is
        rebuilt a moment later (selection changes are coalesced), and focusing
        now landed on whatever widget survived the rebuild -- the Layer combo,
        where the next arrow key changed the new piece's layer."""
        self._focus_pending = True
        if _alive(self._item) and self.isEnabled():
            self.focus_primary_dimension()

    def _apply_commit(self):
        self._apply()
        self._commit()

    # -- apply ----------------------------------------------------------
    def _apply(self):
        if self._loading:
            return
        if not _alive(self._item):
            self._item = None
            return
        w = self.sender()
        if w is not None and w is not self:
            self._dirty.add(w)
        self._apply_one()
        if self._multi:
            self._apply_to_others()
            if self._dirty & {self.layer_combo, self.opacity, self.g_stitch}:
                self.canvas.apply_layer_visibility()

    def _name_edited(self):
        """A piece renamed: only when the text really changed (leaving the
        field is no edit), and then as one undo step."""
        if self._loading or not _alive(self._item):
            return
        sh = getattr(self._item, "model", None)
        new = self.piece_name.text().strip()
        if (sh is None or not isinstance(self._item, ShapeItem)
                or (new == (sh.name or "") and not self._multi)):
            return
        self._dirty.add(self.piece_name)
        sh.name = new
        for it in self._multi:
            if _alive(it) and isinstance(it, ShapeItem):
                it.model.name = new
        self.canvas.documentChangedSig.emit()
        self._commit()

    def _apply_to_others(self):
        """Write the fields changed since loading to every other selected
        item (see show_selection)."""
        lead = self._item
        lead_st = (lead.model.stitch if isinstance(lead, ShapeItem)
                   else lead.line.settings if isinstance(lead, StitchLineItem)
                   else lead.hole)
        for it in self._multi:
            if not _alive(it):
                continue
            if isinstance(it, ShapeItem):
                sh = it.model
                if self.layer_combo in self._dirty:
                    sh.layer = self.layer_combo.currentData() or sh.layer
                if self.opacity in self._dirty:
                    sh.opacity = self.opacity.value() / 100.0
                self._apply_thickness(sh)
                if self.g_stitch in self._dirty and not sh.baked_holes:
                    if self.g_stitch.isChecked():
                        if sh.stitch is None:
                            sh.stitch = self._fresh_stitch(sh)
                        sh.stitch.enabled = True
                    elif sh.stitch is not None:
                        sh.stitch.enabled = False
                target = sh.stitch
                if target is None and self._stitch_dirty():
                    target = sh.stitch = self._fresh_stitch(sh, enabled=False)
            elif isinstance(it, StitchLineItem):
                target = it.line.settings
            else:
                target = it.hole
            if target is not None:
                self._write_dirty_stitch(target, lead_st)
                if isinstance(it, StitchLineItem):
                    it.line.settings.inset = 0.0
            it.sync_from_model()
        self.canvas.update_dimensions()
        self.canvas.documentChangedSig.emit()

    def _leather(self) -> list:
        """The selected shapes that are pieces of leather (closed outlines
        on a cut layer), the leading one first."""
        from leathercad.assembly import is_outline
        doc = self.canvas.doc
        return [it.model for it in [self._item] + list(self._multi)
                if _alive(it) and isinstance(it, ShapeItem)
                and is_outline(doc, it.model)]

    def _apply_thickness(self, sh) -> None:
        """The Leather thickness box, if it was changed, written to a
        piece of leather. 0 is Not set; the thinnest leather it takes is
        the 3D preview's own, 0.2 mm."""
        if self.thickness not in self._dirty:
            return
        from leathercad.assembly import is_outline
        v = self.thickness.value()
        if 0.0 < v < 0.2:
            v = 0.2
            self.thickness.blockSignals(True)     # show what is kept
            self.thickness.setValue(v)
            self.thickness.blockSignals(False)
        if is_outline(self.canvas.doc, sh):
            sh.thickness = v

    def _stitch_dirty(self) -> bool:
        return bool(self._dirty & set(self._stitch_setters()))

    def _stitch_setters(self):
        """widget -> (attribute, value getter) for the shared stitch fields."""
        return {
            self.pitch: ("pitch_mm", self.pitch.value),
            self.pitch_combo: ("pitch_mm", self.pitch.value),
            self.inset: ("inset", self.inset.value),
            self.fit: ("fit", self.fit.currentData),
            self.hole_dia: ("hole_diameter", self.hole_dia.value),
            self.hole_dia_combo: ("hole_diameter", self.hole_dia.value),
            self.slit_len: ("slit_length", self.slit_len.value),
            self.slit_angle: ("slit_angle", self.slit_angle.value),
            self.rows: ("rows", lambda: 2 if self.rows.currentIndex() == 1
                        else 1),
            self.row_spacing: ("row_spacing", self.row_spacing.value),
            self.backstitch: ("backstitch", self.backstitch.value),
            self.symmetry: ("symmetry", self.symmetry.currentText),
            self.corner_style: ("corner_style", self.corner_style.currentText),
        }

    def _write_dirty_stitch(self, target, lead_st) -> None:
        for w, (attr, get) in self._stitch_setters().items():
            if w in self._dirty and hasattr(target, attr):
                setattr(target, attr, get())
        if self.punch_style in self._dirty:
            # a new punch: its hole shape and the sizes it implies, as set
            # on the lead
            for attr in ("punch_style", "hole_style", "hole_diameter",
                         "slit_length", "slit_angle"):
                if hasattr(target, attr) and hasattr(lead_st, attr):
                    setattr(target, attr, getattr(lead_st, attr))

    def _apply_one(self):
        it = self._item
        if isinstance(it, DimensionItem):
            return                          # a dimension has no editable props
        if isinstance(it, TextItem):
            m = it.model
            m.text = self.text_str.text()
            m.font_family = self.text_font.currentText() or m.font_family
            m.size = self.text_size.value()
            m.tracking = self.text_tracking.value()
            m.bold = self.text_bold.isChecked()
            m.italic = self.text_italic.isChecked()
            self.canvas.rebake_text(m)       # re-bake the glyph contours
            self.canvas.refresh_item(it)
            self._update_readout()
            return
        if isinstance(it, HoleItem):
            if self.layer_combo in self._dirty:
                self._dirty.discard(self.layer_combo)
                lyr = self.layer_combo.currentData()
                if lyr and lyr != it.hole.layer:
                    # every selected hole, as one step: off a stitch layer
                    # each becomes the shape it cuts, and those get selected
                    self.canvas.move_holes_to_layer(
                        [it] + [o for o in self._multi
                                if isinstance(o, HoleItem)], lyr)
                    return
            self._write_hole_style(it.hole)
            self._sync_hole_vis()
            self.canvas.refresh_item(it)
            return
        if isinstance(it, ShapeItem) and it.model.baked_holes:
            sh = it.model
            self._record_bindings(sh)   # first: applying refills twin boxes
            self._apply_transform(sh)
            sh.opacity = self.opacity.value() / 100.0
            sh.layer = self.layer_combo.currentData() or sh.layer
            self._apply_thickness(sh)
            self._apply_shape_geometry(sh)
            if sh.stitch is None:
                sh.stitch = StitchSettings(enabled=False)
            self._write_hole_style(sh.stitch)
            self._sync_hole_vis()
            self.canvas.refresh_item(it)
            self._update_readout()
            return
        if isinstance(it, ShapeItem):
            sh = it.model
            self._record_bindings(sh)   # first: applying refills twin boxes
            self._apply_transform(sh)
            sh.opacity = self.opacity.value() / 100.0
            sh.layer = self.layer_combo.currentData() or sh.layer
            self._apply_thickness(sh)
            if self.keepout in self._dirty:
                sh.keepout = self.keepout.value()
                self.canvas._refresh_keepout_dependents()
            elif (float(getattr(sh, "keepout", 0.0) or 0.0) > 0
                  and self._dirty & {self.pos_x, self.pos_y, self.rot,
                                     self.mirror}):
                # a snap moved by typing its position: the pieces under it
                # re-stitch now, not at the next unrelated click
                self.canvas._refresh_keepout_dependents()
            self._apply_shape_geometry(sh)
            if self.g_stitch.isChecked():
                if sh.stitch is None:
                    sh.stitch = self._fresh_stitch(sh)
                self._write_stitch(sh.stitch)
                sh.stitch.enabled = True
            elif sh.stitch is not None:
                sh.stitch.enabled = False
        else:
            self._write_stitch(it.line.settings)
            it.line.settings.inset = 0.0
        self._sync_hole_vis()
        self._stitch_form.setRowVisible(self.row_spacing, self.rows.currentIndex() == 1)
        self._sync_edges_row()
        self.canvas.refresh_item(it)
        self._sync_closed_rows()          # after the refresh: runs may differ
        self._update_readout()

    def _apply_transform(self, sh):
        t = sh.transform
        it = self._item
        lc = Vec2(*it.pivot_center()) if hasattr(it, "pivot_center") \
            else Vec2(0.0, 0.0)
        centre = t.apply(lc)
        x, y = _kept(self.pos_x, t.x), _kept(self.pos_y, t.y)
        moved = (x, y) != (t.x, t.y)
        rot = _kept(self.rot, t.rotation)
        mirror = self.mirror.isChecked()
        turned = rot != t.rotation or mirror != t.mirror_x
        t.x, t.y, t.rotation, t.mirror_x = x, y, rot, mirror
        if turned and not moved:
            # turn / mirror the part in place, about its own centre (its
            # origin can be far off -- a drawn line's is the page origin)
            now = t.apply(lc)
            t.x += centre.x - now.x
            t.y += centre.y - now.y
            for spin, v in ((self.pos_x, t.x), (self.pos_y, t.y)):
                spin.blockSignals(True)       # show the moved origin, quietly
                spin.setValue(v)
                spin.blockSignals(False)

    def _apply_shape_geometry(self, sh):
        from leathercad.shapes import scale_baked_holes

        def ratio(new, old):
            return new / old if old > 1e-9 else 1.0

        # attached holes follow a typed size, like the outline does
        if isinstance(sh, Rectangle):
            from leathercad.shapes import is_slot
            slot = is_slot(sh)
            w = _kept(self.w, sh.width)
            h = _kept(self.h, sh.height)
            scale_baked_holes(sh, ratio(w, sh.width), ratio(h, sh.height))
            r = _kept(self.corner, sh.corner_radius)
            if slot and r == sh.corner_radius and (w, h) != (sh.width,
                                                          sh.height):
                # a slot keeps its round ends (unless a radius is typed)
                r = min(w, h) / 2.0
                self.corner.blockSignals(True)
                self.corner.setValue(r)
                self.corner.blockSignals(False)
            sh.width, sh.height = w, h
            sh.corner_radius = r
        elif isinstance(sh, Circle):
            r = _kept(self.circ_r, sh.rx)
            d = _kept(self.circ_d, 2.0 * sh.rx)
            if r == sh.rx and d != 2.0 * sh.rx:
                r = d / 2.0                    # the diameter box was edited
            scale_baked_holes(sh, ratio(r, sh.rx), ratio(r, sh.rx))
            sh.rx = sh.ry = r                  # one radius, always round
            for spin, v in ((self.circ_r, r), (self.circ_d, 2.0 * r)):
                spin.blockSignals(True)        # keep the twin box in step
                spin.setValue(v)
                spin.blockSignals(False)
        elif isinstance(sh, Ellipse):
            rx = _kept(self.rx, sh.rx)
            ry = _kept(self.ry, sh.ry)
            scale_baked_holes(sh, ratio(rx, sh.rx), ratio(ry, sh.ry))
            sh.rx, sh.ry = rx, ry
        elif isinstance(sh, Polygon):
            sh.corner_radius = _kept(self.poly_radius, sh.corner_radius)
        elif _is_line(sh):
            from leathercad.shapes import set_straight_line
            cur_len, cur_ang = _line_len_ang(sh)
            # the first point stays; untouched fields leave the end exact
            set_straight_line(sh, _kept(self.line_len, cur_len),
                              _kept(self.line_angle, cur_ang))

    def _record_bindings(self, sh) -> None:
        """Remember which fields the user set FROM a parameter expression, so
        editing the parameter later re-drives them (see Document.bindings).
        A field re-typed as a plain number drops its binding."""
        doc = self.canvas.doc
        pairs = [(self.pos_x, "x"), (self.pos_y, "y"), (self.rot, "rot"),
                 (self.w, "w"), (self.h, "h"), (self.corner, "corner"),
                 (self.rx, "rx"), (self.ry, "ry"), (self.circ_r, "rx"),
                 (self.circ_d, "d"), (self.poly_radius, "corner"),
                 (self.line_len, "len"), (self.line_angle, "ang"),
                 (self.pitch, "pitch"), (self.inset, "inset")]
        if isinstance(sh, Circle):
            # a circle's radius and diameter are one size: whichever box was
            # typed in last decides it, and the other one lets go
            for spin, other in ((self.circ_r, "d"), (self.circ_d, "rx")):
                if getattr(spin, "last_expr", None) is not None:
                    doc.bindings.pop(f"{sh.shape_id}:{other}", None)
        for spin, field in pairs:
            expr = getattr(spin, "last_expr", None)
            if expr is None:
                continue                       # untouched since load
            key = f"{sh.shape_id}:{field}"
            if expr:
                doc.bindings[key] = expr
            else:
                doc.bindings.pop(key, None)    # plain number typed: unlink

    def _write_hole_style(self, obj):
        obj.hole_style = self._cur_hole_style
        obj.hole_diameter = _kept(self.hole_dia, obj.hole_diameter)
        obj.slit_length = _kept(self.slit_len, obj.slit_length)
        obj.slit_angle = _kept(self.slit_angle, obj.slit_angle)

    def _write_stitch(self, st: StitchSettings):
        # _kept: untouched fields keep their exact value -- changing Corners
        # or Symmetry used to round a 25.4/7 pitch to 3.63
        st.pitch_mm = _kept(self.pitch, st.pitch_mm)
        st.inset = _kept(self.inset, st.inset)
        st.fit = self.fit.currentData() or "auto"
        st.punch_style = self.punch_style.currentData() or "round"
        st.hole_style = self._cur_hole_style
        st.hole_diameter = _kept(self.hole_dia, st.hole_diameter)
        st.slit_length = _kept(self.slit_len, st.slit_length)
        st.slit_angle = _kept(self.slit_angle, st.slit_angle)
        st.rows = 2 if self.rows.currentIndex() == 1 else 1
        st.row_spacing = _kept(self.row_spacing, st.row_spacing)
        st.backstitch = self.backstitch.value()
        st.symmetry = self.symmetry.currentText()
        st.corner_style = self.corner_style.currentText()

    def focus_primary_dimension(self):
        """Focus the main size field so the user can type an exact value."""
        target = None
        if self.g_rect.isVisible():
            target = self.w
        elif self.g_circle.isVisible():
            target = self.circ_r
        elif self.g_ellipse.isVisible():
            target = self.rx
        elif self.g_poly.isVisible():
            target = self.poly_radius
        if target is not None:
            target.setFocus()
            target.selectAll()

    def _update_readout(self):
        it = self._item
        if not _alive(it):
            self.readout.setText("")
            return
        if isinstance(it, HoleItem):
            self.readout.setText("<b>1 hole</b> (ungrouped)<br>"
                                 "move or Delete freely; right-click to group")
            return
        if isinstance(it, DimensionItem):
            from . import units as U
            self.readout.setText(
                f"<b>Dimension</b><br>{it.dim.label(U.current())}")
            return
        if isinstance(it, TextItem):
            self.readout.setText(f"<b>Text</b><br>“{it.model.text}”")
            return
        if isinstance(it, ShapeItem) and it.model.baked_holes:
            self.readout.setText(
                f"<b>{len(it.model.baked_holes)} holes</b> grouped to this shape"
                "<br>Ungroup (right-click) to edit them individually")
            return
        area_line = ""
        if isinstance(it, ShapeItem):
            pts, _c, closed = it.model.world_polyline()
            if closed and len(pts) >= 4:
                from leathercad.offset import signed_area
                ring = pts[:-1] if (pts[0] - pts[-1]).length() < 1e-9 else pts
                from . import units
                area_line = f"<br>area {units.fmt_area(abs(signed_area(ring)))}"
        res = it._holes if isinstance(it, ShapeItem) else it.line.result()
        if res and res.count:
            # chord_spacings walks the seam as the needle does: per row, per
            # run, and round the closing gap of a loop (the one an exact-pitch
            # march leaves short -- it used to be left out, so Fit = exact
            # pitch read "3.85–3.85" over a 1 mm gap)
            gaps = res.chord_spacings()
            pitches = res.pitches or [0]
            txt = f"<b>{res.count} holes</b>"
            if gaps:                             # a lone hole has no spacing
                from . import units as U
                rows = f" ({res.rows} rows)" if getattr(res, "rows", 1) == 2 else ""
                txt += (f"<br>chord spacing {U.fmt_num(min(gaps))}–"
                        f"{U.fmt(max(gaps))}{rows}<br>effective pitch "
                        f"{U.fmt_num(min(pitches), 3)}–"
                        f"{U.fmt(max(pitches), 3)}")
                st = (it.model.stitch if isinstance(it, ShapeItem)
                      else it.line.settings)
                pitch = float(getattr(st, "pitch_mm", 0.0) or 0.0)
                worst = res.worst_deviation(pitch) if pitch > 0 else 0.0
                if getattr(st, "fit", "auto") == "none" and res.closed:
                    # exact pitch: the one odd gap is the one the user asked
                    # for -- name it instead of calling the iron a misfit
                    txt += (f"<br>exact pitch: the floating closing gap is "
                            f"{U.fmt(min(gaps))}")
                elif worst > 0.12:
                    # the fitter takes the nearest whole-hole count; when
                    # none is within the iron's tolerance, say so -- a user
                    # would otherwise read a grey number and cut
                    txt += (f"<br><span style='color:#c0392b'>⚠ no hole "
                            f"count fits this iron here: a gap is "
                            f"{worst * 100:.0f} % off pitch</span>")
                if getattr(res, "note", ""):
                    txt += (f"<br><span style='color:#c0392b'>⚠ {res.note}"
                            "</span>")
            self.readout.setText(txt + area_line)
        else:
            self.readout.setText("No holes" + area_line)


# ---------------------------------------------------------------------------
# Layers panel
# ---------------------------------------------------------------------------
class LayersPanel(QWidget):
    currentLayerChanged = Signal(str)
    committed = Signal()

    def __init__(self, canvas):
        super().__init__()
        self.canvas = canvas
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.addWidget(QLabel("Layers (colour → laser job)"))
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._row_changed)
        self.list.itemChanged.connect(self._item_checked)
        root.addWidget(self.list)

        row = QHBoxLayout()
        self.btn_add = QPushButton("Add")
        self.btn_color = QPushButton("Colour…")
        self.btn_vis = QPushButton("Show/Hide")
        self.btn_lock = QPushButton("Lock")
        self.btn_lock.setToolTip(
            "A locked layer shows, snaps and bounds trims, but nothing on it "
            "can be selected, moved or edited")
        row.addWidget(self.btn_add)
        row.addWidget(self.btn_color)
        row.addWidget(self.btn_vis)
        row.addWidget(self.btn_lock)
        root.addLayout(row)

        self.role = NoWheelComboBox()
        self.role.addItems(list(ROLES))
        self.role.currentIndexChanged.connect(self._role_changed)
        rl = QHBoxLayout()
        rl.addWidget(QLabel("Role"))
        rl.addWidget(self.role)
        root.addLayout(rl)

        self.btn_add.clicked.connect(self._add_layer)
        self.btn_color.clicked.connect(self._pick_color)
        self.btn_vis.clicked.connect(self._toggle_vis)
        self.btn_lock.clicked.connect(self._toggle_lock)
        self.reload()

    def _swatch(self, color: str) -> QIcon:
        pm = QPixmap(16, 16)
        pm.fill(QColor(color))
        return QIcon(pm)

    def reload(self):
        self.list.blockSignals(True)
        cur = self.list.currentRow()
        self.list.clear()
        for lyr in self.canvas.doc.layers:
            item = QListWidgetItem(self._swatch(lyr.color),
                                   f"{lyr.name}  [{lyr.role}]"
                                   + ("  🔒" if lyr.locked else ""))
            item.setData(Qt.UserRole, lyr.name)
            # A real checkbox toggles visibility (click to show/hide the layer).
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if lyr.visible else Qt.Unchecked)
            item.setToolTip("Tick to show this layer, untick to hide it")
            self.list.addItem(item)
        self.list.blockSignals(False)
        if self.list.count():
            self.list.setCurrentRow(cur if 0 <= cur < self.list.count() else 0)

    def current_layer(self) -> Optional[Layer]:
        it = self.list.currentItem()
        if it is None:
            return None
        return self.canvas.doc.layer(it.data(Qt.UserRole))

    def _toggle_lock(self):
        lyr = self.current_layer()
        if not lyr:
            return
        lyr.locked = not lyr.locked
        self.canvas.apply_layer_visibility()
        self.reload()
        self.committed.emit()

    def _row_changed(self):
        lyr = self.current_layer()
        if lyr:
            self.btn_lock.setText("Unlock" if lyr.locked else "Lock")
            self.role.blockSignals(True)
            self.role.setCurrentText(lyr.role)
            self.role.blockSignals(False)
            self.currentLayerChanged.emit(lyr.name)

    def _add_layer(self):
        from leathercad.layers import Layer, CUT
        n = len(self.canvas.doc.layers) + 1
        self.canvas.doc.add_layer(Layer(f"Layer {n}", "#cc00cc", CUT))
        self.reload()
        self.committed.emit()

    def _pick_color(self):
        lyr = self.current_layer()
        if not lyr:
            return
        c = QColorDialog.getColor(QColor(lyr.color), self, "Layer colour")
        if c.isValid():
            self.canvas.recolor_layer(lyr.name, c.name())
            self.reload()
            self.committed.emit()

    def _toggle_vis(self):
        lyr = self.current_layer()
        if not lyr:
            return
        lyr.visible = not lyr.visible
        # visibility is read at paint time: show/hide, don't re-stitch
        self.canvas.apply_layer_visibility()
        self.canvas.scene_obj.update()
        self.reload()
        self.committed.emit()

    def _item_checked(self, item):
        """A layer's visibility checkbox was ticked/unticked in the list."""
        lyr = self.canvas.doc.layer(item.data(Qt.UserRole))
        if not lyr:
            return
        vis = item.checkState() == Qt.Checked
        if vis == lyr.visible:
            return
        lyr.visible = vis
        self.canvas.apply_layer_visibility()
        self.canvas.scene_obj.update()
        self.committed.emit()

    def _role_changed(self):
        lyr = self.current_layer()
        if lyr:
            lyr.role = self.role.currentText()
            self.reload()
            self.committed.emit()
