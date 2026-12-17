"""The Regions page's Save (plan §3; user 2026-10-18: Save instead of Lock,
one result overwritten each time, never refused for unfinished work): the
title line, the saved / unsaved line, `Revert to saved` and `Save`. A mixin
of `RegionsPage`: one document per slide.
"""

from __future__ import annotations

import itertools
import os
import copy

from ...qt.QtWidgets import QMessageBox

from ...core.regions import document as D
from ...core.regions import lock as K

LIST_MAX = 25
_SERIALS = itertools.count(1)


class VersionsMixin:

    def _refresh_title(self):
        st = self.cores.study
        slide = os.path.basename(self.ctx.get("slide_path") or "")
        name = (st["map_sheet"].get("block_name") or "TMA") if st else "no map sheet"
        title = f"Slide: {slide}   Study: {name}" if slide else "No dataset: Save in Step0 first"
        if self.ctx.get("regions_roi_notice"):
            title += "   " + self.ctx["regions_roi_notice"]
        self.lbl_study.setText(title)
        self._refresh_saved()

    def _saved_mark(self):
        """The open document's state: the holder and its revision (every
        edit a new one, undo / redo the old one back) and the workspaces it
        was edited in (`set_session` is no edit). Anything else than at the
        last Save shows "unsaved changes"."""
        if self.holder is None:
            return None
        import json
        if not hasattr(self.holder, "mark_serial"):        # a number never reused (an id() can be)
            self.holder.mark_serial = next(_SERIALS)
        return self.holder.mark_serial, self.holder.revision, json.dumps(self.holder.d["handoffs"], sort_keys=True)

    def _refresh_saved(self):
        if self.holder is None or not self.ctx.get("project_dir"):
            self.lbl_saved.setText("")
            return
        info = self.__dict__.get("_saved_info")
        if info is None:
            self.lbl_saved.setText("Not saved yet")
            self.lbl_saved.setToolTip("")
            return
        text = f"Saved {info['at'][11:16]}"
        if info["issues"]:
            text += f" · {len(info['issues'])} open"
        if self._saved_mark() != self.__dict__.get("_saved_at_mark"):
            text += " · unsaved changes"
        self.lbl_saved.setText(text)
        more = f"\n… and {len(info['issues']) - LIST_MAX} more" if len(info["issues"]) > LIST_MAX else ""
        self.lbl_saved.setToolTip("Still open:\n" + "\n".join(info["issues"][:LIST_MAX]) + more
                                  if info["issues"] else "Complete")

    def _remember_saved(self, rec, mark=None):
        """`mark`: the saved document's own mark when a working copy that
        may differ from it is open."""
        if rec is not None and not K.table_matches(self.ctx["project_dir"], rec):
            self.say("The last Save was interrupted (its core table does not match): Save again.")
        self._saved_info = None if rec is None else {"at": rec["saved_at"], "issues": list(rec["open_issues"])}
        self._saved_at_mark = mark if mark is not None else self._saved_mark()

    # ── save, revert ──
    def _save(self):
        """Save at any time: the result replaces the last one; what is still
        open is listed, never blocking."""
        if self.holder is None or not self.ctx.get("project_dir"):
            return False
        self.commit_transform()
        try:
            self.flush_draft()
            rec = K.save(self.ctx["project_dir"], self.holder.d, self.cores.study, self.ctx.get("channel_names"))
        except Exception as exc:                            # noqa: BLE001
            QMessageBox.warning(self, "Save", str(exc))
            return False
        self._remember_saved(rec)
        self.saved.emit()                          # the Save's cores are drawn elsewhere too
        n = len(rec["open_issues"])
        self.say("Saved." + (f" Still open: {n} (see the line next to Save)." if n else " Complete."))
        self.refresh()
        return True

    def prepare_for_next_step(self):
        h = self.holder
        if h is None or h.read_only:
            return True
        d = h.d
        workspace = self.ctx.get("workspace_id")
        pending = [u for u, e in d["exclusions"].items() if not e["reasons"] and workspace
                   and e.get("created_in_workspace") == workspace]
        if not pending:
            return True
        if self.cores._detecting:
            self.say("Wait for Find cores to finish before continuing.")
            return False
        if self.ctl.busy() or self.ctl.pressed or self.ctl.transform is not None or \
                self.cores.select_preview_pending() or (self.cores.numbering_allowed() and self.ctl.has_preview()):
            self.say("Finish or cancel the current edit or numbering preview before continuing.")
            return False
        if self.cores_editable() and self.cores.study is not None and not d.get("map_sha256"):
            QMessageBox.information(self, "Regions", "Attach the map sheet before continuing.")
            return False
        if self.cores_editable() and self.cores.study is None:
            from ...core.tma.study import study_path
            if self.ctx.get("project_dir") and os.path.isfile(study_path(self.ctx["project_dir"])):
                QMessageBox.warning(self, "Regions", "The TMA study could not be loaded for this slide.")
                return False
        if self.cores_editable() and (self.cores.study is None) != (not d.get("map_sha256")):
            QMessageBox.warning(self, "Regions", "The attached map sheet cannot be verified.")
            return False
        if self.cores_editable() and self.cores.study is not None and d.get("map_sha256") != self.cores.study["map_sheet"]["sha256"]:
            QMessageBox.warning(self, "Regions", "The attached map sheet does not match the study.")
            return False
        try:
            rec = K.load_saved(self.ctx["project_dir"], d["slide_id"])
            saved = K.draft_from_saved(rec) if rec else D.new_document(d["slide_id"], d["slide_shape"])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Regions", str(exc))
            return False
        current = copy.deepcopy(d)
        for uid in pending:
            if uid not in saved["exclusions"]:
                current["exclusions"].pop(uid, None)
        handoff_key = f"{workspace}|{self.ctx.get('handoff_sha256') or ''}"
        if handoff_key not in saved["handoffs"]:
            current["handoffs"].pop(handoff_key, None)
        groups = {"cores and pieces": ("cores", "pieces"), "positions, Run and QC": ("positions",),
                  "exclusions": ("exclusions",), "map": ("map_sha256", "candidates_version", "core_diameter_px"),
                  "workspaces": ("handoffs",)}
        changed = [name for name, keys in groups.items() if any(current.get(k) != saved.get(k) for k in keys)]
        others = sum(not e["reasons"] and u not in pending for u, e in d["exclusions"].items())
        outcome = ("become Other exclusions" if not self.cores_editable() else
                   "become independent unnumbered cores" if d.get("map_sha256") else
                   "become cores with Run enabled, which may change the analysis range")
        labels = [f"E{i}" for i, uid in enumerate(d["exclusions"], 1) if uid in pending]
        message = f"{len(pending)} unclassified mask(s) in this workspace will {outcome}.\n"
        if others:
            message += f"{others} unclassified mask(s) from other or unknown workspaces will remain unchanged.\n"
        if changed:
            message += "\nOther unsaved changes will also be saved: " + ", ".join(changed) + ".\n"
        if rec is None:
            message += "This is the first formal Regions save.\n"
        message += "Save and continue? Revert to saved will use this result."
        snapshot = copy.deepcopy(d)
        if not self._confirm_forward(message, bool(changed), ", ".join(labels)):
            return False
        if self.cores._detecting or h.d != snapshot:
            self.say("Regions changed while confirming. Review the changes and continue again.")
            return False
        selection = list(self.selection)
        if self.cores_editable():
            result = self.edit(D.exclusions_to_cores, pending, restore_source=False)
        else:
            result = self.edit(D.classify_masks, pending, [], "other")
        if not result:
            return False
        if not self._save():
            h.undo()
            self._apply_session()
            self.selection = selection
            self.refresh()
            try:
                self.flush_draft()
            except Exception as exc:  # noqa: BLE001
                self.say(f"Could not update the draft: {exc}")
            return False
        return True

    def _confirm_forward(self, message, has_other_changes, details):
        box = QMessageBox(self)
        box.setWindowTitle("Save Regions and continue")
        box.setText(message)
        box.setDetailedText(details)
        proceed = box.addButton("Save all and continue" if has_other_changes else "Convert, save and continue",
                                QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return box.clickedButton() is proceed

    def _revert_to_saved(self):
        pd = self.ctx.get("project_dir")
        if not pd or QMessageBox.question(self, "Revert to saved", "Drop every change since the last Save?"
                                          ) != QMessageBox.Yes:
            return
        self.cancel_transform()
        if self.ctl.busy() or self.ctl.pressed:
            self.ctl.abort_gesture()               # nothing half drawn survives into the saved document
        self.ctl.cancel()
        self._save_timer.stop()
        K.discard_draft(pd)
        self.holder = None
        self.selection = []
        self._load()
        self.refresh()

    def _start_document(self):
        """No working copy: the last Save, else the newest version an
        earlier build locked, else a new document."""
        pd, sid = self.ctx["project_dir"], self.ctx["slide_id"]
        try:
            rec = K.load_saved(pd, sid)
        except (D.RegionsError, ValueError, OSError) as exc:
            self.say(f"The saved file cannot be read: {exc}")
            rec = None
        if rec is not None:
            self._remember_saved(None)
            self._open_draft(K.draft_from_saved(rec))         # the open workspace may add its handoff
            same = K.draft_from_saved(rec) == dict(self.holder.d, session=None)
            self._remember_saved(rec, None if same else ("differs",))
            return
        from ...core.regions import migrate as M
        for v in reversed(K.locked_versions(pd)):
            try:
                d = K.draft_from_locked(K.load_locked(pd, v, sid))
            except (D.RegionsError, ValueError, KeyError, OSError):
                continue
            d["based_on"] = None
            self._open_draft(d)
            return
        for v in reversed(M.f3_locked_versions(pd)):          # an F3 layout of an even earlier build
            try:
                d = M.load_f3_locked(pd, v, self.shape(), sid)
            except (D.RegionsError, ValueError, KeyError, OSError):
                continue
            d["based_on"] = None
            self._open_draft(d)
            return
        d = D.new_document(sid, self.shape())
        if self.cores_editable() and self.cores.study is not None and self.cores.candidates is not None:
            D.attach_tma(d, self.cores.study, self.cores.candidates)
        self._open_draft(d)
