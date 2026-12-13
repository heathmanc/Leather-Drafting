"""The application main window: canvas + docks + toolbar + menus + export."""

from __future__ import annotations

import datetime
import json
import math
import os
import re
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QSize, QSettings, QTimer
from PySide6.QtGui import (QAction, QActionGroup, QColor, QIcon, QKeySequence,
                           QPixmap)
from PySide6.QtWidgets import (
    QMainWindow, QDockWidget, QFileDialog, QToolBar, QLabel, QMessageBox,
    QWidget, QScrollArea, QComboBox, QInputDialog, QDoubleSpinBox,
    QToolButton, QMenu, QColorDialog, QAbstractSpinBox,
)

from leathercad.document import Document
from leathercad import assembly, export
from . import canvas as canvas_mod
from . import units as _units
from .canvas import Canvas
from .panels import PropertiesPanel, LayersPanel
from .mathspin import MathSpinBox, NoWheelComboBox, NoWheelSpinBox
from .history import History
from .icons import toggle_icon, tool_icon
from .originpicker import KEYS as _ORIGIN_KEYS
from .originpicker import NAMES as _ORIGIN_NAMES
from .originpicker import OriginPicker, origin_from_key
from . import updates


# What "Use for new shapes" carries over to every new shape: the punch, its
# spacing and how it fits -- not one piece's own symmetry, start point or
# backstitch marks.
_NEW_STITCH_FIELDS = ("pitch_mm", "inset", "punch_style", "hole_style",
                      "hole_diameter", "slit_length", "slit_angle", "fit",
                      "corner_style", "rows", "row_spacing")


def _inset_words(inset: float) -> str:
    """"3.5 mm inset", or "4 mm outset" for a negative one."""
    inset = float(inset or 0.0)
    if inset < 0:
        return f"{_units.fmt(-inset)} outset"
    return f"{_units.fmt(inset)} inset"


def app_icon() -> QIcon:
    """The window/taskbar icon, loaded from the bundled resources (works in
    both a source checkout and a PyInstaller build)."""
    png = Path(__file__).resolve().parent / "resources" / "appicon.png"
    return QIcon(str(png)) if png.exists() else QIcon()


TOOLS = [
    ("Select / Move", canvas_mod.SELECT, "S"),
    ("Rectangle", canvas_mod.RECT, "R"),
    ("Rounded rect", canvas_mod.ROUNDED, "O"),
    ("Ellipse", canvas_mod.ELLIPSE, "E"),
    ("Circle", canvas_mod.CIRCLE, "C"),
    ("Polygon", canvas_mod.POLYGON, "P"),
    ("Pen (bezier curve)", canvas_mod.PEN, "B"),
    ("Circle (2-point)", canvas_mod.CIRCLE2, "2"),
    ("Circle (3-point)", canvas_mod.CIRCLE3, "3"),
    ("Arc (3-point)", canvas_mod.ARC3, "4"),
    ("Arc (centre)", canvas_mod.ARCCENTER, "5"),
    ("Line", canvas_mod.LINE, "L"),
    ("Construction line", canvas_mod.CONSTRUCTION, "G"),
    ("Hole", canvas_mod.HOLE, "H"),
    ("Slot", canvas_mod.SLOT, "T"),
    ("Score line", canvas_mod.SCORE, "K"),
    ("Stitch line (seam)", canvas_mod.STITCHLINE, "M"),
    ("Trim to intersections", canvas_mod.TRIM, "X"),
    ("Fillet / chamfer corner", canvas_mod.FILLET, "6"),
    ("Extend to intersection", canvas_mod.EXTEND, "7"),
    ("Offset outline", canvas_mod.OFFSET, "8"),
    ("Text", canvas_mod.TEXT, "A"),
    ("Measure", canvas_mod.MEASURE, "Q"),
    ("Dimension", canvas_mod.DIMENSION, "D"),
]

_ICON_FOR = {
    canvas_mod.SELECT: "select", canvas_mod.RECT: "rect",
    canvas_mod.ROUNDED: "rounded", canvas_mod.ELLIPSE: "ellipse",
    canvas_mod.CIRCLE: "circle", canvas_mod.POLYGON: "polygon",
    canvas_mod.HOLE: "hole", canvas_mod.SLOT: "slot",
    canvas_mod.SCORE: "score", canvas_mod.STITCHLINE: "stitchline",
    canvas_mod.TRIM: "trim", canvas_mod.LINE: "line",
    canvas_mod.CONSTRUCTION: "construction",
    canvas_mod.MEASURE: "measure", canvas_mod.DIMENSION: "dimension",
    canvas_mod.TEXT: "text", canvas_mod.PEN: "pen",
    canvas_mod.CIRCLE2: "circle2", canvas_mod.CIRCLE3: "circle3",
    canvas_mod.ARC3: "arc", canvas_mod.ARCCENTER: "arc",
    canvas_mod.FILLET: "fillet", canvas_mod.EXTEND: "extend",
    canvas_mod.OFFSET: "offset",
}

_TOOL_BY_MODE = {mode: (label, key) for label, mode, key in TOOLS}

# Palette layout: a bare mode is a single button; a ("label", "icon", [modes])
# tuple is a fan-out flyout button (click the arrow to pick a variant; the button
# then remembers your choice). Keeps the vertical tool palette uncluttered.
TOOL_LAYOUT = [
    canvas_mod.SELECT,
    ("Rectangles", "rect", [canvas_mod.RECT, canvas_mod.ROUNDED]),
    ("Circles & ellipse", "circle",
     [canvas_mod.CIRCLE, canvas_mod.ELLIPSE, canvas_mod.CIRCLE2, canvas_mod.CIRCLE3]),
    ("Arcs", "arc", [canvas_mod.ARC3, canvas_mod.ARCCENTER]),
    canvas_mod.POLYGON,
    canvas_mod.PEN,
    canvas_mod.LINE,
    canvas_mod.CONSTRUCTION,
    canvas_mod.HOLE,
    canvas_mod.SLOT,
    canvas_mod.SCORE,
    canvas_mod.STITCHLINE,
    canvas_mod.TRIM,
    canvas_mod.FILLET,
    canvas_mod.EXTEND,
    canvas_mod.OFFSET,
    canvas_mod.TEXT,
    canvas_mod.MEASURE,
    canvas_mod.DIMENSION,
]


def _angle_counts(angles) -> list:
    """``[(angle as said, how many)]``, the smallest angle first."""
    counts = {}
    for a in sorted(angles):
        said = f"{a:g}°"
        counts[said] = counts.get(said, 0) + 1
    return list(counts.items())


def _folds_of(angles) -> str:
    """'1 fold of 90°', '2 folds of 180°', '3 folds (2 of 90°, 1 of
    180°)': what the status bar says the allowance was added for."""
    n = len(angles)
    counts = _angle_counts(angles)
    folds = f"{n} fold{'' if n == 1 else 's'}"
    if len(counts) == 1:
        return f"{folds} of {counts[0][0]}"
    return folds + " (" + ", ".join(f"{k} of {a}" for a, k in counts) + ")"


def _fold_angles_hint(angles) -> str:
    """What the Fold allowance dialog says of the fold lines it found:
    the angle of each, and where an angle is set. A fold line starts as
    a 90° fold, and a fold that lies flat needs twice that allowance; one
    set to 0° is left flat and needs none."""
    n = len(angles)
    counts = _angle_counts(angles)
    if n == 1:
        found = f"The fold line found is a {counts[0][0]} fold."
    elif len(counts) == 1:
        found = f"The {n} fold lines found are {counts[0][0]} folds."
    else:
        each = [f"{k} fold{'s' if k == 1 else ''} {a}" for a, k in counts]
        found = (f"Of the {n} fold lines found, " + ", ".join(each[:-1])
                 + " and " + each[-1] + ".")
    if any(a <= 0.0 for a in angles):
        found += " A fold of 0° is left flat: nothing is added for it."
    where = "View → 3D assembly preview…"
    if all(a >= 180.0 or a <= 0.0 for a in angles):
        return found + f" (A fold's Angle is set in {where})"
    return (found + " A fold line starts as a 90° fold: for one that lies "
            "flat, such as a wallet's spine or a hem, set its Angle to 180° "
            f"in {where} before adding the allowance.")


class MainWindow(QMainWindow):
    def __init__(self, document: Optional[Document] = None):
        super().__init__()
        self.doc = document or Document()
        self.path: Optional[str] = None
        # the library's entry this drawing is, when it was put there or
        # opened from there: saving it keeps it there (see the library
        # methods below), and the title bar says so, by the entry's name
        self._library_id: Optional[str] = None
        self._library_title = ""
        self.setWindowTitle("Stitch Hero")
        self.setWindowIcon(app_icon())
        self.resize(1200, 800)

        self.canvas = Canvas(self.doc)
        self._load_new_stitch()          # the pitch / inset new shapes get
        # the strip that says a newer version is out (hidden till one is)
        self.update_bar = updates.UpdateBar()
        self.update_bar.whatsNew.connect(self._update_whats_new)
        self.update_bar.download.connect(
            lambda: updates.open_url(updates.DOWNLOAD_URL))
        self.update_bar.notNow.connect(self._update_not_now)
        self._update_checks = []         # looks at the website under way
        self._whats_new_dialog = None
        self.setCentralWidget(
            self._with_update_bar(self._wrap_with_rulers(self.canvas)))
        # every MathSpinBox in the app can use this document's parameters
        from . import mathspin
        mathspin.set_params_provider(lambda: self.doc.param_values())

        self.properties = PropertiesPanel(self.canvas)
        self.layers = LayersPanel(self.canvas)
        self.properties.set_layers(self.doc.layers)

        self._make_docks()
        self._make_tool_palette()
        self._make_action_toolbar()
        self._make_menus()
        self._make_statusbar()

        self.canvas.selectionChangedSig.connect(self._selection_changed)
        self.canvas.documentChangedSig.connect(self._document_changed)
        # synchronous on every move (documentChangedSig is rate-limited during
        # drags): the geometry fields must never lag a canvas edit, or a later
        # _apply would write a stale position back
        self.canvas.geometryMovedSig.connect(
            lambda: self.properties.sync_geometry_fields())
        self.canvas.toolFinished.connect(self._tool_finished)
        self.canvas.requestSelectTool.connect(
            lambda: self._select_mode(canvas_mod.SELECT))
        self.canvas.cursorMoved.connect(self._cursor_moved)
        self.canvas.statusMessage.connect(self.sb_dims.setText)
        self.canvas.commitRequested.connect(self.commit)
        self.properties.committed.connect(self.commit)
        self.properties.useForNewShapes.connect(self._save_new_stitch)
        self.layers.committed.connect(self.commit)
        self.layers.currentLayerChanged.connect(self._layer_changed)

        # Build canvas items for any shapes already in the document.
        self.canvas.rebuild()
        self.history = History()
        self.history.reset(self.doc.to_dict())
        self._update_undo_actions()
        self._restore_ui_state()

        # crash safety: track unsaved edits and autosave them periodically.
        self._unsaved_changes = False      # since the last save/open/new
        self._dirty_for_autosave = False   # since the last autosave write
        self.autosave_dir: Optional[str] = None   # None -> app-data dir
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setInterval(120_000)          # every 2 minutes
        self._autosave_timer.timeout.connect(self._autosave_tick)
        self._autosave_timer.start()

        self._update_title()

    def _wrap_with_rulers(self, canvas) -> QWidget:
        """The canvas framed by mm rulers (top + left) and a corner box."""
        from PySide6.QtWidgets import QGridLayout
        from .rulers import Ruler, THICKNESS
        frame = QWidget()
        grid = QGridLayout(frame)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)
        from . import units as U
        corner = QLabel("in" if U.is_inches() else "mm")   # the rulers' unit
        corner.setFixedSize(THICKNESS, THICKNESS)
        corner.setAlignment(Qt.AlignCenter)
        corner.setStyleSheet("background:#f6f6f4;color:#6e6e70;font-size:9px;")
        self.ruler_h = Ruler(canvas, horizontal=True)
        self.ruler_v = Ruler(canvas, horizontal=False)
        grid.addWidget(corner, 0, 0)
        grid.addWidget(self.ruler_h, 0, 1)
        grid.addWidget(self.ruler_v, 1, 0)
        grid.addWidget(canvas, 1, 1)
        self._ruler_corner = corner
        return frame

    def _with_update_bar(self, frame) -> QWidget:
        """The drawing area with the new-version strip above it."""
        from PySide6.QtWidgets import QVBoxLayout
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(self.update_bar)
        col.addWidget(frame, 1)
        return box

    def _sync_ruler_corner(self) -> None:
        """The box where the rulers meet names the unit they're in."""
        from . import units as U
        corner = getattr(self, "_ruler_corner", None)
        if corner is not None:
            corner.setText("in" if U.is_inches() else "mm")

    def _set_rulers_visible(self, on: bool) -> None:
        for w in (self.ruler_h, self.ruler_v, self._ruler_corner):
            w.setVisible(on)
        self._settings().setValue("rulersVisible", on)

    def _apply_theme(self, dark: bool) -> None:
        """Switch the whole app between light and dark: widget chrome (Fusion
        palette), canvas paper/grid/axis, rulers, and re-tinted tool icons."""
        from .theme import apply_app_theme, RULER
        apply_app_theme(dark)
        # Make the dock resize dividers easy to see and grab -- the default
        # separator is a nearly-invisible hairline.
        sep = "rgba(120, 124, 132, 0.75)" if dark else "rgba(150, 152, 158, 0.6)"
        self.setStyleSheet(
            "QMainWindow::separator { background: %s; width: 6px; height: 6px; }"
            "QMainWindow::separator:hover { background: rgba(42,130,218,0.85); }"
            % sep)
        self.canvas.set_dark_theme(dark)
        self.update_bar.restyle()
        self._ruler_corner.setStyleSheet(RULER[dark]["corner_css"])
        self.ruler_h.update()
        self.ruler_v.update()
        for mode, act in self._action_for_mode.items():
            act.setIcon(tool_icon(_ICON_FOR.get(mode, "rect"), dark=dark))
        self.act_pin.setIcon(tool_icon("pin", dark=dark))
        self.act_ungroup.setIcon(tool_icon("ungroup", dark=dark))
        self.act_aspect_lock.setIcon(
            toggle_icon("ratio_locked", "ratio_free", dark=dark))
        self._settings().setValue("darkTheme", dark)

    # -- persist toolbar/window layout across sessions ------------------
    def _settings(self) -> QSettings:
        return QSettings("Stitch Hero", "Stitch Hero")

    def _restore_ui_state(self):
        s = self._settings()
        geo = s.value("geometry")
        state = s.value("windowState")
        if geo is not None:
            self.restoreGeometry(geo)
        if state is not None:
            self.restoreState(state)
        self.act_pin.setChecked(s.value("toolbarPinned", False, type=bool))
        drag = s.value("dragToDraw", False, type=bool)
        self.canvas.drag_to_draw = drag
        self.act_drag_draw.setChecked(drag)

    def _confirm_discard(self, verb: str = "closing") -> bool:
        """Offer to save unsaved work before it would be lost. True = proceed.
        Only prompts when the window is actually shown to a user -- offscreen /
        test windows proceed silently."""
        if not (self._unsaved_changes and self.isVisible()):
            return True
        entry = self._library_title if self._library_id else ""
        ans = QMessageBox.question(
            self, "Unsaved changes",
            f"Save your changes to “{entry}” in the library before {verb}?"
            if entry else f"Save your changes before {verb}?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if ans == QMessageBox.StandardButton.Cancel:
            return False
        if ans == QMessageBox.StandardButton.Save:
            self.save_document()
            return not self._unsaved_changes   # user may cancel the Save dialog
        return True

    def closeEvent(self, event):
        if not self._confirm_discard("closing"):
            event.ignore()
            return
        self._close_library()                  # keeps what was being typed
        s = self._settings()
        s.setValue("geometry", self.saveGeometry())
        s.setValue("windowState", self.saveState())
        s.setValue("toolbarPinned", self.act_pin.isChecked())
        s.setValue("dragToDraw", self.act_drag_draw.isChecked())
        self.remove_autosave()                 # clean exit -> nothing to recover
        super().closeEvent(event)

    # -- autosave & crash recovery ---------------------------------------
    def _autosave_path(self) -> Path:
        if self.autosave_dir:
            d = Path(self.autosave_dir)
            d.mkdir(parents=True, exist_ok=True)
        else:
            from .robustness import app_data_dir
            d = app_data_dir()
        return d / "autosave.json"

    def write_autosave(self) -> Path:
        """Snapshot the document (with its source path) for crash recovery."""
        p = self._autosave_path()
        wrapper = {
            "autosave": 1,
            "source_path": self.path,
            "library_id": self._library_id,
            "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "doc": self.doc.to_dict(),
        }
        p.write_text(json.dumps(wrapper), encoding="utf-8")
        return p

    def remove_autosave(self) -> None:
        try:
            self._autosave_path().unlink(missing_ok=True)
        except OSError:
            pass

    def _autosave_tick(self) -> None:
        if not self._dirty_for_autosave:
            return
        try:
            self.write_autosave()
            self._dirty_for_autosave = False
            self.statusBar().showMessage("Autosaved", 1500)
        except Exception:      # autosave must never take the app down
            pass

    def maybe_recover_autosave(self, ask=None) -> bool:
        """If a crash left an autosave behind, offer to restore it.

        ``ask(source_path, saved_at) -> bool`` decides (a dialog by default).
        The autosave file is consumed either way. Returns True if restored.
        """
        p = self._autosave_path()
        if not p.exists():
            return False
        try:
            wrapper = json.loads(p.read_text(encoding="utf-8"))
            doc = Document.from_dict(wrapper["doc"])
        except Exception:
            self.remove_autosave()             # corrupt -> discard quietly
            return False
        source = wrapper.get("source_path")
        saved_at = wrapper.get("saved_at", "")
        entry = None
        if isinstance(wrapper.get("library_id"), str) \
                and wrapper["library_id"]:
            try:
                entry = self.library().find(wrapper["library_id"])
            except OSError:
                entry = None
        if ask is None:                        # pragma: no cover - GUI dialog
            name = os.path.basename(source) if source else (
                f"“{entry.title}” from the library" if entry is not None
                else "an unsaved pattern")
            ans = QMessageBox.question(
                self, "Recover unsaved work?",
                f"Stitch Hero didn't close cleanly last time.\n\n"
                f"Restore the auto-saved copy of {name}"
                f"{f' from {saved_at}' if saved_at else ''}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes)
            accept = ans == QMessageBox.StandardButton.Yes
        else:
            accept = bool(ask(source, saved_at))
        self.remove_autosave()
        if not accept:
            return False
        self._adopt_document(doc, source, fit=True)
        if entry is not None:                  # ... and it is the entry's
            self._link_library(entry)
        self._unsaved_changes = True           # recovered != saved on disk
        self._update_title()
        return True

    def _adopt_document(self, doc: Document, path: Optional[str],
                        fit: bool = False) -> None:
        """Swap in a new/loaded document and refresh every view of it."""
        self.doc = doc
        self.path = path
        self._library_id = None
        self._library_title = ""
        self.canvas.doc = doc
        # a traced or graded file with hundreds of distinct pieces takes a
        # few seconds of stitch fitting: show the wait cursor meanwhile
        self._busy(self.canvas.rebuild)
        self.layers.canvas = self.canvas
        self.layers.reload()
        self.properties.set_layers(doc.layers)
        self._refresh_size_fields()
        if fit:
            self.canvas.fit_to_content()
        self.history.reset(doc.to_dict())
        self._update_undo_actions()
        self._sync_kerf_spin()
        self._unsaved_changes = False
        self._dirty_for_autosave = False
        self._update_title()

    def _sync_kerf_spin(self):
        if hasattr(self, "kerf_spin"):
            self.kerf_spin.blockSignals(True)
            self.kerf_spin.setValue(getattr(self.doc, "kerf", 0.0))
            self.kerf_spin.blockSignals(False)

    # -- UI construction ------------------------------------------------
    def _make_docks(self):
        d1 = QDockWidget("Properties", self)
        d1.setObjectName("PropertiesDock")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.properties)
        d1.setWidget(scroll)
        self.addDockWidget(Qt.RightDockWidgetArea, d1)

        d2 = QDockWidget("Layers", self)
        d2.setObjectName("LayersDock")
        d2.setWidget(self.layers)
        self.addDockWidget(Qt.RightDockWidgetArea, d2)

        from .partspanel import PartsPanel
        self.parts = PartsPanel(self.canvas)
        d3 = QDockWidget("Parts", self)
        d3.setObjectName("PartsDock")
        d3.setWidget(self.parts)
        self.addDockWidget(Qt.RightDockWidgetArea, d3)

        # keep references so the View menu can toggle them back after closing
        self.properties_dock = d1
        self.layers_dock = d2
        self.parts_dock = d3

    def _make_tool_palette(self):
        """Traditional vertical tool palette, docked left, drag/float/pinnable."""
        tb = QToolBar("Tools")
        tb.setObjectName("ToolPalette")
        tb.setMovable(True)
        tb.setFloatable(True)
        tb.setAllowedAreas(Qt.LeftToolBarArea | Qt.RightToolBarArea
                           | Qt.TopToolBarArea | Qt.BottomToolBarArea)
        tb.setToolButtonStyle(Qt.ToolButtonIconOnly)
        tb.setIconSize(QSize(22, 22))
        self.addToolBar(Qt.LeftToolBarArea, tb)
        self._tool_palette = tb

        # Pin toggle: locks the palette in place (removes the drag handle).
        self.act_pin = QAction(tool_icon("pin"), "Pin toolbar", self)
        self.act_pin.setCheckable(True)
        self.act_pin.setToolTip("Pin the toolbar in place (lock/unlock dragging)")
        self.act_pin.toggled.connect(
            lambda on: self._tool_palette.setMovable(not on))
        tb.addAction(self.act_pin)
        tb.addSeparator()

        self._tool_group = QActionGroup(self)      # exclusive: one tool at a time
        self._action_for_mode = {}
        self._group_button_for_action = {}         # action -> its flyout button

        def make_action(mode):
            label, key = _TOOL_BY_MODE[mode]
            act = QAction(tool_icon(_ICON_FOR.get(mode, "rect")), label, self)
            act.setCheckable(True)
            if key:
                act.setShortcut(QKeySequence(key))
            act.setToolTip(f"{label}  ({key})")
            act.triggered.connect(
                lambda checked, m=mode, a=act: self._tool_triggered(m, a))
            self._tool_group.addAction(act)
            self.addAction(act)                    # keep the shortcut window-wide
            self._action_for_mode[mode] = act
            return act

        for entry in TOOL_LAYOUT:
            if isinstance(entry, str):
                tb.addAction(make_action(entry))
                continue
            glabel, gicon, modes = entry
            btn = QToolButton()
            btn.setPopupMode(QToolButton.MenuButtonPopup)
            btn.setToolButtonStyle(Qt.ToolButtonIconOnly)
            btn.setToolTip(f"{glabel} (click ▸ for variants)")
            menu = QMenu(btn)
            acts = [make_action(m) for m in modes]
            for a in acts:
                menu.addAction(a)
                self._group_button_for_action[a] = btn
            btn.setMenu(menu)
            btn.setDefaultAction(acts[0])          # the front / remembered variant
            tb.addWidget(btn)

        self._action_for_mode[canvas_mod.SELECT].setChecked(True)

    def _make_action_toolbar(self):
        """Top toolbar for edit actions and snapping controls."""
        tb = QToolBar("Actions")
        tb.setObjectName("ActionToolbar")
        tb.setMovable(True)
        self.addToolBar(Qt.TopToolBarArea, tb)

        self.act_undo_tb = QAction(self.style().standardIcon(
            self.style().StandardPixmap.SP_ArrowBack), "Undo", self)
        self.act_undo_tb.triggered.connect(self.undo)
        self.act_redo_tb = QAction(self.style().standardIcon(
            self.style().StandardPixmap.SP_ArrowForward), "Redo", self)
        self.act_redo_tb.triggered.connect(self.redo)
        tb.addAction(self.act_undo_tb)
        tb.addAction(self.act_redo_tb)
        tb.addSeparator()

        dup = QAction("Duplicate", self)
        dup.triggered.connect(self.canvas.duplicate_selected)
        tb.addAction(dup)
        dele = QAction("Delete", self)
        dele.triggered.connect(self.canvas.delete_selected)
        tb.addAction(dele)
        self.act_group = QAction("Group", self)
        self.act_group.setToolTip("Group selected items so they move together")
        self.act_group.triggered.connect(self.canvas.make_group)
        tb.addAction(self.act_group)
        self.act_ungroup = QAction(tool_icon("ungroup"), "Ungroup", self)
        self.act_ungroup.setToolTip("Break the selected move-group apart")
        self.act_ungroup.triggered.connect(self.canvas.ungroup_group)
        tb.addAction(self.act_ungroup)
        fit = QAction("Fit", self)
        fit.triggered.connect(self.canvas.fit_to_content)
        tb.addAction(fit)

        # the selection's size: type a width or height and it's resized to
        # it, about the point picked before W (the centre to start with).
        # The lock between them keeps the proportions -- here and when a
        # grip is dragged (it's in the View menu too).
        tb.addSeparator()
        self.size_origin = OriginPicker()
        self.size_origin.setOrigin(origin_from_key(
            self._settings().value("resizeOrigin", "c", type=str)))
        self.size_origin.originChanged.connect(self._size_origin_changed)
        tb.addWidget(self.size_origin)
        tb.addWidget(QLabel(" W "))
        self.size_w = self._size_spin(
            "Width: the selection's size along X.\n"
            "Type a width and press Enter to resize the selection to it.\n"
            "The point chosen in the box before W stays put (the centre,\n"
            "to start with); with the lock on, the height keeps in\n"
            "proportion. Holes, seams and lettering go with it; the\n"
            "stitch pitch and inset stay, and a typed size wins over\n"
            "Perfect fit. Ctrl+Z undoes it.")
        self.size_w.valueChanged.connect(lambda v: self._size_typed(width=v))
        tb.addWidget(self.size_w)
        self.act_aspect_lock = QAction(
            toggle_icon("ratio_locked", "ratio_free"),
            "Lock aspect ratio on resize", self)
        self.act_aspect_lock.setCheckable(True)
        self.act_aspect_lock.setIconVisibleInMenu(False)    # a tick in View
        self.act_aspect_lock.setToolTip(
            "Lock aspect ratio: a resize keeps the proportions, whether\n"
            "it's typed in W or H or dragged with a resize grip.\n"
            "Hold Shift while dragging a grip to do the opposite.")
        self.act_aspect_lock.setChecked(
            self._settings().value("aspectLock", False, type=bool))
        self.canvas.aspect_lock = self.act_aspect_lock.isChecked()
        self.act_aspect_lock.toggled.connect(self._toggle_aspect_lock)
        tb.addAction(self.act_aspect_lock)
        tb.addWidget(QLabel(" H "))
        self.size_h = self._size_spin(
            "Height: the selection's size along Y.\n"
            "Type a height and press Enter to resize the selection to it.\n"
            "The point chosen in the box before W stays put (the centre,\n"
            "to start with); with the lock on, the width keeps in\n"
            "proportion. Holes, seams and lettering go with it; the\n"
            "stitch pitch and inset stay, and a typed size wins over\n"
            "Perfect fit. Ctrl+Z undoes it.")
        self.size_h.valueChanged.connect(lambda v: self._size_typed(height=v))
        tb.addWidget(self.size_h)
        # a drag or a grip changes the size many times a second: the boxes
        # catch up at most every 50 ms
        self._size_timer = QTimer(self)
        self._size_timer.setSingleShot(True)
        self._size_timer.setInterval(50)
        self._size_timer.timeout.connect(self._refresh_size_fields)
        self._refresh_size_fields()

        tb.addSeparator()
        self.act_snap_nodes = QAction("Nodes", self)
        self.act_snap_nodes.setCheckable(True)
        self.act_snap_nodes.setChecked(True)
        self.act_snap_nodes.setToolTip(
            "Node snap: ends, midpoints, centres and intersections (+ alignment "
            "guides). Independent of grid snap.")
        self.act_snap_nodes.toggled.connect(
            lambda on: setattr(self.canvas, "snap_to_nodes", on))
        tb.addAction(self.act_snap_nodes)

        self.act_snap_grid = QAction("Grid", self)
        self.act_snap_grid.setCheckable(True)
        self.act_snap_grid.setChecked(True)
        self.act_snap_grid.setToolTip("Grid snap: round points to the grid. "
                                      "Turn off to use node snap only.")
        self.act_snap_grid.toggled.connect(
            lambda on: setattr(self.canvas, "snap_to_grid", on))
        tb.addAction(self.act_snap_grid)

        self.act_perfect_fit = QAction("Perfect fit", self)
        self.act_perfect_fit.setCheckable(True)
        self.act_perfect_fit.setToolTip(
            "Perfect fit: resizing — or drawing — a stitched rectangle,\n"
            "rounded rectangle, circle or oval snaps it to the nearest size\n"
            "at which every gap between holes is exactly the pitch, so the\n"
            "iron walks the whole outline without a fudged gap.\n"
            "It uses the piece's own Pitch and Inset (Properties ▸ Stitching);\n"
            "a rounded rectangle's corners snap to a radius the iron can turn\n"
            "too. New shapes take the pitch and inset set with\n"
            "'Use for new shapes'.")
        self.act_perfect_fit.setChecked(
            self._settings().value("perfectFit", False, type=bool))
        self.canvas.perfect_fit = self.act_perfect_fit.isChecked()
        self.act_perfect_fit.toggled.connect(self._toggle_perfect_fit)
        tb.addAction(self.act_perfect_fit)

        tb.addWidget(QLabel(" grid "))
        self.grid_combo = NoWheelComboBox()
        self._fill_grid_combo()
        self.grid_combo.currentIndexChanged.connect(self._grid_changed)
        tb.addWidget(self.grid_combo)

        tb.addSeparator()
        tb.addWidget(QLabel(" line "))
        from .mathspin import MathSpinBox
        self.line_width_spin = MathSpinBox()
        self.line_width_spin.setRange(0.3, 8.0)
        self.line_width_spin.setSingleStep(0.5)
        self.line_width_spin.setDecimals(1)
        self.line_width_spin.setSuffix(" px")
        self.line_width_spin.setToolTip("On-screen outline / line stroke width")
        w = self._settings().value("lineWidth", 1.0, type=float)
        self.line_width_spin.setValue(w)
        self.canvas.line_width = w
        self.line_width_spin.valueChanged.connect(self._line_width_changed)
        tb.addWidget(self.line_width_spin)

        # on-screen drawing colour: pick a bright colour for tracing, or fall
        # back to the layer colours. Display only -- export uses layer/role.
        self.draw_color_btn = QToolButton()
        self.draw_color_btn.setToolTip(
            "Colour of the line/outline WHILE you draw — pick something bright\n"
            "for tracing. The finished shape uses its layer colour.")
        self.draw_color_btn.setPopupMode(QToolButton.InstantPopup)
        dc_menu = QMenu(self.draw_color_btn)
        dc_menu.addAction("Pick colour…", self._pick_draw_color)
        dc_menu.addAction("Default (blue)", lambda: self._set_draw_color(None))
        self.draw_color_btn.setMenu(dc_menu)
        saved = self._settings().value("drawColor", "", type=str)
        self.canvas.draw_color = QColor(saved) if saved else None
        self._update_draw_color_swatch()
        tb.addWidget(self.draw_color_btn)

        tb.addWidget(QLabel(" kerf "))
        self.kerf_spin = MathSpinBox()
        self.kerf_spin.setRange(0.0, 1.0)
        self.kerf_spin.setSingleStep(0.05)
        self.kerf_spin.setDecimals(2)
        self.kerf_spin.physical = True          # shown in the display unit
        _units.register_spin(self.kerf_spin)
        self.kerf_spin.setKeyboardTracking(False)
        self.kerf_spin.setToolTip(
            "Laser kerf compensation, applied on SVG/DXF export:\n"
            "outer cut lines grow by kerf/2, cutouts and stitch holes shrink,\n"
            "so pieces come out drawn-size. 0 = off (set kerf in your laser\n"
            "software instead -- never both). Printing is never compensated.")
        self.kerf_spin.setValue(getattr(self.doc, "kerf", 0.0))
        self.kerf_spin.valueChanged.connect(self._kerf_changed)
        tb.addWidget(self.kerf_spin)

        # persistent Fillet / chamfer options -- shown only while that tool is
        # active (no popup, no modifier keys)
        self._fillet_sep = tb.addSeparator()
        self._fillet_lbl = tb.addWidget(QLabel(" corner "))
        self.fillet_mode = NoWheelComboBox()
        self.fillet_mode.addItem("Round", False)
        self.fillet_mode.addItem("Chamfer", True)
        self.fillet_mode.setToolTip("Round = fillet arc · Chamfer = straight bevel")
        self.fillet_mode.currentIndexChanged.connect(
            lambda: setattr(self.canvas, "fillet_chamfer",
                            bool(self.fillet_mode.currentData())))
        self._fillet_mode_act = tb.addWidget(self.fillet_mode)
        self.fillet_spin = MathSpinBox()
        self.fillet_spin.setRange(0.1, 500.0)
        self.fillet_spin.setDecimals(2)
        self.fillet_spin.physical = True        # shown in the display unit
        _units.register_spin(self.fillet_spin)
        self.fillet_spin.setKeyboardTracking(False)
        self.fillet_spin.setToolTip("Corner radius (Round) / setback (Chamfer). "
                                    "Type a value, then click corners.")
        fr = self._settings().value("filletRadius", 6.0, type=float)
        self.fillet_spin.setValue(fr)
        self.canvas.fillet_radius = fr
        self.canvas.fillet_chamfer = False
        self.fillet_spin.valueChanged.connect(self._fillet_radius_changed)
        self._fillet_spin_act = tb.addWidget(self.fillet_spin)
        for a in (self._fillet_sep, self._fillet_lbl, self._fillet_mode_act,
                  self._fillet_spin_act):
            a.setVisible(False)

    def _fillet_radius_changed(self, r):
        self.canvas.fillet_radius = float(r)
        self._settings().setValue("filletRadius", float(r))

    def _show_fillet_options(self, on: bool):
        for a in (self._fillet_sep, self._fillet_lbl, self._fillet_mode_act,
                  self._fillet_spin_act):
            a.setVisible(on)

    def _toggle_aspect_lock(self, on):
        self.canvas.aspect_lock = bool(on)
        self._settings().setValue("aspectLock", bool(on))

    def _size_spin(self, tip: str) -> MathSpinBox:
        """A toolbar box for the selection's width or height, in the display
        unit (a sum, another unit or a parameter can be typed too). It acts
        on Enter, or when it's left -- never at each key."""
        sp = MathSpinBox()
        sp.setRange(0.0, 100000.0)
        sp.setDecimals(4)
        sp.trim_zeros = True
        sp.physical = True
        _units.register_spin(sp)
        sp.setSpecialValueText("—")        # nothing selected, or flat
        sp.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        sp.setKeyboardTracking(False)
        sp.setToolTip(tip)
        return sp

    def _size_typed(self, width=None, height=None) -> None:
        """A width or height was typed: resize the selection to it, about
        the point chosen in the picker."""
        self.canvas.resize_selection_to(width, height,
                                        keep_ratio=self.canvas.aspect_lock,
                                        origin=self.size_origin.origin())
        self._refresh_size_fields(typed=True)

    def _size_origin_changed(self, origin) -> None:
        self._settings().setValue("resizeOrigin", _ORIGIN_KEYS[origin])
        self.statusBar().showMessage(
            "A width or height typed in W or H now resizes from the "
            f"{_ORIGIN_NAMES[origin]}", 4000)

    def _schedule_size_refresh(self) -> None:
        if not self._size_timer.isActive():
            self._size_timer.start()

    def _refresh_size_fields(self, typed: bool = False) -> None:
        """Show the selection's width and height in the toolbar boxes: "—",
        greyed, with nothing selected or for a size it hasn't (a straight
        line's height, a hole's). A box with a half-typed size in it is
        left alone, unless that size was just entered."""
        b = self.canvas.resize_box()
        size = (b[2] - b[0], b[3] - b[1]) if b is not None else (0.0, 0.0)
        for sp, v in zip((self.size_w, self.size_h), size):
            if (not typed and sp.hasFocus()
                    and sp.lineEdit().isModified()):
                continue
            sp.blockSignals(True)
            sp.setValue(v)
            sp.blockSignals(False)
            sp.setEnabled(sp.value() > 0.0)

    def _toggle_perfect_fit(self, on):
        self.canvas.perfect_fit = bool(on)
        self._settings().setValue("perfectFit", bool(on))
        if on:
            st = self.canvas.new_stitch
            self.statusBar().showMessage(
                "Perfect fit on: drag a grip on a stitched rectangle, circle or "
                "oval and it snaps to sizes where every gap is the pitch "
                f"(new shapes: {_units.fmt(st.pitch_mm)} pitch, "
                f"{_inset_words(st.inset)})", 8000)
        else:
            self.statusBar().showMessage("Perfect fit off", 3000)

    def _load_new_stitch(self):
        """Restore the stitching new shapes start with (saved by Properties >
        Stitching > Use for new shapes)."""
        from leathercad.stitchsettings import StitchSettings
        raw = self._settings().value("newShapeStitch", "", type=str)
        if not raw:
            return
        try:
            data = json.loads(raw)
            base = StitchSettings()
            for k, v in data.items():
                if k in _NEW_STITCH_FIELDS and isinstance(
                        v, type(getattr(base, k))):
                    setattr(base, k, v)
                elif (k in _NEW_STITCH_FIELDS
                      and isinstance(getattr(base, k), float)
                      and isinstance(v, int)):
                    setattr(base, k, float(v))
            # (an inset below 0 is an outset, kept as saved)
            if base.pitch_mm > 0 and math.isfinite(base.inset):
                self.canvas.new_stitch = base
        except (ValueError, TypeError, AttributeError):
            pass                    # a damaged setting: keep the built-in one

    def _save_new_stitch(self, st):
        """Properties > Stitching > Use for new shapes: new shapes start with
        ``st``'s punch, pitch, inset and fit from now on (and next time)."""
        from leathercad.stitchsettings import StitchSettings
        keep = StitchSettings()
        for k in _NEW_STITCH_FIELDS:
            setattr(keep, k, getattr(st, k))
        self.canvas.new_stitch = keep
        self._settings().setValue("newShapeStitch", json.dumps(
            {k: getattr(keep, k) for k in _NEW_STITCH_FIELDS}))
        self.statusBar().showMessage(
            f"New shapes will stitch at {_units.fmt(keep.pitch_mm)} pitch, "
            f"{_inset_words(keep.inset)} ({keep.punch_style} punch)", 6000)

    def _line_width_changed(self, w):
        self.canvas.set_line_width(w)
        self._settings().setValue("lineWidth", w)

    def _pick_draw_color(self):
        cur = self.canvas.preview_color()
        c = QColorDialog.getColor(cur, self, "While-drawing colour")
        if c.isValid():
            self._set_draw_color(c)

    def _set_draw_color(self, color):
        self.canvas.set_draw_color(color)
        self._settings().setValue("drawColor", color.name() if color else "")
        self._update_draw_color_swatch()

    def _update_draw_color_swatch(self):
        """Paint the toolbar button as a swatch of the current while-drawing
        colour (the bright default if none is set)."""
        from PySide6.QtGui import QPainter
        pm = QPixmap(18, 18)
        pm.fill(Qt.transparent)
        pr = QPainter(pm)
        pr.setPen(QColor(120, 120, 120))
        pr.setBrush(self.canvas.preview_color())
        pr.drawRoundedRect(1, 1, 15, 15, 3, 3)
        pr.end()
        self.draw_color_btn.setIcon(QIcon(pm))

    def _kerf_changed(self, k):
        self.doc.kerf = float(k)
        self.commit()                      # per-document, undoable, saved

    def _make_menus(self):
        m = self.menuBar()
        fm = m.addMenu("&File")
        self._add(fm, "New", "Ctrl+N", self.new_document)
        tm = fm.addMenu("New from template")
        from leathercad.templates import TEMPLATES
        for label, builder in TEMPLATES:
            act = QAction(label, self)
            act.triggered.connect(
                lambda checked=False, b=builder: self._new_from_template(b))
            tm.addAction(act)
        self._add(fm, "Open…", "Ctrl+O", self.open_document)
        self.recent_menu = fm.addMenu("Open recent")
        self._rebuild_recent_menu()
        self._add(fm, "Save", "Ctrl+S", self.save_document)
        self._add(fm, "Save As…", "Ctrl+Shift+S", self.save_document_as)
        fm.addSeparator()
        self._add(fm, "Import SVG / DXF…", "Ctrl+I", self.import_file)
        self._add(fm, "Export SVG…", "Ctrl+E", self.export_svg)
        self._add(fm, "Export DXF…", None, self.export_dxf)
        self._add(fm, "Export PDF (1:1)…", None, self.export_pdf)
        self._add(fm, "Print (1:1)…", "Ctrl+P", self.print_pattern)
        fm.addSeparator()
        self._add(fm, "Library of finished pieces…", "Ctrl+L",
                  lambda: self.show_library())
        self._add(fm, "Add to library…", None, self.add_to_library)
        fm.addSeparator()
        self._add(fm, "Quit", "Ctrl+Q", self.close)

        em = m.addMenu("&Edit")
        self.act_undo = self._add(em, "Undo", "Ctrl+Z", self.undo)
        self.act_redo = self._add(em, "Redo", "Ctrl+Shift+Z", self.redo)
        em.addSeparator()
        self._add(em, "Group (move together)", "Ctrl+G", self.canvas.make_group)
        self._add(em, "Ungroup", "Ctrl+Shift+G", self.canvas.ungroup_group)
        self._add(em, "Attach holes to shape", "Ctrl+Shift+A",
                  self.canvas.group_selected)
        self._add(em, "Explode stitching → holes", "",
                  self.canvas.ungroup_selected)
        self._add(em, "Circles → stitch holes", "",
                  self.canvas.convert_circles_to_holes)
        self._add(em, "Convert to editable nodes", "Ctrl+K", self.canvas.convert_to_nodes)
        self._add(em, "Break apart into segments", "Ctrl+B", self.canvas.break_apart_selected)
        self._add(em, "Join / weld segments", "Ctrl+J", lambda: self.canvas.join_selected())
        self._add(em, "Offset / seam allowance…", "Ctrl+Shift+O",
                  self._offset_selected)
        self._add(em, "Snap to perfect fit", None,
                  self.canvas.perfect_fit_selected)
        self._add(em, "Array…", "Ctrl+Shift+R", self._array_selected)
        self._add(em, "Nest on sheet…", "Ctrl+Shift+N", self._nest_dialog)
        self._add(em, "Parameters…", "Ctrl+Shift+P", self._params_dialog)
        em.addSeparator()
        gm = em.addMenu("Generate")
        self._add(gm, "Card pocket stack…", None, self._gen_card_pockets)
        self._add(gm, "Zipper opening…", None, self._gen_zipper)
        self._add(gm, "Strap / belt…", None, self._gen_strap)
        self._add(gm, "Box gusset…", None, self._gen_box_gusset)
        self._add(gm, "Curved gusset…", None, self._gen_curved_gusset)
        self._add(gm, "Bifold wallet…", None, self._gen_bifold)
        self._add(gm, "Key tab…", None, self._gen_key_tab)
        self._add(gm, "Hemmed pocket (folded edge)…", None, self._gen_hem)
        self._add(em, "Fold allowance…", None, self._fold_allowance)
        em.addSeparator()
        self._add(em, "Union (merge shapes)", "Ctrl+U",
                  lambda: self.canvas.boolean_selected("union"))
        self._add(em, "Subtract (bottom − top)", "Ctrl+Shift+U",
                  lambda: self.canvas.boolean_selected("difference"))
        self._add(em, "Intersect", None,
                  lambda: self.canvas.boolean_selected("intersection"))
        em.addSeparator()
        self._add(em, "Make back piece (mirror)", "Ctrl+M",
                  self.canvas.make_back_piece_selected)
        self._add(em, "Check back-to-back symmetry…", None, self._check_symmetry)
        self._add(em, "Check seam mates…", None, self._check_seam_mates)
        self._add(em, "Job estimate (cut summary)…", None, self._job_estimate)
        self._add(em, "Thread estimate…", None, self._thread_estimate)
        self._add(em, "Area / leather usage…", None, self._area_report)
        em.addSeparator()
        self._add(em, "Duplicate", "Ctrl+D", self.canvas.duplicate_selected)
        self.act_del = self._add(em, "Delete", None, self.canvas.delete_selected)
        # Delete and Backspace (macOS "delete" key) both remove the selection.
        # A focused text field claims these first, so typing stays safe.
        self.act_del.setShortcuts([QKeySequence(Qt.Key_Delete),
                                   QKeySequence(Qt.Key_Backspace)])
        self._add(em, "Select all", "Ctrl+A", self._select_all)

        am = m.addMenu("&Arrange")
        self._add(am, "Align left", None, lambda: self.canvas.align_selected("left"))
        self._add(am, "Align centre", None, lambda: self.canvas.align_selected("hcenter"))
        self._add(am, "Align right", None, lambda: self.canvas.align_selected("right"))
        am.addSeparator()
        self._add(am, "Align top", None, lambda: self.canvas.align_selected("top"))
        self._add(am, "Align middle", None, lambda: self.canvas.align_selected("vcenter"))
        self._add(am, "Align bottom", None, lambda: self.canvas.align_selected("bottom"))
        am.addSeparator()
        self._add(am, "Distribute horizontally", None,
                  lambda: self.canvas.distribute_selected(True))
        self._add(am, "Distribute vertically", None,
                  lambda: self.canvas.distribute_selected(False))
        am.addSeparator()
        # turn the whole selection (a group, or several pieces) about its centre
        self._add(am, "Rotate 90° clockwise", "Ctrl+]",
                  lambda: self.canvas.rotate_selected(-90.0))
        self._add(am, "Rotate 90° counter-clockwise", "Ctrl+[",
                  lambda: self.canvas.rotate_selected(90.0))
        self._add(am, "Rotate 180°", None,
                  lambda: self.canvas.rotate_selected(180.0))
        self._add(am, "Rotate by…", None, self._rotate_by)
        am.addSeparator()
        self._add(am, "Flip horizontal", "Shift+H",
                  lambda: self.canvas.mirror_selected(None, 90.0))
        self._add(am, "Flip vertical", "Shift+V",
                  lambda: self.canvas.mirror_selected(None, 0.0))
        self._add(am, "Mirror across selected line", None,
                  self._mirror_across_line)
        am.addSeparator()
        self._add(am, "Scale…", "Ctrl+Shift+E", self._scale_by)
        self._add(am, "Move by…", "Ctrl+Shift+M", self._move_by)

        vm = m.addMenu("&View")
        self._add(vm, "Fit to content", "F", self.canvas.fit_to_content)
        self._add(vm, "Zoom in", "Ctrl++", lambda: self._zoom(1.2))
        self._add(vm, "Zoom out", "Ctrl+-", lambda: self._zoom(1 / 1.2))
        vm.addSeparator()
        self._add(vm, "3D assembly preview…", "Ctrl+Shift+3", self._assembly_preview)
        vm.addSeparator()
        # toggles to reopen the docks after they've been closed
        pa = self.properties_dock.toggleViewAction()
        pa.setText("Properties panel")
        pa.setShortcut(QKeySequence("Ctrl+1"))
        vm.addAction(pa)
        la = self.layers_dock.toggleViewAction()
        la.setText("Layers panel")
        la.setShortcut(QKeySequence("Ctrl+2"))
        vm.addAction(la)
        pa2 = self.parts_dock.toggleViewAction()
        pa2.setText("Parts library")
        pa2.setShortcut(QKeySequence("Ctrl+3"))
        vm.addAction(pa2)
        self._add(vm, "Reset panels", None, self._reset_panels)
        vm.addSeparator()
        self.act_rulers = QAction("Rulers", self)
        self.act_rulers.setCheckable(True)
        self.act_rulers.setChecked(
            self._settings().value("rulersVisible", True, type=bool))
        self.act_rulers.toggled.connect(self._set_rulers_visible)
        self._set_rulers_visible(self.act_rulers.isChecked())
        vm.addAction(self.act_rulers)
        tim = vm.addMenu("Tracing image")
        self._add(tim, "Place image…", None, self._underlay_place)
        self._add(tim, "Calibrate scale (click 2 points)…", None,
                  self._underlay_calibrate)
        for pct in (25, 50, 75):
            self._add(tim, f"Opacity {pct}%", None,
                      lambda checked=False, o=pct / 100.0:
                      self.canvas.underlay_config(opacity=o))
        self.act_underlay_show = QAction("Show tracing image", self)
        self.act_underlay_show.setCheckable(True)
        self.act_underlay_show.setChecked(True)
        self.act_underlay_show.toggled.connect(
            lambda on: self.canvas.underlay_config(visible=on))
        tim.addAction(self.act_underlay_show)
        self._add(tim, "Remove", None,
                  lambda: self.canvas.underlay_config(remove=True))
        vm.addSeparator()
        um = vm.addMenu("Units")
        from PySide6.QtGui import QActionGroup
        self._unit_group = QActionGroup(self)
        self.act_unit_mm = QAction("Millimetres", self, checkable=True)
        self.act_unit_in = QAction("Inches", self, checkable=True)
        for a in (self.act_unit_mm, self.act_unit_in):
            self._unit_group.addAction(a)
            um.addAction(a)
        self.act_unit_mm.triggered.connect(lambda: self._set_units("mm"))
        self.act_unit_in.triggered.connect(lambda: self._set_units("in"))
        from . import units as _units
        saved = self._settings().value("units", "mm")
        (self.act_unit_in if saved == "in" else self.act_unit_mm).setChecked(True)
        _units.set_current(saved)
        self._fill_grid_combo()
        self._sync_ruler_corner()
        vm.addSeparator()
        self.act_dark = QAction("Dark theme", self)
        self.act_dark.setCheckable(True)
        self.act_dark.toggled.connect(self._apply_theme)
        vm.addAction(self.act_dark)
        # setChecked only fires the toggle (and re-themes) when it was saved on
        self.act_dark.setChecked(
            self._settings().value("darkTheme", False, type=bool))
        self.act_drag_draw = QAction("Drag to draw (hold && release)", self)
        self.act_drag_draw.setCheckable(True)
        self.act_drag_draw.setChecked(self.canvas.drag_to_draw)
        self.act_drag_draw.setToolTip(
            "On: press, drag and release to draw a shape/line.\n"
            "Off: click the first point, then click the second point.")
        self.act_drag_draw.toggled.connect(
            lambda on: setattr(self.canvas, "drag_to_draw", on))
        vm.addAction(self.act_drag_draw)

        vm.addAction(self.act_aspect_lock)      # the toolbar's chain button

        hm = m.addMenu("&Help")
        self._add(hm, "User guide", "F1", self.show_help)
        self._add(hm, "What's new in this version", None, self.show_whats_new)
        hm.addSeparator()
        self._add(hm, "Join the Stitch Hero group", None, self.join_group)
        self._add(hm, "Report a problem…", None,
                  lambda: self.post_to_group("bug"))
        self._add(hm, "Suggest a feature…", None,
                  lambda: self.post_to_group("feature"))
        hm.addSeparator()
        self._add(hm, "Check for updates now", None,
                  lambda: self.check_for_updates(asked=True))
        self.act_updates = QAction("Tell me when a new version is out", self)
        self.act_updates.setCheckable(True)
        self.act_updates.setChecked(
            self._settings().value("updatesCheck", True, type=bool))
        self.act_updates.toggled.connect(self._toggle_updates)
        hm.addAction(self.act_updates)
        hm.addSeparator()
        self._add(hm, "About", None, self._about)

    def show_help(self):
        from .helpdialog import HelpDialog
        dlg = getattr(self, "_help_dialog", None)
        if dlg is None:
            dlg = HelpDialog(self)
            self._help_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _about(self):
        from leathercad import __version__
        QMessageBox.about(
            self, "Stitch Hero",
            f"<b>Stitch Hero {__version__}</b><br>CAD for laser-cut leather "
            "patterns with pricking-iron-accurate (chord-spaced) stitch "
            "holes.<br><br>Lengths show in millimetres or inches "
            "(<b>View → Units</b>). Press <b>F1</b> for the user guide."
            f'<br><br><a href="{updates.SITE}">stitch-hero.com</a> · '
            f'<a href="{updates.GROUP_URL}">the Stitch Hero group on '
            'Facebook</a>')

    # -- keeping in touch: a newer version, what's new, the group -------
    update_check_delay_ms = 4000      # after opening: let the window settle

    def after_launch(self):
        """What opening Stitch Hero does once the window is up (called by
        __main__; the tests call it with the look at the website stood in
        for): say what's new when this version is newer than the last one
        run here, show a newer version already heard of, and look for one,
        at most once a day."""
        self._say_whats_new_once()
        s = self._settings()
        if not s.value("updatesCheck", True, type=bool):
            return
        self._show_known_update()
        if updates.due(s.value("updatesLastCheck", "", type=str)):
            QTimer.singleShot(self.update_check_delay_ms, self._daily_check)

    def _daily_check(self):
        if self._settings().value("updatesCheck", True, type=bool):
            self.check_for_updates()      # (unless turned off meanwhile)

    def check_for_updates(self, asked: bool = False):
        """Ask stitch-hero.com which version is the newest. ``asked``: Help
        → Check for updates now, which says the answer either way."""
        self._settings().setValue("updatesLastCheck", updates.now_text())
        looking = []

        def answered(latest, why):
            for check in looking:
                if check in self._update_checks:
                    self._update_checks.remove(check)
            if latest is not None:
                self._settings().setValue("updatesLatest", latest.to_json())
            self._new_version_answer(latest, why, asked)

        check = self._look_for_latest(answered)
        if check is not None:
            looking.append(check)
            self._update_checks.append(check)

    def _look_for_latest(self, answered):
        """Start one look at latest.json; ``answered(latest, why)`` when it
        is back. (The tests put a stand-in here: none of them goes on the
        network.)"""
        check = updates.LatestCheck(parent=self)
        check.done.connect(answered)
        check.done.connect(check.deleteLater)
        return check.start()

    def _new_version_answer(self, latest, why: str, asked: bool):
        """Act on what latest.json said (``latest``), or that it couldn't
        be read (None, and ``why``)."""
        from leathercad import __version__
        if latest is not None and updates.is_newer(latest.version,
                                                   __version__):
            put_off = self._settings().value("updatesNotNow", "", type=str)
            if asked or put_off != latest.version:
                self.update_bar.say(latest.version)
            if asked:
                self._whats_new_in(latest)
            return
        if latest is not None:
            self.update_bar.hide()            # nothing newer than this one
        if not asked:
            return
        if latest is None:
            QMessageBox.information(
                self, "Check for updates",
                "Stitch Hero couldn't find out from stitch-hero.com whether "
                "a newer version is out" + (f" ({why})." if why else ".")
                + "\n\nIs this computer online? Try again later, or look at "
                "stitch-hero.com.")
        else:
            QMessageBox.information(
                self, "Check for updates",
                f"You have the newest version: Stitch Hero {__version__}.")

    def _known_latest(self):
        """The newest version heard of at the last look, if any."""
        raw = self._settings().value("updatesLatest", "", type=str)
        return updates.parse_latest(raw) if raw else None

    def _show_known_update(self):
        latest = self._known_latest()
        if latest is not None:
            self._new_version_answer(latest, "", asked=False)

    def _toggle_updates(self, on: bool):
        self._settings().setValue("updatesCheck", bool(on))
        if not on:
            self.update_bar.hide()

    def _update_not_now(self):
        """Not now: no more of this version; a newer one is said again."""
        self._settings().setValue("updatesNotNow", self.update_bar.version)
        self.update_bar.hide()

    def _update_whats_new(self):
        latest = self._known_latest()
        if latest is None or latest.version != self.update_bar.version:
            latest = updates.Latest(self.update_bar.version)
        self._whats_new_in(latest)

    def _whats_new_in(self, latest):
        """What's new in a newer version that is out, and the way to it."""
        when = f" · {updates.day_said(latest.date)}" if latest.date else ""
        self._show_whats_new_dialog(updates.WhatsNewDialog(
            f"What's new in Stitch Hero {latest.version}", self,
            notes=latest.notes, download=True,
            heading=f"Stitch Hero {latest.version}{when}"))

    def show_whats_new(self):
        """Help → What's new in this version: its part of the changelog."""
        from leathercad import __version__
        text = updates.whats_new_text(__version__) or (
            "The notes for this version weren't found with the program.")
        self._show_whats_new_dialog(updates.WhatsNewDialog(
            f"What's new in Stitch Hero {__version__}", self,
            markdown=text))

    def _show_whats_new_dialog(self, dlg):
        old = self._whats_new_dialog
        if old is not None:
            try:
                old.close()
            except RuntimeError:              # closed and freed
                pass
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._whats_new_dialog = dlg
        dlg.show()

    def _say_whats_new_once(self):
        """The first time a newer version opens, say what is new in it. (A
        computer that ran Stitch Hero before this was kept has its window
        place saved: that counts as an older version.)"""
        from leathercad import __version__
        s = self._settings()
        last = s.value("lastVersionRun", "", type=str)
        if not last and s.value("geometry") is not None:
            last = "0"
        s.setValue("lastVersionRun", __version__)
        if last and updates.is_newer(__version__, last):
            self.show_whats_new()

    def join_group(self):
        """Help → Join the Stitch Hero group."""
        updates.open_url(updates.GROUP_URL)

    def post_to_group(self, kind: str):
        """Help → Report a problem / Suggest a feature."""
        from leathercad import __version__
        updates.GroupPostDialog(kind, __version__, updates.system_text(),
                                self).exec()

    # -- display units ----------------------------------------------------
    _GRIDS_MM = (0.5, 1.0, 2.0, 2.5, 5.0, 10.0)
    _GRIDS_IN = ((1 / 32, "1/32"), (1 / 16, "1/16"), (1 / 8, "1/8"),
                 (1 / 4, "1/4"), (1 / 2, "1/2"), (1.0, "1"))

    def _fill_grid_combo(self):
        from . import units as U
        if not hasattr(self, "grid_combo"):
            return
        self.grid_combo.blockSignals(True)
        self.grid_combo.clear()
        if U.is_inches():
            for inch, label in self._GRIDS_IN:
                self.grid_combo.addItem(f"{label} in", inch * U.MM_PER_IN)
            self.grid_combo.setCurrentIndex(1)            # 1/16"
        else:
            for mm in self._GRIDS_MM:
                self.grid_combo.addItem(f"{mm:g} mm", mm)
            self.grid_combo.setCurrentIndex(1)            # 1 mm
        self.grid_combo.blockSignals(False)
        self.canvas.snap_grid = self.grid_combo.currentData()

    def _grid_changed(self):
        self.canvas.snap_grid = self.grid_combo.currentData()

    def _set_units(self, unit: str):
        """View -> Units: everything is still millimetres inside; lengths are
        shown and typed in ``unit`` (spinboxes, rulers, status bar, measure,
        dimensions, readouts)."""
        from . import units as U
        U.set_current(unit)
        self._settings().setValue("units", U.current())
        self._fill_grid_combo()
        self._sync_ruler_corner()
        self.canvas.update_dimensions()
        for r in (getattr(self, "ruler_h", None), getattr(self, "ruler_v", None)):
            if r is not None:
                r.update()
        self.properties.show_selection(self.canvas.selected_items())
        self.canvas.viewport().update()
        self.statusBar().showMessage(
            "Showing inches (stored in millimetres; type 10mm to enter "
            "millimetres)" if U.is_inches() else "Showing millimetres", 4000)

    def _two_numbers(self, title, labels, defaults, suffixes=(" mm", " mm")):
        """A small dialog for two numbers; (a, b) or None. Fields do math
        (``105/2``); a millimetre field is shown and typed in the display
        unit and returns millimetres."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        form = QFormLayout(dlg)
        spins = []
        for label, val, suf in zip(labels, defaults, suffixes):
            sp = MathSpinBox()
            sp.setRange(-100000.0, 100000.0)
            sp.setDecimals(4)
            if suf == " mm":
                sp.physical = True
                _units.register_spin(sp)
            else:
                sp.setSuffix(suf)
            sp.setValue(val)
            form.addRow(label, sp)
            spins.append(sp)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        spins[0].selectAll()
        if dlg.exec() != QDialog.Accepted:
            return None
        return tuple(sp.value() for sp in spins)

    def _scale_by(self):
        if not self.canvas.selected_items():
            self.statusBar().showMessage("Select something to scale", 3000)
            return
        v = self._two_numbers("Scale selection",
                              ("Width", "Height"), (100.0, 100.0),
                              (" %", " %"))
        if v and v[0] > 0 and v[1] > 0:
            self.canvas.scale_selected(v[0] / 100.0, v[1] / 100.0)

    def _move_by(self):
        if not self.canvas.selected_items():
            self.statusBar().showMessage("Select something to move", 3000)
            return
        v = self._two_numbers("Move selection by",
                              ("Right (+) / left (−)", "Up (+) / down (−)"),
                              (0.0, 0.0))
        if v:
            self.canvas.nudge_selected(v[0], v[1])

    def _mirror_across_line(self):
        if not self.canvas.mirror_across_selected_line():
            self.statusBar().showMessage(
                "Mirror across line: select the pieces AND a 2-point line or "
                "guide to mirror them across", 5000)

    def _rotate_by(self):
        from PySide6.QtWidgets import QInputDialog
        if not self.canvas.selected_items():
            self.statusBar().showMessage("Select something to rotate", 3000)
            return
        deg, ok = QInputDialog.getDouble(
            self, "Rotate selection",
            "Angle in degrees (positive = counter-clockwise):",
            0.0, -360.0, 360.0, 3)
        if ok:
            self.canvas.rotate_selected(deg)

    def _add(self, menu, text, shortcut, slot):
        act = QAction(text, self)
        if shortcut:
            act.setShortcut(QKeySequence(shortcut))
        act.triggered.connect(slot)
        menu.addAction(act)
        return act

    def _make_statusbar(self):
        self.sb_pos = QLabel("—")
        self.sb_dims = QLabel("")
        self.sb_holes = QLabel("0 holes")
        self.statusBar().addWidget(self.sb_pos)
        self.statusBar().addWidget(self.sb_dims, 1)
        self.statusBar().addPermanentWidget(self.sb_holes)

    # -- slots ----------------------------------------------------------
    def _set_tool(self, mode):
        changed = self.canvas.tool != mode
        self.canvas.tool = mode
        if changed:
            # whatever the previous tool had half-drawn is abandoned -- its
            # first corner used to become the next tool's first click, and its
            # dashed preview stayed on screen until an undo
            self.canvas.cancel_in_progress()
        if mode != canvas_mod.SELECT:
            self.canvas._last_created = None
        # Every tool that places a point gets the high-contrast crosshair so the
        # cursor stays visible (and precise) over a tracing photo; Select keeps
        # the arrow for grabbing/dragging.
        if mode == canvas_mod.SELECT:
            self.canvas.viewport().setCursor(Qt.ArrowCursor)
        else:
            self.canvas.viewport().setCursor(self.canvas.crosshair_cursor())
        if mode != canvas_mod.TRIM:
            self.canvas._clear_trim_hover()
        if mode != canvas_mod.OFFSET:
            self.canvas._cancel_offset()
        self._show_fillet_options(mode == canvas_mod.FILLET)
        # Always refresh the status hint so it reflects the CURRENT tool -- a
        # missing entry used to leave the previous tool's instructions up.
        self.canvas.statusMessage.emit(self._tool_hint(mode))

    def _tool_hint(self, mode) -> str:
        m = canvas_mod
        hints = {
            m.SELECT: "Select: click to pick, drag it or the blue square in "
                      "its middle to move, drag a blank area to rubber-band · "
                      "double-click a shape to edit its nodes",
            m.RECT: "Rectangle: click a corner, then the opposite one · or "
                    "type the width, Tab, the height, Enter · Esc = Select",
            m.ROUNDED: "Rounded rectangle: click a corner, then the opposite "
                       "one · or type width, Tab, height, Enter · the corner "
                       "radius is in Properties",
            m.ELLIPSE: "Ellipse: click two opposite corners of its box · or "
                       "type the width, Tab, the height, Enter",
            m.CIRCLE: "Circle: click the centre, then a point on the circle "
                      "· or type the diameter (Tab: radius) and Enter",
            m.POLYGON: "Polygon: click each vertex · or type a length, Tab, "
                       "an angle, Enter · click the start, double-click or "
                       "Enter to close · Esc cancels",
            m.LINE: "Line: click the start, then each next point · or type "
                    "a length, Tab, an angle, Enter · click the start to "
                    "close · Enter or Esc ends the line · Shift = 0/45/90 · "
                    "Ctrl = no snap",
            m.CONSTRUCTION: "Construction line: click two points for an "
                            "infinite guide (never exported) · or type a "
                            "length, Tab, an angle, Enter",
            m.STITCHLINE: "Stitch line: click each point of the seam · or "
                          "type a length, Tab, an angle, Enter · "
                          "double-click / Enter to finish (holes march along "
                          "it)",
            m.SCORE: "Score line: click each point · or type a length, Tab, "
                     "an angle, Enter · double-click / Enter to finish (a "
                     "fold/score, not a cut)",
            m.HOLE: "Hole: click to drop a hole · Esc = Select",
            m.SLOT: "Slot: click two opposite corners of a rounded slot · or "
                    "type the width, Tab, the height, Enter",
            m.PEN: "Pen: click for corners, click-drag for curves · "
                   "double-click / Enter / right-click to finish",
            m.DIMENSION: "Dimension: click two points to measure · snap onto "
                         "a shape and the dimension follows it · click the "
                         "points in the other order to flip it to the other "
                         "side",
            m.MEASURE: "Measure: click two points to read the distance",
            m.TEXT: "Text: click to place, then type in Properties",
            m.TRIM: "Trim: click the part of an outline to cut back to where it "
                    "crosses another shape",
            m.OFFSET: "Offset: click a shape, move the cursor inside or "
                      "outside, click to place · or type the distance and "
                      "press Enter",
            m.FILLET: "Corner: set the radius / mode in the toolbar above, then "
                      "click corners (or the point where two line ends meet)",
            m.EXTEND: "Extend: click the END of a line/path to grow it until it "
                      "meets the next outline or guide",
            m.ARC3: "3-point arc: click the start, a point on the arc, then the end",
            m.ARCCENTER: "Centre arc: click the centre, the start, then the "
                         "end · or type the radius, then the sweep",
            m.CIRCLE2: "2-point circle: click the two ends of a diameter · "
                       "or type the diameter",
            m.CIRCLE3: "3-point circle: click three points on the circle",
        }
        return hints.get(mode, "")

    def _tool_triggered(self, mode, act):
        # promote the chosen variant to its flyout button's face, then activate
        btn = self._group_button_for_action.get(act)
        if btn is not None:
            btn.setDefaultAction(act)
        self._set_tool(mode)

    def _select_mode(self, mode):
        """Programmatically activate a tool (e.g. dropping back to Select after a
        shape is finished), updating the palette highlight and any flyout face."""
        act = self._action_for_mode.get(mode)
        if act is not None:
            act.setChecked(True)
            btn = self._group_button_for_action.get(act)
            if btn is not None:
                btn.setDefaultAction(act)
        self._set_tool(mode)

    def _tool_finished(self):
        mode = self.canvas.tool
        if mode in (canvas_mod.TEXT, canvas_mod.UNDERLAYCAL):
            # lettering is edited once it is placed, and a tracing photo is
            # calibrated once: these two go back to Select
            self._select_mode(canvas_mod.SELECT)
            if self.canvas.take_last_created() is not None:
                self.properties.request_focus_after_show()
            return
        # every other tool stays on for the next shape, as in Fusion (sizes
        # are typed in the boxes beside the cursor while drawing); Esc, or
        # another tool, ends it
        self.canvas.take_last_created()
        self.canvas.statusMessage.emit(self._tool_hint(mode))

    def _selection_changed(self):
        self.properties.show_selection(self.canvas.selected_items())
        self._refresh_size_fields()

    def _document_changed(self):
        self._schedule_size_refresh()
        self.sb_holes.setText(f"{self.canvas.total_holes()} holes")
        self.properties.set_layers(self.doc.layers)
        # keep the Properties position / size fields in step with canvas edits
        # (drag, node edit, resize) so a later _apply can't write a stale value
        self.properties.sync_geometry_fields()
        self._update_title()

    def _cursor_moved(self, x, y):
        from . import units as U
        self.sb_pos.setText(f"X {U.fmt_num(x)}   Y {U.fmt_num(y)}   "
                            f"{U.current()}")

    def _layer_changed(self, name):
        self.canvas._current_layer = name

    # -- undo / redo ----------------------------------------------------
    def commit(self):
        # where each piece of a stack lies is kept fresh with the drawing,
        # so a deleted main piece leaves the rest where they lay
        assembly.refresh(self.doc)
        self.history.push(self.doc.to_dict())
        self._update_undo_actions()
        self._mark_dirty()

    def undo(self):
        state = self.history.undo()
        if state is not None:
            self._load_state(state)
            self._mark_dirty()

    def redo(self):
        state = self.history.redo()
        if state is not None:
            self._load_state(state)
            self._mark_dirty()

    def _mark_dirty(self):
        self._dirty_for_autosave = True
        if not self._unsaved_changes:
            self._unsaved_changes = True
            self._update_title()

    def _load_state(self, state):
        self.doc = Document.from_dict(state)
        self.canvas.doc = self.doc
        self._busy(self.canvas.rebuild)
        self.layers.canvas = self.canvas
        self.layers.reload()
        self.properties.set_layers(self.doc.layers)
        self.properties.show_selection([])
        self._refresh_size_fields()
        self._update_undo_actions()
        self._sync_kerf_spin()
        self.sb_holes.setText(f"{self.canvas.total_holes()} holes")

    def _update_undo_actions(self):
        if hasattr(self, "act_undo"):
            self.act_undo.setEnabled(self.history.can_undo())
            self.act_redo.setEnabled(self.history.can_redo())
        if hasattr(self, "act_undo_tb"):
            self.act_undo_tb.setEnabled(self.history.can_undo())
            self.act_redo_tb.setEnabled(self.history.can_redo())

    def _select_all(self):
        for it in self.canvas.scene_obj.items():
            if not self.canvas.item_locked(it):
                it.setSelected(True)

    def _check_symmetry(self):
        QMessageBox.information(self, "Back-to-back symmetry",
                               self.canvas.symmetry_report_selected())

    def _check_seam_mates(self):
        QMessageBox.information(self, "Seam mates",
                                self.canvas.seam_mate_report())

    def _assembly_preview(self):
        """The 3D assembly preview: put the pieces of the drawing together,
        each with its own thickness, and fold a piece along its fold lines (or
        panels drawn edge to edge along the edges they share), each fold in
        its turn."""
        from .preview3d import FoldPreviewDialog, worth_showing
        dlg = getattr(self, "_assembly_dlg", None)
        try:
            if dlg is not None and dlg.isVisible():
                dlg.reload()
                dlg.raise_()
                dlg.activateWindow()
                return
        except RuntimeError:                 # closed and freed
            pass
        # (a stack, a piece or a net that folds, or two pieces at least, of
        # which one can be put on the other)
        if not worth_showing(self.doc):
            QMessageBox.information(
                self, "3D assembly preview",
                "Nothing to fold yet.\n\n"
                "• One piece: draw a line across it where it folds, "
                "right-click the line → “Mark as fold line”, then open "
                "this again.\n"
                "• Several panels: draw them edge to edge, and they fold "
                "along the edges they share.")
            return
        dlg = FoldPreviewDialog(canvas=self.canvas, parent=self,
                                dark=getattr(self.canvas, "dark", False),
                                settings=self._settings())
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.show()
        self._assembly_dlg = dlg          # keep a ref so it isn't GC'd

    def _thread_estimate(self):
        """Ask leather thickness + needle tails (remembered), show the report."""
        from PySide6.QtWidgets import (QDialog, QFormLayout, QDialogButtonBox,
                                       QVBoxLayout)
        from .mathspin import MathSpinBox
        s = self._settings()
        dlg = QDialog(self)
        dlg.setWindowTitle("Thread estimate")
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        from .prompts import length_spin
        thick = length_spin(0.2, 30.0, 1, s.value("threadThickness", 3.0,
                                                   type=float))
        thick.setToolTip("TOTAL leather stack at the seam (all layers)")
        tail = length_spin(0.0, 1000.0, 0, s.value("threadTail", 150.0,
                                                    type=float))
        tail.setToolTip("Needle-grip allowance at EACH end of a run")
        form.addRow("Leather stack", thick)
        form.addRow("Needle tail", tail)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        s.setValue("threadThickness", thick.value())
        s.setValue("threadTail", tail.value())
        QMessageBox.information(
            self, "Thread estimate",
            self.canvas.thread_report(thick.value(), tail.value()))

    def _gen_card_pockets(self):
        """Generate a stepped card-pocket stack from real card dimensions."""
        from PySide6.QtWidgets import (QDialog, QFormLayout, QDialogButtonBox,
                                       QVBoxLayout, QSpinBox, QLabel)
        from .mathspin import MathSpinBox
        from leathercad.generators import card_pocket_stack
        s = self._settings()
        dlg = QDialog(self)
        dlg.setWindowTitle("Card pocket stack")
        lay = QVBoxLayout(dlg)
        hint = QLabel("Generates every piece of a stepped card-pocket stack "
                      "(wallet interior), sized so cards clear the side "
                      "seams. Pieces land bottom-aligned in a row — arrange "
                      "or nest them afterwards. They arrive put together for "
                      "the 3D assembly preview: the pockets on their backing, "
                      "the tallest first.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        form = QFormLayout()

        from .prompts import length_spin

        def _spin(key, default, lo, hi, tip, dec=1):
            sp = length_spin(lo, hi, dec, s.value(key, default, type=float))
            sp.setToolTip(tip)
            return sp

        cw = _spin("genCardW", 85.6, 20, 200, "Bank card: 85.6 mm")
        ch = _spin("genCardH", 54.0, 20, 200, "Bank card: 54 mm")
        n = NoWheelSpinBox()
        n.setRange(1, 10)
        n.setValue(int(s.value("genCardCount", 4, type=int)))
        reveal = _spin("genCardReveal", 12.0, 4, 40,
                       "How much of each card row shows above the next pocket")
        depth = _spin("genCardDepth", 38.0, 15, 200,
                      "How deep a card sits in the front pocket")
        allow = _spin("genCardAllow", 7.0, 3, 30,
                      "Seam/stitch margin each side (card must clear it)")
        thick = _spin("genCardThickness", 0.8, 0.2, 12,
                      "How thick the leather of the pockets and their "
                      "backing is: each piece keeps it for the 3D assembly "
                      "preview")
        form.addRow("Card width", cw)
        form.addRow("Card height", ch)
        form.addRow("Pockets", n)
        form.addRow("Reveal step", reveal)
        form.addRow("Pocket depth", depth)
        form.addRow("Side allowance", allow)
        form.addRow("Leather thickness", thick)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        for key, val in (("genCardW", cw.value()), ("genCardH", ch.value()),
                         ("genCardCount", n.value()),
                         ("genCardReveal", reveal.value()),
                         ("genCardDepth", depth.value()),
                         ("genCardAllow", allow.value()),
                         ("genCardThickness", thick.value())):
            s.setValue(key, val)
        pieces = card_pocket_stack(card_w=cw.value(), card_h=ch.value(),
                                   count=n.value(), reveal=reveal.value(),
                                   depth=depth.value(),
                                   allowance=allow.value(),
                                   thickness=thick.value())
        self.canvas.insert_generated(shapes=pieces)

    def _gen_zipper(self):
        """Generate a zip window slot + its surrounding stitch line."""
        from PySide6.QtWidgets import (QDialog, QFormLayout, QDialogButtonBox,
                                       QVBoxLayout, QComboBox, QLabel)
        from .mathspin import MathSpinBox
        from leathercad.generators import zipper_opening, ZIP_WINDOW
        s = self._settings()
        dlg = QDialog(self)
        dlg.setWindowTitle("Zipper opening")
        lay = QVBoxLayout(dlg)
        hint = QLabel("A correctly-sized zipper window (stadium slot) with "
                      "its stitch line running around it. Both are grouped — "
                      "drag the pair onto your panel, then Subtract or just "
                      "cut. Opening length = usable zip, not tape length.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        form = QFormLayout()
        size = NoWheelComboBox()
        for k in ZIP_WINDOW:
            size.addItem(f"{k}   ({ZIP_WINDOW[k]:g} mm window)", k)
        size.setCurrentIndex(max(0, size.findData(
            s.value("genZipSize", "#5", type=str))))
        from .prompts import length_spin
        length = length_spin(30, 1000, 1, s.value("genZipLen", 150.0, type=float))
        offset = length_spin(1.5, 15, 1, s.value("genZipOffset", 3.0, type=float))
        form.addRow("Zip size", size)
        form.addRow("Opening length", length)
        form.addRow("Stitch offset", offset)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        s.setValue("genZipSize", size.currentData())
        s.setValue("genZipLen", length.value())
        s.setValue("genZipOffset", offset.value())
        slot, ring = zipper_opening(size=size.currentData(),
                                    length=length.value(),
                                    stitch_offset=offset.value())
        self.canvas.insert_generated(shapes=[slot], stitch_lines=[ring],
                                     group=True)

    # -- generic generator dialog --------------------------------------
    def _gen_dialog(self, title, hint, fields):
        """A settings-remembering form. ``fields``: (key, label, kind, default,
        extra, tip) with kind 'mm' (extra = (lo, hi)), 'int' (extra = (lo, hi)),
        'choice' (extra = [(label, data), ...]) or 'bool'. Returns {key:
        value} or None."""
        from PySide6.QtWidgets import (QDialog, QFormLayout, QDialogButtonBox,
                                       QVBoxLayout, QLabel, QCheckBox)
        from .mathspin import MathSpinBox
        from . import units as U
        s = self._settings()
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        lay = QVBoxLayout(dlg)
        lab = QLabel(hint)
        lab.setWordWrap(True)
        if lab.sizeHint().width() > 420:
            # (a long hint asks for a box wider than a small screen
            # allows, and is then cut off at the foot: held to this width
            # it is given the height its words need)
            lab.setMaximumWidth(420)
        lay.addWidget(lab)
        form = QFormLayout()
        widgets = {}
        for key, label, kind, default, extra, tip in fields:
            skey = "gen_" + key
            if kind == "mm":
                w = MathSpinBox()
                w.setRange(extra[0], extra[1])
                w.setDecimals(4)             # exact mm behind a trimmed display
                w.trim_zeros = True
                w.physical = True
                U.register_spin(w)
                w.setValue(s.value(skey, default, type=float))
            elif kind == "int":
                w = NoWheelSpinBox()
                w.setRange(extra[0], extra[1])
                w.setValue(int(s.value(skey, default, type=int)))
            elif kind == "choice":
                w = NoWheelComboBox()
                for lbl, data in extra:
                    w.addItem(lbl, data)
                cur = s.value(skey, default)
                i = w.findData(cur)
                w.setCurrentIndex(i if i >= 0 else 0)
            else:
                w = QCheckBox()
                w.setChecked(bool(s.value(skey, default, type=bool)))
            w.setToolTip(tip)
            form.addRow(label, w)
            widgets[key] = (kind, w)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return None
        out = {}
        for key, (kind, w) in widgets.items():
            v = (w.value() if kind in ("mm", "int") else
                 w.currentData() if kind == "choice" else w.isChecked())
            s.setValue("gen_" + key, v)
            out[key] = v
        return out

    def _gen_strap(self):
        from leathercad.generators import strap
        v = self._gen_dialog(
            "Strap / belt",
            "A strap with the tip you choose, an optional buckle-tongue slot "
            "and turn-back fold at the buckle end, and a ladder of sizing "
            "holes from the tip. Everything lands grouped.",
            [("strap_len", "Length", "mm", 1050.0, (20, 5000), "Tip to buckle end"),
             ("strap_w", "Width", "mm", 38.0, (3, 300), "Strap width"),
             ("strap_tip", "Tip", "choice", "round",
              [("Round", "round"), ("English point", "point"),
               ("Square", "square")], "Shape of the free end"),
             ("strap_buckle", "Buckle end", "choice", "square",
              [("Square", "square"), ("Round", "round")], ""),
             ("strap_slot", "Tongue slot length (0 = none)", "mm", 40.0,
              (0, 200), "Length of the buckle-tongue slot along the strap"),
             ("strap_slot_w", "Tongue slot width", "mm", 5.0, (1, 30), ""),
             ("strap_slot_at", "Slot centre from buckle end", "mm", 50.0,
              (0, 1000), ""),
             ("strap_fold", "Turn-back fold from buckle end (0 = none)", "mm",
              90.0, (0, 1000), "Where the strap folds back round the buckle"),
             ("strap_holes", "Sizing holes", "int", 5, (0, 30), ""),
             ("strap_pitch", "Hole spacing", "mm", 25.0, (3, 200), ""),
             ("strap_hole_d", "Hole diameter", "mm", 4.5, (1, 30),
              "Oval holes are 1.8x this long"),
             ("strap_first", "First hole from tip", "mm", 90.0, (5, 1000), ""),
             ("strap_oval", "Oval holes", "bool", False, None, ""),
             ("strap_stitch", "Stitch the edges", "bool", False, None, "")])
        if v:
            self.canvas.insert_generated(shapes=strap(
                v["strap_len"], v["strap_w"], v["strap_tip"], v["strap_buckle"],
                v["strap_slot"], v["strap_slot_w"], v["strap_slot_at"],
                v["strap_fold"], v["strap_holes"], v["strap_pitch"],
                v["strap_hole_d"], v["strap_first"], v["strap_oval"],
                v["strap_stitch"]), group=True)

    def _gen_box_gusset(self):
        from leathercad.generators import box_gusset
        v = self._gen_dialog(
            "Box gusset",
            "One strip up one side of the bag, across the bottom and up the "
            "other side, with fold lines at the bottom corners. Its length is "
            "2 × height + width of the body it joins.",
            [("gus_w", "Body width", "mm", 200.0, (10, 2000), ""),
             ("gus_h", "Body height", "mm", 150.0, (10, 2000), ""),
             ("gus_d", "Gusset depth (bag depth)", "mm", 60.0, (5, 500), ""),
             ("gus_seam", "Stitch inset", "mm", 3.5, (1, 20), ""),
             ("gus_stitch", "Stitched", "bool", True, None, "")])
        if v:
            self.canvas.insert_generated(shapes=box_gusset(
                v["gus_w"], v["gus_h"], v["gus_d"], v["gus_seam"],
                v["gus_stitch"]), group=True)

    def _gen_curved_gusset(self):
        from leathercad.generators import curved_gusset
        v = self._gen_dialog(
            "Curved gusset",
            "A gusset strip for a body with rounded bottom corners: its length "
            "is the sides + bottom + the two quarter circles, with marks where "
            "each curve starts and ends. Stitch both at the same pitch and run "
            "Check seam mates.",
            [("cg_w", "Body width", "mm", 200.0, (10, 2000), ""),
             ("cg_h", "Body height", "mm", 150.0, (10, 2000), ""),
             ("cg_r", "Body corner radius", "mm", 40.0, (0, 500), ""),
             ("cg_d", "Gusset depth", "mm", 60.0, (5, 500), ""),
             ("cg_seam", "Stitch inset", "mm", 3.5, (1, 20), ""),
             ("cg_stitch", "Stitched", "bool", True, None, "")])
        if v:
            self.canvas.insert_generated(shapes=curved_gusset(
                v["cg_w"], v["cg_h"], v["cg_r"], v["cg_d"], v["cg_seam"],
                v["cg_stitch"]), group=True)

    def _gen_bifold(self):
        from leathercad.generators import bifold_wallet
        v = self._gen_dialog(
            "Bifold wallet",
            "Every piece of a classic bifold: outer shell with its spine fold, "
            "a bill-pocket liner, and a stepped card-pocket stack for each "
            "side, laid out in a row. They arrive put together for the 3D "
            "assembly preview, each piece with its leather thickness: the "
            "liner on the shell, the pockets on each half of it.",
            [("bf_cw", "Card width", "mm", 85.6, (20, 200), "Bank card: 85.6"),
             ("bf_ch", "Card height", "mm", 54.0, (20, 200), "Bank card: 54"),
             ("bf_n", "Card pockets per side", "int", 3, (1, 8), ""),
             ("bf_reveal", "Reveal step", "mm", 10.0, (4, 40), ""),
             ("bf_margin", "Side margin", "mm", 6.0, (3, 30), ""),
             ("bf_r", "Corner radius", "mm", 6.0, (0, 30), ""),
             ("bf_bill", "Bill pocket height", "mm", 90.0, (60, 150), ""),
             ("bf_shell_t", "Shell leather", "mm", 1.6, (0.2, 12),
              "How thick the outer shell's leather is"),
             ("bf_inner_t", "Lining and pocket leather", "mm", 0.8, (0.2, 12),
              "How thick the leather of the liner, the pocket backings and "
              "the pockets is"),
             ("bf_fit", "Make room for the fold", "bool", False, None,
              "Size the wallet for this leather: the shell wider by what its "
              "fold takes round the pockets, the liner shorter by what the "
              "inside of the bend takes, the pockets ending at the edge of "
              "the bend. Off: the shell is two panels and 4 mm, whatever the "
              "leather.")])
        if v:
            self.canvas.insert_generated(shapes=bifold_wallet(
                v["bf_cw"], v["bf_ch"], v["bf_n"], v["bf_reveal"],
                v["bf_margin"], v["bf_r"], v["bf_bill"],
                shell_t=v["bf_shell_t"], inner_t=v["bf_inner_t"],
                fit=v["bf_fit"]))

    def _gen_key_tab(self):
        from leathercad.generators import key_tab
        v = self._gen_dialog(
            "Key tab",
            "A fold-over tab for a split ring: it folds in half at the middle "
            "with a rivet / Chicago-screw hole through both ends.",
            [("kt_w", "Width", "mm", 20.0, (5, 100), ""),
             ("kt_len", "Length (flat)", "mm", 80.0, (20, 400), ""),
             ("kt_slot", "Ring slot at the fold (0 = none)", "mm", 0.0, (0, 60),
              "For a D-ring or a wide split ring"),
             ("kt_rivet", "Rivet hole diameter", "mm", 3.0, (1, 10), ""),
             ("kt_from", "Rivet hole from each end", "mm", 10.0, (3, 100), ""),
             ("kt_tip", "End shape", "choice", "round",
              [("Round", "round"), ("Square", "square")], "")])
        if v:
            self.canvas.insert_generated(shapes=key_tab(
                v["kt_w"], v["kt_len"], v["kt_slot"], v["kt_rivet"],
                v["kt_from"], v["kt_tip"]), group=True)

    def _gen_hem(self):
        from leathercad.generators import hemmed_pocket
        v = self._gen_dialog(
            "Hemmed pocket",
            "A pocket whose top edge folds over: cut taller by the hem plus "
            "the fold's bend allowance, with a fold line where the hem turns "
            "and stitching on the three sewn edges only.",
            [("hp_w", "Width", "mm", 100.0, (10, 1000), ""),
             ("hp_h", "Finished height", "mm", 60.0, (10, 1000), ""),
             ("hp_hem", "Hem depth", "mm", 12.0, (3, 100), ""),
             ("hp_r", "Corner radius", "mm", 5.0, (0, 30), ""),
             ("hp_seam", "Stitch inset", "mm", 3.5, (1, 20), ""),
             ("hp_t", "Leather thickness", "mm", 1.5, (0.3, 8), "")])
        if v:
            self.canvas.insert_generated(shapes=hemmed_pocket(
                v["hp_w"], v["hp_h"], v["hp_hem"], v["hp_r"], v["hp_seam"],
                3.85, v["hp_t"]), group=True)

    def _fold_allowance(self):
        """Lengthen the selected piece(s) across their fold lines by each
        fold's bend allowance, so a piece drawn finished-size cuts true."""
        from leathercad.folds import (fold_allowance, fold_angle_of,
                                      folds_crossing)
        from leathercad_app.items import ShapeItem
        c = self.canvas
        sel = [it for it in c.selected_items() if isinstance(it, ShapeItem)]
        folds_all = [s for s in self.doc.shapes if s.is_fold_line]
        pieces = [it for it in sel if not it.model.is_fold_line
                  and it.model.local_path().closed]
        picked_folds = [it.model for it in sel if it.model.is_fold_line]
        targets = []
        for it in pieces:
            fl = folds_crossing(it.model, picked_folds or folds_all)
            if fl:
                targets.append((it, fl))
        if not targets:
            QMessageBox.information(
                self, "Fold allowance",
                "Select a closed piece that a fold line crosses (right-click "
                "a line across it → Mark as fold line first). Each fold then "
                "adds its bend allowance to the piece.")
            return
        found = {id(f): f for _it, fl in targets for f in fl}
        angles = [fold_angle_of(f) for f in found.values()]
        v = self._gen_dialog(
            "Fold allowance",
            "Each fold line adds angle × (inside radius + ½ thickness) to the "
            "piece: the flap side slides away from the fold and the crease "
            "moves to the middle of the bend. A 180° fold in 2 mm leather "
            f"adds {fold_allowance(180, 2.0):.2f} mm.\n\n"
            + _fold_angles_hint(angles),
            [("fa_t", "Leather thickness", "mm", 2.0, (0.2, 10), ""),
             ("fa_r", "Inside bend radius (0 = sharp crease)", "mm", 0.0,
              (0, 20), "Dial up for a rolled or padded edge")])
        if not v:
            return
        from leathercad.folds import apply_fold_allowance
        c._suppress_commit = True
        total = 0.0
        added = []                     # the angle of each fold lengthened
        for it, fl in targets:
            res = apply_fold_allowance(self.doc, it.model, fl, v["fa_t"],
                                       v["fa_r"])
            if not res:
                continue
            new = res[-1][2]
            if new is not it.model:              # converted to nodes: swap in
                new.shape_id = it.model.shape_id     # keeps its dimensions
                idx = self.doc.shapes.index(it.model)
                self.doc.shapes[idx] = new
                c._remove_item(it)
                c._add_item(ShapeItem(new, c))
            total += sum(a for _f, a, _p in res)
            added += [fold_angle_of(f) for f, _a, _p in res]
        c._suppress_commit = False
        if not added:
            why = (": a fold of 0° is left flat"
                   if all(a <= 0.0 for a in angles) else "")
            self.statusBar().showMessage(
                "Fold allowance: nothing added" + why, 6000)
            return
        c.rebuild()
        self.canvas._emit_commit()
        self.statusBar().showMessage(
            f"Fold allowance: {_folds_of(added)}, {_units.fmt(total)} added "
            "in all", 6000)

    def _params_dialog(self):
        """Edit the document's named parameters (usable in any numeric field);
        applying re-drives every field that was set from a parameter."""
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout,
                                       QTableWidget, QTableWidgetItem,
                                       QPushButton, QDialogButtonBox, QLabel)
        from leathercad.expr import resolve, valid_name

        dlg = QDialog(self)
        dlg.setWindowTitle("Parameters")
        dlg.resize(430, 340)
        lay = QVBoxLayout(dlg)
        hint = QLabel(
            "Named values you can use in <b>any</b> numeric field — type "
            "<code>strap_w*2+5</code> into a width box and it stays "
            "<b>linked</b>: change the parameter here and every field that "
            "used it updates. Parameters may use each other and units "
            "(<code>1in</code>, <code>3cm</code>).")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["Name", "Expression", "Value"])
        table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(table)

        def add_row(name="", expr=""):
            r = table.rowCount()
            table.insertRow(r)
            table.setItem(r, 0, QTableWidgetItem(name))
            table.setItem(r, 1, QTableWidgetItem(expr))
            val = QTableWidgetItem("")
            val.setFlags(val.flags() & ~Qt.ItemIsEditable)
            table.setItem(r, 2, val)

        for n, e in self.doc.params.items():
            add_row(n, e)

        def collect():
            """Rows -> ordered dict; raises ValueError on bad input."""
            out = {}
            for r in range(table.rowCount()):
                name = (table.item(r, 0).text() if table.item(r, 0) else "").strip()
                expr = (table.item(r, 1).text() if table.item(r, 1) else "").strip()
                if not name and not expr:
                    continue                       # blank row
                if not valid_name(name):
                    raise ValueError(f"bad name: {name!r} (letters, digits, _ "
                                     "— and not a unit word)")
                if name in out:
                    raise ValueError(f"duplicate name: {name}")
                if not expr:
                    raise ValueError(f"{name}: empty expression")
                out[name] = expr
            return out

        def recompute(*_a):
            try:
                vals = resolve(collect())
                err = None
            except ValueError as e:
                vals, err = {}, str(e)
            for r in range(table.rowCount()):
                name = (table.item(r, 0).text() if table.item(r, 0) else "").strip()
                if table.item(r, 2) is not None:
                    table.item(r, 2).setText(
                        f"{vals[name]:g} mm" if name in vals else "—")
            status.setText(err or "")

        table.cellChanged.connect(recompute)
        btns = QHBoxLayout()
        add_btn = QPushButton("Add")
        add_btn.clicked.connect(lambda: add_row())
        del_btn = QPushButton("Delete")
        del_btn.clicked.connect(lambda: table.removeRow(table.currentRow())
                                if table.currentRow() >= 0 else None)
        btns.addWidget(add_btn)
        btns.addWidget(del_btn)
        btns.addStretch(1)
        lay.addLayout(btns)
        status = QLabel("")
        status.setWordWrap(True)
        lay.addWidget(status)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        recompute()
        while dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                params = collect()
                resolve(params)                    # full validation
            except ValueError as e:
                QMessageBox.warning(self, "Parameters", str(e))
                continue
            self.doc.params = params
            problems = self.canvas.apply_param_bindings()
            self.commit()
            if problems:
                QMessageBox.warning(
                    self, "Parameters",
                    "Some linked fields could not update:\n"
                    + "\n".join(problems))
            return
        # cancelled: nothing written

    def _nest_dialog(self):
        """Nest on sheet, previewed live: the pieces move on the drawing as
        the sheet size, margin, gap or turning change. Apply keeps the layout
        (one undo step); Cancel puts every piece back where it was."""
        from PySide6.QtWidgets import (QDialog, QFormLayout, QDialogButtonBox,
                                       QVBoxLayout, QCheckBox, QLabel,
                                       QApplication)
        from PySide6.QtCore import QEventLoop, QTimer
        from .prompts import length_spin
        s = self._settings()
        c = self.canvas
        dlg = QDialog(self)
        dlg.setWindowTitle("Nest on sheet")
        lay = QVBoxLayout(dlg)
        hint = QLabel("Packs the selected pieces (or everything, if nothing "
                      "is selected) onto one sheet of leather, using their "
                      "real outlines, trying many layouts and keeping the "
                      "best. Anything on a piece (slots, holes, seams, "
                      "lettering) travels with it; pieces that overlap, or "
                      "share a group, are laid out apart. The layout "
                      "shows on the drawing as you change the settings; "
                      "Apply keeps it, Cancel puts everything back.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        form = QFormLayout()

        def _spin(key, default, lo, hi, tip):
            sp = length_spin(lo, hi, 1, s.value(key, default, type=float))
            sp.setToolTip(tip)
            return sp

        w = _spin("nestSheetW", 600.0, 20.0, 5000.0,
                  "Width of the leather you're cutting from")
        h = _spin("nestSheetH", 450.0, 20.0, 5000.0,
                  "Height of the leather you're cutting from")
        margin = _spin("nestMargin", 5.0, 0.0, 100.0,
                       "Keep-out border along the sheet edges")
        gap = _spin("nestGapMm", 8.0, 0.5, 50.0,
                    "The least space left between neighbouring pieces, "
                    "outline to outline")
        rot = QCheckBox("Allow turning pieces (90°, 180°, 270°)")
        rot.setChecked(s.value("nestRotate", True, type=bool))
        rot.setToolTip("Turn off if grain / stretch direction matters "
                       "for every piece")
        smallest = QCheckBox("Find the smallest sheet that takes every piece")
        smallest.setChecked(s.value("nestSmallest", False, type=bool))
        smallest.setToolTip(
            "Tries strips of many widths and draws the sheet round the "
            "tightest layout found. The width and height above become the "
            "most it may be — the leather you have.")
        keep = QCheckBox("Leave pieces already on the sheet where they are")
        keep.setChecked(s.value("nestKeep", True, type=bool))
        earlier = c._nest_sheet_shape()
        if earlier is None:
            keep.setEnabled(False)
            keep.setToolTip("There's no sheet from an earlier nest on the "
                            "drawing yet.")
        else:
            keep.setToolTip(
                "Only pieces off the sheet (or on top of another) are fitted "
                "into the gaps — a piece dragged off goes back in. If they "
                "can't all go in, the whole sheet is laid out afresh. Untick "
                "to lay everything out afresh anyway.")
            if not smallest.isChecked():
                w.setValue(earlier.width)       # the sheet on the drawing
                h.setValue(earlier.height)
        form.addRow("Sheet width", w)
        form.addRow("Sheet height", h)
        form.addRow("Edge margin", margin)
        form.addRow("Gap between pieces", gap)
        form.addRow("", rot)
        form.addRow("", smallest)
        form.addRow("", keep)
        lay.addLayout(form)
        report = QLabel()
        report.setWordWrap(True)
        report.setMinimumHeight(80)
        lay.addWidget(report)
        bb = QDialogButtonBox()
        bb.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        bb.addButton(QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)

        def relabel():
            most = smallest.isChecked()
            for field, name in ((w, "Sheet width"), (h, "Sheet height")):
                label = form.labelForField(field)
                if label is not None:
                    label.setText(name + (", at most" if most else ""))
            keep.setEnabled(earlier is not None and not most)
        relabel()

        timer = QTimer(dlg)
        timer.setSingleShot(True)
        timer.setInterval(250)
        state = {"busy": False, "framed": None}

        def tick(done, total):
            # the layouts being tried, shown as they go; clicks wait
            report.setText(f"Trying layouts… {100 * done // max(1, total)}%")
            QApplication.processEvents(
                QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
            return True

        def preview():
            if state["busy"]:
                timer.start()
                return
            state["busy"] = True
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                text = c.nest_preview(w.value(), h.value(),
                                      margin=margin.value(),
                                      spacing=gap.value(),
                                      allow_rotate=rot.isChecked(),
                                      smallest=smallest.isChecked(),
                                      keep=keep.isChecked(), progress=tick)
            finally:
                QApplication.restoreOverrideCursor()
                state["busy"] = False
            report.setText(text)
            r = c.nest_preview_rect()
            if r is not None:
                size = (round(r.width()), round(r.height()))
                if state["framed"] != size:     # show the whole sheet again
                    state["framed"] = size
                    c.fit_rect(r)

        for sp in (w, h, margin, gap):
            sp.valueChanged.connect(lambda *_a: timer.start())
        for box in (rot, smallest, keep):
            box.toggled.connect(lambda *_a: timer.start())
        smallest.toggled.connect(lambda *_a: relabel())
        timer.timeout.connect(preview)
        QTimer.singleShot(0, preview)     # the first look, once it's open
        ok = dlg.exec() == QDialog.DialogCode.Accepted
        pending = timer.isActive()
        timer.stop()
        if not ok:
            c.nest_cancel()
            self.statusBar().showMessage("Nest cancelled — nothing moved", 4000)
            return
        if pending or not c.nest_previewing():
            preview()            # a change not yet laid out: lay it out first
        s.setValue("nestSheetW", w.value())
        s.setValue("nestSheetH", h.value())
        s.setValue("nestMargin", margin.value())
        s.setValue("nestGapMm", gap.value())
        s.setValue("nestRotate", rot.isChecked())
        s.setValue("nestSmallest", smallest.isChecked())
        if keep.isEnabled():
            s.setValue("nestKeep", keep.isChecked())
        if c.nest_apply():
            self.statusBar().showMessage(report.text().split("\n")[0], 6000)

    def _job_estimate(self):
        """One dialog for the numbers a maker quotes a job with: pieces, holes,
        thread, cut/score/engrave lengths, leather + waste, cost.
        Prices default to 0 and their cost lines simply don't show until set."""
        from PySide6.QtWidgets import (QDialog, QFormLayout, QDialogButtonBox,
                                       QVBoxLayout, QLabel)
        from .mathspin import MathSpinBox
        from leathercad.estimate import estimate_project
        s = self._settings()

        def _spin(key, default, lo, hi, suffix, dec, tip=""):
            sp = MathSpinBox()
            sp.setRange(lo, hi)
            sp.setDecimals(max(dec, 4) if suffix == " mm" else dec)
            if suffix == " mm":                 # a length: display unit
                sp.trim_zeros = True
                sp.physical = True
                _units.register_spin(sp)
            else:
                sp.setSuffix(suffix)
            sp.setValue(s.value(key, default, type=float))
            if tip:
                sp.setToolTip(tip)
            return sp

        dlg = QDialog(self)
        dlg.setWindowTitle("Job estimate")
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        thick = _spin("threadThickness", 3.0, 0.2, 30.0, " mm", 1,
                      "TOTAL leather stack at the seam (all layers)")
        tail = _spin("threadTail", 150.0, 0.0, 1000.0, " mm", 0,
                     "Needle-grip allowance at EACH end of a run")
        usable = _spin("leatherUsable", 75.0, 10.0, 100.0, " %", 0,
                       "Usable portion of the hide — the rest is waste")
        price_l = _spin("priceLeather", 0.0, 0.0, 999.0, " $/sq ft", 2)
        price_t = _spin("priceThread", 0.0, 0.0, 99.0, " $/m", 2)
        form.addRow("Leather stack", thick)
        form.addRow("Needle tail", tail)
        form.addRow("Hide yield", usable)
        form.addRow("Leather price", price_l)
        form.addRow("Thread price", price_t)
        lay.addLayout(form)
        hint = QLabel("Prices are optional — leave at 0 to skip a cost line.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        for key, w in (("threadThickness", thick), ("threadTail", tail),
                       ("leatherUsable", usable),
                       ("priceLeather", price_l), ("priceThread", price_t)):
            s.setValue(key, w.value())
        est = estimate_project(
            self.doc, thickness_mm=thick.value(), tail_mm=tail.value(),
            usable_pct=usable.value(),
            price_per_sqft=price_l.value(), price_thread_per_m=price_t.value())
        self._show_estimate_result(est, usable.value())

    def _show_estimate_result(self, est, usable_pct: float):
        self._build_estimate_dialog(est, usable_pct).exec()

    def _build_estimate_dialog(self, est, usable_pct: float):
        """Render the estimate as a self-sizing two-column dialog (a plain
        message box forces a narrow width and word-wraps the aligned columns)."""
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QGridLayout,
                                       QGroupBox, QLabel, QDialogButtonBox)
        from PySide6.QtGui import QFontDatabase
        from leathercad.estimate import _fmt_len, MM2_PER_SQFT

        dlg = QDialog(self)
        dlg.setWindowTitle("Job estimate")
        root = QVBoxLayout(dlg)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)

        def section(title, rows):
            g = QGroupBox(title)
            grid = QGridLayout(g)
            grid.setColumnStretch(0, 1)
            grid.setColumnMinimumWidth(1, 90)
            grid.setHorizontalSpacing(24)
            for r, (label, value, strong) in enumerate(rows):
                lab = QLabel(label)
                val = QLabel(value)
                val.setFont(mono)
                val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                for w in (lab, val):
                    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
                if strong:
                    for w in (lab, val):
                        f = w.font(); f.setBold(True); w.setFont(f)
                grid.addWidget(lab, r, 0)
                grid.addWidget(val, r, 1)
            root.addWidget(g)

        if est.pieces == 0 and est.holes == 0 and est.cut_mm == 0.0:
            root.addWidget(QLabel("Nothing to estimate yet — draw a cut piece "
                                  "or a seam first."))
        else:
            section("Job", [
                ("Pieces (closed cut)", str(est.pieces), False),
                ("Stitch holes", str(est.holes), False),
                ("Thread needed", "≈ " + _fmt_len(est.thread_mm), False),
            ])
            cutting = [("Cut length", _fmt_len(est.cut_mm), False)]
            if est.score_mm:
                cutting.append(("Score length", _fmt_len(est.score_mm), False))
            if est.engrave_mm:
                cutting.append(("Engrave outline",
                                _fmt_len(est.engrave_mm), False))
            section("Cutting", cutting)
            sqft = est.parts_area_mm2 / MM2_PER_SQFT
            buy = sqft / (max(usable_pct, 1.0) / 100.0)
            material = [
                ("Leather in parts",
                 f"{est.parts_area_mm2 / 100.0:.1f} cm²  ·  {sqft:.2f} sq ft",
                 False),
                (f"Buy (at {usable_pct:g}% hide yield)",
                 f"{buy:.2f} sq ft", False),
            ]
            if est.footprint_mm2 > 0.0:
                material.append(("Layout waste", f"{est.waste_pct:.0f}%", False))
            section("Material", material)
            if est.cost:
                cost = []
                if "leather" in est.cost:
                    cost.append(("Leather", f"${est.cost['leather']:.2f}", False))
                if "thread" in est.cost:
                    cost.append(("Thread", f"${est.cost['thread']:.2f}", False))
                cost.append(("Estimated total",
                             f"${est.cost['total']:.2f}", True))
                section("Cost", cost)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        bb.accepted.connect(dlg.accept)
        root.addWidget(bb)
        return dlg

    def _area_report(self):
        """Ask the usable-hide percentage (remembered), show material usage."""
        s = self._settings()
        usable, ok = QInputDialog.getDouble(
            self, "Area / leather usage",
            "Usable portion of the hide (%) — real cutting wastes the rest:",
            s.value("leatherUsable", 75.0, type=float), 10.0, 100.0, 0)
        if not ok:
            return
        s.setValue("leatherUsable", usable)
        QMessageBox.information(self, "Area / leather usage",
                                self.canvas.area_report(usable))

    def _underlay_place(self):
        fn, _ = QFileDialog.getOpenFileName(
            self, "Place tracing image", "",
            "Images (*.png *.jpg *.jpeg *.bmp *.webp)")
        if not fn:
            return
        if self.canvas.set_underlay(fn):
            self.statusBar().showMessage(
                "Tracing image placed — now View → Tracing image → Calibrate "
                "scale, click two points a known distance apart", 8000)

    def _underlay_calibrate(self):
        if getattr(self.canvas.doc, "underlay", None) is None:
            QMessageBox.information(self, "Tracing image",
                                    "Place a tracing image first.")
            return
        self.canvas.tool = canvas_mod.UNDERLAYCAL
        self.canvas.statusMessage.emit(
            "Calibrate: click the FIRST point of a known distance on the "
            "photo (e.g. one end of a ruler in the shot)")

    def _offset_selected(self):
        if not [it for it in self.canvas.selected_items()
                if hasattr(it, "model")]:
            QMessageBox.information(self, "Offset",
                                   "Select a shape to offset first.")
            return
        from .prompts import ask_length
        dist, ok = ask_length(
            self, "Offset / seam allowance", "Distance", 3.0, -100.0, 100.0, 2,
            hint="Positive = outward (a seam allowance), negative = inward. "
                 "The copy stays what its source was: a guide gives a guide.")
        if ok:
            self.canvas.offset_selected(dist)

    def _array_selected(self):
        from .arraydialog import ArrayDialog
        if not self.canvas.selected_items():
            QMessageBox.information(self, "Array",
                                   "Select something to array first.")
            return
        dlg = ArrayDialog(self, center=self.canvas.selection_center(),
                          size=self.canvas.selection_size(),
                          settings=self._settings())
        if dlg.exec() != ArrayDialog.Accepted:
            return
        mode, p = dlg.result_params()
        if mode == "grid":
            self.canvas.array_grid(p["rows"], p["cols"], p["dx"], p["dy"])
        elif mode == "path":
            if not self.canvas.array_along_path(p["count"], p["spacing"],
                                                p["follow"]):
                QMessageBox.information(
                    self, "Copy along path",
                    "Select the piece(s) to copy AND an open line, curve or "
                    "guide to copy them along.")
        else:
            self.canvas.array_circular(p["count"], p["cx"], p["cy"],
                                       p["total_deg"], p["rotate_items"])

    def _reset_panels(self):
        """Re-dock and show the Properties and Layers panels in their default
        spot (rescues them if closed, floating or dragged off-screen)."""
        for dock in (self.properties_dock, self.layers_dock):
            dock.setFloating(False)
            self.addDockWidget(Qt.RightDockWidgetArea, dock)
            dock.show()
            dock.raise_()

    def _zoom(self, factor):
        self.canvas._zoom = max(0.3, min(40.0, self.canvas._zoom * factor))
        self.canvas._apply_zoom()

    # -- file ops -------------------------------------------------------
    def new_document(self):
        if not self._confirm_discard("starting a new pattern"):
            return
        self._adopt_document(Document(), None)

    def _new_from_template(self, builder):
        if not self._confirm_discard("starting a new pattern"):
            return
        self._adopt_document(builder(), None, fit=True)

    def open_document(self):
        if not self._confirm_discard("opening another file"):
            return
        fn, _ = QFileDialog.getOpenFileName(
            self, "Open", "", "Stitch Hero (*.json *.leathercad.json)")
        if not fn:
            return
        self.open_path(fn)

    def open_path(self, fn: str) -> bool:
        """Open a drawing's file. A file that is in the library -- the
        pattern an entry keeps, or the file that pattern is a copy of --
        is that entry's drawing: saving it keeps it there too."""
        try:
            doc = Document.load(fn)
        except Exception as e:
            QMessageBox.critical(self, "Open failed",
                                 f"Couldn't open {os.path.basename(fn)}:\n{e}")
            self._forget_recent(fn)
            return False
        try:
            item = self.library().drawing_of(fn)
        except OSError:
            item = None
        if item is not None and item.is_pattern(fn):
            # the library's own copy, opened as a file: as if it had been
            # opened from the library
            self._adopt_library_drawing(doc, item)
            return True
        self._adopt_document(doc, fn, fit=True)
        self._add_recent(fn)
        if item is not None:
            self._link_library(item)
            self.statusBar().showMessage(
                f"This drawing is in the library as “{item.title}”: saving "
                "it (Ctrl+S) keeps it there too", 10000)
        return True

    # -- recent files ------------------------------------------------------
    _RECENT_MAX = 8

    def recent_files(self) -> list:
        val = self._settings().value("recentFiles", [])
        if isinstance(val, str):           # QSettings collapses 1-item lists
            val = [val]
        return [p for p in (val or []) if isinstance(p, str)]

    def _save_recents(self, paths) -> None:
        self._settings().setValue("recentFiles", list(paths))
        self._rebuild_recent_menu()

    def _add_recent(self, path: str) -> None:
        path = os.path.abspath(path)
        rec = [p for p in self.recent_files() if p != path]
        rec.insert(0, path)
        self._save_recents(rec[: self._RECENT_MAX])

    def _forget_recent(self, path: str) -> None:
        path = os.path.abspath(path)
        rec = [p for p in self.recent_files() if p != path]
        self._save_recents(rec)

    def _rebuild_recent_menu(self) -> None:
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.clear()
        rec = [p for p in self.recent_files() if os.path.exists(p)]
        if rec != self.recent_files():     # quietly drop deleted files
            self._settings().setValue("recentFiles", rec)
        if not rec:
            empty = self.recent_menu.addAction("(empty)")
            empty.setEnabled(False)
            return
        for p in rec:
            act = self.recent_menu.addAction(os.path.basename(p))
            act.setToolTip(p)
            act.triggered.connect(
                lambda checked=False, fn=p: self._open_recent(fn))
        self.recent_menu.addSeparator()
        self.recent_menu.addAction("Clear menu",
                                   lambda: self._save_recents([]))

    def _open_recent(self, fn: str) -> None:
        if not self._confirm_discard("opening another file"):
            return
        if not os.path.exists(fn):
            QMessageBox.warning(self, "File moved",
                                f"{os.path.basename(fn)} no longer exists.")
            self._forget_recent(fn)
            return
        self.open_path(fn)

    def save_document(self) -> bool:
        """Save the drawing where it is kept: in its file, in its entry in
        the library, or in both. One kept nowhere yet is saved as a file
        (Save As). Returns whether it was saved."""
        had = self._library_title if self._library_id else ""
        item = self.library_entry() if (self._library_id or self.path) \
            else None
        if had and item is None:
            QMessageBox.information(
                self, "Save",
                f"“{had}” is no longer in the library: it was deleted, or "
                "the library is kept in another folder now."
                + ("\n\nThe drawing is saved in its file."
                   if self.path else
                   "\n\nSave the drawing as a file, or put it in the "
                   "library again with File → Add to library."))
        if item is None and not self.path:
            return self.save_document_as()
        if self.path and not self._write_file(self.path):
            return False
        if item is not None and not self.library_keep_drawing(item):
            return False
        self._after_save()
        if item is not None:
            where = f" and in {os.path.basename(self.path)}" \
                if self.path else ""
            self.statusBar().showMessage(
                f"Saved in the library as “{item.title}”{where}"
                + (". Its 1:1 PDF is of the pattern as it was: make it "
                   "again in the library" if item.pdf_outdated else ""),
                10000)
        return True

    def save_document_as(self) -> bool:
        """Save the drawing as a file of its own. A drawing that was a
        library entry's is that file's from now on: the entry keeps the
        pattern as it was last saved there."""
        base = re.sub(r'[\\/:*?"<>|]+', "-",
                      self._pattern_title()).strip(" .") or "untitled"
        fn, _ = QFileDialog.getSaveFileName(
            self, "Save As", base + ".leathercad.json",
            "Stitch Hero (*.json *.leathercad.json)")
        if not fn:
            return False
        if not self._write_file(fn):
            return False
        was = self._library_title if self._library_id else ""
        self.path = fn
        self._link_library(None)
        self._after_save()
        if was:
            self.statusBar().showMessage(
                f"Saved as {os.path.basename(fn)}, a drawing of its own. "
                f"“{was}” in the library stays as it was last saved there",
                10000)
        return True

    def _write_file(self, path: str) -> bool:
        try:
            self.doc.save(path)
        except OSError as e:
            QMessageBox.critical(self, "Save failed",
                                 f"Couldn't save {os.path.basename(path)}:"
                                 f"\n{e}")
            return False
        return True

    def _after_save(self):
        self._unsaved_changes = False
        self._dirty_for_autosave = False
        self.remove_autosave()          # on disk now -> nothing to recover
        if self.path:
            self._add_recent(self.path)
        self._update_title()

    def import_file(self):
        fn, _ = QFileDialog.getOpenFileName(
            self, "Import", "", "Vector drawings (*.svg *.dxf)")
        if not fn:
            return
        self.import_path(fn)

    def import_path(self, fn: str) -> int:
        """Add the shapes from an SVG/DXF into the current document. Stroke
        colours map onto this document's layers, and circles that land on a
        stitch-role layer become real stitch holes."""
        from leathercad.importers import import_file
        from leathercad.shapes import Circle
        from leathercad.holes import LooseHole
        from leathercad.geometry import Vec2
        from leathercad.export import export_color
        color_layers = {lyr.color.lower(): lyr.name
                        for lyr in self.doc.layers}
        for lyr in self.doc.layers:
            # our own SVG writes the stock stitch blue as LightBurn's blue:
            # that colour still means the Stitch layer when it comes back in
            color_layers.setdefault(export_color(lyr.color).lower(), lyr.name)
        try:
            shapes = import_file(fn, color_layers=color_layers)
        except Exception as e:
            QMessageBox.critical(self, "Import failed",
                                 f"Couldn't import {os.path.basename(fn)}:\n{e}")
            return 0
        if not shapes:
            QMessageBox.information(
                self, "Nothing imported",
                "No usable outlines were found in that file.")
            return 0
        stitch_layers = {lyr.name for lyr in self.doc.layers
                         if getattr(lyr, "role", "") == "stitch"}
        n_holes = 0
        n_shapes = 0
        for sh in shapes:
            if isinstance(sh, Circle) and sh.layer in stitch_layers:
                c = sh.transform.apply(Vec2(0.0, 0.0))
                self.doc.holes.append(LooseHole(point=Vec2(c.x, c.y),
                                                hole_diameter=2.0 * sh.rx))
                n_holes += 1
            else:
                self.doc.add_shape(sh)
                n_shapes += 1
        self._busy(self.canvas.rebuild)
        self.canvas.fit_to_content()
        self.commit()
        msg = f"Imported {n_shapes} shape(s)"
        if n_holes:
            msg += f" + {n_holes} stitch hole(s) (classified by colour)"
        msg += (f" from {os.path.basename(fn)} — stitching is off; enable it "
                "per piece in Properties")
        self.statusBar().showMessage(msg, 7000)
        return n_shapes + n_holes

    def _export_options(self, title, svg=False):
        """What to export: everything or the selection; outlines, stitch
        holes, lettering -- and for an SVG, how it is grouped. Returns
        (selection_ids or None, include set, grouping) or None; grouping is
        "part" / "layer" for an SVG, None otherwise."""
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QCheckBox,
                                       QDialogButtonBox, QLabel, QRadioButton)
        s = self._settings()
        sel = self.canvas.selected_items()
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("Export:"))
        only_sel = QCheckBox(f"Selection only ({len(sel)} selected)")
        only_sel.setEnabled(bool(sel))
        only_sel.setChecked(bool(sel) and s.value("expSelOnly", False, type=bool))
        boxes = {}
        for key, label, default in (("outlines", "Outlines (cut / score)", True),
                                    ("holes", "Stitch holes", True),
                                    ("text", "Lettering", True)):
            cb = QCheckBox(label)
            cb.setChecked(s.value("exp_" + key, default, type=bool))
            boxes[key] = cb
            lay.addWidget(cb)
        lay.addWidget(only_sel)
        by_part = by_layer = None
        if svg:
            # LightBurn makes a group of each group in the file: per piece
            # every piece arrives with its own holes; per layer it arrives as
            # one group of every hole and one of every outline
            lay.addWidget(QLabel("Group the file:"))
            by_part = QRadioButton("By piece — each piece with its own holes "
                                   "(best for LightBurn)")
            by_part.setToolTip(
                "One group per piece: its holes, then its outline. Pieces you "
                "grouped (Ctrl+G) stay one group.\nLightBurn still puts the "
                "holes on its blue layer C01 and the outlines on red C02, so "
                "the holes are cut first.")
            by_layer = QRadioButton("By layer — holes, score, outline as named "
                                    "layers (Inkscape)")
            by_layer.setToolTip(
                "One named layer per layer: holes, then score / engrave, then "
                "outline.\nLightBurn imports each as one big group.")
            if s.value("expSvgGroup", "part", type=str) == "layer":
                by_layer.setChecked(True)
            else:
                by_part.setChecked(True)
            lay.addWidget(by_part)
            lay.addWidget(by_layer)
        note = QLabel("Arcs and curves export as true arcs / curves; with "
                      "kerf compensation on, as compensated polylines.")
        note.setWordWrap(True)
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.Accepted:
            return None
        include = {k for k, cb in boxes.items() if cb.isChecked()}
        for k, cb in boxes.items():
            s.setValue("exp_" + k, cb.isChecked())
        s.setValue("expSelOnly", only_sel.isChecked())
        grouping = None
        if svg:
            grouping = "layer" if by_layer.isChecked() else "part"
            s.setValue("expSvgGroup", grouping)
        selection = None
        if only_sel.isChecked():
            selection = set()
            for it in sel:
                m = self.canvas._item_model(it)
                for attr in ("shape_id", "text_id", "line_id", "hole_id"):
                    if hasattr(m, attr):
                        selection.add(getattr(m, attr))
        return selection, include, grouping

    def export_svg(self):
        opts = self._export_options("Export SVG", svg=True)
        if opts is None:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Export SVG", "pattern.svg",
                                            "SVG (*.svg)")
        if not fn:
            return
        self._busy(lambda: export.export_svg(self.doc, fn, selection=opts[0],
                                             include=opts[1], group=opts[2]))
        self.statusBar().showMessage(f"Exported {os.path.basename(fn)}", 4000)

    def _busy(self, fn):
        """Run ``fn`` under a wait cursor (an export of a big file takes a
        few seconds; the window used to just freeze)."""
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            return fn()
        finally:
            QApplication.restoreOverrideCursor()

    def export_dxf(self):
        opts = self._export_options("Export DXF")
        if opts is None:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Export DXF", "pattern.dxf",
                                            "DXF (*.dxf)")
        if not fn:
            return
        self._busy(lambda: export.export_dxf(self.doc, fn, selection=opts[0],
                                             include=opts[1]))
        self.statusBar().showMessage(f"Exported {os.path.basename(fn)}", 4000)

    # paper sizes offered for a 1:1 PDF (name, width, height in mm)
    _PAPER = (("A4 (210 × 297 mm)", 210.0, 297.0),
              ("US Letter (8.5 × 11 in)", 215.9, 279.4),
              ("US Legal (8.5 × 14 in)", 215.9, 355.6),
              ("A3 (297 × 420 mm)", 297.0, 420.0),
              ("Tabloid (11 × 17 in)", 279.4, 431.8),
              ("A2 (420 × 594 mm)", 420.0, 594.0),
              ("A1 (594 × 841 mm)", 594.0, 841.0),
              ("A0 (841 × 1189 mm)", 841.0, 1189.0),
              ("Custom size", 0.0, 0.0))

    def _pattern_title(self) -> str:
        """The pattern's name for a print: the file's name, else the name
        of the library entry it is, else the drawing's own name."""
        if self.path:
            base = os.path.basename(self.path)
            if base.lower().endswith(".leathercad.json"):
                return base[:-len(".leathercad.json")]
            return os.path.splitext(base)[0]
        if self._library_id and self._library_title:
            return self._library_title
        name = (getattr(self.doc, "name", "") or "").strip()
        return "" if name in ("", "Untitled") else name

    def _print_options(self, title: str, *, paper: bool = True, doc=None,
                       name: Optional[str] = None, library: bool = False):
        """The 1:1 print / PDF options, remembered: paper (PDF only -- the
        print dialog picks it when printing), nested or as drawn, the gap
        between pieces, turning, the details page, and the header and
        footer text. Returns a PrintOptions, or None if cancelled.

        They are for the open drawing, unless another ``doc`` is given
        (with the ``name`` to print on it). With ``library``, the box that
        keeps a copy of the PDF in the library is offered, and what it was
        left at comes back as ``file_in_library``."""
        doc = self.doc if doc is None else doc
        from PySide6.QtWidgets import (QDialog, QVBoxLayout, QFormLayout,
                                       QComboBox, QRadioButton, QCheckBox,
                                       QLineEdit, QDialogButtonBox, QLabel,
                                       QGroupBox)
        from .prompts import length_spin
        from .printing import PrintOptions
        s = self._settings()
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        lay = QVBoxLayout(dlg)

        size = orient = cw = ch = None
        if paper:
            box = QGroupBox("Paper")
            form = QFormLayout(box)
            size = QComboBox()
            # not ``name``: that's the name to print, and a loop by that
            # name left it the last paper's -- every PDF was "Custom size"
            for paper_name, _w, _h in self._PAPER:
                size.addItem(paper_name)
            size.setCurrentIndex(min(len(self._PAPER) - 1,
                                     max(0, s.value("pdfPaper", 0, type=int))))
            orient = QComboBox()
            orient.addItems(["Portrait", "Landscape"])
            orient.setCurrentIndex(1 if s.value("pdfLandscape", False, type=bool)
                                   else 0)
            cw = length_spin(50.0, 5000.0, 1, s.value("pdfCustomW", 610.0, type=float))
            ch = length_spin(50.0, 20000.0, 1, s.value("pdfCustomH", 914.0, type=float))
            form.addRow("Size", size)
            form.addRow("Orientation", orient)
            form.addRow("Custom width", cw)
            form.addRow("Custom height", ch)

            def custom_shown(i):
                on = self._PAPER[i][1] <= 0
                cw.setEnabled(on)
                ch.setEnabled(on)
            size.currentIndexChanged.connect(custom_shown)
            custom_shown(size.currentIndex())
            lay.addWidget(box)

        box = QGroupBox("Layout")
        form = QFormLayout(box)
        nested = QRadioButton("Nested: the pieces packed onto as few pages as "
                              "they'll go")
        drawn = QRadioButton("As drawn: the drawing as it's laid out, tiled "
                             "across pages")
        (drawn if s.value("pdfLayout", "nested", type=str) == "drawn"
         else nested).setChecked(True)
        gap = length_spin(0.0, 100.0, 1, s.value("pdfGap", 8.0, type=float))
        gap.setToolTip("The least space left between neighbouring pieces, "
                       "outline to outline -- on the pages, and in the "
                       "details page's cutting layout")
        rot = QCheckBox("Turn pieces 90° where that saves paper")
        rot.setChecked(s.value("pdfRotate", True, type=bool))
        rot.setToolTip("Turn off if every piece must keep its direction")
        form.addRow(nested)
        form.addRow(drawn)
        form.addRow("Space between pieces", gap)
        form.addRow("", rot)

        def nested_only(on):
            # the gap is the cutting layout's too, on the details page
            gap.setEnabled(on or (details is not None
                                  and details.isChecked()))
            rot.setEnabled(on)
        details = None
        nested.toggled.connect(nested_only)
        nested_only(nested.isChecked())
        lay.addWidget(box)

        box = QGroupBox("Header, footer and first page")
        form = QFormLayout(box)
        name = QLineEdit(self._pattern_title() if name is None else name)
        name.setPlaceholderText("Pattern")
        designer = QLineEdit(s.value("pdfDesigner", "", type=str))
        designer.setPlaceholderText("Your name or shop")
        note = QLineEdit(s.value("pdfNote", "", type=str))
        note.setPlaceholderText("e.g. © 2026 Your Shop · for personal use only")
        details = QCheckBox("Details page first: pieces to cut, stitch holes and "
                            "spacing, leather needed, a cutting layout, scale "
                            "check")
        details.setChecked(s.value("pdfDetails", True, type=bool))
        from leathercad.nesting import drawn_sheet
        cut = QComboBox()
        cut.addItem("Best fit: the smallest piece of leather", "best")
        cut.addItem("As laid out with Nest on sheet", "drawn")
        has_sheet = drawn_sheet(doc) is not None
        if not has_sheet:
            cut.model().item(1).setEnabled(False)
        cut.setCurrentIndex(1 if has_sheet and s.value(
            "pdfCutLayout", "best", type=str) == "drawn" else 0)
        cut.setToolTip(
            "Best fit: the pieces are laid out afresh for the details page, "
            "on the smallest piece of leather they fit on, the edge margin "
            "round them and the space between pieces between them. As laid "
            "out: the sheet Nest on sheet drew on your drawing, just as it "
            "is" + ("" if has_sheet else " (there's none on the drawing "
                                         "yet)") + ".")
        edge = length_spin(0.0, 100.0, 1, s.value(
            "pdfEdgeMargin", s.value("nestMargin", 5.0, type=float),
            type=float))
        edge.setToolTip("Clear leather left round the pieces, to the edge of "
                        "the piece they're cut from")
        form.addRow("Pattern name", name)
        form.addRow("Designer", designer)
        form.addRow("Footer note", note)
        form.addRow(details)
        form.addRow("Cutting layout", cut)
        form.addRow("Edge margin", edge)

        def layout_shown(*_a):
            on = details.isChecked()
            cut.setEnabled(on)
            edge.setEnabled(on and cut.currentData() == "best")
            nested_only(nested.isChecked())
        details.toggled.connect(layout_shown)
        cut.currentIndexChanged.connect(layout_shown)
        layout_shown()
        lay.addWidget(box)

        keep = None
        if library:
            entry = self.library_entry()
            keep = QCheckBox(
                f"Keep a copy in the library, with “{entry.title}”"
                if entry is not None else
                "Keep a copy in the library (this pattern is added to it)")
            keep.setToolTip(
                "The library (File → Library of finished pieces) keeps the "
                "things you've made: a picture of each, your notes, and "
                "the pattern and 1:1 PDF it was made from."
                + ("\n\nThis drawing and its PDF take the place of the "
                   "ones kept with the piece. Those are moved to “earlier” "
                   "in the piece's folder, unless they were put there "
                   "today." if entry is not None else ""))
            keep.setChecked(entry is not None
                            or s.value("pdfToLibrary", False, type=bool))
            lay.addWidget(keep)

        hint = QLabel("A piece that fits on a page is printed whole on one "
                      "page; a bigger one is tiled across pages that overlap "
                      "so they can be taped. Your drawing isn't changed.")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.Accepted:
            return None

        o = PrintOptions(nested=nested.isChecked(), spacing=gap.value(),
                         allow_rotate=rot.isChecked(),
                         title=name.text().strip(),
                         designer=designer.text().strip(),
                         note=note.text().strip(),
                         details=details.isChecked(),
                         usable_pct=s.value("leatherUsable", 75.0, type=float),
                         cut_layout=cut.currentData(),
                         edge_margin=edge.value())
        if paper:
            i = size.currentIndex()
            _n, w, h = self._PAPER[i]
            if w <= 0:
                w, h = cw.value(), ch.value()
            if orient.currentIndex() == 1:
                w, h = max(w, h), min(w, h)
            else:
                w, h = min(w, h), max(w, h)
            o.page_w, o.page_h = w, h
            s.setValue("pdfPaper", i)
            s.setValue("pdfLandscape", orient.currentIndex() == 1)
            s.setValue("pdfCustomW", cw.value())
            s.setValue("pdfCustomH", ch.value())
        s.setValue("pdfLayout", "nested" if o.nested else "drawn")
        s.setValue("pdfGap", o.spacing)
        s.setValue("pdfCutLayout", o.cut_layout)
        s.setValue("pdfEdgeMargin", o.edge_margin)
        s.setValue("pdfRotate", o.allow_rotate)
        s.setValue("pdfDesigner", o.designer)
        s.setValue("pdfNote", o.note)
        s.setValue("pdfDetails", o.details)
        o.file_in_library = keep is not None and keep.isChecked()
        if keep is not None and self.library_entry() is None:
            s.setValue("pdfToLibrary", o.file_in_library)
        return o

    def export_pdf(self):
        from .printing import export_pdf
        opts = self._print_options("Export PDF (1:1)", library=True)
        if opts is None:
            return
        base = re.sub(r'[\\/:*?"<>|]+', "-", opts.title).strip() or "pattern"
        fn, _ = QFileDialog.getSaveFileName(self, "Export PDF (1:1)",
                                            base + ".pdf", "PDF (*.pdf)")
        if not fn:
            return
        plan = self._busy(lambda: export_pdf(self.doc, fn, opts))
        msg = (f"Exported {os.path.basename(fn)} — {len(plan.pages)} "
               f"page{'s' if len(plan.pages) != 1 else ''}, 1:1 scale")
        if opts.nested:
            msg += (f"; pieces nested {_units.fmt(opts.spacing)} apart on "
                    f"{plan.pattern_pages} pattern page"
                    f"{'s' if plan.pattern_pages != 1 else ''} "
                    f"({plan.drawn_pages} as drawn)")
        if opts.file_in_library:
            kept = self._file_pdf_in_library(fn, opts.title)
            if kept is not None:
                msg += f". A copy is in the library with “{kept.title}”"
        self.statusBar().showMessage(msg, 10000)

    # -- the library of finished pieces ------------------------------------
    def library(self):
        """The library of finished pieces (see ``leathercad.library``)."""
        from leathercad.library import Library
        from .librarywindow import library_folder
        return Library(library_folder(self._settings()))

    def library_entry(self):
        """The library's entry the open drawing is, if any: the one it was
        put in or opened from, else the one whose pattern is a copy of
        this drawing's file. Saving the drawing keeps it there."""
        lib = self.library()
        if self._library_id:
            item = lib.find(self._library_id)
            if item is not None:
                if item.title != self._library_title:
                    self._library_title = item.title   # renamed since
                    self._update_title()
                return item
            self._lost_entry()                 # deleted since
        if self.path:
            item = lib.drawing_of(self.path)
            if item is not None:
                self._link_library(item)
            return item
        return None

    def _link_library(self, item) -> None:
        """The drawing is ``item``'s from now on: saving it keeps it in
        that entry of the library (None: it is no entry's)."""
        self._library_id = item.id if item is not None else None
        self._library_title = item.title if item is not None else ""
        self._update_title()

    def _lost_entry(self) -> None:
        """The drawing's entry is gone from the library (deleted, or the
        library is kept elsewhere now): the drawing is no entry's -- and
        if it has no file either, it is saved nowhere."""
        self._library_id = None
        self._library_title = ""
        if not self.path:
            self._unsaved_changes = True
        self._update_title()

    def library_renamed(self, item) -> None:
        """The library window gave an entry another name."""
        if item.id == self._library_id and item.title != self._library_title:
            self._library_title = item.title
            self._update_title()

    def library_deleted(self, item_id: str) -> None:
        """The library window deleted an entry."""
        if item_id and item_id == self._library_id:
            title = self._library_title
            self._lost_entry()
            self.statusBar().showMessage(
                f"“{title}” was deleted from the library. The drawing is "
                "still open here" + ("" if self.path else ", not saved "
                                     "anywhere now"), 10000)

    def library_moved(self) -> None:
        """The library is kept in another folder now: is the drawing's
        entry still in it?"""
        if self._library_id:
            try:
                self.library_entry()
            except OSError:
                pass

    def _library_changed(self, item=None) -> None:
        """Show the library window, if it is open, what was just changed:
        on ``item``, if one is given, else on the entry it shows."""
        win = getattr(self, "_library_win", None)
        try:
            if win is not None and win.isVisible():
                win.reload(select=item.id if item is not None else None)
        except RuntimeError:                   # closed and freed
            pass

    def show_library(self, select: Optional[str] = None):
        """Open the library window (or bring it forward), on the entry
        with the id ``select`` if one is given."""
        from .librarywindow import LibraryWindow
        win = getattr(self, "_library_win", None)
        try:
            if win is not None and not win.isVisible():
                win = None                     # closed: on its way out
        except RuntimeError:                   # closed and freed
            win = None
        if win is None:
            win = LibraryWindow(self, settings=self._settings(), host=self,
                                select=select)
            win.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self._library_win = win            # keep a ref so it isn't GC'd
        else:
            win.reload(select=select)
        if win.isMinimized():
            win.showNormal()
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def _close_library(self) -> None:
        win = getattr(self, "_library_win", None)
        self._library_win = None
        try:
            if win is not None:
                win.close()
        except RuntimeError:                   # closed and freed already
            pass

    def add_to_library(self):
        """Put the open drawing in the library as a new entry, with a copy
        of the pattern as it stands -- or, if it has an entry, show it."""
        item = self.library_entry()
        fresh = item is None
        if fresh:
            try:
                item = self.library().add(self._pattern_title() or "Untitled")
                self.library_keep_drawing(item)
            except OSError as e:
                QMessageBox.critical(self, "Add to library",
                                     f"Couldn't add it to the library:\n{e}")
                return None
        win = self.show_library(select=item.id)
        if fresh:
            win.ed_title.setFocus()
            win.ed_title.selectAll()
            self.statusBar().showMessage(
                f"Added to the library as “{item.title}”: give it a "
                "picture and your notes", 8000)
        return item

    def library_keep_drawing(self, item) -> bool:
        """Keep a copy of the open drawing, as it stands, as the pattern
        of a library entry. The drawing is that entry's from now on:
        saving it keeps it there. (A drawing with no file of its own is
        saved by this.)"""
        import filecmp
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".leathercad.json")
        os.close(fd)
        try:
            self.doc.save(tmp)
            origin = self.path or ""
            if not origin and item.source:
                # the entry was put in from a file. While that file holds
                # what is kept now, it is still this drawing; once they
                # differ it is an old copy, and opening it must not bring
                # its drawing back over the entry's
                try:
                    if filecmp.cmp(item.source, tmp, shallow=False):
                        origin = item.source
                except OSError:
                    pass
            item.attach_pattern(tmp, origin=origin)
        except OSError as e:
            QMessageBox.critical(self, "Library",
                                 f"Couldn't keep the pattern:\n{e}")
            return False
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        self._link_library(item)
        if not self.path:
            self._after_save()             # the entry is where it's kept
        self._library_changed()
        return True

    def library_open_pattern(self, item) -> bool:
        """Open a library entry's pattern in the main window, as that
        entry's drawing: saving it (Ctrl+S) keeps the changes in the
        entry. Open already, it is only brought forward."""
        path = item.pattern_path
        if path is None or not path.is_file():
            QMessageBox.information(self, "Library",
                                    f"“{item.title}” has no pattern kept.")
            return False
        if self._library_id == item.id:
            self.raise_()
            self.activateWindow()
            self.statusBar().showMessage(
                f"“{item.title}” is open already", 6000)
            return True
        if not self._confirm_discard("opening a pattern from the library"):
            return False
        doc = self._load_library_pattern(item)
        if doc is None:
            return False
        self._adopt_library_drawing(doc, item)
        self.raise_()
        self.activateWindow()
        return True

    def library_open_copy(self, item) -> bool:
        """Open a copy of a library entry's pattern as a new, untitled
        drawing -- to start another piece from it. The entry keeps its
        own as it is."""
        path = item.pattern_path
        if path is None or not path.is_file():
            QMessageBox.information(self, "Library",
                                    f"“{item.title}” has no pattern kept.")
            return False
        if not self._confirm_discard("opening a pattern from the library"):
            return False
        doc = self._load_library_pattern(item)
        if doc is None:
            return False
        self._adopt_document(doc, None, fit=True)
        self.raise_()
        self.activateWindow()
        self.statusBar().showMessage(
            f"Opened a copy of “{item.title}” as a new drawing. The "
            "library's own stays as it is", 10000)
        return True

    def _load_library_pattern(self, item) -> Optional[Document]:
        path = item.pattern_path
        try:
            doc = Document.load(str(path))
        except Exception as e:
            QMessageBox.critical(self, "Open failed",
                                 f"Couldn't open {path.name}:\n{e}")
            return None
        if (getattr(doc, "name", "") or "").strip() in ("", "Untitled"):
            doc.name = item.title              # what a print of it is called
        return doc

    def _adopt_library_drawing(self, doc: Document, item) -> None:
        """Show a library entry's pattern as that entry's drawing."""
        if (getattr(doc, "name", "") or "").strip() in ("", "Untitled"):
            doc.name = item.title
        self._adopt_document(doc, None, fit=True)
        self._link_library(item)
        self.statusBar().showMessage(
            f"Opened “{item.title}” from the library. Saving it (Ctrl+S) "
            "keeps your changes there", 10000)
        self._library_changed()

    def library_keep_view(self, img, ask=None):
        """Keep a picture from the 3D assembly preview with the drawing's
        entry in the library, beside the photographs of the piece. A
        drawing that isn't in the library is put in it first -- if
        ``ask(name)`` agrees, when given. Returns the entry, or None."""
        import tempfile
        from leathercad.library import VIEW_NAME
        item = self.library_entry()
        if item is None:
            name = self._pattern_title() or "Untitled"
            if ask is not None and not ask(name):
                return None
            try:
                item = self.library().add(name)
            except OSError as e:
                QMessageBox.critical(self, "Library",
                                     f"Couldn't add it to the library:\n{e}")
                return None
            if not self.library_keep_drawing(item):
                return None
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            if img is None or not img.save(tmp, "PNG"):
                raise OSError("the picture couldn't be written")
            item.add_photo(tmp, name=VIEW_NAME, view=True)
        except (OSError, ValueError) as e:
            QMessageBox.critical(self, "Library",
                                 f"Couldn't keep the picture:\n{e}")
            return None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        self._library_changed(item)
        self.statusBar().showMessage(
            f"A picture of the 3D view is kept with “{item.title}” in the "
            "library", 8000)
        return item

    def library_make_pdf(self, item) -> bool:
        """Make the 1:1 PDF of a library entry's own pattern, and keep it
        with the entry."""
        import tempfile
        from .printing import export_pdf
        path = item.pattern_path
        if path is None or not path.is_file():
            return False
        if self._library_id == item.id and self._unsaved_changes \
                and self.isVisible():
            # the piece's own drawing is open, changed: the PDF is made of
            # what is saved, so offer to save the changes first
            ans = QMessageBox.question(
                self, "Make 1:1 PDF",
                f"“{item.title}” has changes in the main window that "
                "aren't saved.\n\nSave them first, so that the PDF has "
                "them?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Ignore
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Save)
            if ans == QMessageBox.StandardButton.Cancel:
                return False
            if ans == QMessageBox.StandardButton.Save \
                    and not self.save_document():
                return False
            item = self.library().find(item.id) or item
            path = item.pattern_path
        try:
            doc = Document.load(str(path))
        except Exception as e:
            QMessageBox.critical(self, "Make 1:1 PDF",
                                 f"Couldn't read {path.name}:\n{e}")
            return False
        opts = self._print_options("Make 1:1 PDF", doc=doc, name=item.title)
        if opts is None:
            return False
        fd, tmp = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        try:
            self._busy(lambda: export_pdf(doc, tmp, opts))
            item.attach_pdf(tmp)
        except OSError as e:
            QMessageBox.critical(self, "Make 1:1 PDF",
                                 f"Couldn't keep the PDF:\n{e}")
            return False
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        self._library_changed(item)
        return True

    def _file_pdf_in_library(self, pdf: str, title: str = ""):
        """Keep a copy of a PDF just made of the open drawing with its
        entry in the library, making the entry if there is none -- and
        the drawing as it stands with it, so that the entry's pattern and
        its PDF are of the same thing. (What they replace isn't lost:
        see ``Item._set_aside``.) Returns the entry, or None if it
        couldn't be done."""
        try:
            item = self.library_entry()
            if item is None:
                item = self.library().add(
                    title or self._pattern_title() or "Untitled")
            if not self.library_keep_drawing(item):
                return None
            item.attach_pdf(pdf)
        except OSError as e:
            QMessageBox.warning(self, "Library",
                                "The PDF was exported, but a copy couldn't "
                                f"be kept in the library:\n{e}")
            return None
        self._library_changed(item)
        return item

    def print_pattern(self):
        from PySide6.QtPrintSupport import QPrinter, QPrintDialog
        from PySide6.QtGui import QPageSize, QPageLayout
        from PySide6.QtCore import QMarginsF
        from .printing import render
        opts = self._print_options("Print pattern (1:1)", paper=False)
        if opts is None:
            return
        printer = QPrinter(QPrinter.HighResolution)
        printer.setPageSize(QPageSize(QPageSize.A4))
        printer.setPageMargins(QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)
        dlg = QPrintDialog(printer, self)
        dlg.setWindowTitle("Print pattern (1:1)")
        if dlg.exec() != QPrintDialog.Accepted:
            return
        layout = printer.pageLayout().fullRect(QPageLayout.Unit.Millimeter)
        opts.page_w, opts.page_h = layout.width(), layout.height()
        plan = self._busy(lambda: render(printer, self.doc, opts))
        self.statusBar().showMessage(
            f"Sent {len(plan.pages)} page{'s' if len(plan.pages) != 1 else ''}"
            " to the printer at 1:1 scale", 6000)

    def _update_title(self):
        """The title bar: what the drawing is kept as -- its file, its
        entry in the library, or both -- with a dot while it has changes
        that aren't saved."""
        entry = getattr(self, "_library_title", "") \
            if getattr(self, "_library_id", None) else ""
        if self.path:
            name = os.path.basename(self.path)
            if entry:
                name += " (also in the library)"
        elif entry:
            name = f"{entry} (in the library)"
        else:
            name = "Untitled"
        mark = "• " if getattr(self, "_unsaved_changes", False) else ""
        self.setWindowTitle(f"Stitch Hero — {mark}{name}")
