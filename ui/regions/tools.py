"""The Regions page's tools (docs/regions_tools_redesign.md §1-§3, §9): what
a mouse action on the viewer means. Shapes are polygons (level-0 whole
pixels); the overlay delivers level-0 points.

Families (one dropdown each): Select -- `select` (click; Shift+click adds /
removes -- Shift only, the user 2026-11-12), `select_rect`, `select_ellipse`, `select_polygon`, `line`; Mask --
`circle` (an ellipse whose outline passes through the press and the
pointer, diagonally opposite -- the press stays put: Shift a circle on that
diameter, Alt the press is the centre),
`polygon` (a vertex at each press), `vertex` (drag a vertex of the one
selected shape).
Select ▸ Click by default and on every entry into the page (B19); Esc
turns the tool off (`tool is None`). With `select`, the one selected shape has
Photoshop's free-transform box (`core.regions.transform`, §10.5): it is a
preview until Enter (Esc drops it; the page applies it before anything
else happens).

Mouse rules: with no tool, or with `select` on blank ground, a left drag
pans; any other tool takes the whole left drag from the press (the view
does not pan). The wheel zooms unless a drag is in progress (while a Line
is dragged it sets the band width). Space held at the press pans that one
drag whatever the tool. The shapes are the open tab's: tissue pieces in
Cores / Channels, exclusions in Exclusions. Pieces are read-only in an ROI
workspace; exclusions are edited in every workspace.
"""

from __future__ import annotations

import math
from typing import List, Optional

from ...qt.QtCore import Qt
from ...qt import flag_value

from ...core.regions import document as D
from ...core.regions import geometry as G
from ...core.regions import numbering as N
from ...core.regions import transform as T
from .overlay import CLICK_SLOP_PX

TOOLS = (None, "select", "select_rect", "select_ellipse", "select_polygon",
         "circle", "polygon", "vertex", "line")
SELECT_TOOLS = ("select", "select_rect", "select_ellipse", "select_polygon")
MASK_TOOLS = ("circle", "polygon", "vertex")
HANDLE_TOL_PX = 8


class ToolController:
    def __init__(self, page):
        self.page = page
        self.tool = "select"          # Select ▸ Click from the start (the user, 2026-11-12, B19)
        self.line = None              # ((y0, x0), (y1, x1))
        self.band = None
        self.sequence: List[str] = []
        self.line_base = []
        self.removed: set = set()
        self.added: set = set()
        self.poly_pts: List = []      # a polygon (mask or selection) being clicked, [(y, x)]
        self.pointer = None
        self.marquee = None           # ("rect" | "ellipse", (y0, x0), (y1, x1)) while dragging
        self._drag = None
        self._circle = None
        self._swallow = False         # a gesture cancelled while the button is still down
        self.pressed = False          # the left button is down on the viewer (a press not yet released)
        self.transform = None         # the pending free transform (`T.Session`), never in the document
        self._last_click = None       # (y, x) of the last Select click: a click again there goes deeper
        self._xf_press = None         # (y, x, steps) of the press that began the last transform drag:
                                      # `steps` the transform's history length before it

    # ── tools ──
    def set_tool(self, tool):
        self.tool = tool              # first: the refresh in `cancel` draws this tool's handles
        self.cancel()

    def cancel(self):
        """Everything half done goes (not the selection)."""
        self.line, self.sequence, self.removed, self.added = None, [], set(), set()
        self.line_base = []
        self._circle = None
        self.poly_pts = []
        self.marquee = None
        self.page.numbering_changed()

    @property
    def doc(self):
        h = self.page.holder
        return h.d if h is not None else None

    # ── what the tools work on ──
    def target(self) -> str:
        return "exclusions" if self.page.exclusions_tab_open() else "pieces"

    def shapes(self):
        d = self.doc
        return {} if d is None else {**d["pieces"], **d["exclusions"]}

    def reachable(self, shapes):
        """`shapes` without those that lie only in Hidden ROIs."""
        return {sid: s for sid, s in shapes.items() if not self.page.cores.hidden(sid)}

    def editable_shape(self, sid):
        d = self.doc
        if d is None or self.page.holder.read_only or self.page.cores.hidden(sid):
            return False
        if sid in d["exclusions"]:
            return not d["exclusions"][sid]["reasons"] or self.page.exclusions_tab_open()
        return sid in d["pieces"] and self.page.cores_editable() and not self.page.exclusions_tab_open()

    def can_edit(self) -> bool:
        page = self.page
        if page.holder is None or page.holder.read_only:
            return False
        return self.editable_shape(page.selected)

    # ── hit tests ──
    def shown(self, sid, s):
        """A shape's polygon as on screen (the preview under a pending transform)."""
        xf = self.transform
        return xf.preview() if xf is not None and xf.sid == sid else s["polygon"]

    def _smallest_at(self, shapes, y, x) -> Optional[str]:
        """The smallest shape under the point, as shown: a shape under a
        pending transform is hit where its preview is."""
        best = None
        for sid, s in shapes.items():
            poly = self.shown(sid, s)
            if G.contains(poly, y, x):
                a = G.area(poly)
                if best is None or a < best[0]:
                    best = (a, sid)
        return best[1] if best else None

    def shape_at(self, y, x) -> Optional[str]:
        """The shape a click picks: the open tab's -- and in Exclusions a core
        mask too where no exclusion is (it becomes one once a reason is
        ticked, user 2026-10-19)."""
        stack = self.click_stack(y, x)
        return stack[0] if stack else None

    def click_stack(self, y, x):
        """What a Select click can pick at the point, in order (the user's
        item 8, 2026-11-12): in the Cores tab every piece and exclusion under
        it, smallest first -- an exclusion inside a larger core is reachable;
        in Exclusions its exclusions smallest first, then the core masks it
        can convert (as `shape_at`)."""
        d = self.doc
        if d is None:
            return []

        def under(shapes):
            out = []
            for sid, s in self.reachable(shapes).items():
                poly = self.shown(sid, s)
                if G.contains(poly, y, x):
                    out.append((G.area(poly), sid))
            return sorted(out)
        if self.target() == "pieces":
            return [sid for _a, sid in sorted(under(d["pieces"]) + under(d["exclusions"]))]
        out = [sid for _a, sid in under(d["exclusions"])]
        out += [sid for _a, sid in under(d["pieces"]) if not d["pieces"][sid]["dropped"]]
        return out

    def _pick(self, y, x):
        """The shape a plain Select click picks: the first of the stack; a
        click again at the same spot (within the click slop) while one of the
        stack is selected picks the next one, round (item 8)."""
        stack = self.click_stack(y, x)
        last, self._last_click = self._last_click, (y, x)
        if not stack:
            return None
        page = self.page
        tol = CLICK_SLOP_PX * page.view.screen_px()
        same = last is not None and abs(last[0] - y) + abs(last[1] - x) <= tol   # as the overlay's slop
        if same and len(page.selection) == 1 and page.selected in stack:
            return stack[(stack.index(page.selected) + 1) % len(stack)]
        return stack[0]

    def piece_at(self, y, x) -> Optional[str]:
        d = self.doc
        return None if d is None else self._smallest_at(self.reachable(d["pieces"]), y, x)

    def object_at(self, y, x) -> Optional[str]:
        pid = self.piece_at(y, x)
        if pid is None:
            return None
        p = self.doc["pieces"][pid]
        return None if p["dropped"] else (p["owner"] or pid)

    def _single(self):
        sid = self.page.selected
        s = self.shapes().get(sid) if sid is not None else None
        return (sid, [list(q) for q in s["polygon"]]) if s is not None else (None, None)

    def box(self):
        """The transform box of the one selected shape ((x, y) quad), or None."""
        sid, poly = self._single()
        if poly is None:
            return None
        if self.transform is not None and self.transform.sid == sid:
            return self.transform.quad
        return T.box_quad(poly)

    def box_hit(self, y, x):
        q = self.box() if self.tool == "select" and self.can_edit() else None
        return None if q is None else T.hit(q, x, y, HANDLE_TOL_PX * self.page.view.screen_px())

    def _other_shape_at(self, y, x) -> bool:
        """Another shape a click there would pick (an exclusion too in the
        Cores tab, as `click_stack`): the rotate zone never hides it."""
        stack = self.click_stack(y, x)
        return bool(stack) and stack[0] != self.page.selected

    def cursor_at(self, y, x):
        """The pointer's shape over the box: "move", "rotate", or a resize
        direction "hor" / "ver" / "fdiag" / "bdiag" for a handle."""
        h = self.box_hit(y, x)
        if self.transform is None and self.can_edit() and self.tool in ("select", "vertex"):
            if not (self.tool == "select" and h is not None and h[0] == "handle"):
                if not (self.tool == "vertex" and self.vertex_at(y, x) is not None) and self.edge_at(y, x):
                    return "cross"
        if h is None or (h[0] == "rotate" and self._other_shape_at(y, x)):
            return None
        kind, i = h
        if kind != "handle":
            return kind
        q = self.box()
        v = T.handle_points(q)[i] - T.centre(q)
        a = math.degrees(math.atan2(v[1], v[0])) % 180.0
        return ("hor", "fdiag", "ver", "bdiag")[int(((a + 22.5) % 180.0) // 45.0)]

    def vertex_at(self, y, x) -> Optional[int]:
        _sid, poly = self._single()
        if poly is None:
            return None
        tol = HANDLE_TOL_PX * self.page.view.screen_px()
        best = None
        for i, (vx, vy) in enumerate(poly):
            dist = math.hypot(vy - y, vx - x)
            if dist <= tol and (best is None or dist < best[0]):
                best = (dist, i)
        return best[1] if best else None

    def edge_at(self, y, x):
        _sid, poly = self._single()
        if not poly:
            return None
        best = None
        tolerance = 6 * self.page.view.screen_px()
        for i, (ax, ay) in enumerate(poly):
            bx, by = poly[(i + 1) % len(poly)]
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            t = max(0., min(1., ((x - ax) * dx + (y - ay) * dy) / length)) if length else 0.
            px, py = ax + t * dx, ay + t * dy
            dist = math.hypot(x - px, y - py)
            if dist <= tolerance and (best is None or dist < best[0]):
                best = (dist, i + 1, py, px)
        return best

    # ── gestures ──
    def busy(self) -> bool:
        """A gesture in progress (a drag, a polygon being clicked)."""
        return self._drag is not None or bool(self.poly_pts) or self.marquee is not None

    def has_preview(self) -> bool:
        return bool(self.sequence or self.line)

    def abort_gesture(self):
        """Ctrl+Z / Esc during a gesture: geometry rolled back; the release
        that may still come does not commit anything."""
        if self._drag is not None and self._drag[0] == "vertex":
            self.page.holder.cancel_drag()
        if self._drag is not None and self._drag[0] == "xf" and self.transform is not None:
            self.transform.abort_drag()                   # back to where this drag started
            if not self.transform.history and not self.transform.changed:
                self.transform = None
        if self._drag is not None or self.pressed:
            self._swallow = True          # the release still to come commits nothing
        self.pressed = False              # cancelled once: a lost release cannot hold Ctrl+Z here
        if self._drag is not None and self._drag[0] == "line":
            base = self._drag[2]
            self.cancel()
            self.page.selection = list(base)
        self._drag = None
        self._circle = None
        self.poly_pts = []
        self.marquee = None
        self.page.refresh()

    def press(self, y, x, ctrl=False) -> bool:
        """A left press. True: the tool takes this whole drag (the view does
        not pan); False: pyqtgraph pans (no tool, or Select on blank ground)."""
        page, tool = self.page, self.tool
        self._drag = None
        self._swallow = False
        self.pressed = True
        if tool is None:
            return False
        if tool == "select":
            h = self.box_hit(y, x)
            edge = self.edge_at(y, x) if self.can_edit() and self.transform is None and not page.shift_held() else None
            if edge and not (h is not None and h[0] == "handle"):
                sid, poly = self._single()
                self._drag = ("edge", sid, poly, edge, (y, x))
                return True
            if h is not None and h[0] == "rotate" and self._other_shape_at(y, x):
                h = None                          # the rotate zone never hides a neighbour's click
            if h is not None:
                kind, i = h                       # the free transform (Ctrl on a corner: distort)
                sid, poly = self._single()
                if self.transform is None or self.transform.sid != sid:
                    if self.transform is not None:
                        page.commit_transform()
                    self.transform = T.Session(sid, poly)
                mode = ("distort" if ctrl and kind == "handle" and i < 4
                        else "scale" if kind == "handle" else kind)
                self._xf_press = (y, x, len(self.transform.history))
                self.transform.begin(mode, i, (x, y))
                self._drag = ("xf",)
                page.refresh_view()               # once: the shape leaves the cached layer for the live one
                return True
            if page.shift_held():
                return True                       # Shift: a selection click (adds / removes)
            return bool(self.click_stack(y, x))   # on a shape: a click; blank ground: pan
        if tool in ("select_rect", "select_ellipse"):
            self._drag = ("marquee", (y, x), page.shift_held())   # Shift adds to the selection
            return True
        if tool == "vertex":
            i = self.vertex_at(y, x) if self.can_edit() else None
            if i is not None:
                sid, poly = self._single()
                self._drag = ("vertex", sid, poly, i)
                page.holder.begin_drag()
            elif self.can_edit() and self.transform is None:
                edge = self.edge_at(y, x)
                if edge:
                    sid, poly = self._single()
                    self._drag = ("edge", sid, poly, edge, (y, x))
            return True
        if tool == "circle":
            if page.holder is not None and not page.holder.read_only:
                self._drag = ("circle", (y, x))   # the fixed corner (Alt: the centre)
            return True
        if tool == "line":
            if self.doc is not None:
                base = list(page.selection) if page.shift_held() else []
                # what a press that ends as a click must leave untouched
                before = (self.line, list(self.line_base), set(self.removed), set(self.added),
                          list(self.sequence), list(page.selection), page.cores.__dict__.get("reversed", False))
                self._drag = ("line", (y, x), base, before)
            return True
        if tool in ("polygon", "select_polygon"):
            # the point goes down with the button, however far the mouse
            # moves before the release (as Photoshop's polygonal lasso)
            if tool == "select_polygon" or (page.holder is not None and not page.holder.read_only):
                self._polygon_click(y, x)
            self._swallow = True                  # its release adds nothing more
        return True                               # polygon / select_polygon / click: clicks, no pan

    def drag(self, y, x, finish=False, mods=None, screen_moved=None):
        """The pointer moved with the button down; `mods`: the keyboard
        modifiers now (Shift / Alt act at any moment of a drag)."""
        if self._drag is None:
            return
        page, kind = self.page, self._drag[0]
        shape = page.shape()
        mods = flag_value(mods)
        shift = bool(mods & flag_value(Qt.ShiftModifier))
        alt = bool(mods & flag_value(Qt.AltModifier))
        if kind == "edge":
            _, sid, poly, edge, start = self._drag
            if not (screen_moved if screen_moved is not None else abs(y - start[0]) + abs(x - start[1]) > CLICK_SLOP_PX * page.view.screen_px()):
                if finish:
                    self._drag = None
                return
            page.holder.begin_drag()
            index = edge[1]
            inserted = poly[:index] + [[int(round(edge[3])), int(round(edge[2]))]] + poly[index:]
            self._drag = ("vertex", sid, poly, index)
            self.shapes()[sid]["polygon"] = G.move_vertex(inserted, index, y, x, shape)
            page.refresh_view()
            if finish:
                self._finish("vertex")
            return
        if kind == "xf":
            if self.transform is None:            # applied meanwhile (an edit during the drag)
                self._drag = None
                return
            self.transform.move((x, y), shift=shift, alt=alt)
            page.refresh_live()                   # only the moving shape and its box are redrawn
            if finish:
                self._finish(kind)
            return
        elif kind == "vertex":
            _k, sid, poly, i = self._drag
            current = self.shapes()[sid]["polygon"]
            self.shapes()[sid]["polygon"] = G.move_vertex(current if len(current) != len(poly) else poly, i, y, x, shape)
        elif kind == "marquee":
            self.marquee = ("rect" if self.tool == "select_rect" else "ellipse", self._drag[1], (y, x))
        elif kind == "circle":
            # the press and the pointer both lie ON the outline, diagonally
            # opposite (user 2026-10-18: the first point stays put): the
            # ellipse through the four corners of their box; Shift: the
            # circle on that diameter; Alt: the press is the centre
            ay, ax = self._drag[1]
            if alt:
                cy, cx, hy, hx = ay, ax, y - ay, x - ax
            else:
                cy, cx, hy, hx = (ay + y) / 2, (ax + x) / 2, (y - ay) / 2, (x - ax) / 2
            if shift:
                ry = rx = math.hypot(hy, hx)
            else:
                ry, rx = abs(hy) * math.sqrt(2), abs(hx) * math.sqrt(2)
            self._circle = (cy - ry, cx - rx, cy + ry, cx + rx)   # the ellipse's own box
        elif kind == "line":
            start = self._drag[1]
            if (screen_moved if screen_moved is not None   # the overlay's own click / drag test
                    else abs(y - start[0]) + abs(x - start[1]) > CLICK_SLOP_PX * page.view.screen_px()):
                self.line_base = self._drag[2]
                self.line = (start, (y, x))
                self.removed, self.added = set(), set()
                if self.band is None:
                    self.band = page.core_diameter() / 2
                self._reselect()
            elif finish and screen_moved is False and self.line is not None and self.line[0] == start:
                # drawn out and brought back: the overlay calls it a click, so the
                # line this press drew is taken back and the click acts as one
                (self.line, self.line_base, self.removed, self.added,
                 self.sequence, page.selection, page.cores.reversed) = self._drag[3]
                page.numbering_changed()
        if kind == "circle":
            page.refresh_preview()                # only the preview moves: the outlines stay as drawn
        else:
            page.refresh_view()
        if finish:
            self._finish(kind)

    def _finish(self, kind):
        page = self.page
        drag, self._drag = self._drag, None
        if kind == "xf":
            if self.transform is None:
                return
            self.transform.end()
            xf_sid = self.transform.sid
            # this gesture only: a still press leaves no step (`Session.end`),
            # whatever an earlier drag left pending
            still = self._xf_press is not None and len(self.transform.history) <= self._xf_press[2]
            if not self.transform.history and not self.transform.changed:
                self.transform = None
            else:
                page.say("Enter applies the transform, Esc cancels it.")
            # the release is no selection click -- unless it was a still click
            # inside the shape as shown (a handle can cover a shape small on
            # screen): then it is one -- a click again goes deeper, Shift+click
            # takes it out (items 8, 9), also with a transform pending
            inside = False
            if still:
                s = self.shapes().get(xf_sid)
                inside = s is not None and G.contains(self.shown(xf_sid, s), *self._xf_press[:2])
            self._swallow = not inside
            page.refresh_view()
        elif kind == "vertex":
            if len(self.shapes()[drag[1]]["polygon"]) != len(drag[2]):
                self._swallow = True
            if G.area(self.shapes()[drag[1]]["polygon"]) <= 0:
                page.holder.cancel_drag()
                page.say("That would leave the shape without an area.")
            else:
                if self.shapes()[drag[1]]["polygon"] != drag[2]:
                    D.log(self.doc, {"kind": kind, "shape": drag[1]})
                page.holder.end_drag()
            page.refresh()
        elif kind == "marquee":
            m, self.marquee = self.marquee, None
            if m is not None:
                page.select_many(self._inside_marquee(m), add=drag[2])
            else:
                page.refresh_view()
        elif kind == "line":
            page._selection_changed()
        elif kind == "circle":
            c, self._circle = self._circle, None
            if c is not None and abs(c[2] - c[0]) > 2.0 and abs(c[3] - c[1]) > 2.0:
                page.finish_shape(G.ellipse_polygon(*c, page.shape()))
            else:
                page.refresh_view()

    def _inside_marquee(self, m):
        kind, (y0, x0), (y1, x1) = m
        out = []
        for sid, s in self.reachable(self.shapes()).items():
            cy, cx = G.centroid(self.shown(sid, s))
            if kind == "rect":
                ok = min(y0, y1) <= cy <= max(y0, y1) and min(x0, x1) <= cx <= max(x0, x1)
            else:
                ry, rx = abs(y1 - y0) / 2 or 1e-9, abs(x1 - x0) / 2 or 1e-9
                my, mx = (y0 + y1) / 2, (x0 + x1) / 2
                ok = ((cy - my) / ry) ** 2 + ((cx - mx) / rx) ** 2 <= 1.0
            if ok:
                out.append(sid)
        return out

    def click(self, y, x, ctrl=False):
        """A left press + release without movement."""
        page, d = self.page, self.doc
        if self._swallow:
            self._swallow = False
            return
        if d is None or self.tool is None:
            return
        tool = self.tool
        if tool == "select":
            sid = self.shape_at(y, x)
            if page.shift_held():                 # Shift+click adds / removes, Shift only (item 9)
                if sid is not None:
                    page.toggle_selection(sid)
            else:
                sid = self._pick(y, x)
                page.select(sid)
                if sid is None and self.target() == "exclusions" and self.piece_at(y, x) is not None:
                    page.say("Cores are selected in the Cores tab; this tab selects exclusions.")
        elif tool in ("polygon", "select_polygon"):
            if tool == "select_polygon" or (page.holder is not None and not page.holder.read_only):
                self._polygon_click(y, x)
        elif tool == "line" and self.line is not None:
            obj = self.shape_at(y, x)
            if obj is not None:
                if obj in page.selection:
                    self.removed.add(obj)
                    self.added.discard(obj)
                else:
                    self.added.add(obj)
                    self.removed.discard(obj)
                self._reselect()
                page._selection_changed()

    def hover(self, y, x):
        self.pointer = (y, x)
        if self.tool in ("polygon", "select_polygon") and self.poly_pts:
            self.page.refresh_preview()

    def wheel(self, delta, dragging=False) -> bool:
        """True = the tool takes the wheel: the band width while a Line is
        dragged; nothing (swallowed) during any other drag; otherwise the
        view zooms."""
        if not dragging:
            return False
        if self._drag is not None and self._drag[0] == "line" and self.line is not None:
            step = self.page.core_diameter() * 0.05
            self.band = max(step, (self.band or 0) + (step if delta > 0 else -step))
            self._reselect()
        return True

    def context(self, y, x):
        sid = self.shape_at(y, x)
        if sid is not None:
            self.page.shape_menu(sid)

    def key(self, name) -> bool:
        if self.tool in ("polygon", "select_polygon") and self.poly_pts:
            if name == "backspace":
                self.poly_pts.pop()
                self.page.refresh_view()
                return True
            if name == "enter":
                return self._close_polygon()
        return False

    # ── polygons ──
    def _polygon_click(self, y, x):
        if len(self.poly_pts) >= 3:
            fy, fx = self.poly_pts[0]
            if math.hypot(fy - y, fx - x) <= HANDLE_TOL_PX * self.page.view.screen_px():
                self._close_polygon()
                return
        self.poly_pts.append((y, x))
        self.page.refresh_preview()

    def released(self):
        """The left button came up (after `drag(finish)` / `click`)."""
        self.pressed = False
        self._swallow = False

    def double_click(self, y, x) -> bool:
        """True: the double-click closed a polygon (its release does nothing
        more); False: it counts as a plain press."""
        if self.tool in ("polygon", "select_polygon") and len(self.poly_pts) >= 3:
            self._close_polygon()
            self.pressed, self._swallow = True, True
            return True
        return False

    def _close_polygon(self) -> bool:
        if len(self.poly_pts) < 3:
            self.page.say("A polygon needs at least three points.")
            return True
        shape = self.page.shape()
        pts = [[min(max(int(round(x)), 0), shape[1] - 1), min(max(int(round(y)), 0), shape[0] - 1)]
               for y, x in self.poly_pts]
        self.poly_pts = []
        if self.tool == "select_polygon":
            inside = [sid for sid, s in self.reachable(self.shapes()).items() if G.contains(pts, *G.centroid(self.shown(sid, s)))]
            self.page.select_many(inside, add=self.page.shift_held())
        else:
            self.page.finish_shape(pts)
        return True

    def draft_points(self):
        if self.tool in ("polygon", "select_polygon") and self.poly_pts and self.pointer is not None:
            return list(self.poly_pts) + [self.pointer]
        return list(self.poly_pts)

    # ── numbering ──
    def reverse(self):
        self.sequence.reverse()
        if self.line is not None:
            self.line = (self.line[1], self.line[0])
            self._reselect()
        else:
            self.page.numbering_changed()

    def prune(self):
        d = self.doc or {"cores": {}, "pieces": {}, "exclusions": {}}
        if self.transform is not None and self.transform.sid not in self.shapes():
            self.transform = None                         # its shape went (undo, a version switch)

        def alive(o):
            if self.doc is not None and self.page.cores.hidden(o):
                return False
            if o in d["exclusions"]:
                return True
            p = d["pieces"].get(o)
            return p is not None and not p["dropped"]
        self.line_base = [o for o in self.line_base if alive(o)]
        if any(not alive(o) for o in self.sequence) or any(not alive(o) for o in self.added | self.removed):
            self.sequence = [o for o in self.sequence if alive(o)]
            self.added = {o for o in self.added if alive(o)}
            self.removed = {o for o in self.removed if alive(o)}
            if self.line is not None:
                self._reselect()
            else:
                self.page.numbering_changed()

    def preview_circle(self):
        return self._circle

    def line_band(self):
        return None if self.line is None else (self.line[0], self.line[1], self.band)

    def marquee_preview(self):
        return self.marquee

    def marquee_hits(self):
        return set(self._inside_marquee(self.marquee)) if self.marquee is not None else set()

    def _reselect(self):
        if self.line is None:
            return
        (ay, ax), (by, bx) = self.line
        if math.hypot(by - ay, bx - ax) < 1.0:
            return
        page = self.page
        shapes = {sid: s for sid, s in self.reachable(self.shapes()).items() if not s.get("dropped")}
        objs = [(sid, *G.centroid(s["polygon"])) for sid, s in shapes.items()]
        sel = N.band_select(objs, self.line[0], self.line[1], self.band)
        sel += [sid for sid, s in shapes.items() if sid not in sel and
                G.segment_intersects_polygon(self.line[0], self.line[1], s["polygon"])]
        sel = [o for o in sel if o not in self.removed]
        extra = [o for o in self.added if o not in sel]
        n = math.hypot(by - ay, bx - ax) or 1.0
        pos = {o: ((cy - ay) * (by - ay) + (cx - ax) * (bx - ax)) / n for o, cy, cx in objs}
        sel = sorted(sel + extra, key=lambda o: pos.get(o, 0.0))
        self.sequence = sel
        base = [sid for sid in self.line_base if sid not in self.removed]
        page.selection = base + [sid for sid in sel if sid not in base]
        page.numbering_changed()
