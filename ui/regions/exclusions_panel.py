"""The Regions page's `Exclusions` tab (docs/region_qc_module_plan.md §3,
§4, R3): blur / fold exclusion annotation -- marks only, pixels never
change, stored as drawn (never clipped), one polygon each.

* The list: number, reasons, channels, area, the core it lies in (live,
  the same rule as the lock: the core it overlaps most).
* The reasons (Blur / Fold / Other), the channels (all, or chosen ones) and
  a note: for the selected exclusion (each change one undo step), and the
  fields apply to the selected exclusion only.
* Drawing happens on the viewer with `Polygon` / `Circle` while this tab is
  open; `Select` / `Vertex` then pick and edit exclusions, Delete removes.
* In an ROI workspace exclusions are drawn as everywhere (only the cores
  are read-only there).
"""

from __future__ import annotations

from ...qt import is_checked
from ...qt.QtCore import Qt, Signal
from ...qt.QtGui import QColor
from ...qt.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...core.regions import document as D
from ...core.regions import geometry as G
from .overlay import BOUND_WIDTH

EXCL_COLOR = "#e040fb"
COLUMNS = ("#", "Reasons", "Channels", "Area", "Core")


class ExclusionsPanel(QWidget):
    changed = Signal()

    def __init__(self, page):
        super().__init__()
        self.page = page
        self._filling = False
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Choose Blur, Fold or Other to make a mask an exclusion."))
        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        lay.addWidget(self.lbl_info)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setObjectName("regions_exclusions_table")
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        self.lbl_target = QLabel("Select a mask to classify.")
        lay.addWidget(self.lbl_target)
        row = QHBoxLayout()
        self.cb = {}
        for key, text in (("blur", "Blur"), ("fold", "Fold"), ("other", "Other")):
            c = QCheckBox(text)
            self.cb[key] = c
            row.addWidget(c)
        row.addStretch()
        lay.addLayout(row)
        crow = QHBoxLayout()
        self.cb_all = QCheckBox("All channels")
        self.cb_all.setChecked(True)
        self.btn_channels = QPushButton("Channels…")
        self.lbl_channels = QLabel("")
        crow.addWidget(self.cb_all)
        crow.addWidget(self.btn_channels)
        crow.addWidget(self.lbl_channels, 1)
        lay.addLayout(crow)
        nrow = QHBoxLayout()
        nrow.addWidget(QLabel("Note:"))
        self.note = QLineEdit()
        nrow.addWidget(self.note, 1)
        lay.addLayout(nrow)
        self._channels = []
        self._rows = []
        self.table.cellClicked.connect(self._row_clicked)
        for key, c in self.cb.items():
            c.toggled.connect(lambda checked, reason=key: self._reason_edited(reason, checked))
        self.cb_all.toggled.connect(lambda _checked: self._fields_edited())
        self.btn_channels.clicked.connect(self._choose_channels)
        self.note.editingFinished.connect(self._fields_edited)

    # ── fields ──
    def reasons(self):
        return [k for k, c in self.cb.items() if c.isChecked()]

    def channels(self):
        return "all" if self.cb_all.isChecked() or not self._channels else list(self._channels)

    def _selected_uid(self):
        h = self.page.holder
        sel = self.page.selected
        return sel if h is not None and sel in h.d["exclusions"] else None

    def _selected_masks(self):
        """Core masks selected here (no exclusion selected): a reason ticked
        makes them exclusions (user 2026-10-19)."""
        h = self.page.holder
        if h is None or not self.page.exclusions_tab_open() or not self.page._can_convert_cores():
            return []
        return [s for s in self.page.selection if s in h.d["pieces"]]

    def _reason_edited(self, reason, checked):
        self._fields_edited(reason if checked else None)

    def _fields_edited(self, reason=None):
        if self._filling:
            return
        self.btn_channels.setEnabled(not self.cb_all.isChecked())
        masks = self._selected_masks()
        h = self.page.holder
        unclassified = [s for s in self.page.selection if h is not None and s in h.d["exclusions"]
                        and not h.d["exclusions"][s]["reasons"]]
        if self.page.exclusions_tab_open() and (masks or len(self.page.selection) > 1):
            if reason and (masks or unclassified):
                focused = next((c for c in self.cb.values() if c.hasFocus()), None)
                if masks and not self.page.confirm_core_exclusions(masks):
                    self._show_fields()
                    return
                self.page.ctl.cancel()
                ids = self.page.edit(D.classify_masks, unclassified, masks, reason)
                if ids:
                    self.page.select_many(ids)
                    if focused is not None and focused.isEnabled():
                        focused.setFocus()
            return
        uid = self._selected_uid()
        if uid is None:
            return
        if self.page.holder.read_only:
            self._show_fields()
            return
        reasons = self.reasons()
        e = self.page.holder.d["exclusions"][uid]
        if not reasons and "from_core" in e:                 # restore a converted core mask
            if self.page._can_convert_cores():
                self.page.exclusion_to_core(uid)
                return
            self.page.say("An exclusion needs at least one reason (cores are not edited in this workspace).")
            self._show_fields()
            return
        new = (sorted(reasons), self.channels(), self.note.text().strip())
        if new != (e["reasons"], e["channels"], e["note"]):
            self.page.commit_transform()
            if self.page.cores.hidden(uid):               # just moved to where nothing is shown
                return
            self.page.ctl.cancel()
            self.page.edit(D.update_exclusion, uid, reasons=new[0], channels=new[1], note=new[2])

    def _choose_channels(self):
        names = self.page.ctx.get("channel_names") or []
        dlg = QDialog(self)
        dlg.setWindowTitle("Channels")
        lay = QVBoxLayout(dlg)
        lst = QListWidget()
        for n in names:
            it = QListWidgetItem(n)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if n in self._channels else Qt.Unchecked)
            lst.addItem(it)
        lay.addWidget(lst)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        if dlg.exec() != QDialog.Accepted:
            return
        chosen = [lst.item(i).text() for i in range(lst.count()) if is_checked(lst.item(i).checkState())]
        self.set_channel_choice(chosen)

    def set_channel_choice(self, chosen):
        self._channels = list(chosen)
        self._filling = True
        self.cb_all.setChecked(not chosen)
        self._filling = False
        self.lbl_channels.setText(", ".join(chosen))
        self._fields_edited()

    def _show_fields(self):
        """Show the selected exclusion or a blank classification choice."""
        uid = self._selected_uid()
        masks = self._selected_masks()
        h = self.page.holder
        unclassified = [s for s in self.page.selection if h and s in h.d["exclusions"]
                        and not h.d["exclusions"][s]["reasons"]]
        count = len(masks) + len(unclassified)
        readonly = len(self.page.selection) - count
        if len(self.page.selection) == 1 and uid is not None:
            label = "Selected exclusion:"
        elif self.page.selection:
            label = f"{count} classifiable mask(s); {readonly} read-only object(s)."
            if count:
                label += " tick a reason to classify."
        else:
            label = "Select a mask to classify."
        self.lbl_target.setText(label)
        e = h.d["exclusions"][uid] if uid is not None and len(self.page.selection) == 1 else {
            "reasons": [], "channels": "all", "note": ""}
        self._filling = True
        for k, c in self.cb.items():
            c.setChecked(k in e["reasons"])
        self._channels = [] if e["channels"] == "all" else list(e["channels"])
        self.cb_all.setChecked(e["channels"] == "all")
        self.lbl_channels.setText("" if e["channels"] == "all" else ", ".join(e["channels"]))
        self.note.setText(e["note"])
        h = self.page.holder
        self.btn_channels.setEnabled(e["channels"] != "all" and h is not None and not h.read_only
                                     and not self._several())
        self._filling = False

    # ── list ──
    def _several(self):
        h = self.page.holder
        return h is not None and sum(s in h.d["exclusions"] for s in self.page.selection) > 1

    def refresh(self):
        h = self.page.holder
        editable = h is not None and not h.read_only
        classifiable = self._selected_masks() or (h and any(
            s in h.d["exclusions"] and not h.d["exclusions"][s]["reasons"] for s in self.page.selection))
        single_exclusion = len(self.page.selection) == 1 and self._selected_uid() is not None
        for w in self.cb.values():
            w.setEnabled(editable and bool(classifiable or single_exclusion))
        for w in (self.cb_all, self.note):
            w.setEnabled(editable and len(self.page.selection) == 1 and self._selected_uid() is not None)
        self.btn_channels.setEnabled(editable and len(self.page.selection) == 1 and not self.cb_all.isChecked())
        self._filling = True
        self.table.setRowCount(0)
        self._rows = []
        if h is not None:
            d = h.d
            links = self._links(d)
            px = self.page.ctx.get("pixel_um")
            um2 = (px[0] * px[1]) if px else None
            for n, (uid, e) in enumerate(d["exclusions"].items(), start=1):
                if self.page.cores.hidden(uid):
                    continue                              # the others keep their numbers
                a = G.area(e["polygon"])
                area = f"{a * um2 / 1e6:.3f} mm²" if um2 else f"{a:.0f} px²"
                core = links.get(uid)
                cells = (str(n), ", ".join(e["reasons"]) or "Unclassified",
                         "all" if e["channels"] == "all" else ", ".join(e["channels"]), area,
                         self._core_label(d, core))
                r = self.table.rowCount()
                self.table.insertRow(r)
                for j, v in enumerate(cells):
                    it = QTableWidgetItem(v)
                    if j == 0:
                        it.setForeground(QColor(EXCL_COLOR))
                    self.table.setItem(r, j, it)
                self._rows.append(uid)
        self.table.resizeColumnsToContents()
        self._filling = False
        uid = self._selected_uid()
        self.table.clearSelection()
        if uid in self._rows:
            self.table.selectRow(self._rows.index(uid))
        self._show_fields()

    def _links(self, d):
        from ...core.regions import lock as K
        if not d["exclusions"] or not d.get("map_sha256"):
            return {}
        try:
            exclusions = K.exclusion_regions(d)
            return K.exclusion_cores(d, exclusions, K.core_regions(d, include_excluded=True)) if exclusions else {}
        except Exception:                                   # noqa: BLE001
            return {}

    def _core_label(self, d, core):
        if not core or core not in d["cores"]:
            return ""
        key = d["cores"][core]["position_key"]
        rec = self.page.cores.labels_by_key().get(key) if key else None
        return rec["label"] if rec else ""

    def _row_clicked(self, row, _col):
        if not (0 <= row < len(self._rows)):
            return
        uid = self._rows[row]
        self.page.jump_to_shapes([self.page.holder.d["exclusions"][uid]["polygon"]])
        self.page.select(uid)

    # ── the overlay ──
    def draw_items(self):
        h = self.page.holder
        if h is None:
            return []
        out = []
        for n, (uid, e) in enumerate(h.d["exclusions"].items(), start=1):
            if self.page.cores.hidden(uid):
                continue
            classified = bool(e.get("reasons"))
            out.append({"id": uid, "polygon": e["polygon"], "color": EXCL_COLOR if classified else "#dddddd", "hatch": classified, "dash": not classified,
                        "hatch_style": "screen", "width": BOUND_WIDTH,
                        "label": f"E{n}" + (" " + "/".join(e["reasons"]) if classified else "")})
        return out

    def menu(self, uid):
        from ...qt.QtGui import QCursor
        from ...qt.QtWidgets import QMenu
        h = self.page.holder
        if h is None or h.read_only:
            return
        m = QMenu(self.page)
        if self.page.ctl.editable_shape(uid):
            m.addAction("Delete exclusion", lambda: self.page.edit(D.delete_exclusions, [uid]))
        m.exec(QCursor.pos())
