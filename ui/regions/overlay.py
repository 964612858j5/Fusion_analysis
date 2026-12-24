"""The Regions overlay (docs/region_qc_module_plan.md §2): ONE transparent
widget above the viewer's GL picture that draws every shape, label, handle,
numbering line, and is the ONE input path.

Placed like Step1's `MontageOverlay` (ui/step1_presegmentation/
montage_view.py:75-118): a child of the viewer's viewport, transparent for
the mouse, raised after the GL layer (which raises itself on every
resize), mapping level-0 to its pixels through the viewer's ViewBox.

Input: an event filter on that viewport. A left press the tool takes
(`ToolController.press`) is consumed with its moves and release; anything
else goes on to pyqtgraph, which pans / zooms / right-clicks as in Step1.
A left press + release without movement is a click for the tool. The
wheel goes to the tool only while it wants it (the numbering band).

Drawing (§10.5): the outlines and labels are painted into a cached
picture, redrawn only when they or the view change; what follows the
mouse (the polygon being clicked, a marquee, the ellipse, the transform
box) is painted over it on every move.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence

import numpy as np

from ...qt import QtCore, QtGui, QtWidgets
from ...qt import flag_value
from ...qt.QtCore import Qt

from ...core.regions import transform as T

LABEL_MIN_PX = 14            # a shape smaller than this on screen gets no label
#: Outline widths in screen pixels (the user, 2026-11-12, item 10): a bound
#: core and an exclusion are drawn this thick; a selected shape at least
#: this, over a white halo this much wider.
BOUND_WIDTH = 3.0
SELECTED_WIDTH = 3.0
SELECTED_HALO = 2.0
#: The screen-space hatch (item 11): line width and spacing in screen
#: pixels, the same at every zoom (fewer lines on a smaller shape), over a
#: translucent fill of the hatch colour so the colour holds when few fit.
HATCH_WIDTH = 1.5
HATCH_SPACING = 10.0
HATCH_FILL_ALPHA = 0.18


def paint_screen_hatch(p, poly, br, color, fill_alpha=HATCH_FILL_ALPHA):
    """Fill `poly` (widget pixels) with `color` at `fill_alpha`, then
    diagonal lines HATCH_WIDTH wide every HATCH_SPACING pixels, clipped to
    it; anchored at its on-screen corner, so they move with the shape."""
    base = QtGui.QColor(color)
    p.save()
    fill = QtGui.QColor(base)
    fill.setAlphaF(float(fill_alpha))
    p.setPen(Qt.NoPen)
    p.setBrush(fill)
    p.drawPolygon(poly)
    path = QtGui.QPainterPath()
    path.addPolygon(poly)
    path.closeSubpath()
    p.setClipPath(path, Qt.IntersectClip)
    pen = QtGui.QPen(base, HATCH_WIDTH)
    pen.setCapStyle(Qt.FlatCap)
    p.setPen(pen)
    x0, y0, w, h = br.left(), br.top(), br.width(), br.height()
    k = 0.0
    while k <= w + h:                                  # "/" lines across the box
        p.drawLine(QtCore.QPointF(x0 + k, y0), QtCore.QPointF(x0 + k - h, y0 + h))
        k += HATCH_SPACING
    p.restore()
CLICK_SLOP_PX = 4


class _Shape:
    """One static shape, prepared once per `set_items`.

    The paint path must not re-read the raw Python polygon lists on every
    frame: panning and zooming invalidate the static picture on every step,
    and that is exactly when a per-point Python→Qt conversion shows up. The
    point array and the level-0 bounding box are all `_paint_static` needs.
    """

    __slots__ = ("item", "pts", "bbox")

    def __init__(self, item):
        self.item = item
        poly = item.get("polygon") or ()
        pts = np.asarray(poly, dtype=np.float64).reshape(-1, 2)
        self.pts = pts
        if pts.size:
            x0, y0 = pts.min(axis=0)
            x1, y1 = pts.max(axis=0)
            self.bbox = (float(x0), float(y0), float(x1), float(y1))
        else:
            self.bbox = (0.0, 0.0, 0.0, 0.0)


class RegionsOverlay(QtWidgets.QWidget):
    def __init__(self, graphics, view_box, controller, label_min_px=LABEL_MIN_PX):
        viewport = graphics.viewport()
        super().__init__(viewport)
        self.setObjectName("regions_overlay")
        self.graphics, self.vb, self.controller = graphics, view_box, controller
        self.label_min_px = label_min_px          # a shape smaller than this on screen gets no label
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.items: List[Dict] = []
        self.selected: set = set()
        self.handles_for: Optional[Sequence] = None
        self.vertices_for: Optional[Sequence] = None
        self.draft: List = []
        self.order_labels: Dict = {}
        self.line = None
        self.circle = None
        self._press = None            # (pos, claimed, space-pan)
        # the keyboard modifiers of the last press, as the system sent them
        # with it (a controller that needs more than Ctrl reads them)
        self.press_modifiers = 0
        self._static = None           # (key, QPixmap): the outlines and labels as last painted
        self._shapes: List[_Shape] = []   # prepared in `set_items`
        self._items_ver = 0
        self._cursors = {}
        self._space = False
        self.marquee = None
        self.live = None              # the shape under a pending transform, drawn over the cache
        viewport.setMouseTracking(True)       # hover previews (polygons)
        if isinstance(getattr(controller, "page", None), QtWidgets.QWidget):
            QtWidgets.QApplication.instance().installEventFilter(self)
        else:
            viewport.installEventFilter(self)
            graphics.installEventFilter(self)
        view_box.sigRangeChanged.connect(self._range_changed)
        self.setGeometry(viewport.rect())
        self.show()
        self.raise_()

    def viewport(self):
        return self.parentWidget()

    def detach(self):
        try:
            QtWidgets.QApplication.instance().removeEventFilter(self)
            self.viewport().removeEventFilter(self)
            self.graphics.removeEventFilter(self)
            self.vb.sigRangeChanged.disconnect(self._range_changed)
        except (RuntimeError, TypeError):
            pass
        try:
            self.setParent(None)
            self.deleteLater()
        except RuntimeError:
            pass

    def _range_changed(self, *_a):
        # after a pan / zoom the pointer sits on another image point: the
        # previews (line end, circle radius, polygon rubber band) follow it
        c = self.controller
        if c is not None and self._press is None:
            pos = self.viewport().mapFromGlobal(QtGui.QCursor.pos())
            if self.viewport().rect().contains(pos):
                y, x = self.to_level0(pos)
                c.hover(y, x)
        self.update()

    # ── content (the page's view interface) ──
    def set_items(self, items, selected=(), handles_for=None, order_labels=None, vertices_for=None):
        self.items = list(items)
        self.selected = set(selected)
        self.handles_for = handles_for
        self.vertices_for = vertices_for
        self.order_labels = dict(order_labels or {})
        # Everything the static picture needs, computed once here rather than
        # once per frame while the user pans or zooms.
        self._shapes = [_Shape(it) for it in self.items]
        self._items_ver += 1
        self.update()

    def set_live(self, item, box):
        """The shape being transformed and its box ((x, y) quad), or None."""
        self.live = item
        self.handles_for = box
        self.update()

    def set_marquee(self, marquee):
        """("rect" | "ellipse", (y0, x0), (y1, x1)) being dragged, or None."""
        self.marquee = marquee
        self.update()

    def set_draft_polygon(self, points):
        """The polygon being drawn, [(y, x)]."""
        self.draft = list(points)
        self.update()

    def set_line(self, line):
        self.line = line
        self.update()

    def set_circle(self, circle):
        self.circle = circle
        self.update()

    def screen_px(self) -> float:
        """Level-0 pixels per screen pixel."""
        tr = self.canvas_transform()
        s = abs(tr.m11())
        return 1.0 / s if s > 0 else 1.0

    # ── coordinates ──
    def to_widget(self, x, y):
        scene = self.vb.mapViewToScene(QtCore.QPointF(x, y))
        return self.graphics.viewportTransform().map(scene)

    def to_level0(self, pos):
        scene = self.graphics.mapToScene(pos)
        q = self.vb.mapSceneToView(scene)
        return float(q.y()), float(q.x())

    def canvas_transform(self):
        (x0, x1), (y0, y1) = self.vb.viewRange()
        a, b = self.to_widget(x0, y0), self.to_widget(x1, y1)
        sx = (b.x() - a.x()) / (x1 - x0) if x1 != x0 else 1.0
        sy = (b.y() - a.y()) / (y1 - y0) if y1 != y0 else 1.0
        return QtGui.QTransform(sx, 0, 0, sy, a.x() - sx * x0, a.y() - sy * y0)

    # ── input ──
    def eventFilter(self, watched, event):  # noqa: N802
        t = event.type()
        if watched is not self.viewport():
            if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease) and event.key() == Qt.Key_Space:
                if t == QtCore.QEvent.KeyRelease and not event.isAutoRepeat():
                    self._space = False
                page = getattr(self.controller, "page", None)
                in_page = isinstance(watched, QtWidgets.QWidget) and page is not None and (watched is page or page.isAncestorOf(watched))
                text_input = isinstance(watched, (QtWidgets.QLineEdit, QtWidgets.QTextEdit,
                                                   QtWidgets.QPlainTextEdit, QtWidgets.QAbstractSpinBox)) or (
                    isinstance(watched, QtWidgets.QComboBox) and watched.isEditable())
                if watched is self.graphics or (in_page and not text_input):
                    if not event.isAutoRepeat():
                        self._space = t == QtCore.QEvent.KeyPress
                    return page is not None
            elif t == QtCore.QEvent.WindowDeactivate or (watched is self.graphics and t == QtCore.QEvent.FocusOut):
                self._space = False
            return False
        if t in (QtCore.QEvent.Resize, QtCore.QEvent.Move, QtCore.QEvent.Show):
            self.setGeometry(watched.rect())
            QtCore.QTimer.singleShot(0, self.raise_)      # after the GL layer's own raise
            return False
        if t == QtCore.QEvent.ChildAdded:
            # a new picture layer (Rust -> Python GPU hand-over) is a new
            # sibling: stay above it
            QtCore.QTimer.singleShot(0, self.raise_)
            return False
        c = self.controller
        if c is None:
            return False
        if t == QtCore.QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton \
                and not self._space and self._press is None:
            # Qt sends this in place of the second press: a polygon closes
            # (its release then does nothing), otherwise it is a press
            y, x = self.to_level0(event.pos())
            if c.double_click(y, x):
                self._press = (QtCore.QPoint(event.pos()), True, False)
                return True
        if t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick) \
                and event.button() == Qt.LeftButton:
            self.graphics.setFocus(Qt.MouseFocusReason)     # the viewer's keys (Ctrl+Z, Delete, Space)
            if self._space:
                self._press = (QtCore.QPoint(event.pos()), False, True)
                return False                                 # a space drag pans, whatever the tool
            y, x = self.to_level0(event.pos())
            ctrl = bool(event.modifiers() & Qt.ControlModifier)
            self.press_modifiers = flag_value(event.modifiers())
            claimed = bool(c.press(y, x, ctrl))
            self._press = (QtCore.QPoint(event.pos()), claimed, False)
            return claimed
        if t == QtCore.QEvent.MouseMove and self._press is not None and self._press[1]:
            y, x = self.to_level0(event.pos())
            mods = flag_value(event.modifiers())
            if getattr(c, "page", None) is not None:
                c.drag(y, x, mods=mods, screen_moved=(event.pos() - self._press[0]).manhattanLength() > CLICK_SLOP_PX)
            else:
                c.drag(y, x, mods=mods)
            return True
        if t == QtCore.QEvent.MouseMove and self._press is None:
            y, x = self.to_level0(event.pos())
            c.hover(y, x)
            self._set_cursor(None if self._space else getattr(c, "cursor_at", lambda *_: None)(y, x))
            return False
        if t == QtCore.QEvent.MouseButtonRelease and event.button() == Qt.LeftButton and self._press is not None:
            start, claimed, panned = self._press
            self._press = None
            moved = (event.pos() - start).manhattanLength() > CLICK_SLOP_PX
            y, x = self.to_level0(event.pos())
            ctrl = bool(event.modifiers() & Qt.ControlModifier)
            if claimed:
                mods = flag_value(event.modifiers())
                if getattr(c, "page", None) is not None:
                    c.drag(y, x, finish=True, mods=mods, screen_moved=moved)
                else:
                    c.drag(y, x, finish=True, mods=mods)
                if not moved:
                    c.click(y, x, ctrl)
                c.released()
                return True
            if not moved and not panned:
                c.click(y, x, ctrl)
            c.released()
            return False
        if t == QtCore.QEvent.Wheel:
            dragging = self._press is not None and self._press[1]
            return bool(c.wheel(event.angleDelta().y(), dragging))   # otherwise the view zooms
        return False

    # ── the pointer ──
    def _set_cursor(self, kind):
        vp = self.viewport()
        if kind is None:
            vp.unsetCursor()
            return
        shape = {"move": Qt.SizeAllCursor, "hor": Qt.SizeHorCursor, "ver": Qt.SizeVerCursor,
                 "fdiag": Qt.SizeFDiagCursor, "bdiag": Qt.SizeBDiagCursor, "cross": Qt.CrossCursor}.get(kind)
        vp.setCursor(QtGui.QCursor(shape) if shape is not None else self._rotate_cursor())

    def _rotate_cursor(self):
        """A curved double arrow (Qt has no rotate cursor)."""
        if "rotate" not in self._cursors:
            pm = QtGui.QPixmap(24, 24)
            pm.fill(Qt.transparent)
            p = QtGui.QPainter(pm)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            for colour, width in ((QtGui.QColor("white"), 4.0), (QtGui.QColor("black"), 1.6)):
                p.setPen(QtGui.QPen(colour, width, Qt.SolidLine, Qt.RoundCap))
                p.drawArc(QtCore.QRectF(4, 4, 16, 16), 30 * 16, 210 * 16)
                for tip, a, b in (((18.9, 7.9), (14.5, 7.5), (19.5, 3.5)), ((4.6, 16.0), (4.0, 11.5), (8.5, 15.5))):
                    p.drawLine(QtCore.QPointF(*tip), QtCore.QPointF(*a))
                    p.drawLine(QtCore.QPointF(*tip), QtCore.QPointF(*b))
            p.end()
            self._cursors["rotate"] = QtGui.QCursor(pm, 12, 12)
        return self._cursors["rotate"]

    # ── drawing ──
    def paintEvent(self, event):  # noqa: N802
        if not (self.items or self.line or self.circle or self.draft or self.marquee
                or self.handles_for is not None or self.live is not None):
            return
        tr = self.canvas_transform()
        # Everything the cached picture depends on: the data version, the whole
        # transform (not only its scale -- a transform is free to rotate), the
        # widget's size, the device pixel ratio, and the font the labels are
        # measured with.
        key = (self._items_ver, tr.m11(), tr.m12(), tr.m21(), tr.m22(),
               tr.dx(), tr.dy(), self.width(), self.height(),
               self.devicePixelRatioF(), QtWidgets.QApplication.font().key())
        if self._static is None or self._static[0] != key:
            dpr = self.devicePixelRatioF()
            pm = QtGui.QPixmap(int(self.width() * dpr), int(self.height() * dpr))
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.transparent)
            sp = QtGui.QPainter(pm)
            sp.setRenderHint(QtGui.QPainter.Antialiasing, True)
            self._paint_static(sp, tr)
            sp.end()
            self._static = (key, pm)
        p = QtGui.QPainter(self)
        p.drawPixmap(0, 0, self._static[1])
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        self._paint_dynamic(p, tr)
        p.end()

    def _paint_static(self, p, tr):
        self._paint_shapes(p, tr, [s for s in self._shapes if not s.item.get("raise_group")])

    def _paint_shapes(self, p, tr, shapes, outlines=True, labels=True):
        area = QtCore.QRectF(self.rect())
        fm = QtGui.QFontMetricsF(p.font())
        def label(it, br):
            clip = it.get("clip")
            if clip:
                p.save()
                path = QtGui.QPainterPath()
                path.addPolygon(QtGui.QPolygonF([tr.map(QtCore.QPointF(float(x), float(y)))
                                                  for x, y in clip]))
                path.closeSubpath()
                outline = QtGui.QPainterPath()
                outline.addPolygon(QtGui.QPolygonF([tr.map(QtCore.QPointF(float(x), float(y)))
                                                     for x, y in shape.pts]))
                outline.closeSubpath()
                visible = path.intersected(outline)
                br = visible.boundingRect().intersected(area)
                if br.isEmpty():
                    p.restore()
                    return
                if not visible.contains(br.center()):     # a concave ROI: the nearest place inside
                    c = br.center()
                    spots = [QtCore.QPointF(br.left() + br.width() * i / 16.0, br.top() + br.height() * j / 16.0)
                             for i in range(1, 16) for j in range(1, 16)]
                    spots = [q for q in spots if visible.contains(q)]
                    if spots:
                        br.moveCenter(min(spots, key=lambda q: (q.x() - c.x()) ** 2 + (q.y() - c.y()) ** 2))
                p.setClipPath(path, Qt.IntersectClip)
            self._label(p, it, br, fm, tr, view)
            if clip:
                p.restore()
        m11, m12 = tr.m11(), tr.m12()
        m21, m22 = tr.m21(), tr.m22()
        dx, dy = tr.dx(), tr.dy()
        # A shape whose outline only touches the edge is still visible (half a
        # pen width plus antialiasing); culling must not eat that.
        view = area.adjusted(-2.0, -2.0, 2.0, 2.0)
        for shape in shapes:
            it = shape.item
            if not shape.pts.size:
                continue
            x0, y0, x1, y1 = shape.bbox
            # Cull on the transformed box -- four corners per SHAPE -- before
            # the per-point work below. The box of the transformed corners is
            # the transformed box for any affine transform.
            xs = (m11 * x0 + m21 * y0 + dx, m11 * x1 + m21 * y0 + dx,
                  m11 * x1 + m21 * y1 + dx, m11 * x0 + m21 * y1 + dx)
            ys = (m12 * x0 + m22 * y0 + dy, m12 * x1 + m22 * y0 + dy,
                  m12 * x1 + m22 * y1 + dy, m12 * x0 + m22 * y1 + dy)
            box = QtCore.QRectF(min(xs), min(ys),
                                max(xs) - min(xs), max(ys) - min(ys))
            visible = box.intersects(view)
            if not visible:
                if labels and it.get("label_geometry"):
                    label(it, None)
                continue
            if not outlines and it.get("label_geometry"):
                if labels:
                    label(it, None)
                continue
            # Same affine map the transform applies, in float64, for the whole
            # polygon at once (QTransform::map does exactly these products and
            # additions per point).
            pts = shape.pts
            sx = pts[:, 0] * m11 + pts[:, 1] * m21 + dx
            sy = pts[:, 0] * m12 + pts[:, 1] * m22 + dy
            br = QtCore.QRectF(float(sx.min()), float(sy.min()),
                               float(sx.max() - sx.min()), float(sy.max() - sy.min()))
            if not outlines:
                if labels:
                    label(it, br)
                continue
            poly = QtGui.QPolygonF([QtCore.QPointF(px, py)
                                    for px, py in zip(sx.tolist(), sy.tolist())])
            clip = it.get("clip")
            if clip:
                p.save()
                path = QtGui.QPainterPath()
                path.addPolygon(QtGui.QPolygonF([tr.map(QtCore.QPointF(float(x), float(y)))
                                                  for x, y in clip]))
                path.closeSubpath()
                p.setClipPath(path, Qt.IntersectClip)
            pen = QtGui.QPen(QtGui.QColor(it["color"]))
            width = it.get("width")                       # optional: Step2's tiles and cores, bound cores
            width = float(width) if width is not None else 1.5
            if it["id"] in self.selected:
                # selected: at least SELECTED_WIDTH, over a white halo so it
                # still stands out among bound cores of that width (item 10)
                width = max(width, SELECTED_WIDTH)
                halo = QtGui.QPen(QtGui.QColor(255, 255, 255, 200), width + SELECTED_HALO)
                halo.setJoinStyle(Qt.RoundJoin)
                p.setPen(halo)
                p.setBrush(Qt.NoBrush)
                p.drawPolygon(poly)
            pen.setWidthF(width)
            if it.get("dash"):
                pen.setStyle(Qt.DashLine)
            elif it.get("dot"):
                pen.setStyle(Qt.DotLine)
            if it.get("fill"):                            # optional solid fill under hatch and border
                p.setPen(Qt.NoPen)
                p.setBrush(QtGui.QColor(it["fill"]))
                p.drawPolygon(poly)
            screen = it.get("hatch") and it.get("hatch_style") == "screen"
            if screen:                                    # item 11: legible at every zoom
                paint_screen_hatch(p, poly, br, it.get("hatch_color") or it["color"],
                                   it.get("hatch_fill_alpha", HATCH_FILL_ALPHA))
            p.setPen(pen)
            if screen:
                p.setBrush(Qt.NoBrush)
            elif it.get("hatch"):                         # an exclusion: hatched, as a mark
                p.setBrush(QtGui.QBrush(QtGui.QColor(it["color"]), Qt.BDiagPattern))
            else:
                p.setBrush(Qt.NoBrush)
            p.drawPolygon(poly)
            if clip:
                p.restore()
            if labels:
                label(it, br)

    def _label(self, p, it, br, fm, tr=None, view=None):
        text = self.order_labels.get(it["id"]) or it.get("label")
        geometry = it.get("label_geometry")
        if it.get("clip") and br is not None:
            if text and max(br.width(), br.height()) >= self.label_min_px:
                box = QtCore.QRectF(0, 0, fm.horizontalAdvance(text) + 8, fm.height() + 2)
                box.moveCenter(br.center())
                p.setPen(Qt.NoPen)
                p.setBrush(QtGui.QColor(0, 0, 0, 170))
                p.drawRoundedRect(box, 3, 3)
                p.setPen(QtGui.QColor(235, 235, 235))
                p.drawText(box, Qt.AlignCenter, text)
            return
        if geometry and tr is not None:
            if self.live and it.get("owner") is not None and self.live.get("owner") == it.get("owner") and self.live.get("label_geometry"):
                geometry = self.live["label_geometry"]
            cx, cy, x0, y0, x1, y1 = geometry
            bounds = tr.mapRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
            if view is not None and not bounds.intersects(view):
                return
            size = max(bounds.width(), bounds.height())
            selected = it.get("selected_group", False)
            if not text or (size < it.get("label_min_px", self.label_min_px) and not selected):
                return
            p.save()
            font = QtGui.QFont(p.font())
            font.setPixelSize(max(12 if selected else 10, min(16, round(7 + size * .05))))
            p.setFont(font)
            fm = QtGui.QFontMetricsF(font)
            center = tr.map(QtCore.QPointF(cx, cy))
            box = QtCore.QRectF(0, 0, fm.horizontalAdvance(text) + 8, fm.height() + 2)
            box.moveCenter(center)
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(0, 0, 0, 170))
            p.drawRoundedRect(box, 3, 3)
            p.setPen(QtGui.QColor(255, 255, 255) if selected else QtGui.QColor(235, 235, 235))
            p.drawText(box, Qt.AlignCenter, text)
            p.restore()
            return
        if text and max(br.width(), br.height()) >= self.label_min_px:
            box = QtCore.QRectF(br.right() - 4, br.top() - fm.height(), fm.horizontalAdvance(text) + 8, fm.height() + 2)
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(0, 0, 0, 170))
            p.drawRoundedRect(box, 3, 3)
            p.setPen(QtGui.QColor(235, 235, 235))
            p.drawText(box, Qt.AlignCenter, text)

    def _paint_dynamic(self, p, tr):
        scale = abs(tr.m11())
        opted = any(s.item.get("raise_group") for s in self._shapes) or bool(self.live and self.live.get("raise_group"))
        if not opted:
            self._paint_foreground(p, tr)
        if self.draft:
            pts = [tr.map(QtCore.QPointF(x, y)) for y, x in self.draft]
            pen = QtGui.QPen(QtGui.QColor("#4fc3f7"), 1.5)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPolyline(QtGui.QPolygonF(pts))
            p.setBrush(QtGui.QColor("#4fc3f7"))
            for q in pts:
                p.drawEllipse(q, 3, 3)
        if self.marquee is not None:
            kind, (y0, x0), (y1, x1) = self.marquee
            r = QtCore.QRectF(tr.map(QtCore.QPointF(x0, y0)), tr.map(QtCore.QPointF(x1, y1))).normalized()
            pen = QtGui.QPen(QtGui.QColor(80, 160, 255), 1.5)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(QtGui.QColor(80, 160, 255, 30))
            if kind == "rect":
                p.drawRect(r)
            else:
                p.drawEllipse(r)
        if self.line is not None:
            (y0, x0), (y1, x1), hw = self.line
            a, b = tr.map(QtCore.QPointF(x0, y0)), tr.map(QtCore.QPointF(x1, y1))
            dx, dy = b.x() - a.x(), b.y() - a.y()
            n = (dx * dx + dy * dy) ** 0.5 or 1.0
            w = (hw or 0) * scale
            ox, oy = -dy / n * w, dx / n * w
            band = QtGui.QPolygonF([QtCore.QPointF(a.x() + ox, a.y() + oy), QtCore.QPointF(b.x() + ox, b.y() + oy),
                                    QtCore.QPointF(b.x() - ox, b.y() - oy), QtCore.QPointF(a.x() - ox, a.y() - oy)])
            p.setPen(Qt.NoPen)
            p.setBrush(QtGui.QColor(80, 160, 255, 60))
            p.drawPolygon(band)
            p.setPen(QtGui.QPen(QtGui.QColor(80, 160, 255), 2))
            p.drawLine(a, b)
        if self.circle is not None:                       # the ellipse in the dragged box
            y0, x0, y1, x1 = self.circle
            r = QtCore.QRectF(tr.map(QtCore.QPointF(x0, y0)), tr.map(QtCore.QPointF(x1, y1))).normalized()
            pen = QtGui.QPen(QtGui.QColor("#4fc3f7"), 1.5)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(r)

        if opted:
            raised = [shape for shape in self._shapes if shape.item.get("raise_group")]
            self._paint_shapes(p, tr, raised, labels=False)
            if self.live is not None:
                self._paint_live(p, tr)
            self._paint_shapes(p, tr, raised, outlines=False)
            self._paint_handles(p, tr)

    def _paint_foreground(self, p, tr):
        if self.live is not None:
            self._paint_live(p, tr)
        self._paint_handles(p, tr)

    def _paint_live(self, p, tr):
        pen = QtGui.QPen(QtGui.QColor(self.live["color"]), 3.0)
        pen.setStyle(Qt.DashLine)
        poly = QtGui.QPolygonF([tr.map(QtCore.QPointF(x, y)) for x, y in self.live["polygon"]])
        screen = self.live.get("hatch") and self.live.get("hatch_style") == "screen"
        if screen:                                    # as it is drawn when not moving (item 11)
            paint_screen_hatch(p, poly, poly.boundingRect(),
                               self.live.get("hatch_color") or self.live["color"],
                               self.live.get("hatch_fill_alpha", HATCH_FILL_ALPHA))
        p.setPen(pen)
        p.setBrush(QtGui.QBrush(QtGui.QColor(self.live["color"]), Qt.BDiagPattern)
                   if self.live.get("hatch") and not screen else Qt.NoBrush)
        p.drawPolygon(poly)
        self._label(p, self.live, poly.boundingRect(), QtGui.QFontMetricsF(p.font()), tr)

    def _paint_handles(self, p, tr):
        if self.handles_for is not None:                  # the transform box: outline + 8 handles
            quad = [tr.map(QtCore.QPointF(x, y)) for x, y in self.handles_for]
            pen = QtGui.QPen(QtGui.QColor("white"), 1.0)
            pen.setStyle(Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawPolygon(QtGui.QPolygonF(quad))
            p.setPen(QtGui.QPen(QtGui.QColor("white")))
            p.setBrush(QtGui.QColor(40, 40, 40))
            for hx, hy in T.handle_points(self.handles_for):
                q = tr.map(QtCore.QPointF(hx, hy))
                p.drawRect(QtCore.QRectF(q.x() - 5, q.y() - 5, 10, 10))
        if self.vertices_for is not None:
            p.setPen(QtGui.QPen(QtGui.QColor("white")))
            p.setBrush(QtGui.QColor(30, 136, 229))
            for vx, vy in self.vertices_for:
                q = tr.map(QtCore.QPointF(vx, vy))
                p.drawEllipse(q, 4, 4)
