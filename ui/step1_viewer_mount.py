"""Step1's whole-slide viewer, in the tab the user already has.

Block C4 of `docs/step1_rework_plan.md`. B built the host, C1-C3 the
composition, its planning and its wiring to the owners; this is the object
that puts all of it on the existing Viewer tab and takes it down again. The
same mount also serves Step2's DAPI view, Step3 and Regions.

NO NEW SURFACE (UI_SURFACE_RULES §4). The Viewer tab, the Overlay and Fusion
buttons, the patch buttons and the shared Tissue Preview are the ones that
were already there. What changes is which widget the Viewer tab shows and
where the picture comes from. The old patch renderer is KEPT, hidden, as the
rollback path until block D retires it.

ONE VIEW, ONE CONTROLLER, ONE CAMERA. Everything here goes through
`Step1ViewerBinding` -- the same object B gave the host -- so a patch button
and a click on the Tissue Preview stay the two gestures that call the ONE
`jump_to`, and Step0 -> Step1 keeps carrying the viewport rather than the
pixels.

WHEN STEP1 IS NOT ON SCREEN IT COMPOSES NOTHING. Colours, Intensity and the
draft are shared, so standing in Step0 and ticking channels there would
otherwise drive a background recomposition of a picture nobody is looking at.
Leaving Step1 disconnects the owners; coming back connects them and composes
ONCE, which is what picks up everything that moved while it was away.

WHICH RENDERER DRAWS IT. First choice (the default, `BLOCK01_STEP1_BACKEND`
unset): the Rust core's `Step1CoreLayer` (`_decide_rust` /
`_start_rust_backend`, docs/v16_5_sraw_plan.md). Otherwise (G3,
`docs/step1_gpu_demo_plan.md`) the picture is composed on the GPU when this
machine can: `Step1GpuLayer` is a sibling
overlay on the EXISTING ViewBox's own viewport, with the mouse passing
through it, fed by `Step1GpuBinding` from the EXISTING provider, scheduler
and raw cache. Nothing new owns a camera, a queue or a cache, and no control
is added anywhere. When the GPU backend is up the CPU composition below is
never built -- two compositors of one picture is the double work this exists
to remove. When it cannot start, the reason is logged, `backend` says
`cpu-fallback`, and the CPU path opens exactly as before: it is the rollback,
so not one line of it is deleted or rewritten.

WHAT THE INFORMATION LAYER SAYS. The view's own status badge, which B already
uses for "outside the analysis region", also carries a missing corrected
product and the channels whose window is still being computed. Three
sentences, one badge, no control: the other channels go on drawing and
navigation is never blocked.
"""

import dataclasses
import inspect
import logging
import math

from ..qt import QtCore, QtWidgets

from ..utils import perf_trace
from ..viewer import step1_compose as compose_core
from . import step1_draft_spec as draft_spec
from .step1_core_adapter import CORE_ERRORS
from .step1_compose_binding import Step1ComposeBinding
from .step1_compose_coordinator import Step1ComposeCoordinator
from .step1_composed_layer import Step1ComposedLayer
from .step1_draft_spec import MODE_FUSION, MODE_OVERLAY, STEP1_SCOPE
from .step1_display_types import BindingBudgets, DisplaySnapshot, ViewportSnapshot
from .step1_gpu_binding import Step1GpuBinding
from .step1_gpu_layer import Step1GpuLayer
from .step1_viewer_binding import Step1ViewerBinding
from .step3_label_binding import Step3LabelBinding

_log = logging.getLogger(__name__)

#: What Step1's existing mode buttons call the two pictures.
LEGACY_OVERLAY = "overlay"
LEGACY_FUSION = "fusion"

#: Which renderer this mount actually has on screen. A read-only diagnostic
#: for tests and the log -- NOT a control, and never a claim: a GPU setup
#: that failed says `cpu-fallback`, with the real reason beside it.
BACKEND_GPU = "gpu"
BACKEND_CPU_FALLBACK = "cpu-fallback"
BACKEND_LEGACY = "legacy"

#: THE G3 DEMO TEXTURE BUDGET, fixed. The GPU layer refuses a submission
#: whose active raw working set does not fit -- it fails closed, naming the
#: budget, rather than dropping a channel, lowering precision, falling back
#: to raw pixels or quietly asking for more VRAM. G4 is where a real-machine
#: measurement may move it; nothing here raises it on its own.
from ..core import resource_tiers as _tiers
DEMO_GPU_RAW_TEXTURE_BYTES = _tiers.GPU_RAW_TEXTURE_BYTES  # (block A8 / A5: one place)

#: The per-channel supply limits handed to the G2 binding. A channel whose
#: complete coarse or current fine does not fit is REFUSED and named in the
#: badge the viewer already has; it is never drawn from partial data.
#:
#: THE FINE CAP IS MEASURED, not guessed (G3.2a,
#: `docs/benchmarks/step1_gpu_demo/2026-09-20_g3_2a_report.md`). On the demo
#: slide, at 512-pixel tiles, one fine tile is 1 MiB and an UNALIGNED
#: viewport's target level needs:
#:
#:     1380x900  Step1 viewer area  -> 12 tiles = 12 MiB
#:     1840x1250 Step1 viewer area  -> 15 tiles = 15 MiB
#:     2760x1900 Step1 viewer area  -> 30 tiles = 30 MiB
#:     3840x2160 full screen        -> 40 tiles = 40 MiB
#:
#: The old 16 MiB cap therefore refused an ordinary 1440p viewport outright
#: and left it on the whole-slide coarse for good. 48 MiB covers the largest
#: measured viewport with room for the planes carried across a zoom, and
#: eight active channels come to 8 x 48 MiB of fine plus the measured 1 MiB
#: of complete coarse each = 392 MiB, inside the fixed 512 MiB above. The
#: total is still the hard one: it fails closed, it is not raised here.
DEMO_GPU_COARSE_TILES_PER_CHANNEL = 1024
DEMO_GPU_COARSE_BYTES_PER_CHANNEL = _tiers.GPU_COARSE_BYTES_PER_CHANNEL  # (block A8 / A5: one place)
DEMO_GPU_FINE_TILES_PER_VIEWPORT = 256
DEMO_GPU_FINE_BYTES_PER_CHANNEL = _tiers.GPU_FINE_BYTES_PER_CHANNEL  # (block A8 / A5: one place)


def demo_budgets():
    """The G3 demo supply budget. One place, so a test reads what ships."""
    return BindingBudgets(
        max_coarse_tiles_per_channel=DEMO_GPU_COARSE_TILES_PER_CHANNEL,
        max_coarse_plane_bytes_per_channel=DEMO_GPU_COARSE_BYTES_PER_CHANNEL,
        max_fine_tiles_per_viewport=DEMO_GPU_FINE_TILES_PER_VIEWPORT,
        max_fine_plane_bytes_per_channel=DEMO_GPU_FINE_BYTES_PER_CHANNEL,
        # block A9 S2b: plans are admitted against the layer's total budget
        max_raw_texture_bytes=DEMO_GPU_RAW_TEXTURE_BYTES,
    )


def _compose_mode(mode):
    return MODE_FUSION if str(mode) == LEGACY_FUSION else MODE_OVERLAY


def _takes_load_overview(factory):
    """Does this stack factory know the `load_overview` keyword?

    The factory is an injection point (`Step1ViewerHost(stack_factory=...)`)
    and a bench's or a test's own function is as valid as the product one.
    One that predates the keyword is left to build the stack exactly as it
    was written to: an overview too many is slow, an unexpected keyword is
    a crash.
    """
    try:
        parameters = inspect.signature(factory).parameters.values()
    except (TypeError, ValueError):                         # not introspectable
        return False
    return any(p.kind is p.VAR_KEYWORD or p.name == "load_overview"
               for p in parameters)


class Step1WholeSlideMount(QtCore.QObject):
    """The whole-slide viewer's life inside Step1's Viewer tab."""

    #: Block 4c: what `mask_status()` answers may have changed (the label
    #: binding planned, a pyramid build started or ended, a read failed, or
    #: the binding came or went). Step3's hint line follows it.
    mask_status_changed = QtCore.Signal()

    def __init__(self, window, host=None, parent=None, *, gpu=True,
                 gpu_layer_factory=None, camera_reason="step1", labels=False,
                 display_filter=None, navigator=True, raw_texture_bytes=None,
                 display_scope=STEP1_SCOPE, display_only=False):
        super().__init__(parent)
        self._window = window
        #: docs/f5_tma_display_plan.md §13 (Regions): whose ticks this viewer
        #: draws, and whether its Overlay shows every ticked channel at full
        #: strength regardless of the fusion's weights. Defaults: Step1's.
        self._display_scope = str(display_scope or STEP1_SCOPE)
        self._display_only = bool(display_only)
        #: docs/f5_tma_display_plan.md 3.1 (Step2's small viewer): a function
        #: that narrows Step1's display spec (DAPI only). Set, this viewer
        #: never composes on the CPU -- that path reads the plain Step1 spec --
        #: and closes back to its old picture instead; `navigator=False`: it
        #: never draws its rectangle on the Tissue preview; and its GPU
        #: layer has its own raw-texture budget. Unset, nothing changes.
        self._display_filter = display_filter
        self._publishes_rect = bool(navigator)
        self._raw_texture_bytes = int(raw_texture_bytes or DEMO_GPU_RAW_TEXTURE_BYTES)
        self._open_channel = ""
        #: Block 4b: this viewer draws masks (Step3's; Step1's never does).
        #: Off, nothing of it exists -- the GPU layer is built without its
        #: label targets and no label binding is made.
        self._labels_wanted = bool(labels)
        self.label_binding = None
        #: Step3's slots (plan §3.3): [(key, MaskSource, MaskStyle)] in
        #: drawing order, kept so a rebuilt GPU backend draws them again
        self._mask_slots = None
        #: The prefix of the reasons this viewer publishes its camera with
        #: ("step1", "step1-patch", ...); a second viewer names itself.
        self._camera_reason = str(camera_reason)
        #: Block 2a: paused, this viewer asks for nothing -- no read, no
        #: composition, no rectangle on the shared navigator. A mode or a
        #: source that changes meanwhile is recorded and taken up on resume.
        self._paused = False
        # Block A1 (C3): (camera, ViewBox size) of the last non-resize range change.
        self._kept_camera = None
        self._restoring_camera = False
        self._source_pending = None
        #: Whether this mount may take the GPU path at all, and how its
        #: layer is built. Constructor seams, not a user control: the
        #: product leaves both alone, and a test uses them to exercise the
        #: rollback path and a failed initialisation without breaking the
        #: real environment.
        self._gpu_wanted = bool(gpu)
        self._gpu_layer_factory = gpu_layer_factory
        # The host is built here in the product and handed in by a test that
        # wants a synthetic pyramid -- the same seam B gave the binding.
        self.viewer = Step1ViewerBinding(window, host=host)
        if self._gpu_wanted:
            self._defer_overview_to_the_cpu_fallback()
        #: v16_5 S-Raw: the Rust core draws Step1 when asked for
        #: (`BLOCK01_STEP1_BACKEND=rust`) and able to; "" or why not
        self._rust_refused = ""
        self._rust_core_refused = ""
        self._rust_wanted = self._decide_rust(gpu_layer_factory)
        if self._rust_wanted:
            self._defer_scheduler_for_rust()
        self.coordinator = None
        self.compose = None
        self.layer = None
        self._legacy = None
        self._container = None
        self._active = False
        self._mode = MODE_OVERLAY
        self._missing_windows = ()
        #: Where this viewer publishes its camera, set by the window. A
        #: plain callable, not a signal: one writer, one reader.
        self.camera_sink = None
        # Block A7: explicit jumps (patch, preview) go here when the owner
        # wires it; otherwise to `camera_sink`.
        self.camera_jump_sink = None
        self._rect_connected = False
        #: The GPU backend, when it is the one on screen.
        self.gpu_layer = None
        self.gpu_binding = None
        self._backend = BACKEND_LEGACY
        self._gpu_reason = ""
        self._gpu_owners_connected = False
        #: A seed request can answer straight away, and that answer is a
        #: `mapping_changed`. One refresh at a time, so an owner's reply
        #: cannot re-enter the binding in the middle of a submission.
        self._gpu_refreshing = False
        #: Seeds already asked of the SHARED service, as `(source, channel)`
        #: -- the same key the CPU coordinator uses, for the same reason: a
        #: new source makes the same channel a different question.
        self._gpu_seed_requested = set()

    # ── what the window gives it ──────────────────────────────────────
    @property
    def _display(self):
        return getattr(self._window, "_display", None)

    @property
    def _domain(self):
        return getattr(self._display, "fusion", None)

    @property
    def _state(self):
        return getattr(self._display, "state", None)

    @property
    def host(self):
        return self.viewer.host

    @property
    def active(self):
        return self._active

    # ── mounting ──────────────────────────────────────────────────────
    def install(self, container_layout, legacy_widget):
        """Take the Viewer tab's picture slot, and keep the old one.

        The legacy patch view is hidden rather than removed: it is the
        rollback path until D, and a widget that is gone cannot be a
        rollback.
        """
        self._container = container_layout
        self._legacy = legacy_widget
        index = container_layout.indexOf(legacy_widget)
        if index < 0:
            container_layout.addWidget(self.host)
        else:
            container_layout.insertWidget(index, self.host)
        stretch = container_layout.stretch(container_layout.indexOf(self.host))
        if stretch == 0:
            container_layout.setStretch(
                container_layout.indexOf(self.host), 1)
        legacy_widget.setVisible(False)
        self.host.setVisible(True)
        return True

    def restore_legacy(self):
        """Put the old patch view back on screen. The rollback path.

        WHAT COMES BACK IS THE OLD PATCH WIDGET, not this controller's
        layers: the line below HIDES the whole-slide host, ViewBox and all.
        So the controller's own viewport supply stays off -- turning it back
        on here would buy a round of reads for a widget nobody can see,
        which is the exact waste this block exists to remove.
        """
        if self._legacy is None:
            return False
        self.host.setVisible(False)
        self._legacy.setVisible(True)
        return True

    def _budgets(self):
        """`demo_budgets()`, with this viewer's own raw-texture budget."""
        return dataclasses.replace(demo_budgets(), max_raw_texture_bytes=self._raw_texture_bytes)

    def _spec(self, spec=None, *, whole_slide_raw=False):
        """Assemble the CPU spatial inputs on the GUI thread."""
        if spec is None:
            spec = draft_spec.build_spec(self._domain, self._state, self._mode,
                                         scope=self._display_scope,
                                         display_only=self._display_only)
        if self._display_filter is not None:
            return self._display_filter(spec)
        source = getattr(self, "display_regions_source", None)
        stack = self.host.stack
        table = getattr(getattr(stack, "provider", None), "source_table", None)
        if source is None or stack is None or not (whole_slide_raw or getattr(table, "whole_slide_raw", False)):
            return spec
        rois, hidden, outside, page = source()
        rois = [r for r in rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        if not rois:
            return spec
        from .step0 import window_tables
        from ..viewer.step1_source import SOURCE_RAW
        channels = self._gpu_spec_channels(spec)
        raw = tuple(ch for ch in channels if table.source_of(ch) == SOURCE_RAW)
        provider = stack.provider
        spec["tile_size"] = stack.controller.grid.tile_size
        spec["level_scales"] = tuple(provider.level_downsample_yx(i) for i in range(provider.num_levels))
        if len(raw) != len(channels):
            if all(self._window._roi_id(r) in hidden for r in rois):
                spec["regions"] = ()
                spec["outside_roi"] = False
                return spec
            bbox = table.roi_bbox()
            if bbox is not None:
                spec["focus_bbox"] = tuple(bbox)
                spec["raw_channels"] = raw
                spec["level_strides"] = tuple(max(1, int(round(provider.level_downsample(i))))
                                              for i in range(provider.num_levels))
            return spec
        defaults = {}
        for ch in channels:
            rec = page._resident_overview_record(ch)
            if rec is not None:
                defaults[ch] = (float(rec.display_lo), float(rec.display_hi), 1.0)
            else:
                params = window_tables.get(getattr(page, "_roi_window_records", {}).get("full_wsi"), ch)
                if params is not None and params.get("auto"):
                    defaults[ch] = window_tables.window_of(params)
                else:
                    lo, hi, real = page._seed_display_mapping(ch, strict=True, fetch=False)
                    if real:
                        defaults[ch] = (float(lo), float(hi), 1.0)
        current = page.intensity_roi_key()
        live = spec.get("mappings") or {}
        regions = []
        for roi in rois:
            rid = self._window._roi_id(roi)
            windows = {}
            for ch in channels:
                value = live.get(ch) if current is not None and rid == current else None
                if value is None:
                    params = window_tables.get(getattr(page, "_roi_window_records", {}).get(rid), ch)
                    if params is not None:
                        value = window_tables.window_of(params)
                if value is None:
                    saved = getattr(page, "_saved_roi_windows", {}).get(rid, {}).get(ch)
                    if saved is not None:
                        value = saved[0]
                if value is None:
                    value = defaults.get(ch)
                if value is not None:
                    windows[ch] = tuple(value)
            polygon = roi.get("polygon_fullres")
            regions.append((rid, tuple(tuple(p) for p in polygon) if polygon else None,
                            tuple(roi["bbox_fullres"]), rid not in hidden,
                            tuple(sorted(windows.items()))))
        spec["regions"] = tuple(regions)
        spec["outside_roi"] = bool(outside)
        spec["outside_mappings"] = defaults
        return spec

    # ── opening ───────────────────────────────────────────────────────
    def open(self, channel=""):
        """Open the slide and start drawing the current draft.

        THE GPU BACKEND IS TRIED FIRST and the CPU composition is not built
        at all when it succeeds -- two compositors of the same picture is
        double work, and the point of the GPU path is to stop paying for it.
        A GPU that cannot start says so and the existing CPU path opens
        instead; nothing here reports a GPU that is not there.
        """
        self._open_channel = str(channel or "")
        with perf_trace.span("step1.entry.stack_open"):
            source = getattr(self, "display_regions_source", None)
            real_rois = bool(source and any((r.get("type") or r.get("analysis_region_type")) != "full_wsi"
                                            for r in source()[0]))
            stack = self.viewer.open(channel, whole_slide_raw=real_rois and not self._gpu_wanted)
        if stack is None:
            return None
        with perf_trace.span("step1.entry.gpu_start"):
            gpu_started = self._start_gpu_backend(stack)
        if gpu_started:
            self._connect_view_rect()
            self.activate()
            return stack
        if self._display_filter is not None:          # no CPU picture of a narrowed spec
            _log.warning("filtered viewer: no GPU (%s); back to the old picture",
                         self._gpu_reason or self._rust_refused)
            self.close()
            return None
        if (real_rois and self._gpu_wanted
                and getattr(stack.controller, "_overview_arr", None) is None):
            stack.provider.source_table.whole_slide_raw = True
        self._load_overview_for_the_cpu_picture(stack)
        return self._start_cpu_backend(stack)

    # ── built and prepared ahead, Step1 not on screen (§9 of
    #    docs/v17_save_inplace_step1_ahead_plan.md) ─────────────────────
    def open_ahead_stack(self):
        """First half of `open`, for the window's preparation ahead: the
        stack only. The GPU half is the next turn's (`open_ahead_backend`)
        so no turn of the event loop holds both."""
        self._open_channel = ""
        self._ahead_stack = self.viewer.open("")
        return self._ahead_stack is not None

    def open_ahead_backend(self):
        """Second half: the Rust backend on the stack opened ahead, then
        PAUSED at once -- built, not reading. No CPU fallback here: a GPU
        that cannot start closes the mount, and the entry opens it the usual
        way. True when the mount is built and paused."""
        stack = self.__dict__.pop("_ahead_stack", None)
        if stack is None or self.host.stack is not stack:
            return False
        if not self._start_gpu_backend(stack):
            self.close()
            return False
        self._connect_view_rect()
        self.pause_requests()
        return True

    @property
    def ahead_stack_open(self):
        return self.__dict__.get("_ahead_stack") is not None

    @property
    def source_pending_while_paused(self):
        return self._paused and self._source_pending is not None

    def rebuild_paused(self):
        """A source that moved while paused (a Step0 Save) is rebuilt now,
        ahead, and the mount STAYS paused: the new binding is paused at once
        and the pending rebuild is consumed, so the entry does not rebuild
        again. True when rebuilt on the GPU backend."""
        if not self._paused or self._source_pending is None:
            return False
        if self.gpu_binding is None and self.gpu_layer is None:
            return False                       # the CPU picture rebuilds on entry
        reason, self._source_pending = self._source_pending, None
        stack = self._gpu_source_changed(reason)
        if stack is None or self.gpu_binding is None:
            return False
        self.gpu_binding.pause()
        if self.label_binding is not None:
            self.label_binding.pause()
        return True

    # ── the overview nobody would have looked at (G3.2b.4D) ───────────
    def _defer_overview_to_the_cpu_fallback(self):
        """Build the stack without the synchronous coarsest-level read.

        `build_step1_stack` reads the whole slide's coarsest level on the
        GUI thread before the view is even ranged, and a corrected product
        has no pyramid, so that read is a whole-region reduction: measured
        at 9497 ms of the 9729 ms a source rebind cost on the real slide,
        97.6 % of it, with the event loop frozen for the duration. Every
        one of those pixels goes into the controller's own layers -- and
        the GPU takeover sets those layers to opacity 0
        (`_start_gpu_backend`), so nobody ever sees them.

        So the mount that WANTS the GPU asks for a stack without them, and
        the two paths where the takeover does not happen read the overview
        themselves, before the CPU composition is built. Nothing is made
        asynchronous and nothing is cached: the read is either not needed
        or it is done where it always was, on the way to the picture that
        needs it.
        """
        host = self.host
        factory = getattr(host, "stack_factory", None)
        if factory is None or not _takes_load_overview(factory):
            return False

        def _stack_without_overview(*args, **kwargs):
            kwargs.setdefault("load_overview", False)
            return factory(*args, **kwargs)

        host.stack_factory = _stack_without_overview
        return True

    # ── v16_5 S-Raw: the Rust core ────────────────────────────────────
    def _decide_rust(self, gpu_layer_factory):
        """Rust mode: asked for, the core imports, a plain Step1 viewer
        (no masks, no injected layer). Otherwise the reason is logged."""
        from . import step1_core_adapter as adapter
        if adapter.requested_backend() != adapter.BACKEND_RUST:
            return False
        why = adapter.core_unavailable_reason()
        # a missing or incompatible core is the user's to fix: the notice says so
        self._rust_core_refused = why
        if not why and (not self._gpu_wanted or gpu_layer_factory is not None):
            why = "this viewer does not take the GPU path"
        if why:
            self._rust_refused = why
            _log.warning("Step1 Rust backend not used: %s", why)
            return False
        return True

    def _defer_scheduler_for_rust(self):
        """The stack's scheduler starts only when something asks for a tile
        (`step1_viewer_host.DeferredScheduler`): in Rust mode, never."""
        host = self.host
        factory = getattr(host, "stack_factory", None)
        if factory is None:
            return False
        try:
            import inspect
            if "deferred_scheduler" not in inspect.signature(
                    getattr(factory, "__wrapped__", factory)).parameters and \
                    factory.__name__ != "_stack_without_overview":
                return False
        except (TypeError, ValueError):
            return False

        def _stack_with_deferred_scheduler(*args, **kwargs):
            kwargs.setdefault("deferred_scheduler", True)
            return factory(*args, **kwargs)

        host.stack_factory = _stack_with_deferred_scheduler
        return True

    def _start_rust_backend(self, stack):
        """The Rust core's layer on the existing view (as the Python GPU
        path: the controller stays the one camera and mouse)."""
        from . import step1_core_binding
        layer = None
        try:
            layer, args = step1_core_binding.build(self, stack, self._budgets())
            layer.attach(stack.view)
            if layer.width() <= 0 or layer.height() <= 0:
                layer.resize(1, 1)
            with perf_trace.span("step1.entry.gl_show"):
                layer.show()
            with perf_trace.span("step1.entry.gl_initialize"):
                layer.grabFramebuffer()
            if not layer.initialized:
                raise layer.init_error or RuntimeError("the Rust layer did not initialize")
            binding = step1_core_binding.Step1CoreBinding(parent=self, **args)
        except CORE_ERRORS as exc:                            # noqa: BLE001
            self._rust_refused = f"{type(exc).__name__}: {exc}"
            _log.warning("Step1 Rust backend unavailable, using the Python GPU path: %s",
                         self._rust_refused)
            self._release_gpu_layer(layer)
            return False
        self.gpu_layer = layer
        self.gpu_binding = binding
        binding.on_status_changed = self._refresh_notice
        stack.controller.set_marker_visible(False)
        self._set_controller_viewport_requests(stack.controller, False)
        self._hold_scene_repaint(stack.controller)
        if hasattr(stack.scheduler, "idle_probe"):
            stack.scheduler.idle_probe = binding.idle
        self._backend = BACKEND_GPU
        self._gpu_reason = ""
        self._gpu_seed_requested.clear()
        binding.source_changed()
        self._start_label_binding(stack, layer)        # R3: Step3's masks, drawn by the core
        return True

    def _rust_unsupported(self, why):
        """The display left the thin slice's range: the Python GPU path
        takes over for the rest of this source (plan §6). Called on the
        next event-loop turn, never inside a refresh."""
        from .step1_core_binding import Step1CoreBinding
        if not isinstance(self.gpu_binding, Step1CoreBinding):
            return False
        _log.warning("Step1 Rust backend hands over to the Python GPU path: %s", why)
        self._rust_refused = why
        self._adopt_label_sources()
        stack = self.host.stack
        was_active, paused = self._active, self._paused
        self._stop_gpu_backend(restore_controller=False)
        if hasattr(getattr(stack, "scheduler", None), "idle_probe"):
            stack.scheduler.idle_probe = None
        if stack is None:
            return False
        if not self._start_gpu_backend(stack):
            if self._display_filter is not None:      # no CPU picture of a narrowed spec
                self.close()
                return True
            # the controller's own layers are the picture now: they are
            # supplied again (unless the viewer is paused, which keeps them
            # off until `resume_requests`)
            self._load_overview_for_the_cpu_picture(stack)
            if not paused:
                self._set_controller_viewport_requests(stack.controller, True)
            self._start_cpu_backend(stack)
            return True
        self._active = False
        if was_active and not paused:
            self.activate()
        elif paused and self.gpu_binding is not None:
            self.gpu_binding.pause()
        return True

    @staticmethod
    def _load_overview_for_the_cpu_picture(stack):
        """Read the overview the stack factory was told to skip.

        The controller's layers are about to BE the picture, and without
        its channel's record nothing may be drawn or requested at all
        (`ExploreController._blocked_on_overview`). Synchronous, on the GUI
        thread, at the same point in the sequence the factory used to do it
        -- the CPU path is the rollback, so it pays exactly what it always
        paid.

        Asked of the controller's own cache first: a stack built by a
        factory that still reads the overview (an injected one, or a mount
        with no GPU wanted) has nothing to do here.
        """
        controller = getattr(stack, "controller", None)
        if controller is None:
            return False
        try:
            if controller.has_overview_record(controller.channel):
                return False
            controller.load_overview()
        except (AttributeError, RuntimeError):
            return False
        return True

    def _start_cpu_backend(self, stack):
        """The existing whole-slide CPU composition. The rollback path."""
        self._backend = BACKEND_CPU_FALLBACK
        if self.coordinator is None:
            self.coordinator = Step1ComposeCoordinator(
                self.host, seed_port=self._display, parent=self)
            self.coordinator.windows_missing.connect(self._on_windows_missing)
        if self.layer is None:
            self.layer = Step1ComposedLayer(stack)
        if self.compose is None:
            self.compose = Step1ComposeBinding(
                self.coordinator, self._domain, self._state, mode=self._mode,
                scope=self._display_scope, display_only=self._display_only, parent=self)
            self.compose.attach_layer(self.layer)
        self.layer.attach()
        self._connect_view_rect()
        # THE CAMERA SETTLING is what asks for the tiles that came into
        # view: the controller already decides when a gesture is over
        # (`gesture_quiet`), and a second timer here would be a second
        # opinion about the same thing.
        try:
            stack.controller.gesture_quiet.connect(
                self._on_gesture_quiet, QtCore.Qt.UniqueConnection)
        except TypeError:                       # already connected
            pass
        self.activate()
        return stack

    # ── the GPU backend (G3) ──────────────────────────────────────────
    @property
    def backend(self):
        """`gpu`, `cpu-fallback` or `legacy`. Read-only; never a claim."""
        return self._backend

    def gpu_status(self):
        """Everything a test or a log line needs about the GPU backend."""
        layer, binding = self.gpu_layer, self.gpu_binding
        return {
            "backend": self._backend,
            "reason": self._gpu_reason,
            "raw_texture_budget_bytes": self._raw_texture_bytes,
            "environment": (layer.environment_report()
                            if layer is not None else {}),
            "cache": layer.cache_stats() if layer is not None else {},
            "binding": binding.stats() if binding is not None else {},
        }

    def _build_gpu_layer(self, stack):
        factory = self._gpu_layer_factory
        if factory is not None:
            return factory(stack)
        return Step1GpuLayer(max_raw_texture_bytes=self._raw_texture_bytes,
                             require_hardware=True, labels=self._labels_wanted)

    def _start_gpu_backend(self, stack):
        """Put the G1 layer on the EXISTING view and feed it from G2.

        Nothing is created here that the viewer already owns: the provider,
        the scheduler, the raw cache, the controller, the camera and the
        ViewBox are the stack's, and the layer is a sibling overlay on that
        ViewBox's own viewport with the mouse passing straight through it.
        """
        if not self._gpu_wanted or self.gpu_binding is not None:
            return False
        if self._rust_wanted and not self._rust_refused and self._start_rust_backend(stack):
            return True
        layer = None
        try:
            layer = self._build_gpu_layer(stack)
            if layer is None:
                self._gpu_reason = "no GPU layer was built"
                return False
            layer.attach(stack.view)
            if layer.width() <= 0 or layer.height() <= 0:
                layer.resize(1, 1)
            with perf_trace.span("step1.entry.gl_show"):
                layer.show()
            # Qt realizes a QOpenGLWidget's context lazily. Asking it for
            # its framebuffer once forces initializeGL NOW, so the backend
            # decision is made on what actually happened rather than on
            # what might happen at the first paint.
            with perf_trace.span("step1.entry.gl_initialize"):
                layer.grabFramebuffer()
            if not layer.initialized:
                raise layer.init_error or RuntimeError(
                    "the Step1 GPU layer did not initialize")
        except CORE_ERRORS as exc:                            # noqa: BLE001
            self._gpu_reason = f"{type(exc).__name__}: {exc}"
            _log.warning("Step1 GPU backend unavailable, using the CPU "
                         "composition instead: %s", self._gpu_reason)
            self._release_gpu_layer(layer)
            return False
        self.gpu_layer = layer
        self.gpu_binding = Step1GpuBinding(
            provider=stack.provider, scheduler=stack.scheduler,
            controller=stack.controller, layer=layer,
            build_display_snapshot=self._gpu_display_snapshot,
            build_viewport_snapshot=self._gpu_viewport_snapshot,
            budgets=self._budgets(), parent=self)
        # block A9 S2b: the badge follows "resolution limited" as it changes
        self.gpu_binding.on_status_changed = self._refresh_notice
        # The same switch the CPU composed layer uses: a composition is on
        # screen, so the single-channel layers this controller owns stop
        # painting under it. Visibility only -- no request is cancelled and
        # no shared controller behaviour is changed.
        stack.controller.set_marker_visible(False)
        # ...and now that those layers are demonstrably invisible, the
        # controller stops READING for them too. Measured (G3.2b.4B2, real
        # slide, real mount): 73 % of a cold Patch's provider reads and 79 %
        # of a cold Tissue landing's were for tiles that can never reach the
        # screen, competing with this binding's own multi-channel tiles for
        # the one scheduler. Only AFTER `initialized` is confirmed above, so
        # a GPU that failed to start leaves the old picture fully supplied.
        # The controller stays the one camera, the one mouse and the one
        # publisher of interaction/quiet/view-rect -- see
        # `ExploreController.set_viewport_requests_enabled`.
        self._set_controller_viewport_requests(stack.controller, False)
        self._hold_scene_repaint(stack.controller)
        self._backend = BACKEND_GPU
        self._gpu_reason = ""
        self._gpu_seed_requested.clear()
        self.gpu_binding.source_changed()
        self._start_label_binding(stack, layer)
        return True

    # ── masks (block 4b) ──────────────────────────────────────────────
    def _start_label_binding(self, stack, layer):
        """With the GPU backend, and only when this viewer draws masks."""
        if not self._labels_wanted or not getattr(layer, "labels_enabled", False):
            return False
        provider, controller = stack.provider, stack.controller
        # R3b: on the Rust layer the core plans and reads the masks
        from .step1_core_layer import Step1CoreLayer
        from .step3_core_labels import CoreLabelBinding
        binding_class = CoreLabelBinding if isinstance(layer, Step1CoreLayer) else Step3LabelBinding
        self.label_binding = binding_class(
            controller=controller, layer=layer,
            level_shapes=[provider.level_shape(level) for level in range(provider.num_levels)],
            tile_size=controller.grid.tile_size, parent=self)
        self.label_binding.status_changed.connect(self.mask_status_changed.emit)
        if self._paused:
            self.label_binding.pause()
        if self._mask_slots:
            self.label_binding.set_slots(self._mask_slots)
        self.mask_status_changed.emit()
        return True

    def _stop_label_binding(self):
        binding, self.label_binding = self.label_binding, None
        if binding is not None:
            try:
                binding.status_changed.disconnect(self.mask_status_changed.emit)
            except (TypeError, RuntimeError):
                pass
            binding.dispose()
            binding.setParent(None)
            self.mask_status_changed.emit()
        return binding is not None

    def set_mask_slots(self, slots):
        """The masks to draw, in drawing order: [(key, MaskSource,
        MaskStyle)] (Step3 plan §3.3: one slot per drawn mask; the style
        comes with its source). None or empty for none. Kept, so a rebuilt
        GPU backend draws them again."""
        self._mask_slots = list(slots) if slots else None
        if self.label_binding is not None:
            self.label_binding.set_slots(self._mask_slots or [])
        elif self._labels_wanted and slots:
            print(f"[Step3] masks not drawn: {self.mask_status()['reason']}")
        self.mask_status_changed.emit()
        return self.label_binding is not None

    def _adopt_label_sources(self):
        """R3 (runtime fallback): the masks as the binding about to go knows
        them -- a zoomed-out pyramid it built is in them -- so the next
        binding uses that pyramid instead of refusing an unknown one."""
        binding = self.label_binding
        if binding is None or not self._mask_slots:
            return
        latest = binding.sources()
        adopted = []
        for key, source, style in self._mask_slots:
            now = latest.get(key)
            if now is not None and now.mask_path == source.mask_path:
                source = now
            adopted.append((key, source, style))
        self._mask_slots = adopted

    def mask_slots(self):
        """The slots last set (None for none): what the owner compares a
        refresh against."""
        return list(self._mask_slots) if self._mask_slots else None

    def set_slot_style(self, key, **style):
        """Visibility, colour, alpha, width (logical px), mode or dash of
        one slot."""
        import dataclasses
        if self._mask_slots:
            self._mask_slots = [(k, src, dataclasses.replace(st, **style) if k == key else st)
                                for k, src, st in self._mask_slots]
        if self.label_binding is not None:
            self.label_binding.set_style(key, **style)

    def mask_status(self):
        """{"available", "reason", and the label binding's per-slot status}."""
        if not self._labels_wanted:
            return {"available": False, "reason": "this viewer draws no masks"}
        if self.label_binding is None:
            reason = "Masks need the GPU display"
            if self._gpu_reason:
                reason += f" ({self._gpu_reason})"
            return {"available": False, "reason": reason}
        return dict(self.label_binding.mask_status(), available=True, reason="")

    def _stop_gpu_backend(self, restore_controller=True):
        """Give the GL names and the screen back. Idempotent.

        `restore_controller` says whether THIS controller's own viewport
        supply should be turned back on -- i.e. whether its layers are about
        to be the picture. That is true only for a real hand-over to the CPU
        whole-slide renderer on the SAME stack. It is false for the two
        callers this mount has today, and deliberately so:

        * a SOURCE REBUILD is about to destroy this controller and build a
          new one. Waking it up first buys one round of reads for a stack
          that is already on its way out, competing with the new stack for
          the same scheduler;
        * CLOSE is a teardown. Nothing may start a read on the way out.

        (A GPU that fails to start never disabled anything: the switch is
        only thrown after `layer.initialized` is confirmed, and a rebuilt
        stack brings a brand-new controller whose switch is on by default.
        So the CPU fallback is reached with the supply already on either
        way.)
        """
        # The masks go first: their thread and textures belong to this layer.
        self._stop_label_binding()
        binding, layer = self.gpu_binding, self.gpu_layer
        self.gpu_binding = self.gpu_layer = None
        self._disconnect_gpu_owners()
        if binding is None and layer is None:
            return False
        if binding is not None:
            binding.dispose()
            # the mount no longer owns it: a retired binding (its stack, its
            # core) is not kept for the mount's life (viewer release plan §1)
            scheduler = getattr(self.host.stack, "scheduler", None)
            probe = getattr(scheduler, "idle_probe", None)
            if getattr(probe, "__self__", None) is binding:
                scheduler.idle_probe = None
            binding.on_status_changed = None
            binding.setParent(None)
        self._release_gpu_layer(layer)
        # whatever comes next draws through the scene again
        self._release_scene_repaint()
        stack = self.host.stack
        controller = getattr(stack, "controller", None)
        if controller is not None:
            try:
                controller.set_marker_visible(True)
            except RuntimeError:                            # C++ side gone
                pass
            if restore_controller:
                # Its layers are the picture again, so they are supplied
                # again -- and `set_viewport_requests_enabled(True)`
                # re-issues for the CURRENT viewport once, so the user does
                # not have to move the camera to get pixels back.
                self._set_controller_viewport_requests(controller, True)
        if self._backend == BACKEND_GPU:
            self._backend = BACKEND_LEGACY
        return True

    def _hold_scene_repaint(self, controller):
        """Block A9 §40: while the GPU layer is the picture, the scene under
        it is not repainted on every camera move. The layer covers the whole
        ViewBox, so nothing the scene draws there can be seen -- and on a
        window holding an OpenGL widget every repaint is composed and
        swapped, which kept the GUI thread from the next wheel notch
        (measured: ~15 ms of a slow notch). Expose and resize still paint.
        The mode in force before is given back by `_release_scene_repaint`."""
        graphics = getattr(getattr(controller, "view", None), "graphics", None)
        if graphics is None or self.__dict__.get("_scene_hold") is not None:
            return
        try:
            self._scene_hold = (graphics, graphics.viewportUpdateMode())
            graphics.setViewportUpdateMode(QtWidgets.QGraphicsView.NoViewportUpdate)
        except RuntimeError:                                # C++ side gone
            self._scene_hold = None

    def _release_scene_repaint(self):
        hold = self.__dict__.get("_scene_hold")
        self._scene_hold = None
        if hold is None:
            return
        graphics, mode = hold
        try:
            graphics.setViewportUpdateMode(mode)
            graphics.viewport().update()
        except RuntimeError:                                # C++ side gone
            pass

    @staticmethod
    def _set_controller_viewport_requests(controller, enabled):
        """Thin wiring to the controller's own public switch.

        Tolerant on purpose: a controller built by an older stack factory,
        or one whose C++ side has already gone, simply keeps the behaviour
        it has -- this is a performance gate, never a correctness one.
        """
        setter = getattr(controller, "set_viewport_requests_enabled", None)
        if setter is None:
            return False
        try:
            return bool(setter(bool(enabled)))
        except RuntimeError:                                # C++ side gone
            return False

    @staticmethod
    def _release_gpu_layer(layer):
        if layer is None:
            return False
        try:
            layer.dispose()
        except Exception:                                   # noqa: BLE001
            pass
        try:
            # Hide before the deferred delete: a top-level QOpenGLWidget that
            # is still visible can be painted between now and the DeferredDelete,
            # and on a torn-down layer that paint runs Python in a state it no
            # longer supports (block RT2: the crash was a paint delivered while
            # the wrapper was being collected).
            hide = getattr(layer, "hide", None)
            if hide is not None and isinstance(layer, QtWidgets.QWidget):
                hide()
            layer.setParent(None)
            layer.deleteLater()
        except RuntimeError:                                # C++ side gone
            pass
        return True

    def _connect_gpu_owners(self):
        """Follow the same two owners the CPU binding follows. Idempotent."""
        if self._gpu_owners_connected:
            return False
        domain, state = self._domain, self._state
        for signal, slot in self._gpu_links(domain, state):
            signal.connect(slot)
        self._gpu_owners_connected = True
        return True

    def _disconnect_gpu_owners(self):
        if not self._gpu_owners_connected:
            return False
        for signal, slot in self._gpu_links(self._domain, self._state):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._gpu_owners_connected = False
        return True

    def _gpu_links(self, domain, state):
        links = []
        if domain is not None:
            links += [(domain.draft_changed, self._on_gpu_draft),
                      (domain.draft_restored, self._on_gpu_draft_restored),
                      (domain.dataset_bound, self._on_gpu_dataset_bound)]
        if state is not None:
            links += [(state.color_changed, self._on_gpu_color),
                      (state.mapping_changed, self._on_gpu_mapping),
                      (state.visibility_changed, self._on_gpu_visibility),
                      (state.state_installed, self._on_gpu_state_installed)]
        return links

    def _on_gpu_draft(self):
        self._refresh_gpu("draft")

    def _on_gpu_draft_restored(self):
        self._refresh_gpu("draft-restored")

    def _on_gpu_dataset_bound(self, _identity):
        self._refresh_gpu("dataset")

    def _on_gpu_color(self, _channel, _hexc):
        if self._install_fanout_active():
            return          # the install's `state_installed` refreshed once
        self._refresh_gpu("colour")

    def _install_fanout_active(self):
        """Block A9-O3-6 (P4): a whole-state install is announcing its
        fields. Its `state_installed` comes first, with every field already
        written, and refreshes the GPU once; one refresh per colour and per
        window after it was 33 rebuilds of the same snapshot on a restore
        (~250 ms on the GUI thread). The frame clock follows the same rule."""
        probe = getattr(self._state, "install_fanout_active", None)
        try:
            return bool(probe()) if probe is not None else False
        except Exception:                                  # noqa: BLE001
            return False

    def _on_gpu_mapping(self, channel):
        # Block PA-5b fix 1b (user ruling 2026-10-06): a window moved on a
        # channel the picture does not compose changes no pixel of it, so it
        # redraws nothing. Restoring a session adopts all 29 windows one by
        # one, and each one used to recompose the whole picture (3.3 s on the
        # A5 synthetic slide). "Composes" is the composition's own answer --
        # weight above 0 -- not "drawn now": a ticked channel whose window
        # is only now arriving must be redrawn when it does.
        if channel and not self._gpu_composes(channel):
            return
        if self._install_fanout_active():
            return
        self._refresh_gpu("intensity")

    def _gpu_composes(self, channel):
        try:
            spec = self._spec()
        except Exception:                                  # noqa: BLE001
            return True                    # unsure: redraw, as before
        return str(channel) in self._gpu_spec_channels(spec)

    def _on_gpu_visibility(self, _channel, _visible):
        self._refresh_gpu("visibility")

    def _on_gpu_state_installed(self, _binding):
        self._refresh_gpu("state-installed")

    def _refresh_gpu(self, reason):
        """The ONE way a display change reaches the GPU.

        `refresh_display()` re-submits the planes already resident with the
        spec as it now reads: no tile is asked of the scheduler, no raw
        texture is uploaded again, and nothing is read from disk. Only a
        channel that has just become scientifically active -- and therefore
        has no coarse at all -- starts a supply of its own.
        """
        binding = self.gpu_binding
        if binding is None or not self._active or self._gpu_refreshing:
            return False
        self._gpu_refreshing = True
        try:
            binding.refresh_display()
            self._refresh_notice()
        finally:
            self._gpu_refreshing = False
        del reason
        return True

    def _gpu_display_snapshot(self, *, whole_slide_raw=False):
        """`build_spec()`'s answer, frozen into a G1 snapshot.

        A COPY AND NOTHING ELSE. `step1_draft_spec.build_spec` stays the one
        place that reads the draft and the shared display state; this copies
        its fields across and changes no number and no rule.
        """
        spec = self._spec(whole_slide_raw=whole_slide_raw)
        mappings = {str(channel): tuple(float(v) for v in value)
                    for channel, value in (spec.get("mappings") or {}).items()}
        regions = spec.get("regions") if whole_slide_raw else None
        self.host._display_regions_spec = ((regions, bool(spec.get("outside_roi")))
                                           if regions is not None else None)
        if regions is None:
            self._note_gpu_missing_windows(spec, mappings)
        else:
            passes = [dict(region[4]) for region in regions if region[3]]
            if spec.get("outside_roi"):
                passes.append(spec.get("outside_mappings") or {})
            present = set.intersection(*(set(p) for p in passes)) if passes else self._gpu_spec_channels(spec)
            self._note_gpu_missing_windows(spec, present)
        return DisplaySnapshot(
            mode=str(spec.get("mode") or MODE_OVERLAY),
            mappings=mappings,
            weights={str(channel): float(weight or 0.0)
                     for channel, weight in (spec.get("weights") or {}).items()},
            colors={str(channel): tuple(float(v) for v in value)
                    for channel, value in (spec.get("colors") or {}).items()},
            groups={str(group): {str(channel): float(weight or 0.0)
                                 for channel, weight in (members or {}).items()}
                    for group, members in (spec.get("groups") or {}).items()},
            group_weights={str(group): float(weight or 0.0) for group, weight
                           in (spec.get("group_weights") or {}).items()},
            nucleus=(str((spec.get("nucleus") or ("", 0.0))[0]),
                     float((spec.get("nucleus") or ("", 0.0))[1] or 0.0)),
            regions=regions,
            outside_roi=bool(spec.get("outside_roi")) if regions is not None else False,
            outside_mappings=dict(spec.get("outside_mappings") or {}) if regions is not None else {},
        )

    @staticmethod
    def _gpu_spec_channels(spec):
        """The channels this spec actually composes from.

        THE COMPOSITION'S OWN ANSWER (`viewer.step1_compose`), the same two
        functions the CPU coordinator plans with -- not a second opinion
        written here. The drop rule lives in one place: a channel weight,
        a group weight or a nucleus weight of `0.0` is not read, not mapped
        and not composed, and a channel left out of THIS set is therefore
        never one whose Intensity window is worked out.
        """
        if str(spec.get("mode")) == MODE_FUSION:
            return compose_core.fusion_channels(spec.get("groups"),
                                                spec.get("group_weights"),
                                                spec.get("nucleus"))
        return compose_core.overlay_channels(spec.get("weights"))

    def _note_gpu_missing_windows(self, spec, mappings):
        """Ask the SHARED service for a window this frame has not got.

        No percentile is computed here and no second seed cache is kept:
        `Block01DisplayServices` answers whether a pass is outstanding, the
        window arrives through the shared `mapping_changed`, and the badge
        the viewer already has names the channels still being worked out.
        """
        missing = tuple(sorted(self._gpu_spec_channels(spec) - set(mappings)))
        for channel in missing:
            self._request_gpu_seed(channel)
        if missing != self._missing_windows:
            self._missing_windows = missing
        return missing

    def _request_gpu_seed(self, channel):
        source = self._gpu_source()
        key = (source, str(channel))
        if key in self._gpu_seed_requested:
            return False
        port = self._display
        request = getattr(port, "request_mapping_seed", None)
        if request is None:
            return False
        outstanding = bool(request(channel))
        if not outstanding:
            pending = getattr(port, "mapping_seed_pending", None)
            outstanding = bool(pending(channel)) if pending is not None else False
        if outstanding:
            self._gpu_seed_requested.add(key)
        return outstanding

    def _gpu_source(self):
        stack = self.host.stack
        provider = getattr(stack, "provider", None)
        return None if provider is None else provider.source_identity()

    def _gpu_viewport_snapshot(self):
        """What the ONE ViewBox can see, read from it and frozen.

        The camera is not this layer's: the world rectangle is the existing
        ViewBox's own `viewRange()`, and the output size is the widget Qt
        has already given the overlay.
        """
        layer = self.gpu_layer
        stack = self.host.stack
        view_box = getattr(getattr(stack, "view", None), "view_box", None)
        if layer is None or view_box is None:
            raise RuntimeError("no Step1 GPU viewport without a view")
        (x0, x1), (y0, y1) = view_box.viewRange()
        width = max(1, int(layer.width()))
        height = max(1, int(layer.height()))
        try:
            ratio = float(layer.devicePixelRatioF())
        except AttributeError:                              # very old Qt
            ratio = float(layer.devicePixelRatio())
        roi_rect = self._gpu_roi_world_rect(stack)
        from .step1_core_binding import Step1CoreBinding
        if isinstance(self.gpu_binding, Step1CoreBinding) and self.gpu_binding._display_source().regions is not None:
            bbox = self.viewer.roi_bbox()
            roi_rect = ((float(bbox[2]), float(bbox[3]), float(bbox[0]), float(bbox[1]))
                        if bbox else None)
        return ViewportSnapshot((float(x0), float(x1), float(y0), float(y1)),
                                (width, height), ratio if ratio > 0 else 1.0,
                                roi_world_rect=roi_rect,
                                roi_polygon_world=self._gpu_roi_polygon(roi_rect))

    @staticmethod
    def _gpu_roi_world_rect(stack):
        """The analysis region for THIS stack, in the layer's rect order.

        Read from the live source table every submission, so a rebuilt
        stack -- another ROI, another handoff -- brings its own region and
        an old one cannot survive the rebind. `Step1SourceTable.roi_bbox()`
        answers `(y0, y1, x0, x1)`; the layer's rectangles are
        `(x0, x1, y0, y1)`. `None` (a whole-slide project) clips nothing.
        """
        table = getattr(getattr(stack, "provider", None), "source_table", None)
        bbox = None
        if table is not None:
            try:
                bbox = table.roi_bbox()
            except Exception:                               # noqa: BLE001
                bbox = None
        if not bbox or len(bbox) != 4:
            return None
        y0, y1, x0, x1 = (float(v) for v in bbox)
        return (x0, x1, y0, y1)

    def _gpu_roi_polygon(self, roi_rect):
        """The drawn shape for the region THIS stack is clipped to (G3.2c.1).

        Read from the window's active ROI, but only accepted when it belongs
        to `roi_rect`: the layer compares the polygon's own bounds with the
        rectangle and refuses a pair that does not match, so a polygon left
        over from another ROI cannot be stapled onto this source. With no
        rectangle there is no region at all and no polygon either.
        """
        if roi_rect is None:
            return None
        roi = getattr(self._window, "_active_roi", None) or {}
        points = roi.get("polygon_fullres")
        if not points:
            return None
        try:
            return tuple((float(x), float(y)) for x, y in points)
        except (TypeError, ValueError):
            # Shaped wrongly rather than absent: hand it on as given and let
            # the layer refuse it loudly -- silently dropping it here would
            # look exactly like "this ROI has no polygon".
            return tuple(points)

    def _spatial_changed(self):
        """Publish the current display scope and clear an older scope."""
        spec = self.compose.spec()
        regions = spec.get("regions")
        source = getattr(self, "display_regions_source", None)
        if source is not None:
            rois, hidden, outside, _ = source()
            visible = tuple(self._window._roi_id(roi) for roi in rois
                            if (roi.get("type") or roi.get("analysis_region_type")) != "full_wsi"
                            and self._window._roi_id(roi) not in hidden)
            scope = (visible, bool(outside))
        else:
            scope = None
        spatial = (tuple(region[:4] for region in regions),
                   bool(spec.get("outside_roi"))) if regions is not None else (
                       "focus", spec.get("focus_bbox"), scope)
        changed = getattr(self, "_published_spatial", spatial) != spatial
        self._published_spatial = spatial
        self.host._display_regions_spec = ((regions, bool(spec.get("outside_roi")))
                                           if regions is not None else None)
        self._refresh_notice()
        if changed:
            self.compose.refresh("source")
        return changed

    # ── being looked at, or not ───────────────────────────────────────
    def activate(self):
        """Step1 is on screen: follow the owners and compose once.

        The ONE refresh is what picks up a colour, an Intensity window or a
        draft edit made while the user was somewhere else.
        """
        if self.gpu_binding is not None:
            self._connect_gpu_owners()
            self._active = True
            # THE ONE refresh. It re-submits what is already resident with
            # the spec as it now reads, and asks the scheduler for nothing
            # but a channel that became active while Step1 was away.
            self.gpu_binding.refresh_display()
            self._refresh_notice()
            self._connect_view_rect()
            self.publish_view_rect()
            return True
        if self.compose is None:
            return False
        self.compose.connect()
        self._active = True
        if not self._spatial_changed():
            self.compose.refresh("step1-entered")
        self._refresh_notice()
        # THE RECTANGLE FOLLOWS THE STEP: coming back to Step1 takes the
        # Tissue Preview's current-view rectangle back from Step0.
        self._connect_view_rect()
        self.publish_view_rect()
        return True

    def deactivate(self):
        """Step1 is not on screen: stop following, and compose nothing.

        The frames already composed stay in the pool and on the camera they
        were composed for, so coming back is a repaint and not a reload.
        """
        if self.gpu_binding is not None:
            # The textures, the complete coarse and the current fine stay:
            # coming back is a submission, not a reload.
            self._disconnect_gpu_owners()
            self._active = False
            return True
        if self.compose is None:
            return False
        self.compose.disconnect_owners()
        self._active = False
        return True

    # ── not on screen: ask for nothing (block 2a) ─────────────────────
    @property
    def paused(self):
        return self._paused

    def pause_requests(self):
        """Stop every read this viewer would issue. Idempotent.

        `deactivate()` lets the owners go (no draft, colour, Intensity or
        tick reaches a composition); on top of it the GPU binding stops
        following the camera and plans nothing, and on the CPU path the
        controller's own camera reads are switched off. Reads already under
        way may land and are kept; none of them starts a next round.
        """
        if self._paused:
            return False
        self.deactivate()
        self._paused = True
        if self.label_binding is not None:
            self.label_binding.pause()
        if self.gpu_binding is not None:
            self.gpu_binding.pause()
        elif self.host.stack is not None:
            self._set_controller_viewport_requests(
                getattr(self.host.stack, "controller", None), False)
        return True

    def resume_requests(self):
        """Ask again, from the state as it now reads. Idempotent.

        A source that moved while paused is rebuilt first; the mode chosen
        meanwhile reaches the CPU composition; then the camera reads come
        back on and `activate()` follows the owners and refreshes once.
        """
        if not self._paused:
            return False
        self._paused = False
        if self._source_pending is not None:
            reason, self._source_pending = self._source_pending, None
            self.source_changed(reason)
        if self.gpu_binding is not None:
            self.gpu_binding.resume()
            if self.label_binding is not None:
                self.label_binding.resume()
        else:
            if self.compose is not None:
                self.compose.set_mode(self._mode)
            if self.host.stack is not None:
                self._set_controller_viewport_requests(
                    getattr(self.host.stack, "controller", None), True)
        self.activate()
        return True

    # ── the two pictures ──────────────────────────────────────────────
    def set_mode(self, mode):
        """The existing Overlay / Fusion buttons, through the one binding."""
        mode = _compose_mode(mode)
        if self._paused:
            # Recorded only: the picture is composed when this viewer is
            # looked at again (`resume_requests`).
            changed = mode != self._mode
            self._mode = mode
            return changed
        if self.gpu_binding is not None:
            if mode == self._mode:
                return False
            self._mode = mode
            # A different picture, not a coarser one -- and the GPU draws
            # every submission from a cleared target, so nothing of the
            # other mode survives it. No tile is read and no raw texture is
            # uploaded again: the same planes are composed another way.
            return self._refresh_gpu("mode")
        self._mode = mode
        if self.compose is None:
            return False
        return self.compose.set_mode(self._mode)

    def source_changed(self, reason="source"):
        """The handoff, the product or the ROI moved.

        The stack is rebuilt by the viewer binding (which carries the
        viewport across), the composed layer goes with it -- its items are a
        picture of the OLD source -- and a new generation composes the new
        one.
        """
        if self._paused:
            # A rebuild reads (a new controller, its overview); it waits.
            self._source_pending = reason
            return None
        if self.gpu_binding is not None or self.gpu_layer is not None:
            return self._gpu_source_changed(reason)
        if self._display_filter is not None:
            return None                               # closed: never a CPU picture
        source = getattr(self, "display_regions_source", None)
        real_rois = bool(source and any((r.get("type") or r.get("analysis_region_type")) != "full_wsi"
                                        for r in source()[0]))
        stack = self.viewer.open(whole_slide_raw=real_rois)
        if stack is None:
            return None
        # A mount that wanted the GPU and never got it rebuilds its stack
        # through the same overview-less factory, so this picture's
        # controller needs the read here too -- before the composition is
        # attached and asked to draw.
        self._load_overview_for_the_cpu_picture(stack)
        if self.layer is not None:
            # The pool belongs to the view that has just been rebuilt: the
            # old items live in a ViewBox nothing points at any more.
            self.layer.teardown()
        self.layer = Step1ComposedLayer(stack)
        self.layer.attach()
        if self.compose is not None:
            self.compose.attach_layer(self.layer)
            if self._active:
                self.compose.source_changed(reason)
                self._spatial_changed()
        # A NEW STACK IS A NEW ViewBox: the rectangle would otherwise go on
        # following a view nobody is looking at.
        self._connect_view_rect()
        self.publish_view_rect()
        return stack

    def _gpu_source_changed(self, reason="source"):
        """Another product, ROI or dataset, with the GPU backend on screen.

        The old binding and the old GL names go FIRST: the layer is a
        sibling of a ViewBox that is about to be destroyed, and a texture
        read from the old source may not reach the new picture. The viewer
        binding then rebuilds the stack, carrying the viewport across, and a
        new layer and binding start on the new source.
        """
        # The outgoing controller is about to be destroyed by `open()`;
        # it must not issue one last round on its way out.
        self._stop_gpu_backend(restore_controller=False)
        # v16_5 S-Raw: a rebuilt viewer chooses its backend again
        self._rust_refused = ""
        # Masks belong to the source they were resolved for: a new source
        # starts without them until its owner (block 4c) sets them again.
        self._mask_slots = None
        stack = self.viewer.open(self._open_channel if self._display_filter is not None else "")
        if stack is None:
            self._backend = BACKEND_LEGACY
            return None
        if not self._start_gpu_backend(stack):
            if self._display_filter is not None:      # no CPU picture of a narrowed spec
                self.close()
                return None
            self._load_overview_for_the_cpu_picture(stack)
            self._start_cpu_backend(stack)
            return stack
        self._connect_view_rect()
        self.publish_view_rect()
        if self._active:
            self._active = False
            self.activate()
        del reason
        return stack

    def sync_source(self, reason="source"):
        """Rebind IF the handoff, the decisions, the product or the ROI moved.

        Asked whenever Step1 comes forward and whenever a handoff is applied:
        a source that has not moved costs nothing, and one that has must not
        go on being drawn from the old identity's tiles.
        """
        if self.host.stack is None:
            return False
        if not self.viewer.source_moved():
            return False
        return self.source_changed(reason) is not None

    # ── the shared camera port (C4.5a) ────────────────────────────────
    def current_camera(self):
        """`(cx, cy, scale)` of this viewer, or None.

        The SAME measurement Step0 answers with: the centre of what is on
        screen in level-0 coordinates, and screen pixels per level-0 pixel
        from the ViewBox's own `viewPixelSize`. Two different widgets can
        then be put at the same place without either of their aspect locks
        reshaping a rectangle on the way.
        """
        stack = self.host.stack
        view_box = getattr(getattr(stack, "view", None), "view_box", None)
        if view_box is None:
            return None
        try:
            (x0, x1), (y0, y1) = view_box.viewRange()
            per_pixel = float(view_box.viewPixelSize()[0])
        except Exception:                                   # noqa: BLE001
            return None
        width, height = float(x1) - float(x0), float(y1) - float(y0)
        if not (width > 0 and height > 0 and per_pixel > 0):
            return None
        if not all(math.isfinite(v) for v in (x0, x1, y0, y1, per_pixel)):
            return None
        return (float(x0) + width / 2.0, float(y0) + height / 2.0,
                1.0 / per_pixel)

    def apply_camera(self, cx, cy, scale):
        """Put the shared centre and scale on THIS viewer.

        The rectangle is solved for this widget's own size, so the camera
        arrives as a centre and a magnification rather than someone else's
        rectangle, and it goes through the ONE controller's `jump_to` -- the
        same entry a patch button and the Tissue Preview use -- so the tiles
        for where it lands are asked for in the same turn.
        """
        stack = self.host.stack
        view_box = getattr(getattr(stack, "view", None), "view_box", None)
        if view_box is None or not (scale > 0 and math.isfinite(scale)):
            return False
        try:
            w_px, h_px = float(view_box.width()), float(view_box.height())
        except Exception:                                   # noqa: BLE001
            return False
        if not (w_px > 0 and h_px > 0):
            return False
        width, height = w_px / float(scale), h_px / float(scale)
        # Block A1 (C2): exactly this rectangle, in floats, both axes set --
        # the entry Step0 uses (`set_view_rect_l0`). The integer rectangle
        # this used to hand `jump_to` was then re-fitted by the aspect lock:
        # up to half a level-0 pixel per entry, always the same way, and the
        # result became the shared camera, so it accumulated.
        controller = getattr(stack, "controller", None)
        if controller is None:
            return False
        controller.set_view_rect_l0(cx - width / 2.0, cy - height / 2.0, width, height)
        self.host.refresh_status()
        self._kept_camera = (self.current_camera(), (w_px, h_px))
        self.publish_view_rect()
        return True

    def publish_camera(self, reason="", jump=False):
        """Tell the window where this viewer is looking -- only for a user
        navigation or an explicit jump (block A7)."""
        sink = (self.camera_jump_sink if jump and self.camera_jump_sink is not None
                else self.camera_sink)
        if sink is None:
            return False
        camera = self.current_camera()
        if camera is None:
            return False
        sink(camera, reason)
        return True

    # ── the Tissue Preview's current-view rectangle ───────────────────
    def view_rect_l0(self):
        """What this viewer can see, as level-0 `(y0, y1, x0, x1)`, or None."""
        stack = self.host.stack
        view_box = getattr(getattr(stack, "view", None), "view_box", None)
        if view_box is None:
            return None
        try:
            (x0, x1), (y0, y1) = view_box.viewRange()
        except Exception:                                   # noqa: BLE001
            return None
        if not all(math.isfinite(float(v)) for v in (x0, x1, y0, y1)):
            return None
        if float(x1) <= float(x0) or float(y1) <= float(y0):
            return None
        return (float(y0), float(y1), float(x0), float(x1))

    def publish_view_rect(self):
        """Draw THIS viewer's viewport on the shared Tissue Preview.

        The rectangle only: no frame is asked for, no pixels are read, and
        nothing is added to the popup. It is the same `set_current_view_rect`
        Step0 draws its own viewport with, and the step on screen owns it:
        a viewer that is not active, or is paused, publishes nothing
        (block 2a) -- a hidden one resizing must not move the rectangle.
        """
        if not self._publishes_rect or not self._active or self._paused:
            return False
        popup = self._navigator()
        overview = getattr(popup, "overview", None)
        if overview is None:
            return False
        rect = self.view_rect_l0()
        if rect is None:
            clear = getattr(overview, "clear_current_view_rect", None)
            if clear is not None:
                clear()
            return False
        overview.set_current_view_rect(rect)
        return True

    def _navigator(self):
        display = getattr(self._window, "_display", None)
        getter = getattr(display, "navigator", None)
        return None if getter is None else getter()

    def _connect_view_rect(self):
        """Follow the REAL ViewBox, once per stack.

        A rebuilt source means a new ViewBox; the flag lives on the stack so
        the new one is connected and the old one is not reconnected.
        """
        stack = self.host.stack
        view_box = getattr(getattr(stack, "view", None), "view_box", None)
        if view_box is None or getattr(stack, "_step1_rect_connected", False):
            return False
        try:
            view_box.sigRangeChanged.connect(self._on_range_changed)
            # Block A7 (C3): a drag, a wheel or a right-drag zoom -- the user
            # moving -- is the only range change that reaches the camera owner.
            view_box.sigRangeChangedManually.connect(self._on_user_range)
            view_box.sigResized.connect(self._on_view_resized)
        except (AttributeError, RuntimeError, TypeError):
            return False
        self._kept_camera = (self.current_camera(),
                             (float(view_box.width()), float(view_box.height())))
        try:
            stack._step1_rect_connected = True
        except (AttributeError, RuntimeError):
            pass
        return True

    def _on_range_changed(self, *_args):
        """The camera moved -- by hand, by a jump, by a rebuild. The viewer's
        own bookkeeping only: the camera owner hears the user through
        `_on_user_range` and the jumps through their own entries (A7)."""
        self._keep_camera_unless_resizing()
        self.publish_view_rect()
        from .step1_core_binding import Step1CoreBinding
        if (self._active and isinstance(self.gpu_binding, Step1CoreBinding)
                and getattr(self.host, "_display_regions_spec", None) is not None):
            self._refresh_notice()

    def _on_user_range(self, *_args):
        self.publish_camera(self._camera_reason)

    # ── a new drawable size keeps the camera (block A1, C3) ───────────
    # pyqtgraph answers a ViewBox resize by re-fitting its target rectangle
    # into the new aspect (`ViewBox.resizeEvent` -> `updateViewRange`, THEN
    # `sigResized`): the centre stays, the magnification changes. On the first
    # entry into Step1 the page's own layout (dock, bottom bar, channel floor)
    # shrinks the ViewBox right after the shared camera was applied, and that
    # re-fit became the shared camera. The rule here is the plan's invariant
    # (v2.2 §4.3): a drawable may change size, the world anchor and the world
    # units per pixel do not. `_kept_camera` is (camera, ViewBox size) of the
    # last range change that was NOT a resize re-fit -- nothing else.
    def _view_box_size(self):
        view_box = getattr(getattr(self.host.stack, "view", None), "view_box", None)
        if view_box is None:
            return None
        return (float(view_box.width()), float(view_box.height()))

    def _keep_camera_unless_resizing(self):
        size = self._view_box_size()
        kept = getattr(self, "_kept_camera", None)
        if size is None:
            return
        # A range change at another size than the kept one is the re-fit of
        # a resize in progress; `_on_view_resized` follows it at once.
        if kept is None or kept[1] == size or getattr(self, "_restoring_camera", False):
            self._kept_camera = (self.current_camera(), size)

    def _on_view_resized(self, *_args):
        size = self._view_box_size()
        kept = getattr(self, "_kept_camera", None)
        stack = self.host.stack
        controller = getattr(stack, "controller", None)
        if size is None or controller is None:
            return
        if (self._paused or kept is None or kept[0] is None or kept[1] == size
                or not (size[0] > 0 and size[1] > 0)):
            # A paused (hidden) viewer issues no requests; the camera it is
            # entered with is applied on entry anyway.
            self._kept_camera = (self.current_camera(), size)
            return
        cx, cy, scale = kept[0]
        width, height = size[0] / scale, size[1] / scale
        view_box = stack.view.view_box
        # The same channel as the re-fit it corrects -- a plain range change,
        # which the controller answers on its own `sigRangeChanged` path and
        # timers -- only with the right range. Not `set_view_rect_l0`: that
        # issues both request batches at once, extra work a resize never did.
        self._restoring_camera = True
        try:
            view_box.setRange(xRange=(cx - width / 2.0, cx + width / 2.0),
                              yRange=(cy - height / 2.0, cy + height / 2.0), padding=0)
        finally:
            self._restoring_camera = False
        self._kept_camera = (self.current_camera(), size)

    # ── navigation: the same two gestures, the same camera ────────────
    def show_patch(self, bbox):
        moved = self.viewer.show_patch(bbox)
        self._recompose_for_the_camera()
        self.publish_view_rect()
        self.publish_camera(f"{self._camera_reason}-patch", jump=True)
        return moved

    def jump_to_point(self, y, x, size):
        moved = self.viewer.jump_to_point(y, x, size)
        self._recompose_for_the_camera()
        self.publish_view_rect()
        self.publish_camera(f"{self._camera_reason}-preview", jump=True)
        return moved

    def _on_gesture_quiet(self, _snapshot):
        # (block A7, ruling 16: it also follows a programmatic jump, so it
        # does not write the camera owner)
        self._recompose_for_the_camera()
        self.publish_view_rect()

    def _recompose_for_the_camera(self):
        """The camera moved; the draft did not.

        No new generation: what is already composed is still the right
        picture, and the tiles that came into view are the only new work.
        """
        if self.compose is None or not self._active or self._paused:
            return 0
        composed = self.compose.recompose()
        self._refresh_notice()
        return composed

    # ── the information layer ─────────────────────────────────────────
    def _on_windows_missing(self, channels):
        self._missing_windows = tuple(channels or ())
        self._refresh_notice()

    def notice(self):
        """The three sentences the badge may carry, in one string."""
        lines = []
        status = self.host.status
        if status:
            lines.append(status)
        missing = list(self.host.missing_notice or ())
        if missing:
            names = ", ".join(f"{m.channel} ({m.reason})" for m in missing)
            lines.append(
                f"No corrected pixels for {names}. Step0 decided on the "
                f"correction, but its product is not on disk; the channels "
                f"that do have one are drawn.")
        if self._missing_windows:
            names = ", ".join(sorted(self._missing_windows))
            lines.append(
                f"Working out the display window for {names}. The other "
                f"channels are drawn; this one joins them when it is ready.")
        refused = self._gpu_refusals()
        if refused:
            lines.append(refused)
        core_refused = getattr(self, "_rust_core_refused", "")
        if core_refused:
            lines.append(f"The fast viewer is not used: {core_refused}.")
        return "\n".join(lines)

    def _gpu_refusals(self):
        """What the GPU backend could NOT draw, and why. Honest or silent.

        A channel whose complete coarse does not fit the demo budget, and a
        submission whose active working set does not fit the texture cap,
        are both refusals: they are named here rather than papered over with
        partial data, coarser pixels or a quietly larger budget.
        """
        binding = self.gpu_binding
        if binding is None:
            return ""
        stats = binding.stats()
        lines = []
        unavailable = dict(stats.get("unavailable") or {})
        budget = sorted(channel for channel, why in unavailable.items()
                        if "budget" in str(why))
        if budget:
            lines.append(
                f"Not drawing {', '.join(budget)}: the display budget of "
                f"{self._raw_texture_bytes // (1024 * 1024)} MiB has no "
                f"room for them. Nothing is shown from partial data.")
        error = str(stats.get("last_error") or "")
        if "budget" in error or "working set" in error:
            lines.append(f"The display could not be composed: {error}")
        if stats.get("base_overflow_channels"):
            # block A9 S2b, delegated decision 2026-10-09 (codex astra high)
            lines.append(
                f"GPU memory budget exceeded by the base layers of "
                f"{stats['base_overflow_channels']} channels. View not updated.")
        if stats.get("resolution_limited"):
            # block A9 S2b (user ruling 2026-10-09): drawn one or more levels
            # coarser than the zoom asks for, because the GPU budget is full
            lines.append(
                f"Resolution limited by GPU memory: showing pyramid level "
                f"{stats.get('admitted_level')} instead of {stats.get('ideal_level')}.")
        return "\n".join(lines)

    def _refresh_notice(self):
        stack = self.host.stack
        if stack is None:
            return ""
        self.host.refresh_status()
        text = self.notice()
        stack.view.set_status_text(text)
        return text

    # ── teardown ──────────────────────────────────────────────────────
    def close(self):
        """Give everything back: the screen, the owners, the workers."""
        # Nothing starts a read on the way out.
        self._stop_gpu_backend(restore_controller=False)
        if self.compose is not None:
            self.compose.detach_layer()
            self.compose.disconnect_owners()
        if self.layer is not None:
            self.layer.teardown()
        if self.coordinator is not None:
            try:
                self.coordinator.windows_missing.disconnect(
                    self._on_windows_missing)
            except (TypeError, RuntimeError):
                pass
            self.coordinator.shutdown()
        self.viewer.close()
        self.compose = self.layer = self.coordinator = None
        self._active = False
        self.restore_legacy()
        return True
