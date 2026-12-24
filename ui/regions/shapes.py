"""The Regions page's shape routing (docs/region_qc_module_plan.md §4, R3):
which shapes the tools work on (the open tab's: pieces in `Cores`,
exclusions in `Exclusions`), what a drawn polygon / circle becomes, the
selection (one or several shapes; the unit is one piece, never a whole
core), Merge, the shape menus, Delete and the jumps of the shared camera. A
mixin of `RegionsPage`.
"""

from __future__ import annotations

from ...qt.QtCore import Qt
from ...qt.QtWidgets import QApplication, QMessageBox

from ...core.regions import document as D


class ShapesMixin:

    def exclusions_tab_open(self) -> bool:
        return self.frame.left_tabs.currentWidget() is self.exclusions

    def _tab_changed(self, _i):
        """Another tab: the tools work on its shapes; nothing half done stays.
        Selected core masks stay selected (user 2026-10-19)."""
        self.commit_transform()                       # while the old tab's shapes are still the target
        # selected core masks stay selected: in Exclusions a reason makes them exclusions
        if self.ctl.busy() or self.ctl.pressed:
            self.ctl.abort_gesture()
        self.ctl.cancel()
        self.refresh()

    def finish_shape(self, polygon):
        """A drawn polygon / circle: an exclusion in `Exclusions`, otherwise
        a new core of its own (its colour follows its Run tick, as Find cores'); it is
        selected."""
        if self.cores_editable() and self.cores.study is None and not self.holder.d.get("map_sha256"):
            from ...core.tma.study import study_path
            import os
            if self.ctx.get("workspace_dir") and os.path.isfile(study_path(self.ctx["workspace_dir"])):
                self.say("The TMA study could not be loaded for this slide.")
                return
            sid = self.edit(D.add_drawn_core, polygon)
        elif self.cores.in_hidden_roi(polygon):
            self.refresh_view()                   # drawn where nothing is shown: nothing is made
            return
        else:
            sid = self.edit(D.add_exclusion, polygon, [], "all", "")
        if sid:
            self.select(sid)

    def shape_menu(self, sid):
        if self.holder is not None and sid in self.holder.d["exclusions"]:
            self.exclusions.menu(sid)
        elif self.holder is not None and sid in self.holder.d["pieces"]:
            self.cores.piece_menu(sid)

    def jump_to_shapes(self, polys):
        """Centre the viewer on shapes with a margin (a jump of the shared camera)."""
        from ...core.regions import geometry as G
        y0, y1, x0, x1 = G.bbox_of([q for p in polys for q in p], self.shape())
        m = max(y1 - y0, x1 - x0)
        self.jump_to([y0 - m, y1 + m, x0 - m, x1 + m])

    # ── the selection ──
    @property
    def selected(self):
        """The one selected shape, or None when none or several are selected."""
        return self.selection[0] if len(self.selection) == 1 else None

    @selected.setter
    def selected(self, sid):
        self.selection = [] if sid is None else [sid]

    @staticmethod
    def shift_held() -> bool:
        """Shift+click adds / removes (the user's item 9; Shift only, not Ctrl)."""
        return bool(QApplication.keyboardModifiers() & Qt.ShiftModifier)

    def select(self, pid):
        if pid != self.selected or len(self.selection) > 1:
            self.commit_transform()                   # another selection applies a pending transform
        self.selected = pid
        self._selection_changed()

    def toggle_selection(self, sid):
        """Shift+click: adds the shape, or takes it out."""
        if sid is None:
            return
        self.commit_transform()
        if sid in self.selection:
            self.selection.remove(sid)
        else:
            self.selection.append(sid)
        self._selection_changed()

    def select_many(self, ids, add=False):
        """A marquee's catch: replaces the selection (Shift: adds to it)."""
        self.commit_transform()
        out = list(self.selection) if add else []
        out += [i for i in ids if i not in out]
        self.selection = out
        self._selection_changed()

    def _selection_changed(self):
        if self.holder is not None:                   # an edit's result can lie only in a Hidden ROI
            self.selection = [s for s in self.selection if not self.cores.hidden(s)]
        self.exclusions.refresh()                     # its row and fields follow (or show the defaults)
        pid = self.selected
        if self.holder is not None and pid in self.holder.d["exclusions"]:
            self.cores.table.select_ident(pid)
        elif self.holder is not None and pid is not None:
            core = self.selected_core()
            if core is not None:
                self.cores.table.select_ident(self.holder.d["cores"][core]["position_key"] or core)
            else:
                self.cores.table.select_ident(pid)
        else:
            self.cores.table.select_ident("")
        self.cores.numbering_changed()                # Select ▸ Click numbers in the clicked order
        self.refresh_view()
        self._sync_enabled()

    def selected_core(self):
        if self.holder is None or self.selected not in self.holder.d["pieces"]:
            return None
        return self.holder.d["pieces"][self.selected]["owner"]

    def jump_to(self, bbox):
        if self.jump_box is not None:
            self.jump_box(list(bbox))

    def selected_pieces(self):
        d = self.holder.d if self.holder is not None else {"pieces": {}}
        return [s for s in self.selection if s in d["pieces"]]

    def _delete_selected(self):
        """Delete the selected shapes across tabs in one undo step."""
        if not self.selection or self.holder is None or self.holder.read_only:
            return
        selection = list(self.selection)
        if self.ctl.busy() or self.ctl.pressed:
            self.ctl.abort_gesture()
            self.selection = selection
        d = self.holder.d
        pieces = [s for s in selection if s in d["pieces"]]
        probe = self.cores._scope_probe()
        outside = [s for s in pieces if not self.cores.in_scope(d["pieces"][s]["owner"] or s, probe)]
        pieces = [s for s in pieces if s not in outside]
        exclusions = [s for s in selection if s in d["exclusions"]]
        targets = pieces + exclusions
        if self.ctl.transform is not None and self.ctl.transform.sid in targets:
            self.cancel_transform()
        if targets:
            def delete(draft):
                if pieces:
                    D.delete_pieces(draft, pieces)
                if exclusions:
                    D.delete_exclusions(draft, exclusions)
            self.edit(delete)
        self._selection_changed()                 # also when nothing could go: an aborted gesture's halo
        if outside:
            where = "the shown ROIs" if len(self.cores.rois()) >= 2 else "the current ROI"
            message = f"Core pieces outside {where} were not deleted."
            self.say(message)

    # ── masks <-> exclusions (user 2026-10-18) ──
    def masks_to_exclusions(self, ids, reasons, channels, note):
        """Selected core masks given a reason in the Exclusions tab become
        exclusions (one undo step); the new exclusions are selected."""
        if not self._can_convert_cores():
            return
        if not self.confirm_core_exclusions(ids):
            return
        uids = self.edit(D.pieces_to_exclusions, ids, reasons, channels, note)
        if uids:
            self.select_many(uids)

    def _can_convert_cores(self) -> bool:
        return self.holder is not None and not self.holder.read_only and self.cores_editable()

    def confirm_core_exclusions(self, ids):
        d = self.holder.d
        affected = {d["pieces"][p]["owner"] for p in ids if d["pieces"][p]["owner"]}
        released, review = [], []
        for uid in affected:
            core = d["cores"][uid]
            if not (core["position_key"] or core["custom_label"]):
                continue
            (released if all(p in ids for p in core["pieces"]) else review).append(self._core_name(uid))
        if not released and not review:
            return True
        message = f"Convert {len(ids)} core mask(s) to exclusions?"
        if released:
            message += "\nNumbers released (positions stop running): " + ", ".join(released)
        if review:
            message += "\nCores requiring review: " + ", ".join(review)
        return QMessageBox.question(self, "Convert core masks", message) == QMessageBox.Yes

    def pieces_to_exclusions(self, ids, reason):
        if not self._can_convert_cores():
            return
        if not self.confirm_core_exclusions(ids):
            return
        uids = self.edit(D.pieces_to_exclusions, ids, [reason])
        if uids:
            self.say(f"{len(uids)} core mask(s) made {reason} exclusion(s); see the Exclusions tab.")

    def exclusion_to_core(self, uid):
        """An exclusion back to a core mask; it stays selected (here, ticking
        a reason makes it an exclusion again)."""
        if not self._can_convert_cores():
            return
        pids = self.edit(D.exclusions_to_cores, [uid])
        if pids:
            self.select_many(pids)
            self.say("It is a core mask again.")

    # ── Merge ──
    def mask_operation(self, subtract=False):
        if self.holder is None or self.holder.read_only or not self.exclusions_tab_open():
            return
        ids = list(self.selection)
        try:
            _, masks = D._mask_inputs(self.holder.d, ids, subtract=subtract)
            if not subtract:
                import copy
                D.merge_exclusions(copy.deepcopy(self.holder.d), ids)
        except D.RegionsError as exc:
            self.say(str(exc))
            return
        if not subtract:
            sources = [("from_core" in e, e.get("from_core")) for e in masks]
            warning = " Different core sources will be cleared." if any(s != sources[0] for s in sources[1:]) else ""
            if QMessageBox.question(self, "Merge", f"Merge {len(ids)} masks?{warning}") != QMessageBox.Yes:
                return
        result = self.edit(D.subtract_exclusions if subtract else D.merge_exclusions, ids)
        if result:
            self.select_many(result if subtract else [result])

    def merge_blocker(self):
        """None when Merge can run, else why not (the button's tooltip)."""
        if self.holder is None or self.holder.read_only:
            return "nothing editable"
        if self.exclusions_tab_open():
            return "only cores merge"
        if not self.cores_editable():
            return "cores are edited in a whole-slide workspace"
        if len(self.selected_pieces()) < 2:
            return "select two or more pieces"
        if len(self.selected_pieces()) != len(self.selection):
            return "select core pieces only"
        return None

    def _core_name(self, uid):
        c = self.holder.d["cores"][uid]
        if c["position_key"]:
            rec = self.cores.labels_by_key().get(c["position_key"])
            return rec["label"] if rec else c["position_key"]
        return c["custom_label"] or "an unnumbered core"

    def merge_selected(self, mode="group"):
        """Merge ▸ Group: the selected pieces become one core; Merge ▸ Union:
        they also fuse into one outline (user 2026-10-18). With numbered
        cores among them the smallest number stays; the others are released
        -- asked first."""
        if self.merge_blocker() is not None:
            return
        self.commit_transform()
        ids = self.selected_pieces()
        study = self.cores.study
        try:
            plan = D.merge_plan(self.holder.d, ids, study)
        except D.RegionsError as exc:
            self.say(str(exc))
            return
        if plan["noop"] and mode == "group":
            self.say("These pieces are already one core.")
            return
        if mode == "union":
            from ...core.regions import geometry as G
            outline, why = G.union_outline([self.holder.d["pieces"][p]["polygon"] for p in ids], self.shape())
            if outline is None:
                self.say("These pieces are too far apart to fuse." if why == "too_far" else
                         "These pieces do not touch, so they cannot be fused; use Group to put them in one core.")
                return
        freed = [self._core_name(u) for u in plan["released"] + plan["cleared_labels"]]
        if freed:
            keep = self._core_name(plan["receiver"])
            if QMessageBox.question(self, "Merge",
                                    f"The merged core keeps {keep}. Released: {', '.join(freed)}. "
                                    "Continue?") != QMessageBox.Yes:
                return
        if mode == "union":
            pid = self.edit(D.union_pieces, ids, study)
            if pid:
                self.select(pid)
        else:
            self.edit(D.merge_pieces, ids, study)
