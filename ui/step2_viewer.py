"""Step2's zoomable DAPI picture (docs/f5_tma_display_plan.md part 3): a
fourth `Step1WholeSlideMount` in the Tile Status tab, drawing only the
nucleus channel of the raw (or corrected) slide pyramid, with the tile grid
and the TMA cores over it. The old nucleus overview stays the fallback.

With several ROIs it draws every Shown one, as Step1's and Step3's viewers.

It is used only while the input Step2 shows belongs to the workspace the
main window holds (same slide and nucleus channel, the region and polygon of
one of its ROIs) -- checked before every open, re-sync and resume -- and
only on the GPU: a
viewer that cannot start closes back to the old overview and is not tried
again for the same input and slide. It never draws its rectangle on the
Tissue preview and its GPU layer has a small raw-texture budget.
"""

from __future__ import annotations

import os
from typing import Optional

from ..qt import flag_value
from ..qt.QtCore import Qt
from ..qt.QtWidgets import QLabel
from .regions.core_outlines import CoreOutlines
from .regions.overlay import RegionsOverlay

#: The small viewer's raw-texture budget (plan 3.2: 256 MB).
STEP2_RAW_TEXTURE_BYTES = 256 * 1024 * 1024


def same_region(a, b):
    """Two ROI records with the same box and polygon."""
    def key(r):
        return ([int(v) for v in r.get("bbox_fullres") or []],
                [list(map(int, q)) for q in r.get("polygon_fullres") or []])
    return key(a) == key(b)


class _GridClicks:
    """The tile grid's controller (plan 3.1): a click on a tile is
    `on_tile(r, c)`; everything else goes on to the view.

    With `box` (the Step2 page) a Shift + press on a tile may start the
    page's Shift+drag box (docs/v17_step2_skip_tiles_ux_plan.md §3.2). The
    overlay then calls drag(finish=True), click() when the release did not
    move, and released(): the finishing drag only moves the box, click() is
    a Shift + click (the start tile alone), released() commits what is left
    -- whichever runs first clears the box, so one gesture commits once. A
    press it took stays its own until released: a box dropped meanwhile
    (grid, option, run, button) makes the release do nothing."""

    def __init__(self, tile_at, on_tile, box=None):
        self._tile_at, self._on_tile, self._page = tile_at, on_tile, box
        self._claimed = False
        self.overlay = None        # set by the viewer: the press's own modifiers

    def _boxing(self):
        return self._page is not None and self._page._box is not None

    def press(self, y, x, ctrl=False):
        if self._page is None:
            return False
        hit = self._tile_at(y, x)
        shift = None
        if self.overlay is not None:               # Shift as sent with the press
            shift = bool(self.overlay.press_modifiers & flag_value(Qt.ShiftModifier))
        self._claimed = hit is not None and bool(self._page._box_begin(*hit, shift=shift))
        return self._claimed

    def click(self, y, x, ctrl=False):
        if self._boxing():
            self._page._box_click()
            return
        if self._claimed:                                  # the box was dropped: nothing
            return
        hit = self._tile_at(y, x)
        if hit is not None:
            self._on_tile(*hit)

    def wheel(self, *_a):
        return False

    def double_click(self, *_a):
        return False

    def hover(self, *_a):
        pass

    def drag(self, y, x, finish=False, mods=0):
        if self._boxing():
            hit = self._page.tile_at_clamped(y, x)
            if hit is not None:
                self._page._box_move(*hit)

    def released(self):
        if self._boxing():
            self._page._box_finish()
        self._claimed = False

    def cursor_at(self, *_a):
        return None


class Step2DapiViewer:
    def __init__(self, window, page):
        self.window, self.page = window, page
        self.mount = None
        self.refused_key = None
        self.notice = None                         # black, while the picture's ROIs are Hidden
        self._input = None                         # the input's region, as last checked
        self.grid: Optional[RegionsOverlay] = None
        self.cores = CoreOutlines(
            self.view, lambda: self._items("_step2_shown_core_items", page._core_items),
            page.btn_tma_cores.isChecked)
        # the exclusions under the cores (backlog 21); how many the last refresh found
        self.exclusions = CoreOutlines(
            self.view, lambda: self._items("_step2_shown_exclusion_items", page._exclusion_items),
            page.btn_exclusions.isChecked)
        self.exclusions_count = 0

    # ── what it shows ──
    def _items(self, shown, own):
        """Every Shown ROI's, from the window; one ROI: the page's own."""
        shown = getattr(self.window, shown, None)
        items = shown() if shown is not None else None
        return own() if items is None else items

    def _rois(self):
        return [r for r in getattr(self.window, "_rois", None) or []
                if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]

    def _hidden(self, roi):
        return self.window._roi_id(roi) in self.window._disabled_region_ids

    def all_hidden(self):
        rois = self._rois()
        return bool(rois) and all(self._hidden(r) for r in rois)

    def input_hidden(self):
        """Is the ROI the input is of Hidden? (no grid, no click then)"""
        return self._input is not None and any(
            self._hidden(r) for r in self._rois() if same_region(r, self._input))

    def view(self):
        m = self.mount
        stack = getattr(getattr(m, "host", None), "stack", None) if m is not None else None
        return getattr(stack, "view", None) if stack is not None else None

    def nucleus(self):
        fusion = getattr(getattr(self.window, "_display", None), "fusion", None)
        try:
            return str(fusion.nucleus()[0] or "")
        except Exception:                                   # noqa: BLE001
            return ""

    def dapi_spec(self, spec):
        """Step1's spec narrowed to the nucleus channel, in Overlay at weight
        1, with Step1's colour and window for it (plan 3.1)."""
        from .step1_draft_spec import MODE_OVERLAY, _hex_to_rgb01
        nuc = self.nucleus()
        out = {"mode": MODE_OVERLAY, "weights": {nuc: 1.0} if nuc else {}, "colors": {}, "mappings": {}}
        state = getattr(getattr(self.window, "_display", None), "state", None)
        if nuc and state is not None:
            out["colors"][nuc] = _hex_to_rgb01(state.color(nuc))
            mapping = state.mapping(nuc)
            if mapping is not None:
                out["mappings"][nuc] = tuple(float(v) for v in mapping)
        return out

    def input_key(self):
        loader = getattr(self.window, "loader", None)
        return (os.path.abspath(str(getattr(self.page, "_zarr_path", "") or "")),
                str(getattr(loader, "filepath", "") or ""))

    def compatible(self):
        """Whether the input Step2 shows is the main window's workspace."""
        return self.input_roi() is not None

    def input_roi(self):
        """The ROI of the main window's workspace the input Step2 shows is of
        -- same slide, region box, polygon and nucleus channel (plan 3.1),
        whichever ROI is current; {} for its whole slide, None for neither."""
        self._input = None
        from ..core.tile_tissue import TissueUnavailable, fused_region
        path = getattr(self.page, "_zarr_path", None)
        loader = getattr(self.window, "loader", None)
        slide = str(getattr(loader, "filepath", "") or "")
        if not path or not slide:
            return None
        try:
            bbox, fused_slide, nuc = fused_region(path)
        except (TissueUnavailable, OSError, ValueError, KeyError):
            return None
        if os.path.realpath(fused_slide) != os.path.realpath(slide):
            return None
        frozen = self.frozen_polygon(path, bbox)
        if frozen is False or not nuc or str(nuc) != self.nucleus():
            return None                            # the input does not say: not drawn zoomable
        self._input = {"bbox_fullres": bbox, "polygon_fullres": frozen}
        for roi in self._rois() or [self.window.__dict__.get("_active_roi") or {}]:
            want = roi
            if not roi.get("bbox_fullres"):
                try:
                    h, w = loader.shape[:2]
                    want = dict(roi, bbox_fullres=[0, int(h), 0, int(w)])
                except Exception:                           # noqa: BLE001
                    continue
            if same_region(want, self._input):
                return roi
        return None

    @staticmethod
    def frozen_polygon(path, bbox):
        """The ROI polygon the input's own fuse run froze for its region
        (``roi_config.json`` beside it), None for a box-only region, or
        False when the input does not record one -- read from the input
        itself, whichever way (list or Browse) it was chosen."""
        import json
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(path)), "roi_config.json"),
                      encoding="utf-8") as f:
                rois = json.load(f)
        except (OSError, ValueError):
            return False
        for r in rois if isinstance(rois, list) else []:
            if [int(v) for v in (r.get("bbox_fullres") or [])] == [int(v) for v in bbox]:
                return r.get("polygon_fullres") or None
        return False

    # ── life ──
    def _build(self):
        if self.mount is None:
            from .step1_viewer_mount import Step1WholeSlideMount
            m = Step1WholeSlideMount(self.window, parent=self.window, camera_reason="step2",
                                     display_filter=self.dapi_spec, navigator=False,
                                     raw_texture_bytes=STEP2_RAW_TEXTURE_BYTES)
            m.camera_sink = getattr(self.window, "_on_step2_camera", None)
            m.camera_jump_sink = getattr(self.window, "_on_step2_jump", None)
            m.install(self.page.overview_layout(), self.page.overview_widget())
            m.restore_legacy()                      # the old picture until this one opens
            sources = getattr(self.window, "_viewer_roi_sources", None)
            if sources is not None:
                m.viewer.roi_sources = sources
                m.mask_status_changed.connect(self._fallback_changed)
            self.mount = m
        return self.mount

    def _one_roi_at_a_time(self):
        """The viewer core cannot draw several ROIs: only the current one."""
        stack = self.mount.host.stack if self.mount is not None else None
        return stack is not None and len(self._rois()) > 1 and not getattr(stack.provider, "_roi_sources", None)

    def _fallback_changed(self):
        if self._one_roi_at_a_time() and not self.mount.paused:
            self.follow(True)

    def roi_chosen(self, roi):
        """A click on a ROI block: the picture goes to that ROI. The input,
        its grid and its parameters stay."""
        if self._one_roi_at_a_time():
            self.follow(True)
        bbox = roi.get("bbox_fullres")
        if self.shown() and bbox and len(bbox) == 4:
            y0, y1, x0, x1 = bbox
            self.mount.jump_to_point((y0 + y1) / 2, (x0 + x1) / 2, max(y1 - y0, x1 - x0))

    def _blacken(self, hidden):
        """The black slot of the other steps (`_viewer_black_state`), in place
        of this picture or of the old overview."""
        if self.notice is None:
            if not hidden:
                return False
            self.notice = QLabel("")
            layout = self.page.overview_layout()
            layout.insertWidget(layout.indexOf(self.page.overview_widget()), self.notice, 1)
        self.window._viewer_black_state(self._build(), self.notice, hidden)
        if hidden:
            self.page.overview_widget().setVisible(False)
        return hidden

    def follow(self, active):
        """Step2 on screen: open / re-sync / resume (when its input belongs
        here); elsewhere: paused. Returns whether the small viewer draws."""
        m = self.mount
        if not active:
            if m is not None:
                m.pause_requests()
            return False
        if not self.compatible():
            self.close()
            return False
        key = self.input_key()
        if self.refused_key == key:                # the overview shows the input's ROI alone
            if not self._blacken(self.input_hidden()):
                self.page.overview_widget().setVisible(True)
            return False
        m = self._build()
        if self._blacken(self.all_hidden()):
            self.refresh()
            return True
        moved = m.host.stack is None                # opened or rebuilt: its camera is not the user's
        try:
            if not moved:
                moved = bool(m.sync_source("handoff"))
                if m.paused:
                    m.resume_requests()
                else:
                    m.activate()
                if m.host.stack is None:
                    return self._failed(key, "the source could not be reopened")
            elif m.open(channel=self.nucleus()) is None:
                return self._failed(key, m.gpu_status().get("reason") or "no GPU picture")
            elif m.paused:
                m.resume_requests()
            m.set_group_visibility()
        except Exception as exc:                            # noqa: BLE001
            return self._failed(key, exc)
        m.host.setVisible(True)
        self.page.overview_widget().setVisible(False)
        print(f"[Step2-Viewer] DAPI viewer on ({m.backend}, raw-texture budget "
              f"{m.gpu_status().get('raw_texture_budget_bytes', 0) // (1024 * 1024)} MiB)")
        apply = getattr(self.window, "_apply_owner_camera_to", None)
        if moved and apply is not None:
            apply(2)                               # where the user was
        self.refresh()
        return True

    def _failed(self, key, why):
        print(f"[Step2-Viewer] the zoomable DAPI picture is not used: {why}; the overview stays")
        self.refused_key = key
        self.close()
        self._blacken(self.input_hidden())
        return False

    def close(self):
        """Back to the old overview; nothing of the viewer reads any more."""
        self._detach_grid()
        self.cores.detach()
        self.exclusions.detach()
        self.exclusions_count = 0
        m = self.mount
        if m is not None:
            try:
                m.close()
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step2-Viewer] close failed: {exc}")
            self._blacken(False)
        widget = self.page.overview_widget()
        if widget is not None:
            widget.setVisible(True)
        if m is not None:
            m.host.setVisible(False)
        return True

    def reset(self):
        """The dataset moved: closed, and tried again at the next entry."""
        self.close()
        self.refused_key = None

    def shown(self):
        m = self.mount
        return m is not None and m.host.stack is not None and m.host.isVisible()

    # ── what is drawn over it ──
    def _detach_grid(self):
        if self.grid is not None:
            self.grid.detach()
            self.grid = None

    def draw_grid(self):
        """The tile grids alone: the input's, and with several ROIs that of
        every other Shown ROI that goes by grid."""
        if self.grid is None:
            return
        only = self.window._active_roi if self._one_roi_at_a_time() else None
        shown = [r for r in self._rois() if not self._hidden(r) and (only is None or r is only)]
        self.grid.set_items(([] if self.input_hidden() else self.page.tile_items())
                            + (self.page.other_tile_items(shown) if len(self._rois()) > 1 else []))

    def refresh(self):
        """The tile grid (in slide pixels), the cores and the exclusions over
        the viewer."""
        self.exclusions_count = 0
        if not self.shown():
            return 0
        view = self.view()
        if self.grid is None or self.grid.graphics is not view.graphics or self.grid.vb is not view.view_box:
            self._detach_grid()
            clicks = _GridClicks(lambda y, x: None if self.input_hidden() else self.page.tile_at(y, x),
                                 self.page._on_tile_clicked, box=self.page)
            self.grid = RegionsOverlay(view.graphics, view.view_box, clicks)
            clicks.overlay = self.grid
        self.draw_grid()
        try:
            self.exclusions_count = self.exclusions.refresh()   # first: the cores are drawn above
        except Exception as exc:                            # noqa: BLE001
            print(f"[Exclusions] step2 viewer: not drawn ({type(exc).__name__}: {exc})")
            self.exclusions.clear()
        try:
            n = self.cores.refresh()
        except Exception as exc:                            # noqa: BLE001
            print(f"[TMA cores] step2 viewer: not drawn ({type(exc).__name__}: {exc})")
            self.cores.clear()
            n = 0
        if self.grid is not None:
            self.grid.raise_()
        return n
