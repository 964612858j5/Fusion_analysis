"""
block01/core/io_loader.py — OME-TIFF lazy loader.
"""

import os
import threading

import numpy as np
import tifffile
import zarr
import xml.etree.ElementTree as ET

from ..config import NORM_LOW, NORM_HIGH
from .bg_correction import (
    CUCIM_AVAILABLE,
    _normalize_correction_config,
    _apply_background_method_tiled,
    resolve_effective_correction_params,
)


class _Binding:
    """One version of what a loader reads as corrected: the correction config
    and the saved corrected store with its per-channel decisions. NEVER
    changed after it is made (docs/v17_patch_reader_versions_plan.md §1.1):
    a Save or a handoff makes a new one, and a read already running keeps
    the one it started with. The store is opened once, lazily, under this
    version's own lock."""

    __slots__ = ("correction_config", "zarr_path", "decisions", "_store", "_lock")

    def __init__(self, correction_config, zarr_path=None, decisions=None):
        self.correction_config = correction_config
        self.zarr_path = zarr_path
        self.decisions = dict(decisions or {})
        self._store = None
        self._lock = threading.Lock()

    def has_store(self):
        return bool(self.zarr_path) and os.path.exists(self.zarr_path)

    def store(self):
        with self._lock:
            if self._store is None:
                self._store = zarr.open(self.zarr_path, mode="r")
            return self._store


class OMETIFFLoader:
    """
    OME-TIFF Loader.
    Key fix: uses tifffile zarr interface for lazy loading, reading only the tiles
    covered by the ROI. The old tif.pages[idx].asarray() reads the full page (~3GB/page),
    19 channels = 57GB IO. zarr interface reads only the tiles covering the ROI,
    reducing IO by 100x or more.
    """

    def __init__(self, filepath, name_map=None, correction_config=None):
        self.filepath = filepath
        self.name_map = name_map or {}
        self.ch_map   = {}
        self.shape    = (0, 0)
        self._zarr_array = None   # lazy init, avoid resource usage at startup
        # what is read as corrected: one immutable version, replaced whole
        self._binding = _Binding(_normalize_correction_config(correction_config))
        self._corrected_roi = None
        self._parse()

    def _parse(self):
        from .qpi_metadata import is_qpi, qpi_channel_names
        with tifffile.TiffFile(self.filepath) as tif:
            p    = tif.pages[0]
            self.shape = (p.imagelength, p.imagewidth)
            if is_qpi(tif):
                for i, raw in enumerate(qpi_channel_names(tif)):
                    self.ch_map[self.name_map.get(raw, raw)] = i
                print(f"[Loader] {self.shape[0]}×{self.shape[1]} px  {len(self.ch_map)} channels (QPTIFF)")
                return
            root = ET.fromstring(tif.ome_metadata)
        ns = {"ome": "http://www.openmicroscopy.org/Schemas/OME/2016-06"}
        for i, ch in enumerate(root.findall(".//ome:Channel", ns)):
            raw  = ch.get("Name", f"ch_{i:02d}")
            disp = self.name_map.get(raw, raw)
            self.ch_map[disp] = i
        print(f"[Loader] {self.shape[0]}×{self.shape[1]} px  {len(self.ch_map)} channels")

    def channel_names(self):
        return list(self.ch_map.keys())

    def _get_zarr(self):
        """
        Lazy-initialize zarr array.
        tifffile.TiffFile.aszarr() returns a zarr store that only reads from disk
        when specific slices are accessed, without preloading entire pages.
        The store must be used within a TiffFile context, so each call reopens the file.
        (tifffile >= 2021.x supports this interface)
        """
        return None  # marker: no caching, open inside each read_region call

    # The current version's fields, read-only views (callers and tests read
    # them; nothing outside this class writes them).
    @property
    def correction_config(self):
        return self._binding.correction_config

    @correction_config.setter
    def correction_config(self, correction_config):
        self.set_correction_config(correction_config)

    @property
    def _corrected_zarr_path(self):
        return self._binding.zarr_path

    @property
    def _corrected_decisions(self):
        return self._binding.decisions

    @property
    def _corrected_store(self):
        return self._binding._store

    def set_correction_config(self, correction_config):
        b = self._binding
        self._binding = _Binding(_normalize_correction_config(correction_config),
                                 b.zarr_path, b.decisions)

    def corrected_store_binding(self):
        """(path or None, decisions): the corrected store this loader reads,
        as `set_corrected_zarr_store` takes it back -- both from ONE version."""
        b = self._binding
        return b.zarr_path, dict(b.decisions)

    def set_corrected_zarr_store(self, zarr_path, decisions):
        self._binding = _Binding(
            self._binding.correction_config,
            zarr_path if zarr_path and os.path.exists(zarr_path) else None,
            {str(ch): str(method).strip().lower()
             for ch, method in dict(decisions or {}).items()
             if str(method).strip().lower() in {"tophat", "cucim"}})
        # the viewers' saved-product answer (`core.saved_correction`)
        from . import saved_correction
        saved_correction.register_loader(self)

    def set_corrected_roi(self, roi_name, roi_bbox):
        """Bind a dedicated reader to the current analysis ROI."""
        bbox = tuple(int(v) for v in roi_bbox) if roi_bbox is not None else None
        if bbox is not None and (len(bbox) != 4 or bbox[1] <= bbox[0] or bbox[3] <= bbox[2]):
            raise ValueError("ROI bbox must be four coordinates with positive area")
        self._corrected_roi = ((roi_name, bbox)
                               if roi_name or roi_bbox else None)

    def read_region(self, channel_name, y0, y1, x0, x1, downsample=1,
                    correction_config=None, normalize=True):
        """
        Read the ROI region of the specified channel, normalized to float32 [0,1].

        Implementation: prefer zarr lazy loading (reads only ROI tiles),
        raises exception on failure.
        """
        # ONE version for the whole read: a Save while it runs does not mix
        # (docs/v17_patch_reader_versions_plan.md §1.1)
        return self._read_region(self._binding, channel_name, y0, y1, x0, x1,
                                 downsample=downsample,
                                 correction_config=correction_config, normalize=normalize)

    def _read_region(self, b, channel_name, y0, y1, x0, x1, downsample=1,
                     correction_config=None, normalize=True):
        """`read_region` against the version `b`."""
        if channel_name not in self.ch_map:
            raise KeyError(f"Channel '{channel_name}' not found")
        cfg = b.correction_config if correction_config is None else _normalize_correction_config(correction_config)
        if self._corrected_roi and channel_name not in b.decisions and self._corrects(channel_name, cfg):
            raise ValueError(f"no saved corrected decision for ROI {self._corrected_roi[0]!r}, channel {channel_name!r}")
        if channel_name in b.decisions and self._corrected_roi and not b.has_store():
            raise ValueError(f"corrected product is missing for ROI {self._corrected_roi[0]!r}")
        if channel_name in b.decisions and b.has_store():
            store = b.store()
            corrected_mode = str(store.attrs.get("mode", "")).strip().lower()
            if corrected_mode == "roi_only":
                if self._corrected_roi:
                    from .quant_sources import _corrected_group, QuantSourceError
                    name, bbox = self._corrected_roi
                    if bbox is None:
                        raise QuantSourceError(f"ROI {name!r} has no bbox")
                    group, offset, shape = _corrected_group(store, name, bbox, b.zarr_path)
                    if offset != (0, 0) or tuple(shape) != (bbox[1] - bbox[0], bbox[3] - bbox[2]):
                        raise QuantSourceError(f"corrected bbox does not match ROI {name!r}")
                    if channel_name not in group.array_keys():
                        raise QuantSourceError(f"ROI {name!r} has no corrected channel {channel_name!r}")
                    array = group[channel_name]
                    from ..utils.calibration_source import corrected_ownership_matches
                    if not corrected_ownership_matches(group, array, name, bbox):
                        raise QuantSourceError(f"corrected channel {channel_name!r} has inconsistent ROI geometry")
                    if not (bbox[0] <= y0 <= y1 <= bbox[1] and bbox[2] <= x0 <= x1 <= bbox[3]):
                        raise QuantSourceError(f"requested window is outside ROI {name!r}")
                    region = np.asarray(array[y0-bbox[0]:y1-bbox[0], x0-bbox[2]:x1-bbox[2]], dtype=np.float32)
                else:
                    region = self._read_corrected_roi_only(store, channel_name, y0, y1, x0, x1)
                if region is not None:
                    if downsample > 1:
                        region = region[::downsample, ::downsample]
                    if normalize:
                        return self._norm(region)
                    return region.astype(np.float32, copy=False)
            elif self._corrected_roi and channel_name not in store:
                raise ValueError(f"corrected channel {channel_name!r} is missing")
            elif channel_name in store:
                array = store[channel_name]
                if self._corrected_roi:
                    from .quant_sources import QuantSourceError
                    name, bbox = self._corrected_roi
                    for obj in (store, array):
                        recorded_name = obj.attrs.get("roi_name")
                        recorded_bbox = obj.attrs.get("roi_bbox_fullres")
                        try:
                            conflict = (recorded_name is not None and str(recorded_name) != str(name)) or (
                                recorded_bbox is not None and tuple(int(v) for v in recorded_bbox) != bbox)
                        except (TypeError, ValueError):
                            conflict = True
                        if conflict:
                            raise QuantSourceError(f"corrected channel {channel_name!r} has inconsistent ROI ownership")
                    if bbox and not (bbox[0] <= y0 <= y1 <= bbox[1] and bbox[2] <= x0 <= x1 <= bbox[3]):
                        raise QuantSourceError(f"requested window is outside ROI {name!r}")
                region = np.asarray(array[y0:y1, x0:x1], dtype=np.float32)
                if downsample > 1:
                    region = region[::downsample, ::downsample]
                if normalize:
                    return self._norm(region)
                return region.astype(np.float32, copy=False)

        page_idx = self.ch_map[channel_name]
        if downsample > 1 and not self._corrects(channel_name, cfg):
            # Block A9 §36: nothing to correct, so read only every
            # `downsample`-th pixel -- exactly `full[::ds, ::ds]`, without
            # holding the full-resolution region. The Step0 DAPI overview
            # read Kevin's whole level 0 (1.6 GB) and copied it: RSS went
            # from ~1 GB to 6.8 GB while a project opened.
            region = self._read_roi_zarr(page_idx, y0, y1, x0, x1, step=downsample)
            if normalize:
                return self._norm(region)
            return region.astype(np.float32, copy=False)
        region = self._read_roi_zarr(page_idx, y0, y1, x0, x1)
        region = self._apply_configured_correction(channel_name, region, cfg)

        if downsample > 1:
            region = region[::downsample, ::downsample]
        if normalize:
            return self._norm(region)
        return region.astype(np.float32, copy=False)

    def overview_downsample(self):
        """The power-of-two downsample of the coarsest pyramid level whose
        longer side is still >= 512 px -- the level the full image reads
        its overview from (`ExploreController._pick_overview_level`). Both
        the compare panels' display seed and the full image's are computed
        on this level, so they agree."""
        h, w = self.shape
        longest = max(int(h), int(w))
        ds = 1
        while longest / (ds * 2) >= 512:
            ds *= 2
        return ds

    def read_region_lowres(self, channel_name, y0, y1, x0, x1, downsample,
                           normalize=True):
        """`read_region(..., downsample=ds)` served from the TIFF's pyramid.

        `read_region` reads the region at FULL resolution and then keeps
        every `ds`-th pixel. For a whole-slide ROI that is the entire
        channel decoded from disk -- measured 15.6 s on the GUI thread for a
        59040x35520 slide at ds=33 -- to keep 1/1089 of it. This reads the
        coarsest pyramid level whose downsample does not exceed `ds` and
        picks rows/columns from it with the same floor mapping, so the
        result has exactly the shape `read_region` would return (the
        caller's coordinate maths depends on that) and covers the same
        pixels, sampled at the pyramid's resolution instead of decoded from
        the base level.

        Correctness first: a channel that is served CORRECTED -- from the
        saved zarr store or by an on-the-fly correction config -- falls back
        to `read_region`, because the pyramid holds raw pixels. The nucleus
        channel, which every caller of this method reads, is excluded from
        correction. A TIFF without a pyramid takes the same fallback.
        """
        ds = max(1, int(downsample))
        b = self._binding               # one version, passed down to the fallbacks
        if ds == 1 or self._channel_is_corrected(channel_name, b):
            return self._read_region(b, channel_name, y0, y1, x0, x1,
                                     downsample=ds, normalize=normalize)
        if channel_name not in self.ch_map:
            raise KeyError(f"Channel '{channel_name}' not found")
        page_idx = self.ch_map[channel_name]

        h0, w0 = self.shape
        y0, y1 = max(0, int(y0)), min(int(y1), h0)
        x0, x1 = max(0, int(x0)), min(int(x1), w0)
        # The rows/cols `read_region(...)[::ds, ::ds]` would keep, in
        # level-0 coordinates.
        rows0 = np.arange(y0, y1, ds)
        cols0 = np.arange(x0, x1, ds)
        if rows0.size == 0 or cols0.size == 0:
            return np.zeros((rows0.size, cols0.size), np.float32)

        with tifffile.TiffFile(self.filepath) as tif:
            levels = list(tif.series[0].levels)
            level_ds = [max(1.0, h0 / float(lv.shape[-2])) for lv in levels]
            chosen = 0
            for i, lds in enumerate(level_ds):
                if lds <= ds and lds >= level_ds[chosen]:
                    chosen = i
            if chosen == 0:
                # Nothing coarser than the base level: the plain path is
                # already what this would compute.
                return self._read_region(b, channel_name, y0, y1, x0, x1,
                                         downsample=ds, normalize=normalize)
            lv = levels[chosen]
            lds_y = h0 / float(lv.shape[-2])
            lds_x = w0 / float(lv.shape[-1])
            z = zarr.open(lv.aszarr(), mode="r")
            if not hasattr(z, "shape"):
                z = z[str(chosen)]
            lh, lw = z.shape[-2], z.shape[-1]
            rows = np.clip((rows0 / lds_y).astype(np.int64), 0, lh - 1)
            cols = np.clip((cols0 / lds_x).astype(np.int64), 0, lw - 1)
            ry0, ry1 = int(rows[0]), int(rows[-1]) + 1
            cx0, cx1 = int(cols[0]), int(cols[-1]) + 1
            if z.ndim == 3:
                block = np.asarray(z[page_idx, ry0:ry1, cx0:cx1])
            elif z.ndim == 4:
                block = np.asarray(z[0, page_idx, ry0:ry1, cx0:cx1])
            else:
                block = np.asarray(z[ry0:ry1, cx0:cx1])
        region = block[np.ix_(rows - ry0, cols - cx0)]
        if normalize:
            return self._norm(region)
        return region.astype(np.float32, copy=False)

    def _channel_is_corrected(self, channel_name, b=None):
        """True when `read_region` would return CORRECTED pixels for this
        channel -- from the saved store, or by applying the correction
        config on the fly. Against the version `b` (default: the current)."""
        b = self._binding if b is None else b
        if channel_name in b.decisions and (b.has_store() or self._corrected_roi):
            return True
        decisions = (b.correction_config or {}).get("channel_decisions") or {}
        return str(decisions.get(channel_name, "original")).strip().lower() in {"tophat", "cucim"}

    def _read_corrected_roi_only(self, store, channel_name, y0, y1, x0, x1):
        """
        Read a global-coordinate request from ROI-only corrected zarr when the
        request is fully contained in one stored ROI. Otherwise return None so
        callers never treat ROI-local arrays as full-WSI datasets.
        """
        for group_name in store.group_keys():
            group = store[group_name]
            bbox = group.attrs.get("bbox_fullres")
            if not bbox or len(bbox) != 4 or channel_name not in group:
                continue
            ry0, ry1, rx0, rx1 = [int(v) for v in bbox]
            if ry0 <= y0 and y1 <= ry1 and rx0 <= x0 and x1 <= rx1:
                return np.asarray(
                    group[channel_name][y0 - ry0:y1 - ry0, x0 - rx0:x1 - rx0],
                    dtype=np.float32,
                )
        return None

    @staticmethod
    def _corrects(channel_name, correction_config) -> bool:
        """Would `_apply_configured_correction` change this channel's pixels?"""
        if not correction_config:
            return False
        decisions = correction_config.get("channel_decisions") or {}
        return str(decisions.get(channel_name, "original")).strip().lower() in {"tophat", "cucim"}

    def _apply_configured_correction(self, channel_name, region, correction_config):
        if not correction_config:
            return region
        decisions = correction_config.get("channel_decisions") or {}
        method = str(decisions.get(channel_name, "original")).strip().lower()
        if method not in {"tophat", "cucim"}:
            return region

        radius, sigma = resolve_effective_correction_params(
            correction_config.get("method_params"),
            correction_config.get("channel_params"),
            channel_name,
        )
        if method == "tophat":
            return _apply_background_method_tiled(region, "tophat", radius=radius)

        return _apply_background_method_tiled(
            region,
            "cucim",
            sigma=sigma,
            prefer_gpu=CUCIM_AVAILABLE,
        )

    def _read_roi_zarr(self, page_idx, y0, y1, x0, x1, step=1):
        """
        Read only the ROI region using the zarr interface.
        zarr translates the request into reads of the corresponding tiles,
        avoiding loading the full page.
        """
        try:
            z0 = self._thread_zarr()
            ys, xs = slice(y0, y1, step), slice(x0, x1, step)
            if z0.ndim == 3:
                region = np.array(z0[page_idx, ys, xs])
            elif z0.ndim == 4:
                region = np.array(z0[0, page_idx, ys, xs])
            elif z0.ndim == 2:
                region = np.array(z0[ys, xs])
            else:
                raise ValueError(f"Unknown zarr dimensions: {z0.ndim}")

            return region.copy()

        except Exception as e:
            raise RuntimeError(
                f"zarr read failed: {e}\n"
                f"Please ensure zarr is installed: pip install zarr\n"
                f"And tifffile >= 2021.x: pip install --upgrade tifffile"
            ) from e

    def _thread_zarr(self):
        """The slide's level-0 zarr array, opened once per thread and kept
        while the file is unchanged. Opening it parses every page header in
        Python (a qptiff: hundreds); done per read, the background patch
        reads held the GIL so much that every drag of the compare panels
        stuttered (user acceptance 2026-10-29: a 20-step drag 0.6-0.86 s,
        0.35 s without those reads). One handle per thread: tifffile's
        handle is not shared across threads here."""
        local = self.__dict__.get("_zarr_local")
        if local is None:
            local = self.__dict__.setdefault("_zarr_local", threading.local())
        st = os.stat(self.filepath)
        key = (os.path.abspath(self.filepath), st.st_ino, st.st_size, st.st_mtime_ns)
        held = getattr(local, "held", None)
        if held is not None and held[0] == key:
            return held[2]
        if held is not None:
            local.held = None
            try:
                held[1].close()
            except Exception:                                   # noqa: BLE001
                pass
        tif = tifffile.TiffFile(self.filepath)
        try:
            z = zarr.open(tif.aszarr(), mode='r')
            if isinstance(z, zarr.hierarchy.Group):
                z0 = z[0] if '0' in z else next(iter(z.values()))
            else:
                z0 = z
        except Exception:
            tif.close()
            raise
        local.held = (key, tif, z0)
        return z0

    @staticmethod
    def _norm(arr):
        arr = arr.astype(np.float32)
        nz  = arr[arr > 0]
        if nz.size < 100:
            return np.zeros_like(arr)
        lo, hi = np.percentile(nz, [NORM_LOW, NORM_HIGH])
        if hi <= lo:
            return np.zeros_like(arr)
        return np.clip((arr - lo) / (hi - lo), 0.0, 1.0)
