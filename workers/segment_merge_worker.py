"""
block01/workers/segment_merge_worker.py — Tile-based segmentation + merge worker.
"""

import os
import gc
import json
import re
import shutil
import traceback
import logging
import threading
import time
import subprocess
import csv
from datetime import datetime
from contextlib import nullcontext

import numpy as np
import tifffile
import zarr

from ..qt.QtCore import QThread, Signal

from ..core import (label_ownership, label_pyramid, nuclei_pairing, preseg_contract,
                    preseg_input, seam_merge)
from ..core.provenance import register_segmentation_run, write_json_atomic
from ..utils import run_store
from ..utils.segmentation_config import (
    CELLPOSE_NUCLEI_DAPI,
    CELLPOSE_NUCLEI_EXPANSION,
    CELLPOSE_WHOLECELL_FUSION,
    MESMER_WHOLE_CELL,
    MESMER_NUCLEI,
    MESMER_NUCLEAR_GUIDED,
    STARDIST_NUCLEI_DAPI,
    STARDIST_NUCLEI_EXPANSION,
    normalize_segmentation_config,
)
from ..utils.segmentation_registry import (
    create_result_dir,
)
from ..utils.roi_project import (
    load_json,
    roi_manifest_path,
)
from ..utils.step2_profiler import Step2Profiler
from ..utils.runtime_resource_monitor import RuntimeResourceMonitor
from ..utils.channel_cache import SharedChannelStore
from ..utils.step2_tile import compute_tile_grid_metrics, crop_valid_region
from ..utils.tile_scheduler import TileScheduler
from ..utils.tile_strategy import suggest_tile_strategy
from ..seg_runner import protocol as runner_protocol
from ..seg_runner.client import EngineProcess, EngineStartError
from ..seg_runner.engines import (CELL_AND_NUCLEUS_METHODS, EXPANSION_METHODS, METHOD_ENGINE,
                                  METHOD_OUTPUTS)
from ..seg_runner import engines as seg_engines
from ..seg_runner import proc as seg_proc
from ..utils.mesmer_utils import mesmer_metadata
from ..utils import segmentation_param_schema as param_schema


def validate_joint_inputs(run, rois):
    """Check a complete published joint input before starting any ROI."""
    from ..core.project_identity import region_id_of_roi

    def fail(roi, missing=False):
        name = roi.get("name") or roi.get("roi_name") or "?"
        reason = "has no complete Step1 input" if missing else "does not match its saved Step1 input"
        raise ValueError(f'ROI “{name}” {reason}. Generate again in Step1. No ROI was started.')

    params = run_store.read_params(run)
    geometry = (params.get("geometry") or {}).get("regions") or []
    products = params.get("regions") or []
    upstream = run_store.upstream_of(run)
    if not run_store.is_done(run) or run_store.kind_of(run) != "fuse":
        fail(rois[0], True)
    if (run_store.kind_of(upstream) != "correct" or not run_store.is_done(upstream)
            or run_store.roi_dir_of(upstream) != run_store.roi_dir_of(run)):
        fail(rois[0])
    try:
        key = lambda roi: region_id_of_roi("geometry", roi)
        wanted, frozen = [key(r) for r in rois], [key(r) for r in geometry]
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        fail(rois[0])
    if len(wanted) != len(frozen) or len(set(wanted)) != len(wanted) or set(wanted) != set(frozen):
        fail(next((r for r, k in zip(rois, wanted) if k not in frozen), rois[0]))
    seen = set()
    for roi, k in zip(rois, wanted):
        record = geometry[frozen.index(k)]
        matches = [r for r in products if r.get("roi_name") == record.get("roi_name")]
        if len(matches) != 1 or not matches[0].get("zarr_name"):
            fail(roi, not matches or not matches[0].get("zarr_name"))
        path = os.path.join(run, matches[0]["zarr_name"])
        real = os.path.realpath(path)
        if real in seen:
            fail(roi)
        seen.add(real)
        try:
            arr = zarr.open(path, mode="r")
            attrs, shape, dtype = dict(arr.attrs), tuple(arr.shape), np.dtype(arr.dtype)
        except Exception:
            fail(roi, True)
        if attrs.get("complete") is not True:
            fail(roi, True)
        bbox = record.get("bbox_fullres") or []
        identity = params.get("identity") or {}
        if (len(bbox) != 4 or shape != (bbox[1]-bbox[0], bbox[3]-bbox[2], 2)
                or dtype != np.dtype("uint16") or attrs.get("roi_name") != record.get("roi_name")
                or attrs.get("bbox_fullres") != bbox
                or any(not identity.get(k) or attrs.get(k) != identity.get(k)
                       for k in ("artifact_kind", "fusion_formula_version", "config_hash"))):
            fail(roi)


OME_TILE = 512


def _ome_tiles(arr, dtype, tile=OME_TILE):
    """`arr` as `tile`x`tile` blocks in row-major order, edge blocks padded
    with zeros -- what tifffile cuts a whole array into. One block in memory
    at a time."""
    h, w = arr.shape
    for y in range(0, h, tile):
        for x in range(0, w, tile):
            part = np.asarray(arr[y:y + tile, x:x + tile])
            block = np.zeros((tile, tile), dtype=dtype)
            block[:part.shape[0], :part.shape[1]] = part
            yield block


def write_tiled_ome_tiff(path, arr, dtype=None):
    """Block PA-4: Step2's OME-TIFF export, one 512x512 tile at a time.

    The same file, byte for byte, as `tif.write(arr.astype(dtype), ...)` with
    the arguments below, without the whole array in memory -- a float32 copy
    of a 1-Gpx mask was 4 GB, the DAPI copy 2 GB more (A5, 2026-10-05).
    `dtype` None keeps the array's own."""
    dtype = np.dtype(arr.dtype if dtype is None else dtype)
    with tifffile.TiffWriter(path, bigtiff=True) as tif:
        tif.write(_ome_tiles(arr, dtype), shape=tuple(arr.shape), dtype=dtype,
                  tile=(OME_TILE, OME_TILE), compression='lzw',
                  photometric='minisblack', metadata=None)



def _windows_alias(source_path, dst):
    """Windows: `dst` as a junction to the folder `source_path`, or a hard
    link to the file; True when made. Neither needs a special right; both
    need the same drive (a hard link) or a local one (a junction)."""
    try:
        if os.path.isdir(source_path):
            import _winapi
            _winapi.CreateJunction(os.path.abspath(source_path), dst)
        else:
            os.link(source_path, dst)
        return True
    except (OSError, ImportError, AttributeError):
        return False

class _ContractStopped(Exception):
    """A Step1 hand-over run stopped by the user (Step2 hook-up, step 3):
    the run ends here -- no summary, no registered result, no `finished`."""


class SegmentMergeWorker(QThread):
    """
    Runs segmentation tile-by-tile on fused.zarr, then streams results into
    a global numpy memmap (no intermediate .npy files in normal mode).

    Tile ownership:
      Each tile is read with OVERLAP_PX padding on all sides.
      After inference, only cells whose centroid falls inside the tile's
      "own" region (without overlap) are kept.  This guarantees every
      cell is counted exactly once and no cell is truncated.

    Output:
      <project_output_dir>/segmentation_results/<timestamp>_<method>/...
    """

    tile_done  = Signal(int, int, int)   # tile_idx, n_tiles, n_cells_this_tile
    tile_skipped = Signal(int, int)      # tile_idx, n_tiles (block S2T: no tissue / user)
    progress   = Signal(int, int, str)   # done, total, message
    job_finished = Signal(str, int)      # output_dir, total_cells
    error      = Signal(str)

    def __init__(self, zarr_path, seg_config=None, n_rows=1, n_cols=1,
                 overlap_px=200, output_dir=None, recovery_npy_dir=None,
                 rois=None, cp_params=None, param_file=None,
                 parameter_source="manual", identity_confirmation=None, regions_request=None):
        super().__init__()
        self.zarr_path        = zarr_path
        self.seg_config       = normalize_segmentation_config(seg_config if seg_config is not None else cp_params)
        self.method           = self.seg_config.get("method", CELLPOSE_WHOLECELL_FUSION)
        self.n_rows           = n_rows
        self.n_cols           = n_cols
        self.overlap_px       = overlap_px
        self.project_output_dir = os.path.abspath(output_dir or os.getcwd())
        self.roi_dir = self._infer_roi_dir(self.project_output_dir)
        self.roi_manifest = load_json(roi_manifest_path(self.roi_dir), {}) if self.roi_dir else {}
        self.roi_id = str(self.roi_manifest.get("roi_id") or self._roi_id_from_rois(rois) or "")
        self.roi_display_name = str(self.roi_manifest.get("display_name") or self._roi_display_from_rois(rois) or "ROI_1")
        self.result_id, self.output_dir, self.created_at = self._create_output_dir()
        self.recovery_npy_dir = recovery_npy_dir
        #: Block N2: the `*.partial` outputs not yet renamed, removed by
        #: `run()` on its way out whatever happened.
        self._nuclei_partials = []
        self.rois             = rois
        self.param_file       = self._abs(param_file) if param_file else ""
        self.parameter_source = "index" if self.param_file and parameter_source == "index" else "manual"
        self._stop            = False
        # Step2 hook-up, step 3: the Step1 hand-over this run executes (set in
        # run()), and its engine process. None on every other path.
        self._contract        = None
        # Block A0.5: the differences between the Step1 result's engine and
        # this one that the user accepted before the run (Step2 page), or None.
        self._identity_confirmation = identity_confirmation
        # docs/f5_tma_display_plan.md 9.2: the Regions snapshot Step2 froze for a
        # run with manual parameters ({snapshot, identity, input_kind,
        # selection_mode, fusion_settings_hash}); this run's own copy.
        import copy
        self._regions_request = copy.deepcopy(regions_request) if regions_request else None
        self._engine          = None
        self._runner_io       = ""
        self._logger          = None
        self._mem_timer       = None
        self._mem_log_active  = False
        self._run_started_at  = None
        self._run_finished_at = None
        self._peak_ram_bytes  = 0
        self._peak_vram_bytes = 0
        self._runtime_summary = {}
        self._runtime_monitor = None
        self._runtime_stage = "startup"
        self._resource_samples_path = ""
        self._runtime_partial_path = ""
        self._resource_sample_header_written = False
        self._last_region_meta = None
        self.write_tile_tiffs = self._config_bool("write_tile_tiffs", False)
        # 2.1c-b.2: this run's actual segmentation-input geometry (nuclei mask zarr
        # [H,W]) + mask zarr paths, recorded into run_metadata.json. First ROI
        # wins; never mutates old runs.
        self._step2_geometry = {}
        self.step2_profiler = Step2Profiler(
            enabled=self._step2_profiling_enabled(),
            output_dir=self.output_dir,
            run_id=self.result_id,
            method=self.method,
        )
        self._channel_store = SharedChannelStore(
            max_cache_items=int(self.seg_config.get("channel_cache_items", 32) or 32),
            logger=self._logger,
        )
        self._tile_strategy_info = {}
        self._merge_shadow_mismatch_count = 0
        self._merge_shadow_compare_count = 0

    def _step2_profiling_enabled(self):
        env = str(os.environ.get("FUSION_STEP2_PROFILE", "")).strip().lower()
        if env in {"0", "false", "no", "off"}:
            return False
        if env in {"1", "true", "yes", "on"}:
            return True
        return self._config_bool("enable_step2_profiling", True)

    def _config_bool(self, key, default=False):
        value = self.seg_config.get(key, default)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)

    @staticmethod
    def _infer_roi_dir(output_dir):
        cur = os.path.abspath(output_dir or "")
        while cur and cur != os.path.dirname(cur):
            if os.path.exists(os.path.join(cur, "roi_manifest.json")):
                return cur
            cur = os.path.dirname(cur)
        return ""

    @staticmethod
    def _roi_id_from_rois(rois):
        for roi in rois or []:
            if roi.get("roi_id"):
                return roi.get("roi_id")
        return ""

    @staticmethod
    def _roi_display_from_rois(rois):
        for roi in rois or []:
            if roi.get("display_name") or roi.get("name"):
                return roi.get("display_name") or roi.get("name")
        return ""

    def _name_method(self):
        """The method name used for the run folder and run_metadata.json."""
        return str(self.seg_config.get("method", self.method))

    def _create_output_dir(self):
        now = datetime.now()
        created_at = now.isoformat()
        safe_method = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(self._name_method())).strip("._")
        if self.roi_dir and os.path.isdir(run_store.runs_dir(self.roi_dir)):
            # Block RM (§4): a segment run in the workspace's runs/; it exists
            # once `_rm_publish_segment_run` writes its .done.
            out_dir = run_store.new_run(self.roi_dir, "segment", suffix=safe_method)
            return os.path.basename(out_dir), out_dir, created_at
        if self.roi_dir or os.path.basename(self.project_output_dir) == "step2":
            base = f"seg_{now.strftime('%Y%m%d_%H%M%S')}_{safe_method}"
            parent = os.path.join(self.project_output_dir, "segmentation_runs")
            os.makedirs(parent, exist_ok=True)
            run_id = base
            out_dir = os.path.join(parent, run_id)
            suffix = 1
            while os.path.exists(out_dir):
                run_id = f"{base}_{suffix:02d}"
                out_dir = os.path.join(parent, run_id)
                suffix += 1
            os.makedirs(out_dir, exist_ok=True)
            return run_id, out_dir, created_at
        return create_result_dir(self.project_output_dir, self.method)

    @staticmethod
    def _abs(path):
        return os.path.abspath(path) if path else path

    def _project_path(self, *parts):
        return os.path.join(self.project_output_dir, *parts)

    def _load_param_file_config(self):
        if not self.param_file or not os.path.exists(self.param_file):
            return {}
        try:
            with open(self.param_file, "r", encoding="utf-8") as f:
                # Block RM (§16.3-6): project-relative paths on disk.
                data = run_store.from_records(json.load(f),
                                              run_store.project_dir_of(self.param_file))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_run_segmentation_config(self):
        path = os.path.join(self.output_dir, "run_segmentation_params.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.seg_config, f, indent=2)
        return path

    def _write_label_pyramids(self, mask_zarr_path, nuclei_zarr_path, bbox, full_h, full_w):
        """Block N: the label pyramid of each mask of one region, on the
        slide's own level grids (`core.label_pyramid`). A display product
        that can be rebuilt: a failure is reported and leaves no path, the
        segmentation stands; a Stop skips it or ends it with nothing left.
        Returns {"cell": path | None, "nucleus": path | None}."""
        out = {"cell": None, "nucleus": None}
        if self._stop:
            return out
        log = self._logger
        raw = self._raw_channel_source_path()
        try:
            raw_shapes = label_pyramid.raw_level_shapes(raw) if raw else []
        except Exception as exc:  # noqa: BLE001 -- reported, the run stands
            raw_shapes = []
            raw = f"{raw} ({exc})"
        if len(raw_shapes) < 2:
            msg = f"[Step2] no label pyramid: no slide pyramid to align to ({raw or 'no raw OME'})"
            print(msg)
            if log:
                log.warning(msg)
            return out
        roi_bbox = list(bbox) if bbox else (self.roi_manifest.get("bbox_fullres")
                                            or [0, int(full_h), 0, int(full_w)])
        for kind, src in (("cell", mask_zarr_path), ("nucleus", nuclei_zarr_path)):
            if not src or not os.path.exists(src):
                continue
            dest = label_pyramid.pyramid_path_for(src)
            try:
                with self.step2_profiler.time_stage("write_label_pyramid", method=self.method,
                                                    output_path=self._abs(dest)):
                    label_pyramid.build(src, dest, raw_shapes, roi_bbox, kind,
                                        cancel_check=lambda: bool(self._stop))
                out[kind] = self._abs(dest)
            except label_pyramid.Cancelled:
                return out          # what finished before the Stop stays whole
            except Exception as exc:  # noqa: BLE001 -- reported, the run stands
                msg = f"[Step2] label pyramid of {os.path.basename(src)} failed: {exc}"
                print(msg)
                if log:
                    log.warning(msg)
        return out

    # ── the nuclei of the methods that compute them (block N2) ─────────
    #: The methods whose nuclei are a SECOND output next to the cells: the
    #: two expansions and nuclear-guided. Their nuclei are paired to their
    #: cells (`core.nuclei_pairing`), numbered on their own and mapped to a
    #: cell by the nucleus -> cell table.
    SECONDARY_NUCLEI_METHODS = (frozenset(EXPANSION_METHODS) | {MESMER_NUCLEAR_GUIDED}
                                | frozenset(CELL_AND_NUCLEUS_METHODS))
    #: docs/v17_cellpose_cell_nucleus_plan.md: a cell without a nucleus is
    #: dropped -- per tile, and again at the merge when none of its nuclei
    #: can be written.
    CELLS_NEED_NUCLEUS = frozenset(CELL_AND_NUCLEUS_METHODS)
    UINT32_LIMIT = 2 ** 32 - 1
    TABLE_CHUNK = 1 << 20

    def _keeps_secondary_nuclei(self):
        return self.method in self.SECONDARY_NUCLEI_METHODS and self._runs_on_engine()

    def _size_filter(self, zarr_path):
        """Block N4: the largest object area Step2 keeps -- from the Step1
        pre-segmentation run this hand-over came from (its fused zarr's
        folder is Step1's), else the default."""
        primary = "cell" if "cell" in METHOD_OUTPUTS.get(self.method, ()) else "nucleus"
        contract = getattr(self, "_contract", None)
        if not contract:
            return seam_merge.size_limit([], "default (no Step1 result for this run)")
        step1_dir = os.path.dirname(os.path.abspath(zarr_path))
        try:
            areas = seam_merge.step1_object_areas(step1_dir, contract["preseg_run_id"],
                                                  contract["combo_id"], primary)
        except Exception as exc:                                # noqa: BLE001
            areas = []
            print(f"[Step2] Step1 object sizes could not be read: {exc}")
        return seam_merge.size_limit(
            areas, f"Step1 pre-segmentation run {contract['preseg_run_id']} "
                   f"combo {contract['combo_id']} ({primary})")

    def _drop_merge_scratch(self, *paths):
        """The merge's scratch memmaps (the cell mask, the DAPI) of a run
        that succeeded -- its outputs and metadata written, not stopped:
        nobody reads them, and they stayed in every finished run (1.43 GB on
        the 2000 x 2000 laptop crop; backlog 23, user ruling 2026-11-15). A
        stopped or failed run keeps them, as before. A file Windows still
        holds open (a view not yet collected) is left and said, never a
        failed run."""
        for path in paths:
            if not path or not os.path.exists(path):
                continue
            try:
                os.remove(path)
            except OSError as exc:
                msg = f"[Step2] scratch file left in the run: {path} ({exc})"
                print(msg)
                if getattr(self, "_logger", None) is not None:
                    self._logger.warning(msg)

    def _seam_begin(self, tiles, full_h, full_w, out_prefix, keeps_nuclei, nuclei_state=None,
                    zarr_path=None, judge=None):
        """Block N3: the region's seam merger for the engine methods. Its
        spill folder is cleaned up with the run's partials whatever happens.
        The tiles the user's plan skips get no cells (W2b): a cell whose
        centroid lies in one is dropped."""
        if self.method not in METHOD_ENGINE:
            return None
        spill = os.path.join(self.output_dir, f".seam_candidates_{out_prefix or 'whole_image'}")
        shutil.rmtree(spill, ignore_errors=True)
        self._nuclei_partials.append(spill)
        stiles = [seam_merge.Tile(k, tuple(int(v) for v in t.read_bbox),
                                  tuple(int(v) for v in t.own_bbox))
                  for k, t in enumerate(tiles)]
        sink = (lambda block: nuclei_state["table"].append(block)) if nuclei_state else None
        size = self._size_filter(zarr_path or self.zarr_path)
        merger = seam_merge.SeamMerger((full_h, full_w), stiles, spill, with_nuclei=keeps_nuclei,
                                       table_sink=sink, table_chunk=self.TABLE_CHUNK,
                                       max_area=size["max_area_px"], judge=judge,
                                       require_nucleus=self.method in self.CELLS_NEED_NUCLEUS,
                                       skipped=self._tile_skip_set())
        merger.size_filter = size
        print(f"[Step2] size filter {out_prefix or 'whole image'}: objects above "
              f"{size['max_area_px']:,} px are dropped ({size['rule']}; {size['source']})")
        return merger

    def _seam_add_tile(self, merger, i, local_mask, mmap, nuclei_mmap, local_nuclei,
                       local_nuclei_cell):
        return merger.add_tile(merger.tiles[i], local_mask, mmap,
                               nuclei_mmap if merger.with_nuclei else None,
                               local_nuclei, local_nuclei_cell)

    def _seam_finish(self, merger, mmap, nuclei_mmap, nuclei_state, log, out_prefix):
        """Decide the seam candidates, write the nucleus -> cell table, check
        the region's LabelStore contract by row blocks (a failure raises: the
        run fails and is not registered). Returns (cells, the record)."""
        record = merger.finish(mmap, nuclei_mmap if nuclei_state is not None else None)
        parents = None
        if nuclei_state is not None:
            if merger.n_nuclei > self.UINT32_LIMIT:
                raise RuntimeError("more than 2^32 - 1 nuclei in one region: uint32 ids would wrap")
            nuclei_state["offset"] = merger.n_nuclei
            parents = np.asarray(nuclei_state["table"][1:], np.uint32)   # M entries
        seam_merge.validate(mmap, nuclei_mmap if parents is not None else None, parents,
                            n_cells=merger.n_cells, block=256)
        rec = record["seam_reconciliation"]
        record["size_filter"] = dict(merger.size_filter,
                                     objects_dropped=rec["oversized_objects_dropped"],
                                     nuclei_dropped=rec["nuclei_dropped_oversized"])
        msg = (f"[Step2] seams {out_prefix or 'whole image'}: {rec['candidates']:,} seam candidates, "
               f"{rec['duplicate_groups']:,} duplicate groups ({rec['duplicate_versions_removed']:,} "
               f"versions removed, {rec['split_merge_groups']:,} split/merge), "
               f"{rec['recovered_missing_cells']:,} recovered, "
               f"{rec['dropped_insufficient_free_pixels']:,} dropped (< "
               f"{merger.min_free:.0%} writable), {rec['cells_with_clipped_pixels']:,} cells clipped "
               f"({rec['clipped_pixels']:,} px), nuclei dropped on seams "
               f"{rec['nuclei_dropped_seam_conflict']:,}; oversized objects dropped "
               f"{rec['oversized_objects_dropped']:,} (> {merger.max_area:,} px); "
               f"cells {merger.n_cells:,}")
        print(msg)
        if self._logger:
            self._logger.info(msg)
        return merger.n_cells, record

    # ── Regions (F4-3, docs/f4_regions_downstream_plan.md E / E.8) ─────────
    REGIONS_SNAPSHOT_FILE = "regions_snapshot.json"
    REGIONS_MAX_MEASUREMENT_EXCLUSIONS = 52
    #: the facts npz format Step4 reads (F4-4: 2 = no object arrays)
    REGIONS_FACTS_VERSION = 2

    def _regions_begin(self, activate=None):
        """The frozen Regions snapshot this run follows -- the Step1
        hand-over's, or the one Step2 froze for manual parameters (9.2) --
        checked against this run (its identity, the method's input, slide,
        one region), copied into the run directory and made a raster; or None
        (no Regions: the old run, unchanged). A mismatch raises: the run is
        refused, nothing written."""
        from ..core import preseg_input
        from ..core.regions import analysis as RA
        from ..core.regions.raster import AnalysisRaster
        reg = (self._contract or {}).get("regions") if getattr(self, "_contract", None) else None
        source = "contract"
        request = getattr(self, "_regions_request", None)
        if request:
            if (self._contract or {}).get("regions"):
                # a hand-over's own frozen cores beside Step2's: Step2 drops the
                # hand-over's (§11), so both here means a second snapshot
                raise RuntimeError("a Step1 hand-over's Regions and a Step2 Regions snapshot were both given")
            reg, source = request, "step2"
        if not reg:
            return None
        def check(reg, joint=False):
            snap = reg["snapshot"]
            if RA.identity(snap) != snap.get("identity") or reg.get("identity") != snap.get("identity"):
                raise RuntimeError("the Regions snapshot does not match its identity")
            kind = preseg_input.INPUT_KIND.get(self.method)
            if kind is None:
                raise RuntimeError(f"the method {self.method} cannot follow TMA cores "
                                   "(no per-cell core rules on its path)")
            if self._contract is not None and self._contract["method"] != self.method:
                raise RuntimeError(f"the hand-over is for {self._contract['method']}, "
                                   f"this run is {self.method}")
            if kind != reg.get("input_kind"):
                raise RuntimeError(f"the Regions snapshot is for the {reg.get('input_kind')} input, "
                                   f"the method reads {kind}")
            if not joint and len(self.rois or []) > 1:
                raise RuntimeError("a run with a Regions result covers one region; this run has "
                                   f"{len(self.rois)} ROIs")
            sid = self._workspace_slide_id()
            if sid is None:
                raise RuntimeError("the workspace's slide cannot be read, so the Regions result "
                                   "cannot be checked against it; reconnect the slide")
            if sid != snap["slide_id"]:
                raise RuntimeError(f"the Regions snapshot is for slide {snap['slide_id']}, "
                                   f"this workspace's slide is {sid}")
            meas = [i for i, e in enumerate(snap["exclusions"]) if not e["seg_invalid"]]
            if len(meas) > self.REGIONS_MAX_MEASUREMENT_EXCLUSIONS:
                raise RuntimeError(f"{len(meas)} measurement-only exclusions: at most "
                                   f"{self.REGIONS_MAX_MEASUREMENT_EXCLUSIONS} are supported")
            return snap, kind, meas

        if reg.get("joint"):
            from ..core.project_identity import region_id_of_roi
            entries = reg.get("entries") or []
            rois = self.rois or []
            if len(entries) != len(rois):
                raise RuntimeError("the Regions entries do not match the run's ROIs")
            sid = self._workspace_slide_id()
            if sid is None:
                raise RuntimeError("the workspace's slide cannot be read, so the Regions result cannot be checked against it; reconnect the slide")
            if activate is not None:
                entry = entries[activate]
                candidate = entry.get("request")
                if not candidate or entry.get("skip"):
                    return None
                snap, kind, meas = check(candidate, joint=True)
                self._regions_skipped = {}
                return {"snapshot": snap, "identity": candidate["identity"], "raster": AnalysisRaster(snap),
                        "bit": {ex: b for b, ex in enumerate(meas)},
                        "measurement_exclusions": [snap["exclusions"][ex]["uid"] for ex in meas],
                        "source": source, "input_kind": kind,
                        "selection_mode": snap.get("selection_mode", "ticked"),
                        "fusion_settings_hash": candidate.get("fusion_settings_hash"),
                        "snapshot_file": f"regions_snapshot_{entry['region_id']}.json"}
            shared = None
            for entry, roi in zip(entries, rois):
                if (entry.get("roi_name") != roi.get("name") or
                    entry.get("bbox_fullres") != roi.get("bbox_fullres") or
                    entry.get("polygon_fullres") != roi.get("polygon_fullres") or
                    entry.get("region_id") != region_id_of_roi(sid, roi)):
                    raise RuntimeError("the Regions entries do not match the run's ROIs")
                candidate = entry.get("request")
                if candidate:
                    try:
                        snap, _, _ = check(candidate, joint=True)
                        bbox = roi["bbox_fullres"]
                        self._regions_for(roi.get("name"), (), bbox[1] - bbox[0], bbox[3] - bbox[2],
                                          bbox=bbox, poly=roi.get("polygon_fullres"), check_parent=snap)
                    except Exception as exc:
                        raise RuntimeError(f'ROI “{roi["name"]}” cannot run. {exc}. No ROI was started.') from exc
                    identity = ((snap.get("regions") or {}).get("content_sha256"),
                                candidate.get("fusion_settings_hash"))
                    if identity[0] != reg.get("content_sha256") or (shared is not None and shared != identity):
                        raise RuntimeError("the Regions entries do not share the same Save and fusion settings")
                    shared = identity
            from ..utils.step2_units import core_units
            for entry, roi in zip(entries, rois):
                candidate = entry.get("request")
                if entry.get("skip") or not candidate:
                    continue
                snap = candidate["snapshot"]
                if RA.has_cores(snap):
                    try:
                        units = core_units(snap, roi["bbox_fullres"], self.method, self._part_overlap(),
                                           roi["name"], stardist_cap=(self.seg_config or {}).get("stardist_cap_px"))
                        if not units:
                            raise RuntimeError("none of the selected cores lies in this region")
                    except Exception as exc:
                        raise RuntimeError(f'ROI “{roi["name"]}” cannot run. {exc}. No ROI was started.') from exc
            for entry in entries:
                if not entry.get("skip") and entry.get("request"):
                    RA.save_snapshot(os.path.join(self.output_dir, f"regions_snapshot_{entry['region_id']}.json"), entry["request"]["snapshot"])
            return None
        snap, kind, meas = check(reg)
        RA.save_snapshot(os.path.join(self.output_dir, self.REGIONS_SNAPSHOT_FILE), snap)
        self._regions_skipped = {}
        return {"snapshot": snap, "identity": reg["identity"], "raster": AnalysisRaster(snap),
                "bit": {ex: b for b, ex in enumerate(meas)},
                "measurement_exclusions": [snap["exclusions"][ex]["uid"] for ex in meas],
                "source": source, "input_kind": kind,
                "selection_mode": snap.get("selection_mode", "ticked"),
                "fusion_settings_hash": reg.get("fusion_settings_hash")}

    def _regions_run_meta(self):
        """What the run's metadata says about the Regions it followed (read
        by provenance): where, from which Save, chosen how; or None."""
        R = getattr(self, "_regions", None)
        if R is None:
            return None
        snap = R["snapshot"]
        meta = {"source": R.get("source", "contract"), "selection_mode": R.get("selection_mode", "ticked"),
                "identity": R["identity"], "input_kind": R.get("input_kind"),
                "content_sha256": (snap.get("regions") or {}).get("content_sha256"),
                "position_keys": [c.get("position_key") for c in snap.get("cores") or []],
                "fusion_settings_hash": R.get("fusion_settings_hash"),
                "snapshot": self._abs(os.path.join(self.output_dir, R.get("snapshot_file", self.REGIONS_SNAPSHOT_FILE)))}
        if snap.get("mode") == "cores":                    # cores found without a map sheet: by uid
            meta["core_uids"] = [c.get("uid") for c in snap.get("cores") or []]
        return meta

    def _workspace_slide_id(self):
        """The slide id of this workspace's source slide (computed, never
        registered), or None when it cannot be told."""
        try:
            from ..core.project_identity import describe_slide
            src = (self.roi_manifest or {}).get("source_ome")
            if not src or not os.path.exists(src):
                return None
            return describe_slide(src)[0]
        except Exception:                                   # noqa: BLE001
            return None

    def _requests_cores_run(self):
        """Whether the Regions snapshot this run will follow has cores (a TMA,
        or cores found without a map sheet): then it runs core by core
        (docs/v17_step2_core_by_core_plan.md). Read before anything is written."""
        from ..core.regions import analysis as RA
        reg = getattr(self, "_regions_request", None) or \
            ((self._contract or {}).get("regions") if getattr(self, "_contract", None) else None)
        if reg and reg.get("joint"):
            running = [e for e in reg.get("entries", []) if not e.get("skip")]
            return bool(running) and all(RA.has_cores(((e.get("request") or {}).get("snapshot") or {})) for e in running)
        return bool(reg) and RA.has_cores(reg.get("snapshot") or {})

    def _cores_run(self):
        """This run, once its Regions are checked, runs core by core."""
        from ..core.regions import analysis as RA
        R = getattr(self, "_regions", None)
        return R is not None and RA.has_cores(R["snapshot"])

    def _make_scheduler(self, full_h, full_w, out_prefix="", bbox=None):
        """The grid, or -- a cores run -- one unit per selected core (plan §3.1)."""
        if self._cores_run():
            from ..utils.step2_units import core_units
            oy, ox = (int(bbox[0]), int(bbox[2])) if bbox else (0, 0)
            units = core_units(self._regions["snapshot"], [oy, oy + int(full_h), ox, ox + int(full_w)],
                               self.method, self._part_overlap(), out_prefix,
                               stardist_cap=(self.seg_config or {}).get("stardist_cap_px"))
            if not units:
                raise RuntimeError("none of the selected cores lies in this region")
            self.__dict__.setdefault("_units_meta", {})[out_prefix] = [
                {"index": u.index, "core_uid": u.core_uid, "part": list(u.part),
                 "own_bbox": [int(v) for v in u.own_bbox], "read_bbox": [int(v) for v in u.read_bbox]}
                for u in units]
            return TileScheduler.from_units(full_h, full_w, units, out_prefix=out_prefix)
        return TileScheduler(full_h=full_h, full_w=full_w, n_rows=self.n_rows, n_cols=self.n_cols,
                             overlap_px=self.overlap_px, out_prefix=out_prefix)

    def _part_overlap(self):
        """The overlap between the parts of a core too large for one call: a
        hand-over's HALO, else the run's overlap (plan §3.1)."""
        contract = getattr(self, "_contract", None)
        return int((contract or {}).get("halo_px") or self.overlap_px) if contract else int(self.overlap_px)

    @staticmethod
    def _unit_label(tiles, i):
        """How tile i is named in progress text: "Tile [i/n]" on a grid,
        "core k of N" (", part j of m") on a cores run."""
        t = tiles[i]
        if not getattr(t, "core_uid", ""):
            return f"Tile [{i + 1}/{len(tiles)}]"
        cores = list(dict.fromkeys(x.core_uid for x in tiles))
        j, m = t.part
        return f"core {cores.index(t.core_uid) + 1} of {len(cores)}" + (f", part {j + 1} of {m}" if m > 1 else "")

    def _fill_dapi(self, zarr_path, z, dapi_mmap, full_h, full_w, log, block=2048):
        """A cores run reads DAPI only inside its units: the slide's DAPI image
        is completed over the whole region in bounded blocks (no engine call),
        stopping when asked (plan §3.3). True when complete."""
        rows = list(range(0, int(full_h), block))
        cols = list(range(0, int(full_w), block))
        n, k = len(rows) * len(cols), 0
        for y0 in rows:
            for x0 in cols:
                if self._stop:
                    return False
                y1, x1 = min(y0 + block, int(full_h)), min(x0 + block, int(full_w))
                if getattr(self, "_channel_store", None) is not None:
                    d = self._channel_store.read_dapi(zarr_path, y0, y1, x0, x1)
                else:
                    d = self._read_dapi_from_zarr(z, y0, y1, x0, x1)
                dapi_mmap[y0:y1, x0:x1] = d[:y1 - y0, :x1 - x0]
                k += 1
                if k % 8 == 0 or k == n:
                    self.progress.emit(k, n, f"DAPI image {k}/{n}")
        log.info(f"  DAPI image completed over the region ({n} blocks)")
        return True

    def _regions_for(self, out_prefix, tiles, full_h, full_w, bbox=None, poly=None, *, check_parent=None):
        """(judge, skip set) of one region: the Regions verdict of each tile's
        objects (`SeamMerger` judge) and the tiles whose read window holds no
        selected-core pixel. (None, empty) without Regions. The region must
        be the snapshot's parent: the whole image (origin 0, 0) or this ROI."""
        R = getattr(self, "_regions", None)
        if R is None and check_parent is None:
            return None, frozenset()
        par = (check_parent if check_parent is not None else R["snapshot"])["parent"]
        oy, ox = (int(bbox[0]), int(bbox[2])) if bbox else (0, 0)
        region = [oy, oy + int(full_h), ox, ox + int(full_w)]
        if bbox and [int(v) for v in bbox] != region:
            raise RuntimeError(f"the ROI {out_prefix} box {list(bbox)} does not match its input "
                               f"({full_h} x {full_w})")
        want_poly = [list(map(int, q)) for q in par.get("polygon_fullres") or []] or None
        got_poly = [list(map(int, q)) for q in poly or []] or None
        if [int(v) for v in par["bbox_fullres"]] != region or want_poly != got_poly:
            raise RuntimeError(f"the Regions result was frozen for the region {par['bbox_fullres']}, "
                               f"this run segments {region}: run Step1 on this region again")
        if check_parent is not None:
            return None, frozenset()
        raster = R["raster"]

        def win(t):
            ry0, ry1, rx0, rx1 = (int(v) for v in t.read_bbox)
            return ry0 + oy, ry1 + oy, rx0 + ox, rx1 + ox
        skip = frozenset(i for i, t in enumerate(tiles) if not raster.has_core(win(t)))
        self._regions_skipped[out_prefix] = []
        return self._regions_judge(raster, (oy, ox), region, R["bit"]), skip

    @staticmethod
    def _regions_judge(raster, origin, region_bbox, bit):
        """judge(tile, local) -> {label: verdict row}: one tally over the
        tile's read window (the same verdict `objects.evaluate_object` gives
        each whole object there), plus the region-edge test per object."""
        from scipy import ndimage as ndi
        from ..core import seam_merge
        from ..core.regions.objects import ObjectTally
        oy, ox = origin
        py0, py1, px0, px1 = region_bbox
        reasons = {r: k for k, r in enumerate(seam_merge.VERDICT_REASONS)}

        def judge(tile, local):
            ry0, ry1, rx0, rx1 = (int(v) for v in tile.read)
            w = (ry0 + oy, ry1 + oy, rx0 + ox, rx1 + ox)
            lab = np.asarray(local)
            t = ObjectTally(tma=raster.tma)
            t.add(lab, raster.core_index(w), raster.seg_invalid(w), raster.measurement_exclusions(w))
            verdicts = t.verdicts()
            parent = raster.parent.window(w)
            slices = ndi.find_objects(lab.astype(np.int64, copy=False))
            rows = {}
            for i, v in verdicts.items():
                sl = slices[i - 1]
                m = lab[sl] == i
                gy0, gy1 = sl[0].start + w[0], sl[0].stop - 1 + w[0]
                gx0, gx1 = sl[1].start + w[2], sl[1].stop - 1 + w[2]
                edge = (gy0 <= py0 or gy1 >= py1 - 1 or gx0 <= px0 or gx1 >= px1 - 1
                        or bool((m & ~parent[sl]).any()))
                bits = 0
                for ex in t.meas.get(i, ()):
                    bits |= 1 << bit[ex]
                flags = ((seam_merge.FLAG_TOUCHES_CORE_EDGE if v.touches_core_edge else 0)
                         | (seam_merge.FLAG_ANALYSIS_INCLUDE if v.analysis_include else 0)
                         | (seam_merge.FLAG_TOUCHES_REGION_EDGE if edge else 0))
                rows[i] = np.array([1.0 if v.keep else 0.0, reasons[v.reason],
                                    -1 if v.core is None else v.core, v.core_fraction, flags, bits],
                                   np.float64)
            return rows
        return judge

    def _regions_write(self, out_prefix, merger):
        """The written cells' Regions facts (row i = cell i + 1) as
        ``global_cell_regions[_<prefix>].npz`` -- written to a partial file,
        renamed when whole -- and the LabelStore entry naming it."""
        R = getattr(self, "_regions", None)
        if R is None or merger is None or merger.judge is None:
            return None
        facts = merger.facts
        name = f"global_cell_regions{'_' + out_prefix if out_prefix else ''}.npz"
        path = os.path.join(self.output_dir, name)
        partial = path + ".partial"
        self._nuclei_partials.append(partial)
        with open(partial, "wb") as f:                  # a file object: NumPy adds no ".npz"
            # no object arrays (F4-4: Step4 reads it with allow_pickle=False)
            uids = [str(u) for u in R["measurement_exclusions"]]
            np.savez(f, core=facts[:, 2].astype(np.int32), core_fraction=facts[:, 3].astype(np.float32),
                     flags=facts[:, 4].astype(np.uint8), meas_bits=facts[:, 5].astype(np.uint64),
                     measurement_exclusions=np.array(uids, dtype=str) if uids else np.zeros(0, dtype="<U1"),
                     facts_version=np.int32(self.REGIONS_FACTS_VERSION))
        os.replace(partial, path)
        rec = merger.stats
        return {"snapshot": self._abs(os.path.join(self.output_dir, R.get("snapshot_file", self.REGIONS_SNAPSHOT_FILE))),
                **({"source": R.get("source", "contract")} if R.get("snapshot_file") else {}),
                "identity": R["identity"], "facts_version": self.REGIONS_FACTS_VERSION,
                "cells": {"path": self._abs(path), "rows": int(facts.shape[0])},
                "dropped": {r: int(rec.get(f"regions_dropped_{r}", 0))
                            for r in ("no_core", "outside_region", "exclusion")},
                "nuclei_dropped": int(rec.get("nuclei_dropped_regions", 0)),
                "skipped_tiles": sorted(self._regions_skipped.get(out_prefix, []))}

    def _nuclei_begin(self, out_prefix):
        """One region's nucleus bookkeeping: the global nucleus counter, the
        nucleus -> cell table (written block by block to `*.partial`) and the
        drop counts. Every partial path is registered for the run's cleanup."""
        stem = f"global_nuclei_cell_{out_prefix}" if out_prefix else "global_nuclei_cell"
        table_path = os.path.join(self.output_dir, stem + ".zarr")
        partial = table_path + ".partial"
        shutil.rmtree(partial, ignore_errors=True)
        self._nuclei_partials.append(partial)
        table = zarr.open(partial, mode="w", shape=(1,), chunks=(self.TABLE_CHUNK,),
                          dtype="<u4", fill_value=0)
        table[0] = 0
        return {"offset": 0, "table": table, "table_path": table_path, "table_partial": partial,
                "dropped": {"multiple_cells": 0, "partial_background": 0, "outside_cells": 0},
                "pairing": {}}

    @staticmethod
    def _count_box(tiles, i):
        """(own box, earlier boxes) where unit i counts dropped nuclei, local
        to its read window: a grid tile's own box; a core unit's window minus
        the earlier units' windows (overlapping windows count a nucleus once,
        in the first that holds it, docs/v17_step2_core_by_core_plan.md §3.2)."""
        t = tiles[i]
        ry0, _ry1, rx0, _rx1 = t.read_bbox
        loc = lambda b: (b[0] - ry0, b[1] - ry0, b[2] - rx0, b[3] - rx0)   # noqa: E731
        if not getattr(t, "core_uid", ""):
            return loc(t.own_bbox), ()
        # a unit counts what its window holds, minus what an earlier unit's
        # window already held (the first window containing the centroid)
        return loc(t.read_bbox), tuple(loc(u.read_bbox) for u in tiles[:i])

    def _nuclei_count_drops(self, state, local_raw, dropped_ids, own_local, earlier=()):
        """Count the tile's dropped nuclei that this tile owns (by their own
        centroid) -- before any `continue`, so a tile without kept cells
        still counts the nuclei it dropped. Cellpose whole-cell + nuclei
        (plan §13) hands its combine events instead, as {reason: (label
        image, ids)}: counted the same way, into `state["pairing"]`."""
        plain, events = {}, {}
        for reason, value in (dropped_ids or {}).items():
            (events if isinstance(value, tuple) else plain)[reason] = value
        if earlier:
            # a core unit: its counting box minus the earlier units' (once each)
            plain = {r: self._not_counted_before(local_raw, ids, earlier) for r, ids in plain.items()}
            events = {r: (lab, self._not_counted_before(lab, ids, earlier)) for r, (lab, ids) in events.items()}
        if plain:
            for reason, n in nuclei_pairing.owned_drop_counts(local_raw, plain,
                                                              own_local).items():
                state["dropped"][reason] = state["dropped"].get(reason, 0) + n
        for reason, n in nuclei_pairing.owned_object_counts(events, own_local).items():
            state["pairing"][reason] = state["pairing"].get(reason, 0) + int(n)

    @staticmethod
    def _not_counted_before(labels, ids, earlier):
        """`ids` whose centroid lies in none of the `earlier` boxes."""
        from ..core.label_ownership import centroids
        ids = np.asarray(ids, np.int64)
        if not ids.size:
            return ids
        cy, cx = centroids(np.asarray(labels))
        y, x = cy[ids - 1], cx[ids - 1]
        seen = np.zeros(ids.shape, bool)
        for (by0, by1, bx0, bx1) in earlier:
            seen |= (y >= by0) & (y < by1) & (x >= bx0) & (x < bx1)
        return ids[~seen]

    def _nuclei_add_tile(self, state, lut, local_nuclei, local_cell):
        """The tile's nuclei, renumbered: a nucleus stays when its cell does
        (`lut[cell] > 0`) and takes the next global nucleus id; its global
        cell is `lut[cell]`, appended to the table. Returns the renumbered
        nucleus window (0 where nothing is kept)."""
        local_cell = np.asarray(local_cell, np.int64)
        parents = np.zeros(local_cell.shape, np.uint32)
        inside = local_cell < lut.size
        parents[inside] = lut[local_cell[inside]]
        parents[0] = 0
        kept = np.nonzero(parents[1:] > 0)[0] + 1
        new_ids = np.zeros(local_cell.size, np.uint32)
        if kept.size:
            if state["offset"] + kept.size > self.UINT32_LIMIT:
                raise RuntimeError("more than 2^32 - 1 nuclei in one region: uint32 ids would wrap")
            new_ids[kept] = state["offset"] + np.arange(1, kept.size + 1, dtype=np.uint64)
            state["table"].append(parents[kept].astype(np.uint32))
            state["offset"] += int(kept.size)
        return new_ids[np.asarray(local_nuclei, np.int64)]

    def _nuclei_finish(self, state, nuclei_mmap_ro, full_h, full_w, out_prefix, BLOCK=1024):
        """Write the region's nuclei and its table, each through `*.partial`
        and renamed only when whole; returns their paths. A failure raises
        (the run then fails: nuclei are a scientific output, not a display
        one) and leaves the partials for the run's cleanup."""
        stem = f"global_nuclei_mask_{out_prefix}" if out_prefix else "global_nuclei_mask"
        nuclei_path = os.path.join(self.output_dir, stem + ".zarr")
        partial = nuclei_path + ".partial"
        shutil.rmtree(partial, ignore_errors=True)
        self._nuclei_partials.append(partial)
        nz = zarr.open(partial, mode="w", shape=(full_h, full_w), dtype="uint32",
                       chunks=(1024, 1024))
        with self.step2_profiler.time_stage("write_mask_zarr", method=self.method,
                                            output_path=self._abs(nuclei_path)):
            # ONE CHUNK AT A TIME (1024 x 1024, 4 MB), aligned to the array's
            # chunks: a whole-width stripe of a 59k-wide slide would be ~1 GB.
            for y in range(0, full_h, BLOCK):
                if self._stop:
                    raise _ContractStopped()
                for x in range(0, full_w, BLOCK):
                    nz[y:y + BLOCK, x:x + BLOCK] = nuclei_mmap_ro[y:y + BLOCK, x:x + BLOCK]
        contract = {"label_store_version": 1, "kind": "nucleus",
                    "ids": "1..M consecutive, 0 = background; each lies in one cell",
                    "n_objects": int(state["offset"]),
                    "nucleus_to_cell": os.path.basename(state["table_path"])}
        nz.attrs.update(contract)
        state["table"].attrs.update({"label_store_version": 1, "kind": "nucleus_to_cell",
                                     "ids": "index = nucleus id, value = its cell id; [0] = 0",
                                     "length": int(state["offset"]) + 1})
        for final, part in ((nuclei_path, partial),
                            (state["table_path"], state["table_partial"])):
            if os.path.lexists(final):
                shutil.rmtree(final)
            os.replace(part, final)
            self._nuclei_partials.remove(part)
        return nuclei_path, state["table_path"]

    def _label_store(self, cell_path, nucleus_path, table_path, n_cells, nuclei_state,
                     shape, seam=None, regions=None):
        """The region's semantic entry (block N2): which array holds the
        cells, which the nuclei, and how nuclei map to cells. File names stay
        historical; this is the authority. None outside the engine methods."""
        if self.method not in METHOD_ENGINE:
            return None
        if int(n_cells) > self.UINT32_LIMIT:
            raise RuntimeError("more than 2^32 - 1 cells in one region: uint32 ids would wrap")

        def array(path, n):
            return {"path": self._abs(path), "dtype": "uint32", "shape": [int(v) for v in shape],
                    "chunks": [1024, 1024], "n_objects": int(n)}
        outputs = METHOD_OUTPUTS[self.method]
        primary_is_cell = "cell" in outputs
        store = {"version": 1, "complete": True, "cell": None, "nucleus": None,
                 "nucleus_to_cell": None, "relation": None, "nuclei": None}
        if primary_is_cell:
            store["cell"] = array(cell_path, n_cells)
        else:
            store["nucleus"] = array(cell_path, n_cells)     # a nuclei-only method's primary
        if nuclei_state is not None and nucleus_path:
            m = int(nuclei_state["offset"])
            dropped = dict(nuclei_state["dropped"])
            if seam is not None:
                # block N3: whole nuclei that could not be written inside
                # their cell once the seams were decided
                dropped["seam_conflict"] = int(
                    seam["seam_reconciliation"]["nuclei_dropped_seam_conflict"])
                dropped["oversized_cell"] = int(
                    seam["seam_reconciliation"].get("nuclei_dropped_oversized", 0))
                if regions is not None:          # F4-3: the nuclei of cells the Regions rules left out
                    dropped["regions_cell"] = int(regions["nuclei_dropped"])
            predicted = m + sum(dropped.values())
            store["nucleus"] = array(nucleus_path, m)
            store["nucleus_to_cell"] = {"path": self._abs(table_path), "dtype": "uint32",
                                        "length": m + 1, "chunks": [self.TABLE_CHUNK]}
            store["relation"] = {"nucleus_to_cell": "many_to_one"}
            store["nuclei"] = {"predicted": predicted, "kept": m,
                               "retained_fraction": (m / predicted) if predicted else None,
                               "dropped": dropped}
            if self.method in self.CELLS_NEED_NUCLEUS:
                # plan §13: what making cells and nuclei one did (owned by
                # centroid, per tile) and the cells the merge left out for
                # having no writable nucleus; `kept` counts nucleus PIECES
                pairing = dict(nuclei_state.get("pairing") or {})
                pairing["cells_no_writable_nucleus"] = int(
                    ((seam or {}).get("seam_reconciliation") or {})
                    .get("cells_dropped_no_writable_nucleus", 0))
                store["nuclei"]["pairing"] = pairing
        elif self.method in self.SECONDARY_NUCLEI_METHODS:
            store["nuclei"] = {"unavailable": "this run recovered tiles from .npy; "
                                              "the nuclei cannot be recovered"}
        if seam is not None:
            store.update(seam)                   # block N3: seam_merge + seam_reconciliation
        if regions is not None:
            store["regions"] = regions           # F4-3: the snapshot and the cells' facts
        return store

    def _log_nuclei(self, out_prefix, store):
        info = (store or {}).get("nuclei") or {}
        if "predicted" not in info:
            return
        frac = info["retained_fraction"]
        msg = (f"[Step2] nuclei {out_prefix or 'whole image'}: predicted {info['predicted']:,}, "
               f"kept {info['kept']:,}"
               + (f" ({frac:.1%})" if frac is not None else "")
               + f"; dropped: {info['dropped']['multiple_cells']:,} over several cells, "
               f"{info['dropped']['partial_background']:,} partly on background, "
               f"{info['dropped']['outside_cells']:,} outside any cell"
               + (f", {info['dropped']['seam_conflict']:,} on tile seams"
                  if "seam_conflict" in info["dropped"] else "")
               + (f", {info['dropped']['oversized_cell']:,} in oversized objects"
                  if "oversized_cell" in info["dropped"] else ""))
        print(msg)
        if self._logger:
            self._logger.info(msg)

    def _cleanup_nuclei_partials(self):
        """Whatever did not finish -- a Stop, a failure -- leaves nothing."""
        for path in list(getattr(self, "_nuclei_partials", [])):
            if os.path.isfile(path):
                os.remove(path)                  # a partial file (F4-3's cell facts)
            else:
                shutil.rmtree(path, ignore_errors=True)
        self._nuclei_partials = []

    def _record_step2_geometry(self, full_h, full_w, nuclei_zarr_path="",
                               global_mask_zarr_path=""):
        """Record this run's actual segmentation-input geometry for run_metadata.json.

        step2_input_shape is the nuclei-mask zarr geometry [H, W] (the real
        segmentation input), NOT a tile/display/patch shape. First ROI's geometry
        is authoritative for the run-level metadata. Absolute zarr paths so a
        reader can take the geometry structurally instead of guessing.
        """
        if self._step2_geometry:
            return  # first ROI wins
        geo = {"step2_input_shape": [int(full_h), int(full_w)]}
        if nuclei_zarr_path:
            geo["nuclei_mask_path"] = self._abs(nuclei_zarr_path)
        if global_mask_zarr_path:
            geo["global_mask_path"] = self._abs(global_mask_zarr_path)
        self._step2_geometry = geo

    def _write_run_metadata(self, summary_meta):
        meta = {
            "run_id": self.result_id,
            "method": self._name_method(),
            "parameter_source": self.parameter_source,
            "param_file": self.param_file or None,
            "created_at": self.created_at,
            "input_zarr": self._abs(self.zarr_path),
            "output_dir": self._abs(self.output_dir),
            "roi_mode": bool(self.rois),
            "n_rois": len(self.rois or []),
        }
        # 2.1c-b.2: run-level segmentation-input geometry (authoritative; do not let
        # summary_meta override it below).
        if self._step2_geometry:
            meta.update(self._step2_geometry)
        meta.update({k: v for k, v in (summary_meta or {}).items() if k not in meta})
        path = os.path.join(self.output_dir, "run_metadata.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
        return path

    def _multichannel_source_path(self):
        # Block RM (§5): a run on a published fuse run reads the corrected
        # product of THAT chain, whatever the parameter file names.
        upstream = os.path.dirname(os.path.abspath(self.zarr_path or ""))
        if run_store.kind_of(upstream) == "fuse" and run_store.is_done(upstream):
            correct = run_store.correct_run_of(upstream)
            zpath = os.path.join(correct, "corrected_channels.zarr") if correct else ""
            if zpath and os.path.isdir(zpath):
                return self._abs(zpath)
        param_cfg = self._load_param_file_config()
        explicit = [
            self.seg_config.get("multichannel_source_path"),
            param_cfg.get("multichannel_source_path"),
            param_cfg.get("corrected_channels_zarr"),
        ]
        for path in explicit:
            if path:
                return self._abs(path)
        # Block RM (§5): the corrected product of the input's own chain.
        correct = run_store.correct_run_of(os.path.dirname(os.path.abspath(self.zarr_path or "")))
        candidates = [
            os.path.join(correct, "corrected_channels.zarr") if correct else "",
            self.roi_manifest.get("corrected_zarr_path") or "",
            self._project_path("corrected_channels.zarr"),
            os.path.join(os.path.dirname(self.project_output_dir), "corrected_channels.zarr"),
        ]
        seen = set()
        for path in candidates:
            if path and os.path.exists(path):
                if path in seen:
                    continue
                seen.add(path)
                return self._abs(path)
        return ""

    def _raw_channel_source_path(self):
        param_cfg = self._load_param_file_config()
        for path in (
            self.seg_config.get("raw_channel_source_path"),
            self.seg_config.get("raw_ome_path"),
            param_cfg.get("raw_channel_source_path"),
            param_cfg.get("raw_ome_path"),
            self.roi_manifest.get("source_ome"),
            self.roi_manifest.get("raw_ome_path"),
        ):
            if path and os.path.exists(path):
                return self._abs(path)
        return ""

    def _fusion_source_path(self, roi_name=None):
        if len(self.rois or []) > 1:
            return (self.seg_config.get("region_fused_paths") or {}).get(str(roi_name or ""), "")
        # Block RM (§5): each region's fused product of the chosen fuse run,
        # handed over explicitly; else the one beside the input in that run.
        explicit = (self.seg_config.get("region_fused_paths") or {}).get(str(roi_name or ""))
        if explicit and os.path.exists(explicit):
            return self._abs(explicit)
        beside = os.path.dirname(os.path.abspath(self.zarr_path or ""))
        candidates = [
            os.path.join(beside, f"fused_{roi_name}.zarr")
            if roi_name and run_store.kind_of(beside) == "fuse" else "",
            self.zarr_path,
            self._project_path(f"fused_{roi_name}.zarr") if roi_name else "",
            self._project_path("fused.zarr"),
            os.path.join(os.path.dirname(self.project_output_dir), f"fused_{roi_name}.zarr") if roi_name else "",
            os.path.join(os.path.dirname(self.project_output_dir), "fused.zarr"),
        ]
        for path in candidates:
            if path and os.path.exists(path):
                return self._abs(path)
        return self._abs(self.zarr_path)

    def _rm_publish_segment_run(self):
        """Block RM (§4, §5): params.json -- the configuration this run used,
        as Step2 had it when Run was pressed -- inputs.json (its fuse run),
        then .done. Nothing for a run outside a workspace's runs/."""
        if run_store.kind_of(self.output_dir) != "segment":
            return
        upstream = os.path.dirname(os.path.abspath(self.zarr_path or ""))
        if run_store.kind_of(upstream) != "fuse" or not run_store.is_done(upstream):
            raise RuntimeError(f"the input {self.zarr_path} is not a published Step1 "
                               f"result (fuse run)")
        project = run_store.project_dir_of(self.output_dir)
        params = {
            "kind": "segment",
            "created_at": self.created_at,
            "summary": str(self._name_method()),
            "method": self.method,
            # (each region's fused path is not a setting: it is read again
            # from the upstream fuse run, so a copied project stays whole)
            "segmentation_config": {k: v for k, v in json.loads(json.dumps(
                self.seg_config, default=str)).items() if k != "region_fused_paths"},
            "param_file": self.param_file or "",
            "parameter_source": self.parameter_source,
            "tiles": ({"layout": "cores", "part_overlap_px": self._part_overlap()}
                      if (self._cores_run() or self._requests_cores_run()) else
                      {"n_rows": self.n_rows, "n_cols": self.n_cols, "overlap_px": self.overlap_px}),
            "input_zarr_path": os.path.abspath(self.zarr_path),
        }
        request = getattr(self, "_regions_request", None) or {}
        if request.get("joint"):
            with open(os.path.join(self.output_dir, "segmentation_meta.json"), encoding="utf-8") as fh:
                layout = json.load(fh)["tile_strategy"]["layout"]
            if layout == "cores":
                params["tiles"] = {"layout": "cores", "part_overlap_px": self._part_overlap()}
            elif layout == "mixed":
                params["tiles"] = {"layout": "mixed", "n_rows": self.n_rows, "n_cols": self.n_cols,
                                   "overlap_px": self.overlap_px, "part_overlap_px": self._part_overlap()}
            else:
                params["tiles"] = {"n_rows": self.n_rows, "n_cols": self.n_cols, "overlap_px": self.overlap_px}
        run_store.write_params(self.output_dir, run_store.to_records(params, project))
        run_store.write_inputs(self.output_dir, upstream)
        if self._stop and len(self.rois or []) > 1:
            raise _ContractStopped()
        run_store.publish(self.output_dir)

    def _make_alias(self, source_path, alias_name):
        if not source_path or not os.path.exists(source_path):
            return ""
        dst = os.path.join(self.output_dir, alias_name)
        if os.path.lexists(dst):
            return self._abs(dst)
        try:
            rel = os.path.relpath(source_path, os.path.dirname(dst))
            os.symlink(rel, dst, target_is_directory=os.path.isdir(source_path))
        except Exception:
            # Windows without the symlink right (the usual case): a junction
            # for a folder, a hard link for a file -- no copy of a large
            # source; a copy only when neither can be made (another drive).
            if not (seg_proc.IS_WINDOWS and _windows_alias(source_path, dst)):
                msg = f"[alias] {alias_name}: no link possible, copying {source_path}"
                print(msg)
                if self._logger:
                    self._logger.info(msg)
                if os.path.isdir(source_path):
                    shutil.copytree(source_path, dst)
                else:
                    shutil.copy2(source_path, dst)
        return self._abs(dst)

    def _write_roi_canonical_aliases(self, roi_meta_all):
        """Expose first ROI result under standard names for legacy readers."""
        if not roi_meta_all:
            return
        first = roi_meta_all[0]
        mask_alias = self._make_alias(first.get("ome_tiff") or first.get("mask_path"), "global_mask.ome.tiff")
        dapi_alias = self._make_alias(first.get("global_dapi") or first.get("dapi_path"), "global_dapi.ome.tiff")
        zarr_alias = self._make_alias(first.get("zarr_path"), "global_mask.zarr")
        if mask_alias:
            first["mask_path"] = mask_alias
            first["ome_tiff"] = mask_alias
        if dapi_alias:
            first["dapi_path"] = dapi_alias
            first["global_dapi"] = dapi_alias
        if zarr_alias:
            first["zarr_path"] = zarr_alias

    def stop(self):
        """Called on the GUI thread: sets flags and sends a signal, never waits.
        The worker thread settles the engine (the client checks the flag every
        0.2 s and ends the process itself)."""
        self._stop = True
        ep = self._engine
        if ep is not None:
            ep.stop()
            proc = ep.proc
            if ep.hello is None and proc is not None and proc.poll() is None:
                # Still loading its model: nothing to lose, and `start()` would
                # otherwise wait for its hello. The read ends at EOF.
                seg_proc.kill_tree_now(proc)

    # ── logging helpers ──────────────────────────────────────────────

    def _setup_logger(self):
        """
        Create a per-run log file:
          <output_dir>/segmentation_<YYYYMMDD_HHMMSS>.log
        Logs to file (DEBUG) and stdout (INFO).
        """
        os.makedirs(self.output_dir, exist_ok=True)
        ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(self.output_dir, f"segmentation_{ts}.log")

        logger = logging.getLogger(f"seg_{ts}")
        logger.setLevel(logging.DEBUG)
        logger.handlers.clear()

        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        fh = logging.FileHandler(log_path, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        logger.addHandler(fh)

        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        ch.setFormatter(fmt)
        logger.addHandler(ch)

        logger.info(f"Log file: {log_path}")
        logger.info(f"zarr: {self.zarr_path}")
        logger.info(f"project output_dir: {self.project_output_dir}")
        logger.info(f"result_id: {self.result_id}")
        logger.info(f"result output_dir: {self.output_dir}")
        logger.info(f"Grid: {self.n_rows}×{self.n_cols}  overlap={self.overlap_px}px")
        logger.info(f"Segmentation config: {self.seg_config}")
        logger.info(f"[Step2] segmentation method={self.seg_config.get('method')}")
        logger.info(f"[Step2] input_type={self.seg_config.get('input_type')}")
        if getattr(self, "_channel_store", None) is not None:
            self._channel_store.logger = logger
        return logger, log_path

    @staticmethod
    def _mem_snapshot():
        """Return a formatted string with current RAM and VRAM usage."""
        parts = []
        try:
            import psutil
            m   = psutil.virtual_memory()
            used = (m.total - m.available) / 1e9
            tot  = m.total / 1e9
            parts.append(f"RAM {used:.1f}/{tot:.1f}GB ({m.percent:.0f}%)")
        except ImportError:
            parts.append("RAM (psutil not installed)")

        try:
            # only when torch is already loaded (backlog 20): importing it here,
            # for a CUDA figure the Mac never has, cost 0.5-0.8 s at a run's start
            import sys
            torch = sys.modules.get("torch")
            if torch is not None and torch.cuda.is_available():
                for i in range(torch.cuda.device_count()):
                    alloc  = torch.cuda.memory_allocated(i)  / 1e9
                    reserv = torch.cuda.memory_reserved(i)   / 1e9
                    total  = torch.cuda.get_device_properties(i).total_memory / 1e9
                    parts.append(
                        f"GPU{i} alloc={alloc:.1f}GB "
                        f"reserved={reserv:.1f}GB "
                        f"total={total:.1f}GB"
                    )
        except Exception:
            pass

        return "  |  ".join(parts)

    @staticmethod
    def _format_bytes(n_bytes):
        if n_bytes is None:
            return "N/A"
        try:
            value = float(n_bytes)
        except Exception:
            return "N/A"
        if value <= 0:
            return "N/A"
        units = ("B", "KB", "MB", "GB", "TB")
        idx = 0
        while value >= 1024 and idx < len(units) - 1:
            value /= 1024.0
            idx += 1
        return f"{value:.2f} {units[idx]}"

    @staticmethod
    def _format_duration(seconds):
        try:
            seconds = float(seconds)
        except Exception:
            return "N/A"
        if seconds < 0:
            return "N/A"
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = seconds - h * 3600 - m * 60
        if h:
            return f"{h}h {m:02d}m {s:04.1f}s"
        if m:
            return f"{m}m {s:04.1f}s"
        return f"{s:.1f}s"

    def _uses_torch_backend(self):
        return self.method in (
            CELLPOSE_WHOLECELL_FUSION,
            CELLPOSE_NUCLEI_DAPI,
            CELLPOSE_NUCLEI_EXPANSION,
        )

    @staticmethod
    def _empty_torch_cache_if_available():
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    def _current_process_ram_bytes(self):
        """Return RSS for this process plus live child processes."""
        try:
            import psutil
            proc = psutil.Process(os.getpid())
            rss = proc.memory_info().rss
            for child in proc.children(recursive=True):
                try:
                    rss += child.memory_info().rss
                except Exception:
                    pass
            return int(rss)
        except Exception:
            return 0

    def _current_vram_bytes(self):
        """Return best-effort VRAM currently used by this run's process tree."""
        max_bytes = 0
        try:
            import torch
            if torch.cuda.is_available():
                current_total = 0
                peak_total = 0
                for i in range(torch.cuda.device_count()):
                    current_total += int(torch.cuda.memory_reserved(i))
                    peak_total += int(torch.cuda.max_memory_reserved(i))
                max_bytes = max(max_bytes, current_total, peak_total)
        except Exception:
            pass

        try:
            import psutil
            pids = {os.getpid()}
            pids.update(child.pid for child in psutil.Process(os.getpid()).children(recursive=True))
            cmd = [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ]
            out = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
                check=False,
            )
            total_mb = 0
            for line in (out.stdout or "").splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 2:
                    continue
                try:
                    pid = int(parts[0])
                    used_mb = float(parts[1])
                except Exception:
                    continue
                if pid in pids:
                    total_mb += used_mb
            if total_mb > 0:
                max_bytes = max(max_bytes, int(total_mb * 1024 * 1024))
        except Exception:
            pass
        return int(max_bytes)

    def _sample_runtime_resources(self):
        ram = self._current_process_ram_bytes()
        vram = self._current_vram_bytes()
        if ram > self._peak_ram_bytes:
            self._peak_ram_bytes = ram
        if vram > self._peak_vram_bytes:
            self._peak_vram_bytes = vram
        now = time.time()
        elapsed = 0.0
        if self._run_started_at is not None:
            elapsed = max(0.0, now - self._run_started_at)
        sample = {
            "timestamp": datetime.fromtimestamp(now).isoformat(),
            "elapsed_seconds": elapsed,
            "ram_bytes": int(ram),
            "ram": self._format_bytes(ram),
            "peak_ram_bytes": int(self._peak_ram_bytes),
            "peak_ram": self._format_bytes(self._peak_ram_bytes),
            "vram_bytes": int(vram),
            "vram": self._format_bytes(vram),
            "peak_vram_bytes": int(self._peak_vram_bytes),
            "peak_vram": self._format_bytes(self._peak_vram_bytes),
        }
        if self._runtime_monitor is not None:
            try:
                self._runtime_monitor.set_stage(self._runtime_stage)
                resource_sample = self._runtime_monitor.sample(stage=self._runtime_stage)
                sample.update(resource_sample)
            except Exception as exc:
                if self._logger:
                    self._logger.debug("Runtime resource monitor sample failed: %s", exc)
        self._write_runtime_sample(sample)
        return sample

    def _write_runtime_sample(self, sample):
        if not self._resource_samples_path:
            return
        try:
            os.makedirs(os.path.dirname(self._resource_samples_path), exist_ok=True)
            fieldnames = [
                "timestamp",
                "elapsed_seconds",
                "ram_bytes",
                "ram",
                "peak_ram_bytes",
                "peak_ram",
                "vram_bytes",
                "vram",
                "peak_vram_bytes",
                "peak_vram",
                "backend",
                "stage",
                "cpu_percent",
                "ram_used_gb",
                "ram_total_gb",
                "gpu_available",
                "gpu_name",
                "gpu_utilization_percent",
                "gpu_memory_used_mb",
                "gpu_memory_total_mb",
                "gpu_temperature",
                "backend_runtime_device",
                "likely_gpu_inference",
                "likely_cpu_fallback",
                "likely_io_bottleneck",
                "likely_merge_bottleneck",
            ]
            write_header = (
                not self._resource_sample_header_written
                or not os.path.exists(self._resource_samples_path)
                or os.path.getsize(self._resource_samples_path) == 0
            )
            with open(self._resource_samples_path, "a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                if write_header:
                    writer.writeheader()
                    self._resource_sample_header_written = True
                writer.writerow({key: sample.get(key) for key in fieldnames})
                f.flush()
                os.fsync(f.fileno())
        except Exception as exc:
            if self._logger:
                self._logger.debug("Failed to write resource sample: %s", exc)

        if self._runtime_partial_path:
            try:
                os.makedirs(os.path.dirname(self._runtime_partial_path), exist_ok=True)
                partial = {
                    "status": "running",
                    "method": self.method,
                    "run_id": self.result_id,
                    "output_dir": self._abs(self.output_dir),
                    "resource_samples_csv": self._abs(self._resource_samples_path),
                    "last_sample": sample,
                    "elapsed_seconds": sample.get("elapsed_seconds", 0.0),
                    "elapsed": self._format_duration(sample.get("elapsed_seconds", 0.0)),
                    "peak_ram_bytes": int(self._peak_ram_bytes),
                    "peak_ram": self._format_bytes(self._peak_ram_bytes),
                    "peak_vram_bytes": int(self._peak_vram_bytes),
                    "peak_vram": self._format_bytes(self._peak_vram_bytes),
                    "runtime_diagnosis": self._runtime_monitor.diagnose() if self._runtime_monitor is not None else {},
                    "updated_at": datetime.now().isoformat(),
                }
                tmp_path = self._runtime_partial_path + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(partial, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, self._runtime_partial_path)
            except Exception as exc:
                if self._logger:
                    self._logger.debug("Failed to write runtime partial: %s", exc)

    def _start_runtime_monitor(self, interval_s=2):
        """Start a daemon sampler for elapsed time plus peak RAM/VRAM."""
        self._run_started_at = time.time()
        self._run_finished_at = None
        self._peak_ram_bytes = 0
        self._peak_vram_bytes = 0
        self._runtime_summary = {}
        self._runtime_monitor = None
        self._runtime_stage = "startup"
        # Known before the first sample: a recovery run segments nothing; an
        # engine run's device is unknown until its process reports it.
        if self.recovery_npy_dir is not None:
            context = {"recovery": True}
        elif self._runs_on_engine():
            context = {"engine_pending": True}
        else:
            context = None
        self._runtime_monitor = RuntimeResourceMonitor(
            backend=self.method,
            logger=self._logger,
            backend_obj=context,
            seg_config=self.seg_config,
        )
        self._runtime_monitor.set_stage(self._runtime_stage)
        self._resource_samples_path = os.path.join(self.output_dir, "resource_samples.csv")
        self._runtime_partial_path = os.path.join(self.output_dir, "runtime_partial.json")
        self._resource_sample_header_written = False
        try:
            import torch
            if torch.cuda.is_available():
                for i in range(torch.cuda.device_count()):
                    torch.cuda.reset_peak_memory_stats(i)
        except Exception:
            pass
        self._mem_log_active = True
        self._sample_runtime_resources()
        if self._logger:
            self._logger.info("resource_samples.csv -> %s", self._resource_samples_path)
            self._logger.info("runtime_partial.json -> %s", self._runtime_partial_path)

        def _loop():
            while self._mem_log_active and not self._stop:
                self._sample_runtime_resources()
                if self._logger:
                    self._logger.debug(f"[MEM] {self._mem_snapshot()}")
                time.sleep(interval_s)

        t = threading.Thread(target=_loop, daemon=True)
        t.start()
        self._mem_timer = t

    def _finish_runtime_monitor(self):
        self._sample_runtime_resources()
        self._mem_log_active = False
        self._run_finished_at = time.time()
        elapsed = 0.0
        if self._run_started_at is not None:
            elapsed = max(0.0, self._run_finished_at - self._run_started_at)
        runtime_diagnosis = self._runtime_monitor.diagnose() if self._runtime_monitor is not None else {}
        self._runtime_summary = {
            "elapsed_seconds": elapsed,
            "elapsed": self._format_duration(elapsed),
            "peak_ram_bytes": int(self._peak_ram_bytes),
            "peak_ram": self._format_bytes(self._peak_ram_bytes),
            "peak_vram_bytes": int(self._peak_vram_bytes),
            "peak_vram": self._format_bytes(self._peak_vram_bytes),
            "resource_samples_csv": self._abs(self._resource_samples_path) if self._resource_samples_path else "",
            "runtime_partial_json": self._abs(self._runtime_partial_path) if self._runtime_partial_path else "",
            "runtime_diagnosis": runtime_diagnosis,
        }
        if self._runtime_partial_path:
            try:
                os.makedirs(os.path.dirname(self._runtime_partial_path), exist_ok=True)
                final_partial = dict(self._runtime_summary)
                final_partial.update({
                    "status": "finished",
                    "method": self.method,
                    "run_id": self.result_id,
                    "output_dir": self._abs(self.output_dir),
                    "updated_at": datetime.now().isoformat(),
                })
                tmp_path = self._runtime_partial_path + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(final_partial, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, self._runtime_partial_path)
            except Exception as exc:
                if self._logger:
                    self._logger.debug("Failed to finalize runtime partial: %s", exc)
        if self._logger:
            self._logger.info(
                "[Step2 runtime] elapsed=%s  peak_RAM=%s  peak_VRAM=%s  samples=%s",
                self._runtime_summary["elapsed"],
                self._runtime_summary["peak_ram"],
                self._runtime_summary["peak_vram"],
                self._runtime_summary["resource_samples_csv"],
            )
        print(
            "[Step2 runtime] "
            f"elapsed={self._runtime_summary['elapsed']}  "
            f"peak_RAM={self._runtime_summary['peak_ram']}  "
            f"peak_VRAM={self._runtime_summary['peak_vram']}  "
            f"samples={self._runtime_summary['resource_samples_csv']}"
        )
        try:
            if getattr(self, "step2_profiler", None) is not None:
                self.step2_profiler.set_runtime_diagnosis(runtime_diagnosis)
        except Exception:
            pass
        return dict(self._runtime_summary)

    def _set_runtime_stage(self, stage):
        self._runtime_stage = str(stage or "unknown")
        try:
            if self._runtime_monitor is not None:
                self._runtime_monitor.set_stage(self._runtime_stage)
        except Exception:
            pass

    def runtime_summary(self):
        return dict(self._runtime_summary or {})

    def _profile_summary(self, summary):
        if not summary:
            return
        try:
            msg = (
                "[Step2Profile] "
                f"total={summary.get('total_runtime', 0.0):.1f}s "
                f"bottleneck={summary.get('suspected_bottleneck') or 'unknown'} "
                f"slowest_tile={summary.get('slowest_tile')}"
            )
            print(msg)
            if self._logger:
                self._logger.info(msg)
                if summary.get("summary_path"):
                    self._logger.info("[Step2Profile] summary -> %s", summary.get("summary_path"))
        except Exception:
            pass

    def _profile_tile_line(self, tile_id, n_tiles, stage_seconds, labels_count, tile_shape):
        try:
            if not getattr(self.step2_profiler, "enabled", False):
                return
            profile_tile_id = stage_seconds.pop("_profile_tile_id", None)
            if profile_tile_id is not None:
                profiled = self.step2_profiler._tile_stage_totals.get(str(profile_tile_id), {}) or {}
                if profiled:
                    stage_seconds = {key: float(value or 0.0) for key, value in profiled.items()}
            total = sum(float(v or 0.0) for v in stage_seconds.values())
            mem = self.step2_profiler.snapshot_memory() or {}
            msg = (
                f"[Step2Profile] tile={int(tile_id) + 1}/{n_tiles} "
                f"read={stage_seconds.get('read_tile', 0.0):.1f}s "
                f"prep={stage_seconds.get('preprocess', 0.0):.1f}s "
                f"infer={stage_seconds.get('model_inference', 0.0):.1f}s "
                f"post={stage_seconds.get('postprocess', 0.0):.1f}s "
                f"merge={stage_seconds.get('merge_or_write', 0.0):.1f}s "
                f"total={total:.1f}s labels={int(labels_count or 0)} "
                f"shape={tuple(tile_shape or ())} rss={mem.get('rss_mb', 0.0):.0f}MB"
            )
            print(msg)
            if self._logger:
                self._logger.info(msg)
        except Exception:
            pass

    def _read_dapi_from_zarr(self, z, y0, y1, x0, x1):
        """
        Read the nucleus (DAPI) channel directly from fused zarr channel index 1.
        fused zarr shape: (H, W, 2)  ch0=cyto  ch1=nucleus(DAPI)  dtype=uint16
        Returns uint16 ndarray (H, W).
        """
        source = getattr(z, "store", None)
        source_path = getattr(source, "path", None) or getattr(source, "dir_path", None)
        if source_path and getattr(self, "_channel_store", None) is not None:
            return self._channel_store.read_dapi(source_path, y0, y1, x0, x1)
        return np.array(z[y0:y1, x0:x1, 1])

    def _build_step2_tiles(self, full_h, full_w, out_prefix=""):
        scheduler = TileScheduler(
            full_h=full_h,
            full_w=full_w,
            n_rows=self.n_rows,
            n_cols=self.n_cols,
            overlap_px=self.overlap_px,
            out_prefix=out_prefix,
        )
        return scheduler.tile_h, scheduler.tile_w, list(scheduler.iter_tiles())

    def _record_tile_strategy(self, full_h, full_w, channel_count=1):
        suggested = suggest_tile_strategy(
            full_h,
            full_w,
            self.method,
            vram_gb=self._available_vram_gb(),
            channel_count=channel_count,
            target_tile_mpx=self.seg_config.get("target_tile_mpx"),
        )
        actual_tile_h = -(-int(full_h) // int(self.n_rows))
        actual_tile_w = -(-int(full_w) // int(self.n_cols))
        mode = str(self.seg_config.get("tile_strategy_mode") or "manual")
        info = {
            "tile_strategy_mode": mode,
            "suggested_tile_h": int(suggested["tile_h"]),
            "suggested_tile_w": int(suggested["tile_w"]),
            "suggested_n_rows": int(suggested["n_rows"]),
            "suggested_n_cols": int(suggested["n_cols"]),
            "suggested_overlap": int(suggested["overlap"]),
            "actual_tile_h": int(actual_tile_h),
            "actual_tile_w": int(actual_tile_w),
            "estimated_tile_mpx": float(actual_tile_h * actual_tile_w / 1e6),
            "estimated_vram_usage": float(suggested.get("estimated_vram_usage") or 0.0),
        }
        self._tile_strategy_info = info
        msg = (
            "[TileStrategy] "
            f"backend={self.method} suggested={suggested['n_rows']}x{suggested['n_cols']} "
            f"(~{suggested['estimated_tile_mpx']:.0f}MP/tile) "
            f"actual={self.n_rows}x{self.n_cols}"
        )
        print(msg)
        if self._logger:
            self._logger.info(msg)
        return info

    def _record_tile_grid_metrics(self, tiles, full_h, full_w, scheduler=None):
        metrics = scheduler.metrics() if scheduler is not None else compute_tile_grid_metrics(tiles, full_h, full_w)
        self._tile_strategy_info.update({
            "tile_grid_metrics": metrics,
            "duplicate_factor": metrics["duplicate_factor"],
            "read_mpx_total": metrics["read_mpx_total"],
            "own_mpx_total": metrics["own_mpx_total"],
        })
        messages = [
            (
                "[TileMetrics] "
                f"grid={metrics['n_rows']}x{metrics['n_cols']} "
                f"tiles={metrics['n_tiles']} overlap={metrics['overlap']}"
            ),
            (
                "[TileMetrics] "
                f"own={metrics['own_mpx_total']:.3f}MP "
                f"read={metrics['read_mpx_total']:.3f}MP "
                f"duplicate_factor={metrics['duplicate_factor']:.3f}"
            ),
            (
                "[TileMetrics] "
                f"mean_read={metrics['mean_read_mpx']:.3f}MP "
                f"max_read={metrics['max_read_mpx']:.3f}MP"
            ),
        ]
        for msg in messages:
            print(msg)
            if self._logger:
                self._logger.info(msg)
        try:
            self.step2_profiler.log_tile_stage(
                None,
                "tile_grid_metrics",
                0.0,
                **metrics,
            )
        except Exception:
            pass
        return metrics

    @staticmethod
    def _close_tile_scheduler(scheduler):
        try:
            if scheduler is not None:
                scheduler.close()
        except Exception:
            pass

    def _close_active_tile_scheduler(self):
        """Close the scheduler a tile loop left open (an exception, a
        return): its prefetch reads are settled before the run answers
        (Step2 prefetch cleanup plan §1.2). Idempotent."""
        scheduler = self.__dict__.get("_active_tile_scheduler")
        self._active_tile_scheduler = None
        self._close_tile_scheduler(scheduler)

    def _merge_policy_shadow_compare(
        self,
        scheduler,
        local_mask,
        legacy_remapped,
        legacy_keep_labels,
        global_id_offset_before,
        tile,
        profile_tile_id,
        logger,
    ):
        if scheduler is None or not self._config_bool("enable_merge_policy_shadow_compare", True):
            return True
        try:
            policy = scheduler.merge_policy
            policy_keep_labels = policy.filter_owned_labels(local_mask, tile)
            policy_remapped, policy_offset_after, policy_meta = policy.relabel_owned_region(
                local_mask,
                policy_keep_labels,
                global_id_offset_before,
            )
            if legacy_remapped is None:
                legacy_remapped = np.zeros_like(policy_remapped, dtype=np.uint32)
            legacy_own = policy.crop_valid_region(legacy_remapped, tile, copy=True)
            policy_own = policy.crop_valid_region(policy_remapped, tile, copy=True)
            labels_equal = list(legacy_keep_labels or []) == list(policy_keep_labels or [])
            count_equal = len(legacy_keep_labels or []) == len(policy_keep_labels or [])
            max_equal = int(legacy_own.max()) == int(policy_own.max())
            shape_equal = tuple(legacy_own.shape) == tuple(policy_own.shape)
            array_equal = np.array_equal(legacy_own, policy_own)
            equal = bool(labels_equal and count_equal and max_equal and shape_equal and array_equal)
            self._merge_shadow_compare_count += 1
            if not equal:
                self._merge_shadow_mismatch_count += 1
                debug_dir = os.path.join(self.output_dir, "debug_merge_compare")
                os.makedirs(debug_dir, exist_ok=True)
                safe_tile = str(profile_tile_id).replace(os.sep, "_").replace(":", "_")
                np.save(os.path.join(debug_dir, f"tile_{safe_tile}_legacy_own.npy"), legacy_own)
                np.save(os.path.join(debug_dir, f"tile_{safe_tile}_policy_own.npy"), policy_own)
                np.save(os.path.join(debug_dir, f"tile_{safe_tile}_local_mask.npy"), np.asarray(local_mask))
                msg = (
                    f"[MergePolicy] mismatch tile={profile_tile_id} "
                    f"legacy_labels={list(legacy_keep_labels or [])} "
                    f"policy_labels={list(policy_keep_labels or [])}"
                )
                print(msg)
                if logger:
                    logger.warning(msg)
            else:
                msg = f"[MergePolicy] tile={profile_tile_id} equal=True"
                if logger:
                    logger.info(msg)
            self.step2_profiler.log_tile_stage(
                profile_tile_id,
                "merge_policy_shadow_compare",
                0.0,
                merge_shadow_equal=1 if equal else 0,
                merge_shadow_mismatch_count=int(self._merge_shadow_mismatch_count),
                policy_global_id_offset_after=int(policy_offset_after),
                policy_labels_count=int(policy_meta.get("n_raw", 0)),
                policy_kept_labels_count=int(policy_meta.get("n_kept", 0)),
            )
            return equal
        except Exception:
            if logger:
                logger.warning("[MergePolicy] shadow compare failed:\n%s", traceback.format_exc())
            return False

    def _step2_engine_meta(self):
        cache = {}
        try:
            cache = self._channel_store.snapshot_metrics() if self._channel_store is not None else {}
        except Exception:
            cache = {}
        skip = {}
        plan = self.seg_config.get("skip_tiles")
        if plan:
            # Block S2T: which tiles this run left out, and why
            skip = {"skip_tiles": {
                "requested": dict(plan),
                "skipped": sorted(getattr(self, "_skipped_tiles", []) or []),
                "skipped_without_tissue": sorted(set(getattr(self, "_skipped_tiles", []) or [])
                                                 - {int(e["tile"]) for e in
                                                    plan.get("user_forced") or []}),
                "skipped_by_user_with_tissue": list(plan.get("user_forced") or []),
            }}
        R = getattr(self, "_regions", None)
        if self._cores_run():
            # docs/v17_step2_core_by_core_plan.md §3.5: one unit per core, no grid
            if plan:
                skip = {"skip_tiles": {"requested": dict(plan), "ignored": "the run follows cores"}}
            skip["regions"] = {"identity": R["identity"], "source": R.get("source", "contract"),
                               "selection_mode": R.get("selection_mode", "ticked")}
            return {
                "layout": "cores",
                "units": {k or "whole_image": v for k, v in (getattr(self, "_units_meta", {}) or {}).items()},
                "tile_strategy": "not used (cores run)",
                **skip,
                "channel_cache": cache,
                "merge_policy": {
                    "shadow_compare_enabled": False,
                    "primary_enabled": self._config_bool("enable_merge_policy_primary", False),
                    "shadow_compare_count": int(self._merge_shadow_compare_count),
                    "shadow_mismatch_count": int(self._merge_shadow_mismatch_count),
                },
            }
        if R is not None:                            # F4-3: what the Regions result left out
            skip["regions"] = {"identity": R["identity"], "source": R.get("source", "contract"),
                               "selection_mode": R.get("selection_mode", "ticked"),
                               "skipped_tiles_without_selected_cores":
                                   {k or "whole_image": sorted(v) for k, v in self._regions_skipped.items()}}
        return {
            **dict(self._tile_strategy_info or {}),
            **skip,
            "channel_cache": cache,
            "merge_policy": {
                "shadow_compare_enabled": False,
                "primary_enabled": self._config_bool("enable_merge_policy_primary", False),
                "shadow_compare_count": int(self._merge_shadow_compare_count),
                "shadow_mismatch_count": int(self._merge_shadow_mismatch_count),
            },
        }

    def _record_engine_metrics(self):
        try:
            metrics = self._channel_store.snapshot_metrics() if self._channel_store is not None else {}
            if metrics:
                self.step2_profiler.log_tile_stage(None, "cache_lookup", 0.0, **metrics)
                msg = (
                    "[Step2Engine] "
                    f"cache_hit={metrics.get('cache_hit', 0)} "
                    f"cache_miss={metrics.get('cache_miss', 0)} "
                    f"cache_bytes={metrics.get('cache_bytes', 0)}"
                )
                print(msg)
                if self._logger:
                    self._logger.info(msg)
        except Exception:
            pass

    @staticmethod
    def _prof_metrics(base):
        metrics = dict(base or {})
        metrics.pop("tile_id", None)
        metrics.pop("stage", None)
        metrics.pop("seconds", None)
        return metrics

    @staticmethod
    def _available_vram_gb():
        try:
            import torch
            if torch.cuda.is_available():
                return torch.cuda.get_device_properties(0).total_memory / (1024.0 ** 3)
        except Exception:
            pass
        return None

    def _prefetch_enabled(self):
        if self.recovery_npy_dir is not None:
            return False
        return self._config_bool("enable_tile_prefetch", True)

    def _tile_skip_set(self):
        """Block S2T: the tiles this run does not segment, from the page's
        plan in ``seg_config["skip_tiles"]`` -- the tiles without tissue the
        page proposed, minus those the user kept, plus those the user chose
        to skip although they hold tissue (confirmed in a dialog). No plan:
        an empty set and nothing new runs. A plan made for another grid or
        overlap, or for a run of several ROIs, is refused (it would skip the
        wrong parts of the image). Recovery mode never skips."""
        if getattr(self, "_skip_cache", None) is not None:
            return self._skip_cache
        if len(self.rois or []) > 1 and self.seg_config.get("skip_tiles"):
            raise RuntimeError("Tile skipping is unavailable for multiple ROIs. Untick Skip tiles without tissue to run all ROIs.")
        if self._cores_run() or self._requests_cores_run():
            # a cores run has no grid: the cores decide what runs; a plan given
            # anyway is recorded as ignored (docs/v17_step2_core_by_core_plan.md §3.4)
            self._skip_ignored = bool(self.seg_config.get("skip_tiles"))
            self._skip_cache = frozenset()
            return self._skip_cache
        plan = self.seg_config.get("skip_tiles")
        if not plan:
            self._skip_cache = frozenset()
            return self._skip_cache
        if not isinstance(plan, dict):
            raise RuntimeError("skip_tiles: not a plan")
        grid = [int(v) for v in plan.get("grid") or []]
        if grid != [int(self.n_rows), int(self.n_cols)] or \
                int(plan.get("overlap", -1)) != int(self.overlap_px):
            raise RuntimeError(
                f"the tile skip plan was made for a {grid} grid with overlap "
                f"{plan.get('overlap')}, this run is {self.n_rows}x{self.n_cols} with "
                f"overlap {self.overlap_px}; choose the tiles again")
        n = int(self.n_rows) * int(self.n_cols)
        auto = {int(i) for i in plan.get("auto") or []}
        kept = {int(i) for i in plan.get("user_kept") or []}
        forced = {int(e["tile"]) for e in plan.get("user_forced") or []}
        skip = (auto - kept) | forced
        if any(not 0 <= i < n for i in skip):
            raise RuntimeError(f"skip_tiles names a tile outside the {n}-tile grid")
        if self.recovery_npy_dir is not None:
            skip = set()
        self._skip_cache = frozenset(skip)
        self._skipped_tiles = []
        return self._skip_cache

    def _skip_tile(self, i, n_tiles, profile_tile_id, stage_seconds, tile_shape, regions_prefix=None,
                   collect=True):
        """A tile of the skip plan: no engine, no labels, no paste -- like a
        tile the engine found empty. Its DAPI is written apart
        (`_fill_skipped_dapi`)."""
        self.step2_profiler.record_tile_metadata(profile_tile_id, labels_count=0, skipped=True)
        stage_seconds["_profile_tile_id"] = profile_tile_id
        self._profile_tile_line(i, n_tiles, stage_seconds, 0, tile_shape)
        if regions_prefix is not None:           # F4-3: no selected core here (counted apart)
            self._regions_skipped[regions_prefix].append(int(i))
        else:
            self._skipped_tiles.append(int(i))
        self.tile_skipped.emit(i, n_tiles)
        if collect:
            gc.collect()

    def _skip_ahead(self, tiles, skip_all, n_tiles, profile_base, regions_prefix):
        """Backlog 20: every tile the run skips (the skip plan's, and the
        tiles without a selected TMA core) is recorded and told to the page
        at once, before the first tile to segment -- nothing is read for
        them here and the loop starts on the first tile that runs. The
        order of the records is the tiles' order, as before."""
        for i in sorted(skip_all):
            t = tiles[i]
            base = profile_base(t)
            self.step2_profiler.record_tile_metadata(t.tile_id, row=t.row, col=t.col, **base)
            ry0, ry1, rx0, rx1 = t.read_bbox
            self._skip_tile(i, n_tiles, t.tile_id, {"read_tile": 0.0}, (ry1 - ry0, rx1 - rx0),
                            regions_prefix=regions_prefix if i not in self._tile_skip_set() else None,
                            collect=False)

    def _fill_skipped_dapi(self, zarr_path, z, tiles, skip_all, dapi_mmap, log):
        """The skipped tiles' own DAPI, written after the segmented tiles
        (backlog 20) with the read a skipped tile always made
        (`_prepare_tile_payload(skip=True)`): the global DAPI has no hole
        and the same bytes as before. Stops at a Stop."""
        if not skip_all:
            return
        t0 = time.perf_counter()
        for i in sorted(skip_all):
            if self._stop:
                return
            t = tiles[i]
            oy0, oy1, ox0, ox1 = t.own_bbox
            payload = self._prepare_tile_payload(zarr_path, z, t, skip=True)
            dapi_mmap[oy0:oy1, ox0:ox1] = payload["dapi_own"][:oy1 - oy0, :ox1 - ox0]
        log.info(f"[Step2] DAPI of {len(skip_all)} skipped tile(s) written "
                 f"({(time.perf_counter() - t0) * 1000:.0f} ms)")

    def _timing(self, what, once=False):
        """Backlog 20: one line "[Step2 timing] <what>: N ms after Run" on
        the console and in the run log -- from the page's Run click
        (`run_clicked_at`, set by the page) or, without it, from the
        worker's start. `once`: only the first time for this `what`."""
        if once:
            seen = self.__dict__.setdefault("_timed", set())
            if what in seen:
                return
            seen.add(what)
        now = time.perf_counter()
        t0 = getattr(self, "run_clicked_at", None)
        if t0 is None:
            t0 = self.__dict__.setdefault("_worker_started_at", now)
        msg = f"[Step2 timing] {what}: {(now - t0) * 1000:.0f} ms after Run"
        print(msg, flush=True)
        log = getattr(self, "_logger", None)
        if log is not None:
            log.info(msg)

    def _prepare_tile_payload(self, zarr_path, z, tile,
                              dapi_mmap=None, profile_tile_base=None, skip=False):
        if skip:
            # Block S2T: a skipped tile still reads its own DAPI (the global
            # DAPI output has no hole); nothing else.
            oy0, oy1, ox0, ox1 = tile.own_bbox if hasattr(tile, "own_bbox") else tile['own']
            if getattr(self, "_channel_store", None) is not None:
                dapi_own = self._channel_store.read_dapi(zarr_path, oy0, oy1, ox0, ox1)
            else:
                dapi_own = self._read_dapi_from_zarr(z, oy0, oy1, ox0, ox1)
            return {"skipped": True, "tile_data": None, "dapi_own": dapi_own}
        if hasattr(tile, "read_bbox"):
            ry0, ry1, rx0, rx1 = tile.read_bbox
            oy0, oy1, ox0, ox1 = tile.own_bbox
        else:
            ry0, ry1, rx0, rx1 = tile['read']
            oy0, oy1, ox0, ox1 = tile['own']
        own_h = oy1 - oy0
        own_w = ox1 - ox0
        profile_tile_base = profile_tile_base or {}
        cache_ctx = self.step2_profiler.time_stage("cache_lookup", **profile_tile_base) if profile_tile_base else nullcontext()
        with cache_ctx:
            if getattr(self, "_channel_store", None) is not None:
                tile_data = self._channel_store.read_fused(zarr_path, ry0, ry1, rx0, rx1)
                dapi_own = self._channel_store.read_dapi(zarr_path, oy0, oy1, ox0, ox1)
            else:
                tile_data = np.array(z[ry0:ry1, rx0:rx1, :])
                dapi_own = self._read_dapi_from_zarr(z, oy0, oy1, ox0, ox1)
        if dapi_mmap is not None:
            dapi_mmap[oy0:oy1, ox0:ox1] = dapi_own[:own_h, :own_w]
        return {
            "tile_data": tile_data,
            "dapi_own": dapi_own,
        }

    def _runs_on_engine(self):
        """Block M: the eight Cellpose / StarDist / Mesmer methods always run
        in the engine process -- a Step1 hand-over, manual parameters or an
        old params file alike; a recovery run segments nothing."""
        return self.method in METHOD_ENGINE and self.recovery_npy_dir is None

    def _wants_gpu(self):
        """Step2's Use GPU: False runs the engine on the CPU."""
        return str(self.seg_config.get("use_gpu", True)).strip().lower() not in {
            "0", "false", "no", "off", "cpu"}

    def _engine_params(self):
        """What the engine receives for one tile: a hand-over's own parameters,
        or -- without one -- the method's parameters from Step1's table
        (`segmentation_param_schema`) read from the config, plus the method's
        fixed rules. The StarDist model is always the fixed one."""
        if self._contract is not None:
            params = preseg_contract.runner_params(self.seg_config)
        else:
            params = {spec.key: self.seg_config.get(spec.key, spec.default)
                      for spec in param_schema.specs(self.method)}
            params.update(preseg_contract.fixed_rules(self.method))
            params["method"] = self.method
        for spec in param_schema.specs(self.method):
            if spec.fixed:
                params[spec.key] = spec.default
        return params

    def _init_segmentation_backend(self, use_gpu, device):
        method = self.seg_config.get("method", CELLPOSE_WHOLECELL_FUSION)
        if self._runs_on_engine():
            return self._start_contract_engine(method)
        raise ValueError(f"Unknown segmentation method: {method}")

    def _start_contract_engine(self, method):
        """The method's engine, in its own process (Step2 hook-up, step 3;
        block M). A hand-over must name the same engine kind; the rest of the
        Step1 run's identity is recorded, not required (block M)."""
        engine = METHOD_ENGINE[method]
        self._runner_io = os.path.join(self.output_dir, "runner_io")
        os.makedirs(self._runner_io, exist_ok=True)
        ep = EngineProcess(engine, log_path=os.path.join(self.output_dir, f"engine_{engine}.log"),
                           cpu_only=not self._wants_gpu())
        self._engine = ep
        if self._stop:
            raise _ContractStopped()
        try:
            hello = ep.start()
        except (EngineStartError, OSError) as exc:
            if self._stop:
                raise _ContractStopped() from exc
            raise RuntimeError(f"the {engine} engine did not start: {exc}") from exc
        if self._stop:
            raise _ContractStopped()
        got = hello.get("identity") or {}
        want = self._contract["engine_identity"] if self._contract is not None else None
        comparison = None
        if want is not None:
            comparison = seg_engines.compare_identity(want, got)
            if comparison["engine_differs"]:
                raise RuntimeError(
                    f"the Step1 result ran on the {want.get('engine')} engine, "
                    f"not {got.get('engine')}; choose again in Step1")
            if comparison["legacy_identity"]:
                # Block A0.5: recorded only. A pre-v2 identity's other fields
                # (lock_hash, ...) mean something else and are not compared.
                msg = ("[Step2] the Step1 result has a legacy engine identity; "
                       "compared on the engine kind only")
                print(msg)
                if self._logger:
                    self._logger.info(msg)
            elif comparison["differences"]:
                # A behaviour or model difference runs only when the user
                # accepted exactly these differences before the run.
                confirmed = (self._identity_confirmation or {}).get("differences")
                if confirmed != comparison["differences"]:
                    raise RuntimeError(
                        "the engine differs from the Step1 run in "
                        + ", ".join(d[0] for d in comparison["differences"])
                        + " and this was not confirmed before the run; start it again in Step2")
                comparison["user_confirmed"] = dict(self._identity_confirmation)
                msg = ("[Step2] the engine differs from the Step1 run in "
                       + ", ".join(f"{k} ({a!r} -> {b!r})" for k, a, b in comparison["differences"])
                       + "; confirmed by the user")
                print(msg)
                if self._logger:
                    self._logger.warning(msg)
        self._engine_meta = {"engine": engine, "device": hello.get("device"),
                             "use_gpu": self._wants_gpu(), "identity": got,
                             "step1_identity": want, "provenance": hello.get("provenance"),
                             "identity_comparison": comparison}
        if self._logger:
            self._logger.info(f"[Step2] {engine} engine process started, device={hello.get('device')}")
        return {"runner": ep, "device": hello.get("device")}

    def _segment_tile_contract(self, tile_data, backend, profile_tile_id):
        """One read tile through the engine process: the input built as Step1
        builds it (plan 7.11.4), the combination's parameters, the mask Step2
        expects back. A failure raises; a Stop raises _ContractStopped."""
        method = self.method
        ep = backend["runner"]
        tid = "tile_" + re.sub(r"[^A-Za-z0-9_-]", "_", str(profile_tile_id))
        inp = os.path.join(self._runner_io, f"{tid}.input.npy")
        rec_path = os.path.join(self._runner_io, f"{tid}.record.json")
        leftovers = [inp, rec_path] + [os.path.join(self._runner_io, f"{tid}.{k}.npy")
                                       for k in ("cell", "nucleus")]
        try:
            with self.step2_profiler.time_stage("preprocess", tile_id=profile_tile_id, method=method):
                np.save(inp, preseg_input.model_input(preseg_input.INPUT_KIND[method], tile_data))
            self._set_runtime_stage("model_inference")
            with self.step2_profiler.time_stage("model_inference", tile_id=profile_tile_id, method=method):
                states = ep.run([{"task_id": tid, "input": inp, "out_dir": self._runner_io,
                                  "params": self._engine_params()}])
            state = states[tid]
            detail = ep.states[tid]["detail"]
            if state == runner_protocol.CANCELLED:
                raise _ContractStopped()
            if state != runner_protocol.OK:
                raise RuntimeError(f"the engine failed on {tid}: {detail}")
            with open(detail, encoding="utf-8") as f:
                rec = json.load(f)
            masks = {k: (np.load(rec[k]["path"]) if (rec.get(k) or {}).get("status") == runner_protocol.OK
                         else None) for k in ("cell", "nucleus")}
        finally:
            for path in leftovers:
                try:
                    os.remove(path)
                except OSError:
                    pass
        primary = "cell" if "cell" in METHOD_OUTPUTS[method] else "nucleus"
        if masks[primary] is None:
            raise RuntimeError(f"the engine returned no {primary} mask for {tid}")
        mask = masks[primary].astype(np.uint32, copy=False)
        if method in self.SECONDARY_NUCLEI_METHODS:
            # Block N2: the nuclei come back too, each paired to the ONE cell
            # holding all of it (dropped otherwise), numbered 1..K.
            raw = masks.get("nucleus")
            if raw is None:
                raise RuntimeError(f"the engine returned no nucleus mask for {tid}")
            raw = raw.astype(np.uint32, copy=False)
            if method in self.CELLS_NEED_NUCLEUS:
                # plan §13: cells and nuclei made one (union / shared out /
                # nucleus-born cells; cells without a nucleus dropped); its
                # events are counted by centroid like the dropped nuclei
                split = bool(self._engine_params().get("split_cells_by_nuclei", True))
                combined = nuclei_pairing.combine_cells_and_nuclei(mask, raw, split=split)
                return {"mask": combined["cells"], "nuclei": combined["nuclei"],
                        "nuclei_cell": combined["nucleus_cell"], "nuclei_raw": raw,
                        "nuclei_dropped": dict(combined["objects"])}
            else:
                kept, nucleus_cell, counts, dropped = nuclei_pairing.pair_nuclei(mask, raw)
            return {"mask": mask, "nuclei": kept, "nuclei_cell": nucleus_cell,
                    "nuclei_raw": raw, "nuclei_dropped": dropped}
        return mask

    def _close_contract_engine(self):
        """Worker thread, at the end of every run: no engine process and no
        runner files are left behind."""
        ep, self._engine = self._engine, None
        if ep is not None:
            try:
                if ep.proc is not None and ep.proc.poll() is None and not self._stop:
                    ep.close()
                else:
                    ep.terminate()
            except Exception:  # noqa: BLE001 -- the process group is ended either way
                ep.terminate()
        if self._runner_io:
            shutil.rmtree(self._runner_io, ignore_errors=True)

    def _segment_tile(self, tile_data, backend, profile_tile_id=None):
        """One read tile through the engine process: a uint32 label mask, or
        the cell + nuclei dict of a method that keeps its nuclei."""
        return self._segment_tile_contract(tile_data, backend, profile_tile_id)

    @staticmethod
    def _write_tile_ometiff(path, arr, description=""):
        """Write a 2-D array as a tiled OME-TIFF (single IFD, LZW, 512×512 tiles)."""
        with tifffile.TiffWriter(path, bigtiff=True) as tif:
            tif.write(
                arr,
                tile=(512, 512),
                compression='lzw',
                photometric='minisblack',
                metadata=None,
                description=description,
            )

    def _segment_one_zarr(self, zarr_path, out_prefix,
                          model, use_gpu, log,
                          poly_fullres=None, bbox=None):
        """
        Segment one zarr file (one ROI or full WSI).

        Per-tile outputs (inside <output_dir>/tile_masks/<out_prefix>/):
          tile_r{r}_c{c}_dapi.ome.tiff      — DAPI uint16 (own region, no overlap)
          tile_r{r}_c{c}_raw_mask.ome.tiff  — raw segmentation mask float32 (own region, no overlap)

        Global outputs:
          global_mask_<out_prefix>.dat       — memmap uint32
          global_mask_<out_prefix>.zarr      — zarr uint32
          global_mask_<out_prefix>.ome.tiff  — merged mask float32 (QuPath-compatible)
          global_dapi_<out_prefix>.ome.tiff  — full-region DAPI uint16 (tiled)

        Returns total cell count.
        """
        with self.step2_profiler.time_stage("load_roi", input_source=self._abs(zarr_path), method=self.method):
            z      = zarr.open(zarr_path, mode='r')
            full_h = z.shape[0]
            full_w = z.shape[1]
        log.info(f"  zarr: {full_h}×{full_w} px")

        strategy_info = self._record_tile_strategy(full_h, full_w, channel_count=2)
        tile_h = -(-full_h // self.n_rows)
        tile_w = -(-full_w // self.n_cols)

        with self.step2_profiler.time_stage("build_tiles", method=self.method, tile_h=tile_h, tile_w=tile_w, overlap=self.overlap_px):
            scheduler = self._make_scheduler(full_h, full_w, out_prefix, bbox=bbox)
            tile_h = scheduler.tile_h
            tile_w = scheduler.tile_w
            tiles = list(scheduler.iter_tiles())
        n_tiles = len(scheduler)
        self._record_tile_grid_metrics(tiles, full_h, full_w, scheduler=scheduler)

        mmap_path = os.path.join(
            self.output_dir, f'global_mask_{out_prefix}.dat'
        )
        mmap = np.memmap(mmap_path, dtype='uint32', mode='w+',
                         shape=(full_h, full_w))
        mmap[:] = 0

        tile_dir = os.path.join(self.output_dir, 'tile_masks', out_prefix)
        os.makedirs(tile_dir, exist_ok=True)

        dapi_mmap_path = os.path.join(
            self.output_dir, f'global_dapi_{out_prefix}.dat'
        )
        dapi_mmap = np.memmap(dapi_mmap_path, dtype='uint16', mode='w+',
                              shape=(full_h, full_w))
        dapi_mmap[:] = 0

        # Block N2: nuclear-guided and the expansions keep their nuclei
        # (paired, own ids, nucleus -> cell table).
        keeps_nuclei = self._keeps_secondary_nuclei()
        nuclei_state = self._nuclei_begin(out_prefix) if keeps_nuclei else None
        regions_judge, regions_skip = self._regions_for(out_prefix, tiles, full_h, full_w,
                                                        bbox=bbox, poly=poly_fullres)
        merger = self._seam_begin(tiles, full_h, full_w, out_prefix, keeps_nuclei, nuclei_state,
                                  zarr_path=zarr_path, judge=regions_judge)
        skip_all = self._tile_skip_set() | regions_skip      # fixed before the prefetcher starts
        seam_record = None
        nuclei_mmap = None
        nuclei_mmap_path = ""
        if keeps_nuclei:
            nuclei_mmap_path = os.path.join(
                self.output_dir, f'global_nuclei_mask_{out_prefix}.dat'
            )
            nuclei_mmap = np.memmap(nuclei_mmap_path, dtype='uint32', mode='w+',
                                    shape=(full_h, full_w))
            nuclei_mmap[:] = 0

        global_id_offset = 0
        tile_stats = []
        prefetcher = None
        self._active_tile_scheduler = scheduler    # closed before the run answers
        scheduler.attach_payload_loader(
            lambda idx, t, profile_tile_base=None: self._prepare_tile_payload(
                zarr_path, z, t, dapi_mmap=None, profile_tile_base=profile_tile_base,
                skip=idx in skip_all,
            ),
            logger=log,
        )
        if self._prefetch_enabled():
            prefetcher = scheduler.attach_prefetcher(
                enabled=True,
                queue_size=int(self.seg_config.get("prefetch_queue_size", 2) or 2),
                logger=log,
                profiler=self.step2_profiler,
                order=[k for k in range(len(tiles)) if k not in skip_all],   # backlog 20
            )
            log.info("[TilePrefetch] enabled queue_size=%s", prefetcher.prefetch_queue_size)

        def _profile_base(tile):
            oy0, oy1, ox0, ox1 = tile.own_bbox
            ry0, ry1, rx0, rx1 = tile.read_bbox
            tile_shape = (ry1 - ry0, rx1 - rx0)
            return {
                "tile_id": tile.tile_id,
                "bbox_global": list(bbox) if bbox else [oy0, oy1, ox0, ox1],
                "bbox_local": [oy0, oy1, ox0, ox1],
                "tile_shape": list(tile_shape),
                "tile_h": int(tile_shape[0]),
                "tile_w": int(tile_shape[1]),
                "overlap": int(self.overlap_px),
                "channels_used": [],
                "method": self.method,
                "dtype": str(getattr(z, "dtype", "")),
                "input_source": self._abs(zarr_path),
            }
        self._skip_ahead(tiles, skip_all, n_tiles, _profile_base, out_prefix)

        with self.step2_profiler.time_stage("run_all_tiles", method=self.method, input_source=self._abs(zarr_path)):
          for i, tile in enumerate(tiles):
            if self._stop:
                self._close_tile_scheduler(scheduler)
                del mmap, dapi_mmap
                return 0
            if i in skip_all:
                continue                               # told before the loop (backlog 20)

            row, col           = tile.row, tile.col
            oy0, oy1, ox0, ox1 = tile.own_bbox
            ry0, ry1, rx0, rx1 = tile.read_bbox
            own_h = oy1 - oy0
            own_w = ox1 - ox0

            log.info(
                f"  [{out_prefix}] {self._unit_label(tiles, i)} "
                f"row={row} col={col}"
            )
            self.progress.emit(
                i, n_tiles,
                f"[{out_prefix}] {self._unit_label(tiles, i)}  "
                f"({ry1-ry0}×{rx1-rx0}px)"
            )

            profile_tile_id = tile.tile_id
            stage_seconds = {}
            tile_shape = (ry1 - ry0, rx1 - rx0)
            tile_profile_base = _profile_base(tile)
            self.step2_profiler.record_tile_metadata(profile_tile_id, row=row, col=col, **tile_profile_base)

            _t = time.perf_counter()
            payload = scheduler.load_tile(
                i,
                profile_tile_base=tile_profile_base,
            )
            tile_data = payload["tile_data"]
            dapi_own = payload["dapi_own"]
            if not self._cores_run():                  # a cores run's DAPI comes from the fill
                dapi_mmap[oy0:oy1, ox0:ox1] = dapi_own[:own_h, :own_w]
            stage_seconds["read_tile"] = time.perf_counter() - _t
            self._timing("first tile read, segmenting it", once=True)
            if payload.get("skipped"):
                self._skip_tile(i, n_tiles, profile_tile_id, stage_seconds, tile_shape,
                                regions_prefix=out_prefix if i not in self._tile_skip_set() else None)
                continue

            if self.recovery_npy_dir is not None:
                local_nuclei = None
                local_nuclei_cell = local_nuclei_raw = local_nuclei_dropped = None
                npy_path = os.path.join(
                    self.recovery_npy_dir,
                    f'tile_{out_prefix}_{row}_{col}.npy'
                )
                if not os.path.exists(npy_path):
                    log.warning(f"  Missing: {npy_path}, skipping")
                    del tile_data
                    continue
                _t = time.perf_counter()
                self._set_runtime_stage("model_inference")
                with self.step2_profiler.time_stage("model_inference", **tile_profile_base):
                    local_mask = np.load(npy_path)
                stage_seconds["model_inference"] = time.perf_counter() - _t
            else:
                try:
                    local_result = self._segment_tile(
                        tile_data,
                        model,
                        profile_tile_id=profile_tile_id,
                    )
                except Exception:
                    # An engine tile that failed or was stopped is never
                    # stored as an empty result: the run ends here.
                    self._close_tile_scheduler(scheduler)
                    raise
                local_nuclei = None
                local_nuclei_cell = local_nuclei_raw = local_nuclei_dropped = None
                if isinstance(local_result, dict):
                    local_mask = local_result["mask"]
                    local_nuclei = local_result.get("nuclei")
                    local_nuclei_cell = local_result.get("nuclei_cell")
                    local_nuclei_raw = local_result.get("nuclei_raw")
                    local_nuclei_dropped = local_result.get("nuclei_dropped")
                else:
                    local_mask = local_result
                if use_gpu:
                    self._empty_torch_cache_if_available()
                self.step2_profiler.log_tile_stage(
                    profile_tile_id,
                    "inference_wait",
                    0.0,
                    **self._prof_metrics(tile_profile_base),
                )

            del tile_data

            if self._stop:
                del local_mask, dapi_own
                self._close_tile_scheduler(scheduler)
                mmap.flush()
                dapi_mmap.flush()
                del mmap, dapi_mmap
                log.info(f"  [{out_prefix}] Stopped by user after tile [{i+1}/{n_tiles}].")
                return 0

            local_oy0 = oy0 - ry0
            local_oy1 = oy1 - ry0
            local_ox0 = ox0 - rx0
            local_ox1 = ox1 - rx0
            if keeps_nuclei and local_nuclei_raw is not None:
                own_count, earlier = self._count_box(tiles, i)
                self._nuclei_count_drops(nuclei_state, local_nuclei_raw, local_nuclei_dropped,
                                         own_count, earlier)
            local_nuclei_raw = local_nuclei_dropped = None
            _t = time.perf_counter()
            with self.step2_profiler.time_stage("postprocess", **tile_profile_base):
                raw_own_mask = crop_valid_region(local_mask, tile, copy=True)
            stage_seconds["postprocess"] = stage_seconds.get("postprocess", 0.0) + (time.perf_counter() - _t)

            dapi_tile_path = ""
            raw_mask_tile_path = ""
            if self.write_tile_tiffs:
                dapi_tile_path = os.path.join(
                    tile_dir, f'tile_r{row}_c{col}_dapi.ome.tiff'
                )
                _t = time.perf_counter()
                with self.step2_profiler.time_stage("merge_or_write", output_path=self._abs(dapi_tile_path), **tile_profile_base):
                    try:
                        self._write_tile_ometiff(
                            dapi_tile_path,
                            dapi_own[:own_h, :own_w].astype(np.uint16),
                            description=f'DAPI  row={row} col={col}  '
                                        f'own=({oy0},{oy1},{ox0},{ox1})',
                        )
                        log.info(f"    dapi tile → {dapi_tile_path}")
                    except Exception as e:
                        log.warning(f"    dapi tile write failed: {e}")
                stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)

                raw_mask_tile_path = os.path.join(
                    tile_dir, f'tile_r{row}_c{col}_raw_mask.ome.tiff'
                )
                _t = time.perf_counter()
                with self.step2_profiler.time_stage("merge_or_write", output_path=self._abs(raw_mask_tile_path), **tile_profile_base):
                    try:
                        self._write_tile_ometiff(
                            raw_mask_tile_path,
                            raw_own_mask.astype(np.float32),
                            description=f'raw segmentation mask  row={row} col={col}  '
                                        f'n_cells={int(raw_own_mask.max())}',
                        )
                        log.info(f"    raw mask tile → {raw_mask_tile_path}")
                    except Exception as e:
                        log.warning(f"    raw mask tile write failed: {e}")
                stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)
            del raw_own_mask

            n_raw = int(local_mask.max())
            if n_raw == 0:
                self.step2_profiler.record_tile_metadata(profile_tile_id, labels_count=0, output_path=self._abs(raw_mask_tile_path))
                stage_seconds["_profile_tile_id"] = profile_tile_id
                self._profile_tile_line(i, n_tiles, stage_seconds, 0, tile_shape)
                self.tile_done.emit(i, n_tiles, 0)
                del local_mask
                gc.collect()
                continue

            if merger is not None:
                # Block N3: interior cells now, seam candidates decided at the end.
                _t = time.perf_counter()
                with self.step2_profiler.time_stage("merge_or_write", labels_count=n_raw, **tile_profile_base):
                    n_kept = self._seam_add_tile(merger, i, local_mask, mmap, nuclei_mmap,
                                                 local_nuclei, local_nuclei_cell)
                stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)
                del local_mask
                local_nuclei = local_nuclei_cell = None
                tile_stats.append({
                    'row': row,
                    'col': col,
                    'n_cells': n_kept,
                    'bbox_local': [oy0, oy1, ox0, ox1],
                    'dapi_path': self._abs(dapi_tile_path),
                    'mask_path': self._abs(raw_mask_tile_path),
                })
                self.step2_profiler.record_tile_metadata(
                    profile_tile_id, labels_count=n_kept,
                    output_path=self._abs(raw_mask_tile_path or mmap_path))
                self.tile_done.emit(i, n_tiles, n_kept)
                log.info(f"  ✓ Tile [{i+1}/{n_tiles}] interior cells={n_kept} (seam cells decided at the end)")
                stage_seconds["_profile_tile_id"] = profile_tile_id
                self._profile_tile_line(i, n_tiles, stage_seconds, n_kept, tile_shape)
                gc.collect()
                continue

            _t = time.perf_counter()
            with self.step2_profiler.time_stage("postprocess", labels_count=n_raw, **tile_profile_base):
                keep_labels = label_ownership.kept_labels(
                    local_mask, (local_oy0, local_oy1, local_ox0, local_ox1))
            stage_seconds["postprocess"] = stage_seconds.get("postprocess", 0.0) + (time.perf_counter() - _t)

            _t = time.perf_counter()
            with self.step2_profiler.time_stage("relabel", labels_count=n_raw, **tile_profile_base):
                if not keep_labels:
                    pass
                else:
                    lut = label_ownership.ownership_lut(local_mask, keep_labels, global_id_offset)

                    remapped = lut[local_mask]
                    remapped_nuclei = None
                    if keeps_nuclei and local_nuclei is not None:
                        remapped_nuclei = self._nuclei_add_tile(nuclei_state, lut, local_nuclei,
                                                                local_nuclei_cell)
            stage_seconds["relabel"] = stage_seconds.get("relabel", 0.0) + (time.perf_counter() - _t)

            if not keep_labels:
                self.step2_profiler.record_tile_metadata(profile_tile_id, labels_count=0, output_path=self._abs(raw_mask_tile_path))
                stage_seconds["_profile_tile_id"] = profile_tile_id
                self._profile_tile_line(i, n_tiles, stage_seconds, 0, tile_shape)
                self.tile_done.emit(i, n_tiles, 0)
                del local_mask
                gc.collect()
                continue
            del local_mask

            # LEGACY MERGE PATH: authoritative Step2 merge behavior.
            _t = time.perf_counter()
            with self.step2_profiler.time_stage("merge_or_write", labels_count=len(keep_labels), **tile_profile_base):
                dst = mmap[ry0:ry1, rx0:rx1]
                np.copyto(dst, remapped, where=(remapped > 0))
                del remapped
                if nuclei_mmap is not None and remapped_nuclei is not None:
                    ndst = nuclei_mmap[ry0:ry1, rx0:rx1]
                    np.copyto(ndst, remapped_nuclei, where=(remapped_nuclei > 0))
                    del remapped_nuclei
            stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)
            self.step2_profiler.log_tile_stage(
                profile_tile_id,
                "tile_write",
                stage_seconds.get("merge_or_write", 0.0),
                **self._prof_metrics(tile_profile_base),
            )

            n_kept = len(keep_labels)
            global_id_offset += n_kept
            tile_stats.append({
                'row': row,
                'col': col,
                'n_cells': n_kept,
                'bbox_local': [oy0, oy1, ox0, ox1],
                'dapi_path': self._abs(dapi_tile_path),
                'mask_path': self._abs(raw_mask_tile_path),
            })
            self.step2_profiler.record_tile_metadata(
                profile_tile_id,
                labels_count=n_kept,
                output_path=self._abs(raw_mask_tile_path or mmap_path),
            )

            self.tile_done.emit(i, n_tiles, n_kept)
            log.info(f"  ✓ [{out_prefix}] Tile [{i+1}/{n_tiles}] kept={n_kept}")
            stage_seconds["_profile_tile_id"] = profile_tile_id
            self._profile_tile_line(i, n_tiles, stage_seconds, n_kept, tile_shape)
            gc.collect()
        if scheduler.prefetcher is not None:
            metrics = scheduler.prefetch_metrics()
            self.step2_profiler.log_tile_stage(None, "tile_prefetch_wait", metrics.get("prefetch_wait_seconds", 0.0), **metrics)
        self._close_tile_scheduler(scheduler)
        if self._cores_run() and not self._stop:
            self._fill_dapi(zarr_path, z, dapi_mmap, full_h, full_w, log)   # plan §3.3
        elif not self._stop:
            self._fill_skipped_dapi(zarr_path, z, tiles, skip_all, dapi_mmap, log)   # backlog 20

        if merger is not None and not self._stop:
            with self.step2_profiler.time_stage("seam_merge", method=self.method):
                global_id_offset, seam_record = self._seam_finish(
                    merger, mmap, nuclei_mmap, nuclei_state, log, out_prefix)

        # ── Flush memmaps ─────────────────────────────────────────────
        with self.step2_profiler.time_stage("merge_all_tiles", method=self.method, output_path=self._abs(mmap_path)):
            mmap.flush()
            dapi_mmap.flush()
            if nuclei_mmap is not None:
                nuclei_mmap.flush()
        total_cells = int(global_id_offset)
        log.info(f"  [{out_prefix}] total_cells={total_cells:,}")

        del mmap, dapi_mmap
        if nuclei_mmap is not None:
            del nuclei_mmap
        gc.collect()

        if self._stop:
            log.info(f"  [{out_prefix}] Stopped by user — skipping TIFF/zarr output.")
            return 0

        CHUNK = 4096
        mmap_ro      = np.memmap(mmap_path,      dtype='uint32', mode='r',
                                 shape=(full_h, full_w))
        dapi_mmap_ro = np.memmap(dapi_mmap_path, dtype='uint16', mode='r',
                                 shape=(full_h, full_w))
        nuclei_mmap_ro = None
        if keeps_nuclei and nuclei_mmap_path:
            nuclei_mmap_ro = np.memmap(nuclei_mmap_path, dtype='uint32', mode='r',
                                       shape=(full_h, full_w))

        out_zarr_path = os.path.join(
            self.output_dir, f'global_mask_{out_prefix}.zarr'
        )
        out_z = zarr.open(
            out_zarr_path, mode='w',
            shape=(full_h, full_w), dtype='uint32',
            chunks=(1024, 1024),
        )
        with self.step2_profiler.time_stage("write_mask_zarr", method=self.method, output_path=self._abs(out_zarr_path)):
            for y in range(0, full_h, CHUNK):
                if self._stop:
                    log.info(f"  [{out_prefix}] Stopped during zarr write.")
                    del mmap_ro, dapi_mmap_ro
                    return 0
                out_z[y:y+CHUNK, :] = mmap_ro[y:y+CHUNK, :]

        if self._stop:
            del mmap_ro, dapi_mmap_ro
            return 0
        ome_path = os.path.join(
            self.output_dir, f'global_mask_{out_prefix}.ome.tiff'
        )
        with self.step2_profiler.time_stage("export_mask_ome_tiff", method=self.method, output_path=self._abs(ome_path)):
            write_tiled_ome_tiff(ome_path, mmap_ro, np.float32)

        if self._stop:
            del mmap_ro, dapi_mmap_ro
            return 0
        global_dapi_path = os.path.join(
            self.output_dir, f'global_dapi_{out_prefix}.ome.tiff'
        )
        with self.step2_profiler.time_stage("export_ome_tiff", method=self.method, output_path=self._abs(global_dapi_path)):
            write_tiled_ome_tiff(global_dapi_path, dapi_mmap_ro)

        nuclei_ome_path = ""        # no nuclei OME-TIFF (Block N2); Mesmer metadata names it
        nuclei_zarr_path = ""
        nuclei_table_path = ""
        if keeps_nuclei and nuclei_mmap_ro is not None:
            # Block N2: zarr only (no float32 OME-TIFF), through `*.partial`.
            nuclei_zarr_path, nuclei_table_path = self._nuclei_finish(
                nuclei_state, nuclei_mmap_ro, full_h, full_w, out_prefix)
            del nuclei_mmap_ro

        self._record_step2_geometry(full_h, full_w, nuclei_zarr_path, out_zarr_path)
        pyramids = self._write_label_pyramids(out_zarr_path, nuclei_zarr_path, bbox, full_h, full_w)
        label_store = self._label_store(out_zarr_path, nuclei_zarr_path, nuclei_table_path,
                                        total_cells, nuclei_state, (full_h, full_w),
                                        seam=seam_record, regions=self._regions_write(out_prefix, merger))
        self._log_nuclei(out_prefix, label_store)
        if keeps_nuclei and nuclei_mmap_path and os.path.exists(nuclei_mmap_path):
            os.remove(nuclei_mmap_path)          # nobody reads it; the zarr is the store

        del mmap_ro, dapi_mmap_ro
        gc.collect()
        self.__dict__.setdefault("_merge_scratch", []).extend([mmap_path, dapi_mmap_path])  # removed on success

        meta = {
            'mode':            'roi',
            'label_pyramid':   pyramids,
            'label_store':     label_store,
            'nuclei_zarr_path': self._abs(nuclei_zarr_path),
            'nuclei_cell_table_path': self._abs(nuclei_table_path),
            'run_id':          self.result_id,
            'roi_id':          self.roi_id,
            'roi_display_name': out_prefix,
            'method':          self.method,
            'roi_name':        out_prefix,
            'zarr_path':       self._abs(out_zarr_path),
            'fused_zarr_path':  self._abs(zarr_path),
            'input_zarr':       self._abs(zarr_path),
            'source_zarr':      self._abs(zarr_path),
            'ome_tiff':        self._abs(ome_path),
            'mask_path':        self._abs(ome_path),
            'global_dapi':     self._abs(global_dapi_path),
            'dapi_path':        self._abs(global_dapi_path),
            'tile_dir':        self._abs(tile_dir),
            'tiles_dir':        self._abs(tile_dir),
            'total_cells':     total_cells,
            'image_shape':      [full_h, full_w],
            'tile_grid':        None if self._cores_run() else [self.n_rows, self.n_cols],
            **({'layout': 'cores'} if self._cores_run() else {}),
            'tile_strategy':     self._step2_engine_meta(),
            'tile_strategy_mode': self._tile_strategy_info.get("tile_strategy_mode", "manual"),
            'suggested_tile_h':  self._tile_strategy_info.get("suggested_tile_h"),
            'suggested_tile_w':  self._tile_strategy_info.get("suggested_tile_w"),
            'actual_tile_h':     self._tile_strategy_info.get("actual_tile_h"),
            'actual_tile_w':     self._tile_strategy_info.get("actual_tile_w"),
            'estimated_tile_mpx': self._tile_strategy_info.get("estimated_tile_mpx"),
            'tile_stats':      tile_stats,
            'seg_config':      self.seg_config,
            'cp_params':       self.seg_config,
            'bbox':            list(bbox) if bbox else None,
            'created_at':      datetime.now().isoformat(),
        }
        if self.method in (MESMER_WHOLE_CELL, MESMER_NUCLEI, MESMER_NUCLEAR_GUIDED):
            meta.update(mesmer_metadata(
                self.method,
                self.seg_config,
                getattr(model, "get", lambda _k, _d=None: _d)("mesmer_device_status") if isinstance(model, dict) else None,
                output_mask_path=self._abs(ome_path),
                extra={
                    "nuclei_mask_path": self._abs(nuclei_ome_path),
                    "whole_cell_mask_path": self._abs(ome_path) if self.method != MESMER_NUCLEI else "",
                },
            ))
        if self.roi_id:
            mask_roi_id = os.path.join(self.output_dir, f"global_mask_{self.roi_id}.ome.tiff")
            dapi_roi_id = os.path.join(self.output_dir, f"global_dapi_{self.roi_id}.ome.tiff")
            try:
                if len(self.rois or []) <= 1:
                    self._make_alias(ome_path, os.path.basename(mask_roi_id))
                    self._make_alias(global_dapi_path, os.path.basename(dapi_roi_id))
            except Exception as e:
                log.warning(f"Could not create roi_id OME aliases: {e}")
            meta["paths"] = {
                "dapi_ome": self._abs(global_dapi_path if len(self.rois or []) > 1 else (dapi_roi_id if os.path.exists(dapi_roi_id) or os.path.islink(dapi_roi_id) else global_dapi_path)),
                "mask_ome": self._abs(ome_path if len(self.rois or []) > 1 else (mask_roi_id if os.path.exists(mask_roi_id) or os.path.islink(mask_roi_id) else ome_path)),
                "mask_zarr": self._abs(out_zarr_path),
                "fusion_zarr": self._abs(zarr_path),
                "corrected_channels_zarr": self._multichannel_source_path(),
                "raw_ome": self._abs(self.roi_manifest.get("source_ome") or ""),
            }
            meta["roi_bbox_fullres"] = list(bbox) if bbox else self.roi_manifest.get("bbox_fullres")
            meta["roi_shape"] = meta.get("image_shape")
        meta_path = os.path.join(self.output_dir, f'segmentation_meta_{out_prefix}.json')
        with self.step2_profiler.time_stage("write_segmentation_meta", method=self.method, output_path=self._abs(meta_path)):
            write_json_atomic(meta_path, meta)          # block A6 G2

        self._last_region_meta = meta
        log.info(f"  [{out_prefix}] outputs written")
        return total_cells

    @staticmethod
    def _centroids_vectorised(mask):
        """
        Return arrays cy, cx for each label 1..max_label.
        Labels not present get cy=cx=-1.
        Uses bincount (fast, no Python loops).
        """
        n = int(mask.max())
        if n == 0:
            return np.array([]), np.array([])
        h, w  = mask.shape
        flat  = mask.ravel()
        ys    = np.repeat(np.arange(h, dtype=np.float32), w)
        xs    = np.tile  (np.arange(w, dtype=np.float32), h)
        cnts  = np.bincount(flat, minlength=n + 2)
        sum_y = np.bincount(flat, weights=ys, minlength=n + 2)
        sum_x = np.bincount(flat, weights=xs, minlength=n + 2)
        valid = cnts[1:n+1] > 0
        cy = np.where(valid, sum_y[1:n+1] / np.maximum(cnts[1:n+1], 1), -1)
        cx = np.where(valid, sum_x[1:n+1] / np.maximum(cnts[1:n+1], 1), -1)
        return cy, cx   # length n, index i → label i+1

    # ── main run ──────────────────────────────────────────────────────

    def run(self):
        self._active_tile_scheduler = None
        user_error = None
        self._merge_scratch = []          # each region's scratch memmaps, kept until success
        try:
            if len(self.rois or []) > 1:
                try:
                    validate_joint_inputs(os.path.dirname(os.path.abspath(self.zarr_path)), self.rois)
                except ValueError as exc:
                    traceback.print_exc()
                    self.error.emit(str(exc))
                    return
            self._logger, log_path = self._setup_logger()
            log = self._logger
            log.info("=== Segmentation started ===")
            for line in list(getattr(self, "page_timings", None) or []):
                log.info(line)                        # the page's steps, before this log existed
            self._timing("worker started")
            # directly in this thread (no receiver): the first finished tile
            self.tile_done.connect(lambda *a: self._timing("first tile done", once=True))
            # Step2 hook-up, step 3: a Step1 pre-segmentation hand-over runs
            # through the engine process (`_segment_tile_contract`). A malformed
            # contract raises ContractError here.
            self._contract = preseg_contract.validate(self.seg_config)
            self._engine_meta = None
            if len(self.rois or []) > 1 and self.recovery_npy_dir is not None:
                raise RuntimeError("Recovery from .npy is unavailable for multiple ROIs. Untick Recovery to run all ROIs.")
            if self.recovery_npy_dir is not None and self.method in self.CELLS_NEED_NUCLEUS:
                # docs/v17_cellpose_cell_nucleus_plan.md §2: recovered tiles
                # carry no nuclei, so the cells could not be paired
                raise RuntimeError(
                    "Recovery Mode cannot run this method: the saved tiles have no "
                    "nuclei, so cells without a nucleus could not be dropped. Run it "
                    "again without Recovery Mode.")
            cores_run = self._requests_cores_run()
            if cores_run and self.recovery_npy_dir is not None:
                # its files are addressed by grid row / column, a cores run has
                # no grid (docs/v17_step2_core_by_core_plan.md §3.4)
                raise RuntimeError(
                    "Recovery Mode cannot run a run that follows Regions cores (it runs core by "
                    "core, the saved tiles belong to a grid). Run it again without Recovery Mode.")
            if self._contract is not None:
                # the hand-over's HALO is its grid's; a cores run has no grid (plan §3.1)
                if not cores_run and int(self._contract["halo_px"]) != int(self.overlap_px):
                    raise RuntimeError(
                        f"the Step1 result was computed with a HALO of "
                        f"{self._contract['halo_px']} px, but the Tile Grid overlap is "
                        f"{self.overlap_px} px; set the overlap to {self._contract['halo_px']}")
                log.info(f"[Step2] Step1 hand-over: method={self._contract['method']} "
                         f"run={self._contract['preseg_run_id']} combo={self._contract['combo_id']}")
            self._tile_skip_set()        # block S2T: a skip plan for another grid is refused
            try:
                self._regions = self._regions_begin()      # F4-3: None without a Regions hand-over
            except Exception as exc:
                if len(self.rois or []) > 1 and str(exc).startswith('ROI “') and ' cannot run. ' in str(exc) and str(exc).endswith(' No ROI was started.'):
                    user_error = str(exc)
                raise
            self._timing("Regions checked")
            config_path = self._write_run_segmentation_config()
            log.info(f"run_segmentation_params.json -> {config_path}")

            try:
                import psutil
            except ImportError:
                log.warning(
                    "psutil not installed — RAM usage cannot be monitored. "
                    "Run: pip install psutil"
                )
                print("[WARNING] pip install psutil  — RAM monitoring disabled")

            log.info(f"Initial memory: {self._mem_snapshot()}")
            self._start_runtime_monitor(interval_s=2)

            if self.recovery_npy_dir is None:
                if self._uses_torch_backend():
                    try:
                        import torch
                    except ImportError as exc:
                        raise RuntimeError(
                            "PyTorch is required for Cellpose Step2 segmentation, "
                            "but it is not installed in the current environment."
                        ) from exc
                    use_gpu = torch.cuda.is_available()
                    device = torch.device('cuda' if use_gpu else 'cpu')
                else:
                    use_gpu = str(self.seg_config.get("use_gpu", "auto")).lower() != "cpu"
                    device = None
                model   = self._init_segmentation_backend(use_gpu, device)
                self._timing("segmentation engine ready")
                if self._runtime_monitor is not None:
                    self._runtime_monitor.set_backend_context(backend=self.method, backend_obj=model, seg_config=self.seg_config)
            else:
                model   = None
                use_gpu = False

            # ── ROI mode ─────────────────────────────────────────────
            if self.rois:
                log.info(f"ROI mode: {len(self.rois)} ROI(s)")
                total_cells_all = 0
                roi_meta_all = []
                joint = len(self.rois) > 1
                entries = (self._regions_request or {}).get("entries") if (self._regions_request or {}).get("joint") else None
                skipped_rois = []
                running_count = sum(not bool(e.get("skip")) for e in entries) if entries else len(self.rois)
                running_index = 0
                joint_strategies = {}
                joint_regions = []
                plain_sid = self._workspace_slide_id() if joint and not entries else None
                for roi_i, roi in enumerate(self.rois):
                    if self._stop:
                        break
                    roi_name = roi["name"]
                    if entries and entries[roi_i].get("skip"):
                        entry = entries[roi_i]
                        skipped_rois.append({"roi_name": roi_name, "region_id": entry["region_id"],
                                             "bbox_fullres": roi.get("bbox_fullres"),
                                             "polygon_fullres": roi.get("polygon_fullres"), "reason": entry["skip"]})
                        continue
                    running_index += 1
                    if joint:
                        try:
                            self._regions = self._regions_begin(activate=roi_i) if entries else None
                        except Exception as exc:
                            if self._stop:
                                raise _ContractStopped() from exc
                            user_error = f'Segmentation failed in ROI “{roi_name}”. No result was published.'
                            raise RuntimeError(user_error) from exc
                        self._regions_skipped = {}
                        self._units_meta = {}
                        self._last_region_meta = None
                    roi_zarr = self._fusion_source_path(roi_name)
                    if not os.path.exists(roi_zarr):
                        if len(self.rois) > 1:
                            if self._stop:
                                raise _ContractStopped()
                            user_error = f'Segmentation failed in ROI “{roi_name}”. No result was published.'
                            raise RuntimeError(user_error)
                        log.warning(f"ROI zarr not found: {roi_zarr} — skipping")
                        continue
                    roi_zarr_abs = self._abs(roi_zarr)
                    log.info(
                        f"=== ROI [{roi_i+1}/{len(self.rois)}]: {roi_name} ==="
                    )
                    self.progress.emit(
                        running_index - 1, running_count,
                        f"Segmenting ROI [{running_index}/{running_count}]: {roi_name}…"
                    )
                    try:
                        n_cells = self._segment_one_zarr(
                            zarr_path=roi_zarr_abs, out_prefix=roi_name, model=model,
                            use_gpu=use_gpu, log=log, poly_fullres=roi.get("polygon_fullres"),
                            bbox=roi.get("bbox_fullres"))
                    except _ContractStopped:
                        raise
                    except Exception as exc:
                        if not joint:
                            raise
                        if self._stop:
                            raise _ContractStopped() from exc
                        user_error = f'Segmentation failed in ROI “{roi_name}”. No result was published.'
                        raise RuntimeError(user_error) from exc
                    if joint and self._stop:
                        raise _ContractStopped()
                    region_meta = self._last_region_meta
                    if joint and region_meta is None:
                        user_error = f'Segmentation failed in ROI “{roi_name}”. No result was published.'
                        raise RuntimeError(user_error)
                    region_meta = region_meta or {}
                    total_cells_all += n_cells
                    roi_meta_all.append({
                        "roi_name": roi_name,
                        "roi_id": self.roi_id,
                        "roi_display_name": roi_name,
                        "bbox_fullres": roi.get("bbox_fullres"),
                        "fused_zarr_path": roi_zarr_abs,
                        "input_zarr": roi_zarr_abs,
                        "source_zarr": roi_zarr_abs,
                        "mask_path": region_meta.get("mask_path") or region_meta.get("ome_tiff"),
                        "ome_tiff": region_meta.get("ome_tiff"),
                        "dapi_path": region_meta.get("dapi_path") or region_meta.get("global_dapi"),
                        "global_dapi": region_meta.get("global_dapi"),
                        "zarr_path": region_meta.get("zarr_path"),
                        "tiles_dir": region_meta.get("tiles_dir") or self._abs(os.path.join(self.output_dir, "tile_masks", roi_name)),
                        "tile_grid": None if self._cores_run() else [self.n_rows, self.n_cols],
                        "total_cells": n_cells,
                        "seg_config": self.seg_config,
                        "paths": region_meta.get("paths") or {},
                        "roi_bbox_fullres": region_meta.get("roi_bbox_fullres"),
                        "roi_shape": region_meta.get("roi_shape"),
                        "label_pyramid": region_meta.get("label_pyramid")
                                         or {"cell": None, "nucleus": None},
                        "label_store": region_meta.get("label_store"),
                        "nuclei_zarr_path": region_meta.get("nuclei_zarr_path") or "",
                        "nuclei_cell_table_path": region_meta.get("nuclei_cell_table_path") or "",
                    })
                    if entries:
                        rid = entries[roi_i]["region_id"]
                        joint_strategies[roi_name] = region_meta.get("tile_strategy") or self._step2_engine_meta()
                        record = self._regions_run_meta()
                        if record:
                            joint_regions.append({"roi_name": roi_name, "region_id": rid, **record})
                        store = roi_meta_all[-1].get("label_store")
                        if isinstance(store, dict) and isinstance(store.get("regions"), dict) and record:
                            store["regions"]["source"] = record.get("source", "step2")
                        roi_meta_all[-1].update({"region_id": rid, "polygon_fullres": roi.get("polygon_fullres"),
                                                 "regions_snapshot": self._regions.get("snapshot_file") if self._regions else None,
                                                 "layout": "cores" if self._cores_run() else "grid"})
                        self._regions = None
                    elif plain_sid:                # no Regions content: the same record, all by grid
                        from ..core.project_identity import region_id_of_roi
                        roi_meta_all[-1].update({"region_id": region_id_of_roi(plain_sid, roi),
                                                 "polygon_fullres": roi.get("polygon_fullres"),
                                                 "regions_snapshot": None, "layout": "grid"})
                    self.progress.emit(
                        running_index, running_count,
                        f"✓ ROI {roi_name}: {n_cells:,} cells  "
                        f"(cumulative: {total_cells_all:,})"
                    )

                if self._stop:
                    # A stopped run, hand-over or not: no summary, no registered result.
                    raise _ContractStopped()

                if joint and len(roi_meta_all) != running_count:
                    missing = next((r["name"] for i, r in enumerate(self.rois) if (not entries or not entries[i].get("skip")) and r["name"] not in [m["roi_name"] for m in roi_meta_all]), self.rois[-1]["name"])
                    user_error = f'Segmentation failed in ROI “{missing}”. No result was published.'
                    raise RuntimeError(user_error)

                if joint:
                    for record in roi_meta_all:
                        if not os.path.isfile(record.get("mask_path") or ""):
                            user_error = f'Segmentation failed in ROI “{record["roi_name"]}”. No result was published.'
                            raise RuntimeError(user_error)

                if model is not None:
                    del model
                    gc.collect()
                    if use_gpu:
                        self._empty_torch_cache_if_available()

                log.info(
                    f"=== All ROIs done  total_cells={total_cells_all:,} ==="
                )
                if joint and self.roi_id and roi_meta_all:
                    for kind in ("mask", "dapi"):
                        alias = f"global_{kind}_{self.roi_id}.ome.tiff"
                        if not os.path.lexists(os.path.join(self.output_dir, alias)):
                            try:
                                self._make_alias(roi_meta_all[0]["paths"][f"{kind}_ome"], alias)
                            except Exception as exc:
                                log.warning(f"Could not create roi_id OME aliases: {exc}")
                self._write_roi_canonical_aliases(roi_meta_all)
                first_roi_meta = roi_meta_all[0] if roi_meta_all else {}
                first_paths = dict(first_roi_meta.get("paths") or {})
                summary_meta = {
                    "mode": "roi",
                    "run_id": self.result_id,
                    "roi_id": self.roi_id,
                    "roi_display_name": self.roi_display_name,
                    "method": self.method,
                    "created_at": self.created_at,
                    "roi_bbox_fullres": self.roi_manifest.get("bbox_fullres") or first_roi_meta.get("bbox_fullres"),
                    "roi_shape": self.roi_manifest.get("shape") or first_roi_meta.get("image_shape"),
                    "paths": {
                        "dapi_ome": first_paths.get("dapi_ome") or first_roi_meta.get("global_dapi") or "",
                        "mask_ome": first_paths.get("mask_ome") or first_roi_meta.get("ome_tiff") or "",
                        "mask_zarr": first_paths.get("mask_zarr") or first_roi_meta.get("zarr_path") or "",
                        "fusion_zarr": first_paths.get("fusion_zarr") or first_roi_meta.get("fused_zarr_path") or self._fusion_source_path(self.roi_display_name),
                        "corrected_channels_zarr": first_paths.get("corrected_channels_zarr") or self._multichannel_source_path(),
                        "raw_ome": first_paths.get("raw_ome") or self._abs(self.roi_manifest.get("source_ome") or ""),
                    },
                    "output_dir": self._abs(self.output_dir),
                    "project_output_dir": self._abs(self.project_output_dir),
                    "result_id": self.result_id,
                    "display_name": self.seg_config.get("display_name", self.method),
                    "rois": roi_meta_all,
                    **({"skipped_rois": skipped_rois} if skipped_rois else {}),
                    "label_pyramid": {m["roi_name"]: m.get("label_pyramid") for m in roi_meta_all},
                    "label_store": {m["roi_name"]: m.get("label_store") for m in roi_meta_all},
                    "total_cells": total_cells_all,
                    "seg_config": self.seg_config,
                    "config_path": self._abs(config_path),
                    "tile_strategy": self._step2_engine_meta(),
                    **({"regions_run": self._regions_run_meta()} if getattr(self, "_regions", None) else {}),
                }
                if entries:
                    layouts = {m["layout"] for m in roi_meta_all}
                    layout = next(iter(layouts)) if len(layouts) == 1 else "mixed"
                    summary_meta["tile_strategy"] = {"layout": layout, "regions": joint_strategies}
                    # also when every ROI with cores was skipped: the Save decided that
                    summary_meta["regions_run"] = {"joint": True, "source": "step2",
                        "content_sha256": self._regions_request.get("content_sha256"),
                        "fusion_settings_hash": joint_regions[0].get("fusion_settings_hash") if joint_regions else None,
                        "rois": joint_regions}
                runtime_meta = self._finish_runtime_monitor()
                summary_meta["runtime"] = runtime_meta
                summary_meta["seg_engine"] = self._engine_meta
                summary_meta_path = os.path.join(self.output_dir, "segmentation_meta.json")
                with self.step2_profiler.time_stage("write_segmentation_meta", method=self.method, output_path=self._abs(summary_meta_path)):
                    write_json_atomic(summary_meta_path, summary_meta)   # block A6 G2
                self._write_run_metadata(summary_meta)
                if self._stop:                       # a Stop while the outputs were written:
                    if getattr(self, "_channel_store", None) is not None:   # nothing is published
                        self._channel_store.close()
                    self._close_active_tile_scheduler()
                    self.error.emit('Stopped by user.')
                    return
                if self.roi_dir and self.roi_id:
                    self._rm_publish_segment_run()
                    register_segmentation_run(self.output_dir, summary_meta)   # block A3
                    print(f"[Step2] run_id={self.result_id}")
                    print(f"[Step2] roi_id={self.roi_id}")
                    print(f"[Step2] method={self.method}")
                    print(f"[Step2] output_run_dir={self.output_dir}")
                    print(f"[Step2] dapi_ome={summary_meta['paths']['dapi_ome']}")
                    print(f"[Step2] mask_ome={summary_meta['paths']['mask_ome']}")
                    print(f"[Step2] fusion_zarr={summary_meta['paths'].get('fusion_zarr')}")
                    print("[Step2] updated roi_index latest_by_method")
                self._record_engine_metrics()
                profile_summary = self.step2_profiler.finalize()
                self._profile_summary(profile_summary)
                if getattr(self, "_channel_store", None) is not None:
                    self._channel_store.close()
                self._close_active_tile_scheduler()
                self._drop_merge_scratch(*self._merge_scratch)
                self.job_finished.emit(self.output_dir, total_cells_all)
                return

            # ── Full WSI mode ─────────────────────────────────────────
            with self.step2_profiler.time_stage("load_roi", input_source=self._abs(self.zarr_path), method=self.method):
                z       = zarr.open(self.zarr_path, mode='r')
                full_h  = z.shape[0]
                full_w  = z.shape[1]
            log.info(f"Input zarr: {full_h}×{full_w} px")

            strategy_info = self._record_tile_strategy(full_h, full_w, channel_count=2)
            tile_h = -(-full_h // self.n_rows)
            tile_w = -(-full_w // self.n_cols)

            with self.step2_profiler.time_stage("build_tiles", method=self.method, tile_h=tile_h, tile_w=tile_w, overlap=self.overlap_px):
                scheduler = self._make_scheduler(full_h, full_w)
                tile_h = scheduler.tile_h
                tile_w = scheduler.tile_w
                tiles = list(scheduler.iter_tiles())
            n_tiles = len(scheduler)
            self._record_tile_grid_metrics(tiles, full_h, full_w, scheduler=scheduler)

            os.makedirs(self.output_dir, exist_ok=True)

            tile_dir = os.path.join(self.output_dir, 'tile_masks')
            os.makedirs(tile_dir, exist_ok=True)

            mmap_path = os.path.join(self.output_dir, 'global_mask.dat')
            mmap = np.memmap(mmap_path, dtype='uint32', mode='w+',
                             shape=(full_h, full_w))
            mmap[:] = 0

            dapi_mmap_path = os.path.join(self.output_dir, 'global_dapi.dat')
            dapi_mmap = np.memmap(dapi_mmap_path, dtype='uint16', mode='w+',
                                  shape=(full_h, full_w))
            dapi_mmap[:] = 0

            # Block N2: nuclear-guided and the expansions keep their nuclei
            # (paired, own ids, nucleus -> cell table).
            keeps_nuclei = self._keeps_secondary_nuclei()
            nuclei_state = self._nuclei_begin("") if keeps_nuclei else None
            regions_judge, regions_skip = self._regions_for("", tiles, full_h, full_w)
            merger = self._seam_begin(tiles, full_h, full_w, "", keeps_nuclei, nuclei_state,
                                      judge=regions_judge)
            skip_all = self._tile_skip_set() | regions_skip  # fixed before the prefetcher starts
            seam_record = None
            nuclei_mmap = None
            nuclei_mmap_path = ""
            if keeps_nuclei:
                nuclei_mmap_path = os.path.join(self.output_dir, 'global_nuclei_mask.dat')
                nuclei_mmap = np.memmap(nuclei_mmap_path, dtype='uint32', mode='w+',
                                        shape=(full_h, full_w))
                nuclei_mmap[:] = 0

            global_id_offset = 0
            tile_stats = []
            prefetcher = None
            self._active_tile_scheduler = scheduler    # closed before the run answers
            scheduler.attach_payload_loader(
                lambda idx, t, profile_tile_base=None: self._prepare_tile_payload(
                    self.zarr_path, z, t, dapi_mmap=None, profile_tile_base=profile_tile_base,
                    skip=idx in skip_all,
                ),
                logger=log,
            )
            if self._prefetch_enabled():
                prefetcher = scheduler.attach_prefetcher(
                    enabled=True,
                    queue_size=int(self.seg_config.get("prefetch_queue_size", 2) or 2),
                    logger=log,
                    profiler=self.step2_profiler,
                    order=[k for k in range(len(tiles)) if k not in skip_all],   # backlog 20
                )
                log.info("[TilePrefetch] enabled queue_size=%s", prefetcher.prefetch_queue_size)

            def _profile_base(tile):
                oy0, oy1, ox0, ox1 = tile.own_bbox
                ry0, ry1, rx0, rx1 = tile.read_bbox
                tile_shape = (ry1 - ry0, rx1 - rx0)
                return {
                    "tile_id": tile.tile_id,
                    "bbox_global": [oy0, oy1, ox0, ox1],
                    "bbox_local": [oy0, oy1, ox0, ox1],
                    "tile_shape": list(tile_shape),
                    "tile_h": int(tile_shape[0]),
                    "tile_w": int(tile_shape[1]),
                    "overlap": int(self.overlap_px),
                    "channels_used": [],
                    "method": self.method,
                    "dtype": str(getattr(z, "dtype", "")),
                    "input_source": self._abs(self.zarr_path),
                }
            self._skip_ahead(tiles, skip_all, n_tiles, _profile_base, "")

            with self.step2_profiler.time_stage("run_all_tiles", method=self.method, input_source=self._abs(self.zarr_path)):
              for i, tile in enumerate(tiles):
                if self._stop:
                    self._close_tile_scheduler(scheduler)     # settled before the answer
                    self.error.emit('Stopped by user.')
                    return
                if i in skip_all:
                    continue                               # told before the loop (backlog 20)

                row, col            = tile.row, tile.col
                oy0, oy1, ox0, ox1  = tile.own_bbox
                ry0, ry1, rx0, rx1  = tile.read_bbox
                own_h = oy1 - oy0
                own_w = ox1 - ox0

                _msg = (
                    f"{self._unit_label(tiles, i)}  row={row} col={col}  "
                    f"read=({ry1-ry0}×{rx1-rx0}px)  own=({own_h}×{own_w}px)"
                )
                self.progress.emit(i, n_tiles, _msg)
                log.info(_msg)
                log.debug(f"  [MEM before inference] {self._mem_snapshot()}")

                profile_tile_id = tile.tile_id
                stage_seconds = {}
                tile_shape = (ry1 - ry0, rx1 - rx0)
                tile_profile_base = _profile_base(tile)
                self.step2_profiler.record_tile_metadata(profile_tile_id, row=row, col=col, **tile_profile_base)

                _t = time.perf_counter()
                payload = scheduler.load_tile(
                    i,
                    profile_tile_base=tile_profile_base,
                )
                tile_data = payload["tile_data"]
                dapi_own = payload["dapi_own"]
                if not self._cores_run():                  # a cores run's DAPI comes from the fill
                    dapi_mmap[oy0:oy1, ox0:ox1] = dapi_own[:own_h, :own_w]
                stage_seconds["read_tile"] = time.perf_counter() - _t
                self._timing("first tile read, segmenting it", once=True)
                if payload.get("skipped"):
                    self._skip_tile(i, n_tiles, profile_tile_id, stage_seconds, tile_shape,
                                    regions_prefix="" if i not in self._tile_skip_set() else None)
                    continue

                if self.recovery_npy_dir is not None:
                    local_nuclei = None
                    local_nuclei_cell = local_nuclei_raw = local_nuclei_dropped = None
                    npy_path = os.path.join(
                        self.recovery_npy_dir, f'tile_{row}_{col}.npy'
                    )
                    if not os.path.exists(npy_path):
                        self.progress.emit(
                            i, n_tiles,
                            f'  ⚠ {npy_path} not found, skipping'
                        )
                        continue
                    _t = time.perf_counter()
                    self._set_runtime_stage("model_inference")
                    with self.step2_profiler.time_stage("model_inference", **tile_profile_base):
                        local_mask = np.load(npy_path)
                    stage_seconds["model_inference"] = time.perf_counter() - _t
                else:
                    try:
                        local_result = self._segment_tile(
                            tile_data,
                            model,
                            profile_tile_id=profile_tile_id,
                        )
                    except Exception:
                        # As in the ROI loop: failed or stopped, the run ends.
                        self._close_tile_scheduler(scheduler)
                        raise
                    local_nuclei = None
                    local_nuclei_cell = local_nuclei_raw = local_nuclei_dropped = None
                    if isinstance(local_result, dict):
                        local_mask = local_result["mask"]
                        local_nuclei = local_result.get("nuclei")
                        local_nuclei_cell = local_result.get("nuclei_cell")
                        local_nuclei_raw = local_result.get("nuclei_raw")
                        local_nuclei_dropped = local_result.get("nuclei_dropped")
                    else:
                        local_mask = local_result
                    del tile_data
                    if use_gpu:
                        self._empty_torch_cache_if_available()
                    self.step2_profiler.log_tile_stage(
                        profile_tile_id,
                        "inference_wait",
                        0.0,
                        **self._prof_metrics(tile_profile_base),
                    )

                local_oy0 = oy0 - ry0
                local_oy1 = oy1 - ry0
                local_ox0 = ox0 - rx0
                local_ox1 = ox1 - rx0
                if keeps_nuclei and local_nuclei_raw is not None:
                    own_count, earlier = self._count_box(tiles, i)
                    self._nuclei_count_drops(nuclei_state, local_nuclei_raw, local_nuclei_dropped,
                                             own_count, earlier)
                local_nuclei_raw = local_nuclei_dropped = None
                _t = time.perf_counter()
                with self.step2_profiler.time_stage("postprocess", **tile_profile_base):
                    raw_own_mask = crop_valid_region(local_mask, tile, copy=True)
                stage_seconds["postprocess"] = stage_seconds.get("postprocess", 0.0) + (time.perf_counter() - _t)

                dapi_tile_path = ""
                raw_mask_tile_path = ""
                if self.write_tile_tiffs:
                    dapi_tile_path = os.path.join(
                        tile_dir, f'tile_r{row}_c{col}_dapi.ome.tiff'
                    )
                    _t = time.perf_counter()
                    with self.step2_profiler.time_stage("merge_or_write", output_path=self._abs(dapi_tile_path), **tile_profile_base):
                        try:
                            self._write_tile_ometiff(
                                dapi_tile_path,
                                dapi_own[:own_h, :own_w].astype(np.uint16),
                                description=f'DAPI row={row} col={col} '
                                            f'own=({oy0},{oy1},{ox0},{ox1})',
                            )
                        except Exception as e:
                            log.warning(f"  dapi tile write failed: {e}")
                    stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)

                    raw_mask_tile_path = os.path.join(
                        tile_dir, f'tile_r{row}_c{col}_raw_mask.ome.tiff'
                    )
                    _t = time.perf_counter()
                    with self.step2_profiler.time_stage("merge_or_write", output_path=self._abs(raw_mask_tile_path), **tile_profile_base):
                        try:
                            self._write_tile_ometiff(
                                raw_mask_tile_path,
                                raw_own_mask.astype(np.float32),
                                description=f'raw mask row={row} col={col} '
                                            f'n_cells={int(raw_own_mask.max())}',
                            )
                        except Exception as e:
                            log.warning(f"  raw mask tile write failed: {e}")
                    stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)
                del raw_own_mask, dapi_own

                n_raw = int(local_mask.max())
                if n_raw == 0:
                    self.step2_profiler.record_tile_metadata(profile_tile_id, labels_count=0, output_path=self._abs(raw_mask_tile_path))
                    stage_seconds["_profile_tile_id"] = profile_tile_id
                    self._profile_tile_line(i, n_tiles, stage_seconds, 0, tile_shape)
                    self.tile_done.emit(i, n_tiles, 0)
                    del local_mask
                    gc.collect()
                    continue

                if merger is not None:
                    # Block N3: interior cells now, seam candidates decided at the end.
                    _t = time.perf_counter()
                    with self.step2_profiler.time_stage("merge_or_write", labels_count=n_raw, **tile_profile_base):
                        n_kept = self._seam_add_tile(merger, i, local_mask, mmap, nuclei_mmap,
                                                     local_nuclei, local_nuclei_cell)
                    stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)
                    del local_mask
                    local_nuclei = local_nuclei_cell = None
                    tile_stats.append({
                        'row': row,
                        'col': col,
                        'n_cells': n_kept,
                        'bbox_local': [oy0, oy1, ox0, ox1],
                        'dapi_path': self._abs(dapi_tile_path),
                        'mask_path': self._abs(raw_mask_tile_path),
                    })
                    self.step2_profiler.record_tile_metadata(
                        profile_tile_id, labels_count=n_kept,
                        output_path=self._abs(raw_mask_tile_path or mmap_path))
                    self.tile_done.emit(i, n_tiles, n_kept)
                    self.progress.emit(i + 1, n_tiles, f"✓ {self._unit_label(tiles, i)}  interior cells={n_kept} (seam cells decided at the end)")
                    log.info(f"  ✓ Tile [{i+1}/{n_tiles}] interior cells={n_kept} (seam cells decided at the end)")
                    stage_seconds["_profile_tile_id"] = profile_tile_id
                    self._profile_tile_line(i, n_tiles, stage_seconds, n_kept, tile_shape)
                    gc.collect()
                    continue

                _t = time.perf_counter()
                with self.step2_profiler.time_stage("postprocess", labels_count=n_raw, **tile_profile_base):
                    keep_labels = label_ownership.kept_labels(
                        local_mask, (local_oy0, local_oy1, local_ox0, local_ox1))
                stage_seconds["postprocess"] = stage_seconds.get("postprocess", 0.0) + (time.perf_counter() - _t)

                if not keep_labels:
                    self.step2_profiler.record_tile_metadata(profile_tile_id, labels_count=0, output_path=self._abs(raw_mask_tile_path))
                    stage_seconds["_profile_tile_id"] = profile_tile_id
                    self._profile_tile_line(i, n_tiles, stage_seconds, 0, tile_shape)
                    self.tile_done.emit(i, n_tiles, 0)
                    del local_mask
                    gc.collect()
                    continue

                _t = time.perf_counter()
                with self.step2_profiler.time_stage("relabel", labels_count=len(keep_labels), **tile_profile_base):
                    lut = label_ownership.ownership_lut(local_mask, keep_labels, global_id_offset)

                    remapped = lut[local_mask]
                    remapped_nuclei = None
                    if keeps_nuclei and local_nuclei is not None:
                        remapped_nuclei = self._nuclei_add_tile(nuclei_state, lut, local_nuclei,
                                                                local_nuclei_cell)
                stage_seconds["relabel"] = stage_seconds.get("relabel", 0.0) + (time.perf_counter() - _t)
                del local_mask, lut

                # LEGACY MERGE PATH: authoritative Step2 merge behavior.
                _t = time.perf_counter()
                with self.step2_profiler.time_stage("merge_or_write", labels_count=len(keep_labels), **tile_profile_base):
                    dst = mmap[ry0:ry1, rx0:rx1]
                    np.copyto(dst, remapped, where=(remapped > 0))
                    del remapped
                    if nuclei_mmap is not None and remapped_nuclei is not None:
                        ndst = nuclei_mmap[ry0:ry1, rx0:rx1]
                        np.copyto(ndst, remapped_nuclei, where=(remapped_nuclei > 0))
                        del remapped_nuclei
                stage_seconds["merge_or_write"] = stage_seconds.get("merge_or_write", 0.0) + (time.perf_counter() - _t)
                self.step2_profiler.log_tile_stage(
                    profile_tile_id,
                    "tile_write",
                    stage_seconds.get("merge_or_write", 0.0),
                    **self._prof_metrics(tile_profile_base),
                )

                n_kept = len(keep_labels)
                global_id_offset += n_kept
                tile_stats.append({
                    'row': row,
                    'col': col,
                    'n_cells': n_kept,
                    'bbox_local': [oy0, oy1, ox0, ox1],
                    'dapi_path': self._abs(dapi_tile_path),
                    'mask_path': self._abs(raw_mask_tile_path),
                })
                self.step2_profiler.record_tile_metadata(
                    profile_tile_id,
                    labels_count=n_kept,
                    output_path=self._abs(raw_mask_tile_path or mmap_path),
                )

                self.tile_done.emit(i, n_tiles, n_kept)
                _done_msg = (
                    f"✓ {self._unit_label(tiles, i)}  kept={n_kept} cells  "
                    f"total so far={global_id_offset}"
                )
                self.progress.emit(i + 1, n_tiles, _done_msg)
                log.info(_done_msg)
                stage_seconds["_profile_tile_id"] = profile_tile_id
                self._profile_tile_line(i, n_tiles, stage_seconds, n_kept, tile_shape)
                log.debug(f"  [MEM after write] {self._mem_snapshot()}")
                gc.collect()
                if self.recovery_npy_dir is None and use_gpu:
                    self._empty_torch_cache_if_available()
                log.debug("  [MEM after tile] " + self._mem_snapshot())

            if scheduler.prefetcher is not None:
                metrics = scheduler.prefetch_metrics()
                self.step2_profiler.log_tile_stage(None, "tile_prefetch_wait", metrics.get("prefetch_wait_seconds", 0.0), **metrics)
            self._close_tile_scheduler(scheduler)
            if self._cores_run() and not self._stop:
                self._fill_dapi(self.zarr_path, z, dapi_mmap, full_h, full_w, log)   # plan §3.3
            elif not self._stop:
                self._fill_skipped_dapi(self.zarr_path, z, tiles, skip_all, dapi_mmap, log)   # backlog 20

            # The Mesmer device status is read BEFORE the model goes: the
            # metadata below needs it, and `del model` used to leave that read
            # an unbound name (every whole-image Mesmer run then failed at its
            # very end; found in block N2, user-authorised fix).
            mesmer_device_status = (model.get("mesmer_device_status")
                                    if isinstance(model, dict) else None)
            if self.recovery_npy_dir is None:
                del model
                gc.collect()
                self._empty_torch_cache_if_available()
                log.info(f"All inference done. {self._mem_snapshot()}")

            if self._stop:
                # a Stop after the last tile: the seams are not decided, so
                # nothing is published (as a Stop during the tiles)
                self.error.emit('Stopped by user.')
                return
            if merger is not None:
                with self.step2_profiler.time_stage("seam_merge", method=self.method):
                    global_id_offset, seam_record = self._seam_finish(
                        merger, mmap, nuclei_mmap, nuclei_state, log, "")

            with self.step2_profiler.time_stage("merge_all_tiles", method=self.method, output_path=self._abs(mmap_path)):
                mmap.flush()
                dapi_mmap.flush()
                if nuclei_mmap is not None:
                    nuclei_mmap.flush()
            total_cells = int(global_id_offset)
            _out_msg = f"Inference done. Total cells: {total_cells:,}. Writing outputs…"
            self.progress.emit(n_tiles, n_tiles, _out_msg)
            log.info(_out_msg)

            del mmap, dapi_mmap
            if nuclei_mmap is not None:
                del nuclei_mmap
            gc.collect()

            mmap_ro      = np.memmap(mmap_path,      dtype='uint32', mode='r',
                                     shape=(full_h, full_w))
            dapi_mmap_ro = np.memmap(dapi_mmap_path, dtype='uint16', mode='r',
                                     shape=(full_h, full_w))
            nuclei_mmap_ro = None
            if keeps_nuclei and nuclei_mmap_path:
                nuclei_mmap_ro = np.memmap(nuclei_mmap_path, dtype='uint32', mode='r',
                                           shape=(full_h, full_w))

            CHUNK_ROWS = 4096
            n_chunks   = -(-full_h // CHUNK_ROWS)

            out_zarr_path = os.path.join(self.output_dir, 'global_mask.zarr')
            out_z = zarr.open(
                out_zarr_path, mode='w',
                shape=(full_h, full_w),
                dtype='uint32',
                chunks=(1024, 1024),
            )
            with self.step2_profiler.time_stage("write_mask_zarr", method=self.method, output_path=self._abs(out_zarr_path)):
                for ci, y in enumerate(range(0, full_h, CHUNK_ROWS)):
                    y1 = min(y + CHUNK_ROWS, full_h)
                    out_z[y:y1, :] = mmap_ro[y:y1, :]
                    self.progress.emit(n_tiles, n_tiles,
                                       f'Writing mask zarr… chunk {ci+1}/{n_chunks}')
            self.progress.emit(n_tiles, n_tiles, '✓ mask zarr written')
            log.info(f"zarr → {out_zarr_path}  {self._mem_snapshot()}")

            ome_path = os.path.join(self.output_dir, 'global_mask.ome.tiff')
            self.progress.emit(n_tiles, n_tiles, 'Writing global mask OME-TIFF…')
            with self.step2_profiler.time_stage("export_mask_ome_tiff", method=self.method, output_path=self._abs(ome_path)):
                write_tiled_ome_tiff(ome_path, mmap_ro, np.float32)
            self.progress.emit(n_tiles, n_tiles, '✓ global mask OME-TIFF written')
            log.info(f"mask OME-TIFF → {ome_path}  {self._mem_snapshot()}")

            global_dapi_path = os.path.join(self.output_dir, 'global_dapi.ome.tiff')
            self.progress.emit(n_tiles, n_tiles, 'Writing global DAPI OME-TIFF…')
            with self.step2_profiler.time_stage("export_ome_tiff", method=self.method, output_path=self._abs(global_dapi_path)):
                write_tiled_ome_tiff(global_dapi_path, dapi_mmap_ro)
            self.progress.emit(n_tiles, n_tiles, '✓ global DAPI OME-TIFF written')
            log.info(f"DAPI OME-TIFF → {global_dapi_path}  {self._mem_snapshot()}")

            nuclei_ome_path = ""        # no nuclei OME-TIFF (Block N2); Mesmer metadata names it
            nuclei_zarr_path = ""
            nuclei_table_path = ""
            if keeps_nuclei and nuclei_mmap_ro is not None:
                nuclei_zarr_path, nuclei_table_path = self._nuclei_finish(
                    nuclei_state, nuclei_mmap_ro, full_h, full_w, "")
                del nuclei_mmap_ro

            self._record_step2_geometry(full_h, full_w, nuclei_zarr_path, out_zarr_path)
            pyramids = self._write_label_pyramids(out_zarr_path, nuclei_zarr_path, None,
                                                  full_h, full_w)
            label_store = self._label_store(out_zarr_path, nuclei_zarr_path, nuclei_table_path,
                                            total_cells, nuclei_state, (full_h, full_w),
                                            seam=seam_record, regions=self._regions_write("", merger))
            self._log_nuclei("", label_store)
            if keeps_nuclei and nuclei_mmap_path and os.path.exists(nuclei_mmap_path):
                os.remove(nuclei_mmap_path)

            del mmap_ro, dapi_mmap_ro
            gc.collect()
            self.__dict__.setdefault("_merge_scratch", []).extend([mmap_path, dapi_mmap_path])  # removed on success
            log.debug(f"[MEM final] {self._mem_snapshot()}")

            meta = {
                'mode':           'full_wsi',
                'label_pyramid':  pyramids,
                'label_store':    label_store,
                'nuclei_zarr_path': self._abs(nuclei_zarr_path),
                'nuclei_cell_table_path': self._abs(nuclei_table_path),
                'result_id':      self.result_id,
                'method':         self.method,
                'display_name':   self.seg_config.get("display_name", self.method),
                'output_dir':     self._abs(self.output_dir),
                'project_output_dir': self._abs(self.project_output_dir),
                'zarr_path':      self._abs(out_zarr_path),
                'fused_zarr_path': self._abs(self.zarr_path),
                'input_zarr':      self._abs(self.zarr_path),
                'source_zarr':     self._abs(self.zarr_path),
                'ome_tiff':       self._abs(ome_path),
                'mask_path':      self._abs(ome_path),
                'global_dapi':    self._abs(global_dapi_path),
                'dapi_path':      self._abs(global_dapi_path),
                'tile_dir':       self._abs(tile_dir),
                'tiles_dir':       self._abs(tile_dir),
                'total_cells':    total_cells,
                'image_shape':    [full_h, full_w],
                'tile_grid':      None if self._cores_run() else [self.n_rows, self.n_cols],
                **({'layout': 'cores'} if self._cores_run() else {}),
                'overlap_px':     self._part_overlap() if self._cores_run() else self.overlap_px,
                'tile_strategy':   self._step2_engine_meta(),
                'tile_strategy_mode': self._tile_strategy_info.get("tile_strategy_mode", "manual"),
                'suggested_tile_h': self._tile_strategy_info.get("suggested_tile_h"),
                'suggested_tile_w': self._tile_strategy_info.get("suggested_tile_w"),
                'actual_tile_h':   self._tile_strategy_info.get("actual_tile_h"),
                'actual_tile_w':   self._tile_strategy_info.get("actual_tile_w"),
                'estimated_tile_mpx': self._tile_strategy_info.get("estimated_tile_mpx"),
                'tile_stats':     tile_stats,
                'seg_config':     self.seg_config,
                'cp_params':      self.seg_config,
                'config_path':    self._abs(config_path),
                'created_at':     datetime.now().isoformat(),
            }
            if self.method in (MESMER_WHOLE_CELL, MESMER_NUCLEI, MESMER_NUCLEAR_GUIDED):
                meta.update(mesmer_metadata(
                    self.method,
                    self.seg_config,
                    mesmer_device_status,
                    output_mask_path=self._abs(ome_path),
                    extra={
                        "nuclei_mask_path": self._abs(nuclei_ome_path),
                        "whole_cell_mask_path": self._abs(ome_path) if self.method != MESMER_NUCLEI else "",
                    },
                ))
            fusion_path = self._fusion_source_path()
            meta["fused_zarr_path"] = fusion_path
            meta["input_zarr"] = fusion_path
            meta["source_zarr"] = fusion_path
            meta["paths"] = {
                "dapi_ome": self._abs(global_dapi_path),
                "mask_ome": self._abs(ome_path),
                "mask_zarr": self._abs(out_zarr_path),
                "fusion_zarr": fusion_path,
                "corrected_channels_zarr": self._multichannel_source_path(),
                "raw_ome": "",
            }
            runtime_meta = self._finish_runtime_monitor()
            meta["runtime"] = runtime_meta
            meta["seg_engine"] = self._engine_meta
            if getattr(self, "_regions", None) is not None:
                meta["regions_run"] = self._regions_run_meta()
            meta_path = os.path.join(self.output_dir, 'segmentation_meta.json')
            with self.step2_profiler.time_stage("write_segmentation_meta", method=self.method, output_path=self._abs(meta_path)):
                write_json_atomic(meta_path, meta)              # block A6 G2
            self._write_run_metadata(meta)
            if self._stop:                               # a Stop while the outputs were written:
                if getattr(self, "_channel_store", None) is not None:   # nothing is published
                    self._channel_store.close()
                self._close_active_tile_scheduler()
                self.error.emit('Stopped by user.')
                return
            if self.roi_dir and self.roi_id:
                self._rm_publish_segment_run()
                register_segmentation_run(self.output_dir, meta)           # block A3

            log.info(
                f"=== Segmentation complete ===  "
                f"total_cells={total_cells:,}  "
                f"output={self.output_dir}"
            )
            log.info(f"Final memory: {self._mem_snapshot()}")
            self._record_engine_metrics()
            profile_summary = self.step2_profiler.finalize()
            self._profile_summary(profile_summary)
            if getattr(self, "_channel_store", None) is not None:
                self._channel_store.close()
            self._close_active_tile_scheduler()
            self._drop_merge_scratch(*self._merge_scratch)
            self.job_finished.emit(self.output_dir, total_cells)

        except Exception as exc:
            self._close_active_tile_scheduler()     # its reads settle before the answer
            self._finish_runtime_monitor()
            self._record_engine_metrics()
            profile_summary = self.step2_profiler.finalize()
            self._profile_summary(profile_summary)
            if getattr(self, "_channel_store", None) is not None:
                self._channel_store.close()
            if isinstance(exc, _ContractStopped):
                if self._logger:
                    self._logger.info("Stopped by user; nothing registered.")
                self.error.emit('Stopped by user.')
                return
            tb = traceback.format_exc()
            if self._logger:
                self._logger.critical("FATAL ERROR:\n" + tb)
                try:
                    self._logger.critical(
                        f"Memory at crash: {self._mem_snapshot()}"
                    )
                except Exception:
                    pass
            self.error.emit(user_error or tb)
        finally:
            if len(self.rois or []) > 1:
                self._regions = None
            self._close_active_tile_scheduler()
            self._cleanup_nuclei_partials()
            self._close_contract_engine()
