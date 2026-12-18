"""What the `Cores` tab's buttons and menus do (plan §4; ported from F3's
`ui/tma/page_actions.py` onto the Regions document): confirm a numbering,
number one core, the piece / position menus, the map sheet,
Find cores. Every edit goes through `page.edit` (one undo step). A mixin
of `CoresPanel`.
"""

from __future__ import annotations

from ...qt.QtGui import QCursor
from ...qt.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox

from ..theme import dialogs as theme_dialogs

from ...core.regions import document as D
from ...core.regions import geometry as G
from ...core.regions import numbering as N


class CoresActions:

    # ── numbering ──
    def confirm_numbering(self):
        page = self.page
        if not self.numbering_allowed():
            self.say(self.map_blocker() or "Numbering is not possible here.")
            return
        page.commit_transform()
        probe = self._scope_probe()
        plan = self.current_plan(probe)
        if not plan["ok"]:
            self.say("; ".join(plan["problems"]))
            return
        if any(c["kind"] == "record_held" and not self.in_scope(c["core"], probe) for c in plan["conflicts"]):
            self.say("A number is held outside this ROI; edit the number within this workspace.")
            return
        if self._missing_targets(plan):
            return
        h, revision, context = page.holder, page.holder.revision, dict(page.ctx)
        exclusions = [p["object"] for p in plan["pairs"] if p["object"] in h.d["exclusions"]]
        if exclusions and QMessageBox.question(
                page, "Number masks", "The selected masks will become independent cores; "
                "any formal exclusions will lose their exclusion effect. Continue?") != QMessageBox.Yes:
            return
        if plan["conflicts"]:
            if QMessageBox.question(page, "Rebind", f"{len(plan['conflicts'])} conflicting number(s) will be rebound; "
                                    "the cores pushed off keep their outlines. Continue?") != QMessageBox.Yes:
                return
        if (page.holder is not h or h.read_only or h.revision != revision or page.ctx != context
                or not self.numbering_allowed() or any(not self.in_scope(p["object"]) for p in plan["pairs"])
                or any(c["kind"] == "record_held" and not self.in_scope(c["core"]) for c in plan["conflicts"])):
            self.say("The workspace or draft changed; number the cores again.")
            return
        extra = {}
        if page.ctl.line is not None:
            extra = {"line": [list(page.ctl.line[0]), list(page.ctl.line[1])], "band": page.ctl.band}
        method = "line" if page.ctl.tool == "line" else "select"
        if page.edit(N.apply_binding, plan, method, rebind=bool(plan["conflicts"]), extra=extra) is not None:
            self.reversed = False
            page.select(None)                     # the confirmed selection is no longer a preview
            page.ctl.cancel()
            self.say(f"Numbered {len(plan['pairs'])} core(s).")

    def _missing_targets(self, plan):
        if not self.page.cores_editable() and any(
                self.page.holder.d["positions"].get(p["record"]["position_key"], {}).get("observed") == "missing"
                for p in plan["pairs"]):
            self.say("This position is confirmed missing; edit the number within this workspace.")
            return True
        return False

    def _record_from_text(self, text):
        t = (text or "").strip().lower()
        if not t:
            return None
        recs = [r for r in self.records() if r["occupied"]]
        hit = [r for r in recs if t.split()[0] == r["label"].lower()]
        if not hit:
            hit = [r for r in recs if t in (r["donor"].lower(), r["sample"].lower())]
        return hit[0] if len(hit) == 1 else None

    def _selected_object(self):
        h, pid = self.page.holder, self.page.selected
        if h is None or pid is None:
            return None
        if pid in h.d["exclusions"]:
            return pid if self.in_scope(pid) else None
        p = h.d["pieces"].get(pid)
        if p is None or p["dropped"]:
            return None
        obj = p["owner"] or pid
        return obj if self.in_scope(obj) else None

    def edit_cell(self, kind, ident, column, text):
        page = self.page
        h = page.holder
        try:
            if h is None or not self.numbering_allowed():
                return
            if column in (2, 3):
                self.edit_sample(kind, ident, column, text)
                return
            if column != 1:
                return
            text = text.strip()
            current = next((r for r in self.table._rows if r["kind"] == kind and r["id"] == ident), None)
            if not text or (current and text == current["position"]):
                return
            d = h.d
            obj = D.holder_of(d, ident) if kind == "position" else ident
            recs = self.records()
            t = text.casefold()
            hits = [r for r in recs if r["label"].casefold() == t]
            if not hits:
                hits = [r for r in recs if t in (r["donor"].strip().casefold(), r["sample"].strip().casefold()) and t]
                original_ids = {p['position_id'] for p in self.study['map_sheet']['positions']
                                if t in (str(p.get('donor_block_id') or '').strip().casefold(),
                                         str(p.get('sample_id') or '').strip().casefold())}
                if original_ids - {r['position_id'] for r in hits}:
                    self.say("This original sample information has changed; use an explicit position number.")
                    return
            if (len(hits) == 1 and hits[0]["occupied"]
                    and d["cores"].get(obj, {}).get("position_key") == hits[0]["position_key"]):
                return
            page.commit_transform()
            d = h.d
            obj = D.holder_of(d, ident) if kind == "position" else ident
            if obj is None or not self.in_scope(obj):
                self.say("The object is no longer in this workspace.")
                return
            if len(hits) > 1:
                self.say("Several records match; use an explicit position number.")
            elif hits and not hits[0]["occupied"]:
                self.say("This position is empty and cannot be numbered.")
            elif hits:
                if d['cores'].get(obj, {}).get('position_key') == hits[0]['position_key']:
                    return
                self.bind_single(hits[0]["label"], obj=obj)
            else:
                originals = self.study["map_sheet"]["positions"]
                if any(t in (str(p.get("donor_block_id") or "").strip().casefold(),
                             str(p.get("sample_id") or "").strip().casefold()) for p in originals):
                    self.say("This original sample information has changed; use an explicit position number.")
                    return
                revision, context = h.revision, dict(page.ctx)
                core = d["cores"].get(obj, {})
                warning = (" The existing number will be released and this core will leave formal TMA analysis."
                           if core.get("position_key") else "")
                if obj in d["exclusions"]:
                    warning += " This mask will become an independent core."
                if QMessageBox.question(page, "Custom", f"Use '{text}' as a custom number?{warning}") != QMessageBox.Yes:
                    return
                if page.holder is not h or h.read_only or h.revision != revision or page.ctx != context or not self.numbering_allowed() or not self.in_scope(obj):
                    self.say("The workspace or draft changed; edit the row again.")
                    return
                if page.edit(N.set_custom, obj, text) is not None:
                    page.ctl.cancel()
        finally:
            page.refresh()
            if page.selected is not None and page.holder is not None:
                pid = page.selected
                core = page.selected_core()
                key = (page.holder.d['cores'][core]['position_key'] or core) if core else pid
                self.table.select_ident(key)

    def edit_sample(self, kind, key, column, value):
        page, h = self.page, self.page.holder
        if kind != "position" or h is None or not self.numbering_allowed():
            return
        uid = D.holder_of(h.d, key)
        rec = next((r for r in self.records() if r["position_key"] == key), None)
        if (uid is None or rec is None or not rec["occupied"] or not self.in_scope(uid)
                or h.d["positions"][key].get("observed") == "missing"):
            return
        field = "donor" if column == 2 else "sample"
        orig = next(p for p in self.study["map_sheet"]["positions"] if p["position_id"] == rec["position_id"])
        original = orig["donor_block_id" if field == "donor" else "sample_id"]
        value = value.strip()
        if value == rec[field]:
            return
        if not value and (field == "donor" or original):
            self.say("This field cannot be cleared.")
            return
        others = [r["label"] for r in self.records() if r["position_key"] != key and value
                  and r[field].strip().casefold() == value.casefold()]
        message = (f"Position: {rec['label']}\nField: {field.title()}\nMap sheet: {original}\n"
                   f"Current: {rec[field]}\nNew value: {value}\n")
        if value != original:
            message += "\nThe new value differs from the original map sheet.\n"
        if others:
            message += f"\nAlso used at: {', '.join(others)}. " + (
                "This may make the sample ID ambiguous.\n" if field == "sample" else "This may indicate shared tissue.\n")
        original_field = "donor_block_id" if field == "donor" else "sample_id"
        original_matches = [f"X{p['x']}-Y{int(p['y']):02d}" for p in self.study["map_sheet"]["positions"]
                            if p["position_id"] != rec["position_id"] and value
                            and str(p.get(original_field) or "").strip().casefold() == value.casefold()]
        if set(original_matches) != set(others):
            message += f"\nOriginal map matches: {', '.join(original_matches) or 'none'}.\n"
        if value == original:
            message += "\nThe override will be removed.\n"
        if field == "donor" and original and original in orig.get("spot_slide", ""):
            message += "\nThe original spot annotation still contains the original donor.\n"
        message += ("\nThis change applies to this workspace. The original Excel map sheet remains unchanged. "
                    "Existing analyses and exports will not be updated. Save Regions to use this value in future analyses.")
        box = QMessageBox(page)
        box.setWindowTitle("Edit sample information")
        box.setText(message)
        box.setStandardButtons(QMessageBox.Apply | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        revision, context = h.revision, dict(page.ctx)
        if box.exec() != QMessageBox.Apply:
            return
        if (page.holder is not h or h.read_only or h.revision != revision or page.ctx != context
                or not self.numbering_allowed() or D.holder_of(h.d, key) != uid or not self.in_scope(uid)):
            self.say("The workspace or draft changed; edit the row again.")
            return
        page.commit_transform()
        if (page.holder is not h or h.read_only or page.ctx != context or not self.numbering_allowed()
                or D.holder_of(h.d, key) != uid or not self.in_scope(uid)):
            self.say("The workspace or draft changed; edit the row again.")
            return
        page.edit(D.set_sample_field, key, field, value, original)

    def bind_single(self, text, obj=None):
        page = self.page
        if not self.numbering_allowed():
            self.say(self.map_blocker() or "Numbering is not possible here.")
            return
        page.commit_transform()
        obj = self._selected_object() if obj is None else obj
        if obj is None:
            self.say("Select a core on the viewer first.")
            return
        rec = self._record_from_text(text)
        if rec is None:
            self.say(f"'{text}' is not one record of the map sheet (use Custom for a number not on it).")
            return
        N.records_by_ids(self.study, [rec["position_id"]])
        plan = N.plan_binding(page.holder.d, [obj], [rec])
        if not plan["ok"]:
            self.say("; ".join(plan["problems"]))
            return
        if self._missing_targets(plan):
            return
        held = [c for c in plan["conflicts"] if c["kind"] == "record_held"]
        if any(not self.in_scope(c["core"]) for c in held):
            self.say("This number is held outside this ROI; edit the number within this workspace.")
            return
        own = page.holder.d["cores"].get(plan["pairs"][0]["core"] or "", {}).get("position_key")
        exclusion = page.holder.d["exclusions"].get(obj)
        conversion = ("\nThis mask will become an independent core" +
                      (" and cease to be an exclusion." if exclusion["reasons"] else ".")) if exclusion else ""
        preview = f"Selected core → {rec['label']}  {rec['donor']}" + conversion
        self.numbering.show_plan(plan, active=False)
        h, revision, context = page.holder, page.holder.revision, dict(page.ctx)
        swap_requested = False
        if not plan["conflicts"]:
            if QMessageBox.question(page, "Number", preview + "\n\nConfirm?") != QMessageBox.Yes:
                return
        else:
            box = QMessageBox(page)
            box.setWindowTitle("Number taken")
            box.setText(f"{preview}\n\nThis conflicts with another core's number. Rebind it (the other core "
                        "becomes not numbered, its outline kept) or exchange the two numbers?")
            rebind = box.addButton("Rebind", QMessageBox.AcceptRole)
            swap = box.addButton("Exchange", QMessageBox.ActionRole) if (held and own) else None
            box.addButton(QMessageBox.Cancel)
            box.exec()
            if swap is not None and box.clickedButton() is swap:
                swap_requested = True
            elif box.clickedButton() is not rebind:
                return
        if (page.holder is not h or h.read_only or h.revision != revision or page.ctx != context
                or not self.numbering_allowed() or not self.in_scope(obj)
                or any(not self.in_scope(c["core"]) for c in held)):
            self.say("The workspace or draft changed; edit the row again.")
            return
        if swap_requested:
            page.edit(N.swap, plan["pairs"][0]["core"], held[0]["core"])
            return
        page.ctl.cancel()
        page.edit(N.apply_binding, plan, "single", rebind=bool(plan["conflicts"]))

    # ── table ──
    def row_clicked(self, kind, ident, ctrl, jump=True):
        page = self.page
        h = page.holder
        if h is None:
            return
        d = h.d
        uid = None
        if kind == "position":
            uid = next((u for u, c in d["cores"].items() if c["position_key"] == ident), None)
        elif kind == "core":
            uid = ident
        if uid is not None:
            if not self.in_scope(uid):
                return
            pieces = d["cores"][uid]["pieces"]
            sid = next((p for p in pieces if self.in_scope(p)), pieces[0])
            polys = [d["pieces"][p]["polygon"] for p in pieces]
        elif kind == "piece":
            sid = ident
            polys = [d["pieces"][ident]["polygon"]]
        elif kind == "mask" and ident in d["exclusions"]:
            sid = ident
            polys = [d["exclusions"][ident]["polygon"]]
        else:
            return
        if jump:
            self._jump_to(polys)
        page.select(sid)

    def _jump_to(self, polys):
        self.page.jump_to_shapes(polys)

    def run_toggled(self, key, on):
        h = self.page.holder
        if h is None or h.read_only:
            return
        uid = key if key in h.d["cores"] else D.holder_of(h.d, key)
        if not self.page.cores_editable() and (uid is None or not self.in_scope(uid)):
            return
        if h is not None and key in h.d["cores"] and not h.d.get("map_sha256"):
            self.page.edit(D.set_core_run, key, on)        # a map-less core's own tick (backlog 11 §3.2)
        else:
            self.page.edit(D.set_run, key, on)

    def runs_set(self, keys, on):
        h = self.page.holder
        keys = list(keys)
        if h is None or h.read_only:
            return
        if not self.page.cores_editable():
            probe = self._scope_probe()
            keys = [k for k in keys if (k if k in h.d["cores"] else D.holder_of(h.d, k)) is not None
                    and self.in_scope(k if k in h.d["cores"] else D.holder_of(h.d, k), probe)]
        if not keys:
            return
        if h is not None and not h.d.get("map_sha256") and keys and all(k in h.d["cores"] for k in keys):
            self.page.edit(D.set_core_runs, keys, on)
        else:
            self.page.edit(D.set_runs, keys, on)

    def row_menu(self, kind, ident, pos):
        page = self.page
        h = page.holder
        if h is None or h.read_only or kind != "position" or not page.cores_editable():
            return
        d = h.d
        rec = self.labels_by_key().get(ident, {})
        if not rec.get("occupied") or ident not in d["positions"]:
            return
        st = d["positions"][ident]
        m = QMenu(page)
        bound = any(c["position_key"] == ident for c in d["cores"].values())
        if not bound:
            if st["observed"] == "missing":
                m.addAction("Clear 'missing'", lambda: page.edit(D.set_missing, ident, False))
            else:
                m.addAction("Confirm missing…", lambda: self._ask_missing(ident))
        if st["qc"] == "excluded":
            m.addAction("Include again", lambda: page.edit(D.set_qc, ident, "unreviewed"))
        else:
            m.addAction("Exclude…", lambda: self._ask_exclude(ident))
            m.addAction("Accept", lambda: page.edit(D.set_qc, ident, "accepted"))
        m.exec(pos)

    def _ask_missing(self, key):
        reason, ok = QInputDialog.getText(self.page, "Confirm missing", "Reason (optional):")
        if ok:
            self.page.edit(D.set_missing, key, True, reason)

    def _ask_exclude(self, key):
        reason, ok = QInputDialog.getText(self.page, "Exclude", "Reason(s), comma-separated:")
        if ok and reason.strip():
            self.page.edit(D.set_qc, key, "excluded", [r.strip() for r in reason.split(",") if r.strip()])

    def piece_menu(self, pid):
        page = self.page
        h = page.holder
        if h is None or h.read_only:
            return
        d = h.d
        p = d["pieces"][pid]
        m = QMenu(page)
        if not page.cores_editable():
            if not p["dropped"] and p["owner"] and self.in_scope(p["owner"]) and self.numbering_allowed():
                c = d["cores"][p["owner"]]
                if c["mapping"] == "review":
                    m.addAction("Confirm number", lambda: page.edit(N.confirm_number, p["owner"]))
                if c["position_key"]:
                    m.addAction("Remove number", lambda: page.edit(D.unbind, p["owner"]))
                if m.actions():
                    m.exec(QCursor.pos())
            return
        ids = page.selected_pieces() if pid in page.selection else [pid]
        if p["dropped"]:
            m.addAction("Restore", lambda: page.edit(D.restore_piece, pid))   # an old "left out" piece
        else:
            if p["owner"] is not None:
                c = d["cores"][p["owner"]]
                if len(c["pieces"]) > 1:
                    m.addAction("Remove from core", lambda: page.edit(D.unmerge, pid))
                if self.numbering_allowed() and c["mapping"] == "review":
                    m.addAction("Confirm number", lambda: page.edit(N.confirm_number, p["owner"]))
                if self.numbering_allowed() and c["position_key"]:
                    m.addAction("Remove number", lambda: page.edit(D.unbind, p["owner"]))
        if all(page.ctl.editable_shape(s) for s in ids):
            m.addAction("Delete" if len(ids) == 1 else f"Delete {len(ids)} pieces",
                        lambda: page.edit(D.delete_pieces, ids))
        if not p["dropped"]:
            sub = m.addMenu("Make exclusion" if len(ids) == 1 else f"Make {len(ids)} exclusions")
            for reason, text in (("blur", "Blur"), ("fold", "Fold"), ("other", "Other")):
                sub.addAction(text, lambda r=reason: page.pieces_to_exclusions(ids, r))
        m.exec(QCursor.pos())

    # ── study, cores ──
    def choose_map(self):
        """`Choose map sheet…` (no study yet), or `Attach map sheet` (the
        study exists, the open draft's cores have none: after an Undo or a
        Revert). Cores already found keep their outlines and get the
        positions (docs/v17_find_cores_without_map_plan.md §3.2.3-4)."""
        from ...core.tma.map_sheet import MapSheetError
        from ...core.tma.study import StudyError, create_study
        page = self.page
        if self.study is None:
            path, _ = QFileDialog.getOpenFileName(page, "Choose the TMA map sheet", "", "Excel (*.xlsx)")
            if not path:
                return
            try:
                create_study(page.ctx["workspace_dir"], page.ctx["slide_path"], path)
            except (MapSheetError, StudyError, ValueError) as exc:
                QMessageBox.warning(page, "Map sheet", str(exc))
                return
            self.load_study()
        if self.study is not None and self.can_attach_map():
            revision = page.holder.revision
            page.edit(D.attach_map, self.study)
            if page.holder.revision != revision:
                message = f"Map sheet attached to the {len(page.holder.d['cores'])} core(s) found: number them."
                if not page.cores_editable():
                    message += " Existing cores in this workspace now use position Run settings, initially off."
                self.say(message)
        page.refresh()

    def find_cores(self):
        from ..tma import workers
        page = self.page
        h = page.holder
        if h is None or h.read_only or not self.valid_parent():
            return
        nuc = self.nucleus_channel()
        if nuc is None:
            self.say("Finding cores needs a channel named DAPI.")
            return
        if not page.cores_editable() and h.d.get("candidates_version") is not None:
            from ...core.tma import dearray
            try:
                version = int(h.d["candidates_version"])
                rec = dearray.load_candidates(page.ctx["workspace_dir"], version)
                if int(rec["version"]) != version or rec.get("slide_id") != page.ctx["slide_id"]:
                    raise ValueError("candidate version or slide does not match")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.say(f"Cannot load the document's candidates: {exc}")
                return
            self._detect_done(self._gen, rec)
            return
        # no diameter: the core size is estimated from the slide (plan §3.1),
        # with or without a map sheet
        kw = {"channel": nuc}
        self._detecting = True
        self.say("Finding cores…")
        page.refresh()
        w = workers.keep(workers.DetectWorker(self._gen, page.ctx["workspace_dir"], page.ctx["slide_path"],
                                              page.ctx["slide_id"], kw))
        w.done.connect(self._detect_done)
        w.failed.connect(self._detect_failed)
        w.start()

    def _detect_done(self, gen, rec):
        if gen != self._gen:
            return
        page = self.page
        self._detecting = False
        self.candidates = rec
        if not page.cores_editable():
            import copy
            import os
            from ...core.tma.study import study_path
            h = page.holder
            if h is None or h.read_only or not page.ctx.get("parent"):
                page.refresh()
                return
            if self.study is None and os.path.isfile(study_path(page.ctx["workspace_dir"])):
                self.say("The TMA study could not be loaded for this slide.")
                page.refresh()
                return
            try:
                result = D.append_candidates(copy.deepcopy(h.d), rec, page.ctx["parent"], self.study)
            except (D.RegionsError, ValueError, KeyError, TypeError) as exc:
                self.say(f"Cannot append candidates: {exc}")
                page.refresh()
                return
            summary = (f"Add {result['cores']} core(s) and {result['pieces']} unassigned piece(s); "
                       f"skip {result['duplicates']} duplicate(s) and {result['conflicts']} conflict(s).")
            if not result["cores"] and not result["pieces"]:
                self.say(summary)
                page.refresh()
                return
            if self.study is not None and not h.d.get("map_sha256"):
                summary += "\nAttach the map in this workspace: existing cores will use position Run settings."
            revision = h.revision
            if QMessageBox.question(page, "Append candidates", summary + "\n\nContinue?") != QMessageBox.Yes:
                page.refresh()
                return
            if gen != self._gen or page.holder is not h or h.read_only or h.revision != revision:
                self.say("The workspace or draft changed; find cores again.")
                page.refresh()
                return
            result = page.edit(D.append_candidates, rec, page.ctx["parent"], self.study)
            if result is not None:
                self.say(summary)
            page.refresh()
            return
        n = len(rec["candidates"])
        size = self.size_text(rec)
        h = page.holder
        has_cores = h is not None and not h.read_only and (bool(h.d["pieces"]) or bool(h.d.get("map_sha256")))
        # replaces the draft's cores: the red choice, never the default
        # (button restyle plan §3); the words stay Yes / No
        if has_cores and not theme_dialogs.confirm_danger(
                page, "New candidates", f"Found {n} candidates (v{rec['version']}). Replace the cores of the draft "
                "with them? All numbering, sample overrides and position marks (missing, QC, Run) are cleared; the exclusions are "
                "kept.", action="Yes", cancel="No"):
            page.refresh()
            return
        if h is None or h.read_only:
            page._open_draft(D.new_document(page.ctx["slide_id"], page.shape()))
        page.selected = None
        page.ctl.cancel()
        if self.study is not None:
            page.edit(D.attach_tma, self.study, rec)
            self.say(f"Candidates v{rec['version']}: {n} found ({size})")
        else:
            page.edit(D.attach_candidates, rec)
            self.say(f"Candidates v{rec['version']}: {n} found ({size}). Choose the map sheet to number them.")
        page.refresh()

    def size_text(self, rec):
        """How big the cores were taken to be, with the map sheet's
        diameter beside it when there is one."""
        px = float(rec.get("core_diameter_px") or 0)
        um = rec.get("pixel_um")
        what = "estimated" if rec.get("core_diameter_source", "given") == "estimated" else "given"
        text = (f"core size {what} {px * (float(um[0]) + float(um[1])) / 2 / 1000:.2f} mm" if um
                else f"core size {what} {px:.0f} px")
        mm = ((self.study or {}).get("map_sheet") or {}).get("diameter_mm")
        return text + (f"; map sheet: {float(mm):g} mm" if mm else "")

    def _detect_failed(self, gen, msg):
        if gen != self._gen:
            return
        self._detecting = False
        self.say(f"Finding cores failed: {msg}")
        self.page.refresh()
