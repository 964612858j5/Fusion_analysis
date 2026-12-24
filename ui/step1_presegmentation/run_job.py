"""The pre-segmentation run in the background (plan block C, step 3).

No Qt: a plain thread, so it can be driven and tested without a window; the
page turns its callbacks into signals. One run:

  1. publish params.json -- the frozen snapshot the caller built at Run: patch
     boxes, combinations and tasks, the committed fusion snapshot, the source
     (pixel key), the HALO and the analysis region (plan 7.4);
  2. per engine, in a fixed order and one engine process at a time (plan
     7.10.5): build every input that engine's tasks need -- one per (patch,
     input kind), shared by the combinations -- then hand the tasks over;
  3. per settled task: keep what the patch owns (`core.label_ownership`),
     crop it to the patch, publish masks then the record (plan 7.3), report.

Every task gets exactly one record: ok, failed (with the reason), or
cancelled (Stop). Nothing here chooses a result.
"""

import os
import shutil
import threading
import traceback

import numpy as np

from ...core import label_ownership, preseg_input, preseg_run
from ...seg_runner import engines as seg_engines
from ...seg_runner.client import EngineProcess, EngineStartError
from ...utils import error_hook, run_store

ENGINE_ORDER = ("cellpose", "stardist", "hybrid", "mesmer")


def open_loader(spec):
    """A loader of its own for the run's thread: the slide, and the corrected
    channels as the Step0 handoff decided them."""
    from ...core.io_loader import OMETIFFLoader
    loader = OMETIFFLoader(spec["ome_path"], spec.get("name_map") or {},
                           correction_config=spec.get("correction_config"))
    loader.set_corrected_zarr_store(spec.get("corrected_zarr_path"),
                                    spec.get("corrected_decisions") or {})
    loader.set_corrected_roi(spec.get("roi_name"), spec.get("roi_bbox"))
    return loader


class PresegRunJob:
    def __init__(self, runs_root, run, loader_factory, python=None,
                 on_record=None, on_progress=None, on_finished=None, reused=None):
        # Block RM (§4): the folder runs go in (a workspace's runs/).
        self.step1_dir = runs_root
        self.run = run
        self.loader_factory = loader_factory
        self.python = python
        self.on_record = on_record
        self.on_progress = on_progress
        self.on_finished = on_finished
        self.rdir = preseg_run.run_dir(runs_root, run["run_id"])
        self.records = {}
        # Block PA-2: {task_id: an earlier run's record} kept instead of run
        self.reused = dict(reused or {})
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._engine = None
        self._thread = None
        self.error = ""

    # ── control ──────────────────────────────────────────────────────
    def start(self):
        # Block A9 §36: hidden image viewers give their GPU textures back
        # (down to their coarse) before the engine needs the memory
        try:
            from .. import gpu_memory
            gpu_memory.release_hidden("segmentation")
        except Exception:                                    # noqa: BLE001 -- never blocks a run
            pass
        self._thread = threading.Thread(target=self._main, name="preseg-run", daemon=True)
        self._thread.start()

    def stop(self):
        """User Stop: the task in flight and every later one end cancelled."""
        self._stop.set()
        ep = self._engine
        if ep is not None:
            ep.stop()

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def wait(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout)
        return not self.is_running()

    def close(self, timeout=30.0):
        """Stop and make sure no engine process is left (window close)."""
        self.stop()
        if not self.wait(timeout):
            ep = self._engine
            if ep is not None:
                ep.terminate(grace=1.0)
            self.wait(5.0)

    # ── the run ──────────────────────────────────────────────────────
    def _main(self):
        try:
            preseg_run.write_run(self.step1_dir, self.run)
            self._copy_reused()
            # only what was not kept; a kept task already has its record, so
            # no stop or failure below can settle it (one record per task)
            tasks = [t for t in self.run.get("tasks") or [] if t["task_id"] not in self.records]
            by_engine = {}
            for t in tasks:
                by_engine.setdefault(seg_engines.METHOD_ENGINE[t["method"]], []).append(t)
            loader = None
            for engine in ENGINE_ORDER:
                group = by_engine.get(engine) or []
                if not group:
                    continue
                if self._stop.is_set():
                    self._settle_all(group, preseg_run.CANCELLED, "stopped by user")
                    continue
                if loader is None:
                    try:
                        loader = self.loader_factory()
                    except Exception as exc:  # noqa: BLE001 -- every task is told
                        self._settle_all(tasks, preseg_run.FAILED, f"could not open the slide: {exc}")
                        break
                self._run_engine(engine, group, loader)
        except Exception:  # noqa: BLE001 -- the run reports, it does not crash the app
            self.error = traceback.format_exc()[-4000:]
            self._settle_all(self.run.get("tasks") or [], preseg_run.FAILED, self.error)
        finally:
            self._engine = None
            for sub in ("inputs", "raw"):
                shutil.rmtree(os.path.join(self.rdir, sub), ignore_errors=True)
            # Block RM (§16.3-4): the run ends -- finished, stopped or failed
            # -- and its records are complete: .done. It does not say every
            # task succeeded; Use still goes by each record.
            if os.path.isdir(self.rdir):
                try:
                    run_store.publish(self.rdir)
                except OSError as exc:
                    error_hook.report(exc, "pre-segmentation: the run's .done not written")
            if self.on_finished is not None:
                self.on_finished(dict(self.records))

    def _copy_reused(self):
        """Block PA-2: the kept results, copied into this run and published
        before any engine starts. A copy that fails is computed instead.

        The run records the engine its kept results ran on, as it would for
        one it started (Step2's contract checks the two agree, codex PA-2):
        `reusable` already proved that identity is the current one."""
        engines = self.run.setdefault("engines", {})
        devices = self.run.setdefault("devices", {})
        for t in self.run.get("tasks") or []:
            old = self.reused.get(t["task_id"])
            if old is None:
                continue
            try:
                rec = preseg_run.copy_reused(self.rdir, self.run, t, old)
            except OSError as exc:
                print(f"[Preseg] could not keep {t['task_id']} ({exc}); it runs again")
                continue
            engine = preseg_run.ps_engine(t["method"])
            engines.setdefault(engine, rec.get("engine_identity"))
            devices.setdefault(engine, rec.get("device"))
            with self._lock:
                self.records[t["task_id"]] = rec
                done = len(self.records)
            if self.on_record is not None:
                self.on_record(rec)
            if self.on_progress is not None:
                self.on_progress(done, len(self.run.get("tasks") or []))
        if self.reused:
            preseg_run.write_run(self.step1_dir, self.run)      # params.json gains them

    def _run_engine(self, engine, group, loader):
        inputs_dir = os.path.join(self.rdir, "inputs")
        raw_dir = os.path.join(self.rdir, "raw")
        os.makedirs(inputs_dir, exist_ok=True)
        os.makedirs(raw_dir, exist_ok=True)
        halo = int(self.run.get("halo_px") or 0)
        snapshot = self.run["fusion"]
        windows, prepared, runner_tasks = {}, {}, []
        if "rois" in self.run:
            group = [t for rid in self.run["rois"] for t in group if t["region_id"] == rid]
        active = object()
        roi_mask = None
        for t in group:
            if self._stop.is_set():
                break
            key = preseg_run.bbox_key(t["patch_bbox"])
            kind = preseg_input.INPUT_KIND[t["method"]]
            try:
                region = t.get("region_id")
                if region != active:
                    roi_mask = None
                    windows.clear()
                    own = preseg_run.owner(self.run, t)
                    bounds = own["bounds"]
                    roi = own.get("roi") or {}
                    if "rois" in self.run:
                        loader.set_corrected_roi(own["name"], roi["bbox_fullres"])
                    poly = roi.get("polygon_fullres")
                    roi_mask = (preseg_input.RoiMask(poly, roi["bbox_fullres"])
                                if poly is not None and len(poly) >= 3 else None)
                    active = region
                if key not in windows:
                    win = preseg_input.read_window(t["patch_bbox"], halo, bounds)
                    fused = preseg_input.fused_window(loader, win, snapshot, roi_mask)
                    windows[key] = (win, fused)
                win, fused = windows[key]
                path = os.path.join(inputs_dir, f"{key}.{kind}.npy")
                if path not in prepared:
                    np.save(path, preseg_input.model_input(kind, fused))
                    prepared[path] = True
            except Exception as exc:  # noqa: BLE001 -- this patch fails, the rest run
                self._settle(t, preseg_run.FAILED, f"input: {exc}")
                continue
            runner_tasks.append({"task_id": t["task_id"], "input": path, "out_dir": raw_dir,
                                 "params": dict(t["params"], method=t["method"]),
                                 "_task": t, "_window": win})
        roi_mask = None
        windows.clear()
        if self._stop.is_set():
            self._settle_all(group, preseg_run.CANCELLED, "stopped by user")
            return
        if not runner_tasks:
            return

        ep = EngineProcess(engine, python=self.python,
                           log_path=os.path.join(self.rdir, f"engine_{engine}.log"))
        self._engine = ep
        if self._stop.is_set():                          # stopped while inputs were built
            self._engine = None
            self._settle_all(group, preseg_run.CANCELLED, "stopped by user")
            return
        try:
            hello = ep.start()
        except (EngineStartError, OSError) as exc:
            self._engine = None
            self._settle_all(group, preseg_run.FAILED, f"the {engine} engine did not start: {exc}")
            return
        self.run.setdefault("engines", {})[engine] = hello.get("identity")
        self.run.setdefault("devices", {})[engine] = hello.get("device")
        self.run.setdefault("engine_provenance", {})[engine] = hello.get("provenance")
        preseg_run.write_run(self.step1_dir, self.run)          # params.json gains the engine

        by_id = {rt["task_id"]: rt for rt in runner_tasks}

        def settled(tid, state, detail):
            rt = by_id[tid]
            if state == preseg_run.OK:
                self._finish_ok(rt, detail)
            else:
                self._settle(rt["_task"], state, detail)

        try:
            ep.run([{k: v for k, v in rt.items() if not k.startswith("_")} for rt in runner_tasks],
                   on_settle=settled)
        finally:
            if ep.proc is not None and ep.proc.poll() is None:
                ep.close()
            self._engine = None
        # Anything the client never settled (it always does) ends failed.
        self._settle_all(group, preseg_run.FAILED, "the engine gave no answer")

    def _finish_ok(self, rt, runner_record_path):
        import json
        t = rt["_task"]
        try:
            with open(runner_record_path, encoding="utf-8") as f:
                rrec = json.load(f)
            raw = {k: (np.load(rrec[k]["path"]) if (rrec.get(k) or {}).get("status") == "ok" else None)
                   for k in ("cell", "nucleus")}
            combined = None
            if t["method"] in seg_engines.CELL_AND_NUCLEUS_METHODS:
                # plan §13: cells and nuclei made one first, so Regions judges
                # the cells as they will be (nuclei follow their cell)
                combined = combine_window(raw, split=t["params"].get("split_cells_by_nuclei", True))
                raw = {"cell": combined["cells"], "nucleus": combined["nuclei"]}
            raster = self._regions_raster(t["method"], t)
            if raster is not None:                        # F4-2: the Regions rules, before the crop
                raw, dropped = preseg_input.regions_filter(t["method"], raw, rt["_window"], raster)
                print(f"[Preseg] {t['task_id']}: Regions dropped {dropped}")
            own = preseg_input.own_local(t["patch_bbox"], rt["_window"])
            drops = None
            extra = {}
            if combined is not None:
                masks, drops = own_cell_nucleus_masks(raw, combined, own)
                paired = True
                from ...core.nuclei_pairing import PAIRING_RULES
                extra["pairing_rules"] = PAIRING_RULES        # plan §15.5
            else:
                masks, paired = own_masks(t["method"], raw, own)
            for k in ("cell", "nucleus"):
                p = (rrec.get(k) or {}).get("path")
                if p and os.path.exists(p):
                    os.remove(p)
            self._settle(t, preseg_run.OK, "", masks=masks, device=rrec.get("device_used", ""),
                         runtime_s=rrec.get("runtime_s"), paired=paired, drops=drops, **extra)
        except Exception:  # noqa: BLE001
            self._settle(t, preseg_run.FAILED, "result: " + traceback.format_exc()[-2000:])

    def _regions_raster(self, method, task=None):
        """The frozen Regions snapshot of this method's input kind as a
        raster (F4-2), or None for a run without Regions."""
        if "rois" in self.run and self.__dict__.get("_raster_roi") != task["region_id"]:
            self.__dict__.pop("_rasters", None)
            self._raster_roi = task["region_id"]
        entry = (preseg_run.owner(self.run, task).get("regions") or {}).get(preseg_input.INPUT_KIND[method])
        if not entry:
            return None
        cache = self.__dict__.setdefault("_rasters", {})
        if entry["path"] not in cache:
            from ...core.regions import analysis as A
            from ...core.regions.raster import AnalysisRaster
            cache[entry["path"]] = AnalysisRaster(A.load_snapshot(entry["path"]))
        return cache[entry["path"]]

    # ── settling ─────────────────────────────────────────────────────
    def _settle(self, task, status, error, **kw):
        with self._lock:
            if task["task_id"] in self.records:          # one record per task, final
                return
            rec = preseg_run.publish_result(self.rdir, self.run, task, status, error=error, **kw)
            self.records[task["task_id"]] = rec
            done = len(self.records)
        if self.on_record is not None:
            self.on_record(rec)
        if self.on_progress is not None:
            self.on_progress(done, len(self.run.get("tasks") or []))

    def _settle_all(self, tasks, status, error):
        for t in tasks:
            self._settle(t, status, error)


def own_masks(method, raw, own):
    """What the patch owns, cropped to it (plan 7.11.3).

    Expansion: the cells decide and the nuclei (same ids) follow through the
    same LUT. Mesmer nuclear-guided: two independent outputs, each decides
    for itself, `paired` False. One output: it decides alone.
    Returns ({cell, nucleus}, paired or None).
    """
    cell, nuc = raw.get("cell"), raw.get("nucleus")
    out = {"cell": None, "nucleus": None}
    paired = None
    if cell is not None and nuc is not None and method in seg_engines.EXPANSION_METHODS:
        c, n, _ = label_ownership.apply_ownership(cell, own, shared=nuc)
        out["cell"], out["nucleus"] = c, n
        paired = True
    else:
        for k, arr in (("cell", cell), ("nucleus", nuc)):
            if arr is not None:
                out[k], _, _ = label_ownership.apply_ownership(arr, own)
        if cell is not None and nuc is not None:
            paired = False
    return ({k: (None if v is None else label_ownership.crop(v, own)) for k, v in out.items()},
            paired)


def combine_window(raw, split=True):
    """Cellpose whole-cell + nuclei: the window's cells and nuclei made one
    (`core.nuclei_pairing.combine_cells_and_nuclei`, plan §13; `split`: the
    combination's "split cells by nuclei", plan §15)."""
    from ...core import nuclei_pairing
    cell, nuc = raw.get("cell"), raw.get("nucleus")
    if cell is None or nuc is None:
        raise RuntimeError("the engine returned no cell or no nucleus mask")
    return nuclei_pairing.combine_cells_and_nuclei(cell, nuc, split=bool(split))


def own_cell_nucleus_masks(raw, combined, own):
    """What the patch owns of a combined window (plan §13): the cells by
    their centroid, each kept nucleus piece with its PARENT cell (separate
    ids; `nucleus_cell` maps them -- after the Regions filter `raw` may have
    fewer of either). Cropped to the patch afterwards: at the patch edge a
    kept cell may show without its nucleus (visibility, not the rule).
    Returns ({cell, nucleus}, drops): the window's events owned by centroid
    (`combined["objects"]`)."""
    from ...core import nuclei_pairing
    cells = np.asarray(raw["cell"], np.uint32)
    nuc = np.asarray(raw["nucleus"], np.uint32)
    parent_of = np.asarray(combined["nucleus_cell"], np.int64)
    drops = nuclei_pairing.owned_object_counts(combined["objects"], own)
    keep = (label_ownership.kept_labels(cells, own)
            if cells.size and cells.max() > 0 else [])
    if not keep:
        zero = np.zeros(cells.shape, np.uint32)
        out = {"cell": zero, "nucleus": zero.copy()}
    else:
        lut = label_ownership.ownership_lut(cells, keep)
        big = np.zeros(max(lut.size, int(parent_of.max()) + 1), np.uint32)
        big[:lut.size] = lut                      # a parent the filter removed -> 0
        present = np.zeros(parent_of.size, bool)
        present[np.unique(nuc[nuc > 0])] = True
        parent = np.zeros(parent_of.size, np.uint32)
        parent[present] = big[parent_of[present]]
        parent[0] = 0
        nuc_ids = np.nonzero(parent > 0)[0]
        nuc_lut = np.zeros(parent_of.size, np.uint32)
        nuc_lut[nuc_ids] = np.arange(1, nuc_ids.size + 1, dtype=np.uint32)
        out = {"cell": lut[cells], "nucleus": nuc_lut[nuc]}
    return ({k: label_ownership.crop(v, own) for k, v in out.items()},
            {k: int(v) for k, v in drops.items()})


def summary_line(records, total):
    n = {preseg_run.OK: 0, preseg_run.FAILED: 0, preseg_run.CANCELLED: 0}
    for r in records.values():
        n[r["status"]] = n.get(r["status"], 0) + 1
    return (f"{len(records)}/{total} done · {n[preseg_run.OK]} ok · "
            f"{n[preseg_run.FAILED]} failed · {n[preseg_run.CANCELLED]} cancelled")
