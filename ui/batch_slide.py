"""One slide of a batch run (v17M), in its own process (`batch.py` starts it).

The app's own window, never shown, is taken through its own steps: Load,
Apply settings, Save, Generate, Step2's Run, Step4's Extract. Nothing is
computed here. What a step already made for the same settings is used again:
Step0 and Step1 decide that themselves; for a segmentation and an extraction
the published runs' own records are compared (`_same_segmentation`,
`_same_extraction`).

No question can wait for a click: every message box and dialog of the window
is answered here (`Boxes`). Three questions get a Yes -- go on without the
ROIs whose cores cannot run, run every eligible core when none is ticked, and
a smaller StarDist tile grid; every other question, warning or error ends the slide with its text.

The parent sends the job as one JSON line on stdin, then "stop" (or the end
of the input) to end it. Answers go to the parent as JSON lines; everything
the app prints goes to the slide's log.
"""

import gc
import json
import os
import re
import sys
import threading
import time

#: A step that neither runs a worker nor gives its result for so long has
#: ended without one.
NOTHING_RUNS_S = 120
STOP_WAIT_S = 50                        # a stopped job may finish its tile
COLLECT_S = 5.0                         # Python's garbage: this often, see `run`


class SlideFailed(Exception):
    """The slide ends here; the text is the reason in the report."""


class Boxes:
    """Answers the window's message boxes and dialogs. `problem` is the first
    that nobody may answer but the user."""

    def __init__(self):
        self.problem, self.info, self.notes = "", "", []

    def install(self):
        from ..qt import QtWidgets as W
        box = W.QMessageBox
        for kind in ("information", "warning", "critical", "question"):
            def static(_parent=None, title="", text="", *_a, _kind=kind, **_k):
                return self.answer(_kind, title, text)
            setattr(box, kind, staticmethod(static))

        def shown(this, *_a):
            kind = {box.Warning: "warning", box.Critical: "critical",
                    box.Question: "question"}.get(this.icon(), "information")
            return self.answer(kind, this.windowTitle(), this.text())
        box.exec = box.open = box.show = shown

        def dialog(this, *_a):
            self.stop_at(f"a window asked for an answer: {this.windowTitle() or type(this).__name__}")
            return W.QDialog.Rejected
        W.QDialog.exec = W.QDialog.open = dialog
        for cls, names, nothing in (
                (W.QFileDialog, ("getOpenFileName", "getOpenFileNames", "getSaveFileName"), ("", "")),
                (W.QFileDialog, ("getExistingDirectory",), ""),
                (W.QInputDialog, ("getText", "getItem", "getMultiLineText"), ("", False)),
                (W.QInputDialog, ("getInt", "getDouble"), (0, False))):
            for name in names:
                def ask(_parent=None, title="", *_a, _nothing=nothing, **_k):
                    self.stop_at(f"a window asked for an answer: {title}")
                    return _nothing
                setattr(cls, name, staticmethod(ask))

    def stop_at(self, text):
        self.problem = self.problem or " ".join(str(text).split())

    def answer(self, kind, title, text):
        from ..qt import QtWidgets
        box = QtWidgets.QMessageBox
        print(f"[Batch] {kind}: {title}: {text}", flush=True)
        if kind == "information":
            self.info = " ".join(str(text).split())
            return box.Ok
        if kind == "question":
            if title == "Tile grid" and "StarDist" in text:
                return box.Yes
            if title == "TMA cores" and self.cores_yes(text):
                return box.Yes
        self.stop_at(text)
        return box.No if kind == "question" else box.Ok

    def cores_yes(self, text):
        """Step2's questions about the saved cores that get a Yes, noted for
        the report: "Continue with the other ROIs?", and whether every
        eligible core runs when none is ticked (one ROI; several ROIs)."""
        first, _, rest = text.partition("\n")
        lines, notes = rest.split("\n"), []
        one = re.fullmatch(r"No (?:TMA )?core is selected \(no Run tick in Regions\)\.\n\n"
                           r"All (\d+) eligible cores will be run by default\. [^\n]+\n\nContinue\?", text)
        ran = [re.fullmatch(r".+ — (?:(\d+) cores|grid|no core is eligible \([^)]*\))", t) for t in lines]
        if first == "These ROIs cannot run:" and lines[-1] == "Continue with the other ROIs?":
            notes.append("not run: " + "; ".join(lines[:-1]))
        elif one or (all(ran) and first == "No core is selected in Regions. "
                     "Run all eligible cores for this run only?"):
            n = int(one[1]) if one else sum(int(m[1] or 0) for m in ran)
            notes.append(f"no core was ticked: all {n} eligible cores chosen")
            left_out = [t for t in lines if not one and " — no core is eligible" in t]
            if left_out:
                notes.append("not run: " + "; ".join(left_out))
        self.notes += [t for t in notes if t not in self.notes]
        return bool(notes)


class Slide:
    def __init__(self, job, tell, stop):
        self.job, self.tell, self.stop = job, tell, stop
        self.boxes, self.result = Boxes(), {"notes": "", "region": "", "workspace": ""}
        self.reused, self._collected = [], 0.0

    # ── waiting ─────────────────────────────────────────────────────────

    def check(self):
        if self.boxes.problem:
            raise SlideFailed(self.boxes.problem)
        if self.stop.is_set():
            raise SlideFailed("stopped by Ctrl+C")

    def wait(self, what, done, busy=lambda: False, percent=None, cancel=None):
        """Let the window work until `done`. There is no limit while a worker
        runs (`busy`); `cancel` ends it when the slide has to end."""
        idle, last, shown = 0.0, time.monotonic(), None
        while True:
            self.app.processEvents()
            if time.monotonic() - self._collected > COLLECT_S:
                gc.collect()
                self._collected = time.monotonic()
            if self.boxes.problem or self.stop.is_set():
                if cancel is not None and busy():
                    cancel()
                    end = time.monotonic() + STOP_WAIT_S
                    while busy() and time.monotonic() < end:
                        self.app.processEvents()
                        time.sleep(0.01)
                self.check()
            if done():
                return
            now = time.monotonic()
            # (a long step of the window itself is not idling)
            idle = 0.0 if busy() else idle + min(now - last, 1.0)
            last = now
            if idle > NOTHING_RUNS_S:
                raise SlideFailed(f"the {what} ended without a result"
                                  + (f" ({self.boxes.info})" if self.boxes.info else ""))
            if percent is not None and percent() != shown:
                shown = percent()
                self.tell({"name": what, "percent": shown})
            time.sleep(0.01)

    def finished(self, what, reused=False):
        self.check()
        if reused:
            self.reused.append(what)
        self.tell({"name": what, "state": "already done" if reused else "ok"})

    # ── the steps ───────────────────────────────────────────────────────

    def run(self):
        from ..qt import QtWidgets
        from ..main import use_decimal_point_numbers
        from ..core import mps_kernels, provenance
        from ..utils import error_hook
        # A window object that Python's collector frees in a worker's thread
        # crashes or blocks the process (seen in the first trials: here a step
        # follows the other without the pauses in which the app collects). So
        # only `wait` collects, in this thread; a worker's own call does nothing.
        gc.disable()
        collect, here = gc.collect, threading.get_ident()
        gc.collect = lambda *a: collect(*a) if threading.get_ident() == here else 0
        provenance.git_commit()
        # A Mac's GPU, before Save asks how the correction is computed here
        # (the app gets it ready in the background while the user works).
        mps_kernels.ensure_ready()
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        use_decimal_point_numbers()
        self.app.setStyle("Fusion")
        self.boxes.install()
        error_hook.install(self.app)            # (its notice is a box: the slide ends)
        from .main_window import MainWindow
        self.window = MainWindow()
        try:
            self.load()
            self.save()
            self.generate()
            run_dir = self.segment()
            if "step4" in self.job["data"]["parts"]:
                self.extract(run_dir)
            self.result["status"] = "ok"
        except SlideFailed as exc:
            self.result.update(status="failed", notes=str(exc))
        except Exception as exc:                            # noqa: BLE001 -- the slide's end, said
            import traceback
            traceback.print_exc()
            self.result.update(status="failed",
                               notes=self.boxes.problem or f"{type(exc).__name__}: {exc}")
        notes = [self.result["notes"], *self.boxes.notes]
        if self.reused and self.result["status"] == "ok":
            notes.append("already done: " + ", ".join(self.reused))
        self.result["notes"] = "; ".join(t for t in notes if t)
        return self.result

    def close(self):
        """Close the window as the app does: it saves its view and waits for
        its readers. Bounded; the process ends in any case."""
        self.window.close()
        end = time.monotonic() + STOP_WAIT_S
        while not self.window._update_close_accepted and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def load(self):
        from ..utils.workspace_session import slide_id_of
        w, page, job = self.window, self.window._step0, self.job
        page._auto_open_tissue_navigator = lambda: None
        wanted = job["workspace"] if job["mode"] == "in_place" else ""
        # The chooser's answer: the workspace the check named, or none. (For
        # "save_as" none is opened, so nothing at all is written into it.)
        page._choose_workspace = lambda rows: next(
            (row for row in rows if row[0].workspace_id == wanted), None)
        page._ome_path_edit.setText(job["slide"])
        page._out_path_edit.setText(job["results"])
        page._reload_from_paths()
        self.check()
        if page.loader is None or page.ome_path != job["slide"]:
            raise SlideFailed("the slide could not be loaded")
        if slide_id_of(job["slide"]) != job["slide_id"]:
            raise SlideFailed("the slide file changed after the check")
        if (page._roi_context or {}).get("roi_id", "") != wanted:
            raise SlideFailed("its saved workspace could not be opened")
        if wanted:
            self.wait("load", lambda: w.step0_done)
        if job["mode"] == "save_as":
            self.take_rois()
        n = page._roi_count()
        self.result["region"] = "full slide" if not n else f"{n} ROI{'s' if n > 1 else ''}"
        if not w._apply_settings(job["data"], list(job["data"]["parts"]), job["answers"],
                                 job["settings"]):
            self.check()
            raise SlideFailed("the settings could not be applied")

    def take_rois(self):
        """The ROIs and patches of the workspace the check named, put on the
        page as Step0's own opening of a workspace does; the Save then makes
        the new workspace."""
        from ..core import step0_handoff
        from ..utils import roi_project, workspace_session
        from .step0.roi_context_model import patch_from_record
        page = self.window._step0
        folder = roi_project.step_dirs(
            roi_project.roi_dir(self.job["results"], self.job["workspace"]))["step0"]
        published = step0_handoff.published_handoff(folder)
        if published is None:
            raise SlideFailed("its saved workspace could not be read")
        manifest = published[4]
        roi_path, patch_path = step0_handoff.manifest_geometry_paths(manifest, folder)
        full = manifest.get("analysis_region_type") == "full_wsi"
        rois = [] if full else [{k: v for k, v in r.items() if k != "polygon_display"}
                                for r in workspace_session._load(roi_path) or []]
        if not full and not rois:
            raise SlideFailed("the ROIs of its saved workspace could not be read")
        patches = [patch_from_record(p) for p in workspace_session._load(patch_path) or []]
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        for panel in page._registered_roi_overviews():
            panel.set_rois_and_patches(list(page._roi_model.rois), list(page._roi_model.patches), False)
        page._feed_popup_from_model()
        page._on_patches_changed(list(page._roi_model.patches))

    def save(self):
        w, page = self.window, self.window._step0
        rewritten = []
        prepare = page._rm_prepare_save

        def start(*args, **kwargs):
            rewritten.append(True)
            if self.job["later"] and self.job["mode"] == "in_place":
                # the check compares what Save compares; should Save see it
                # otherwise, results that exist are not overwritten
                page._rm_discard_pending("not rewritten by a batch run")
                raise SlideFailed("Save would rewrite the background correction existing results "
                                  "were made with")
            return prepare(*args, **kwargs)
        page._rm_prepare_save = start
        w.step0_done = False                    # also "No changes" hands over again
        page._save_as_new_workspace() if self.job["mode"] == "save_as" else page._save_and_continue()

        def percent():
            dialog = getattr(page, "_wsi_dialog", None)
            return dialog._bar.value() if dialog is not None and page._wsi_worker is not None else 0

        def cancel():
            page._wsi_dialog._on_cancel()
        self.wait("correction", lambda: w.step0_done and w._update_busy_reason() is None,
                  lambda: bool(w._busy_reason()), percent, cancel)
        self.workspace = w._rm_roi_dir()
        if not self.workspace:
            raise SlideFailed("Save made no workspace")
        self.result["workspace"] = self.workspace
        self.finished("correction", reused=self.job["mode"] == "in_place" and self.job["later"]
                      and not rewritten)

    def generate(self):
        from ..utils import run_store
        w = self.window
        w._go_to_step1()
        self.wait("opening of Step1", lambda: w._current_step == 1)
        if not w._commit_fusion_settings():
            self.check()
            raise SlideFailed("the fusion settings could not be saved")
        self.check_windows()
        before = run_store.list_runs(self.workspace, "fuse")
        w.step1_done = False
        w._save()

        def running():
            worker = w.__dict__.get("_fusion_worker")
            return worker is not None and worker.isRunning()
        self.wait("fusion", lambda: w.step1_done and not running() and not w._fusion_exit_actions,
                  running, w._fusion_pbar.value, w._on_fusion_cancel_requested)
        self.fuse_run = os.path.dirname(os.path.abspath(w.step1_output["zarr_path"]))
        self.finished("fusion", reused=self.fuse_run in before)

    def check_windows(self):
        """The committed fusion settings hold the file's windows and channels."""
        from ..core import settings_file as sf
        data, answers = self.job["data"], self.job["answers"]
        page = self.window._step0
        mapped = sf.map_to_slide(data, list(data["parts"]), answers,
                                 page.loader.channel_names(), page.nucleus_channel)
        draft = mapped["fusion"]["draft"]
        committed = self.window._committed_fusion_settings()["display_mapping"]
        for ch in [draft["nucleus"]["channel"], *draft["enabled"]]:
            want, got = mapped["intensity"][ch], committed.get(ch) or {}
            if any(abs(float(got.get(k, float("inf"))) - float(want[k])) > 1e-6 for k in ("min", "max", "gamma")):
                raise SlideFailed(f"the Intensity settings of {ch} did not reach Step1")

    def segment(self):
        from ..core import settings_file as sf
        w = self.window
        w._go_to_step2()
        page = w._step2
        self.wait("opening of Step2", lambda: w._current_step == 2)
        if os.path.abspath(page.selected_fuse_run() or ".") != self.fuse_run:
            raise SlideFailed("Step2 does not show the image just made")
        if len(page._rois or []) != max(1, w._step0._roi_count()):
            raise SlideFailed("Step2 does not show all ROIs of the slide")
        page._set_param_source("manual")
        page._rec_box.setChecked(False)
        page._skip_empty_cb.setChecked(False)
        page._auto_tile_strategy.setChecked(True)
        config, wanted = page.get_seg_config(), self.job["data"]["parts"]["segmentation"]["step2"]
        got = sf.segmentation_of(config)
        if got["method"] != wanted["method"] or not all(
                _equal(got["params"].get(k), v) for k, v in wanted["params"].items()):
            raise SlideFailed("the segmentation settings did not reach Step2")
        reused = self._same_segmentation(page, config)
        if reused:
            run_dir = reused
            w._project_state.choose_segmentation_run(run_dir, origin="step2")
        else:
            before, w.step2_done = page._worker, False
            page._run()
            self.check()
            worker = page._worker
            if worker is before:
                raise SlideFailed("Step2 did not start"
                                  + (f" ({self.boxes.info})" if self.boxes.info else ""))
            self.wait("segmentation", lambda: w.step2_done and not worker.isRunning(),
                      worker.isRunning, page._prog_bar.value, page._stop)
            run_dir = os.path.abspath(w.step2_output["output_dir"])
        meta = _read(os.path.join(run_dir, "segmentation_meta.json"))
        self.result["cells"] = int(meta["total_cells"])
        self.finished("segmentation", reused=bool(reused))
        return run_dir

    def _same_segmentation(self, page, config):
        """A published run on this fused image with equal method, parameters,
        ROIs and Regions content (cores, exclusions), or ""."""
        from ..core import preseg_contract
        from ..utils import run_store
        runs = run_store.list_runs(self.workspace, "segment", self.fuse_run)
        if not runs:
            return ""
        request, why = page.manual_regions(config["method"], page._zarr_path, page._rois,
                                           self.boxes.cores_yes)
        if why is None or why:
            return ""                           # (Run says it)
        names = [r.get("name") for r in page._rois or []]
        for run_dir in reversed(runs):
            old = run_store.read_params(run_dir).get("segmentation_config") or {}
            meta = _read(os.path.join(run_dir, "segmentation_meta.json"))
            if (page._same_effective_settings(old, config)
                    and not old.get("skip_tiles") and not old.get(preseg_contract.CONTRACT_KEY)
                    and (not names or sorted(names) == sorted(
                        r.get("roi_name") for r in
                        (meta.get("rois") or []) + (meta.get("skipped_rois") or [])))
                    and _followed_by(meta) == _followed(request)
                    and "total_cells" in meta):
                return run_dir
        return ""

    def extract(self, run_dir):
        w, page = self.window, self.window._step4
        part = self.job["data"]["parts"]["step4"]
        w._go_to_step4(run_dir)
        self.wait("opening of Step4", lambda: w._current_step == 4)
        if page._job is None:
            raise SlideFailed(f"Step4: {page.refusal()}")
        # (an ROI whose cores could not run is not in the segmentation)
        ran = [r.get("roi_name") for r in
               _read(os.path.join(run_dir, "segmentation_meta.json")).get("rois") or []]
        if os.path.abspath(page._job.run_dir) != os.path.abspath(run_dir) or (
                ran and ran != [job.roi_name for job in page._jobs]):
            raise SlideFailed("Step4 does not show all ROIs of this segmentation")
        stats, regions, features, write_csv = page.scope()
        distribution, markers = page.distribution_scope()
        if (set(stats), set(distribution), write_csv) != (
                set(part["statistics"]), set(part["distribution"]), part["csv"]) \
                or len(markers) != len(part["markers"]):
            raise SlideFailed("the Step4 settings did not reach Step4")
        left_out = sorted((set(part.get("regions") or []) - set(regions))
                          | (set(part["features"]) - set(features)))
        if left_out:
            self.boxes.notes.append("not measured, this result has no nuclei: " + ", ".join(left_out))
        reused = self._same_extraction(page, run_dir, dict(
            statistics=stats, regions=regions, features=features, write_csv=write_csv,
            distribution=distribution, markers=markers), part["spatialdata"])
        if reused:
            h5ad, cells = reused
        else:
            if part["spatialdata"] and page._sd_python is None:
                if page._sd_check is None:
                    page._start_sd_check(None)
                self.wait("search for a Python with spatialdata", lambda: page._sd_check is None)
            before = page._worker
            page._run()
            self.check()
            worker = page._worker
            if worker is before:
                raise SlideFailed("Step4 did not start")
            self.wait("export", lambda: not page._running and not worker.isRunning(),
                      worker.isRunning, page._prog_bar.value, worker.stop)
            h5ad, cells = (worker.outputs or {}).get("h5ad") or "", (worker.outputs or {}).get("n_cells")
        if not os.path.isfile(h5ad):
            raise SlideFailed("the export ended without its h5ad file")
        self.result.update(h5ad=os.path.abspath(h5ad), cells=int(cells))
        self.finished("export", reused=bool(reused))

    def _same_extraction(self, page, run_dir, scope, spatialdata):
        """(h5ad, cells) of a published extraction of this segmentation with
        the same scope and channel sources whose files are all there, or None."""
        from ..utils import run_store
        names = [job.roi_name for job in page._jobs]
        # the slide's channels as they are read now: raw, or this very correction
        sources = [[[c.name, c.kind, c.identity or None] for c in job.channels] for job in page._jobs]
        for run in reversed(run_store.list_runs(self.workspace, "quant", run_dir)):
            old = run_store.read_params(run)
            files = {k: os.path.join(run, str(old.get("region_folder")), v)
                     for k, v in (old.get("outputs") or {}).items()}
            if (names != (old.get("roi_names") or [old.get("roi_name")])
                    or not all(_as_set(old.get(k)) == _as_set(v) for k, v in scope.items())
                    or set(files) != {"h5ad"} | ({"csv"} if scope["write_csv"] else set())
                    | ({"spatialdata"} if spatialdata else set())
                    or not all(os.path.exists(f) for f in files.values())):
                continue
            made = _read(os.path.splitext(files["h5ad"])[0] + "_provenance.json")
            read = [[[c.get("name"), c.get("source"), c.get("identity")] for c in one.get("channels") or []]
                    for one in made.get("rois") or [made]]
            if json.loads(json.dumps(sources, default=str)) == read and "n_valid_cells" in made:
                return files["h5ad"], made["n_valid_cells"]
        return None


def _as_set(value):
    return set(value) if isinstance(value, (list, tuple)) else value


def _equal(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(a - b) < 1e-9
    return a == b


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _followed(request):
    """What of Regions a run would follow: a snapshot's identity, or per ROI
    of a joint run (why it is left out, identity); None: nothing."""
    if not request or not request.get("joint"):
        return (request or {}).get("identity")
    return {e["region_id"]: [e.get("skip") or "", None if e.get("skip")
                             else (e.get("request") or {}).get("identity")]
            for e in request["entries"]}


def _followed_by(meta):
    """The same of a finished run, from its own record."""
    followed = meta.get("regions_run") or {}
    if not followed.get("joint"):
        return followed.get("identity")
    out = {r.get("region_id"): ["", None] for r in meta.get("rois") or []}
    out.update({r.get("region_id"): ["", r.get("identity")] for r in followed.get("rois") or []})
    out.update({r.get("region_id"): [r.get("reason"), None] for r in meta.get("skipped_rois") or []})
    return out


def _own_channels():
    """(messages to the parent, input from it): the process's own stdout and
    stdin, taken away from everything the app and its helpers print or read --
    that goes to the log (stderr) and to nothing."""
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    parent = os.fdopen(os.dup(0), "r", encoding="utf-8")
    os.dup2(2, 1)
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    return out, parent


def main():
    os.environ["QT_QPA_PLATFORM"] = "offscreen"             # before Qt is loaded
    out, parent = _own_channels()
    job, stop = json.loads(parent.readline()), threading.Event()

    def tell(message):
        try:
            out.write(json.dumps(message) + "\n")
            out.flush()
        except (OSError, ValueError):           # the parent has gone: stop
            stop.set()

    def listen():
        parent.readline()                       # "stop", or the parent's end
        stop.set()
    threading.Thread(target=listen, daemon=True).start()
    slide = Slide(job, tell, stop)
    tell({"result": slide.run()})
    slide.close()
    sys.stdout.flush()
    sys.stderr.flush()
    # as the threads of a closed window are left to the system in the app
    os._exit(0)
