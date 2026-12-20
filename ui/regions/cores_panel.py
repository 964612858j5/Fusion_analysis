"""The Regions page's `Cores` tab (docs/region_qc_module_plan.md §4): the map
sheet, Find cores, the numbering panel and the core table -- F3's TMA page
widgets (`ui/tma/numbering_panel.py`, `ui/tma/core_table.py`) on the
Regions document (`core.regions`). What it shows lives here; what its
buttons and menus do is `CoresActions`.

TMA numbering is done in a whole-slide workspace only (plan §3): in an
ROI workspace the tab is read-only with a note.
"""

from __future__ import annotations

import os

from ...qt.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ...core.regions import display as DISPLAY
from ...core.regions import document as D
from ...core.regions import geometry as G
from ...core.regions import numbering as N
from ..tma.core_table import CoreTable
from ..tma.numbering_panel import NumberingPanel
from .cores_actions import CoresActions
from .overlay import BOUND_WIDTH
from .core_outlines import CORE_LABEL_MIN_PX

#: The outlines (backlog 28, docs/v17_core_colours_plan.md): a core green
#: when the analysis takes it, else yellow, as in Step 1 to 3; two
#: numbering reminders of this page only: orange (numbering to check), grey
#: dashed (a piece of no core). A left-out piece: yellow dashed.
COLOR = {"analysed": DISPLAY.GREEN, "not_analysed": DISPLAY.YELLOW, "review": "#fb8c00", "piece": "#9e9e9e"}


class CoresPanel(QWidget, CoresActions):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.study = self.candidates = None
        self._detecting = False
        self._gen = 0
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.btn_map = QPushButton("Choose map sheet…")
        self.btn_find = QPushButton("Find cores")
        top.addWidget(self.btn_map)
        top.addWidget(self.btn_find)
        lay.addLayout(top)
        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        lay.addWidget(self.lbl_info)
        self.numbering = NumberingPanel()
        lay.addWidget(self.numbering)
        self.table = CoreTable()
        lay.addWidget(self.table, 1)
        self.btn_map.clicked.connect(self.choose_map)
        self.btn_find.clicked.connect(self.find_cores)
        self.numbering.target_changed.connect(self.page.numbering_changed)
        self.numbering.confirm.connect(self.confirm_numbering)
        self.numbering.reverse.connect(self.reverse_numbering)
        self.numbering.cancel.connect(self.cancel_numbering)
        self.table.row_clicked.connect(self.row_clicked)
        self.table.current_row_changed.connect(self.table_current_row_changed)
        self.table.run_toggled.connect(self.run_toggled)
        self.table.runs_set.connect(self.runs_set)
        self.table.context_requested.connect(self.row_menu)
        self.table.search_requested.connect(self.search_rows)
        self.table.hidden_selection.connect(lambda: self.say("The selected shape is hidden by the current table filter."))
        self.table.cell_edited.connect(self.edit_cell)

    def table_current_row_changed(self, kind, ident):
        ctl = self.page.ctl
        if len(self.page.selection) > 1 or ctl.line is not None or ctl.transform is not None:
            return
        self.row_clicked(kind, ident, False, jump=False)

    def search_rows(self, text, explicit):
        q = text.strip().casefold()
        if not q or self.page.holder is None:
            return
        ctl = self.page.ctl
        if not explicit and (len(self.page.selection) > 1 or ctl.line is not None or ctl.transform is not None):
            return
        rows = [r for i, r in enumerate(self.table._rows) if not self.table.table.isRowHidden(i)]
        d = self.page.holder.d

        def has_geometry(r):
            if r["kind"] == "position":
                return any(c["position_key"] == r["id"] and c["pieces"] for c in d["cores"].values())
            return r["kind"] in ("core", "piece", "mask")

        def exact(r, fields):
            return any(str(r.get(k) or "").strip().casefold() == q for k in fields)

        positions = [r for r in rows if exact(r, ("position",))]
        fields = [r for r in rows if exact(r, ("donor", "sample"))]
        geometric = [r for r in rows if has_geometry(r)]
        chosen = (positions[0] if len(positions) == 1 else
                  fields[0] if len(fields) == 1 else
                  geometric[0] if len(geometric) == 1 or (explicit and geometric) else None)
        if chosen is None and explicit and rows:
            chosen = rows[0]
        if chosen is not None:
            self.table.select_ident(chosen["id"])
            if has_geometry(chosen):
                self.row_clicked(chosen["kind"], chosen["id"], False)

    # ── state ──
    def reset(self):
        self.reset_jobs()
        self.study = self.candidates = None
        self._scope_kept = None
        self.reversed = False
        self._excl_scope = {}
        self.lbl_info.clear()
        self.numbering.set_records([])
        self.numbering.start.setEditText("")
        self.numbering.end.setEditText("")
        self.numbering.show_plan(None)
        self.table.find.clear()
        self.table.filter.setCurrentIndex(0)
        self.table.table.clearSelection()

    def reset_jobs(self):
        """Results of jobs started before now are dropped when they arrive."""
        self._gen += 1
        if self._detecting:                 # the dropped job's "Finding cores…" goes with it
            self.lbl_info.setText("")
        self._detecting = False

    def load_study(self):
        from ...core.tma import dearray as da
        from ...core.tma.study import StudyError, load_study
        ctx = self.page.ctx
        try:
            st = load_study(ctx["workspace_dir"])
        except StudyError as exc:
            self.say(str(exc))
            st = None
        if st is not None and st["slide_id"] != ctx["slide_id"]:
            self.say(f"This project's TMA study is for another slide ({st.get('slide_path')}).")
            st = None
        self.study = st
        self.candidates = None
        if st is not None:
            n = da.next_version(ctx["workspace_dir"]) - 1
            if n >= 1:
                self.candidates = da.load_candidates(ctx["workspace_dir"], n)
            self.numbering.set_records([r for r in self.records() if r["occupied"]])

    def records(self):
        from ...core.tma.cores import position_key
        if self.study is None:
            return []
        sheet = self.study["map_sheet"]
        doc = self.page.holder.d if self.page.holder is not None else {}
        out = []
        for p in sheet["positions"]:
            key = position_key(self.study["slide_id"], sheet["sha256"], p["position_id"])
            donor, sample = D.effective_sample(doc, key, p)
            out.append({"position_id": p["position_id"], "x": p["x"], "y": p["y"],
                        "label": f"X{p['x']}-Y{int(p['y']):02d}", "donor": donor, "sample": sample,
                        "occupied": bool(p["donor_block_id"]), "position_key": key})
        return out

    def labels_by_key(self):
        return {r["position_key"]: r for r in self.records()}

    def say(self, text):
        self.lbl_info.setText(text)
        print(f"[Regions] {text}")

    def nucleus_channel(self):
        names = self.page.ctx.get("channel_names") or []
        return next((n for n in names if n.strip().lower() == "dapi"), None)

    def map_unattached(self) -> bool:
        """The study exists and the open document has cores found without
        its map sheet (docs/v17_find_cores_without_map_plan.md §3.2.4)."""
        h = self.page.holder
        return self.study is not None and h is not None and not h.d.get("map_sha256")

    def can_attach_map(self) -> bool:
        """... and it can be attached here: an editable whole-slide draft."""
        h = self.page.holder
        return self.map_unattached() and not h.read_only and self.valid_parent()

    def valid_parent(self):
        parent = self.page.ctx.get("parent")
        return (self.page.cores_editable() or bool(parent and len(parent.get("bbox_fullres") or []) == 4)
                or bool(not self.page._roi_scope_available and self.page.ctx.get("parents")))

    def map_blocker(self):
        """Why numbering cannot run because of the map sheet, or ""."""
        if self.study is None:
            return "No TMA map sheet is loaded yet: choose the map sheet to number the cores."
        h = self.page.holder
        if h is not None and not h.d.get("map_sha256"):
            return "The map sheet is not attached to these cores yet: click Attach map sheet."
        return ""

    def sync_enabled(self, editable):
        pd = self.page.ctx.get("workspace_dir")
        # the words follow the state, the enabled state where it can be done
        self.btn_map.setText("Attach map sheet" if self.map_unattached() else "Choose map sheet…")
        self.btn_map.setEnabled(editable and bool(pd) and self.valid_parent()
                                and (self.can_attach_map()
                                     or (self.study is None and (self.page.holder is None or editable))))
        self.btn_find.setEnabled(bool(pd) and self.nucleus_channel() is not None and not self._detecting
                                 and self.page.holder is not None and not self.page.holder.read_only
                                 and self.valid_parent())
        self.table.setEnabled(self.page._roi_scope_available)
        self.numbering.setEnabled(self.page._roi_scope_available and self.numbering_allowed())

    # ── the overlay ──
    def draw_parts(self):
        """(items, selected ids, handle polygon, order labels) of the pieces."""
        h = self.page.holder
        if h is None:
            return [], set(), None, {}
        d = h.d
        labels = self.labels_by_key()
        analysed = DISPLAY.analysed_uids(d, self.study)
        order = {}
        if self.numbering_allowed():
            plan = self.current_plan()
            for pair in plan["pairs"]:
                obj = pair["object"]
                carrier = d["cores"][obj]["pieces"][0] if obj in d["cores"] else obj
                order[carrier] = f"{pair['number']} → {pair['record']['label']}"
        items = []
        parents = self.page.ctx.get("parents") or ([] if self.page.cores_editable() else [self.page.ctx.get("parent")])
        parents = [p for p in parents if p]
        visible_rois = self.page.ctx.get("visible_rois", parents)
        hidden_rois = self.page.ctx.get("hidden_rois", [])
        probes_visible = [None] * len(visible_rois)
        probes_hidden = [None] * len(hidden_rois)
        shape = tuple(d["slide_shape"])
        if parents:
            eligible = set()
            for uid in analysed:
                polys = [d["pieces"][p]["polygon"] for p in d["cores"][uid]["pieces"]]
                if not polys:
                    continue
                outline = G.region_outline(polys, shape)
                if G.has_area(outline) and D.intersecting_regions(outline["polygon_fullres"], visible_rois, shape, probes=probes_visible, first=True):
                    eligible.add(uid)
            analysed = eligible
        for pid, p in d["pieces"].items():
            it = {"id": pid, "polygon": p["polygon"]}
            if "visible_rois" in self.page.ctx and self.page.ctx.get("parents"):
                outside = self.page.ctx.get("outside_roi", False)
                if outside and hidden_rois:
                    polygons = ([d["pieces"][q]["polygon"] for q in d["cores"][p["owner"]]["pieces"]]
                                if p["owner"] else [p["polygon"]])
                    shape = tuple(d["slide_shape"])
                    shown = any(D.intersecting_regions(poly, visible_rois, shape, probes=probes_visible, first=True)
                                for poly in polygons)
                    hidden = any(D.intersecting_regions(poly, hidden_rois, shape, probes=probes_hidden, first=True)
                                 for poly in polygons)
                    if hidden and not shown:
                        continue
                it["roi_clip"] = (visible_rois, hidden_rois, outside)
            if p["dropped"]:
                it.update(color=COLOR["not_analysed"], dash=True)
            elif p["owner"] is None:
                it.update(color=COLOR["piece"], dash=True)
            else:
                c = d["cores"][p["owner"]]
                key = c["position_key"]
                it["color"] = (COLOR["review"] if not parents and c["mapping"] == "review" else
                               COLOR["analysed"] if p["owner"] in analysed else COLOR["not_analysed"])
                it["owner"] = p["owner"]
                it["dot"] = bool(d.get("map_sha256") and not key)
                it["width"] = BOUND_WIDTH         # every core as thick (backlog 26, 28)
                if c["pieces"][0] == pid:
                    if key:
                        r = labels.get(key, {})
                        it["label"] = f"{r.get('label', '?')} {r.get('donor', '')}".strip()
                    elif c["custom_label"]:
                        it["label"] = f"{c['custom_label']} (custom)"
                    if it.get("label") or pid in order:
                        polys = [d["pieces"][piece]["polygon"] for piece in c["pieces"]]
                        points = [point for poly in polys for point in poly]
                        cy, cx = (G.centroid(polys[0]) if len(polys) == 1
                                  else D.core_centre(d, p["owner"]))
                        it["label_geometry"] = (cx, cy, min(q[0] for q in points), min(q[1] for q in points),
                                                max(q[0] for q in points), max(q[1] for q in points))
                        it["label_min_px"] = CORE_LABEL_MIN_PX
            items.append(it)
        sel = set(self.page.selection)        # the unit is one piece, never the whole core (§9)
        handles = None
        if self.page.selected in d["pieces"]:
            handles = d["pieces"][self.page.selected]["polygon"]
        return items, sel, handles, order

    # ── the table ──
    def _set_table_rows(self, rows, counts, read_only):
        h = self.page.holder
        if h is not None and self.numbering_allowed():
            d = h.d
            for row in rows:
                kind, ident = row["kind"], row["id"]
                obj = (D.holder_of(d, ident) if kind == "position" else ident)
                if obj in d["cores"] or obj in d["exclusions"] or (
                        obj in d["pieces"] and not d["pieces"][obj]["dropped"]):
                    row["editable"] = ((1, 2, 3) if kind == "position" and row.get("occupied")
                                       and d["positions"][ident].get("observed") != "missing" else (1,))
        self.table.set_rows(rows, counts, read_only)
        self.refresh_scope_permissions()
        if h is not None and self.page.selected is not None:
            uid = self.page.selected_core()
            ident = (h.d["cores"][uid]["position_key"] or uid) if uid else self.page.selected
            self.table.select_ident(ident)

    def _mask_rows(self, probe=None):
        h = self.page.holder
        if h is None:
            return []
        return [{"kind": "mask", "id": uid, "run": None, "position": f"Mask E{n}",
                 "donor": "", "sample": "", "status": "Unclassified", "pieces": "", "tissue": ""}
                for n, (uid, e) in enumerate(h.d["exclusions"].items(), 1) if not e["reasons"] and self.in_scope(uid, probe)]

    def refresh(self):
        h = self.page.holder
        parents = self.page.ctx.get("parents") or ([] if self.page.cores_editable() else [self.page.ctx.get("parent")])
        parents = [p for p in parents if p]
        def core_status(status, uid):
            if uid is None or len(parents) < 2:
                return status
            d = h.d
            polys = [d["pieces"][p]["polygon"] for p in d["cores"][uid]["pieces"]]
            if not polys:
                return status
            crossing = D.crosses_regions(polys, parents, tuple(d["slide_shape"]))
            return status + ("·Multi-ROI" if crossing else "")

        recs = self.records()
        self.numbering.set_records([r for r in recs if r["occupied"]])
        probe = self._scope_probe()
        current = self.page.ctx.get("parent")
        membership_probes = [probe if probe is not None and p == current else None for p in parents]
        visible = self.page.ctx.get("visible_rois", parents)
        visible_probes = [None] * len(visible)
        membership = {}
        visibility = {}
        if h is not None and parents:
            d = h.d
            shape = tuple(d["slide_shape"])
            for uid, core in d["cores"].items():
                polys = [d["pieces"][p]["polygon"] for p in core["pieces"]]
                if not polys:
                    continue
                outline = G.region_outline(polys, shape)
                poly = outline["polygon_fullres"]
                membership[uid] = bool(D.intersecting_regions(poly, parents, shape, probes=membership_probes, first=True))
                visibility[uid] = (membership[uid] if visible == parents else
                                   bool(D.intersecting_regions(poly, visible, shape, probes=visible_probes, first=True)))
            if probe is not None:
                probe.cores = []
        def listed(uid):
            return not parents or membership.get(uid, False)
        if h is None or not h.d.get("map_sha256"):
            rows = [{"kind": "position", "id": r["position_key"], "run": None, "position": r["label"],
                     "donor": r["donor"], "sample": r["sample"], "status": "未对应" if r["occupied"] else "空位",
                     "pieces": "", "tissue": ""} for r in recs if self.page.cores_editable()]
            rows.extend(self._mask_rows(probe))
            if h is not None and h.d["pieces"]:
                # cores found without the map sheet: listed, not numbered (plan §3.2.6)
                d = h.d
                own_run = self.study is None      # no map sheet at all: each core has its own Run tick
                scoped = []
                for uid, c in d["cores"].items():
                    if not listed(uid):
                        continue
                    scoped.append(uid)
                    cy, cx = D.core_centre(d, uid)
                    rows.append({"kind": "core", "id": uid, "scope_visible": visibility.get(uid, True), "run": D.core_runs(d, uid) if own_run else None,
                                 "position": c["custom_label"] or f"core at ({cy:.0f}, {cx:.0f})", "donor": "",
                                 "sample": "", "status": core_status("未对应", uid), "pieces": len(c["pieces"]),
                                 "tissue": self._tissue(uid)})
                free = 0
                for pid, p in d["pieces"].items():
                    if p["owner"] is not None or not self.in_scope(pid, probe):
                        continue
                    cy, cx = G.centroid(p["polygon"])
                    free += not p["dropped"]
                    rows.append({"kind": "piece", "id": pid, "run": None,
                                 "position": f"piece {pid} ({cy:.0f}, {cx:.0f})", "donor": "", "sample": "",
                                 "status": f"Left out: {p['dropped']}" if p["dropped"] else "Unassigned piece",
                                 "pieces": 1, "tissue": ""})
                what = "Attach the map sheet" if self.study is not None else "Choose the map sheet"
                ticked = (f" ({sum(1 for u in scoped if D.core_runs(d, u))} ticked to run; only they are "
                          "analysed)" if own_run else "")
                self._set_table_rows(rows, f"{len(scoped)} cores found{ticked}, {free} unassigned pieces. "
                                    f"{what} to number them.", h.read_only)
                return
            n = sum(1 for r in recs if r["occupied"])
            self._set_table_rows(rows, f"With samples {n}." if rows else "", True)
            if self.candidates is not None and not self._detecting:
                self.lbl_info.setText(f"Candidates v{self.candidates['version']}: {len(self.candidates['candidates'])} found")
            return
        d = h.d
        held = {c["position_key"]: u for u, c in d["cores"].items() if c["position_key"]}
        # One row per core (user ruling 2026-11-18): while a found core still
        # has no number, a map position no core holds is not listed -- it
        # would be the same core a second time -- only counted. Once every
        # core is numbered, the positions left (no core found for them) are
        # listed, so they can be marked missing; a missing one always is.
        numbering_open = any(not c["position_key"] for c in d["cores"].values())
        waiting = 0
        rows, n = [], {"numbered": 0, "review": 0, "open": 0, "missing": 0, "excluded": 0}
        for r in recs:
            key, occ = r["position_key"], r["occupied"]
            st = D.status_text(d, key, occ) if key in d["positions"] else ("未对应" if occ else "空位")
            uid = held.get(key)
            if not self.page.cores_editable() and (uid is None or not listed(uid)):
                continue
            if (numbering_open and uid is None
                    and (d["positions"].get(key) or {}).get("observed") != "missing"):
                waiting += occ
                continue
            rows.append({"kind": "position", "id": key, "scope_visible": visibility.get(uid, True), "occupied": occ,
                         "run": d["positions"][key]["run"] if occ and key in d["positions"] else None,
                         "position": r["label"], "donor": r["donor"], "sample": r["sample"], "status": core_status(st, uid),
                         "pieces": len(d["cores"][uid]["pieces"]) if uid else "", "tissue": self._tissue(uid)})
            if occ:
                head = st.split("·")[0]
                n["numbered"] += head == "已对应"
                n["review"] += head == "待复核"
                n["open"] += head == "未对应"
                n["missing"] += head == "缺失"
                n["excluded"] += "排除" in st
        for uid, c in d["cores"].items():
            if not c["position_key"] and listed(uid):
                cy, cx = D.core_centre(d, uid)
                rows.append({"kind": "core", "id": uid, "scope_visible": visibility.get(uid, True), "run": None,
                             "position": c["custom_label"] or f"core at ({cy:.0f}, {cx:.0f})", "donor": "",
                             "sample": "", "status": core_status("Custom: information to complete" if c["custom_label"] else "未对应", uid),
                             "pieces": len(c["pieces"]), "tissue": self._tissue(uid)})
        free = dropped = 0
        for pid, p in d["pieces"].items():
            if p["owner"] is not None or not self.in_scope(pid, probe):
                continue
            dropped += bool(p["dropped"])
            free += not p["dropped"]
            cy, cx = G.centroid(p["polygon"])
            rows.append({"kind": "piece", "id": pid, "run": None, "position": f"piece {pid} ({cy:.0f}, {cx:.0f})",
                         "donor": "", "sample": "",
                         "status": f"Left out: {p['dropped']}" if p["dropped"] else "Unassigned piece",
                         "pieces": 1, "tissue": "" if p.get("tissue") is None else f"{p['tissue']:.2f}"})
        total = (sum(1 for r in recs if r["occupied"]) if self.page.cores_editable() else
                 sum(1 for row in rows if row["kind"] == "position" and row["occupied"]))
        counts = (f"With samples {total}: numbered {n['numbered']}, to confirm {n['review']}, not numbered "
                  f"{n['open']}, missing {n['missing']}, excluded {n['excluded']}. "
                  f"Pieces: unassigned {free}, left out {dropped}.")
        if waiting:
            counts = (f"{waiting} map position(s) waiting for a core: number the cores found. " + counts)
        rows.extend(self._mask_rows(probe))
        self._set_table_rows(rows, counts, h.read_only)

    def _tissue(self, uid):
        if uid is None:
            return ""
        d = self.page.holder.d
        vals = [(G.area(d["pieces"][p]["polygon"]), d["pieces"][p]["tissue"]) for p in d["cores"][uid]["pieces"]
                if d["pieces"][p].get("tissue") is not None]
        if not vals or not sum(w for w, _ in vals):
            return ""
        return f"{sum(w * t for w, t in vals) / sum(w for w, _ in vals):.2f}"

    # ── the numbering preview ──
    def numbering_sequence(self, probe=None):
        """The cores to number, in the order they get the records: the
        user's own order (`base_sequence`). Reverse only turns the shown
        numbers round (user 2026-10-19), never which core gets which record."""
        base = self.base_sequence(probe)
        if not base:
            self.reversed = False                     # nothing chosen: Reverse starts afresh
        return base

    def shown_number(self, obj, seq):
        """The number shown for `obj` in the list and on the viewer: its place
        in the user's order, counted from the other end after Reverse."""
        k = seq.index(obj) + 1
        return len(seq) + 1 - k if self.__dict__.get("reversed") else k

    def base_sequence(self, probe=None):
        """The cores in the user's own order: the line's / clicks' sequence,
        or with Select ▸ Click the selected cores in the order they were
        clicked (user 2026-10-18)."""
        page, ctl = self.page, self.page.ctl
        if page.holder is None or page.frame.left_tabs.currentWidget() is not self:
            return []
        d, out = page.holder.d, []
        visible = None
        if not page.cores_editable() and probe is None:
            rows = self.table._rows
            ids = {r["id"] for r in rows if r.get("scope_editable", True)}
            visible = {u for u, c in d["cores"].items() if u in ids or c["position_key"] in ids}
            visible.update(r["id"] for r in rows if r["kind"] in ("piece", "mask")
                           and r.get("scope_editable", True))
            masks = [sid for sid in page.selection if sid in d["exclusions"] and sid not in visible]
            if masks:
                probe = self._scope_probe()
                visible.update(sid for sid in masks if self.in_scope(sid, probe))
        for sid in page.selection:
            p = d["pieces"].get(sid)
            if sid in d["exclusions"]:
                obj = sid
            elif p is None or p["dropped"]:
                continue
            else:
                obj = p["owner"] or sid
            if obj not in out and (obj in visible if visible is not None else self.in_scope(obj, probe)):
                out.append(obj)
        return out

    def numbering_allowed(self) -> bool:
        """Numbering follows the DOCUMENT's map sheet, not the study alone
        (plan §3.2.4): after an Undo of the attach the study is still there,
        the positions are not."""
        h = self.page.holder
        return (self.page._roi_scope_available and self.page.frame.left_tabs.currentWidget() is self and h is not None and not h.read_only and self.study is not None and self.valid_parent()
                and h.d.get("map_sha256") == self.study["map_sheet"]["sha256"])

    def refresh_scope_permissions(self):
        h = self.page.holder
        if h is None:
            return
        d = h.d
        parent = self.page.ctx.get("parent")
        parents = self.page.ctx.get("parents") or ([] if self.page.cores_editable() else [parent])
        parents = [p for p in parents if p]
        probe = None
        # Loose pieces and unclassified masks follow the edit focus; core rows
        # retain their workspace-wide membership and crossing status.
        def loose_in_scope(uid, polygon):
            nonlocal probe
            if not self.page._roi_scope_available:
                return False
            if self.page.cores_editable():
                return True
            if not parent:
                return False
            box = G.bbox_of(polygon, tuple(d["slide_shape"]))
            b = parent.get("bbox_fullres") or [0, d["slide_shape"][0], 0, d["slide_shape"][1]]
            if not (box[0] < b[1] and b[0] < box[1] and box[2] < b[3] and b[2] < box[3]):
                return False
            probe = probe or self._scope_probe()
            return self.in_scope(uid, probe)
        loose = []
        for pid, p in d["pieces"].items():
            if p["owner"] is not None or not loose_in_scope(pid, p["polygon"]):
                continue
            cy, cx = G.centroid(p["polygon"])
            loose.append({"kind": "piece", "id": pid, "run": None,
                          "position": f"piece {pid} ({cy:.0f}, {cx:.0f})", "donor": "", "sample": "",
                          "status": f"Left out: {p['dropped']}" if p["dropped"] else "Unassigned piece",
                          "pieces": 1, "tissue": "" if p.get("tissue") is None else f"{p['tissue']:.2f}"})
        loose.extend({"kind": "mask", "id": uid, "run": None, "position": f"Mask E{n}",
                      "donor": "", "sample": "", "status": "Unclassified", "pieces": "", "tissue": ""}
                     for n, (uid, e) in enumerate(d["exclusions"].items(), 1)
                     if not e["reasons"] and loose_in_scope(uid, e["polygon"]))
        old = [r for r in self.table._rows if r["kind"] in ("piece", "mask")]
        if {(r["kind"], r["id"]) for r in old} != {(r["kind"], r["id"]) for r in loose}:
            import re
            rows = [r for r in self.table._rows if r["kind"] not in ("piece", "mask")]
            for row in loose:
                if self.numbering_allowed() and (row["kind"] == "mask" or not d["pieces"][row["id"]]["dropped"]):
                    row["editable"] = (1,)
            rows.extend(loose)
            free = sum(r["kind"] == "piece" and not d["pieces"][r["id"]]["dropped"] for r in loose)
            dropped = sum(r["kind"] == "piece" and bool(d["pieces"][r["id"]]["dropped"]) for r in loose)
            counts = self.table.counts.text()
            counts = re.sub(r"\d+ unassigned pieces", f"{free} unassigned pieces", counts)
            counts = re.sub(r"Pieces: unassigned \d+, left out \d+",
                            f"Pieces: unassigned {free}, left out {dropped}", counts)
            self.table.set_rows(rows, counts, h.read_only)
        for row in self.table._rows:
            uid = D.holder_of(d, row["id"]) if row["kind"] == "position" else row["id"]
            if uid not in d["cores"]:
                row["scope_editable"] = self.page.cores_editable() or (uid is not None and row["kind"] in ("piece", "mask"))
                continue
            if self.page.cores_editable():
                row["scope_editable"] = True
            elif not self.page._roi_scope_available or not parent:
                row["scope_editable"] = False
            else:
                polys = [d["pieces"][p]["polygon"] for p in d["cores"][uid]["pieces"]]
                box = G.bbox_of([q for poly in polys for q in poly], tuple(d["slide_shape"]))
                possible = []
                for p in parents:
                    b = p.get("bbox_fullres") or [0, d["slide_shape"][0], 0, d["slide_shape"][1]]
                    if box[0] < b[1] and b[0] < box[1] and box[2] < b[3] and b[2] < box[3]:
                        possible.append(p)
                if not possible:
                    row["scope_editable"] = False
                elif len(possible) == 1:
                    row["scope_editable"] = possible[0].get("bbox_fullres") == parent.get("bbox_fullres") and possible[0].get("polygon_fullres") == parent.get("polygon_fullres")
                else:
                    probe = probe or self._scope_probe()
                    row["scope_editable"] = self.in_scope(uid, probe)
        self.table.set_row_permissions()

    def _scope_probe(self):
        if self.page.cores_editable() or self.page.holder is None or not self.page.ctx.get("parent"):
            self._scope_kept = None                      # no ROI: let a large raster go
            return None
        from ...core.regions.raster import AnalysisRaster
        par, shape = self.page.ctx["parent"], tuple(self.page.holder.d["slide_shape"])
        # The ROI's raster is kept while the ROI and the slide stay the same
        # (user 2026-12-18): drawing a large ROI at full resolution on every
        # refresh made tab switches, Delete and Undo take up to a second.
        key = (shape, tuple(par.get("bbox_fullres") or ()),
               tuple(tuple(q) for q in par.get("polygon_fullres") or ()))
        kept = self.__dict__.get("_scope_kept")
        if kept is None or kept[0] != key:
            kept = self._scope_kept = (key, AnalysisRaster({"mode": "cores", "slide_shape": list(shape),
                                                            "parent": par, "cores": [], "exclusions": []}))
        return kept[1]

    def in_scope(self, obj, probe=None):
        if not self.page._roi_scope_available:
            return False
        if self.page.cores_editable():
            return True
        from ...core.regions.raster import ShapeRaster
        d = self.page.holder.d
        if not self.page.ctx.get("parent"):
            return False
        if obj in d["cores"]:
            polys = [d["pieces"][p]["polygon"] for p in d["cores"][obj]["pieces"] if p in d["pieces"]]
            polys = [G.region_outline(polys, tuple(d["slide_shape"]))["polygon_fullres"]] if polys else []
        elif obj in d["pieces"]:
            polys = [d["pieces"][obj]["polygon"]]
        elif obj in d["exclusions"]:
            polys = [d["exclusions"][obj]["polygon"]]
        else:
            return False
        probe = probe or self._scope_probe()
        shape = tuple(d["slide_shape"])
        return any(probe.parent.overlaps(tuple(G.bbox_of(poly, shape))) and
                   (self._vertex_inside(probe, poly, shape) or
                    self._polygon_meets(probe, ShapeRaster(poly, shape))) for poly in polys)

    @staticmethod
    def _vertex_inside(probe, poly, shape) -> bool:
        """A vertex of `poly` on a pixel of the ROI: cv2.fillPoly always sets
        a vertex's own pixel, so this is a pixel the shape and the ROI share
        -- the same answer `_polygon_meets` would give, without rasterising
        the shape (most shapes in a refresh lie well inside the ROI)."""
        y0, y1, x0, x1 = (int(v) for v in G.bbox_of(poly, shape))
        for x, y in poly[::max(1, len(poly) // 8)]:
            py, px = int(y - y0) + y0, int(x - x0) + x0      # where G.fill puts it
            if y0 <= py < y1 and x0 <= px < x1:
                part = probe.parent.part((py, py + 1, px, px + 1))
                if part is not None and part[1].any():
                    return True
        return False

    @staticmethod
    def _polygon_meets(probe, raster):
        probe.cores = [raster]
        try:
            return probe.core_meets_parent(0)
        finally:
            probe.cores = []                             # the kept probe holds only the ROI

    def numbering_changed(self):
        probe = None
        seq = self.numbering_sequence(probe)
        line = self.page.ctl.tool == "line" and self.page.ctl.line is not None   # even one through no core
        active = self.numbering_allowed() and (bool(seq) or line)
        self.numbering.show_plan(self.current_plan(probe) if active else None, active=active)

    def current_plan(self, probe=None):
        seq = self.numbering_sequence(probe)
        try:
            records = self.target_records()
        except D.RegionsError as exc:
            return {"ok": False, "problems": [str(exc)], "pairs": [], "conflicts": [],
                    "count_text": f"Selected {len(seq)} / target ?"}
        plan = N.plan_binding(self.page.holder.d, seq, records)
        for pair in plan["pairs"]:
            e = self.page.holder.d["exclusions"].get(pair["object"])
            if e is not None:
                pair["conversion"] = "exclusion → core" if e["reasons"] else "mask → core"
        plan["count_text"] = f"Selected {len(seq)} / target {len(records)}"
        for p in plan["pairs"]:                            # the number shown for the core (turned by Reverse)
            p["number"] = self.shown_number(p["object"], seq) if p["object"] in seq else None
        if not plan["ok"]:
            plan["pairs"] = []
        return plan

    def target_records(self):
        a, b = self.numbering.target()
        if a is None or b is None:
            raise D.RegionsError("choose the start and the end record")
        effective = {r["position_id"]: r for r in self.records()}
        return [effective[r["position_id"]] for r in N.walk_records(self.study, a, b)]

    def select_preview_pending(self) -> bool:
        """A Select ▸ Click numbering ready to confirm (Ctrl+Z drops it
        before undoing an edit, as for a line)."""
        page = self.page
        if (page.ctl.tool != "select" or not self.numbering_allowed() or not self.numbering_sequence()):
            return False
        plan = self.current_plan()
        d = page.holder.d                         # already bound as planned (just confirmed): nothing pending
        return bool(plan["ok"]) and any(
            (d["cores"].get(p["core"] or "") or {}).get("position_key") != p["record"]["position_key"]
            for p in plan["pairs"])

    def reverse_numbering(self):
        """Reverse (user 2026-10-19): the numbers turn round -- 1 2 3 becomes
        3 2 1 in the list and on the viewer; each core keeps its record."""
        self.reversed = not self.__dict__.get("reversed")
        self.page.numbering_changed()

    def cancel_numbering(self):
        page = self.page
        self.reversed = False
        if page.ctl.tool == "select":
            page.select(None)
        else:
            page.ctl.cancel()
            page.select(None)

    def project_dir(self):
        return self.page.ctx.get("workspace_dir")

    def basename(self, path):
        return os.path.basename(path or "")
