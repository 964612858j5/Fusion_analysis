"""
block01/workers/feature_extract_worker.py — Step4's per-object quantification
(blocks S4-1, S4-2).

One region of one Step2 run: its LabelStore labels, every slide channel read
from where Step0 decided (`core/quant_sources.py`, fail-closed), a streaming
pass per channel group (`core/quant_engine.py`). Writes

  <base>.h5ad             ONE AnnData, one row per primary object (a cell; a
                          nucleus in a nuclei-only run): X = the primary
                          region's first chosen statistic, layers
                          "<region>_<stat>" (X's included), obs = id,
                          morphology, nuclear summary, var = channel sources
  <base>.csv              only when asked: the same table, streamed
  <base>_provenance.json  what was quantified from where, and how

all through `*.partial` files renamed only when everything is written; a
failure or a Stop leaves none of them (nor the on-disk feature sink).
"""

import dataclasses
import datetime
import json
import os
import shutil
import subprocess
import time
import traceback

import numpy as np

from ..qt.QtCore import QThread, Signal

from ..core import quant_engine as qe
from ..core import quant_sources as qs
from ..core.provenance import register_step4
from ..core.regions import quant_apply as qa
from ..utils import run_store

INTEGER_COLUMNS = qe.INTEGER_COLUMNS
EMPTY_IDS_LISTED_UP_TO = 1000
CSV_BLOCK_ROWS = 65536
H5AD_BLOCK_ROWS = 65536
#: threads of the Rust CSV formatter (it gains little beyond ~16) and the
#: rows it formats at once (a part of a sink block: their text is in memory)
CSV_THREADS = max(1, min(16, os.cpu_count() or 1))
CSV_RUST_BLOCK_ROWS = 16384


def _csv_formatter():
    """The viewer core's `format_csv_rows` (plan docs/v17_step4_x_stream_plan.md
    §1 B), or None: an older or missing core keeps NumPy's `savetxt`, the
    same characters, slower."""
    try:
        import fusion_viewer_core
        return getattr(fusion_viewer_core, "format_csv_rows", None)
    except Exception as exc:                   # noqa: BLE001 -- any import failure: savetxt
        print(f"[Step4] CSV written by NumPy (viewer core unavailable: {exc})")
        return None


def output_base(file_prefix=None):
    p = (file_prefix or "").strip()
    return f"{p}_cell_features" if p else "cell_features"


#: the folder name that stands for "a new quant run" (block RM §5): Step4
#: makes ``<workspace>/runs/quant_<stamp>/`` when it starts -- the stamp is
#: the moment Run is pressed, so it cannot be shown before (acceptance
#: 2026-10-05: say so, and show the real folder once it exists).
NEW_QUANT_RUN = "quant_<date_time of Run>"


#: the folder of one output for every ROI of a run
ALL_ROIS_FOLDER = "All_ROIs"


def default_output_dir(job_or_run_dir, roi_name=None, workspace=None, run_id=None, all_rois=False):
    """A published segment run of a block-RM workspace:
    ``<workspace>/runs/quant_<date_time of Run>/<region>/`` -- a new quant
    run, made when Step4 starts (`all_rois` and several regions: `All_ROIs`). Otherwise
    `<workspace>/step4/quantification_runs/<segmentation_run_id>/<region>/`."""
    run_dir = ""
    if isinstance(job_or_run_dir, qs.QuantJob):
        job = job_or_run_dir
        workspace, run_id, roi_name = job.workspace, job.run_id, job.roi_name
        run_dir = job.run_dir
        if all_rois and len(qs.run_regions(qs.open_run(run_dir))) > 1:
            roi_name = ALL_ROIS_FOLDER
    if run_dir and run_store.kind_of(run_dir) == "segment" and run_store.is_done(run_dir):
        return os.path.join(workspace, run_store.RUNS_DIR, NEW_QUANT_RUN,
                            qs.region_folder(roi_name))
    return os.path.join(workspace, "step4", "quantification_runs", str(run_id),
                        qs.region_folder(roi_name))


def _git_commit():
    """The process's code version, `-dirty` marked (review fixes §6c)."""
    from ..core import provenance as prov
    return prov.git_commit() or None


def _peak_rss_bytes():
    try:
        import resource
        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
    except (ImportError, AttributeError, ValueError):
        pass
    try:                                    # Windows: no `resource`; the peak working set
        import psutil
        return int(psutil.Process().memory_info().peak_wset)
    except Exception:                       # noqa: BLE001 -- a record field, not the result
        return None


def _csv_text(values):
    """One text column as CSV fields: quoted when it holds a comma, a quote
    or a line break (RFC 4180)."""
    out = []
    for v in values:
        t = str(v)
        if any(ch in t for ch in ',"\n\r'):
            t = '"' + t.replace('"', '""') + '"'
        out.append(t)
    return np.asarray(out, dtype=object)


def _region_csv_columns(frame):
    """(names, per-column formatter) of the Regions obs columns, in order."""
    out = []
    for name in frame.columns:
        col = frame[name]
        kind = col.dtype.kind
        if kind == "b":
            fmt = lambda v: np.where(np.asarray(v, bool), "True", "False").astype(object)   # noqa: E731
        elif kind in "iu":
            fmt = lambda v: np.asarray([f"{int(x)}" for x in v], dtype=object)              # noqa: E731
        elif kind == "f":                      # lossless: the shortest text that reads back the same
            fmt = lambda v: np.asarray([repr(float(x)) for x in v], dtype=object)           # noqa: E731
        else:
            fmt = _csv_text
        out.append((name, fmt))
    return out


def _write_csv(path, result, regions_frame=None, append=False):
    """The table, a row block at a time from the sink. With Regions (F4-4)
    every obs column of the h5ad is written too, text as text, right after
    the id. `append`: the next ROI's rows, no header."""
    names = result.columns
    # Lossless (docs/v17_review_fixes_plan.md §5): the CSV is float64 by
    # contract and `%.17g` reads back the same float64; `%.6g` cut centroids
    # above 1e6 px by up to ten pixels.
    fmt = ["%d" if c in INTEGER_COLUMNS else "%.17g" for c in names]
    n = int(result.ids.size)
    extra = _region_csv_columns(regions_frame) if regions_frame is not None else []
    rust = _csv_formatter()
    integer = [c in INTEGER_COLUMNS for c in names]
    # `newline=""`: "\n" written as it is on every system -- a text cell's own
    # line break included (Windows' text mode made it "\r\n": another value)
    with open(path, "a" if append else "w", encoding="utf-8", newline="") as f:
        if not append:
            f.write(",".join([names[0]] + [e[0] for e in extra] + names[1:]) + "\n")
        if rust is not None:
            f.flush()                          # the header, before the bytes below
            _write_csv_rows_rust(f.buffer, result, n, len(names), integer, extra,
                                 regions_frame, rust)
            return
        for r0 in range(0, n, CSV_BLOCK_ROWS):
            r1 = min(n, r0 + CSV_BLOCK_ROWS)
            block = result.block(r0, r1)
            if not extra:
                np.savetxt(f, block, delimiter=",", fmt=fmt)
                continue
            import io
            buf = io.StringIO()
            np.savetxt(buf, block, delimiter=",", fmt=fmt)
            lines = buf.getvalue().splitlines()
            texts = [fn(regions_frame[name].to_numpy()[r0:r1]) for name, fn in extra]
            for i, line in enumerate(lines):
                head, _, rest = line.partition(",")
                cells = [head] + [t[i] for t in texts] + ([rest] if rest else [])
                f.write(",".join(cells) + "\n")


def _write_rows(group, name, n, c, dtype, read):
    """`group[name]`: an (n, c) `dtype` array filled a row block at a time
    from `read(r0, r1)` -- the on-disk layout anndata reads (encoding-type
    array, version 0.2.0). A zero-row array has no chunks (F4-4)."""
    ds = group.create_dataset(name, shape=(n, c), dtype=dtype,
                              chunks=(max(1, min(n, H5AD_BLOCK_ROWS)), max(1, c)) if n else None)
    ds.attrs["encoding-type"] = "array"
    ds.attrs["encoding-version"] = "0.2.0"
    for r0 in range(0, n, H5AD_BLOCK_ROWS):
        r1 = min(n, r0 + H5AD_BLOCK_ROWS)
        ds[r0:r1] = read(r0, r1).astype(dtype)


def _merge_array_blocks(destination, name, parts, rows, should_stop=None, allow_missing=False):
    """Append row-aligned HDF5 arrays without loading a whole matrix."""
    if len(parts) != len(rows):
        raise ValueError("ROI row counts do not match the parts")
    source = next((part[name] for part in parts if name in part), None)
    if source is None:
        raise ValueError(f"missing array in every ROI: {name}")
    shape = (sum(rows),) + source.shape[1:]
    chunks = ((min(shape[0], H5AD_BLOCK_ROWS),) + source.shape[1:]
              if shape[0] and all(shape[1:]) else None)
    target = destination.create_dataset(name, shape=shape, dtype=source.dtype, chunks=chunks)
    for key, value in source.attrs.items():
        target.attrs[key] = value
    offset = 0
    for part, count in zip(parts, rows):
        array = part.get(name)
        if array is None and not allow_missing:
            raise ValueError(f"missing ROI array: {name}")
        if array is not None and (array.shape[0] != count or array.shape[1:] != shape[1:]):
            raise ValueError(f"inconsistent ROI array: {name}")
        for start in range(0, count, H5AD_BLOCK_ROWS):
            if should_stop is not None and should_stop():
                raise qe.QuantStopped()
            end = min(start + H5AD_BLOCK_ROWS, count)
            target[offset + start:offset + end] = 0 if array is None else array[start:end]
        offset += count
    return target


def _merge_obs_column(destination, name, parts, rows, should_stop=None):
    """Write one unioned obs column, retaining missing values and types."""
    import pandas as pd
    from anndata.io import read_elem, write_elem

    values = []
    missing = False
    for part, count in zip(parts, rows):
        if should_stop is not None and should_stop():
            raise qe.QuantStopped()
        if name in part:
            column = pd.Series(read_elem(part[name]))
            if len(column) != count:
                raise ValueError(f"inconsistent ROI obs column: {name}")
            values.append(column)
        else:
            missing = True
            values.append(None)
    present = [v for v in values if v is not None]
    if not present:
        raise ValueError(f"missing obs column in every ROI: {name}")
    first = present[0].dtype
    categorical = any(isinstance(v.dtype, pd.CategoricalDtype) for v in present)
    if categorical:
        categories = []
        for value in present:
            for item in (value.cat.categories if isinstance(value.dtype, pd.CategoricalDtype)
                         else value.dropna().unique()):
                if item not in categories:
                    categories.append(item)
        dtype = pd.CategoricalDtype(categories=categories)
    elif missing and pd.api.types.is_bool_dtype(first):
        dtype = 'boolean'
    elif missing and pd.api.types.is_integer_dtype(first):
        dtype = 'Int64'
    else:                                   # an integer column with a NaN in one ROI is float there
        dtype = np.result_type(*[v.dtype for v in present]) if all(
            isinstance(v.dtype, np.dtype) for v in present) else first
    absent = np.nan if pd.api.types.is_float_dtype(dtype) else pd.NA
    columns = [pd.Series(pd.array([absent] * count, dtype=dtype)) if value is None
               else value.astype(dtype) for value, count in zip(values, rows)]
    combined = pd.concat(columns, ignore_index=True)
    write_elem(destination, name, combined.array if categorical or pd.api.types.is_extension_array_dtype(dtype)
               else combined.to_numpy())


def _merge_index(destination, name, parts, roi_keys, should_stop=None):
    """The names `<roi key>:<label id>` of every part, by row blocks. Unique:
    the keys are, and the ids are within one ROI."""
    import h5py
    total = sum(p[p.attrs["_index"]].shape[0] for p in parts)
    target = destination.create_dataset(name, shape=(total,), dtype=h5py.string_dtype("utf-8"),
                                        chunks=(min(total, H5AD_BLOCK_ROWS),) if total else None)
    target.attrs["encoding-type"] = "string-array"
    target.attrs["encoding-version"] = "0.2.0"
    offset = 0
    for key, part in zip(roi_keys, parts):
        source = part[part.attrs["_index"]]
        for r0 in range(0, source.shape[0], H5AD_BLOCK_ROWS):
            if should_stop is not None and should_stop():
                raise qe.QuantStopped()
            block = source.asstr()[r0:r0 + H5AD_BLOCK_ROWS]
            target[offset:offset + len(block)] = [f"{key}:{name}" for name in block]
            offset += len(block)


def _merge_h5ad_parts(path, part_paths, roi_keys, columns, provenance, should_stop=None):
    """Merge H5AD parts by column and by row block."""
    from contextlib import ExitStack
    import h5py
    from anndata.io import read_elem, write_elem

    if len(part_paths) != len(roi_keys) or len(set(roi_keys)) != len(roi_keys):
        raise ValueError("ROI parts and keys do not match")
    with ExitStack() as stack:
        parts = [stack.enter_context(h5py.File(p, 'r')) for p in part_paths]
        out = stack.enter_context(h5py.File(path, 'w'))
        for key, value in parts[0].attrs.items():
            out.attrs[key] = value
        obs_parts = [p['obs'] for p in parts]
        rows = [p[p.attrs['_index']].shape[0] for p in obs_parts]
        shared = next((p for p, count in zip(parts, rows) if count), parts[0])
        shared.copy('var', out)
        obs = out.create_group('obs')
        obs.attrs['encoding-type'] = 'dataframe'
        obs.attrs['encoding-version'] = '0.2.0'
        obs.attrs['_index'] = '_index'
        obs.attrs['column-order'] = np.asarray(columns, dtype=h5py.string_dtype('utf-8'))
        _merge_index(obs, '_index', obs_parts, roi_keys, should_stop)
        for column in columns:
            _merge_obs_column(obs, column, obs_parts, rows, should_stop)
        _merge_array_blocks(out, 'X', parts, rows, should_stop)
        layers = out.create_group('layers')
        layers.attrs['encoding-type'] = 'dict'
        layers.attrs['encoding-version'] = '0.1.0'
        layer_parts = [p['layers'] for p in parts]
        layer_names = list(dict.fromkeys(k for p in layer_parts for k in p.keys()))
        for name in layer_names:
            _merge_array_blocks(layers, name, layer_parts, rows, should_stop,
                                allow_missing=name == qa.QC_LAYER)
        own = ('regions', 'regions_dropped', 'tma_cores', 'cores', 'seam_merge')
        uns = {k: read_elem(shared['uns'][k]) for k in shared['uns'] if k not in own}
        codes = next((p['uns']['measurement_qc_codes'] for p in parts if 'measurement_qc_codes' in p['uns']), None)
        if codes is not None:
            uns['measurement_qc_codes'] = read_elem(codes)
        uns['provenance_json'] = json.dumps(provenance)
        uns['regions_by_id'] = {}
        write_elem(out, 'uns', uns)
        for key, part in zip(roi_keys, parts):          # copied file to file, one ROI at a time
            if should_stop and should_stop():
                raise qe.QuantStopped()
            group = out['uns']['regions_by_id'].create_group(
                str(key).replace('%', '%25').replace('/', '%2F'))       # "/": an HDF5 path
            group.attrs['encoding-type'] = 'dict'
            group.attrs['encoding-version'] = '0.1.0'
            for name in own:
                if name in part['uns']:
                    part['uns'].copy(name, group)
        obsm = out.create_group('obsm')
        obsm.attrs['encoding-type'] = 'dict'
        obsm.attrs['encoding-version'] = '0.1.0'
        filled = [(p, o, key, count) for p, o, key, count in zip(parts, obs_parts, roi_keys, rows) if count]
        for name in shared['obsm']:                    # data frames; a ROI without rows has none
            source = shared['obsm'][name]
            blocks = [p['obsm'][name] for p, _o, _k, _c in filled]
            frame = obsm.create_group(name)
            for key, value in source.attrs.items():
                frame.attrs[key] = value
            index_name = source.attrs['_index']
            _merge_index(frame, index_name, [o for _p, o, _k, _c in filled],
                         [key for _p, _o, key, _c in filled], should_stop)
            for column in source.attrs['column-order']:
                _merge_obs_column(frame, column, blocks, [count for *_x, count in filled], should_stop)
        for name in ('varm', 'varp', 'obsp'):          # empty groups, as anndata writes them
            if name in shared:
                shared.copy(name, out)


def _write_csv_rows_rust(out, result, n, cols, integer, extra, regions_frame, rust):
    """The rows as savetxt would write them (`_write_csv`'s NumPy branch),
    formatted by the viewer core on `CSV_THREADS` threads. The sink is read
    by `CSV_BLOCK_ROWS` (its chunk rows); each block is formatted and
    written in parts of `CSV_RUST_BLOCK_ROWS` by one helper thread while the
    next block is read -- at most two blocks and one part's text in memory.
    Line ends "\n" on every system, as the text file writes them."""
    from concurrent.futures import ThreadPoolExecutor

    def emit(block, texts):
        out.write(rust(np.ascontiguousarray(block, np.float64).tobytes(), cols, integer, texts,
                       CSV_THREADS, "\n"))
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="step4-csv") as pool:
        pending = None
        for r0 in range(0, n, CSV_BLOCK_ROWS):            # the sink's own chunk rows
            r1 = min(n, r0 + CSV_BLOCK_ROWS)
            block = result.block(r0, r1)
            # a Regions field may hold a line break: kept as "\n", as the
            # text file (`newline=""`) writes it
            texts = [[str(t) for t in fn(regions_frame[name].to_numpy()[r0:r1])]
                     for name, fn in extra]
            for s0 in range(0, r1 - r0, CSV_RUST_BLOCK_ROWS):
                s1 = min(r1 - r0, s0 + CSV_RUST_BLOCK_ROWS)
                if pending is not None:
                    pending.result()           # its error, if any, is this write's
                pending = pool.submit(emit, block[s0:s1], [t[s0:s1] for t in texts])
            del block, texts
        if pending is not None:
            pending.result()


def _write_h5ad(path, job, result, prov, regions=None):
    """ONE AnnData: a skeleton (obs, var, uns) written by anndata, then X and
    every layer appended with h5py a row block at a time from the sink
    (`_write_rows`) -- no step holds X or the layers whole in memory
    (docs/v17_step4_x_stream_plan.md)."""
    import anndata as ad
    import h5py
    import pandas as pd
    obs = pd.DataFrame({result.id_column: result.ids.astype(np.int64)},
                       index=pd.Index(result.ids.astype(str)))
    for name, values in result.obs.items():
        if name in INTEGER_COLUMNS and np.isfinite(values).all():
            obs[name] = values.astype(np.int64)
        else:
            obs[name] = np.asarray(values, np.float64)
    if regions is not None:                    # F4-4: typed Regions columns right after the id
        rin, frame = regions
        obs = pd.concat([obs[[result.id_column]], frame, obs.drop(columns=[result.id_column])],
                        axis=1)
    roi_name = "Full WSI" if qs.open_run(job.run_dir).meta.get("mode") == "full_wsi" else job.roi_name
    obs.insert(1 + (len(frame.columns) if regions is not None else 0), "roi_name",
               pd.Categorical([roi_name] * len(obs)))
    var = pd.DataFrame(index=pd.Index([c.name for c in job.channels]))
    var["slide_index"] = [int(c.index) for c in job.channels]
    var["decision"] = [c.decision for c in job.channels]
    var["source"] = [c.kind for c in job.channels]
    var["correction_method"] = [str((c.identity or {}).get("correction_method") or "")
                                for c in job.channels]
    var["correction_param"] = [str((c.identity or {}).get("correction_param_value") or "")
                               for c in job.channels]
    adata = ad.AnnData(X=None, obs=obs, var=var)       # X: appended below, by row blocks
    adata.uns["primary_object"] = result.regions[0]
    adata.uns["primary_compartment"] = result.regions[0]
    adata.uns["X_statistic"] = result.stats[0]
    adata.uns["statistics"] = list(result.stats)
    adata.uns["expression_regions"] = list(result.regions)
    adata.uns["morphology_version"] = qe.MORPHOLOGY_VERSION
    adata.uns["perimeter_definition"] = qe.PERIMETER_DEFINITION
    adata.uns["seam_merge"] = dict(job.seam_merge) if job.seam_merge else "absent"
    adata.uns["provenance_json"] = json.dumps(prov)
    adata.uns["perimeter"] = dict(qe.PERIMETER_RECORD)
    if result.dist_markers:
        adata.uns["distribution_markers"] = list(result.dist_markers)
        adata.uns["distribution_statistics"] = list(result.dist_stats)
    if regions is not None:
        rin, _frame = regions
        adata.uns["regions"] = qa.uns_regions(rin)
        adata.uns["regions_dropped"] = qa.regions_dropped(rin)
        adata.uns["measurement_qc_codes"] = dict(qa.QC_CODES)
        if rin.tma:
            adata.uns["tma_cores"] = qa.tma_cores_frame(result, rin)
        elif rin.has_cores:                     # cores found without a map sheet (backlog 11)
            adata.uns["cores"] = qa.cores_frame(result, rin)
    adata.write_h5ad(path)
    del adata
    n, c = int(result.ids.size), len(job.channels)
    with h5py.File(path, "a") as f:
        _write_rows(f, "X", n, c, np.float32,
                    lambda r0, r1: result.sink.read(result.x_layer, r0, r1))
        group = f.require_group("layers")
        written = [(name, "f4") for name in result.layers]
        if regions is not None:
            written.append((qa.QC_LAYER, "u1"))          # F4-4: uint8 codes, uns measurement_qc_codes
        for name, dtype in written:
            _write_rows(group, name, n, c, dtype,
                        lambda r0, r1, name=name: result.sink.read(name, r0, r1))
        # block S4-3: distribution statistics of the chosen markers, one
        # DataFrame per region x statistic (columns = the markers), written
        # one at a time
        if result.dist_markers:
            from anndata.io import write_elem
            index = pd.Index(result.ids.astype(str))
            for region in result.regions:
                for stat in result.dist_stats:
                    values = result.sink.read(f"dist_{region}_{stat}").astype(np.float32)
                    frame = pd.DataFrame(values, index=index, columns=list(result.dist_markers))
                    write_elem(f.require_group("obsm"), f"{region}_{stat}", frame)
                    del frame, values


class SpatialDataExportError(RuntimeError):
    """The export script failed; its reason is for the user."""


SPATIALDATA_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "scripts", "export_spatialdata.py")


def _spatialdata_shapes(rin):
    """The Regions the run applied, for the export's `regions` shapes: every
    core of the snapshot (`display_cores`: each piece its own ring, never the
    bridged analysis outline) and every exclusion (rings split back with
    `split_keyhole`). Polygons are [x, y] slide pixels."""
    if rin is None:
        return []
    from ..core.regions.display import split_keyhole
    out = []
    for c in rin.snapshot.get("display_cores") or []:
        out.append({"kind": "core", "uid": str(c.get("uid", "")), "position_key": c.get("position_key") or "",
                    "name": c.get("name") or "", "run": bool(c.get("run")), "rings": c.get("polygons") or []})
    for e in rin.snapshot.get("exclusions") or []:
        if len(e.get("polygon") or []) >= 3:
            out.append({"kind": "exclusion", "uid": str(e.get("uid", "")), "position_key": "",
                        "name": str(e.get("type", "")), "run": not e.get("seg_invalid", False),
                        "rings": split_keyhole(e["polygon"])})
    return out


def _export_spatialdata(python, h5_partial, out_partial, job, rin, should_stop, job_path):
    """Run `scripts/export_spatialdata.py` under `python` (another
    environment's, docs/v17_spatialdata_export_plan.md) on the finished
    `.partial` h5ad. Stop terminates the child and waits for it. Returns the
    script's JSON record; raises QuantStopped or SpatialDataExportError."""
    def spec_of(job, h5ad, rin, suffix=""):
        nuclei_only = job.compartment == qs.NUCLEUS
        primary = {"name": ("nucleus_labels" if nuclei_only else "cell_labels") + suffix,
                   "path": job.label_path, "instance_key": "nucleus_id" if nuclei_only else "cell_id"}
        secondary = ([{"name": "nucleus_labels" + suffix, "path": job.nucleus_path}]
                     if job.has_nuclei else [])
        pixel_um = rin.pixel_um if rin is not None else qa._pixel_size(job)
        labels = {"cell": job.label_path} if not nuclei_only else {"nucleus": job.label_path}
        if job.has_nuclei:
            labels["nucleus"] = job.nucleus_path
        return {"h5ad": h5ad, "primary": primary, "secondary": secondary,
                "bbox": [int(v) for v in job.bbox], "pixel_um": list(pixel_um) if pixel_um else None,
                "shapes": _spatialdata_shapes(rin), "min_side": 256,
                "uns": {"ome_tiff": job.slide, "source_labels": labels,
                        "source_images": _source_images(job)}}
    if isinstance(job, list):                    # [(roi key, job, the ROI's own h5ad), ...]
        specs, used = [], set()
        for key, roi_job, part in job:
            # SpatialData names: letters, digits, "_", "-", "."; no "." at a folder's end (Windows)
            base = suffix = "".join(ch if ch.isalnum() or ch in "_-." else "_"
                                    for ch in roi_job.roi_name).rstrip(".") or "roi"
            n = 2
            while suffix.casefold() in used:
                suffix, n = f"{base}_{n}", n + 1
            used.add(suffix.casefold())
            specs.append(part + ".json")         # a file per ROI: its outlines are not kept in memory
            try:
                with open(specs[-1], "w", encoding="utf-8") as f:
                    json.dump({**spec_of(roi_job, part, qa.load_regions(roi_job), "_" + suffix),
                               "suffix": suffix, "obs_prefix": f"{key}:", "roi_name": roi_job.roi_name}, f)
            except OSError as exc:
                raise SpatialDataExportError(f"{roi_job.roi_name} — the SpatialData export failed: {exc}") from exc
        spec = {"out": out_partial, "rois": specs}
    else:
        spec = {**spec_of(job, h5_partial, rin), "out": out_partial}
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(spec, f)
    proc = subprocess.Popen([python, "-I", SPATIALDATA_SCRIPT, job_path],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if should_stop is not None and should_stop():
                    raise qe.QuantStopped()
    except BaseException:
        proc.terminate()                         # Stop or an error here: the child goes first
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        raise
    record = {}
    for line in reversed(out.strip().splitlines()):
        try:
            record = json.loads(line)
            break
        except ValueError:
            continue
    if proc.returncode != 0 or not record.get("ok"):
        why = record.get("error") or (err.strip().splitlines() or ["no output"])[-1]
        named = f"{record['roi_name']} — " if record.get("roi_name") else ""
        raise SpatialDataExportError(f"{named}the SpatialData export failed: {why}")
    return record


def _source_images(job):
    """`uns["source_images"]` of the export (plan §1): the slide (path and
    file identity) and, per channel, what Step4 measured -- the slide or
    Step0's corrected product (path, array, its recorded identity)."""
    try:
        st = os.stat(job.slide)
        slide = {"path": job.slide, "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}
    except OSError:
        slide = {"path": job.slide}
    # keyed by position ("0", "1", ...), the name a value: a channel name
    # may hold "/", which zarr / AnnData read as a path separator
    return {"slide": slide,
            "channels": {str(k): {"name": c.name, "slide_index": int(c.index), "source": c.kind,
                                  "path": c.path, "array": c.array or "",
                                  "identity_json": json.dumps(c.identity or {}, sort_keys=True,
                                                              default=str)}
                         for k, c in enumerate(job.channels)}}


def _remove(path):
    """A file or a directory (the SpatialData zarr)."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.lexists(path):
        os.remove(path)


def _provenance(job, result, stats, reader, settings, timing, outputs, seconds, features):
    empty = [int(v) for v in result.empty_label_ids]
    prov = {
        "schema": "block01.step4.quantification",
        "schema_version": 1,
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "git_commit": _git_commit(),
        "morphology_version": qe.MORPHOLOGY_VERSION,
        "perimeter_definition": qe.PERIMETER_DEFINITION,
        "primary_compartment": job.compartment,
        "primary_object": result.regions[0],
        "statistics": list(stats),
        "expression_regions": list(result.regions),
        "features": sorted(features),
        "X": result.x_layer,
        "layers": list(result.layers),
        "nuclei": ({"path": job.nucleus_path, "table": job.table_path, "n_nuclei": job.n_nuclei,
                    "nucleus_pixels_outside_their_cell": result.nucleus_outside}
                   if job.has_nuclei else None),
        "seam_merge": job.seam_merge or "absent",
        "perimeter": dict(qe.PERIMETER_RECORD),
        "distribution": result.distribution,
        "segmentation_run": {"run_id": job.run_id, "run_dir": job.run_dir,
                             "method": job.method, "workspace": job.workspace},
        "region": {"roi_name": job.roi_name, "bbox_fullres": list(job.bbox),
                   "shape": list(job.shape)},
        "label_store": {"path": job.label_path, "compartment": job.compartment,
                        "n_objects": job.n_objects},
        "max_label_id": result.max_label_id,
        "n_valid_cells": int(result.cell_ids.size),
        "n_empty_labels": len(empty),
        "slide": job.slide,
        "step0": job.step0,
        "channels": [{"name": c.name, "slide_index": c.index, "decision": c.decision,
                      "source": c.kind, "path": c.path, "array": c.array or None,
                      "identity": c.identity or None} for c in job.channels],
        "reads": dict(reader.reads),
        "raw_reader": reader.raw_mode,
        "backend": "numba",
        "settings": {"tile": settings.tile, "batch_bytes": settings.batch_bytes,
                     "read_threads": settings.read_threads,
                     "compute_threads": settings.compute_threads,
                     "queue_depth": settings.queue_depth,
                     "accumulator_budget": settings.accumulator_budget,
                     "sink_dtype": settings.sink_dtype},
        "channel_groups": result.channel_groups,
        "timing_seconds": {k: (round(v, 3) if isinstance(v, float) else v)
                           for k, v in timing.items()},
        "total_seconds": round(seconds, 3),
        "process_peak_rss_bytes": _peak_rss_bytes(),
        "outputs": outputs,
    }
    if len(empty) <= EMPTY_IDS_LISTED_UP_TO:
        prov["empty_label_ids"] = empty
    return prov


def run_extraction(run_path, output_dir, roi_name=None, statistics=None, regions=None,
                   features=("morphology",), write_csv=False, file_prefix=None,
                   open_slide=None, settings=None, progress=None, should_stop=None,
                   distribution=None, markers=None, spatialdata=False, spatialdata_python=None,
                   all_rois=False):
    """Quantify one region and write its outputs: {"h5ad", "csv" (or None),
    "spatialdata" (or None), "provenance"}. `spatialdata`: also a SpatialData
    zarr, written by `spatialdata_python` (else `utils.spatialdata_python`). Raises QuantSourceError (nothing quantified),
    QuantStopped, or any I/O error -- never leaving a `*.partial`, the sink or
    half an output behind."""
    t_start = time.perf_counter()
    settings = settings or qe.QuantSettings()
    if write_csv and settings.sink_dtype != "f8":
        # the CSV keeps full precision (S4-1's numbers, character for
        # character); the h5ad's layers are still written as float32
        settings = dataclasses.replace(settings, sink_dtype="f8")
    stats = qe.normalize_statistics(statistics or qe.FAST_STATS)
    features = set(features or ())
    jobs, skipped = (qs.resolve_run_jobs(run_path, open_slide) if all_rois else (None, []))
    if jobs and len(jobs) > 1:
        from types import SimpleNamespace
        sd_python, sd_version = None, None
        if spatialdata:
            from ..utils import spatialdata_python as sdp
            if spatialdata_python:
                ok, info = sdp.check(spatialdata_python)
                sd_python, sd_version = (spatialdata_python, info) if ok else (None, info)
            else:
                sd_python, sd_version = sdp.find()
            if sd_python is None:
                raise ValueError(f"no Python with spatialdata for the SpatialData export ({sd_version})")
        if qe.normalize_distribution(distribution) and not markers:
            raise ValueError("distribution statistics need at least one marker")
        region_columns = []
        for _key, candidate in jobs:
            try:
                if not candidate.has_nuclei and "nuclear_summary" in features:
                    raise ValueError("this run has no nuclei beside its cells: "
                                     "nucleus / cytoplasm are not available")
                qe.normalize_regions(regions or [], candidate)
                unknown = [m for m in (markers or []) if m not in [c.name for c in candidate.channels]]
                if unknown:
                    raise ValueError(f"not a channel of this slide: {unknown}")
                facts = qa.load_regions(candidate)
                if facts is not None:
                    empty = SimpleNamespace(ids=np.array([], dtype=np.int64))
                    for column in qa.obs_frame(empty, facts, candidate.run_id).columns:
                        if column not in region_columns:
                            region_columns.append(column)
                del facts
            except (ValueError, qa.RegionsInputError) as exc:
                raise ValueError(f"{candidate.roi_name} — {exc}") from exc
        import pandas as pd
        import h5py
        import tempfile
        first = jobs[0][1]
        base = output_base(file_prefix)
        quant_run, active, temp_dir, sd_job = '', None, None, None
        finals, renamed, kept, made_dir, published = [], [], [], False, False
        try:
            if run_store.kind_of(first.run_dir) == 'segment' and run_store.is_done(first.run_dir):
                quant_run = run_store.new_run(run_store.roi_dir_of(first.run_dir), 'quant')
                output_dir = os.path.join(quant_run, ALL_ROIS_FOLDER)
            else:
                cur = os.path.abspath(output_dir)
                while cur != os.path.dirname(cur):
                    if run_store.kind_of(cur) and run_store.is_done(cur):
                        raise ValueError(f"{output_dir} lies inside a published result "
                                         f"({os.path.basename(cur)}); choose another folder")
                    cur = os.path.dirname(cur)
            made_dir = not os.path.isdir(output_dir)
            h5_path = os.path.join(output_dir, base + '.h5ad')
            csv_path = os.path.join(output_dir, base + '.csv') if write_csv else None
            prov_path = os.path.join(output_dir, base + '_provenance.json')
            sd_path = os.path.join(output_dir, base + '.spatialdata.zarr') if spatialdata else None
            sd_job = os.path.join(output_dir, f'.{base}_spatialdata_job.json')
            finals = [p for p in (h5_path, csv_path, sd_path, prov_path) if p]
            os.makedirs(output_dir, exist_ok=True)
            temp_dir = tempfile.mkdtemp(prefix='.roi_parts_', dir=output_dir)
            records, part_paths, total_rows = [], [], 0
            outside, empty_labels = {}, 0
            prov = None
            for index, (key, job) in enumerate(jobs):
                active = job.roi_name
                if should_stop and should_stop():
                    raise qe.QuantStopped()
                rin = qa.load_regions(job)
                reader = qs.JobReader(job, read_threads=settings.read_threads)
                sink = os.path.join(temp_dir, 'sink')
                try:
                    def roi_progress(done, total, message):
                        if progress:
                            progress(index * 1000 + int(1000 * done / max(1, total)),
                                     len(jobs) * 1000,
                                     f'ROI {index + 1} of {len(jobs)} · {job.roi_name} — {message}')
                    result, timing = qe.quantify(job, reader, stats, regions=regions,
                        features=features, sink_path=sink, settings=settings,
                        progress=roi_progress, should_stop=should_stop,
                        # the distribution pass cannot run on a ROI without one object
                        distribution=distribution if job.n_objects else None,
                        markers=markers if job.n_objects else None)
                finally:
                    reader.close()
                regions_out, qc_stats = None, None
                if rin is not None:
                    qc_stats = qa.apply_measurement_qc(result, rin, should_stop=should_stop)
                    regions_out = (rin, qa.obs_frame(result, rin, job.run_id))
                outputs = {'h5ad': os.path.basename(h5_path),
                           'csv': os.path.basename(csv_path) if csv_path else None,
                           'spatialdata': os.path.basename(sd_path) if sd_path else None}
                own_prov = _provenance(job, result, stats, reader, settings, timing, outputs,
                                       time.perf_counter() - t_start, features)
                if rin is not None:
                    own_prov['regions'] = qa.provenance_summary(rin, qc_stats)
                count = len(result.ids)
                record = {k: own_prov.get(k) for k in ('nuclei', 'step0', 'channels', 'regions',
                          'seam_merge', 'empty_label_ids', 'n_empty_labels', 'timing_seconds',
                          'label_store', 'max_label_id', 'reads', 'raw_reader', 'channel_groups',
                          'distribution')}
                record.update(key=key, name=job.roi_name, bbox=list(job.bbox),
                              first_row=total_rows, row_count=count)
                records.append(record)
                empty_labels += own_prov['n_empty_labels']
                for name, value in (result.nucleus_outside or {}).items():
                    outside[name] = outside.get(name, 0) + value
                if prov is None or not total_rows:       # shared fields: a ROI with objects tells all
                    prov = own_prov
                part = os.path.join(temp_dir, f'{index}.h5ad')
                _write_h5ad(part, job, result, own_prov, regions_out)
                part_paths.append(part)
                # the header comes from a ROI with rows (an empty one lacks the distribution columns)
                if csv_path and (count or (index == len(jobs) - 1 and not total_rows)):
                    frame = regions_out[1].reset_index(drop=True) if regions_out else pd.DataFrame(index=range(count))
                    for column in region_columns:
                        if column not in frame:
                            frame[column] = ''              # this ROI has no such field
                    frame = frame[region_columns]
                    frame['roi_name'] = job.roi_name
                    _write_csv(csv_path + '.partial', result, frame, append=total_rows > 0)
                    del frame
                total_rows += count
                del result, rin, regions_out, reader
                shutil.rmtree(sink, ignore_errors=True)
            for name in ('region', 'regions', 'seam_merge', 'label_store', 'nuclei', 'step0', 'channels',
                         'empty_label_ids', 'max_label_id', 'reads', 'raw_reader', 'channel_groups',
                         'distribution', 'timing_seconds'):
                prov.pop(name, None)                        # each ROI's own, below
            prov.update(n_valid_cells=total_rows, n_empty_labels=empty_labels,
                        total_seconds=round(time.perf_counter() - t_start, 3),
                        process_peak_rss_bytes=_peak_rss_bytes(), rois=records, skipped_rois=skipped)
            active = None
            with h5py.File(part_paths[0], 'r') as part:
                order = list(part['obs'].attrs['column-order'])
            columns = [order[0]] + region_columns + ['roi_name'] + [
                x for x in order[1:] if x not in region_columns and x != 'roi_name']
            _merge_h5ad_parts(h5_path + '.partial', part_paths, [key for key, _ in jobs],
                              columns, prov, should_stop)
            if sd_path:
                if should_stop and should_stop():
                    raise qe.QuantStopped()
                sd_rois = [(key, job, part) for (key, job), part in zip(jobs, part_paths)]
                record = _export_spatialdata(sd_python, None, sd_path + '.partial',
                                             sd_rois, None, should_stop, sd_job)
                prov['spatialdata'] = {'python': sd_python, 'spatialdata_version': sd_version,
                                       **{k: v for k, v in record.items() if k != 'ok'}}
                del sd_rois
                from anndata.io import write_elem
                with h5py.File(h5_path + '.partial', 'r+') as merged:
                    del merged['uns']['provenance_json']
                    write_elem(merged['uns'], 'provenance_json', json.dumps(prov))
            with open(prov_path + '.partial', 'w', encoding='utf-8') as f:
                json.dump(prov, f, indent=2)
            if should_stop and should_stop():
                raise qe.QuantStopped()
            for final in finals:                 # an earlier output of a typed folder: back on failure
                if os.path.exists(final):
                    os.replace(final, final + '.previous')
                    kept.append(final)
                os.replace(final + '.partial', final)
                renamed.append(final)
            if quant_run:
                run_store.write_params(quant_run, run_store.to_records({
                    'kind': 'quant', 'created_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                    'summary': f"{len(jobs)} ROIs · {len(stats)} statistics"
                               + (f" · {','.join(sorted(features))}" if features else ''),
                    'roi_names': [j.roi_name for _, j in jobs], 'skipped_rois': skipped,
                    'statistics': list(stats), 'features': sorted(features),
                    'regions': list(regions or []), 'distribution': list(distribution or []),
                    'markers': list(markers or []), 'write_csv': bool(write_csv),
                    'file_prefix': file_prefix or '',
                    'outputs': {k: v for k, v in outputs.items() if v},
                    'region_folder': os.path.basename(output_dir)},
                    run_store.project_dir_of(quant_run)))
                run_store.write_inputs(quant_run, first.run_dir)
            if should_stop and should_stop():
                raise qe.QuantStopped()
            if quant_run:
                run_store.publish(quant_run)
            published = True
            for final in kept:
                _remove(final + '.previous')
            register_step4(h5_path, first, prov, jobs=jobs, skipped=skipped)
            return {'h5ad': h5_path, 'csv': csv_path, 'spatialdata': sd_path,
                    'provenance': prov_path, 'job': first, 'jobs': jobs, 'skipped': skipped,
                    'output_dir': output_dir, 'n_cells': total_rows, 'nucleus_outside': outside}
        except qe.QuantStopped:
            raise
        except Exception as exc:
            traceback.print_exc()
            why = str(exc).rstrip('.') or type(exc).__name__
            raise ValueError((f"{active} — " if active else "")
                             + f"{why}. No results were published.") from exc
        finally:
            if sd_job:
                _remove(sd_job)
            if temp_dir:
                shutil.rmtree(temp_dir, ignore_errors=True)
            for final in finals:
                _remove(final + '.partial')
            if not published:
                for final in renamed:
                    _remove(final)
                for final in kept:
                    os.replace(final + '.previous', final)
                if made_dir:
                    try:
                        os.rmdir(output_dir)
                    except OSError:
                        pass
                if quant_run:
                    run_store.discard(quant_run)
    job = jobs[0][1] if jobs else qs.resolve_quant_job(run_path, roi_name, open_slide)
    qe.normalize_regions(regions or [], job)                     # refuse before any output
    try:                                       # F4-4: the run's Regions facts, checked now
        rin = qa.load_regions(job)
    except qa.RegionsInputError as exc:
        raise qs.QuantSourceError(str(exc)) from exc
    if qe.normalize_distribution(distribution) and not markers:
        raise ValueError("distribution statistics need at least one marker")
    unknown = [m for m in (markers or []) if m not in [c.name for c in job.channels]]
    if unknown:
        raise ValueError(f"not a channel of this slide: {unknown}")
    if "nuclear_summary" in features and not job.has_nuclei:
        raise ValueError("this run has no nuclei beside its cells: no nuclear summary")
    sd_python, sd_version = None, None
    if spatialdata:                            # refused before any output, like the rest
        from ..utils import spatialdata_python as sdp
        if spatialdata_python:
            ok, info = sdp.check(spatialdata_python)
            sd_python, sd_version = (spatialdata_python, info) if ok else (None, info)
        else:
            sd_python, sd_version = sdp.find()
        if sd_python is None:
            raise ValueError(f"no Python with spatialdata for the SpatialData export ({sd_version})")
    base = output_base(file_prefix)
    quant_run = ""
    if run_store.kind_of(job.run_dir) == "segment" and run_store.is_done(job.run_dir):
        # Block RM (§5): a segment run of a project is quantified into a new
        # quant run (its upstream that segment run), whatever folder was
        # typed -- results of a project stay in its chain.
        quant_run = run_store.new_run(run_store.roi_dir_of(job.run_dir), "quant")
        output_dir = os.path.join(quant_run, qs.region_folder(job.roi_name))
    else:
        cur = os.path.abspath(output_dir)
        while cur != os.path.dirname(cur):
            if run_store.kind_of(cur) and run_store.is_done(cur):
                raise ValueError(f"{output_dir} lies inside a published result "
                                 f"({os.path.basename(cur)}); choose another folder")
            cur = os.path.dirname(cur)
    made_dir = not os.path.isdir(output_dir)
    os.makedirs(output_dir, exist_ok=True)
    sink_dir = os.path.join(output_dir, f".{base}_features.partial")
    h5_path = os.path.join(output_dir, f"{base}.h5ad")
    csv_path = os.path.join(output_dir, f"{base}.csv") if write_csv else None
    sd_path = os.path.join(output_dir, f"{base}.spatialdata.zarr") if spatialdata else None
    sd_job = os.path.join(output_dir, f".{base}_spatialdata_job.json")
    prov_path = os.path.join(output_dir, f"{base}_provenance.json")
    finals = [p for p in (h5_path, csv_path, sd_path, prov_path) if p]
    partials = [p + ".partial" for p in finals]
    renamed = []
    ok = False
    try:
        shutil.rmtree(sink_dir, ignore_errors=True)
        reader = qs.JobReader(job, read_threads=settings.read_threads)
        try:
            result, timing = qe.quantify(job, reader, stats, regions=regions, features=features,
                                         sink_path=sink_dir, settings=settings,
                                         progress=progress, should_stop=should_stop,
                                         distribution=distribution, markers=markers)
        finally:
            reader.close()
        if should_stop is not None and should_stop():
            raise qe.QuantStopped()
        regions_out, qc_stats = None, None
        if rin is not None:                    # F4-4: measurement exclusions -> NaN, typed obs
            qc_stats = qa.apply_measurement_qc(result, rin, should_stop=should_stop)
            regions_out = (rin, qa.obs_frame(result, rin, job.run_id))
        outputs = {"h5ad": os.path.basename(h5_path),
                   "csv": os.path.basename(csv_path) if csv_path else None,
                   "spatialdata": os.path.basename(sd_path) if sd_path else None}
        t0 = time.perf_counter()
        if should_stop is not None and should_stop():
            raise qe.QuantStopped()
        if csv_path:
            import pandas as pd
            csv_frame = regions_out[1].copy() if regions_out is not None else pd.DataFrame(index=range(len(result.ids)))
            csv_frame["roi_name"] = ("Full WSI" if qs.open_run(job.run_dir).meta.get("mode") == "full_wsi"
                                     else job.roi_name)
            _write_csv(csv_path + ".partial", result,
                       csv_frame)
        timing["write_csv"] = time.perf_counter() - t0
        prov = _provenance(job, result, stats, reader, settings, timing, outputs,
                           time.perf_counter() - t_start, features)
        if rin is not None:
            prov["regions"] = qa.provenance_summary(rin, qc_stats)
        left_out = qs.open_run(job.run_dir).meta.get("skipped_rois")
        if left_out:                           # the ROIs its segmentation run skipped, with the reasons
            prov["skipped_rois"] = left_out
        t0 = time.perf_counter()
        _write_h5ad(h5_path + ".partial", job, result, prov, regions_out)
        prov["timing_seconds"]["write_h5ad"] = round(time.perf_counter() - t0, 3)
        if sd_path:                            # from the finished h5ad, before anything is published
            if should_stop is not None and should_stop():
                raise qe.QuantStopped()
            t0 = time.perf_counter()
            record = _export_spatialdata(sd_python, h5_path + ".partial", sd_path + ".partial",
                                         job, rin, should_stop, sd_job)
            prov["timing_seconds"]["write_spatialdata"] = round(time.perf_counter() - t0, 3)
            prov["spatialdata"] = {"python": sd_python, "spatialdata_version": sd_version,
                                   **{k: v for k, v in record.items() if k != "ok"}}
        prov["total_seconds"] = round(time.perf_counter() - t_start, 3)
        prov["process_peak_rss_bytes"] = _peak_rss_bytes()
        with open(prov_path + ".partial", "w", encoding="utf-8") as f:
            json.dump(prov, f, indent=2)
        if should_stop is not None and should_stop():
            raise qe.QuantStopped()                # the last moment: nothing is published yet
        for final, part in zip(finals, partials):
            os.replace(part, final)
            renamed.append(final)
        if quant_run:
            run_store.write_params(quant_run, run_store.to_records({
                "kind": "quant",
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "summary": f"{job.roi_name} · {len(stats)} statistics"
                           + (f" · {','.join(sorted(features))}" if features else ""),
                "roi_name": job.roi_name, "statistics": list(stats),
                "features": sorted(features), "regions": list(regions or []),
                "distribution": list(distribution or []), "markers": list(markers or []),
                "write_csv": bool(write_csv), "file_prefix": file_prefix or "",
                "outputs": {k: v for k, v in outputs.items() if v},
                "region_folder": os.path.basename(output_dir),
            }, run_store.project_dir_of(quant_run)))
            run_store.write_inputs(quant_run, job.run_dir)
            run_store.publish(quant_run)
        ok = True
        register_step4(h5_path, job, prov)         # block A3: after the commit, never raises
    finally:
        for p in partials + [sd_job]:
            _remove(p)
        if not ok:
            for p in renamed:                 # part of the outputs is half an output
                _remove(p)
        shutil.rmtree(sink_dir, ignore_errors=True)
        if not ok and made_dir:
            try:
                os.rmdir(output_dir)
            except OSError:
                pass
        if not ok and quant_run:
            run_store.discard(quant_run)
    return {"h5ad": h5_path, "csv": csv_path, "spatialdata": sd_path, "provenance": prov_path, "job": job,
            "jobs": jobs if jobs is not None else [(job.roi_name, job)], "skipped": skipped,
            "output_dir": output_dir,
            "n_cells": int(result.ids.size), "nucleus_outside": result.nucleus_outside}


#: The thread's stack (docs/v17_step4_worker_stack_plan.md): numba's LLVM
#: compiles the quantification kernels on this thread when its cache is
#: cold, and overflowed macOS's 512 KB default thread stack (Linux: 8 MB).
STACK_BYTES = 32 * 1024 * 1024


class FeatureExtractWorker(QThread):
    """Step4 in the background.

    Signals:
        progress(done, total, msg)
        extraction_done(output_dir, base_name)
        error(message)   -- a reason for the user, or a traceback
    """

    progress = Signal(int, int, str)
    # Named `extraction_done` so it does NOT shadow QThread's finished().
    extraction_done = Signal(str, str)
    error = Signal(str)

    def __init__(self, run_path, output_dir, roi_name=None, statistics=None,
                 file_prefix=None, open_slide=None, settings=None, regions=None,
                 features=("morphology",), write_csv=False, distribution=None, markers=None,
                 spatialdata=False, spatialdata_python=None, all_rois=False):
        super().__init__()
        self.setStackSize(STACK_BYTES)
        self.spatialdata = bool(spatialdata)
        self.all_rois = bool(all_rois)
        self.spatialdata_python = spatialdata_python
        self.run_path = run_path
        self.output_dir = output_dir
        self.roi_name = roi_name
        self.statistics = list(statistics or qe.FAST_STATS)
        self.regions = list(regions or [])
        self.features = tuple(features or ())
        self.write_csv = bool(write_csv)
        self.distribution = list(distribution or [])
        self.markers = list(markers or [])
        self.file_prefix = file_prefix
        self.open_slide = open_slide
        self.settings = settings
        self.base_name = output_base(file_prefix)
        self.outputs = None
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            qe.normalize_statistics(self.statistics)
        except ValueError as exc:
            self.error.emit(f"{exc} — Step 4 computes mean, sum, std, min and max")
            return
        try:
            self.progress.emit(0, 1, "Checking the run and Step0's channel sources…")
            self.outputs = run_extraction(
                self.run_path, self.output_dir, roi_name=self.roi_name,
                statistics=self.statistics, regions=self.regions, features=self.features,
                write_csv=self.write_csv, file_prefix=self.file_prefix,
                distribution=self.distribution, markers=self.markers,
                spatialdata=self.spatialdata, spatialdata_python=self.spatialdata_python,
                all_rois=self.all_rois,
                open_slide=self.open_slide, settings=self.settings,
                progress=lambda d, t, m: self.progress.emit(d, max(1, t), m),
                should_stop=lambda: self._stop)
            self.progress.emit(1, 1, f"{self.outputs['n_cells']:,} objects → "
                                     f"{self.outputs['h5ad']}")
            self.extraction_done.emit(self.outputs.get("output_dir") or self.output_dir,
                                      self.base_name)
        except qe.QuantStopped:
            self.error.emit("Stopped by user.")
        except (qs.QuantSourceError, qe.QuantLabelError, ValueError, SpatialDataExportError) as exc:
            self.error.emit(str(exc))
        except Exception:                                       # noqa: BLE001
            self.error.emit(traceback.format_exc())
