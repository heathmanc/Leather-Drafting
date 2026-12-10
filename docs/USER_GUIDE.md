# Stitch Hero — User Guide

*A CAD program for laser-cut leather patterns with pricking-iron-accurate stitch holes.*

![The app](app.png)

---

## Contents

1. [Why this program exists](#1-why-this-program-exists)
2. [Installing and launching](#2-installing-and-launching)
3. [The workspace](#3-the-workspace)
4. [Quick start — a pattern in five minutes](#4-quick-start--a-pattern-in-five-minutes)
5. [Drawing tools](#5-drawing-tools)
6. [Selecting and editing](#6-selecting-and-editing)
7. [Stitching — the deep dive](#7-stitching--the-deep-dive)
8. [Precision drawing: snapping and guides](#8-precision-drawing-snapping-and-guides)
9. [Modify tools: trim, break, weld, offset, array](#9-modify-tools-trim-break-weld-offset-array)
10. [Measure, dimensions and text](#10-measure-dimensions-and-text)
11. [Layers](#11-layers)
12. [Saving, exporting and cutting](#12-saving-exporting-and-cutting)
13. [Printing at 1:1](#13-printing-at-11)
14. [The library of finished pieces](#14-the-library-of-finished-pieces)
15. [Tutorial 1 — a stitched card holder](#15-tutorial-1--a-stitched-card-holder)
16. [Tutorial 2 — a curved key fob with the pen tool](#16-tutorial-2--a-curved-key-fob-with-the-pen-tool)
17. [Tutorial 3 — two pieces sharing one seam](#17-tutorial-3--two-pieces-sharing-one-seam)
18. [Keyboard shortcuts](#18-keyboard-shortcuts)
19. [Troubleshooting & FAQ](#19-troubleshooting--faq)
20. [Glossary](#20-glossary)

---

## 1. Why this program exists

Most drawing programs place stitch holes at a fixed distance **along the
contour** (arc length). On a curve, the straight-line gap between neighbouring
holes then comes out *shorter* than the spacing you asked for — so the holes
never line up with a physical pricking iron, whose teeth are a rigid,
fixed straight-line distance apart.

Stitch Hero instead does **chord marching**: from each hole it finds the
next point along the path whose *straight-line* distance is exactly your
iron's pitch. That reproduces what an iron physically does as you walk it
around a curve. It also does what leatherworkers do by hand: nudge the
effective pitch a few percent so a whole number of holes lands cleanly on
every corner and both ends of a seam.

Everything else — shapes, layers, export — exists to serve that.

Units are **millimetres** everywhere. 1 unit = 1 mm, on screen and in every
export.

---

## 2. Installing and launching

Most people download Stitch Hero from **[stitch-hero.com](https://stitch-hero.com)**:
an installer for Windows, a `.dmg` for a Mac (Apple Silicon or Intel). No
Python needed.

* **Windows** — run the installer. If a blue *Windows protected your PC*
  box appears, click **More info**, then **Run anyway**: it appears because
  Stitch Hero is new, not because anything is wrong.
* **Mac** — open the `.dmg` and drag Stitch Hero into Applications. The app
  is unsigned, so the first time you open it macOS says it can't check it:
  open **System Settings → Privacy & Security**, scroll down and click
  **Open Anyway** beside Stitch Hero. (On macOS 14 and earlier, right-click
  the app → **Open** does the same.) You do this once.

To run it from its source instead, you need Python 3.9+ and PySide6.

```bash
git clone https://github.com/heathmanc/leather-drafting.git
cd leather-drafting
pip install -e ".[gui]"
```

Launch either way:

```bash
stitch-hero               # installed command
python -m leathercad_app  # or directly from the repo
```

Run the test suite any time with `python -m pytest` — everything in this
guide is covered by it.

### Sharing the app with family & friends

Recipients don't need Python. Build a double-clickable app once and send it:

```bash
cd packaging
./build_macos.sh        # macOS  -> dist/Stitch Hero.app
build_windows.bat       # Windows -> dist\Stitch Hero\Stitch Hero.exe
./build_linux.sh        # Linux  -> dist/Stitch Hero/Stitch Hero
```

Zip the result and send it. Each script finishes by launching the freshly
built app in a self-check (`--smoke`) so a broken build never ships silently.
The user guide travels inside the app (Help → User guide still works).

> macOS note: the app is unsigned, so its first launch needs the
> **Open Anyway** step above (once). Builds must be made *on* the platform
> they target — build the Mac app on a Mac, the Windows exe on Windows.

### Staying up to date

New versions come out most weeks. A few seconds after Stitch Hero opens, at
most once a day, it looks at **stitch-hero.com** to see whether a newer one
is out. If one is, a strip above the drawing says so, with **What's new**,
**Download** and **Not now**. *Not now* puts that version off; a newer one is
said again. **Help → Check for updates now** looks straight away and says
the answer either way.

The look sends nothing about you: it asks for one small file, saying only
which version of Stitch Hero is asking.
**Help → Tell me when a new version is out** turns the daily look off
(Check for updates now still works).

The first time a newer version opens, it says what's new in it; **Help →
What's new in this version** shows that again.

### Getting help, reporting a problem

The **Stitch Hero group** on Facebook has the tutorials, answers and
new-version news, and it's where problems are tracked and ideas gathered.

* **Help → Join the Stitch Hero group** opens it.
* **Help → Report a problem…** writes the post for you, with the version of
  Stitch Hero and of Windows or macOS already in it. Fill in what you did
  and what happened, click **Copy and open the group**, then make a new
  post there and paste. Add a screenshot if you can.
* **Help → Suggest a feature…** does the same for an idea.

---

## 3. The workspace

* **Units** — everything is stored in millimetres, and shown in millimetres
  unless you choose **View → Units → Inches**. Then the rulers, status bar,
  measure tool, dimensions, readouts and every length field show inches
  (to a thousandth), the grid offers 1/32"–1" steps, and a number you type
  into a field is inches — `3/8` is three-eighths of an inch. Type `10mm`
  (or `2cm`) to enter millimetres regardless. Pitch presets stay on the
  standard mm / SPI ladder because that's how irons are sold.
* **Canvas** (centre) — your drawing. The grid is in mm; the origin is marked.
  * **Zoom**: mouse wheel — zooms **about the cursor** (the point under your
    mouse stays put, Fusion-style). **Pan**: drag with the middle mouse
    button. The canvas is effectively infinite; the grid coarsens as you zoom
    out so it stays readable.
  * **Fit to content**: `F` (or View → Fit to content).
  * **Rulers** — mm rulers frame the canvas (View → Rulers to toggle), with a
    marker tracking your cursor. **Drag out of a ruler** onto the canvas to
    drop a **guide**: the top ruler drops a horizontal guide, the left ruler a
    vertical one. Guides are ordinary construction lines — snappable along
    their whole length, never cut or exported, delete like any shape.
* **Tool palette** (left, draggable/pinnable) — drawing and modify tools.
  Related tools are grouped into **fan-out buttons**: *Rectangles*,
  *Circles & ellipse* and *Arcs*. Click the button for its current variant, or
  the small **▸ arrow** to pick another variant — the button remembers your
  choice. Every variant keeps its own keyboard shortcut.
* **Actions toolbar** (top) — Undo/Redo, Duplicate, Delete, Group, Ungroup,
  Fit, the **W** and **H** boxes (the selection's size: type one to resize
  it, §6) with the **resize-from** picker before them and the **aspect
  lock** chain button between them, the **Nodes**
  and **Grid** snap toggles, **Perfect fit** (grips snap
  to sizes where every stitch gap is exactly the pitch, §7), the grid size,
  and the **line** width spinner (on-screen stroke width, 0.3–8 px).
* **Properties panel** (right, `Ctrl+1`) — everything about the selected item:
  position, size, rotation, mirror, layer, opacity, and the whole stitching
  section. Closed it? View → Properties panel, or View → Reset panels.
* **Layers panel** (right, `Ctrl+2`) — colour → laser-job mapping, visibility
  checkboxes, layer roles.
* **Parts library** (right, `Ctrl+3`) — *your* reusable pieces, kept across
  all documents: select shapes (with any lettering, drawn seams and loose
  holes) → **Save selection…**, then
  double-click a part in any project to place it at the view centre (fresh
  copies every time). It also comes preloaded with **built-in size templates**,
  organised into categories — **US / Euro / UK currency**, **US coins** (round,
  by mint diameter), **Cards** (ID-1 credit / bank + business card),
  **Passports** (ID-3), and **Apple devices** (iPhone, iPad, AirPods, AirTag).
  Each is an exact-size outline with its dimensions engraved inside and
  **grouped to the outline** (they move as one), so you can build a wallet slot,
  coin pocket or device sleeve around a real reference. Built-ins can't be
  deleted.
* **Status bar** (bottom) — cursor position in mm, live measurements and tool
  hints, and the total hole count.
* **Dark theme** — View → **Dark theme** switches the whole app (panels,
  canvas, rulers, tool icons) to a dark look; remembered between sessions.

---

## 4. Quick start — a pattern in five minutes

Don't want to start from nothing? **File → New from template** opens a
complete starter pattern — **Card holder**, **Belt** (with buckle slot, fold
line and sizing holes), **Key fob**, or the **Slim card holder** — matching
the tutorials in this guide. Adapt and Save As.

The **Slim card holder** is a practical, flat, front-pocket card wallet
(~70 × 92 mm — barely bigger than a card, with a flat top so it doesn't snag
going into a pocket). A rectangular back panel and three stacked front
pockets, all the same width with lightly rounded corners. The pockets are
**deep** and their mouths step up only ~8 mm apart, so every card is gripped
on both sides for ~68–84 mm of its 86 mm height — it stays put — while each
card's head still clears the pocket in front of it for an easy thumb-out.
One saddle-stitch seam runs down both sides and across the bottom (a **U**,
not a closed loop), leaving the top **open** so cards slide in; because the
pockets share the back's width, that single seam passes through every layer
and holds the whole stack together.

### Tracing a real object

Want to digitize a wallet you already own? Photograph or scan it with a ruler
in the shot, then **View → Tracing image → Place image…**. The photo sits
behind the canvas at half opacity. Now **Calibrate scale**: click two points a
known distance apart (the ruler ends), type the real distance — the photo
rescales so 1 mm on it is 1 mm for real (a live rubber line + on-screen
distance follows your cursor between the two clicks). Trace over it with the
pen/line tools; the image is never exported and is saved with your project.
Adjust opacity, hide, or remove it from the same menu.

**Seeing what you draw over a photo.** Every drawing tool uses a high-contrast
crosshair cursor so the pointer stays visible on a busy image. In the toolbar,
the **line px** field sets the on-screen stroke width, and the **draw-colour**
swatch (next to it) picks the colour of the line/outline *while you draw it* —
pick something that pops against your photo. As soon as you finish the shape it
takes its **layer colour**, so the cut/score/engrave role (and the SVG/DXF
export) is never affected — the bright colour is purely a drawing aid.

1. Press `R` (Rectangle). Click once for the first corner and move the
   mouse the way the rectangle should grow.
2. Boxes beside the cursor show its **Width** and **Height**. Type the
   width, `Tab`, the height (say 100, Tab, 70) and press `Enter`. *(Or
   click the opposite corner. Prefer press-drag-release? Toggle View →
   Drag to draw.)* The tool stays on for the next rectangle; `Esc` goes
   back to Select.
3. In Properties, the **Stitching** box is already on: you get a blue row of
   stitch holes inset 3.5 mm from the edge at a 3.85 mm pitch.
4. Pick your **Punch** style (round / oblique / french / diamond) and your
   **Pitch** from the dropdowns — the hole shape and spacing update instantly.
   Round holes also get a **Hole ø** selector. The readout at the bottom of the
   panel shows the hole count and the exact chord spacing range.
5. File → **Export SVG** (`Ctrl+E`) or **Export DXF** — send that to your
   laser software. Done.

---

## 5. Drawing tools

Drawing works as in Fusion. Every drawing tool places points **by
clicking** — no click-and-hold needed — and **stays on** after a shape, so
you can draw the next one straight away. Two-point tools take two clicks;
multi-point tools take several clicks and finish with a double-click or
`Enter`. `Esc` cancels the shape in progress; press `Esc` again (with
nothing in progress) to go back to the Select tool. Text and the tracing
photo's calibration are the exceptions: they go back to Select by
themselves.

**Typing sizes while you draw.** After the first click, boxes beside the
cursor show the sizes the next click would give:

| Tool | Boxes |
|---|---|
| Line, polygon, score line, stitch line, construction line | **Length**, **Angle** of the next segment |
| Rectangle, rounded rectangle, ellipse, slot | **Width**, **Height** |
| Circle, 2-point circle | **Diameter**, **Radius** |
| Centre arc | **Radius**, then **Sweep** (degrees, counter-clockwise; below zero turns clockwise) |
| Offset | **Distance** (on the side the mouse is) |

Just type: the value goes into the lit box. `Tab` keeps it and lights the
next one (`Shift+Tab` the one before); `Enter` places the point. A typed
value holds while the mouse sets the rest — type a length and the line
still turns with the mouse, type an angle and the mouse sets how long it
is; a rectangle grows towards the mouse. `Backspace` corrects, `Delete`
clears a box, and `Esc` drops everything typed (a second `Esc` cancels the
shape). Values are read as in Properties: in the display unit unless they
name their own (`1/2in`, `12mm`), with sums (`25*2`) and parameters.
While the boxes show, keys go into them — tool shortcuts and Delete wait
until the shape is placed. A typed size wins over **Perfect fit**.

Hold **Shift** while placing any line-like point to lock the segment to
**0° / 45° / 90°**, and **Ctrl** to place a point exactly where the cursor
is, without snapping. **Right-click** while a shape is half-drawn to
**Finish** or **Cancel** it (a line can also **Close outline**); with
nothing half-drawn, the menu's first entry takes you back to the Select
tool.

| Tool | Key | How to use |
|---|---|---|
| **Select / Move** | `S` | Click an item's outline to select; drag to move. |
| **Rectangle** | `R` | Two clicks: opposite corners. |
| **Rounded rect** | `O` | Same, with a corner radius you can edit in Properties. |
| **Ellipse** | `E` | Two clicks: bounding corners. |
| **Circle** | `C` | First click = centre, second sets the radius — or type the diameter. |
| **Circle (2-point)** | `2` | Click the two ends of a **diameter**. |
| **Circle (3-point)** | `3` | Click three points on the rim — the circle is fitted through them. |
| **Arc (3-point)** | `4` | Click the **start**, a **point on the arc** (it passes through it), then the **end**. The preview follows the cursor as the end. |
| **Arc (centre)** | `5` | Click the **centre**, the **start** (sets the radius), then the **end** — sweeps counter-clockwise. |
| **Polygon** | `P` | Click each vertex; double-click or `Enter` to close. |
| **Pen (bezier curve)** | `B` | See below. |
| **Line** | `L` | Click the start, then each next point: one joined path. Click the start again to close it into a stitched piece; `Enter`, `Esc` or a double-click ends it open. A two-point line has **Length**/**Angle** in Properties. |
| **Construction line** | `G` | A dashed guide — snappable, never cut or exported. |
| **Hole** | `H` | One click places a round hardware hole (cut only, no stitching). |
| **Slot** | `T` | Two clicks; a stadium-shaped slot (for buckle tongues, strap slots). |
| **Score line** | `K` | Click points; lands on the **Score** layer (fold/skive/decoration). |
| **Stitch line (seam)** | `M` | A standalone seam of holes — see [Tutorial 3](#17-tutorial-3--two-pieces-sharing-one-seam). |
| **Trim** | `X` | Click the piece of an outline you want gone (red preview on hover, drawn right on the outline). |
| **Fillet / chamfer corner** | `6` | Set the **radius** and **Round / Chamfer** mode in the toolbar box, then click any corner of a polygon/path to round or bevel it with a true arc — rounding blends into curved sides (arcs, beziers, trimmed ellipses). Works where two pieces' ends meet, and where an outline's own two ends meet (it closes there). |
| **Extend to intersection** | `7` | Click the **end** of a line/path: it grows until it meets the next outline or guide, landing exactly on it (the opposite of Trim). |
| **Offset outline** | `8` | Click a shape, then move the cursor **inside or outside** it — a dashed preview follows with the live distance in the status bar. Click to place the offset copy, or type the distance and press **Enter**. Circles offset to true circles and rounded rectangles keep proper rounded corners. The copy is what its source was: offsetting a construction guide gives another guide, never a cut line. |
| **Text** | `A` | Click to place engraved lettering. |
| **Measure** | `Q` | Two clicks; length/angle/dx/dy in the status bar. |
| **Dimension** | `D` | Two clicks; a permanent dimension annotation. |

### The pen tool (`B`)

Works like the pen in Illustrator/Inkscape:

* **Click** = a sharp corner anchor.
* **Click and drag** = a smooth anchor: you pull out a tangent handle, and the
  farther you drag, the deeper the curve. The curve and its handle bar preview
  live.
* **Right-click** or `Enter` = finish an **open** curve.
* **Click the first anchor** = **close** the curve.
* `Esc` = cancel.

The result is a true cubic-bezier path. **Double-click it** later to edit:
white squares are anchors, **green dots are the curve's control handles** —
drag them to reshape any bend. Dragging an anchor carries its handles along.
Curves are stitched, offset, exported and printed exactly like any other shape.

---

## 6. Selecting and editing

* **Click the outline** to select — shapes are grabbed by their edge, not
  their filled interior, so you can click "inside" a shape to reach things
  behind it. A click on one of a piece's own **stitch holes** selects the
  piece too. Selected outlines turn **blue**.
* **Things drawn close together**: a click picks whatever is **nearest the
  pointer**: the line you're on, not the hole or crossing line beside it.
  Zoom in to pull small things apart; the pick zone shrinks to a few pixels
  either side of a line. Where two things sit exactly on top of each other,
  **Alt+click** the same spot to step to the next one under the pointer (the
  status bar says how many are there).
* **Ctrl/Shift-click** adds to the selection; drag a rubber band over items to
  select several (a band has to touch a piece's outline: one over just its
  holes doesn't take it). `Ctrl+A` selects everything.
* **Move**: drag. While dragging, the shape magnetically **snaps** to other
  shapes' endpoints/centres/midpoints and intersections (see §8), **by the
  point you grabbed it by**: its corner, end, midpoint or centre nearest
  where you pressed lands on the target nearest that point. With no point
  in reach, it lands on a **construction line** anywhere along it (and
  slides along it freely). Grab it near
  another point to snap by that one; a faint orange mark shows which point
  will snap. Circles and loose holes snap by their **centre** (grab a circle
  right on a quarter point to snap by that instead). A construction line
  grabbed along its length snaps by **the spot you grabbed** (grab it near
  an end or its middle to snap by that). Grab a piece **by one of
  its stitch holes** and that hole's centre snaps, onto a corner or onto
  another piece's hole, so two pieces' stitching lines up hole for hole. It
  works the same for a piece in a `Ctrl+G` group: the whole group moves.
* **Resize by eye**: select one rectangle/circle/ellipse and drag any of the 8
  box handles — the opposite corner stays pinned. Holes recalculate for the
  new size automatically.
* **Resize exactly**: type in the Properties fields. Both stay in sync.
  **Every number field does math**: type `105/2 + 3`, `4*25.4`, or even
  `1in` / `3cm` and it evaluates on Enter. A click into a field selects
  all of it, so what you type replaces the value (click again to place the
  cursor); an entry that can't be read — a misspelt parameter, say — is
  pointed out beside the field and the old value kept. Position, size, radius and the
  stitch fields (pitch, inset, hole size) hold **4 decimals** (0.0001 mm) —
  enough to set a corner radius that makes the holes land exactly one pitch
  apart around the corner, or a pitch like `25.4/7`. Editing one field never
  rounds the others.
* **Parameters** (`Ctrl+Shift+P`) — Fusion-style named values. Define
  `strap_w = 20` once in Edit → **Parameters…**, then type `strap_w` (or
  `strap_w*2+5`) into any numeric field. A shape's position, rotation,
  width, height, radius (or a circle's **diameter**) and corner radius, a
  **line's length and angle**, and the stitch pitch and inset stay
  **linked** when set from a parameter:
  change the parameter and they re-evaluate and the shapes update (a line
  keeps its first end and moves the other). Other fields take the
  parameter's value when you type it. Re-type a plain number into a field
  to unlink it. Parameters may reference each other (`half_w = strap_w/2`)
  and understand units (`1in`), are saved in the file, and a parameter edit
  is one undo step. Great for "the whole wallet, resizable from one table".
* **Resize**: drag any of the 8 box grips on a selected shape (rectangles,
  ellipses, **and polygons / multi-point paths**); the opposite corner or edge
  stays pinned. Hold **Shift** to keep the aspect ratio, or turn on the
  **aspect lock** — the chain button between the toolbar's W and H boxes,
  or **View → Lock aspect ratio on resize** — to make that the default
  (then Shift frees it). A locked drag keeps the proportions the piece had
  when you grabbed it, with **Perfect fit** on too (§7).
* **Resize to a size**: the toolbar's **W** and **H** boxes show the width
  and height of what's selected. Type a size and press **Enter** and it's
  resized to it, as one undo step — a group or several pieces as one,
  holes, seams and lettering with them, the stitch pitch and inset staying
  as set (as with Scale). With the aspect lock on, the other size changes
  in proportion; off, it stays. A circle or lettering always keeps its
  proportions. A level line has no height to type (its H box is greyed),
  and an upright one no width. Sums, units and parameters work as in any
  box (`190+2`, `3in`, `strap_w`). A typed size is kept as typed, Perfect
  fit or not; **Edit → Snap to perfect fit** then takes a stitched piece to
  the nearest perfect size.
* **Resize from**: the little box of nine points before **W** picks the
  point of the selection that stays put when you type a size — a corner,
  the middle of a side, or the centre (filled in; the centre to start
  with). Click a point to choose it; it's remembered. With the top left
  chosen, a wider W grows the piece to the right and a taller H grows it
  downward.
* **Rotate**: drag the round **rotation grip** floating above a selected
  shape's box — snaps to 1° (hold **Shift** for 15° detents) — or type an
  exact angle in Properties → Rotation. A **group** or any **multi-selection**
  gets one grip above the whole selection that turns everything together
  about its centre — outlines, seams, holes and labels as one rigid piece.
  For exact turns use **Arrange → Rotate 90° clockwise** (`Ctrl+]`),
  **counter-clockwise** (`Ctrl+[`), **180°** or **Rotate by…**.
* **Nudge**: with something selected, the **arrow keys** move it 1 mm
  (**Shift** 10 mm, **Ctrl** 0.1 mm) — or, with inches showing, 1/16 in
  (**Shift** ½ in, **Ctrl** 1/64 in). A group moves whole.
* **Mirror / flip**: **Arrange → Flip horizontal** (`Shift+H`) and **Flip
  vertical** (`Shift+V`) mirror the selection in place about its centre;
  **Mirror across selected line** uses a selected 2-point line or guide as
  the axis (select the pieces and the line together). Slit holes keep their
  slant sense, so a flipped piece still sews back-to-back. Properties →
  "Mirror (laser from back)" flips a single shape about its own centre.
* **Scale / Move by**: **Arrange → Scale…** (`Ctrl+Shift+E`) scales the
  selection by a percentage about its centre — sizes, positions, holes and
  seams, but not the stitch pitch or inset, which are physical. **Arrange →
  Move by…** (`Ctrl+Shift+M`) moves it an exact distance.
* **Edit several at once**: select two or more pieces (or seams, or holes)
  and the Properties panel shows the first one's settings with "N items
  selected". Only the fields you then **change** are written to all of them
  — set a common inset without touching their different pitches.
* **Duplicate**: `Ctrl+D` (copies land beside the original). Duplicating a **group** gives a new group of its own — the copies select and move together, separately from the original — with its text labels and seams included. **Array** works the same way: each copy of a group is its own group.
* **Delete**: `Delete` or `Backspace`.
* **Undo / Redo**: `Ctrl+Z` / `Ctrl+Shift+Z` — every discrete edit is undoable.
* **Group (move together)**: select 2+ items, `Ctrl+G`. Clicking any member
  now selects and moves the whole group; `Ctrl+Shift+G` ungroups. Groups
  survive saving.
* **Make back piece (mirror)**: `Ctrl+M` creates a mirrored copy — for the
  back of a wallet or bag — with hole layouts that line up back-to-back.
  Loose holes sitting inside the shape are mirrored with it.
  Edit → *Check back-to-back symmetry…* verifies the hole sets line up.
* **Align / Distribute**: the Arrange menu aligns edges/centres and spaces
  items evenly. A group moves as one unit; an ungrouped seam, loose hole or
  dimension is a unit of its own. With too little selected the status bar
  says so.

### Node editing

**Double-click** a polygon, path, curve or seam (or right-click → *Edit
nodes* / *Convert to editable nodes*, `Ctrl+K`) to edit its geometry
point-by-point:

* **White squares** — on-path vertices. Drag them; they snap the way a
  point you're drawing does (§8): to other shapes' corners, ends, midpoints,
  centres and intersections, and to the other nodes of the shape you're
  editing (an open path's end onto its start, say), but never onto their own
  neighbours. A node also lands on another outline anywhere along it, where
  its own edge from the node beside it meets that outline, so a line's end
  can be dragged onto the middle of another line. The points a node can
  snap to are marked as it nears them, and the status bar names the one it's
  on. A stitch hole takes a node only when you bring it right onto the hole,
  so a corner wins over the holes just inside it. With **Grid** on, a node
  that isn't near anything snaps to the grid. Hold **Shift** to constrain
  the node's movement to 0/45/90° (it still stops on an outline it meets),
  or **Ctrl** to put it exactly where the pointer is, with no snapping.
* **Orange circles** — arc midpoints. Drag to reshape the arc; they snap the
  same way, to other geometry and to the shape's other nodes (not to the two
  ends of their own arc).
* **Green dots** — bezier control handles. Drag to reshape the curve (these
  move freely, no snapping).

* **Add a node**: double-click anywhere on an edge — straight, arc or
  bezier — and a new vertex appears right there. The edge is split into two
  of the same kind, so the outline doesn't move: an arc becomes two arcs on
  the same circle (each with its own orange midpoint), a bezier two beziers.
* **Delete a node**: **Alt-click** it. Alt-clicking an arc's orange midpoint
  handle straightens that arc into a line. Shapes keep their minimum point
  count, so you can't delete a triangle down to nothing.

The shape itself is locked while node-editing so your clicks always land on
the handles. Click elsewhere / press `Esc` to leave node editing.

Rectangles, circles and ellipses are *parametric* — right-click → **Convert to
editable nodes** first turns them into an editable path (rounded corners keep
their true arcs).

---

## 7. Stitching — the deep dive

Select a shape and look at the **Stitching** box in Properties. Untick the box
to turn stitching off for that shape (the shape will not move — only the holes
disappear).

| Setting | What it does |
|---|---|
| **Punch** | The cutting-edge style, which sets the hole **shape**: **Round** (round holes), **Oblique** (a flat, shallow-slanted slit), **French** (a fine, steeper slanted slit — the Blanchard look), **Diamond** (a diamond / lozenge, angled like the awl). Round → circle; oblique/french → a slit at that slant; diamond → a true diamond, on screen and in the SVG/DXF export. |
| **Pitch** | The stitch spacing — the standard ladder (2.0…5.0 mm), each shown with its SPI, since pitch is what irons are sold by and it's the same across makers. Pick **Custom…** to reveal an **Exact pitch** box and type any value (accepts math, e.g. `25.4/7`). The exact box also stays visible whenever the stored pitch isn't one of the presets, so a typed 3.86 is never shown as plain "3.85". Default 3.85 mm ≈ 6.6 SPI. |
| **Inset from edge** | How far the stitch line sits in from the cut edge. Default 3.5 mm. The stitch line is the true offset of the outline: straights keep their length, and a rounded corner of radius R becomes an arc of radius R − inset on the same centre, with every hole on that arc exactly one pitch (straight-line) from the last — so a walked pricking iron lands each tooth on the line. Where a corner is rounder than the inset is deep (say a 3 mm fillet with a 3.5 mm inset), the stitch line turns that corner sharply with one hole on it. A piece too small for the stitch line to go all the way round gets a single hole, and one narrower than twice the inset gets none. |
| **Fit** | How holes are fitted to the path. **Fit to corners & ends** (the default) nudges the pitch to the nearest whole-hole count so a hole lands on every corner and on both ends of an open seam; on most shapes that moves the pitch a few percent, and the readout always shows how far. **Exact pitch** marches at precisely the pitch and lets the last gap fall wherever it lands — the readout includes that closing gap. (Older files' *endpoints* / *closed* settings load as the fitted mode: the engine reads the path's own closedness.) |
| **Hole ø** | *Round only* — a round hole carries its own diameter (independent of spacing). Pick a common size (0.8 / 1.0 / 1.2 / 1.5 mm) or choose **Custom…** to type your own. Hidden for the slit styles, whose hole size comes from the tooth and scales with pitch (tune it with **Slit length / Slit angle**). |
| **Rows** | **2 (double)** adds a second row for saddle-stitched straps, rung-aligned along the straights; set **Row spacing**. On a closed outline the fitted row stays exactly at the inset and the second row sits the row spacing further **in**, so the outer row never creeps toward the cut edge; a drawn seam gets a row either side of the line. At a corner each row turns on its own line, and where the inner row would pinch it is thinned — never closer than ¾ of the pitch. |
| **Backstitch** | Marks N holes at each **end of an open run** as the backstitch zone (markers only — you sew back through existing holes). A closed outline has no ends, so the field is only offered on seams, open paths and pieces with an unsewn edge. |
| **Symmetry** | Force the hole set to be mirror-symmetric about the shape's **vertical** or **horizontal** axis, so a flipped piece lines up back-to-back. Closed outlines only, and only an outline that is itself symmetric about that axis can comply — on any other shape the fit just gets worse (watch the readout). |
| **Corners** | How holes sit on a rounded corner's arc (closed outlines only): **auto** tries each strategy and keeps the one whose chord spacing strays least from your pitch, **midpoint** = force a hole on the apex, **straddle** = force a pair around a bare apex when that fits without crowding. Tight corners always collapse to a single apex hole, and two corner holes are never forced closer than ¾ of the pitch — a corner too short to straddle at that spacing is fitted freely instead. No cramming. |

The **readout** at the bottom shows the hole count, the min–max chord spacing
(these should hug your pitch — it is measured the way the needle travels: per
row, per run and round the closing gap of a loop), and the effective pitch per
span. When no whole-hole count comes within 12 % of your iron on some span, the
readout says so in red: that piece wants a different size or pitch.

**Use for new shapes** (the button at the bottom of the Stitching box) makes
that piece's punch, pitch, inset and fit what every new shape starts with —
now and the next time you open Stitch Hero. Set it once for the iron you
own (say 5 mm at a 3.5 mm inset) instead of changing every new piece. A
seam drawn with the **Stitch line** tool takes the same punch and pitch
(it runs on the line you draw, so it has no inset).

### Perfect fit — sizes the iron walks exactly

Fitting nudges the spacing a little on most sizes so the holes still land on
every corner (the readout shows how far). At a few sizes nothing needs
nudging: **every gap is exactly your pitch**, all the way round, so the iron
walks the whole outline with no fudged stitch. Turn on **Perfect fit** in the
top toolbar and the shapes find those sizes for you:

* **Drag a resize grip** on a stitched rectangle, rounded rectangle, circle or
  oval and it snaps to the nearest perfect size for that piece's own **Pitch**
  and **Inset from edge**. The grip jumps a pitch at a time; the status bar
  shows the size, the corner radius and the hole count, e.g. *Perfect fit:
  191.0656 × 171.0656 mm, corners R 10.5328 mm (2 gaps each) · 136 holes,
  every gap 5 mm at a 4 mm inset*. With the **aspect lock** on as well, the
  grip asks for the piece scaled in the proportions it had when you grabbed
  it, and gets the perfect size nearest that: an oval keeps its
  proportions exactly, a rectangle each side within half a pitch of them.
* A size typed in the toolbar's **W** or **H** box is kept as typed (as it
  is when drawing); the status bar says so, and **Edit → Snap to perfect
  fit** snaps it afterwards.
* **Draw** a rectangle, rounded rectangle, circle or ellipse and the rubber
  band snaps the same way, for the stitching new shapes start with (see *Use
  for new shapes* above).
* **Edit → Snap to perfect fit** snaps every selected piece at once, about its
  centre (handy after changing the pitch on several pieces). It works with the
  toggle off.

What makes a size perfect:

* **Straights**: each straight run of the stitch line is a whole number of
  pitches. With square stitch corners the piece is `2 × inset + k × pitch`
  wide (102 × 62 mm at 5 mm pitch, 3.5 mm inset).
* **Rounded corners**: a 90° corner takes the iron in exactly *n* gaps when its
  outline radius is `inset + pitch ÷ (2 sin(45° ÷ n))` — at 5 mm pitch and a
  3.5 mm inset that's R 7.0355 (1 gap), R 10.0328 (2), R 13.1593 (3)… Dragging a
  grip snaps the corner radius to the nearest of these, then the width and
  height to `2 × R + k × pitch`. A corner radius no bigger than the inset
  leaves the stitch line a sharp corner (one hole on it), so it is kept as it is.
  **Corners: midpoint** uses only even counts and **straddle** only odd ones
  (plus 2, which is too short to straddle).
* **Circles and ovals**: *n* equal gaps round the stitch line. These are
  solved against the stitcher's own stitch line, which follows the drawn
  outline to within a few hundredths of a millimetre of the ideal curve.

Snapping only applies to pieces whose holes are still worked out from the
outline: stitching on, holes not attached (fixed holes only scale), and for
ovals every edge sewn. Other outlines (polygons, paths, lettering) resize
freely, and the status bar says so. A rectangle with an unsewn edge stays
exact. With **2 rows**, the row at the inset is the perfect one. A hardware
keep-out cuts the seam wherever it sits, so the gaps either side of it can't be
exact. **Exact pitch** fit marches from the start of the loop, so on a perfect
size a rounded corner can still drift by a few thousandths of a millimetre;
**Fit to corners & ends** (the default) lands exactly.

### Quoting a whole job

**Edit → Job estimate (cut summary)…** rolls the entire pattern up into the
numbers you quote and cut with, in one dialog: piece count, total stitch
holes, thread needed, **cut / score / engrave** travel lengths (split by layer
role), leather used by the parts vs. their footprint (**layout waste %**), and
— if you enter prices — a **leather + thread cost** breakdown with a total.
Every input (leather stack, needle tail, hide yield, prices) is remembered;
leave any price at 0 to hide its cost line. (Laser run-time depends on your
machine's settings, so it is left to the laser software.)

### Seam mates — will these two pieces sew together?

Two pieces sewn to each other **must have the same hole count**. Select the
two stitched pieces (or seams) and run **Edit → Check seam mates…**: you get
each side's hole count, seam length and spacing, and a clear verdict. If they
differ, match the seam lengths, adjust pitch/fit — or use one shared **Stitch
line** so both pieces get identical holes by construction.

### How much thread do I need?

**Edit → Thread estimate…** computes the saddle-stitch thread for the
selection (or the whole pattern when nothing is selected). It models the real
consumption — thread on **both faces**, **two passes through every hole**,
needle tails at each end of every run, double rows as two runs, and the
backstitch zone — instead of the rough "4× the seam" rule (which under-buys
on short seams, where the needle tails dominate). Tell it your total leather
stack thickness and preferred tail length once; both are remembered. Cut
generously anyway.

### How much leather do I need?

**Edit → Area / leather usage…** lists every closed cut piece with its size
and area, then totals it in **cm² and square feet** (leather is sold by the
square foot) and suggests how much to buy given how much of a hide is really
usable (default 75 % — edges, brands and scars eat the rest). The Properties
panel also shows the selected piece's area.

### Loose holes and grouped holes

* Right-click a stitched shape → **Ungroup stitching → individual holes** to
  explode its stitching into individually movable/deletable holes. Move one,
  delete a few, add extras with the Hole tool.
* Select the shape plus loose holes → right-click → **Group holes into shape**
  (`Ctrl+Shift+A`) to bake them back in, so they ride with the shape. Baked
  holes are never redistributed — what you placed is what gets cut.
* **Several pieces at once:** select everything (`Ctrl+A`) and press
  `Ctrl+Shift+A` — each loose hole goes back to the piece it lies inside
  (the smaller one where pieces overlap, so a pocket's holes go to the
  pocket, not the panel under it). A hole on an open line goes to that
  line. Holes inside no selected piece stay loose and stay selected, and
  guides never take holes. With just one piece selected, every selected
  hole goes to it, wherever it is.

![Individual holes](individual_holes.png)

---

### Leaving an edge unsewn (a pocket mouth)

A pocket's top edge is an open mouth — it isn't stitched. **Right-click that
edge → Don't stitch this edge.** The holes now stop at the inset corner on
either side of it (the last hole sits where the stitch line turns the corner,
as a hand-sewn pocket does), and the unsewn edge shows a loose dotted line
in the stitch colour so it's clear the gap is deliberate. Any number of edges
can be unsewn; on a rounded rectangle each corner arc is an edge of its own,
so you can stop before or after the corner. Properties shows **Edges sewn:
3 of 4** with a **Stitch all** button, and *right-click → Stitch all edges*
does the same. The pattern of holes on the sewn edges is unchanged, so a
mating piece stitched all the way round still registers hole for hole.

### Hardware and stitch keep-outs

The **Parts library** (`Ctrl+3`) has a **Hardware** section: rivets, snaps
(Line 16 / 20 / 24), Chicago screws, Sam Browne studs and their buttonhole,
magnetic snaps, eyelets and grommets, buckle-tongue and belt slots, a turn
lock, and ring footprints. Double-click one to place **the cut it needs** —
the post hole, slot, prong slits or keyhole — on the Cut layer, grouped with
a dashed construction circle showing the cap or flange **footprint** (never
cut). The sizes are the common nominal ones; resize a hole like any shape.

Each piece of hardware carries a **stitch keep-out**: a radius, about its
centre, that stitch holes keep clear of (the footprint radius plus 1 mm).
Drop a rivet on a stitched piece and the seam **stops at the keep-out's edge
and starts again past it** — no hole ends up under a cap — on shapes and on
drawn seams alike, and it re-flows as you drag the hardware about. A dashed
ring shows the keep-out when the part is selected; **Properties → Stitch
keep-out** changes it (0 removes it), and **right-click → Stitch keep-out…**
gives *any* shape one, so a hole you drew yourself works the same way. A
keep-out counts whether or not its layer is showing: hidden hardware is still
in the pattern, so the seam still parts round it.

### Fold allowance

Leather bends round a radius, so a piece that folds needs to be cut
**longer** than it measures finished — by *angle × (inside radius + ½
thickness)* per fold (3.14 mm for a 180° fold in 2 mm leather, half that
for a 90° one). Draw the piece finished-size, mark the crease
(right-click a line across it → **Mark as fold line**), select the piece
and choose **Edit → Fold allowance…**. Give it the thickness (and an
inside radius for a rolled edge) and the flap side slides away from the
fold by the allowance, taking any holes, seams and hardware on it along;
the fold line moves to the middle of the bend zone. The 3D assembly
preview bends the same length of leather into each fold.

The allowance goes by the angle each fold line has, and **a line you
have just marked is a 90° fold**. For a fold that lies flat — a wallet's
spine, a hem — open **View → 3D assembly preview…** and set that fold's
**Angle** to 180° first. (A fold set to 0° stays flat, and nothing is
added for it.) The Fold allowance box names the angle of every fold line
it found (*The fold line found is a 90° fold.*), and the status bar says
what it added: *Fold allowance: 1 fold of 180°, 3.14 mm added in all*.

### Folding it up in 3D

**View → 3D assembly preview…** (`Ctrl+Shift+3`) folds a piece along its
fold lines and shows it as solid leather, so you can see what a pattern
makes before you cut it. (It can also lay several pieces on each other
and fold them together: see
[Putting pieces together](#putting-pieces-together).) Mark each crease first: draw a line across the
piece where it folds, right-click it → **Mark as fold line**. The line
needn't reach the edges — a fold always runs right across the leather it's
drawn on.

![The 3D assembly preview: a one-piece wallet part folded](fold_preview.png)

The view shows the leather at its real thickness, with rounded bends, and
looking like leather: its **front** (the side the pattern is drawn on) is
the grain side, with a sheen that moves as you turn it; its **back** is the
paler flesh side; the cut edge is darker, and an edge throws a soft shadow
on the layer under it. Every fold line is drawn on it and lettered —
**solid blue** if it folds to the front, **dashed magenta** to the back
(both lighter on a dark leather) — and the panels between the folds are
numbered. Stitch holes, cutouts, slits and any lines scored or engraved on
the piece are on it too, and where holes come to lie on other holes they
are coloured by [whether they line up](#do-the-stitch-holes-line-up).
Drag to turn the piece, right-drag (or Shift-drag)
to slide it, roll the wheel to zoom; **Fit** or a double-click brings it
back. Click a fold line to choose its row in the table: it lights up
through whatever is folded over it.

Each fold line has a row on the **Folds** tab:

| | |
|---|---|
| **Fold** | its letter and name. Untick it to leave that fold flat for now |
| **Step** | when it folds: 1 first, one fold at a time, each finished before the next starts. Type a step to move the fold there; the others make room. **▲ Earlier** and **▼ Later** move the chosen fold a step. On the model, a tag beside each fold's letter says its step, filled in while that fold is folding |
| **Folds to** | **Front**: the front faces of the leather come together. **Back**: the backs do. **Flip** swaps it |
| **Angle** | how far: 90° stands a panel up, 180° lays it flat on the next |
| **Radius** | the inside radius of this bend. **Auto** uses the piece's Bend radius (step down past 0, or type `auto`, to go back to it) |
| **Leather used** | the length of leather the bend takes up |

**Leather thickness**, above the tabs, and **Bend radius**, above the
table, are for the whole piece — a bend radius of 0 is a sharp crease,
and the leather still takes half its thickness to get round — and
**Stays still** chooses the panel the rest folds about. **Leather
colour** is the leather the preview shows the piece in: natural, tan,
chestnut, dark brown, black, burgundy, navy or olive. It changes the
picture only — the box is not saved in the drawing — and the preview
opens in the one you chose last. A piece given a leather of its own
(**This piece's leather**, on the **Pieces** tab) keeps that, whatever
the box says.

**The order matters.** A fold that closes flat over leather folded in
before it has to go round that leather, so it bends at a bigger radius and
takes more of the piece. The preview works that out from the steps, shows
it in the Radius column (*Auto (1 mm)*) and says which fold goes round
what. Swap the steps of a wallet's two flaps and the other one takes the
outside.

**What is folded inside can be too long, too.** A flap as long as the
panel it lies on reaches the next fold line, and a fold inside another has
a rounded end that needs room: the outer fold can't form on the line you
drew, only a little further along the leather, where it clears. The
preview folds it there — the fold line is drawn where the leather really
bends, and edges and stitch holes are shown where they then land — and
reports it: *Fold C folds 3.14 mm off its line, towards panel 4, to go
round what is folded inside it. To have it fold on its line, shorten panel
2 by 3.14 mm where it reaches into the fold.* The preview has tried that
on a copy of the piece before it says it: take that much off the panel at
that end and the fold is back on its line. Sometimes one panel isn't
enough — roll a strip up, and a panel made shorter pushes the one folded
on to it into the fold before — and then each is named in turn; a fold
that closes over another one that is off its line says only to put that
one right first. Where a fold has no room to move — its bend would run off
the leather or into the next fold, it is at the foot of a flap, or leather
comes into it from both sides — the report says so in red, with what to
shorten if that puts it right. A fold with room to move only part of the
way moves that far (*Fold C folds 1.29 mm off its line, towards panel
4.*), and the red line under it says how much is still in its bend and
what to shorten. And if a fold that has moved brings what it carries
down in other leather (a flap that stopped short of a wall, say), it
says which.

Under the view, the buttons and the slider fold the piece up a step at a
time, or play it through. With the view clicked: `Space` plays, `←` `→`
step, `Home` and `End` jump to flat and folded. The view keeps the piece
centred as it closes up, until you zoom or slide it yourself.

**Keep this view in the library**, under the view, keeps a picture of the
model as it is shown — folded and turned as you have it, the leather
alone, without the fold lines, letters or hole marks — with the drawing in
the library of finished pieces (§14), beside the photos of the finished
piece. A drawing that isn't in the library yet is put there first, once
you say so.

Below the table the preview reports:

* **Leather the bends take** — each bend is *angle × (inside radius + ½
  thickness)* of leather, half from each side of its fold line (of the
  place it forms at, if that is off its line). It's the sum
  [Fold allowance](#fold-allowance) adds to a piece drawn at its finished
  size.
* **Folds too close together** for the bends they need.
* **A fold that forms off its line** to go round what is folded inside it:
  how far, which way, and what to shorten to put it back.
* **Leather left in the bend of a fold**, in red: what the fold had no
  room to go round, or leather it runs across.
* **Stitch holes** — whether the ones that should meet do: see
  [Do the stitch holes line up?](#do-the-stitch-holes-line-up)

What you set here — step, direction, angle, radius — is kept on the fold
lines and saved with the drawing, and a **Leather thickness** you type
is given to the piece itself, as if you had typed it in Properties; a
run of changes is one **Undo** in the main window. You can leave the
preview open while you draw: it follows the drawing. When there is more
than one thing the preview could show, **Show** chooses which (it opens
on the one that's selected): stacks first, then the pieces that fold,
then, below a line, the ones that don't. A piece that is on a stack is
shown with its stack and not listed by itself, so a wallet whose pieces
are all on one stack has no **Show** box.

With no fold lines, panels drawn edge to edge fold along the edges they
share, like a paper net (what you set for a net lasts while the preview is
open). A net folds exactly on the edges you drew: its folds never move
aside for what is folded inside them, so where something is in the way
the report says in red how far it reaches into the bend and which panel
to shorten. Folds that cross are folded one after the other, as you would by
hand; the layers inside the second fold are shown cut along it, and the
report says how far the cut ends reach into its bend — that much cut back
at the fold (a notch in a hem, where the piece folds across it) clears it.

#### Do the stitch holes line up?

Where panels come to lie on each other when the piece is folded, and both
have stitch holes there, the preview checks those holes and marks every
one of them — on the flat pattern and on the folded piece alike:

![Stitch holes marked by whether they line up](hole_check.png)

| | |
|---|---|
| **green** | it lines up with the holes stacked with it, to within 0.75 mm |
| **red**, and bigger | something in its stack is out of line. A red **ring** beside it is where the other hole comes down, so you can see which way it is out, and how far |
| **amber**, with the hole showing in the middle | there is no hole within 4 mm for it to meet on the panel it lies on. That needn't be wrong: a flap lies over stitching it isn't sewn to |

A hole is judged by its whole stack, because that is what the needle has
to go through. With three layers, if the top and bottom holes each sit near
enough to the middle one but too far from each other, all three are red —
so a fault under the top layer shows from on top. Holes that lie on no
other holes are left plain.

Under the table the preview counts each kind and says how far out the
worst is. Where holes lie on more than one pair of panels — two flaps
folded on to one panel, or three layers stacked — it then goes through
the pairs: how many holes of those two panels line up, and how many
miss. **Hole check**, under the view, puts the marks away when you want
a clean picture.

### Putting pieces together

Most things are more than one piece of leather: a wallet is a shell, a
lining and two piles of pockets. The 3D assembly preview can lay those
pieces on each other the way they will be sewn, each at its own
thickness, and fold the lot — so you see the finished thing, how thick
it comes out, and what the fold does to everything inside it, before
you cut.

![A bifold put together in the 3D assembly preview, its layers pulled apart](assembly_apart.png)

The drawing stays your cutting pattern, with the pieces drawn apart.
Where a piece lies in the finished thing is kept with the piece, not
read from where it is drawn: move the pieces about, turn them, or
**Nest on sheet**, and what you have put together stays together.

**Give each piece its leather.** Select a piece and type its **Leather
thickness** in Properties, or right-click it → **Leather thickness…**;
with several selected it goes to all of them. A piece that has none
takes the preview's own Leather thickness when it is put on a stack.

**Put them on.** With two or more pieces in the drawing, **View → 3D
assembly preview…** has a **Pieces** tab that lists every piece. The
piece the preview is showing, named in **Show**, is the **main piece**:
tick another and it goes on it. The others are placed against the main
piece, and the stack folds along *its* fold lines. For a wallet that is
the outer shell with its spine fold, so have the shell showing before
you tick anything: choose it in **Show**. The main piece is the one in
bold in the list: at the top before anything is on it, and at the
bottom of its pile once there is one, for the list then runs from the
top of the pile down. Each piece you tick lands on the piece chosen in
the list, or on the top of the pile if none is chosen, their
bottom-left corners together; one drawn overlapping the main piece goes
where it is drawn. Then put it where it goes:

| | |
|---|---|
| **Line up** — Left, Centre, Right, Bottom, Middle, Top | lines the chosen pieces up with the main piece, or with the piece chosen in **Line up with**. They stay lined up when either piece changes size |
| **Across**, **Up** | how far the piece lies from the edge (or middle) it is held by; the label beside them says which. 0 is level |
| **Turned**, **⟲ 90°**, **⟳ 90°** | how far it lies turned from the way it is cut |
| **▲ Higher**, **▼ Lower** | which of two pieces is on top |
| **Turn over** | lays it grain down, turned like a page |
| **Underneath** / **On top** | puts it on the other side of the main piece, next to it — a patch on the outside of a wallet goes underneath |
| **Mirror** | for a piece drawn as seen from its flesh side |
| **Main piece** | makes the chosen piece the one the others are placed against. Nothing moves |
| **As drawn** | lays the chosen pieces where they are drawn on the main piece; with none chosen, every piece drawn on it |
| **Take along what lies on it** | a piece that is moved takes the pieces lying on it with it, so a pile of pockets moves as one |
| **This piece's leather** | shows that piece in a leather of its own, saved with the drawing |

Several rows can be chosen at once, and a value typed goes to all of
them. Click a piece in the picture to choose its row. **Pull apart**,
under the view, lifts the layers off each other to show what lies on
what; **See through** paints the pieces lying over the chosen ones
faint; **Top** and **Under** look straight down at each side. When a
drawing holds more than one stack, **Show** chooses between them. A
small outline drawn inside another — a pocket drawn on its panel, a
key fob nested in the waste of a window — is listed apart, under
*Drawn inside a piece*, and goes on when you tick it.

Some things arrive put together: **Edit → Generate → Bifold wallet** and
**Card pocket stack**, and the **Card holder** and **Slim card holder**
templates.

**What it tells you while the stack lies flat.** How many pieces there
are and how thick the thickest place is, and what is in it; pieces that
stand past the edge of the main piece; a piece that lies half on
another and stands clear of what is under the rest of it; a piece moved
right off the main piece, which *lies on nothing*; and one that rests
on another by a sliver (*rides up onto … on only 0.4 mm of overlap*) —
most often a wrong number in **Across** or **Up**. And the
stitch holes, layer by layer: holes that meet are marked as when one
piece is [folded on itself](#do-the-stitch-holes-line-up), and where a
hole goes through a piece that has none there the report counts them —
*Outer shell's holes pass through Bill pocket liner (142)…, which have
no holes there. The laser will not cut them in those pieces.*

If the main piece is cut open in the drawing, or moved to a layer that
is not cut, the report says so and the stack holds still until it is a
closed outline on a cut layer again: the next piece stands in for it,
the others stay where they lay, and nothing can be moved or put on
(pieces can still be taken off). Any other piece of the stack that is
cut open, or moved to a layer that is not cut, is left out until it is
put right.

**Fold it.** The **Folds** tab works for a stack as it does for one
piece, on the main piece's fold lines, and Play closes the whole thing:
every layer goes round the bend together.

![The same wallet half way closed, with what the fold needs](assembly_folding.png)

A fold with leather inside it needs room, and the preview gives it what
the pile needs: *Fold A (Spine fold) closes over 8 mm of leather, 4 mm
on each half: Left pocket 1 (front) comes to rest on Right pocket 1
(front). It bends at 4 mm and takes 15.08 mm of Outer shell, 7.54 mm
each side of the fold line.* A fold set to close the other way leaves
what you laid on the main piece on the outside, and the report says
that instead: *Fold A closes away from Lining, laid on Shell: it ends
up on the outside. If it belongs inside, press Flip.* (**Flip** is on
the **Folds** tab.) Then it says what is in the way of the bend, and
marks it amber on the model:

* **Pieces that reach into the bend**, where leather cannot lie flat:
  *Left pocket backing (and 7 more) reach 5.54 mm into the bend of fold
  A… Stop them 7.54 mm from the fold line: make them 5.54 mm narrower.*
  While the stack lies flat, a dashed line each side of every fold
  shows where its bend begins.
* **A piece that goes round the inside of the bend** — a lining — has
  less far to go than the shell: *Bill pocket liner goes round the
  inside of fold A and has 3.77 mm too much leather there. Cut it
  3.77 mm shorter across the fold and it lies smooth and comes level
  when shut; sewn in flat at this length it wrinkles inside the fold…*
  Once it is that much shorter the line reads *shut, it comes level*.
  A piece round the outside of a fold needs that much more instead.
  One cut too short stops short of the ends of the main piece when
  shut, one too long stands past them, and each line says by how much
  to change it. A piece that does not reach the main piece's ends — a
  strap, a patch — is told how much more leather it has than the bend
  has room for: *free at an end, it stands that much further out when
  shut; held at both ends, it wrinkles inside the fold.* Round the
  outside of a fold it is told how much more it needs: *free at an
  end, it ends that much short when shut; held at both ends, it pulls
  tight round the fold.*

The picture keeps every layer where you laid it and squeezes it to fit
round the bend; the millimetres in the report are the true ones.
Change the pieces in the drawing — the preview follows — and the
warnings go. **Make room for the fold**, in the Bifold wallet
generator, sizes the shell, the lining and the pockets that way from
the two thicknesses you give it.

Then it gives the size folded and, once every fold is shut, how much
leather a needle goes through, most and least; after that what is drawn
through what, and last the stitch holes, in up to three parts. The dot
before a count is red where the holes counted are out of line, green
where they meet and amber where they have no hole to meet (those are
left plain on the model). A line that names two pieces, or two panels
of one, says what those two do with each other, and so do its dots:
their holes can meet each other and still be red on the model, as told
below. Where the first part lists several pairs, only the count at its
head has dots.

* **Stitch holes through the layers** — the pieces lying on each other,
  pair by pair: *Shell and Lining: ● all 68 line up.* It also counts
  holes that go through a piece with no hole there. That includes a
  piece that comes between two halves only once the stack is shut, as
  long as the halves are close enough to be checked against each other
  (the next part says how close). Look out for those holes: a row more
  than 4 mm from its partner, or run off the edge of its own piece, is
  not taken to be meant for it and is not called out of line. Its holes
  are left plain on the model, and it shows only here, as holes that
  pass through a piece with no holes there where you meant that piece
  to be sewn. That piece most likely has the row to move.
* **Stitch holes where the folding brings pieces together** — pieces
  the fold shuts on to each other, like a pocket on each half of a
  wallet: *Left pocket (panel 1) and Right pocket (panel 2): ● all 26
  line up*, or, with one row 1.5 mm along from the other, *● 26 are out
  of line, by up to 1.5 mm.* Brought together means face to face, or
  with no more leather between them than twice the main piece's
  thickness (for a main piece thinner than 1 mm: 3 mm less its
  thickness, so 2.2 mm for 0.8 mm leather). Two halves that shut over a
  thicker pile of pockets are not taken to be sewn to each other, and
  their holes are not checked against each other.
* **Stitch holes of the pieces that go round a fold** — a lining with
  holes of its own can be punched to meet the shell's lying flat, or to
  meet them when shut, once its length round the bend is taken up. The
  report reads the whole stack both ways, says which reading has more
  holes meeting and how many meet in each (*… all 102 do, against none
  lying flat*), and gives each such piece's count either way. A
  lining's own two halves, where the fold brings them face to face, are
  said on its line here, not in the part above.

Where a piece goes round a fold with holes of its own, the marks on the
model and the counts of all three parts go by that one reading. In a
stack read as shut, a lining punched to meet lying flat is checked as
if it were sewn in shut, and is mostly said to be out of line; so is a
lining punched to meet when shut, in a stack read as lying flat. Punch
every lining of one stack the same way. While a row is out of line, few
holes meet either way, and the reading shown may not be the one you
punched for: the report says which it shows.

A hole is marked by its whole needle line, as on one folded piece: if
anything on the line is out of line, every hole on it is red. Each line
of the report says what its two pieces do *with each other*: a pair
that agrees but lies on such a needle line reads *● all 44 line up with
each other, 36 of them red all the same: their needle lines are out of
line elsewhere.*

A line that says holes are out of line says only that those two pieces
miss each other: not which of them is wrong, and, through the layers,
not on which half. Two things help.

A piece said to be out of line with itself across a fold has a row of
its own to move. The main piece is said so under its own name (*Shell,
panels 1 and 3: ● 12 are out of line, by up to 3.33 mm.*); a lining, on
its own line in the last part, where the fold brings its halves face to
face. Look first at which reading the last part says it shows: if it is
not the way you punched, what it says of a lining's own two halves
cannot be trusted. Move a row in the drawing and look again: once the
faulty row is right, the reading comes back to the one you punched for.

Another piece round the same fold that lines up with it throughout may
have been cut to copy it, or may only be meeting the next hole along:
move the first piece's row, look again, and move the other the same way
only if it is then out of line with it. A pocket on one half that lines
up with it agrees with it on that half only: leave the pocket, and look
at the row on the other half. If a pocket on each half lines up with
it, the report reads the same whichever half is wrong: move one half's
row, with its pocket, and look again.

Where no piece is said to be out of line with itself, look at a piece
that all the others miss while they line up with each other. Either
that piece is out, or all the others are out the same way, and the
report cannot always tell which: measure that piece's row from its edge
in the drawing, and if it is where you meant it, move the others'. With
only two pieces, or two groups of them, the report cannot tell either:
measure, move a row and look again. The preview follows.

In red, with the names and how deep, is anything that stays drawn
through something else where the leather ends up: *at rest*, when a
step of the folding is done. What the picture draws through something
only on the way through a step is said plainly, with *at rest they are
clear* — the preview turns each panel as one stiff piece, where leather
gives.

The report also names a piece the folds would part. One laid across the
end of a narrow flap's fold is bent on one side of the fold and left
flat on the other: the report says where it is parted and along how
long, and that in leather it would have to be slit there, or stop short
of the fold. A piece over the place where two folds cross is named
too, with no length: the preview cannot show how it would lie there.
Both are in plain words, and in red only where the piece also ends up
drawn into leather.

What you set is kept in the drawing with each piece — its thickness,
its leather, where it lies — and a run of changes is one **Undo** in
the main window. Version 0.4.13 and earlier open such a drawing, but
do not know these three things and leave them out when they save it:
the pieces are unharmed, the stack is gone.

**What it doesn't do.** A piece is shown lying flat on the highest
thing under it — it isn't bedded down over a step. A piece with a fold
of its own (a hemmed pocket) goes on unfolded. Pieces sewn at an angle
— gussets — can't be put on. Pieces are placed with the buttons and
typed numbers, not dragged in the picture. And it won't punch one
piece's holes through the pieces under it for you.

### Generators

**Edit → Generate** drafts whole parts from a few numbers and places
them at the view centre: **Card pocket stack**, **Zipper opening**,
**Strap / belt** (round, English-point or square tip, buckle-tongue slot,
turn-back fold, hole ladder), **Box gusset** and **Curved gusset** (strip
length worked out from the body, with corner folds or curve marks),
**Bifold wallet** (shell, spine fold, bill liner and a pocket stack per
side; give it the **Shell leather** and the **Lining and pocket leather**
and tick **Make room for the fold** to have the spine, the lining and
the pockets sized for the bend those leathers need), **Key tab**
(fold-over ring tab with rivet holes) and **Hemmed pocket (folded
edge)** (cut taller by the hem plus its bend allowance, mouth left
unsewn). Every dialog remembers your last values. The bifold and the
card pocket stack arrive [put together](#putting-pieces-together),
ready to look at in the 3D assembly preview, and the others arrive
grouped, so that their pieces move as one; folds that close a piece
on itself — the wallet's spine, the key tab's ring fold, the strap's
turn-back — fold to the back, so the grain ends up outside.

## 8. Precision drawing: snapping and guides

Two independent toggles in the top toolbar:

* **Nodes** — snap to real geometry: endpoints, edge/arc midpoints, shape and
  arc centres, circle quadrants, stitch-hole centres, intersections — and the
  midpoints of the *sub-segments* an intersection carves out (bisect a line
  with a guide and you can grab its quarter points). Construction lines snap
  anywhere along their body. There are **no** phantom bounding-box points.
* **Grid** — snap to the grid (size selectable next to the toggle, default
  1 mm). Turn Grid off to snap purely to geometry.

Both apply while **drawing**, while **moving**, and while dragging a **node**
in node editing (§6). A marker shows the snap point and the status bar names
it (*endpoint*, *midpoint*, *centre*, *intersection*, *on line*…). When your
cursor lines up with another object's node or centre while drawing, a dashed
**alignment guide** appears and the point locks to that x/y —
Illustrator-style smart guides.

**Ending on an edge.** While you draw a line, the next point of a polyline,
seam or pen path, a measurement, or an arc, the point you're placing also
snaps to where the dashed preview **crosses another outline** near the
pointer, anywhere along an edge, not just at its corners or midpoint
(marked as an *intersection*). So a line or arc can end exactly on the
edge it runs into. A 3-point arc's end lands where the arc it shows goes
through the edge, so it keeps the curve you saw. A centre arc's end lands
where its circle does. The crossing is worked out on the outline's true
lines and curves, so an arc ended on a circle lies on that circle, ready to
Trim or Join. Corners, midpoints and centres still win when the pointer is
near one. The first point of a shape doesn't stick to edges.

While dragging a whole shape, it snaps by **one** of its own points: the
corner, end, midpoint or centre nearest where you grabbed it, onto the
target nearest that point. A circle snaps by its **centre**, so you can drop
it exactly onto a centre point without any extra construction. Grabbed by
one of its stitch holes, a piece snaps by that hole's **centre**: drop it on
another piece's hole to register the two rows of stitching. Nothing else
on the shape snaps, so it never jumps to a target far from the pointer.
With no point near, that point lands on a **construction line** anywhere
along it, as a point you're drawing does (open lines and seams too), so a
piece, or a piece grouped with its own construction line, can be laid
along a guide. A construction line you drag snaps by the spot where you
grabbed it, unless you grabbed it near an end or its middle. A resize grip
lands on a construction line the same way.

A third toggle, **Perfect fit**, snaps *sizes* instead of points: with it on, a
resize grip on a stitched rectangle, circle or oval jumps between the sizes
at which every stitch gap is exactly the pitch (see *Perfect fit* in §7).
While it's sizing a piece, that grip ignores node snapping.

---

## 9. Modify tools: trim, break, weld, offset, array

* **Trim** (`X`) — click the part of an outline you want gone; it is cut back
  to where it crosses other geometry, like Fusion 360 / LightBurn trim. The
  doomed piece highlights red on hover, drawn right on the outline. Cuts land
  on the true lines, arcs and curves, so a trimmed end sits exactly on the
  outline it was trimmed to. Arcs survive trimming as arcs. A line drawn to
  end on an outline counts as meeting it even if it stops a hair short or
  runs a hair past (up to 0.05 mm), and the trimmed outline then ends exactly
  at that line's end: the two share one point, ready to join or fillet. A
  crossing within 0.3 mm of the free end of the piece you trim doesn't leave a
  sliver behind; it goes with the span you click (click the sliver itself to
  remove just that).
* **Break apart** (`Ctrl+B`) — explode a shape into its individual edges
  (lines and arcs), each independently movable.
* **Node editing extras** — while editing nodes, **right-click a node** for
  *Remove node (keep the curve)*: the two edges either side merge into one
  that keeps the outline's character (two arcs on one circle stay a single
  arc; a curve stays a curve) instead of straightening, and *Open / Split
  the path here* breaks the path at that node. **Right-click an edge** for
  *Make this edge straight / an arc / a curve*. Alt-click a node still
  removes it the quick way.
* **Join / weld** (`Ctrl+J`) — select several touching segments and weld them
  back into one continuous path (arcs kept). Only **Cut**-layer pieces are
  joined; score / engrave / stitch lines in the selection are left alone, so
  you can select a whole broken-apart piece and only its outline welds. Loose
  holes in the selection go back to the piece they lie inside, so **Break
  apart, select it all, Join** brings a stitched piece back whole, holes
  attached, as one undo step.
* **Offset / seam allowance** (`Ctrl+Shift+O`) — create a parallel copy of the
  selected outline: positive = outward, negative = inward. Use it for seam
  allowances, linings, or an outer glue line. Circles and (rounded)
  rectangles offset to true circles / rounded rectangles; other outlines
  become polygons with mitered corners. For a visual, cursor-driven version
  use the **Offset outline** tool (`8`): click the shape, move inside or
  outside, click to place (or type the distance and press Enter).
* **Boolean operations** — select two or more **closed** shapes:
  **Union (merge shapes)** (`Ctrl+U`) welds them into one outline;
  **Subtract (bottom − top)** (`Ctrl+Shift+U`) removes the upper shapes from
  the bottom one (Illustrator "Minus Front" — the shape drawn first is the
  one that survives); **Intersect** keeps only the overlap. The result keeps
  the bottom shape's layer and stitching (holes re-fit to the new outline).
  Subtracting a shape that sits *fully inside* leaves it as a cutout ring —
  which is exactly what the laser needs. Shapes that merely share an edge
  (no overlap) can't be merged — overlap them slightly first. A selected
  shape that doesn't come near the bottom one takes no part and is left
  exactly as it was (the status bar says so); if none of them touch, nothing
  happens.
* **Array** (`Ctrl+Shift+R`) — repeat the selection in a **grid**
  (rows × columns at spacings) or a **circle** (count around a centre,
  optionally rotating each copy), or **along a path**: select the pieces
  AND an open line, curve or guide, pick *Along path*, and the copies are
  spaced along it (evenly, or a set distance apart), turned to follow it if
  you like. Perfect for belt holes and decorative
  punching.
* **Card pocket stack** (Edit menu) — generates every piece of a stepped
  wallet interior from real numbers: card size (bank card 85.6 × 54 pre-set),
  pocket count, reveal step, pocket depth and side allowance. Widths come out
  so a card clears the side seams; the backing panel height is computed so a
  card in the last pocket hides its bottom and shows its head. Pieces land
  bottom-aligned in a row, named `Pocket 1 (front)` … `Pocket backing`.
* **Zipper opening** (Edit menu) — a correctly-sized zip **window** (stadium
  slot) with its stitch line already running around it at your offset. Pick
  the gauge — `#3` (6 mm window), `#5` (8 mm) or `#8` (10 mm) — and the
  opening length. Slot and stitch ring arrive **grouped**, so you drag the
  pair onto your panel as one; Subtract the slot (or just cut) and sew
  through the ring.
* **Nest on sheet** (`Ctrl+Shift+N`) — pack the selected pieces (or
  everything, if nothing is selected) onto one sheet of leather. Enter the
  sheet size, an edge margin and the **gap between pieces** (8 mm to start
  with; it is a true minimum, outline to outline). The packer uses each
  piece's **real outline**, so a flap can tuck into a gusset's hollow
  instead of blocking out its whole bounding box. Anything on a piece —
  slots, hardware holes, loose stitch holes, seams, lettering, a fold line
  even if it runs past the edge — travels with it. Pieces never stay stuck
  together, however they lie when you start: overlapping pieces are laid
  out apart, a `Ctrl+G` group with several pieces in it is split (each
  piece goes on its own, taking what's on it), and an outline drawn as an
  open path round to where it began — finished a little past its start, as
  a traced or joined outline often is — is a piece, not a line.
  * **Live preview:** the pieces move on the drawing as soon as the dialog
    opens, inside a dashed orange outline of the sheet, and move again
    whenever you change a setting. The dialog reports how many pieces fit
    and how much of the sheet they take. **Apply** keeps the layout (one
    undo step) and draws the sheet as a construction rectangle (it never
    exports); **Cancel** puts every piece back exactly where it was.
  * **Many layouts, the best kept.** One pass places the pieces one after
    another, each in the lowest, leftmost pocket it fits — so where each
    piece lands depends on what went before. The nest makes dozens of passes
    (the pieces in different orders, filled row by row and column by
    column, every piece tried in all four quarter turns) and keeps the
    layout that gets the most pieces on, then the most leather, then the
    tightest. The report says how many layouts it tried and how much of the
    sheet the pieces take up. It takes a second or two; the dialog counts
    the layouts as it goes.
  * **Find the smallest sheet that takes every piece** sizes the border to
    the layout instead: it tries strips of many widths and draws the sheet
    round the layout that needs the least leather, the edge margin clear
    all round, rounded up to a whole millimetre (of two sizes within half a
    percent of each other, the squarer). The width and height become the
    most the sheet may be — the leather you have.
  * **Nesting again onto the same sheet.** Once a nest has drawn its sheet,
    the next nest goes onto that sheet (its width and height fill in from
    it). With **Leave pieces already on the sheet where they are** (on by
    default) only the pieces off it — one you dragged away, a new one —
    are fitted into the gaps, so a good layout stays as it was and a piece
    dragged off goes back in. If the gaps can't take them all, the whole
    sheet is laid out afresh, when that gets more on (the report says so).
    Untick it to lay everything out afresh anyway. Pieces you aren't nesting
    that lie on the sheet always stay put, and nothing is laid on them.
  * Pieces that don't fit stay where they were and are named in the
    report, and so are the pieces that were turned. **Allow turning
    pieces** can be turned off when grain or stretch direction matters. It
    aims for a tight, sensible layout, not a mathematically perfect one —
    nudge afterwards if you spot a better pocket.
* **Fillet / chamfer** (`6`) — with this tool active, a **radius box** and a
  **Round / Chamfer** selector appear in the top toolbar; type the radius
  (it's remembered), pick the mode, then click any corner of a polygon or
  path to round (or bevel) it with a real arc. Change the radius any time —
  it's a persistent box, no popup and no modifier keys. It also works across
  **two separate lines whose ends meet**: draw two lines into a corner (they
  snap), click the corner, and the lines are **welded into one path** with the
  arc between them — the classic draft-then-round workflow. Round an outline
  made of separate pieces corner by corner and the last corner, where the
  welded path's own two ends meet, closes it into one loop and is rounded
  like the rest. **Rounding blends
  into curves**: where a side of the corner is curved — an arc, a bezier, or
  an ellipse cut with Trim / Boolean (stored as many short straight pieces) —
  the fillet is the true tangent circle and eats as far along the curve as the
  radius needs, e.g. easing a slot line into a thumb-notch scoop. Each side
  gives up at most half of its run (all of it up to a free end), so the corner
  at the other end can be rounded too; ask for more and you get the largest
  radius that fits, with the status bar saying so. Chamfer still needs a
  straight edge on both sides. Rectangles/parametric shapes:
  just set Corner radius in Properties, or convert to nodes first (`Ctrl+K`).
  The rounded corner stays a true arc — node-edit it later, and stitching
  treats it like any rounded corner (symmetric holes about the apex).

---

## 10. Measure, dimensions and text

* **Measure** (`Q`) — click two points (they snap): the status bar shows
  length, angle, dx and dy. Nothing is added to the drawing.
* **Dimension** (`D`) — click two points: a permanent dimension annotation is
  drawn (extension lines, arrows, the measured length). If you snapped the
  ends onto a shape, the dimension is **associative**: move or resize the
  shape and the dimension follows and re-measures. Dimensions are annotations
  only — never cut, never exported.
* **Text** (`A`) — click, type your text: the glyph outlines are baked to real
  paths on the **Engrave** layer and export as engrave polylines. Select the
  text later to change its string, font, size or tracking in Properties → Text;
  the outlines re-bake as you type.

---

## 11. Layers

The Layers panel maps **colour → laser job**. A new document has:

| Layer | Colour | Role |
|---|---|---|
| Cut | red | cut |
| Stitch | blue | stitch (the holes themselves) |
| Score | green | score (folds, skiving, decoration) |
| Engrave | grey | engrave |

* **Tick / untick** a layer's checkbox to show or hide it. Hidden layers are
  **not exported**.
* Hiding **Cut** does *not* hide a shape's blue stitch holes — outline
  visibility and stitch visibility are independent, so you can inspect
  stitching alone.
* **Colour…** changes a layer's colour (that colour is what your laser
  software maps to an operation).
* **Role** tells the exporter what the layer means; **Add** creates extra
  layers if your laser workflow needs more colour channels.
* The layer dropdown in Properties moves the selected shape between layers.

---

### Locking a layer

**Layers panel → Lock** (the row shows 🔒). A locked layer still shows, still
snaps and still bounds Trim and Extend, but nothing on it can be selected,
moved, edited or deleted — lock the finished outline while you lay out
hardware and seams on top of it. **Unlock** frees it again.

### Radius dimensions

Right-click a circle, a rounded corner or any arc → **Radius dimension**:
a leader from the arc's centre labelled `R 8.0 mm` (or inches). Like
linear dimensions it's an annotation — never exported.

## 12. Saving, exporting and cutting

* **Save / Open** (`Ctrl+S` / `Ctrl+O`) — projects are plain JSON
  (`*.json` / `*.leathercad.json`). Everything round-trips: shapes, curves,
  stitching settings, baked holes, groups, dimensions, text, layers. A
  drawing that is in the library of finished pieces (§14) is saved there
  too — or only there, if you opened it from the library; the title bar
  says which.
* **File → Open recent** lists your last eight patterns (files that no longer
  exist quietly drop off). **File → New from template** starts from a complete
  example instead of a blank canvas.
* **Import SVG / DXF** (`Ctrl+I`) — bring existing patterns in as editable
  shapes. Curves flatten to fine outlines; closed contours arrive as smooth
  polygons, open ones as paths; circles/ellipses arrive as **real circles**
  (light and fast to drag, not dense polygons). **Stroke colours map onto
  your layers** (red → Cut, blue → Stitch, green → Score, grey → Engrave, or
  whatever your layer colours are; DXF colours map the same way) — and any
  **circle that lands on the Stitch layer is classified as a real stitch
  hole** automatically, so a stitched pattern round-trips cleanly. Stitching
  is off on imported outlines (enable per piece in Properties). SVG paths
  (beziers, arcs, group transforms) are supported, and on the DXF side lines,
  circles, arcs, ellipses, **splines** (the NURBS curves Rhino writes for
  anything freeform), polylines with bulge arcs, and **block references**
  (INSERT, including arrays) — expanded in place rather than dropped.
  Millimetre scale comes from the SVG width/viewBox (px assumed 96 dpi); a
  DXF is scaled from its `$INSUNITS` header, so a **model drawn in inches
  arrives at the right size** (a unitless file is assumed to be mm). Entities
  drawn or mirrored from the back carry a flipped extrusion direction, which
  is resolved to world coordinates — without it those pieces land mirrored
  against the rest of the pattern. A DXF layer literally named Cut, Stitch,
  Score or Engrave is honoured when the colour didn't match one of yours.
* **Circles → stitch holes** (Edit menu) — manually reclassify any selected
  circles as loose stitch holes (for imports where hole colour didn't match a
  layer); then select everything and press `Ctrl+Shift+A` to attach each
  one to the piece it's inside.
* **Your work is safe.** A `•` in the title bar means unsaved changes; closing
  then asks whether to save. Unsaved work is also **auto-saved every two
  minutes**, and if the program (or your computer) ever dies, the next launch
  offers to **recover** exactly where you were. If something goes wrong
  internally you get a plain-language dialog — your work is auto-saved first,
  and the technical details land in an error log you can send along with a bug
  report.
* **Export SVG** (`Ctrl+E`) — millimetre-accurate, hairline strokes,
  coloured by layer, and **grouped by piece**: each piece is one group, its
  holes first and its outline last, so it is cut free only after its holes.
  Pieces you grouped with `Ctrl+G` (a pocket with its engraved label, say)
  are one group around them, and loose holes, seams and score / engrave
  lines come before anything cut. The export dialog's **Group the file**
  choice offers **By layer** instead: one named layer each for the holes,
  any score / engrave layers and the outline, as Inkscape layers. Ideal for
  LightBurn, Inkscape, or a browser preview.
* **Export DXF** — R12 DXF. Outlines are written as connected **POLYLINE**s
  (closed shapes carry the closed flag), so LightBurn / Illustrator /
  QCAD import each piece as one contour, not loose segments.
* Stitch holes export as real circles (or slit lines) sized from your hole
  style — cut them straight through, and they match your iron.
* Construction lines and dimensions are never exported.

* **Kerf compensation** — the laser burns away a thin line of material (the
  *kerf*), so uncompensated pieces come out slightly small and holes slightly
  big. Set your laser's kerf in the toolbar **kerf** box (typically
  0.1–0.3 mm; cut a 20 mm test square and measure to find yours). On SVG/DXF
  export, outer cut lines grow by half the kerf, nested cutouts (slots,
  hardware holes) and stitch holes shrink — so everything comes out
  **drawn-size**. The value is saved with the document. Leave it at 0 if you
  prefer to set kerf in your laser software instead — **never both**.
  Kerf assumes a cut layout (pieces side by side); 1:1 printing is never
  kerf-compensated.

**Typical LightBurn workflow**: Export SVG → drag into LightBurn → each piece
arrives as **its own group, outline and holes together**, ready to move or
nest. Groups you made in Stitch Hero stay groups; nothing needs ungrouping
and regrouping. The blue holes land on LightBurn's layer **C01** and the red
outline on **C02**, so the holes come first in LightBurn's layer list and are
cut first (small holes: slow speed, full power works well); green becomes a
light score, grey an engrave. A LightBurn group can hold shapes of several
layers, and LightBurn cuts layer by layer by default (*Order by layer* in
its Optimization Settings), so grouping by piece doesn't change the cut
order. LightBurn files an SVG's shapes into its layers by **colour** and
doesn't read layer names from the file, so its layers show as C01 / C02. To
see them as *holes* and *outline*, name those two layers once in LightBurn
(with your speeds and powers) and save that as your starting project: every
Stitch Hero SVG you import into it lands on those named layers. (The stock
stitch blue is written as LightBurn's own blue, `#0000FF`; a stitch colour
you pick yourself is written as it is.)

---

### What the export contains

Export SVG / DXF first asks **what** to export: outlines, stitch holes and
lettering can each be left out (a holes-only file for a second pass, say),
and **Selection only** exports just what's selected. For an SVG, **Group
the file** picks **By piece** (the default: each piece with its own holes)
or **By layer** (named layers, for Inkscape); the choice is remembered.
Arcs and curves are
written as **true arcs and curves** — SVG `A` / `C` path commands, DXF
bulge polylines — so LightBurn gets smooth geometry and small files; with
kerf compensation on they go out as the compensated polylines instead.

## 13. Printing at 1:1

Two ways, both guaranteed true to scale (1 mm on paper = 1 mm in the pattern):

* **File → Export PDF (1:1)…** — writes a PDF.
* **File → Print (1:1)…** (`Ctrl+P`) — straight to the OS print dialog.

Both open the same options first, remembered for next time:

* **Paper** (PDF only; when printing, the print dialog picks it): A4, US
  Letter, US Legal, A3, Tabloid, A2–A0 or a custom size (a plotter roll),
  portrait or landscape.
* **Layout**
  * **Nested** (the default) packs the pieces onto as few pages as they'll
    go, by their real outlines, at least the **Space between pieces** apart
    (8 mm unless you change it), outline to outline. **Turn pieces 90° where
    that saves paper** can be unticked when every piece must keep its
    direction. A piece that fits on a page is printed **whole on one page**,
    so it can be cut out without taping. A piece too big for a page is
    **tiled** across as few pages as it needs, and other pieces fill the
    spare room on those pages, each still whole on one page. Pieces travel
    with what's on them, as in **Nest on sheet** (§9): a `Ctrl+G` group
    stays together, and slots, holes, seams, lettering and fold lines stay
    on their piece. Your drawing isn't changed.
  * **As drawn** prints the drawing as it's laid out, tiled across pages;
    pages with nothing on them are left out.
* **Header, footer and first page.** The **Pattern name** (it starts as the
  file's name) heads every page, with the **Designer** on the right. The
  **Footer note** (a copyright or licence line, say) runs along the bottom
  of every page, beside the page number. Tick **Details page first** for a
  cover page with:
  * squares of 50 mm and 1 inch, to check the print's scale;
  * a **cutting layout**: the pieces on one piece of leather, drawn small
    beside the squares and numbered as in the list of pieces. Pick it under
    **Cutting layout**:
    * **Best fit** (the default) searches for the smallest piece of leather
      every piece fits on, with the **Edge margin** you set clear all round
      and the **Space between pieces** between them — as Nest on sheet's
      smallest sheet does, for a few seconds more. A long thin strip is
      passed over for a squarer piece unless it saves a lot of leather. If
      your drawing has a Nest on sheet layout holding every piece, with that
      margin and gap and needing no more leather, that's the one shown.
    * **As laid out with Nest on sheet** shows the sheet Nest on sheet drew
      on your drawing, just as it is: its size and edge margin, and the
      pieces on it (it says so when some aren't). Use it for a layout
      you've arranged by hand;
  * pieces to cut, stitch holes, the largest piece, the leather in the
    pieces and the leather to buy (at the hide yield set in the Job
    estimate), the size of that piece of leather, the stitching (spacing
    and hole size, per iron), and the number of pattern pages;
  * a list of the pieces: how many of each to cut (copies of a piece share
    a line), size, stitch holes and the pages they're on.

  Every piece counts, copies included — even a copy left on top of the
  original, or a lining laid on its outer: an outline inside another is a
  piece of its own when it's nearly as big (85 % of it or more), and a hole
  cut out of it — a slot, a thumb hole, a window, the middle of a ring —
  when it's smaller. A piece drawn on another is printed apart from it, as
  its own pattern piece. (A pocket drawn where it's sewn on is smaller than
  its panel, so it reads as a hole in it, as a laser would cut it: draw
  pockets apart from the panel.) The
  stitching lists the irons the holes are really punched at: holes you
  placed by hand and attached to a piece are measured, so a spacing nobody
  punched never shows up.

* **Keep a copy in the library** (PDF only) files the PDF with the
  pattern in the library of finished pieces (§14), where a picture of the
  finished piece and your notes on it can join it.

Every piece is printed with its **name** in it: give a piece one in
**Properties → Name** (unnamed pieces are numbered). Several selected pieces
can be named at once.

Tiled pages say in their header which row and column they are. Each has
corner crop marks and a light border; where the next page overlaps it, a
dashed line shows where that page's border goes, and the overlap names the
page that joins there. Trim the left and top edges of a page along its
border, lay it on the dashed line of the page to its left (or above), and
tape.

> **Important:** in your PDF viewer's print dialog choose **Actual size /
> 100 %** — never "Fit to page". Every pattern page's footer gives the size
> of its border box (e.g. "this box is 190 × 265 mm"); measure it, or the
> squares on the details page, to confirm your printer isn't scaling.

---

## 14. The library of finished pieces

**File → Library of finished pieces…** (`Ctrl+L`) keeps what you've made:
for each piece a photograph or several, your notes, the pattern it was cut
from and that pattern's 1:1 PDF. It's where you look up what leather and
thread a piece took, print its pattern again, or start the next one from
it. (The *Parts library* of §3 is a different thing: shapes to draw with.)

![The library: the pieces on the left, the chosen one on the right](library.png)

The pieces are on the left, the latest made first; click one to see it on
the right. **Search** looks through names, notes and dates.

**Putting a piece in**

* **File → Add to library…** puts the drawing you have open in the
  library and opens the library on it, with its name ready to change and
  a large space asking for photos of the finished piece. From then on the
  drawing *is* that piece's pattern: saving it keeps it there (see
  *Working on a pattern in the library*, below).
* Or tick **Keep a copy in the library** when you export the 1:1 PDF
  (§13): the PDF is filed with the pattern, in an entry made for it if it
  has none. The box stays as you left it for the next pattern.
* Or press **Keep this view in the library** in the 3D assembly preview:
  a drawing that isn't in the library yet is put in, with a picture of it
  in 3D (see *A 3D view*, below).
* Or press **New entry** for something that has no drawing — made from a
  bought pattern, say — and give it its pictures and notes.

**Photos of the finished piece.** Photograph the piece with whatever you
have and get the pictures onto this computer (a phone's photo app, AirDrop,
email or a synced folder all do). A piece with no picture shows a large
space that asks for them: **click it** to choose them, or **drag the files
onto the window**, or copy a picture and **paste** it (`Ctrl+V`) —
**Add photos…**, under the picture, does the same at any time. Pictures
dropped on the window when no piece is chosen start an entry of their own.
The first photo is the piece's **cover**, the one shown on the left: to
change it, click another in the strip under the large picture and press
**Make cover**. Double-click the large picture to open the file itself.
On the left, a piece with no picture yet is shown by its pattern, drawn
small.

> JPEG, PNG, WebP, GIF, BMP and TIFF pictures are shown. The HEIC
> photographs an iPhone takes are kept with the piece, but Windows can't
> show them here: set the phone's camera to *Most Compatible* (Settings →
> Camera → Formats), or save the photograph as a JPEG first.

**A 3D view.** In the 3D assembly preview (View → 3D assembly preview…),
fold and turn the model as you want to see it and press **Keep this view
in the library**. A picture of it — the leather alone, without its fold
lines, letters or hole marks — is kept with the drawing's piece, beside
the photos; press it again for another. A drawing that isn't in the
library yet is put in first, once you say so. A 3D view is marked **3D**
on the wall and in the strip, and says so under the large picture. Your
photos come before the 3D views: the first photo you add takes the cover
from a 3D view, unless you chose that view as the cover yourself.

**Name, date and notes.** Type them in. They are kept as you type: there
is nothing to save. The date is the day you made the piece; the notes are
for whatever you'll want to know next time — the leather and its
thickness, the thread, the hardware, how the edges were finished, how long
it took, what you'd do differently.

**Working on a pattern in the library**

* **Open** opens the piece's pattern in the main window, and closes the
  library. It is that piece's drawing: the title bar shows the piece's
  name, *Card wallet (in the library)*, and **File → Save** (`Ctrl+S`)
  keeps your changes in the library — there is no file to choose. Closing
  with changes not saved asks whether to save them to the piece. Renamed in
  the library, the title bar follows. A drawing you put in with **Add to
  library** is the same from then on.
* A drawing that has a file of its own and is in the library — you added
  it from its file — is saved in both, and its title bar says *(also in
  the library)*. Opened from that file another day, it is still the
  piece's. (Once the piece's pattern has been changed and saved in the
  library alone, the file is an old copy, and opening it no longer brings
  it back over the library's.)
* **Save As…** makes the drawing a file of its own: from then on it is
  that file's, and the piece in the library keeps the pattern as it was
  last saved there.
* **Open a copy** opens a copy of the pattern as a new, untitled drawing,
  to start another piece from it. The piece keeps its own as it is; add
  the new one to the library as a piece of its own.
* **Use the open drawing** makes the drawing open in the main window the
  piece's pattern — for an entry started without one, or another drawing
  to take its place (it asks first). From then on, saving that drawing
  keeps it there.
* In the **1:1 PDF** row, **Make…** makes the PDF from the piece's own
  pattern, with the print options of §13, and keeps it with the piece.
  When the pattern has been changed since the PDF was made, the row says
  so in amber and the button reads **Make again…**. **Attach…** keeps a
  PDF you already have instead (so does dropping one on the window);
  **Open** shows it in your PDF viewer, to print again.
* A drawing that is in the library knows its piece: export its PDF again,
  and **Keep a copy in the library** is already ticked and names the
  piece. The drawing as it now stands and the new PDF take the place of
  the ones kept with the piece, so the two always match.
* **Nothing is lost when a pattern or PDF is replaced.** The one the
  piece had is moved into a folder called *earlier* inside the piece's
  folder (**Show folder**), named for the day it was put in — so the
  pattern a finished piece was really cut from survives your going on
  changing the drawing. Save as often as you like: one put in today is
  simply replaced, so *earlier* keeps the last of each day it was saved
  on. An earlier one opened from that folder is a drawing of its own,
  not the piece's.

**Where it's kept.** The library is an ordinary folder on this computer —
*Stitch Hero Library*, in your Documents — holding one folder for each
piece, with its pictures, pattern and PDF as ordinary files and a small
`item.json` for the name, date and notes. Nothing is sent anywhere.
**Show folder** opens a piece's folder; pictures or a PDF you put there by
hand are taken in the next time the library is opened. **Library folder…**
keeps the library in another folder — one that is backed up, or one that
OneDrive, Dropbox or iCloud keeps the same on your other computers — and
offers to move the pieces there.

**Delete entry…** sends a piece's folder to the recycle bin, with its
pictures, pattern and PDF. If its pattern is open in the main window, the
drawing stays open there, saved nowhere now: save it as a file to keep it.

---

## 15. Tutorial 1 — a stitched card holder

A classic first project: a two-pocket card holder, 105 × 70 mm.

1. **Back panel.** Press `R`, click twice roughly, then type Width **105**,
   Height **70** in Properties. Set **Corner radius 6**.
2. **Stitching.** In the Stitching box pick your iron (say 3.85 mm). Inset
   **3.5**. Note the readout: chord spacing should hug 3.85 mm.
3. **Pocket.** Press `R` again and draw a second rectangle; type **105** wide
   × **45** high, corner radius **6**. Drag it over the back panel — watch the
   alignment guides — until its bottom edge snaps flush with the back panel's
   bottom edge.
4. **Only stitch what's sewn.** The pocket's top edge is an open mouth — it
   isn't sewn. Simplest robust approach: select the pocket and **untick
   Stitching**; the back panel's perimeter holes are the ones you sew through,
   and both layers get identical holes because both pieces are cut with the
   *same* hole positions from the back panel. For differently-shaped pieces
   sharing an edge, use a **shared seam** instead — see Tutorial 3.
5. **Check.** Press `Q` and click two neighbouring holes: the status bar
   should read your exact pitch.
6. **Export.** `Ctrl+E` → SVG (or DXF) → your laser software. Cut the two
   pieces; the holes line up by construction.

## 16. Tutorial 2 — a curved key fob with the pen tool

1. Press `B` (Pen). Click at the top to start. Click-drag the next few points
   to pull smooth curves around a teardrop outline; finish by clicking the
   first anchor to **close** it.
2. Double-click the outline to refine: drag the green handles until the curve
   is fair. `Esc` to finish editing.
3. The curve already has stitching — set the pitch and inset. Note how the
   chord-spaced holes stay iron-true around the bends.
4. Press `H` and click once at the top to add a **hardware hole** for the key
   ring (set its diameter in Properties).
5. Select the outline and press `Ctrl+M` — **Make back piece**. A mirrored
   copy appears with back-to-back matching holes. Move it beside the front.
6. `Ctrl+E`, cut both, stitch them back to back.

## 17. Tutorial 3 — two pieces sharing one seam

When two *differently shaped* pieces (say a gusset and a body) share a seam,
both must be pierced with **identical** holes or nothing lines up. That is
what the **Stitch line** tool is for.

1. Draw the two overlapping outlines (turn their own Stitching **off** along
   the shared edge region if you prefer — the seam supplies those holes).
2. Press `M` (Stitch line). Click along the shared edge — the points snap to
   the outlines — and double-click / `Enter` to finish.
3. Select the seam: the Properties panel shows **Seam stitching** — set the
   iron/pitch. The seam is drawn once, in world space, so *every* piece under
   it receives exactly the same holes.
4. Both exported pieces carry identical seam holes — guaranteed registration.
5. To fine-tune a seam's path later, double-click it and drag its nodes.

---

## 18. Keyboard shortcuts

### Tools

| Key | Tool |
|---|---|
| `S` | Select / Move |
| `R` | Rectangle |
| `O` | Rounded rect |
| `E` | Ellipse |
| `C` | Circle (centre + radius) |
| `2` | Circle (2-point diameter) |
| `3` | Circle (3-point) |
| `4` | Arc (3-point) |
| `5` | Arc (centre) |
| `P` | Polygon |
| `B` | Pen (bezier curve) |
| `L` | Line |
| `G` | Construction line |
| `H` | Hole |
| `T` | Slot |
| `K` | Score line |
| `M` | Stitch line (seam) |
| `X` | Trim to intersections |
| `6` | Fillet / chamfer corner |
| `7` | Extend to intersection |
| `8` | Offset outline |
| `A` | Text |
| `Q` | Measure |
| `D` | Dimension |

### Commands

| Shortcut | Command |
|---|---|
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` / `Ctrl+Shift+S` | New / Open / Save / Save As |
| `Ctrl+E` | Export SVG |
| `Ctrl+P` | Print (1:1) |
| `Ctrl+L` | Library of finished pieces |
| `Ctrl+Z` / `Ctrl+Shift+Z` | Undo / Redo |
| `Ctrl+D` | Duplicate |
| `Delete` / `Backspace` | Delete selection |
| `Ctrl+A` | Select all |
| `Ctrl+G` / `Ctrl+Shift+G` | Group / Ungroup (move together) |
| `Ctrl+Shift+A` | Attach holes to shape |
| `Ctrl+K` | Convert to editable nodes / Edit nodes |
| `Ctrl+B` | Break apart into segments |
| `Ctrl+J` | Join / weld segments |
| `Ctrl+Shift+O` | Offset / seam allowance |
| *(Edit menu)* | Snap to perfect fit: every gap exactly the pitch |
| `Ctrl+Shift+R` | Array (grid / circular) |
| `Ctrl+Shift+N` | Nest on sheet |
| `Ctrl+Shift+3` | 3D assembly preview |
| `Ctrl+Shift+P` | Parameters |
| `Ctrl+M` | Make back piece (mirror) |
| `Shift+H` / `Shift+V` | Flip horizontal / vertical in place |
| `Ctrl+Shift+E` / `Ctrl+Shift+M` | Scale… / Move by… |
| `Ctrl+]` / `Ctrl+[` | Rotate selection 90° clockwise / counter-clockwise |
| Arrow keys | Nudge 1 mm (Shift 10 mm, Ctrl 0.1 mm); in inches 1/16 in (Shift ½ in, Ctrl 1/64 in) |
| `F` | Fit view to content |
| `Ctrl+1` / `Ctrl+2` | Properties / Layers panel |
| `Esc` | Drop typed values; again: cancel the in-progress shape (a line ends, kept); again → Select tool |
| `Tab` / `Shift+Tab` | While drawing: keep the typed value, next / previous box |
| `Enter` | While drawing: place the point the boxes give; with nothing typed, end a line / polygon / seam |
| `Ctrl` (held) | Place a point, or drag a node, without snapping |
| `Shift` (held) | 0/45/90° ortho lock while placing or node-dragging |
| `Alt`+click | Select the next item under the pointer (things on top of each other) |

---

## 19. Troubleshooting & FAQ

**The program crashed / my computer died — is my work gone?**
No. Unsaved work is auto-saved every two minutes (and again the instant any
internal error is caught). Just relaunch: you'll be offered the recovered
copy. Say yes, then `Ctrl+S`.

**A "Something went wrong" dialog appeared. Now what?**
Your work was auto-saved before the dialog appeared, and you can usually keep
working. The dialog names an error-log file — if the problem repeats, send
that file with a description of what you clicked.

**Stitch Hero says it couldn't find out whether a newer version is out.**
It couldn't reach stitch-hero.com: usually the computer is offline, or a
firewall lets only the browser go online. Nothing else is affected — look
at stitch-hero.com in the browser instead.

**Where do I report a problem or ask for a feature?**
In the Stitch Hero group on Facebook: **Help → Report a problem…** or
**Help → Suggest a feature…** writes the post for you.

**My printed pattern is the wrong size.**
Print at **Actual size / 100 %**, never "Fit to page". Measure the reference
box printed on every page.

**My laser-cut pieces come out slightly small / holes slightly big.**
That's the laser's **kerf** (the width of the burn). Set it in the toolbar
**kerf** box: exports then grow outer cut lines and shrink cutouts/holes by
half the kerf, so pieces come out drawn-size. Find your kerf by cutting a
20 mm square and measuring it (kerf = 20 − measured, typically 0.1–0.3 mm).
If you already apply kerf in your laser software, leave the box at 0 —
compensating twice over-corrects.

**I can't select a shape by clicking inside it.**
By design — shapes are selected by their **outline**, so stacked pieces stay
reachable. Click the edge.

**Clicking an item selects/moves other things too.**
It's in a **move-group** — that's the point of `Ctrl+G`. Select it and press
`Ctrl+Shift+G` to ungroup.

**The Fit dropdown seems to do nothing.**
It has two settings. **Fit to corners & ends** is the default and is what you
want almost always; **Exact pitch** marches at the raw pitch and lets the
closing gap float — switch between them and watch the readout's min–max
spacing. (Older versions listed `endpoints` and `closed` as well; they were
the same thing as the fitted mode on every shape, so they are gone.)

**Corners / Symmetry are greyed out, or Inset / Backstitch are missing.**
They only apply where the engine can use them: Inset, Corners and Symmetry on
a **closed** outline, Backstitch on the two ends of an **open** run (a seam, an
open path, or a piece with an unsewn edge). The tooltip on each says so.

**Zoomed way out, my stitch holes look like square dots.**
Intended: once a hole is smaller than about two pixels on screen it is drawn
as a dot instead of a circle — visually identical at that size, but it keeps
huge patterns (tens of thousands of holes) smooth to pan and drag. Zoom in
and the real circles/slits come back.

**Turning off the Cut layer hid my piece but the blue holes stayed.**
Intended: outline visibility and stitch visibility are independent, so you
can inspect either alone. Hide the Stitch layer to hide holes.

**My double-click doesn't finish the pen curve.**
Use **right-click** or `Enter` — a double-click only registers if both clicks
land on the same spot quickly. (Double-click is still what *edits* a finished
curve.)

**I closed the Properties/Layers panel and can't get it back.**
View → Properties panel (`Ctrl+1`), Layers panel (`Ctrl+2`), or
View → Reset panels.

**Holes don't match my pricking iron.**
Use the **Iron** preset dropdown rather than guessing a pitch, and check the
readout: chord spacing (not arc spacing) is what matches iron teeth. Leave
**Fit** on *Fit to corners & ends* so corners get whole holes.

**Where did my construction lines go in the export?**
Construction lines, measurements and dimensions are drawing aids — they are
never exported or cut.

**The status bar says "on line" while I drag — what is that?**
You're snapped to the nearest point *along* a construction line's body (not
just its endpoints).

---

## 20. Glossary

| Term | Meaning |
|---|---|
| **Pitch** | Straight-line distance between neighbouring stitch holes — the tooth spacing of your iron. |
| **SPI** | Stitches per inch. `SPI = 25.4 / pitch`. 3.85 mm ≈ 6.6 SPI. |
| **Chord spacing** | Straight-line hole spacing (what an iron makes). This program's default and its whole reason to exist. |
| **Arc-length spacing** | Spacing measured along the curve (what most software does; wrong for irons on curves). |
| **Inset** | Distance from the cut edge in to the stitch line. |
| **Fit** | Nudging the pitch a few % so whole holes land on corners and seam ends. |
| **Kerf** | Width of material the laser burns away. Set it in the toolbar **kerf** box and exports are compensated automatically (or leave 0 and compensate in your laser software — never both). |
| **Seam / stitch line** | A standalone run of holes shared by several pieces for perfect registration. |
| **Back piece** | A mirrored copy whose holes line up with the original back-to-back. |
| **Score** | A shallow, non-through laser line: fold guides, skive marks, decoration. |
| **Engrave** | Raster/vector marking of the surface, e.g. lettering. |
| **Backstitch** | Re-sewing back through the last few holes of a seam to lock the thread. |
| **Construction line** | A dashed reference guide used for snapping; never exported. |
| **Stack** | Pieces laid on each other in the 3D assembly preview the way they will be sewn, each at its own leather thickness. |
| **Main piece** | The piece of a stack the others are placed against; the stack folds along its fold lines. |
