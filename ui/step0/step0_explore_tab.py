"""The full-image view of the v15 viewer stack, inside Step0.

See `docs/v15_step0_mount_plan.md`. This is no longer a separate trial
tab: it is the Full Image page of the Background Correction workspace's
preview stack, reached by the ⤢ button on a compare panel and left with
"Back to compare". The class keeps its `Step0ExploreTab` name -- it is
still the owner of the viewer stack's lifecycle -- but nothing here is a
top-level tab any more, and the placeholder texts say so.

Scope, deliberately narrow:

* the viewer stack is built LAZILY, on the first opening of the view
  with a dataset loaded, and never twice;
* the SELECTION comes from the caller: each compare panel's ⤢ button asks
  for one result -- Original (`method=None`, so the controller serves raw
  pixels), TopHat or cuCIM -- and the stack is built with that selection
  rather than built as Original and switched afterwards. The parameters
  come from the page's preview provider, never from this file;
* the channel FOLLOWS the page: the stack is built with whatever
  `current_channel` the compare panels hold at build time, and every later
  opening of this view re-reads it and switches if it changed. There is no
  reverse direction -- this view has no channel control of its own to
  change it with;
* a dataset switch tears the old stack down COMPLETELY before anything is
  bound to the new dataset, so no pixel and no source identity of the
  previous dataset can survive;
* teardown order is the pinned one -- `scheduler.shutdown()` (joins
  workers) then `provider.close()`, then the caches are dropped -- and is
  idempotent.

The GPU hand-off IS here, in both directions: a production correction run
SUSPENDS this view first (`release_for_production` ->
`ExploreController.suspend_for_production`, which stops issuing, cancels
what is queued, joins a running floor job and waits the scheduler idle --
nothing is torn down, the pixels stay on screen and the camera is locked),
`resume_from_production` puts it back when the run ends, and a build is
refused while such a run is going (`busy_probe`).

Not here: COVERAGE prefetch, a channel control inside this view and the
reverse sync that would need. (HOT prefetch, the nucleus overlay and
opening the full image on the region the compare panels show are here.) Nothing here writes to Save, to any
config, or to the correction numerics, and nothing here touches the
existing patch preview.
"""

import time
import traceback

from ...qt import QtCore, QtWidgets

from ...core import resource_tiers as _tiers
from ...utils import perf_trace

RAW_CACHE_BYTES = _tiers.STEP0_VIEWER_RAW_CACHE_BYTES  # (block A8 / A5: one place)
CORRECTED_CACHE_BYTES = _tiers.STEP0_VIEWER_CORRECTED_CACHE_BYTES  # (block A8 / A5: one place)
TILE_SIZE = 512

# NOTE: there is no "released" placeholder. A production run SUSPENDS the
# live stack in place (see `release_for_production`): the view stays on
# screen and its badge carries the reason. A release with nothing built yet
# leaves whatever placeholder was up, because there is no view to speak for.

PLACEHOLDER_BUSY = (
    "Background correction is running ({reason}).\n\n"
    "The full image shares the GPU with it, so it cannot open until that "
    "finishes. Try again then."
)

# Three distinct reasons the full image is not on screen. They were one
# constant, which meant a dataset that WAS loaded still got told to load
# one -- the states are separated here so each says something true.
PLACEHOLDER_NO_DATASET = (
    "No image loaded\n\n"
    "Load an OME-TIFF in the Data & Paths box above.\n"
    "The full image then shows the whole slide at full resolution."
)

PLACEHOLDER_NOT_OPEN = (
    "Full image not open\n\n"
    "Use the ⤢ button on a compare panel to open that result -- Original, "
    "TopHat or cuCIM -- at full resolution."
)

PLACEHOLDER_BUILD_FAILED = (
    "Full image could not be opened\n\n"
    "{error}\n\n"
    "The compare panels are unaffected."
)


class ExploreStack:
    """The four objects the tab owns, plus the teardown order contract.

    Kept as a plain object (not a QWidget) so a test can substitute a fake
    without a real slide: everything the tab does to a stack goes through
    this interface.
    """

    def __init__(self, provider, scheduler, controller, view, caches,
                 overlay=None, owns_caches=True):
        self.provider = provider
        self.scheduler = scheduler
        self.controller = controller
        self.view = view
        self.caches = caches
        # THE FULL IMAGE OWNS ITS TWO LRUs, and the compare strip borrows
        # them (`build_compare_stacks(caches=...)`). Ownership is what
        # decides who may empty them: this stack does, on teardown, and the
        # strip never does -- exactly as with `overview_store`.
        self.owns_caches = bool(owns_caches)
        # The additive nucleus layer, or None when the dataset has no
        # nucleus channel. Held here so the host can reach it, but torn down
        # BY the controller, which owns the ordering.
        self.overlay = overlay
        self.torn_down = False

    @property
    def floor_cache(self):
        """The corrected-floor cache this stack's controller owns.

        Exposed for the same reason `overview_store` is: the compare strip
        BORROWS it. A cached floor is filed under `(source, channel, method,
        effective params, level, stride)`, so a floor one controller
        computed is by construction the answer another controller over the
        same slide needs -- and recomputing it is what made right-clicking
        into compare redraw a floor that was on screen a moment earlier.

        This stack OWNS it; the strip is torn down before this one and
        never empties it.
        """
        return getattr(self.controller, "_floor_cache", None)

    @property
    def overview_store(self):
        """The whole-slide overview cache + reader this stack owns.

        Exposed because the compare strip BORROWS it. The overview level of
        a channel is the same pixels whichever viewer asks for it -- the
        cache key is `(source_identity, channel, level)` and
        `source_identity` is derived from the path and the file's stat, so
        two `RawTileProvider`s over the same slide agree on it. Without the
        sharing, opening compare mode on the channel the full image was
        already showing re-read that whole level from disk, synchronously,
        on the GUI thread: 1110 ms of the 1622 ms a cold entry cost, and
        the whole of the blank page the user was looking at.

        This stack OWNS it -- `ExploreController.teardown` shuts the pool
        down -- which is why the strip must be torn down before this one.
        """
        return getattr(self.controller, "_overview_store", None)

    def teardown(self, *, wait_for_floor: bool = False):
        """Idempotent. `ExploreController.teardown` performs, in order,
        `scheduler.shutdown()` (which joins the worker threads) and then
        `provider.close()`. Only THEN are the caches emptied: nothing can
        still be writing into them, and dropping the tuple reference alone
        would free nothing, since the scheduler and the compute layer hold
        their own references to the same two cache objects.

        `wait_for_floor` is passed straight through: True means a hand-off
        to something else that needs the GPU, so a running floor
        computation is waited out rather than joined with a timeout."""
        if self.torn_down:
            return
        self.torn_down = True
        try:
            self.controller.teardown(wait_for_floor=wait_for_floor)
        finally:
            if self.owns_caches:
                for cache in (self.caches or ()):
                    clear = getattr(cache, "clear", None)
                    if clear is not None:
                        clear()
            self.caches = None


def _cleanup_partial_stack(controller, scheduler, provider, view):
    """Undo a half-built stack. Order matters and mirrors the normal path.

    If the controller exists it owns the shutdown sequence -- it also stops
    timers, disconnects signals, joins the floor threads and shuts the
    overview pool down, none of which a bare `scheduler.shutdown()` +
    `provider.close()` would do. Only when there is no controller yet do we
    close the two backend objects directly. The view is dropped either way:
    a widget left parented to the tab would show a dead stack's canvas.
    """
    try:
        if controller is not None:
            controller.teardown()
        else:
            if scheduler is not None:
                scheduler.shutdown()
            if provider is not None:
                provider.close()
    finally:
        if view is not None:
            try:
                view.setParent(None)
                view.deleteLater()
            except RuntimeError:
                pass


def build_default_stack(path, channel, parent_widget=None, *,
                        method=None, params=(), initial_viewport_l0=None,
                        tint=None, nucleus_channel=None, nucleus_tint=None,
                        nucleus_enabled=False):
    """Construct the real viewer stack for `path`.

    `nucleus_channel` adds an additive `RawOverlayLayer` for that channel
    on top of the marker layers -- full-resolution tiles only, no overview
    of its own. It is suppressed while the MARKER is showing that same
    channel, so the nucleus is never added to itself. `nucleus_enabled` is
    the switch's initial position and `nucleus_tint` its colour.

    `tint` is the channel's display colour as floats `(r, g, b)` in 0..1,
    or None for greyscale. It is applied to the built stack, not passed
    into the controller's constructor: it is display state, not identity.

    `initial_viewport_l0` is `(y0, x0, w, h)` in level-0 pixels: where the
    view should OPEN. None means the whole slide. It is applied at the very
    end, after `load_overview` has installed the record synchronously --
    before that, `_blocked_on_overview()` is true and the camera move would
    issue nothing.

    `method` / `params` are the selection the stack should come up WITH --
    `None` / `()` for Original, or `"tophat"` / `"cucim"` with that
    channel's effective parameter. When a method is given it is applied
    BEFORE the overview is installed: at that point
    `_overview_matches_selection()` is false and `_current_bbox` is still
    None, so the controller withholds the floor and issues nothing, and
    `load_overview(ensure_floor=True)` then starts the floor once, already
    against the right method.

    What this buys over building Original and switching afterwards, stated
    no wider than the evidence: the very first viewport request already
    carries the right method/params context, and one `set_selection` call
    with its provisional/precise-generation cancel cycle does not happen.
    NOT claimed: a saved floor job (Original has no method, so it computes
    no floor), fewer raw reads (both paths need raw for the provisional
    display), or a wrong frame avoided -- none of that has a request trace
    behind it.

    When `method is None` the params are normalised to `()`: nothing reads
    them, and letting a caller pass `(15,)` for Original would leave the
    controller's state disagreeing with the triple the caller asked for.

    Explore opens its OWN `RawTileProvider` rather than reusing the page's
    `OMETIFFLoader`: the loader is GUI-thread single-handle, and
    `set_corrected_zarr_store` changes which pixels it returns. The cost,
    stated plainly, is a second set of file handles, a second copy of the
    TIFF metadata and decoder state, and a second application-level tile
    cache. The OS page cache is shared, so that is not duplicated.

    On failure this closes whatever it already created before re-raising:
    a half-built stack must not leave worker threads or an open handle
    behind.
    """
    import pyqtgraph as pg

    from ...viewer.caches import LRUByteCache
    from ...viewer.correction_compute import CorrectionCompute
    from ...viewer.explore_view import (ExploreController, ExploreView,
                                        RawOverlayLayer)
    from ...viewer.source_tile_provider import open_viewer_source
    from ...viewer.scheduler import TileScheduler
    from ...viewer.tile_types import TileGridSpec

    # Match main.py: standalone construction must not render transposed.
    pg.setConfigOptions(imageAxisOrder="row-major")

    provider = None
    scheduler = None
    controller = None
    view = None
    overlay = None
    try:
        provider = open_viewer_source(path)        # through PixelSource (A9-P)
        if not channel or channel not in provider.channel_names:
            channel = provider.channel_names[0]
        raw_cache = LRUByteCache(RAW_CACHE_BYTES)
        corrected_cache = LRUByteCache(CORRECTED_CACHE_BYTES)
        compute = CorrectionCompute(provider, raw_cache)
        scheduler = TileScheduler(provider, compute, raw_cache, corrected_cache)
        grid = TileGridSpec(tile_size=TILE_SIZE, source_chunk_shape=(),
                            grid_version="v1")
        view = ExploreView(parent_widget)
        controller = ExploreController(provider, scheduler, compute, grid,
                                       view, channel)
        if method is None:
            params = ()
        else:
            # Before the overview: withheld, so this issues nothing (see
            # this function's docstring).
            controller.set_selection(method=method, params=tuple(params))
        # `ensure_floor` only where there is a method to compute a floor
        # for; Original needs none.
        # Before the camera move, so the first painted frame is already the
        # right colour rather than a grey flash.
        if tint is not None:
            controller.set_tint(tint)
        if nucleus_channel and nucleus_channel in provider.channel_names:
            overlay = RawOverlayLayer(provider, scheduler, grid, view,
                                      nucleus_channel)
            controller.attach_overlay(overlay)
            if nucleus_tint is not None:
                overlay.set_tint(nucleus_tint)
            overlay.set_suppressed(nucleus_channel == channel,
                                   host=controller)
            overlay.set_enabled(bool(nucleus_enabled), host=controller)
        # OFF the GUI thread (docs/f5_tma_display_plan.md §12, user ruling
        # 2026-10-20): the first read of a slide also builds its tile plan and
        # took 2-4 s on the GUI thread at Step0 Load, freezing the Tissue
        # preview's drag. A record already resident installs at once; else
        # the shared overview worker reads it and `on_overview_delivered`
        # installs it, starts the floor and issues the viewport's tiles --
        # until then nothing is drawn or requested (`_blocked_on_overview`).
        controller.switch_overview_for_current_channel()
        # Open where the caller asked, else on the whole slide. Without an
        # explicit range the ViewBox keeps its default one, no tile is
        # visible, and the view would come up empty even though the stack is
        # healthy.
        if initial_viewport_l0 is not None:
            # `jump_to` and not a bare `setRange`: it moves the camera
            # through the real range-changed path and then issues both
            # request batches at once, instead of waiting out the 30ms
            # motion timer for pixels the user is already looking at.
            controller.jump_to(*(int(v) for v in initial_viewport_l0))
        else:
            h0, w0 = provider.level_shape(0)
            view.view_box.setRange(xRange=(0, w0), yRange=(0, h0), padding=0)
        return ExploreStack(provider, scheduler, controller, view,
                            (raw_cache, corrected_cache), overlay=overlay)
    except Exception:
        # `load_overview` and `setRange` run AFTER the controller exists, so
        # the failure path must be able to unwind a controller, not just the
        # two backend objects.
        try:
            _cleanup_partial_stack(controller, scheduler, provider, view)
        except Exception:
            pass
        raise


class Step0ExploreTab(QtWidgets.QWidget):
    """Hosts the Explore stack for the currently loaded dataset."""

    #: S0-C: the engine's first picture of this stack is on screen
    engine_first_picture = QtCore.Signal()

    def __init__(self, page=None, stack_factory=build_default_stack,
                 parent=None, busy_probe=None):
        """`busy_probe` is an optional read-only callable returning the name
        of a production correction run in progress, or None when the GPU is
        free. The host owns that judgement -- this tab asks, and never
        inspects the host's worker handles itself. Default None means
        "never busy", which is what every existing caller gets.
        """
        super().__init__(parent)
        self._page = page
        self._stack_factory = stack_factory
        self._busy_probe = busy_probe
        self._stack = None
        self._dataset_path = None
        self._build_attempts = 0
        self._build_error = None
        # Neighbour/current-channel preparation. One coordinator for this
        # one viewer, mounted on the stack it is looking at and torn down
        # with it. See `start_hot`.
        self._hot = None
        self._hot_specs_provider = None
        # Set by `release_for_production`, cleared by `resume_from_production`
        # or by anything that discards the stack: the live stack is
        # SUSPENDED for a production run and must be resumed afterwards.
        self._released = False
        # The Rust viewer core on this stack (docs/v17_step0_engine_plan.md
        # §10), or None: the Python picture alone.
        self._engine = None

        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QtWidgets.QLabel(PLACEHOLDER_NO_DATASET)
        self._placeholder.setAlignment(QtCore.Qt.AlignCenter)
        self._placeholder.setWordWrap(True)
        self._placeholder.setAutoFillBackground(True)
        self._layout.addWidget(self._placeholder)

        # An application quitting is a teardown point like any other: the
        # worker threads must be joined and the handles closed while the
        # objects are still alive.
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.teardown)
        # Destroying or replacing the Step0 page is a teardown point too --
        # relying on Python GC to collect a stack that owns 12 worker
        # threads and two open file handles is not a lifecycle contract.
        # `QObject.destroyed` is emitted at the start of the page's
        # destructor, BEFORE its children are deleted, so the stack is still
        # intact here; `_discard_stack` is defensive about the widget side
        # regardless.
        if isinstance(page, QtCore.QObject):
            page.destroyed.connect(self._on_page_destroyed)

    # ── state, readable by tests and by the page ──────────────────────
    @property
    def stack(self):
        return self._stack

    @property
    def dataset_path(self):
        return self._dataset_path

    @property
    def build_attempts(self):
        return self._build_attempts

    @property
    def engine(self):
        """The engine mount on the live stack, or None."""
        return self._engine

    @property
    def backend(self):
        """`rust` while the engine serves this stack (it may still leave a
        live preview to the Python picture), else `python`."""
        engine = self._engine
        return "rust" if engine is not None and not engine.refused else "python"

    def _engine_should_run(self):
        """The engine works only while this view is on screen and not
        given up to a production run (§10.7)."""
        return self._stack is not None and self.isVisible() and not self._released

    def _engine_follow(self):
        if self._engine is not None:
            self._engine.set_running(self._engine_should_run())

    @property
    def released(self):
        """True between `release_for_production` and the matching
        `resume_from_production` (or a dataset change / teardown): the live
        stack is suspended because a production run asked for the GPU."""
        return self._released

    # ── preparing the OTHER method of the current channel (HOT) ───────
    #
    # THE FULL IMAGE IS ONE PANEL. It shows one channel through one method,
    # so the moment the user switches TopHat <-> cuCIM the second method is
    # computed from scratch and they wait for it. The compare strip does not
    # have this problem: its three panels show Original, TopHat and cuCIM of
    # the same channel at once, so both corrected methods are already being
    # prepared in the foreground.
    #
    # This mounts the SAME production coordinator the strip uses
    # (`viewer.multichannel_prefetch.MultiChannelPrefetchController`) on this
    # tab's own stack -- its scheduler, its corrected cache, its overview
    # store -- with `include_center=True`, which is what adds the current
    # channel's own two methods to the plan. The neighbours it also prepares
    # are the same i-1/i+1/i-2/i+2 neighbourhood, by the same rule.
    #
    # It writes CACHES ONLY. It never touches the view, the pools or the
    # camera: a prepared method is one whose corrected tiles are resident, so
    # switching to it is a cache read instead of a computation. What the user
    # sees is still produced by the one controller, from the same code path
    # as an unprepared method.

    def set_hot_specs_provider(self, provider):
        """Install the callback that answers "which channels, in what order".

        `provider()` returns the `ChannelCorrectionSpec`s for every channel
        the user can switch to, IN THE ORDER THE USER SEES THEM -- the
        page's answer, not this tab's, and the same one the compare strip
        asks for. A callback rather than a list because the parameters in it
        are live: it is re-read on every re-plan, so a spec can never be
        older than the last plan.
        """
        self._hot_specs_provider = provider

    @property
    def hot(self):
        """The live coordinator, or None. For tests and measurement."""
        return self._hot

    def hot_stats(self):
        """Its counters, or None when it is not running."""
        return dict(self._hot.stats) if self._hot is not None else None

    def _hot_specs(self):
        provider = self._hot_specs_provider
        if provider is None:
            return ()
        try:
            return tuple(provider() or ())
        except Exception:                                   # noqa: BLE001
            return ()

    def start_hot(self):
        """Mount the coordinator, or re-plan the one already mounted.

        Refuses when there is no stack, while the stack is SUSPENDED for a
        production run, and while this tab is not visible -- preparing
        channels for a viewer nobody is looking at is exactly the hidden
        work the suspend contract exists to stop, and it is what would
        otherwise keep Step0 reading while Step1 is on screen.
        """
        if self._stack is None or self._released or not self.isVisible():
            return None
        specs = self._hot_specs()
        if not specs:
            return None
        if self._hot is not None:
            self._hot.set_specs(specs)
            self._hot.replan()
            return self._hot
        from ...viewer.multichannel_prefetch import (
            MultiChannelPrefetchController)
        try:
            hot = MultiChannelPrefetchController(
                self._stack.controller, self._stack.scheduler, specs,
                self._stack.controller.grid, include_center=True, parent=self)
        except Exception:                                   # noqa: BLE001
            # A viewer that cannot prepare its methods is a slower viewer,
            # never a broken one.
            return None
        self._hot = hot
        # The camera is already sitting where the user put it, so there is no
        # gesture left to go quiet on its own. `replan` arms the same
        # confirmation a real settle would.
        hot.replan()
        return hot

    def stop_hot(self):
        """Cancel it and let go of the host. Idempotent."""
        hot, self._hot = self._hot, None
        if hot is None:
            return
        try:
            hot.stop()
        except Exception:                                   # noqa: BLE001
            pass
        try:
            hot.setParent(None)
            hot.deleteLater()
        except RuntimeError:
            pass

    def refresh_hot(self):
        """Re-read the specs. A no-op when nothing it cares about moved."""
        if self._hot is None:
            return
        self._hot.set_specs(self._hot_specs())

    # Qt's own lifecycle is the whole gate: switching to Step1 hides this
    # widget's page, so `hideEvent` arrives and the preparation stops; coming
    # back to Step0 shows it again and `showEvent` restarts it against
    # whatever channel, method and viewport are current by then. No new
    # signal, no step registry, no second notion of "active".
    def showEvent(self, event):
        super().showEvent(event)
        self.start_hot()
        self._engine_follow()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.stop_hot()
        self._engine_follow()

    # ── lifecycle ─────────────────────────────────────────────────────
    def set_dataset(self, path):
        """Bind a dataset (or None). Tears the previous stack down FIRST.

        Ordering is the whole point: the old provider is closed and the old
        caches dropped before the new path is recorded, so no pixel and no
        source identity of the previous dataset can survive into the next
        one -- not even transiently on screen.
        """
        self._discard_stack()
        self._dataset_path = path or None
        self._build_error = None
        # A bound dataset is NOT the "load something" state: the view simply
        # has not been opened yet, and it is opened from a compare panel.
        self._show_placeholder(PLACEHOLDER_NO_DATASET
                               if self._dataset_path is None
                               else PLACEHOLDER_NOT_OPEN)

    def activate(self):
        """Open-the-view lifecycle entry: build if needed, else re-sync.

        No production caller since the full image became a page of the
        preview stack -- `show_source` is the live entry point, because
        every real way in names a result. This is kept as the
        selection-free form of the same lifecycle: build on first open with
        whatever channel the compare panels hold, re-read that channel on
        every later open. It stays because a host that reopens the view
        without naming a method needs exactly this, and because the pull
        semantics below are the contract `show_source` builds on.

        Two jobs. The first call with a dataset loaded BUILDS the stack,
        using whatever channel the compare panels have selected right then,
        and never builds again for the same dataset. Every later call PULLS
        that selection again: the user picks a channel over there, comes
        back here, and sees it.

        Pull rather than subscribe, deliberately. A signal connection would
        have to decide what to do while this view is hidden -- switching an
        invisible view costs a synchronous overview read for nothing -- and
        would fire once per intermediate selection on the way to the one the
        user actually wants. Reading on entry answers both by construction:
        it happens only when the view is about to be seen, and it sees only
        the final choice.

        The channel is compared before switching. `set_selection` is not
        free even for the channel already displayed: it cancels the
        directional prefetch and re-enters the provisional state.
        """
        if self._dataset_path is None:
            return
        if self._stack is not None:
            self._pull_channel_from_page()
            return
        if self._build_error is not None:
            # A failed build is not retried silently on every tab click;
            # the user gets the error until the dataset is reloaded.
            return
        self._build(getattr(self._page, "current_channel", None))

    def _build(self, channel, *, method=None, params=(),
              viewport_l0=None, tint=None, nucleus=None):
        """The one build path, used by `activate` and by `show_source`.

        Kept single deliberately: a second construction site is how the
        failure handling, the logging and the placeholder state drift apart.
        It is also the single place the production-run gate is checked: a
        stack built while a correction run is going would put a second user
        on the GPU, which is exactly what the release on the other side
        exists to prevent.
        """
        busy = self._busy_probe() if self._busy_probe is not None else None
        if busy:
            print(f"[explore] refusing to build: {busy} is running",
                  flush=True)
            self._show_placeholder(PLACEHOLDER_BUSY.format(reason=busy))
            return
        self._build_attempts += 1
        # Lifecycle logging, deliberately kept: building this stack blocks
        # the GUI thread (a synchronous overview read), so when a manual test
        # reports "nothing appeared" the log has to be able to say whether
        # the build ran at all, and how long it took.
        print(f"[explore] building stack: {self._dataset_path} "
              f"channel={channel!r} method={method!r} params={tuple(params)!r} "
              f"viewport_l0={viewport_l0!r}",
              flush=True)
        t0 = time.perf_counter()
        try:
            stack = self._stack_factory(self._dataset_path, channel, self,
                                        method=method, params=tuple(params),
                                        initial_viewport_l0=viewport_l0,
                                        tint=tint, **dict(nucleus or {}))
        except Exception as exc:
            self._build_error = exc
            print(f"[explore] build FAILED after "
                  f"{(time.perf_counter() - t0) * 1000:.0f} ms: {exc}",
                  flush=True)
            self._show_placeholder(
                PLACEHOLDER_BUILD_FAILED.format(error=exc))
            traceback.print_exc()
            return
        self._stack = stack
        refresh = getattr(self._page, "_refresh_raw_display", None)
        if refresh is not None:
            refresh(stack=stack)
        # The overview is read OFF the GUI thread now (§12): a read that
        # fails is the build failure it used to be, reported the same way.
        # the read the build is waiting on (none when the record was resident
        # and installed at once)
        installed = getattr(stack.controller, "_overview_matches_selection", lambda: False)()
        self._first_overview = None if installed else (stack, str(channel))
        try:
            stack.controller.overview_prepared.connect(
                lambda source, ch, level, ok, st=stack: self._on_first_overview(st, ch, ok))
        except (AttributeError, TypeError):
            pass
        self._show_widget(stack.view)
        self._start_engine(stack)
        print(f"[explore] stack ready in "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)
        # A fresh stack has a fresh scheduler and a fresh corrected cache,
        # so the preparation is mounted on THIS one or not at all.
        self.start_hot()

    def _start_engine(self, stack):
        """The Rust core on a stack this tab built with its real factory,
        when the shared backend switch asks for it (§3.2, §10.2). A stack
        from an injected factory stays on the Python picture."""
        from .engine_mount import Step0EngineMount, engine_refusal
        if self._stack_factory is not build_default_stack:
            return
        why = engine_refusal()
        if why:
            if why != "python":
                print(f"[explore] engine not used: {why}", flush=True)
            return
        mount = Step0EngineMount(stack, parent=self)
        if not mount.start(stack.view):
            mount.close()
            mount.deleteLater()
            return
        self._engine = mount
        mount.first_picture.connect(self.engine_first_picture.emit)
        self._engine_follow()

    def show_source(self, channel, method, params=(), *, viewport_l0=None,
                    tint=None, nucleus=None):
        """Show `(channel, method, params)`, building the stack if needed.

        The drill-down entry point: the compare panels' "full image" buttons
        each name one result, and this is how they ask for it. Original is
        `method=None, params=()`.

        Two rules, both about not doing work twice:

        * with no stack yet, the stack is BUILT with this selection, so the
          first viewport request already carries the right method/params
          and no extra `set_selection` (with its provisional/generation
          cancel cycle) is needed;
        * with a stack already up, the WHOLE triple is compared first and
          `set_selection` is called only if something differs.
          `set_selection` is not free even for an identical selection: it
          cancels the directional prefetch and re-enters the provisional
          state.

        `tint` is the channel's display colour, applied on both paths and
        before any camera move so no frame is painted in the previous
        channel's colour. None leaves the colour alone on the warm path and
        means greyscale on the cold one.

        `viewport_l0` -- `(y0, x0, w, h)` in level-0 pixels -- is where to
        OPEN or MOVE the view. It is honoured on both paths, and on the warm
        path it is honoured EVEN WHEN the triple is unchanged: the same ⤢
        button clicked again is the user asking to see this region, and the
        region is whatever the compare panel shows now. It is applied AFTER
        `set_selection` so the camera move issues requests for the selection
        already in force, rather than for the one being replaced. None means
        "leave the view where it is" on the warm path and "whole slide" on
        the cold one -- nothing is remembered either way, so a refused or
        failed build leaves no stale target behind.

        `method=None` (Original) always means `params=()`: the parameters
        are not read in that case, and accepting them would let this report
        success for a triple the controller does not actually hold.

        Returns True when the selection has been ACCEPTED and a stack is
        available to serve it -- not that its pixels or its floor are on
        screen yet; those arrive asynchronously. False when there is
        nothing to serve it with: no dataset bound, or a build that failed.
        """
        if self._dataset_path is None:
            return False

        params = () if method is None else tuple(params)
        wanted = (channel, method, params)
        if self._stack is None:
            if self._build_error is not None:
                return False
            self._build(channel, method=method, params=params,
                        viewport_l0=viewport_l0, tint=tint, nucleus=nucleus)
            return self._stack is not None

        controller = self._stack.controller
        current = (controller.channel, controller.method,
                   tuple(controller.params))
        if current != wanted:
            print(f"[explore] switching source: {current} -> {wanted}",
                  flush=True)
            if self._engine is not None:
                # before the selection: a switch to the Python picture
                # turns its supply on first (§10.5.4)
                self._engine.before_selection(channel, method, params)
            controller.set_selection(channel=channel, method=method,
                                     params=params)
        # Colour BEFORE the camera move: a channel switch changes the tint
        # too, and setting it after would paint one frame of the new
        # channel in the old channel's colour.
        if tint is not None:
            controller.set_tint(tint)
        # The nucleus overlay is suppressed exactly while the MARKER shows
        # that same channel; re-evaluated on every source change because a
        # channel switch is what moves it in and out of that state. The
        # user's switch is not touched.
        overlay = getattr(self._stack, "overlay", None)
        if overlay is not None:
            overlay.set_suppressed(overlay.channel == channel,
                                   host=controller)
        if viewport_l0 is not None:
            controller.jump_to(*(int(v) for v in viewport_l0))
        refresh = getattr(self._page, "_refresh_raw_display", None)
        if refresh is not None:
            refresh(stack=self._stack)
        if self._engine is not None:
            self._engine.sync()
        # The channel or the parameters may just have moved, and the specs
        # are the page's live answer. `set_specs` is a no-op when nothing it
        # cares about changed, so this costs nothing on a repeat click.
        if self._hot is None:
            self.start_hot()
        else:
            self.refresh_hot()
        return True

    def _pull_channel_from_page(self):
        """Re-read the page's channel and switch to it if it changed.

        Only on a real change, and only for a real channel: None (no
        selection, or the page between datasets) and the empty string leave
        the view alone rather than switching it to nothing.
        """
        channel = getattr(self._page, "current_channel", None)
        if not channel:
            return
        controller = self._stack.controller
        if channel == controller.channel:
            return
        print(f"[explore] following the page's channel: "
              f"{controller.channel!r} -> {channel!r}", flush=True)
        if self._engine is not None:
            self._engine.before_selection(channel, controller.method, tuple(controller.params))
        controller.set_selection(channel=channel)
        if self._engine is not None:
            self._engine.sync()

    def release_for_production(self, reason, keep_picture=False):
        """Give the GPU up to a production correction run -- by SUSPENDING
        the live stack, not by tearing it down.

        `ExploreController.suspend_for_production` stops every request
        path, cancels what is queued, joins a running floor computation
        (this blocks until the GPU is actually free: the hand-off) and waits
        the scheduler idle. The pools, caches, provider and scheduler stay;
        the pixels stay on screen; the camera is locked and the badge says
        why. `resume_from_production` reverses it in place, so the user
        gets the same image back at the same viewport with no rebuild and
        no flash.

        Idempotent; a no-op when no stack exists (the placeholder is left
        alone in that case, so a "no dataset" message is not overwritten).
        """
        if self._stack is None or self._released:
            return
        # BEFORE the suspend: its queued work is cancelled with its own
        # generation rather than being waited out by the scheduler drain.
        self.stop_hot()
        kept = False
        if self._engine is not None:
            # the patch background correction may keep the engine's picture
            # (plan §13); its requests are cancelled before the drain below
            kept = bool(self._engine.release_for_production(keep_picture=keep_picture))
        t0 = time.perf_counter()
        timings = self._stack.controller.suspend_for_production(reason) or {}
        if kept and timings.get("scheduler_drained") is False:
            perf_trace.mark("step0.keep_drain_timeout")
        self._released = True
        print(f"[explore] suspended for {reason} in "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms "
              f"(floor join {timings.get('floor_join_ms', 0):.0f} ms, "
              f"scheduler drain {timings.get('scheduler_drain_ms', 0):.0f} ms, "
              f"drained={timings.get('scheduler_drained', 'n/a')})", flush=True)

    def begin_release_for_production(self, reason, cancelled=None, keep_picture=False):
        """`release_for_production` without blocking (block CS P2, Step0
        Save only): returns `(event, timings)` -- the event is set once the
        floor computation has ended and the scheduler reached idle; already
        set when there is no stack or it is already released. With
        `keep_picture` the engine keeps its picture through the run (no
        prepare: nothing blocks here), the user's item 2."""
        import threading
        if self._stack is None:
            done = threading.Event()
            done.set()
            return done, {}
        # (already released: the controller still waits for the work to end)
        self.stop_hot()
        if self._engine is not None:
            self._engine.release_for_production(keep_picture=keep_picture, prepare=False)
        done, timings = self._stack.controller.begin_suspend_for_production(
            reason, cancelled=cancelled)
        self._released = True
        return done, timings

    def resume_from_production(self):
        """The production run that suspended the stack is over: unlock the
        camera and re-issue for the current viewport. No-op unless a stack
        is actually suspended."""
        if self._stack is None or not self._released:
            self._released = False
            return
        self._released = False
        self._stack.controller.resume_from_production()
        self.start_hot()
        self._engine_follow()
        print("[explore] resumed after production run", flush=True)

    def teardown(self, *, wait_for_floor: bool = False):
        """Idempotent full teardown. Safe to call from `aboutToQuit`, from
        the page's destruction, from the page's own cleanup entry point, or
        twice.

        `wait_for_floor=True` is the HAND-OFF form: the caller is about to
        run something else on the GPU, so this must not return while a
        floor computation is still using it. It blocks for as long as that
        job needs. The host asks for it through this argument rather than
        by reaching into the controller's thread list.
        """
        self._discard_stack(wait_for_floor=wait_for_floor)

    def _on_page_destroyed(self, *_args):
        self._page = None
        self.teardown()

    def _on_first_overview(self, stack, channel, ok):
        """The build's OWN background overview read (its first channel) has
        finished. Its failure is a failed build: placeholder, message, stack
        gone, refused until the dataset is bound again (as before §12). Any
        later channel's failure is the controller's own business, as it
        always was: a working stack is never discarded for it."""
        first = self.__dict__.get("_first_overview")
        if first is None or first[0] is not stack:
            return
        # ANY delivery ends the watch: the build's own read (decided now), or
        # another channel's -- the user moved on before it came, the shared
        # store dropped that waiter, and it will never be reported
        self._first_overview = None
        if str(channel) != first[1] or ok or stack is not self._stack:
            return
        exc = RuntimeError(f"the overview of {channel!r} could not be read")
        self._build_error = exc
        print(f"[explore] build FAILED: {exc}", flush=True)
        self._discard_stack()
        self._show_placeholder(PLACEHOLDER_BUILD_FAILED.format(error=exc))

    # ── internals ─────────────────────────────────────────────────────
    def _discard_stack(self, *, wait_for_floor: bool = False):
        # A suspended stack is torn down like any other; the suspension
        # simply ends with it. The preparation goes first: it holds the
        # controller and the scheduler that are about to be shut down.
        self.stop_hot()
        self._released = False
        # the engine first: its cores read the slide the stack is closing
        engine, self._engine = self._engine, None
        if engine is not None:
            engine.close()
            engine.deleteLater()
        stack, self._stack = self._stack, None
        if stack is None:
            return
        print(f"[explore] tearing stack down "
              f"(wait_for_floor={wait_for_floor})", flush=True)
        try:
            stack.teardown(wait_for_floor=wait_for_floor)
        finally:
            view = getattr(stack, "view", None)
            if view is not None:
                # The C++ side may already be going away when this runs from
                # the page's destruction; the backend shutdown above is what
                # matters and has already happened.
                try:
                    self._layout.removeWidget(view)
                    view.setParent(None)
                    view.deleteLater()
                except RuntimeError:
                    pass

    def _show_placeholder(self, text):
        self._placeholder.setText(text)
        self._show_widget(self._placeholder)

    def _show_widget(self, widget):
        # Membership in the LAYOUT, not parenthood. `ExploreView` is built
        # with this tab as its Qt parent, so a parenthood test skipped
        # `addWidget` entirely: the view was a child of the tab but under no
        # layout, so it got no geometry and the tab came up blank while the
        # stack behind it was perfectly healthy.
        if self._layout.indexOf(widget) < 0:
            self._layout.addWidget(widget)
        for i in range(self._layout.count()):
            item = self._layout.itemAt(i).widget()
            if item is not None:
                item.setVisible(item is widget)
