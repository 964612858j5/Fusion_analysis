"""Step0 Explore: fixed-world-coordinate per-tile pyqtgraph view + controller.

See docs/v15_step0_explore_integration.md (authoritative design) and the
architecture-correction task that produced this rewrite. This module
implements ONLY: ExploreView (the per-tile-item widget) and
ExploreController (viewport tracking, tile requesting, settle debounce,
provisional-state management, teardown). Explicitly OUT of scope here:
Step0Page mounting, Compare 2x2, idle prefetch, OpenGL.

## Odon-style per-tile rendering (replaces the earlier mosaic-canvas design)

Every delivered tile becomes its OWN `pg.ImageItem`, placed ONCE in the
full-resolution (level-0) WORLD coordinate system via `setRect` computed
from its own (level, tx, ty) using UNROUNDED, PER-AXIS downsample factors
(`provider.level_downsample_yx`). Items never move and are never migrated
into a shared canvas; there is no mosaic reallocation. A `TileItemPool` per
layer (raw, precise) keys items by `(level, tx, ty)` and updates an
existing item's pixels in place (`setImage`) when a newer result lands for
the same address, instead of creating a new item. The pinned overview stays
a single always-resident `pg.ImageItem`.

## World coordinate system

A tile at pyramid level L with top-left (y0, x0) in level-L pixels is drawn
via `setRect(QRectF(x0*ds_x, y0*ds_y, w*ds_x, h*ds_y))` where
`(ds_y, ds_x) = provider.level_downsample_yx(L)` -- unrounded, independent
per axis, so non-square-ratio pyramids and long tile runs never accumulate
drift. Level switches therefore never shift already-drawn content, and
`jump_to()` addresses level-0 coordinates directly.

Every `pg.ImageItem` (overview, raw-pool, precise-pool) is constructed with
`axisOrder="row-major"` EXPLICITLY -- never relying on the process-global
`pg.setConfigOptions(imageAxisOrder=...)`, which a standalone script (or a
future host window) might not have set, producing a transposed render.

## Smooth tile scaling

A pooled tile is almost never drawn at 1:1. The controller picks the
pyramid level whose downsample factor is the closest one AT OR ABOVE the
camera's, so the residual scale sits somewhere in (0.25, 1] for a 4x
pyramid, and during a gesture it moves continuously. `pg.ImageItem.paint`
is a single `painter.drawImage(rect, qimage)` and sets no render hints of
its own, so without `QPainter.SmoothPixmapTransform` Qt's raster engine
resamples with NEAREST NEIGHBOUR: at a 0.3-0.5 residual scale that throws
away two of every three source pixels, which is exactly the crawling,
blocky look during a zoom. `ExploreView.__init__` sets the hint once on
the `GraphicsLayoutWidget`, the QGraphicsView that supplies the painter
to every item in the scene -- both tile pools, the overview, the
corrected floor, and `RawOverlayLayer`, which shares this ViewBox.

Measured (36 512-px tiles, 1200x900 widget, offscreen raster, mean of 40
`grab()` frames), nearest -> smooth:

    residual scale 0.30:  5.3 -> 17.6 ms/frame
    residual scale 0.50:  5.1 -> 17.4 ms/frame
    residual scale 0.75:  4.5 -> 10.3 ms/frame
    residual scale 0.98:  4.3 ->  8.4 ms/frame

HONEST COST: this is 2-3.4x the paint time, far above a 20% budget, and
it is paid on every frame of a pan as well as a zoom. It is accepted
because the absolute number stays inside a frame budget (17.6 ms worst
case is ~55 fps, and the viewport is not repainted more often than the
30 ms motion tick) and the aliasing it removes is the specific artifact
being complained about. If it ever needs to be cheaper, the answer is the
reference viewer's: an OpenGL viewport with GL_LINEAR, where the filtering
is free -- not a smaller hint.

`QPainter.Antialiasing` was measured alongside and is NOT set: it affects
only path rendering, so on this scene it changed nothing but the outermost
pixel row of each tile rect (mean |diff| 0.42/255 across the frame).

## Level switching without clearing; active draw set

Switching the displayed pyramid level does NOT clear previously-drawn
items from either pool -- their world rects remain correct (they were
computed from their own level's geometry) so they stay visually aligned;
only their z-order and VISIBILITY change relative to the new level's
tiles. Each pooled item's zValue is `layer_base_z + (num_levels - level)`,
so a FINER level (smaller `level` int, higher resolution) draws ABOVE a
coarser one within the same layer -- caching is not visibility, and this
z-order fact is exactly why an item finer than the current level can never
be allowed to stay visible: it would draw on top and show stale,
differently-corrected pixels (this was bug: a leftover fine-level tile
sitting at the viewport center after zoom-out never got pruned because it
was inside the viewport, and it stayed both cached AND visible forever).
`TileItemPool.apply_visibility(current_level, ...)` is the active-draw-set
policy that fixes this: an item strictly FINER than `current_level` is
ALWAYS hidden (never drawn, regardless of budget/viewport); an item AT
`current_level` follows the caller's `current_level_visible` flag; an item
COARSER than `current_level` (a fallback while the current level fills in)
follows `coarser_visible`. Hiding is independent of pooling/pruning --
a hidden item stays cached and is instantly re-shown the moment zooming
back in makes it the current (or a coarser-fallback) level again. Pruning
(eviction from the pool entirely) still only happens once the per-layer
budget is exceeded, for items both off-level and outside the viewport
(with margin).

## Anti-checkerboard for precise tiles (design doc §1.2 / cheap group gate)
## + corrected floor + single-stage motion guarantee

Corrected (precise) tiles are brightness-normalized per-tile relative to
their own local background; sitting a corrected tile next to a raw tile
produces a visible cross-stage seam. `_coverage_complete()` still computes
a single cheap boolean -- "every tile in the CURRENT wanted set (at the
current level, under the current selection context) has a matching,
current `CorrectionKey` recorded against it" -- and `_precise_visible` /
`view.precise_visible` still mean exactly that; `_maybe_exit_provisional`
still uses it for the provisional badge. What CHANGED is what that boolean
is used to gate.

An earlier round used `covered` as an ATOMIC visibility gate on the whole
current level: any single missing tile (e.g. one more tile entering the
wanted set mid-pan) hid EVERY current-level precise item at once, dropping
the whole viewport down to the coarser fallback and snapping back --
visible as a whole-viewport flash on every camera motion, worse than the
bug it was meant to prevent. That was only ever justified as anti-
checkerboard protection against a corrected tile sitting next to a RAW
tile (a hard cross-stage seam). It was NOT protection against a corrected
tile sitting next to another CORRECTED-stage image (a coarser precise tile
or the corrected floor) -- that is a sharpness difference, not a stage
seam, and was always fine to show.

So the atomic gate now applies ONLY while raw pixels can still reach the
screen, i.e. only until the corrected floor is ready (`floor_ok` below):

    current_level_visible = True if floor_ok else covered

Once the floor is ready the raw layer is forced entirely invisible (next
paragraph), so whatever sits under a missing current-level precise tile is
itself corrected-stage -- floor, or a coarser precise tile -- and current-
level tiles are shown PROGRESSIVELY, per tile, the moment each one lands
(still gated by `key_ok=_precise_key_current_for_level`, so a shown tile
can never be stale-method/stale-radius). This is a DELIBERATE trade made
after manual testing, not an oversight: newly-exposed regions may briefly
show the coarser floor beneath already-sharp neighboring tiles (a visible
sharpness boundary) in exchange for the viewport never flashing all at
once. Before the floor is ready, the old atomic behavior is unchanged
(anti-checkerboard against raw still holds), and COARSER-level precise
items are, as before, exempt from `covered` entirely and stay visible
underneath as a sharper-than-floor fallback while the current level fills
in -- they are the same (corrected) stage as the current-level tiles, so
there is no cross-stage seam, only a sharper/blurrier transition.

The raw layer holds a different, single-stage pixel pipeline than the
precise layer, so raw-next-to-precise is itself a seam. When no correction
method is selected the raw layer is simply always shown (there is nothing
else to show). When a method IS selected, the raw layer must never be the
thing the user sees mixed with corrected pixels during motion -- that was
the other bug: `_update_precise_visibility` used to hide only the ENTIRE
precise layer on incomplete coverage, which let the always-visible raw
layer show through and made the whole image flash brighter every time the
camera moved. The fix is a "corrected floor": `ExploreController`
maintains one extra always-covering item, `view.corrected_floor_item`
(z=`FLOOR_Z`, between the raw overview at z=0 and the raw tile pool at
`RAW_BASE_Z`) -- a whole-array correction of a coarse pyramid level
(`_pick_floor_level_and_stride`), computed off the GUI thread and requantized whenever
selection changes. Once that floor is ready for the current selection
context, it is shown and the ENTIRE raw layer (both current- and
coarser-level items) is forced invisible via `apply_visibility`, so the
screen shows only corrected-stage pixels: floor -> coarser corrected tiles
-> current-level corrected tiles, in increasing sharpness, and NEVER a
raw-stage pixel. The raw layer is the honest fallback only until the floor
is ready for the very first time after a selection change (better than a
black screen); the always-resident raw overview (z=0) is the ultimate
never-black-screen guarantee underneath everything, but once the floor
covers the world rect it is never actually visible.

The floor is an INTERACTIVE-quality DISPLAY PROXY ONLY -- it is never
claimed to match production numerics; it exists solely so the screen never
shows raw-stage pixels while in corrected mode. When no pyramid level is
both >= `FLOOR_MIN_MAX_DIM` on its long side and under the `FLOOR_MAX_PIXELS`
safety cap, `_pick_floor_level_and_stride` falls back to decimating the
coarsest big-enough level by an integer stride `k` -- via an area/box-mean
downsample (`_box_downsample`), not point-sampling, so a bright structure
that happens to land off the sample grid is never missed or over-weighted
-- so the correction kernel still runs on a bounded number of pixels; the
floor's
effective per-axis downsample becomes `(ds_y*k, ds_x*k)` and the
correction param is scaled by the same total factor, so the decimated
floor still lands exactly on the full world rect at the right physical
scale.

A stale coarser-level precise tile is exactly the same class of bug as a
stale raw tile: `TileItemPool.apply_visibility` accepts an optional
`key_ok(entry.key, entry.level)` predicate so the precise pool can ALSO
require a coarser entry's `CorrectionKey` to still match the current
selection context (recomputed at THAT entry's level, since
`effective_param` is level-dependent) before it is allowed to stay
visible -- an old-method/old-radius coarse tile is hidden immediately on
a selection change, never just faded back in as a stale fallback. The raw
pool needs no such predicate: `RawKey` carries no method/params, and
source/channel mismatches are already rejected at delivery time.

Only ONE corrected-floor computation ever runs at a time
(`_floor_job_running`). A selection change that arrives while a floor job
is in flight does not start a second one -- it bumps `_floor_gen` (so the
in-flight job's result is dropped as stale on arrival, by the same
generation/context guard as `_handle_precise_result`) and coalesces into a
single pending flag; when the stale result lands, the pending job (using
whatever selection is CURRENT at that point, i.e. always the latest) is
what actually starts. This guarantees the floor path never launches two
overlapping GPU/CPU-bound corrections.

## Camera contract: no debounce on the range handler itself

The ViewBox's native mouse pan/wheel interaction is completely unmodified
(pyqtgraph's default: wheel zooms about the mouse cursor). `sigRangeChanged`
runs a CHEAP handler on every single event: recompute the wanted tile set
and run the (cheap) item-pool prune check. Nothing here touches the
scheduler. Actual REQUEST ISSUING -- for BOTH the raw layer and the
interactive precise (corrected) layer -- is what gets debounced: a 30ms
single-shot "motion" timer (`_motion_timer`, `MOTION_MS`) coalesces a burst
of range-change events into one batch of requests, cancelling each layer's
previous now-stale generation token (`("raw", n)` / `("precise", n)`
respectively). This is what keeps a fast wheel-zoom or drag from flooding
the scheduler's ready-queue while never fighting the camera.

Earlier, interactive precise tiles were requested ONLY from a separate 80ms
`settle_ms` timer that `_on_range_changed` restarted on every single range
event -- so during a continuous drag the settle timer never fired, and no
corrected tile was computed until the user stopped moving entirely; a newly
exposed viewport edge showed only the coarse corrected floor for the whole
duration of the gesture.

Measured on the real slide (tonsil, channel index 1, tophat radius 25, a
20-tile viewport), time from drag-stop to full current-level corrected
coverage, with the number of corrected tiles computed DURING the drag and
the fraction of the final viewport already covered at the moment the drag
stopped:

    10-step drag: settle-gated 311ms (0 computed during, 8/20 covered)
                  this policy  222ms (3 computed during, 11/20 covered)
    40-step drag: settle-gated 561ms (0 computed during, 0/20 covered)
                  this policy  243ms (23 computed during, 7/20 covered)

The gain grows with drag length because the settle-gated policy computed
LITERALLY NOTHING while the camera moved, so a longer gesture just meant a
longer stall afterwards; this policy stays roughly flat.

One corrected tile costs ~5.8ms cold (3.4ms IO + 0.9ms GPU kernel) and
~1.1ms with its raw halo already cached, yet the end-to-end cost per tile
at drag-stop is ~24ms. The remainder is pipeline latency: a corrected
tile's halo is staged through the raw I/O pool before its kernel runs, so
the number of I/O workers, not the kernel, sets the pace.

CORRECTION, and do not quote the earlier claim: an earlier revision of
this docstring said raising `compute_workers` from 1 to 4 "changed the
measurement by ~1ms, so extra compute workers are not a lever". That was
measured with `io_workers=1`, where the single I/O worker starved the
compute workers, so it only proved that compute workers cannot help while
I/O is the bottleneck. Re-measured properly, on the fraction of the
viewport already sharp DURING a drag (see "Worker counts" below), both
knobs matter a great deal. So both layers now
issue from the SAME 30ms coalescing timer (`_issue_raw_requests`, which
also drives the precise layer's `_issue_settled_request`), and each issuing
pass requests only tiles that are actually MISSING -- for precise, a
visible tile whose pooled `CorrectionKey` does not match the live selection
context (`_key_matches_context`); for raw, a visible tile with no pool
entry at all. A tile that is already cached or already in flight needs no
special handling: the scheduler's cache check and single-flight dedup
(`TileScheduler._pending`) cover both, so requesting a tile redundantly is
harmless, just wasted call overhead.

`_settle_timer` / `settle_ms` still exist, but no longer gate any
interactive request issuing -- `_on_settle` is kept as an explicit,
documented hook for a FUTURE higher-quality / native (non-interactive)
refinement pass that has not been built yet. Do not route interactive
corrected-tile issuing back through the settle timer.

## Worker counts (`io_workers` / `compute_workers`)

These are the largest measured lever on perceived sharpness during motion,
and they are easy to get wrong, so the numbers are recorded here.

The metric is the fraction of the CURRENT viewport already covered by
current-level tiles, sampled at every step DURING a 25-step drag or a
12-step zoom -- i.e. "is the newly exposed edge already sharp as it comes
on screen". Drag-stop-to-full-coverage cannot show this. Real slide,
tonsil, channel index 1, tophat radius 25, 1400x1000 viewport:

    config          drag/tophat   zoom/tophat   drag/raw
    io=1  cw=1        52.4%         25.0%        67.5%
    io=4  cw=1        63.0%         60.9%          --
    io=4  cw=2        87.5%         53.1%        87.2%
    io=8  cw=4        89.8%         77.8%        86.8%

`TileScheduler`'s own default is already `io_workers=4`; it was the demo
and probe SCRIPTS that pinned `io_workers=1, compute_workers=1`, so every
manual test until now ran with one I/O thread. Raising both is what took
in-motion coverage from about half the viewport to about nine tenths.

Correctness of the parallel path was verified, not assumed: 24 corrected
level-0 tiles computed through the scheduler at `io=8 cw=4` are BYTE-
IDENTICAL to the same tiles at `io=1 cw=1`, with no errored results.

A symmetric halo prefetch (Odon's `prefetch_spec`/`prefetch_keys_for_level`
policy, ported faithfully including its load-gate tiers) was implemented
and MEASURED TO BE A REGRESSION at `io=1 cw=1`: drag/tophat 51.9% -> 39.7%,
drag/raw 70.1% -> 56.8%. Priority ordering only orders the QUEUE; it
cannot preempt work already started, and a prefetched corrected tile holds
the single compute worker while blocking on its own halo staging. A
raw-only variant was no better (drag/raw 60.2%). Prefetch was therefore
NOT merged. If it is revisited, it must be re-measured on top of the
raised worker counts, where there is genuine spare capacity.

## Generation namespaces

`view_generation` (raw layer) and `_settled_generation` (precise layer) are
independent counters. To guarantee they can never collide (a fast zoom
cancelling view-generation 5 must never accidentally cancel a live
precise-generation 5), every generation token handed to the scheduler is a
namespaced tuple: `("raw", n)` / `("precise", n)`. `TileScheduler` treats
generation tokens purely by hashable-equality, so this requires no
scheduler changes beyond the type hint/docstring already updated there.

The same collision exists BETWEEN controllers when several of them share
one scheduler, which is what the compare strip does: three views of one
slide, so three controllers reaching `("raw", 5)` and cancelling each
other. A controller given a `gen_ns` splices it in -- `("raw", ns, n)` --
through `_gen_token`, which is the single place any of these tuples is
built. Without one the tokens are exactly the two-element ones described
above, which is every other caller.

## GUI-side delivery guard

A scheduler callback may fire on a worker thread; it is marshalled to the
GUI thread via a Qt QUEUED connection. A queued signal can therefore be
sitting in the event queue at the moment its generation gets cancelled (the
cancellation itself runs on the GUI thread, synchronously, before the
queued slot executes). Every delivery slot re-checks, on the GUI thread,
at handling time: (a) the token still matches the CURRENT generation (not
merely "not yet marked stale" -- an exact-match check against the live
counter, which is strictly stronger and immune to the queued-signal race),
(b) the tile address is still in the CURRENT wanted set for its layer, and
(c) source/channel/level still match. Any failure drops the result and
bumps a counter; nothing is ever forced onto a stale layer.

## Per-level display gain for CORRECTED pixels (interactive display only)

Background correction is a high-pass operation, and a downsampled pyramid
level has already lost the high frequencies it acts on -- so the SAME
tissue, corrected at different pyramid levels with the level-scaled radius
(`effective_param`), comes out at systematically different brightness.
Measured on the real tonsil slide (channel index 1, tophat radius 25, a
4096x4096 level-0 tissue window): corrected mean drops from 3.69 (level 0,
effective radius 25) to 2.29 (level 1, radius 6) to 1.33 (level 2, radius
2) to 0.46 (level 3, radius 1); corrected p99.5 drops from 16 to 13 to 9 to
5 over the same levels. Every corrected image (tiles and the floor) is
quantized through one fixed display range derived from the RAW overview,
so the floor's level renders noticeably darker than level 0 -- a brightness
jump whenever the displayed level changes or the floor shows through. No
radius tuning fixes this: the signal genuinely is not present at coarse
levels.

`ExploreController._level_gain` is a per-pyramid-level multiplicative gain,
calibrated once per selection (`_calibrate_level_gains`, module-level
constants `GAIN_WINDOW_L0`/`GAIN_WINDOWS`/`GAIN_PERCENTILE`/`GAIN_CLAMP`)
and applied ONLY when quantizing CORRECTED pixels (`_quantize_corrected_
uint8`, used by the precise-tile and floor delivery paths) -- never to raw
pixels, which vary only ~1.2x across levels and carry no correction. The
table is installed only alongside a successful, context-matching corrected-
floor result (`_handle_floor_result`); `_display_gain_for_level` returns
1.0 for every level whenever the live selection no longer matches the
context the table was calibrated for, so a stale or absent table never
silently scales pixels.

Read the following plainly, and do not extend these claims:

- This is an INTERACTIVE DISPLAY gain only. It never touches computed,
  cached, or saved pixel values -- the preview's brightness therefore does
  NOT match production output.
- It aligns HIGHLIGHTS (a p99.5 ratio between level 0 and level L), not the
  whole distribution. Coarse levels stay darker in the midtones because the
  signal is genuinely absent there -- measured: level 2's corrected p50 is
  0 where level 0's is 3.
- Expected effect: the ~2.8x mean mismatch between the floor level and
  level 0 drops to roughly 1.2-1.5x. It is NOT eliminated.
- The calibrated gain varies by about 25% depending on which tissue window
  is sampled; the median over `GAIN_WINDOWS` (3) windows is a variance
  reduction, not a guarantee.

Calibration runs on the SAME worker thread as the existing corrected-floor
job (`_start_floor_job`'s `work()` closure) -- there is no second thread or
second single-flight mechanism; the floor's generation/context guard
(`_floor_gen` / `_floor_job_running` / `_floor_pending`) covers calibration
too. A calibration failure is caught, leaves the gain table empty (all
1.0), increments `stats["gain_calibration_failed"]`, and never costs the
floor itself -- a successful floor is installed regardless of whether
calibration succeeded.

## Intermediate corrected fallback

Measured during a level-0 tophat drag, on-screen composition was
current-level 91.2%, coarser-level 0.0%, floor 8.8% (fallback p95 20.0%);
raw mode's equivalent was current 88.6%, coarser 0.0%, floor 11.4%
(fallback p95 20.0%). The fallback AREA is the same in both modes, so the
difference is fallback QUALITY: with no intermediate level pooled, an
uncovered corrected tile drops straight from level 0 to the level-2 floor
-- 16x blur, and a 1.35x-1.72x brightness mismatch even after the per-level
display gain. Raw mode's fallback (the raw overview) is the same 16x blur
but only ~1.24x off, and corrected images are dark and sparse, so a
brighter blurry patch on a dark field is far more visible than the
equivalent raw mismatch.

A level-1 fallback is measurably closer on both axes: 4x blur instead of
16x, and after its own display gain the mismatch against level 0 is
1.14x-1.21x in the mean and 1.03x-1.11x at p90 (versus level 2's
1.35x-1.45x and 1.19x-1.26x). Covering a 20-tile level-0 viewport takes
only about 5-9 tiles at level 1.

`ExploreController.intermediate_corrected_fallback` (default True,
settable via the constructor for A/B testing, mirrored by
`scripts/explore_demo.py --intermediate-fallback` / `--no-intermediate-
fallback`) requests, on every motion-timer tick, corrected tiles at
`self.level + 1` covering the same viewport IN ADDITION to the current
level's tiles -- letting them be drawn as the coarser fallback the
existing visibility policy (`TileItemPool.apply_visibility`) already
supports. There is no two-level ladder: when `self.level + 1 >=
provider.num_levels` there is no fallback level and this is a no-op. Only
meaningful when `_wants_precise()` -- raw mode already keeps coarser raw
tiles.

`_issue_settled_request` issues, in order: (1) the intermediate fallback
batch at `level + 1`, priorities starting at 0, then (2) the current
level's precise batch, priorities starting at `PRECISE_CURRENT_BASE_
PRIORITY = 100`. The fallback batch is only 5-9 tiles, so putting it first
costs the current level almost nothing, and it buys a complete, visually
consistent underlay in roughly 15ms at 4 compute workers instead of
letting 20 current-level tiles uncover the floor one at a time. No
dedicated compute slot is reserved for the fallback batch: it does not
need one, since it is issued first at strictly better (lower-numbered)
priority and is only a handful of tiles, so the scheduler's min-heap
cannot starve it behind the much larger current-level batch.

Both batches keep the existing "missing tiles only" filter, each against
its OWN level: the fallback level uses `_precise_key_current_for_level`
(which recomputes `effective_param` for that level); the current level
keeps `_key_matches_context` as before. `_make_correction_key(tx, ty,
level=...)` takes an explicit level (defaulting to `self.level` so
existing call sites are unchanged) and derives `effective_param` from THAT
level's downsample -- the fallback level's tiles carry the same source
identity, channel, method, algorithm version and quality as the current
level's; only the level and the level-scaled effective params differ.
Both batches share the existing `("precise", n)` generation and its
cancel/bump discipline; there is no new namespace.

On delivery, `_handle_precise_result` accepts a tile at `self.level + 1`
(in addition to `self.level`, its previous only acceptance) when
`intermediate_corrected_fallback` is enabled, subject to ALL of: the
generation still matches the live `_settled_generation` exactly; the key
is current FOR ITS OWN LEVEL via `_precise_key_current_for_level(key,
tile.level)` (not `_key_matches_context`, which is bound to the current
level); and the tile is a member of `self._fallback_visible_tiles` (the
fallback-level tile set computed the same way the issuing path computed
it, at issue time, and kept on the controller for exactly this membership
test) with `tile.level == self._fallback_level == self.level + 1`. An
accepted fallback tile is quantized with `_quantize_corrected_uint8(arr,
tile.level)` -- its OWN level's display gain -- placed at its own level's
`world_rect`, and pooled at its own level, counted in
`stats["mid_tiles_blitted"]` (fallback requests issued are counted in
`stats["mid_requests_issued"]`). Anything rejected still lands in the
scheduler's cache (automatic) but is never blitted.

`selection_key_context()`, `_coverage_complete()`, `_precise_visible` /
`view.precise_visible` and the provisional badge stay defined against the
CURRENT level only -- a fallback tile never counts toward "the viewport is
covered". The active-draw-set rule is likewise unchanged: a fallback tile
is coarser than the current level, so it can never draw above a
current-level item (module docstring "Level switching without clearing";
`TileItemPool`'s z-order guarantees this, unchanged here). The corrected
floor, the raw layer suppression rule, and the gain machinery are
untouched.

One welcome consequence: after a zoom OUT, the fallback tiles computed for
`level + 1` become the new current level's tiles and are already valid,
since `_precise_key_current_for_level` validates per level -- no extra
work is required to make a zoom-out land on already-sharp tiles.

## No synthesized coarse fallback (removed)

A coarse tile was, for a while, SYNTHESIZED on the GUI thread by
box-downsampling the already-pooled corrected tiles of the next finer
level, instead of asking the scheduler to compute it. That is gone. The
reasoning it rested on, and why it was wrong, is worth keeping, because
the temptation to reintroduce it is real.

Top-hat is a non-linear morphological operation, so downsampling and
correcting do not commute:

    A   = tophat computed AT level 1
    REF = tophat computed at level 0, then box-downsampled to level-1 scale

Measured on the real slide (channel index 1, radius 25, 2048-px level-0
windows, three windows per group, both put through the viewer's own
per-level display gain):

    tissue interior: mean brightness gap 18.4%, per-pixel |A-REF| 19.5%, p95 38.8%
    tissue edge:     mean brightness gap 26.4%, per-pixel |A-REF| 27.1%, p95 49.9%

The synthesis argued from that gap in the WRONG direction: since REF is by
construction what the finer tiles already on screen show, a tile built as
REF matches THOSE neighbours. True -- but only while every neighbour is
also REF. The moment the tile beside it is a real, computed level-1 tile
(A), the same 18-27% gap reappears as a hard seam along the tile boundary.
On a zoom-out that is exactly the mix that occurs: the middle of the
viewport is where the finer tiles were, so it synthesizes, while the
surround has no finer source and is computed -- a differently-bright
square in the centre of the screen, which is the artifact the user
reported.

Worse, it was PERMANENT. A synthesized tile was pooled at the target level
under `_make_correction_key(level=...)`, a key indistinguishable from a
computed tile's, so `_issue_settled_request`'s `is_missing` predicate
(and `_coverage_complete`) counted it as present and the real tile was
never requested at all. The square did not resolve on its own; only a
selection change or a prune could clear it.

Two directions of reuse are conceivable between levels, and only ONE
existed here:

- COARSE FROM FINE (downsample), the removed one. Both its call sites --
  `_issue_settled_request`'s intermediate-fallback batch and the zoom-out
  branch of `_on_range_changed` -- did this, and both are deleted.
- FINE FROM COARSE (upsample) as a placeholder while the finer tile
  computes. This viewer has never done it as a synthesis step, and does
  not need to: "Level switching without clearing" keeps the coarser
  level's own items pooled and visible UNDER the incoming finer ones, so
  a zoom-in already shows the coarser tile, magnified and blurred, until
  the finer one lands. That mechanism is untouched. It has no seam
  problem precisely because the whole visible area is served by one
  coherent coarser level, not a mixture.

So on zoom-out the placeholder is now whatever the existing chain
provides next -- an already-computed coarser tile still pooled from
before, the intermediate corrected fallback at `level + 1`, the corrected
floor, the overview -- and the target level's corrected tile appears only
once it has actually been computed.

## Not painting what nothing can see

`QGraphicsScene` culls by exposed rect but does NOT do occlusion culling:
an item that is entirely behind an opaque item in front of it is still
painted, in full, every frame. This scene is built out of exactly that
shape -- a pinned overview at z=0, a corrected floor above it, coarser
pooled tiles above that, current-level tiles on top -- so the cost is paid
on every frame of every gesture, for pixels no one can see.

Measured on the real slide (TOX, 1400x1000 viewport, io=4/cw=2, a 60-step
2s scripted pan, instrumenting `pg.ImageItem.paint` per item and
`GraphicsView.paintEvent`), BEFORE:

    raw mode      92 paints, 1878 ms total, 20.4 ms/paint
      overview      92 paints   256.6 ms   (13.7% of paint time)
      raw level 1  293 paints   463.2 ms   (24.7%)
      raw level 0  984 paints  1075.9 ms
    tophat       101 paints, 1773 ms total, 17.6 ms/paint
      overview     101 paints   281.6 ms   (15.9%)
      floor        101 paints   301.5 ms   (17.0%)
      precise L1   346 paints   373.2 ms   (21.0%)
      precise L0  1118 paints   702.9 ms

The overview was painted on EVERY frame of a corrected-mode pan even
though the docstring already says it "is never actually visible" once the
floor covers the world rect, and the level+1 tiles were painted on every
frame of a fully covered viewport even though a coarser tile exists only
to stand in for a MISSING current-level one.

So `_update_layer_visibility` now also decides what is OCCLUDED, from one
predicate: `_level_covers_view(pool)` -- does that pool hold an item at the
CURRENT level for every tile of the current wanted set? It is a pool
membership test rather than a geometric one because the wanted set IS the
tiling of the viewport at this level, and an item exists only once its
pixels have landed. Given it:

- coarser pooled items are hidden while the current level covers (both
  pools);
- the corrected floor item is hidden while the current precise level
  covers (`floor_ok` still means READY and every other rule still reads
  it -- only the item's paint is skipped);
- the pinned overview is hidden when something both visible and known to
  cover completely is in front of it: the corrected floor, a covering
  visible raw level, or a covering visible precise level.

There is no window where this can show a hole. Coverage is recomputed in
`_on_range_changed`, which runs on every single range event BEFORE Qt
paints, so the frame in which a camera move exposes an uncovered tile is
also the frame in which the underlay, the floor and the overview come back.

AFTER, same measurement:

    raw mode     111 paints, 1547 ms total, 13.9 ms/paint  (-32% per paint)
      overview      18 paints    51.7 ms   (-80%)
      raw level 1   52 paints    94.0 ms   (-80%)
    tophat       123 paints, 1444 ms total, 11.7 ms/paint  (-33% per paint)
      overview       0 paints     0.0 ms
      precise L1   182 paints   195.9 ms   (-47%)

More paint EVENTS happen afterwards (92 -> 111, 101 -> 123) precisely
because each is cheaper, so the event loop gets around to more of them in
the same two seconds; total GUI-thread paint time still falls (1878 ->
1547 ms, 1773 -> 1444 ms).

Two things the plan for this work expected to find, and what measurement
actually said about them:

- "Batch tile arrivals within one event-loop turn into one `update()`."
  ALREADY TRUE, and not by this module's doing: Qt coalesces
  `QGraphicsItem.update()` into one repaint per event-loop pass. Measured
  with the fake scheduler: 52 tile results delivered before a single drain
  produce exactly ONE paintEvent; the same 19 results delivered with an
  event-loop turn between each produce 10. There is nothing to batch here
  that Qt is not batching already.
- "Skip no-op level/LUT sets." Real, and fixed (`_set_levels_if_changed`,
  `_set_lut_if_changed`, and the same test inside `TileItemPool.
  set_levels_for_level` / `set_lookup_table`) -- `pg.ImageItem.setLevels`
  and `setLookupTable` unconditionally set `_renderRequired` and call
  `update()`, so re-applying identical numbers re-quantises every pooled
  tile and repaints the scene; measured, `set_display_mapping` to the
  values it already had costs a full extra paint. But it is NOT on the
  motion path: across a 2s pan only 5 of 1383 item paints were
  re-renders. Do not expect this half to show up in a pan or zoom
  measurement; it pays on channel switches, overview installs and hosts
  that re-push an unchanged mapping.

## Raw level+1 underlay

The raw layer used to ask for exactly ONE level: `self.level`. That is the
level the user wants, but it is also the most expensive one to fill, and
until it lands there is nothing under it except the pinned overview -- so a
fast zoom-out or a long pan showed a hard step from a 16x-blurred overview
straight to full detail, with a hole in between whenever the target level
could not keep up. Measured on the real slide (TOX, no correction method,
60-step scripted zoom-out): 5 of 60 frames had ZERO coverage by any pooled
tile (only the overview on screen), mean coverage 66.4%; at the slower
2-second pace it was still 2 frames at zero and 93.9% mean.

So every motion tick now issues, FIRST, the RAW pyramid at `self.level + 1`
covering the same viewport (`_issue_raw_underlay`, priorities from
`RAW_UNDERLAY_BASE_PRIORITY = 0`), and the current level's raw batch is
re-based to `RAW_CURRENT_BASE_PRIORITY = 200` behind it. One coarser level
is a QUARTER of the tiles and each one is a plain pyramid read with no
correction kernel behind it, so the underlay completes in roughly one round
of raw I/O; the current level then refines it tile by tile. Both bases stay
below `OVERLAY_RAW_BASE_PRIORITY` (500) and `RAW_PREFETCH_RING_BASE_
PRIORITY` (700) for any realistic viewport, so the existing priority tiers
are untouched.

Nothing else had to change to KEEP the underlay on screen: "Level switching
without clearing" already keeps a coarser pooled item visible under the
current level (`apply_visibility(coarser_visible=...)`), and `TileItemPool.
prune` already spares anything intersecting the viewport plus
`PRUNE_MARGIN_TILES`. `_on_range_changed` adds the live underlay set to the
pool's `keep` set as an explicit statement of that intent; because the set
is recomputed from the LIVE viewport on every range event, an underlay tile
that leaves the view stops being kept and prunes on the existing margin
like any other item. A level switch therefore never drops it.

It is SKIPPED when the raw layer cannot reach the screen at all -- i.e. a
correction method is selected and its corrected floor is ready, at which
point `_update_layer_visibility` forces the entire raw layer invisible so
no raw-stage pixel can sit beside corrected ones ("corrected floor"). That
condition is `_raw_layer_visible()`, the single definition both the
issuing path and the visibility policy read. Issuing there would be pure
waste, and not even useful cache warming: a corrected tile stages its halo
from its OWN level's raw, never from level+1. The corrected mode's
equivalent of this feature is the intermediate corrected fallback at
`level + 1`, which already exists (below).

Delivery is guarded the same way the corrected fallback's is:
`_handle_raw_result` accepts `tile.level == self.level` (tested against
`_visible_tiles`) or `tile.level == self._raw_underlay_level ==
self.level + 1` (tested against `_raw_underlay_tiles`, the set recorded
when the batch was issued). The two sets are in DIFFERENT levels' tile
coordinates, so each address is only ever tested against its own -- testing
an underlay tile against `_visible_tiles` would either reject all of them
or accept one whose `(tx, ty)` merely collided with a current-level
address. `stats["raw_tiles_blitted"]` keeps its old meaning (current-level
raw on screen); underlay tiles are counted in `raw_underlay_issued` /
`raw_underlay_blitted`.

## Directional prefetch (pan only)

The intermediate corrected fallback (above) removed the harsh level-2
floor from view during a drag, but manual testing found a residual: during
a drag the user still sees level-1 fallback tiles being replaced by level-0
tiles as the camera catches up -- measured, coarser (level-1) fallback
occupies ~14.6% of the screen on average during a 25-step drag. The goal
of this feature is to have level-0 corrected tiles ready BEFORE a pan
brings them on screen, rather than only after they enter the wanted set.

This is PAN-ONLY, gated by `not self._viewport_zooming` (an extension of
the existing `_viewport_shrinking` bookkeeping in `_on_range_changed`: the
viewport's world area changed by more than 0.5% in either direction since
the previous range event). A zoom-in exposes no new level-0 world area
along a predictable line the way a pan does -- there is no direction to
prefetch toward -- and the intermediate fallback batch already handles
zoom's coarser-underlay problem. It is also skipped outright when no
correction method is selected (raw mode already keeps coarser raw tiles
visible; this is not the complaint it addresses).

Direction is estimated from the viewport centre in level-0 world
coordinates, tracked every `_on_range_changed` call. Each motion-timer tick
computes the displacement since the previous tick and smooths it with an
exponential moving average (`DIRECTIONAL_PREFETCH_EMA`); the direction is
only considered valid once the smoothed displacement exceeds
`DIRECTIONAL_PREFETCH_MIN_TILES` current-level tiles. Below that threshold
nothing is issued at all -- deliberately NOT a fallback to a symmetric
ring; see below for why a ring-shaped prefetch is exactly the design that
was already tried and rejected.

The candidate corridor is the current viewport's tile-space rect at
`self.level`, translated forward along the smoothed direction by
`DIRECTIONAL_PREFETCH_CORRIDOR` viewports, unioned with the original rect
and covered by tiles; already-visible tiles and tiles already covered under
the live selection (`_key_matches_context` against `_precise_pool`, the
same predicate the visible path uses) are subtracted, the remainder is
sorted by distance from the leading edge of the viewport along the
direction of travel, and truncated to `DIRECTIONAL_PREFETCH_BUDGET`
candidates.

THE PART THAT MATTERS MOST: a symmetric current-level halo prefetch was
already implemented once, faithfully porting Odon's `prefetch_spec`
policy including its load-gate tiers, and it was MEASURED TO BE A
REGRESSION (module docstring "Worker counts"): drag/tophat coverage
dropped from 51.9% to 39.7%. The reason is structural, not a tuning
mistake: request PRIORITY only orders the scheduler's ready-QUEUE -- it
cannot preempt work that has already STARTED, and a started corrected-tile
job holds a compute worker while it blocks in
`TileScheduler._stage_raw_for` waiting on raw I/O. With as few as one
compute worker, that single stalled prefetch job starved every visible
tile behind it in the queue, priority notwithstanding.

So this feature is bounded by an IN-FLIGHT CAP
(`DIRECTIONAL_PREFETCH_INFLIGHT`, default 1), not by priority alone.
Priority (`DIRECTIONAL_PREFETCH_BASE_PRIORITY`, above every other request
class issued in the same tick) keeps prefetch requests out of the way in
the queue; the cap is what actually keeps prefetch from ever occupying
more than one compute worker at any instant, no matter how fast the camera
moves or how many candidates are queued. Requests are issued one at a
time: each carries a dedicated callback that discards its pixels (this
path is CACHE-ONLY -- a directional-prefetch result is NEVER blitted or
pooled) and, on the GUI thread, issues the next candidate from the list if
its generation is still current. This is deliberate back-pressure, not an
oversight: the queue can never grow faster than the compute path drains
it, unlike the rejected halo design where the whole prefetch batch was
enqueued at once.

Its own generation namespace, `("dirprefetch", n)`, is bumped and
cancelled (dropping the pending candidate list) whenever the smoothed
direction's angle turns by more than 90 degrees, the direction becomes
invalid, the selection changes, or the display level changes -- but work
already dispatched to the scheduler under the OLD generation is left to
run to completion: `TileScheduler._run_compute` writes every completed
corrected tile to `corrected_cache` regardless of whether its waiters are
stale, so a reversed drag re-uses whatever the abandoned prefetch already
computed instead of wasting it.

`ExploreController.directional_prefetch` (default True, settable via the
constructor, mirrored by `scripts/explore_demo.py --directional-prefetch /
--no-directional-prefetch`) is the A/B switch. Stats: `dir_prefetch_issued`,
`dir_prefetch_completed`, `dir_prefetch_cancelled`,
`dir_prefetch_direction_changes`.
"""

import collections
import dataclasses
import functools
import logging
import threading
import time
import weakref
from dataclasses import dataclass, field
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Optional, Tuple

import numpy as np
import pyqtgraph as pg
from ..qt import QtCore, QtGui, QtWidgets
from ..qt.QtCore import QRectF

# Called through the module, never bound at import time, so a test can
# patch a rule and watch the controller's output follow -- the same
# discipline `multichannel_prefetch` uses for `prefetch_policy`.
from . import request_planning as planning
from . import coverage_probe
from ..utils import perf_trace
from ..core.display_mapping import build_display_lut, seed_display_range
from .tile_types import (
    CorrectionKey,
    QualityLevel,
    RawKey,
    TileAddress,
    TileGridSpec,
    TileRequest,
    effective_param,
    tiles_covering,
)
from ..core.bg_correction import BG_CORRECTION_ALGO_VERSION
from ..core import saved_correction
from . import correction_plan


# Where this module says something went wrong that it then carried on from.
# Used by `SharedOverviewStore._deliver`, whose whole job is to keep going
# past a broken waiter -- carrying on silently would be indistinguishable
# from a read that never landed.
_log = logging.getLogger(__name__)


# Sentinel distinguishing "argument not passed" from "argument passed as
# None" for ExploreController.set_selection (an explicit method=None must
# still take effect -- it means "no precise layer").
_UNSET = object()

# Z-order bases: overview (single item) sits at 0; every pooled raw item
# gets `RAW_BASE_Z + (num_levels - level)`, every pooled precise item gets
# `PRECISE_BASE_Z + (num_levels - level)` -- so within a layer a finer
# level always draws above a coarser one, and the precise layer as a whole
# always draws above the raw layer.
RAW_BASE_Z = 100
PRECISE_BASE_Z = 200

# Corrected-floor item z: between the pinned raw overview (0) and the raw
# tile pool (RAW_BASE_Z) -- it must draw above the overview (it is the
# thing that replaces the overview as the never-black-screen fallback in
# corrected mode) but always below any raw tile, in case the raw layer
# is ever forced visible as the honest fallback (module docstring).
FLOOR_Z = 50

# Default per-layer pooled-item budget (design doc: "e.g. 400 per layer").
DEFAULT_ITEM_BUDGET = 400

# Prune-eligibility viewport margin, in TILE units (matches the canvas-era
# cover margin) -- an item within this many tiles of the current viewport,
# even off-level, is kept a little longer to absorb small pans.
PRUNE_MARGIN_TILES = 1

# Corrected-floor level selection (module docstring "corrected floor"):
# among pyramid levels, pick the COARSEST one whose max(h, w) still meets
# FLOOR_MIN_MAX_DIM and whose pixel count stays under the safety cap. If no
# level satisfies both, the coarsest level meeting FLOOR_MIN_MAX_DIM alone
# is decimated by an integer stride to bring it under the cap (see
# `_pick_floor_level_and_stride`).
FLOOR_MIN_MAX_DIM = 1024
FLOOR_MAX_PIXELS = 4_000_000


@dataclasses.dataclass(frozen=True)
class _FloorRequest:
    """One floor computation's whole input, frozen.

    The job used to read the LIVE selection off the controller as it built
    its worker closure, which is exactly why it could only ever compute the
    floor that was already on screen. Freezing the input is what lets the
    same single-job machinery also prepare the OTHER method's floor in the
    background -- same code, same gains, same key -- with `foreground`
    saying which of the two it is.

    `foreground=False` means: put the result in the cache under `ctx` and
    do NOTHING else. No ImageItem, no `_floor_ctx`, no `_floor_ready`, no
    gain table, no `floor_ready_changed`.
    """

    generation: int
    channel: str
    method: object
    base_params: tuple
    floor_level: int
    stride: int
    ctx: tuple
    foreground: bool

# Per-level display-gain calibration (module docstring "Per-level display
# gain for CORRECTED pixels"): 3 tissue-dense, non-overlapping level-0
# windows, GAIN_WINDOW_L0 pixels square, calibrated against the p99.5
# highlight percentile, gain clamped to GAIN_CLAMP.
GAIN_WINDOW_L0 = 2048
GAIN_WINDOWS = 3
GAIN_PERCENTILE = 99.5
GAIN_CLAMP = (1.0, 8.0)

# Intermediate corrected fallback (module docstring): priority floor for the
# CURRENT level's precise batch, so the fallback batch at `level + 1`
# (priorities starting at 0) always sorts ahead of it in the scheduler's
# min-heap without needing a reserved worker slot.
PRECISE_CURRENT_BASE_PRIORITY = 100

# Look-ahead ring, in FALLBACK-LEVEL tiles, around the viewport at the
# intermediate fallback level (module docstring "Intermediate corrected
# fallback"). One tile is enough because a fallback-level tile already
# covers several times the world area of a current-level tile.
FALLBACK_HALO_TILES = 1

# Priority base for the SPECULATIVE part of the fallback batch (the
# look-ahead ring). Strictly above PRECISE_CURRENT_BASE_PRIORITY, so the
# ring can never delay a tile the user is looking at right now.
FALLBACK_RING_BASE_PRIORITY = 1000

# Directional prefetch (module docstring "Directional prefetch (pan
# only)"): candidate tiles per direction, tunable.
DIRECTIONAL_PREFETCH_BUDGET = 48
# At most this many directional-prefetch requests in flight at any instant
# -- the mechanism that actually bounds compute-worker occupancy (priority
# alone cannot preempt started work; see module docstring).
DIRECTIONAL_PREFETCH_INFLIGHT = 4
# Movement threshold, in CURRENT-LEVEL tiles, below which the smoothed
# direction is considered invalid and nothing is issued.
DIRECTIONAL_PREFETCH_MIN_TILES = 0.15
# Exponential-moving-average smoothing factor for the per-tick displacement.
DIRECTIONAL_PREFETCH_EMA = 0.5
# Priority base for directional-prefetch requests -- strictly above every
# other request class issued in the same tick (raw, intermediate-fallback
# urgent/ring, current-level precise).
DIRECTIONAL_PREFETCH_BASE_PRIORITY = 2000
# How far ahead the candidate corridor is swept, in VIEWPORTS, along the
# smoothed direction of travel.
DIRECTIONAL_PREFETCH_CORRIDOR = 1.0


def _pick_calibration_windows(overview_arr: np.ndarray, ds_y: float, ds_x: float,
                               window_l0: int = GAIN_WINDOW_L0,
                               n_windows: int = GAIN_WINDOWS):
    """Pick up to `n_windows` tissue-dense, NON-OVERLAPPING `window_l0`
    (level-0 pixels) square windows using block means over the already-
    resident `overview_arr`. Blocks are laid out on a simple non-
    overlapping grid at the window size expressed in overview-level pixels
    (`window_l0 / ds_*`), scored by mean, and the highest-scoring blocks are
    returned as level-0 top-left corners `(y0, x0)`. Falls back to one
    window, centred and clamped to the image, when the window does not fit
    the overview at all (a tiny image) or the overview array is empty."""
    if overview_arr is None or overview_arr.size == 0:
        return []
    h, w = overview_arr.shape
    win_h = max(1, min(h, int(round(window_l0 / ds_y))))
    win_w = max(1, min(w, int(round(window_l0 / ds_x))))
    n_by = h // win_h
    n_bx = w // win_w

    if n_by < 1 or n_bx < 1:
        y0 = max(0, (h - win_h) // 2)
        x0 = max(0, (w - win_w) // 2)
        return [(int(round(y0 * ds_y)), int(round(x0 * ds_x)))]

    scores = []
    for by in range(n_by):
        for bx in range(n_bx):
            y0, x0 = by * win_h, bx * win_w
            block = overview_arr[y0:y0 + win_h, x0:x0 + win_w]
            scores.append((float(block.mean()), by, bx))
    scores.sort(key=lambda t: t[0], reverse=True)

    windows_l0 = []
    for _score, by, bx in scores[:n_windows]:
        y0_l0 = int(round(by * win_h * ds_y))
        x0_l0 = int(round(bx * win_w * ds_x))
        windows_l0.append((y0_l0, x0_l0))
    return windows_l0


def _box_downsample(arr: np.ndarray, k: int) -> np.ndarray:
    """Area/box-mean downsample by integer stride `k` on both axes: crop to
    a `(h // k * k, w // k * k)` multiple, reshape to `(h//k, k, w//k, k)`,
    and mean over the two `k`-sized axes -- unlike point-sampling
    (`arr[::k, ::k]`), this cannot miss or over-weight a bright structure
    that happens to land off the sample grid. `k == 1` returns `arr`
    unchanged (no-op). Always returns a C-contiguous float32 array.

    NOTE for the real tonsil pyramid this path is INACTIVE: the floor
    level there is 1963x1800 = 3.53 MP, under `FLOOR_MAX_PIXELS`
    (4,000,000), so `_pick_floor_level_and_stride` picks `k == 1` and this
    function is a no-op. This change is robustness for OTHER pyramid
    layouts (where no level is small enough to skip decimation), not a fix
    for any currently-observed artifact on the tonsil data."""
    if k <= 1:
        return np.ascontiguousarray(arr, dtype=np.float32)
    arr = arr.astype(np.float32, copy=False)
    h, w = arr.shape
    h_crop, w_crop = (h // k) * k, (w // k) * k
    cropped = arr[:h_crop, :w_crop]
    reshaped = cropped.reshape(h_crop // k, k, w_crop // k, k)
    return np.ascontiguousarray(reshaped.mean(axis=(1, 3), dtype=np.float32))


# Overview-record cache budget. A record on the real 57-channel slide is
# 1980x1680 float32 = 13.3 MB, so all 57 would be ~758 MB; 256 MB holds
# about 19 of them -- the current channel plus a +-2 HOT neighbourhood with
# room to spare. Budgeted in BYTES rather than a record count on purpose: a
# very large WSI with few pyramid levels can have an overview level far
# bigger than 13.3 MB, and a fixed count would silently blow the memory
# budget there. At least one record is always kept, whatever its size.
from ..core import resource_tiers as _tiers
OVERVIEW_CACHE_BYTES = _tiers.VIEWER_OVERVIEW_CACHE_BYTES  # (block A8 / A5: one place)


def _luts_equal(a, b) -> bool:
    """Whether two colour tables are the same BY VALUE (either may be
    None). Used to skip no-op `setLookupTable` calls, which would otherwise
    re-render and repaint every pooled item."""
    if a is None or b is None:
        return a is None and b is None
    if a is b:
        return True
    a = np.asarray(a)
    b = np.asarray(b)
    return a.shape == b.shape and bool(np.array_equal(a, b))


def _set_levels_if_changed(item, levels) -> None:
    """`ImageItem.setLevels` unconditionally re-renders and repaints; skip
    it when the numbers are already what the item has."""
    cur = item.levels
    if cur is not None and len(cur) == 2 \
            and float(cur[0]) == float(levels[0]) \
            and float(cur[1]) == float(levels[1]):
        return
    item.setLevels(levels)


def _set_lut_if_changed(item, lut) -> None:
    """The `setLookupTable` counterpart of `_set_levels_if_changed`."""
    if _luts_equal(item.lut, lut):
        return
    item.setLookupTable(lut)


@dataclass(frozen=True)
class OverviewRecord:
    """One channel's overview level, with the display range derived FROM it.

    Identity is `(source, channel, level)`. The display range travels with
    the pixels deliberately: `display_lo`/`display_hi` come from this
    array's own percentile, so installing a record means installing a
    matched (pixels, range) pair. Installing pixels and keeping a previous
    channel's range would misrepresent brightness just as surely as showing
    the wrong pixels.

    Why it exists: a channel switch has to know this channel's display range
    before it can show anything, and reading the level costs p50 132.7 ms /
    p95 292.9 ms on the real 57-channel slide -- a visible GUI stall. Having
    corrected tiles cached does NOT avoid it, so "a neighbour channel is
    ready" is only true if its overview record is ready too.
    """

    source: object
    channel: str
    level: int
    arr: object
    display_lo: float
    display_hi: float
    shape: Tuple[int, int]


class SharedOverviewStore(QtCore.QObject):
    """The overview cache, the in-flight claim set, the single reader
    thread AND the completion notification, factored out so SEVERAL
    controllers over one slide can hold them in common.

    A controller that is given one reads the whole-slide overview only if
    nobody has read it yet: `load_overview` consults the same
    `(source, channel, level)` cache all of them write into, so the compare
    strip's three views cost ONE disk read (p95 ~293 ms) and two memcpys
    rather than three reads on three threads. `inflight` is shared for the
    same reason -- a rapid channel switch across three controllers must
    start one background read between them, not three.

    THE NOTIFICATION IS THE STORE'S, and that is the correction this class
    exists in its current form for. The read used to be submitted by
    whichever controller got there first, and its result came back on THAT
    controller's own Qt signal. The other two saw the key already in
    `inflight`, did not submit, and were never told when the record
    landed -- so in compare mode every channel switch left the TopHat and
    cuCIM panels cleared, blocked on an overview they were waiting for and
    nobody would ever hand them. Measured on the real 29-channel slide:
    twenty consecutive switches, twenty times `panels_ready=[True, False,
    False]`. One read, and everyone still waiting on that key is woken
    from it: `request` registers a waiter, `_deliver` wakes the whole list
    on the GUI thread.

    LATEST-WINS is the second property. A waiter registers its interest as
    LIVE (this is the channel I am showing) or as background (a prefetch
    warming a neighbour). A controller has at most one live interest, so
    moving to another channel drops the previous one, and a read that no
    waiter is left interested in is DROPPED BEFORE IT STARTS rather than
    run and thrown away. Click twenty markers quickly and the reader
    thread does the work for the ones still wanted, not for all twenty in
    order. A background interest is never dropped: a prefetch asks for a
    channel precisely because nobody is looking at it.

    A controller constructed without one gets a private store that it also
    OWNS: it shuts the pool down in `teardown`. A shared store is owned by
    whoever built it (`ExploreStack`/the strip), and the controllers using
    it leave the pool alone.
    """

    # Worker thread -> GUI thread. On the STORE, so a controller being torn
    # down cannot take the delivery for the other waiters down with it.
    _delivered = QtCore.Signal(object)

    def __init__(self, max_workers: int = 1):
        super().__init__()
        # (source, channel, level) -> OverviewRecord, trimmed to
        # OVERVIEW_CACHE_BYTES on every put.
        self.cache = OrderedDict()
        # (source, channel, level) currently claimed for reading.
        self.inflight = set()
        self.pool = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="explore-overview")
        # Guards `inflight`, `_waiters` and `_live`. Taken on the GUI
        # thread (register, deliver, forget) and on the reader thread (the
        # "is this still wanted" check), which is the whole reason it
        # exists: without it a waiter registering at the instant the reader
        # decided nobody wanted the key would be lost.
        self._lock = threading.RLock()
        # key -> [waiter, ...], in registration order.
        self._waiters = {}
        # waiter -> the ONE key it is live-interested in.
        self._live = {}
        self._closed = False
        self._delivered.connect(self._deliver, QtCore.Qt.QueuedConnection)

    # ── the cache ────────────────────────────────────────────────────────

    def get(self, key):
        rec = self.cache.get(key)
        if rec is not None:
            self.cache.move_to_end(key)
        return rec

    def put(self, rec: OverviewRecord):
        """Cache `rec`, then evict oldest-first until inside the byte
        budget -- but never drop the last record: a single oversized
        overview must still be usable."""
        key = (rec.source, rec.channel, rec.level)
        self.cache[key] = rec
        self.cache.move_to_end(key)
        total = sum(int(getattr(r.arr, "nbytes", 0))
                    for r in self.cache.values())
        while total > OVERVIEW_CACHE_BYTES and len(self.cache) > 1:
            _k, dropped = self.cache.popitem(last=False)
            total -= int(getattr(dropped.arr, "nbytes", 0))

    # ── the single-flight read ───────────────────────────────────────────

    def request(self, key, reader, waiter, *, live: bool = True):
        """`waiter` wants `key`; `reader()` produces the record.

        Single-flight per key: a repeat call while one is in flight only
        adds a waiter. Returns True when THIS call started the read, which
        is what a test needs to say "three panels, one read".
        """
        with self._lock:
            if self._closed:
                return False
            if live:
                previous = self._live.get(id(waiter))
                if previous is not None and previous != key:
                    self._drop_waiter_locked(previous, waiter)
                self._live[id(waiter)] = key
            waiters = self._waiters.setdefault(key, [])
            if not any(w is waiter for w in waiters):
                waiters.append(waiter)
            if key in self.inflight:
                return False
            self.inflight.add(key)

        def work():
            with self._lock:
                if not self._waiters.get(key):
                    # Everybody moved on before this got a thread. The read
                    # never happens -- that is what latest-wins means, and
                    # it is decided under the lock so a waiter that
                    # registers at this instant either gets counted here or
                    # finds the claim gone and starts its own read.
                    self.inflight.discard(key)
                    return
            try:
                rec, err = reader(), None
            except Exception as exc:        # noqa: BLE001 -- never raised on a worker
                rec, err = None, exc
            self._delivered.emit((key, rec, err))

        try:
            self.pool.submit(work)
        except RuntimeError:
            # Pool already shut down (teardown raced us) -- drop the claim
            # so nothing is left permanently marked in flight.
            with self._lock:
                self.inflight.discard(key)
                self._waiters.pop(key, None)
            return False
        return True

    def _deliver(self, payload):
        """GUI thread. Cache the record and wake EVERY waiter.

        EVERY is the contract, and it has to survive one of them being
        broken. The waiters are independent objects -- three compare panels,
        or a panel and a prefetch -- that happen to have asked for the same
        key, and the only reason they are in one list is that one read
        served them all. A waiter that raises has failed at ITS OWN
        installation of the record; it has not withdrawn the others'
        interest, and it must not be able to leave them blocked on an
        overview that has already been read and will never be read again
        (the key is out of `inflight` and out of `_waiters` by the time this
        loop starts -- there is no second delivery).

        That used to be true only of `RuntimeError`. Anything else -- a
        `TypeError` from a signature that drifted, a `ValueError` out of an
        array reshape -- propagated out of the first waiter and the rest of
        the list was simply never reached, which in compare mode is the
        TopHat and cuCIM panels sitting blank forever on a channel whose
        overview is sitting in the cache.

        `Exception`, not `BaseException`: a `KeyboardInterrupt` or a
        `SystemExit` arriving through a waiter is the process being asked to
        stop and is not something to swallow on behalf of the next waiter.
        And nothing is swallowed silently -- a failed waiter is logged with
        the key, the waiter's type and the exception, with the traceback,
        because a panel that stays blank is otherwise indistinguishable from
        a slow read.
        """
        key, rec, err = payload
        with self._lock:
            self.inflight.discard(key)
            waiters = self._waiters.pop(key, [])
            for w in waiters:
                if self._live.get(id(w)) == key:
                    self._live.pop(id(w), None)
        if rec is not None:
            self.put(rec)
        for waiter in waiters:
            try:
                waiter.on_overview_delivered(key, rec, err)
            except Exception as exc:                        # noqa: BLE001
                # A waiter whose C++ object went away between the read and
                # this delivery (RuntimeError), or one that failed to take
                # the record for any other reason. The others still get
                # theirs.
                _log.exception(
                    "SharedOverviewStore: waiter %s failed on key %r: "
                    "%s: %s", type(waiter).__name__, key,
                    type(exc).__name__, exc)

    def forget(self, waiter):
        """Drop `waiter` from every key. Called from `teardown`, so a
        delivery can never reach an object that has been dismantled."""
        with self._lock:
            self._live.pop(id(waiter), None)
            for key in list(self._waiters):
                self._drop_waiter_locked(key, waiter)

    def _drop_waiter_locked(self, key, waiter):
        remaining = [w for w in self._waiters.get(key, ()) if w is not waiter]
        if remaining:
            self._waiters[key] = remaining
        else:
            self._waiters.pop(key, None)

    def waiting_on(self, key):
        """How many waiters `key` has. For tests and diagnostics."""
        with self._lock:
            return len(self._waiters.get(key, ()))

    def shutdown(self):
        with self._lock:
            self._closed = True
            self._waiters.clear()
            self._live.clear()
        self.pool.shutdown(wait=True)


# ── Interaction snapshot ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class PrefetchSnapshot:
    """An IMMUTABLE picture of the selection + viewport at the instant an
    interaction event fired.

    Background consumers (the multi-channel prefetch controller) must plan
    from one of these and never read the controller's private fields while
    they run: by the time a background batch starts, the live fields may
    describe a different channel, method, level or viewport, and work
    planned against the live state would carry the wrong identity. Every
    Every field needed to build a `CorrectionKey` for the CURRENT method is
    here, so a consumer can construct keys for other channels without
    touching the controller.

    LIMIT, stated because an earlier version of this docstring overstated
    it: this carries ONE method and one parameter set. It cannot express
    "both tophat and cuCIM are prepared for this channel". A consumer that
    needs to reason about several methods at once needs a richer, still
    immutable spec (a `ChannelCorrectionSpec`), which is not defined yet.

    `epoch` increments on every interaction event and every selection
    change. A consumer that captured epoch N must re-check it before
    starting deferred work and abandon the work if it has moved.
    """

    epoch: int
    source: object
    channel: str
    method: Optional[str]
    params: Tuple[int, ...]
    level: int
    quality: object
    algorithm_version: str
    bbox_l0: Optional[Tuple[int, int, int, int]]
    visible_tiles: frozenset = field(default_factory=frozenset)
    # None, not a stale number, while this channel's overview record is not
    # installed: until it is, the display range for this channel is simply
    # unknown, and a consumer must not act as though it had one.
    overview_ready: bool = False
    display_lo: Optional[float] = None
    display_hi: Optional[float] = None


# ── TileItemPool ─────────────────────────────────────────────────────────────

class _PoolEntry:
    __slots__ = ("item", "level", "tx", "ty", "rect", "key")

    def __init__(self, item, level, tx, ty, rect):
        self.item = item
        self.level = level
        self.tx = tx
        self.ty = ty
        self.rect = rect
        self.key = None  # RawKey / CorrectionKey last successfully blitted


class _RegionalImageItem(pg.ImageItem):
    """Use the existing regional composer at the raw image paint boundary."""

    def render(self):
        pool_ref = getattr(self, "_regional_pool", None)
        pool = pool_ref() if pool_ref is not None else None
        controller_ref = (getattr(pool, "_regional_controller", None) if pool is not None
                          else getattr(self, "_regional_controller", None))
        controller = controller_ref() if controller_ref is not None else None
        spec = getattr(controller, "_display_regions", None)
        if not spec or spec[0] is None or self.image is None or self.image.ndim != 2:
            return super().render()
        from .step1_compose import compose, MODE_OVERLAY
        layer_ref = getattr(pool, "_regional_layer", None) if pool is not None else None
        layer = layer_ref() if layer_ref is not None else None
        channel = layer.channel if layer is not None else controller.channel
        tint = layer._tint if layer is not None else controller._tint
        h, w = self.image.shape
        rect = self.mapRectToParent(self.boundingRect())
        sy, sx = rect.height() / h, rect.width() / w
        rgba, _, _ = compose(
            MODE_OVERLAY, {channel: (self.image, None)},
            weights={channel: 1.0}, colors={channel: tint or (1., 1., 1.)},
            regions=spec[0], outside_roi=spec[1], outside_mappings=spec[2],
            tile_xy=(rect.x() / sx, rect.y() / sy), tile_size=1,
            level_scale=(sy, sx))
        # Marker tiles replace the coarser layer, including blank regions.
        if layer is None:
            rgba[..., 3] = 255
        self.qimage = QtGui.QImage(rgba.data, w, h, rgba.strides[0],
                                   QtGui.QImage.Format_RGBA8888).copy()
        self._renderRequired = False
        self._unrenderable = False


class TileItemPool:
    """One `pg.ImageItem` per delivered tile, keyed by `(level, tx, ty)`.

    Items are created once and updated in place thereafter (`setImage`);
    their `setRect` placement is computed ONCE at creation and never
    changed. Pruning removes items that are both off the current level and
    outside the current viewport (with margin), farthest-first, only once
    the pool exceeds `budget`.
    """

    def __init__(self, view_box, base_z: int, num_levels: int,
                 budget: int = DEFAULT_ITEM_BUDGET):
        self.view_box = view_box
        self.base_z = base_z
        self.num_levels = max(1, num_levels)
        self.budget = budget
        self.entries: Dict[Tuple[int, int, int], _PoolEntry] = {}
        self.items_created = 0
        self.items_pruned = 0
        # The pool owns the colour table, not the caller: items are created
        # lazily as tiles arrive, so a caller that only walked `entries`
        # would leave every tile that lands afterwards grey.
        self._lut = None
        # Layer opacity, owned here for the same reason as the LUT: items
        # created after the switch must come up in the same state.
        self._layer_opacity = 1.0
        # Display levels, same ownership rule -- as a FUNCTION of the level,
        # because corrected tiles carry a per-pyramid-level display gain.
        # Items hold RAW values (uint16 raw, float32 corrected); the mapping
        # to the screen is these levels plus the table, at paint time, so a
        # change of mapping never re-quantises a tile.
        self._levels_for_level = lambda level: (0.0, 1.0)
        # Composition mode, same ownership rule. None = pyqtgraph's default
        # (SourceOver), which is what every existing caller gets: this is
        # only ever set by a layer that must ADD to what is underneath.
        self._composition_mode = None

    def set_composition_mode(self, mode) -> None:
        """Apply a QPainter.CompositionMode to every item, now and on every
        item created later. `None` restores pyqtgraph's default
        (SourceOver), which is what all existing layers use."""
        self._composition_mode = mode
        for entry in self.entries.values():
            entry.item.setCompositionMode(mode)

    def set_layer_opacity(self, alpha: float) -> None:
        """Fade the whole layer in/out without touching `setVisible`, which
        the per-level visibility policy owns and rewrites on every range
        change."""
        self._layer_opacity = float(alpha)
        for entry in self.entries.values():
            entry.item.setOpacity(self._layer_opacity)

    def set_levels_for_level(self, fn) -> None:
        """`fn(level) -> (lo, hi)`: display levels for every item, now and
        for items created later. Paint-time only: stored pixels untouched.

        An entry whose levels do not actually change is skipped: `pg.
        ImageItem.setLevels` unconditionally sets `_renderRequired` and
        calls `update()`, so re-applying identical numbers costs a full
        re-quantisation of every pooled tile plus a repaint of the scene.
        `fn` is a fresh closure on every call (`_corrected_levels_fn`
        rebuilds it), so identity of the FUNCTION says nothing -- only the
        resulting values can be compared."""
        self._levels_for_level = fn
        for entry in self.entries.values():
            new = fn(entry.level)
            cur = entry.item.levels
            if cur is not None and len(cur) == 2 \
                    and float(cur[0]) == float(new[0]) \
                    and float(cur[1]) == float(new[1]):
                continue
            entry.item.setLevels(new)

    def set_levels(self, levels) -> None:
        """Convenience: the same levels for every level."""
        lo, hi = float(levels[0]), float(levels[1])
        self.set_levels_for_level(lambda _level: (lo, hi))

    def set_lookup_table(self, lut) -> None:
        """Apply `lut` (or None for greyscale) to every item, now and on
        every item created later. Pure display: the stored uint8 pixels are
        untouched, so this costs no re-quantisation and no re-read.

        Skipped entirely when the table is unchanged BY VALUE: a new but
        identical 256x3 array is what a caller that rebuilds the table from
        the same (tint, gamma) produces, and `setLookupTable` would then
        re-render and repaint every pooled item for nothing."""
        if _luts_equal(self._lut, lut):
            return
        self._lut = lut
        for entry in self.entries.values():
            entry.item.setLookupTable(lut)

    def _z_for_level(self, level: int) -> float:
        return self.base_z + (self.num_levels - level)

    def get(self, level: int, tx: int, ty: int) -> Optional[_PoolEntry]:
        return self.entries.get((level, tx, ty))

    def put(self, level: int, tx: int, ty: int, rect: QRectF,
            arr_uint8: np.ndarray, key) -> _PoolEntry:
        """Create (once) or update the item at `(level, tx, ty)`."""
        coord = (level, tx, ty)
        entry = self.entries.get(coord)
        if entry is None:
            # NOT `pg.ImageItem(arr_uint8, ...)`: passing the image to the
            # constructor runs pyqtgraph's autoLevels path, which scans the
            # array with `quickMinMax` (measured: 17 nanmin + 17 nanmax per
            # channel switch) only for levels we immediately overwrite with
            # the fixed (0, 255).
            item = _RegionalImageItem(axisOrder="row-major")
            item._regional_pool = weakref.ref(self)
            item.setZValue(self._z_for_level(level))
            item.setImage(arr_uint8, autoLevels=False,
                          levels=self._levels_for_level(level))
            if self._lut is not None:
                item.setLookupTable(self._lut)
            if self._layer_opacity != 1.0:
                item.setOpacity(self._layer_opacity)
            if self._composition_mode is not None:
                item.setCompositionMode(self._composition_mode)
            item.setRect(rect)
            self.view_box.addItem(item)
            entry = _PoolEntry(item, level, tx, ty, rect)
            self.entries[coord] = entry
            self.items_created += 1
        else:
            entry.item.setImage(arr_uint8, autoLevels=False,
                                levels=self._levels_for_level(level))
            # rect/level are immutable after creation (design contract):
            # entries never move.
        entry.key = key
        return entry

    def apply_visibility(self, current_level: int, *,
                         current_level_visible: bool = True,
                         coarser_visible: bool = True,
                         key_ok=None) -> None:
        """Per-level visibility policy. An item FINER than `current_level`
        (entry.level < current_level) is NEVER visible -- it would draw
        above the current level (higher z) and show stale, differently-
        corrected pixels. Items stay in the pool (cached, instantly
        re-shown on zoom back in); only their visibility changes.

        `key_ok`, when given, is called as `key_ok(entry.key, entry.level)`
        and must return True for the entry to be eligible at all; an entry
        whose key does not match the caller's current context is hidden
        regardless of level. This keeps selection-context knowledge (e.g.
        "does this CorrectionKey still match the live method/params?") out
        of this dumb item-container class -- the caller supplies it."""
        for entry in self.entries.values():
            if entry.level < current_level:
                entry.item.setVisible(False)
                continue
            if key_ok is not None and not key_ok(entry.key, entry.level):
                entry.item.setVisible(False)
                continue
            if entry.level == current_level:
                entry.item.setVisible(current_level_visible)
            else:
                entry.item.setVisible(coarser_visible)

    def clear(self):
        """Remove every item (used only for a hard invalidation, e.g. a
        channel/source change -- normal level switches do NOT call this)."""
        for entry in self.entries.values():
            self.view_box.removeItem(entry.item)
        self.entries.clear()

    def prune(self, current_level: int, viewport_world_rect: QRectF,
              margin_world: float, keep_coords):
        """Enforce `self.budget`: if over budget, remove items that are
        (not at `current_level`) AND (outside `viewport_world_rect`
        expanded by `margin_world`), farthest-from-viewport-center first.
        `keep_coords` (a set of `(level, tx, ty)`) is NEVER pruned even if
        it would otherwise qualify (defensive -- normally the wanted set is
        already at `current_level` and inside the viewport)."""
        if len(self.entries) <= self.budget:
            return
        expanded = viewport_world_rect.adjusted(
            -margin_world, -margin_world, margin_world, margin_world)
        cx = viewport_world_rect.center().x()
        cy = viewport_world_rect.center().y()

        candidates = []
        for coord, entry in self.entries.items():
            if coord in keep_coords:
                continue
            if entry.level == current_level:
                continue
            if expanded.intersects(entry.rect):
                continue
            rc = entry.rect.center()
            dist2 = (rc.x() - cx) ** 2 + (rc.y() - cy) ** 2
            candidates.append((dist2, coord))

        if not candidates:
            return
        candidates.sort(reverse=True)  # farthest first
        n_over = len(self.entries) - self.budget
        for _dist2, coord in candidates[:n_over]:
            entry = self.entries.pop(coord)
            self.view_box.removeItem(entry.item)
            self.items_pruned += 1


# ── ExploreView: the widget ─────────────────────────────────────────────────

class RightClickViewBox(pg.ViewBox):
    """A ViewBox that reports right-clicks instead of opening a menu.

    A SUBCLASS rather than a connection to the graphics scene's own
    `sigMouseClicked`. That connection has to be held by something, and
    everything available to hold it -- the view, the scene, the widget --
    is reachable from every other, so the connection closed a Python
    reference cycle through a bound method and the cyclic collector then
    tore the C++ objects down in an order Qt does not allow (measured:
    test_explore_controller.py segfaulted inside `gc.collect()` between
    tests, every run). Overriding the handler keeps the whole thing on the
    C++ side, where the ViewBox already lives.

    Taking the button here is also what suppresses the context menu.
    `setMenuEnabled(False)` would be the obvious way and is the wrong one:
    it drops the ViewBox's already-built `ViewBoxMenu`, and collecting that
    parentless QMenu -- whose actions still point at the ViewBox --
    segfaults the same suite in the same place (measured separately). Not
    chaining to the base handler costs nothing and destroys nothing.

    Pan and wheel-zoom are untouched: only the right button is taken, and
    only to report it. Nothing here moves the camera or draws anything --
    what a right-click MEANS belongs to whoever hosts the view.
    """

    # `(x, y)` of the click in this ViewBox's world coordinates.
    sigRightClicked = QtCore.Signal(float, float)

    def mouseClickEvent(self, ev):
        if ev.button() == QtCore.Qt.RightButton:
            ev.accept()
            if ev.double():
                # A double right-click is ONE gesture: its first click has
                # acted (into compare, or back out). Its second half lands
                # on whatever that click put up -- with the compare strip
                # prepared ahead, the panels -- and must not undo it (S0-C,
                # measured 2026-10-30: compare opened and shut at once).
                return
            try:
                point = self.mapToView(ev.pos())
                x, y = float(point.x()), float(point.y())
            except Exception:                               # noqa: BLE001
                return
            self.sigRightClicked.emit(x, y)
            return
        super().mouseClickEvent(ev)


class ExploreView(QtWidgets.QWidget):
    """pyqtgraph GraphicsLayoutWidget hosting one ViewBox: one pinned
    overview ImageItem plus two per-tile TileItemPools (raw, precise), all
    positioned in the full-resolution world coordinate system.

    Z-order (bottom to top): overview (0) < raw pool (RAW_BASE_Z..) <
    precise pool (PRECISE_BASE_Z..).
    """

    # A right-click anywhere on the image, as `(x, y)` in LEVEL-0 world
    # coordinates -- which is what this ViewBox's world already is (module
    # docstring: every item is positioned in the full-resolution coordinate
    # system), so the host needs no conversion.
    #
    # Forwarded straight from the ViewBox's own signal by a signal-to-signal
    # connection, so no Python object holds the link (see
    # `RightClickViewBox`). The view itself does nothing else with the
    # click: it does not move the camera, change the selection or draw a
    # marker. Deciding what a right-click means belongs to the host -- in
    # Step0 it takes a compare snapshot -- and this widget must stay usable
    # by a host that ignores it entirely.
    sigRightClicked = QtCore.Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.graphics = pg.GraphicsLayoutWidget()
        # Smooth (bilinear) tile scaling (module docstring "Smooth tile
        # scaling"). Every pooled tile -- precise, raw, the overview, the
        # corrected floor, and the additive `RawOverlayLayer`, which shares
        # this very ViewBox -- is painted by `pg.ImageItem.paint` through a
        # single `QPainter.drawImage`, and ImageItem sets no render hints of
        # its own, so the hint has to be set ONCE here, on the QGraphicsView
        # that supplies the painter to every item in the scene.
        #
        # `QPainter.Antialiasing` is deliberately NOT set alongside it:
        # measured, it changes only the outermost pixel row of each tile
        # rect (mean |diff| 0.42/255 over the whole frame) and buys no
        # smoothing of the image content itself, which is what
        # SmoothPixmapTransform governs.
        self.graphics.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
        layout.addWidget(self.graphics)

        # `RightClickViewBox`, not `graphics.addViewBox()` -- see that
        # class for why the gesture is a subclass rather than a connection.
        self.view_box: pg.ViewBox = RightClickViewBox()
        self.graphics.addItem(self.view_box)
        self.view_box.sigRightClicked.connect(self.sigRightClicked)
        self.view_box.setAspectLocked(True)
        self.view_box.invertY(True)
        # The controller drives the viewport explicitly (pan/zoom/jump); a
        # pyqtgraph ViewBox's default auto-range-to-content behavior would
        # otherwise fire a SPURIOUS sigRangeChanged whenever an ImageItem's
        # bounding rect changes (e.g. load_overview()'s first setImage),
        # picking an unrelated display level out from under the caller.
        # Native mouse pan/wheel-zoom-about-cursor interaction is untouched
        # (pyqtgraph ViewBox default) -- disabling auto-RANGE does not
        # disable mouse interaction.
        self.view_box.disableAutoRange()

        # Every ImageItem constructed with axisOrder="row-major" EXPLICITLY
        # (module docstring) -- never relying on a process-global config.
        self.overview_item = _RegionalImageItem(axisOrder="row-major")
        self.overview_item.setZValue(0)
        self.view_box.addItem(self.overview_item)

        # Corrected floor (module docstring "corrected floor + single-stage
        # motion guarantee"): a whole-array corrected preview at a coarse
        # pyramid level, shown while precise tiles fill in so raw-stage
        # pixels never reach the screen in corrected mode.
        self.corrected_floor_item = pg.ImageItem(axisOrder="row-major")
        self.corrected_floor_item.setZValue(FLOOR_Z)
        self.view_box.addItem(self.corrected_floor_item)
        self.corrected_floor_item.setVisible(False)

        # Always-available in-view status badge (e.g. "Preparing corrected
        # preview…") -- a window-title suffix is easy to miss, and a future
        # Step0 host may not even own a window title to append to. Parented
        # to the widget itself (not the graphics scene) so it floats over
        # the graphics area in WIDGET coordinates, unaffected by camera
        # pan/zoom. Transparent-for-mouse so it never eats camera input.
        self.status_label = QtWidgets.QLabel(self)
        self.status_label.setStyleSheet(
            "background-color: rgba(0, 0, 0, 160); color: #eeeeee;"
            "padding: 4px 8px; border-radius: 3px; font-size: 11px;")
        self.status_label.move(8, 8)
        self.status_label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.status_label.setVisible(False)
        self.status_label.adjustSize()
        self.status_label.raise_()

    def set_status_text(self, text: Optional[str]):
        """Show `text` in the in-view status badge, or hide it entirely
        when `text` is empty/None."""
        if not text:
            self.status_label.setVisible(False)
            return
        self.status_label.setText(text)
        self.status_label.adjustSize()
        self.status_label.setVisible(True)
        self.status_label.raise_()

    @staticmethod
    def world_rect(y0: float, x0: float, h: float, w: float,
                    ds_y: float, ds_x: float) -> QRectF:
        """World-space rect for a level-L tile/region, using UNROUNDED,
        per-axis downsample factors (module docstring)."""
        return QRectF(x0 * ds_x, y0 * ds_y, w * ds_x, h * ds_y)


# ── RawOverlayLayer ──────────────────────────────────────────────────────────

# Priority base for overlay raw requests. What this does and does not
# guarantee, stated exactly:
#
# The scheduler keeps TWO heaps -- one for RawKey work and one for
# CorrectionKey work -- and this value orders the raw heap only. Marker
# visible-raw requests start at 0 and there are as many of them as the
# viewport holds tiles, which in practice is far fewer than 500, so a marker
# tile the user is looking at normally sorts ahead of an overlay tile. That
# is a consequence of the numbers, not a guarantee: nothing enforces the
# viewport tile count, and priority cannot preempt work already started.
#
# It says nothing at all about corrected work. CorrectionKey requests live
# in the other heap and are not comparable with this number, and the raw
# STAGING a corrected tile needs is enqueued at raw priority 0 whatever
# asked for it -- so marker correction work can and does overtake overlay
# tiles. Do not describe this as DAPI being strictly below (or above) all
# marker work.
OVERLAY_RAW_BASE_PRIORITY = 500

# Raw prefetch RING (module docstring "Raw prefetch ring"): the band of tiles
# this many tiles wide around the visible set is read into the raw cache
# ahead of a pan, so the next motion tick finds them and pools them from the
# cache in one synchronous callback instead of after a disk read. Measured
# before it existed: a 60%-of-viewport pan reached full raw coverage 131-197
# ms after the range change; a 54-tile zoom-out, 667 ms. The ring is
# SPECULATIVE, so it sorts after everything the user can see -- the marker's
# visible raw (0..N) and the overlay's (500..) -- and it is capped.
RAW_PREFETCH_RING_TILES = 1
RAW_PREFETCH_RING_BASE_PRIORITY = 700
RAW_PREFETCH_RING_MAX = 64

# Raw level+1 UNDERLAY (module docstring "Raw level+1 underlay"): the
# coarser-level raw batch is issued FIRST, at priorities starting at 0, and
# the current level's raw batch is re-based above it. The underlay is a
# quarter of the tiles (one coarser pyramid level) and each tile is a plain
# pyramid read, so putting it first costs the current level almost nothing
# while guaranteeing the whole viewport has correct-intensity pixels after
# one round of raw reads. Both bases stay well below OVERLAY_RAW_BASE_
# PRIORITY (500) and RAW_PREFETCH_RING_BASE_PRIORITY (700) for a realistic
# viewport tile count, so the existing priority tiers are unchanged.
RAW_UNDERLAY_BASE_PRIORITY = 0
RAW_CURRENT_BASE_PRIORITY = 200

# Z base for the overlay's tile pool. Above PRECISE_BASE_Z plus the largest
# per-level offset any pool can add (`base_z + num_levels - level`), so an
# overlay tile always paints after every marker layer. Asserted against the
# real pools at attach time rather than assumed.
OVERLAY_BASE_Z = 300


class RawOverlayLayer(QtCore.QObject):
    """A second CHANNEL drawn on top of the marker layers, added to them.

    Deliberately narrow. It owns one `TileItemPool`, its own channel, tint,
    enabled flag, display range, calibration state and generation counter,
    and its own queued delivery signal. It owns NOTHING else: no overview
    item, no corrected floor, no precise pool, no gain calibration, no
    motion/settle timer, no directional prefetch, no interaction epoch --
    and, above all, no shutdown rights over the scheduler or the provider,
    which it merely borrows from the main stack.

    It is not a second camera. The marker `ExploreController` remains the
    only planner of viewport, display level and visible-tile set; this layer
    is handed those three values and requests exactly the tiles it is told
    are visible. There is no second viewport state machine, and the two
    channels are never waited for in pairs: each arrives and paints on its
    own.

    Generation tokens are namespaced `("dapi_raw", n)`. `TileRequest`
    documents the generation as an opaque token precisely so independent
    counters cannot collide, and `TileScheduler.cancel_generation` matches
    tokens by value in one global stale-set -- so a bare integer, or the
    marker's own `("raw", n)`, would let either side's cancel drop the
    other side's in-flight work.

    Priority: overlay requests start at `OVERLAY_RAW_BASE_PRIORITY`, which
    orders the scheduler's RAW heap only -- see that constant for what it
    does and does not guarantee. It is not a claim about corrected work,
    which lives in a different heap.

    Composition is ADDITIVE (`CompositionMode_Plus`), which is what makes
    this an overlay rather than an occluder: a dark overlay pixel adds zero
    and leaves the marker exactly as it was, and where both are bright the
    result is the per-channel saturating sum -- the same thing the compare
    panels compute as `marker_colour * i + nucleus_colour * j`. Measured on
    a real ExploreView, not assumed. Only THIS layer composes that way; the
    marker layers keep SourceOver and keep occluding each other, because two
    additive layers of the same channel would double their own brightness
    where they overlap.
    """

    _delivered = QtCore.Signal(object)
    _calibrated = QtCore.Signal(object)
    #: Public (docs/v17_step0_engine_plan.md §10.2): what this layer shows
    #: may have changed -- switch, suppression, colour, mapping, or a failed
    #: calibration. A notice only: the reader asks for the state itself.
    display_changed = QtCore.Signal()

    def __init__(self, provider, scheduler, grid, view, channel, *,
                 item_budget: int = DEFAULT_ITEM_BUDGET,
                 base_z: int = OVERLAY_BASE_Z, parent=None, gen_ns=None):
        """`gen_ns` namespaces this layer's generation tokens, for the case
        where several overlays share one scheduler (the compare strip has
        three). Without it all three issue under `("dapi_raw", n)` and one
        layer's cancel drops another's queued tiles. Default None keeps the
        historical two-element token."""
        super().__init__(parent)
        self._gen_ns = gen_ns
        self.provider = provider
        self.scheduler = scheduler
        self.grid = grid
        self.view = view
        self.channel = channel

        self._pool = TileItemPool(view.view_box, base_z,
                                  getattr(provider, "num_levels", 1),
                                  item_budget)
        self._pool.set_composition_mode(
            QtGui.QPainter.CompositionMode_Plus)

        # ── enable state: the user's switch and the suppression are kept
        # SEPARATE. `_enabled` is what the button says and is never
        # overwritten by the code; `_suppressed` is set when the marker is
        # already showing this very channel, so it would otherwise be added
        # to itself. The effective state is the AND, so moving off the
        # nucleus channel restores the layer without the user touching the
        # button and without a per-channel switch map to remember.
        self._enabled = False
        self._suppressed = False

        # ── display range: this channel's OWN. Borrowing the marker's would
        # quantise nucleus pixels against a range computed from a different
        # channel's histogram, i.e. an arbitrary brightness.
        self._display_lo = None
        self._display_hi = None
        self._gamma = 1.0
        self._tint = None
        self._calibrating = False
        self._calibration_failed = False

        self._generation_n = 0
        self._generation = self._gen_token(0)
        self._torn_down = False

        self.stats = {
            "requests_issued": 0,
            "tiles_blitted": 0,
            "late_rejected": 0,
            "mismatched_dropped": 0,
            "calibration_failures": 0,
        }

        self._delivered.connect(self._handle_result, QtCore.Qt.QueuedConnection)
        self._calibrated.connect(self._handle_calibration,
                                 QtCore.Qt.QueuedConnection)

    # ── state, readable by the host and by tests ──────────────────────
    def _gen_token(self, n: int):
        """`("dapi_raw", n)`, or `("dapi_raw", ns, n)` when this layer was
        given a namespace. Equality is all the scheduler asks of these."""
        if self._gen_ns is None:
            return ("dapi_raw", n)
        return ("dapi_raw", self._gen_ns, n)

    @property
    def enabled(self):
        """What the SWITCH says -- never overwritten by suppression."""
        return self._enabled

    @property
    def suppressed(self):
        return self._suppressed

    @property
    def effective_enabled(self):
        return self._enabled and not self._suppressed and not self._torn_down

    @property
    def calibrated(self):
        return self._display_lo is not None and self._display_hi is not None

    @property
    def calibration_failed(self):
        return self._calibration_failed

    @property
    def generation(self):
        return self._generation

    @property
    def pool(self):
        return self._pool

    # ── switches ──────────────────────────────────────────────────────
    def set_enabled(self, enabled: bool, *, host=None):
        """The user's switch. Turning it OFF cancels the current generation
        and stops issuing; turning it back ON resumes from the host's
        CURRENT viewport, so the user does not have to pan to get pixels
        back. Tiles already pooled and cached are kept either way, so a
        toggle is instant and reads nothing when the view has not moved.
        """
        self._enabled = bool(enabled)
        self._apply_enabled_state(host=host)
        self._announce_display()

    def set_suppressed(self, suppressed: bool, *, host=None):
        """Set when the marker layer is ALREADY showing this channel.

        Additive composition would otherwise add the nucleus to itself,
        doubling its brightness and misrepresenting the pixel values. The
        user's switch is untouched, so leaving that channel restores the
        overlay by itself.
        """
        self._suppressed = bool(suppressed)
        self._apply_enabled_state(host=host)
        self._announce_display()

    def _apply_enabled_state(self, *, host=None):
        on = self.effective_enabled
        self._pool.set_layer_opacity(1.0 if on else 0.0)
        if not on:
            # Stop the in-flight work as well as the drawing: an overlay
            # nobody is looking at must not keep the IO workers busy.
            self._bump_generation()
            return
        if self.calibrated and host is not None:
            self._resync_from(host)
        elif not self.calibrated and not self._calibrating:
            self.start_calibration(host)

    def set_tint(self, rgb):
        """Colour, as a lookup table (gamma folded in). Display only -- no
        re-read, no re-quantisation, no request."""
        self._tint = rgb
        self._pool.set_lookup_table(build_display_lut(rgb, self._gamma))
        self._announce_display()

    def set_display_mapping(self, lo, hi, gamma=None):
        """This layer's mapping `(display_min, display_max, gamma)`, see
        core/display_mapping.py. Paint-time levels and table; the tiles are
        raw values and stay so. Also counts as calibrated: a host that knows
        the channel's mapping need not wait for the overview read."""
        self._display_lo, self._display_hi = float(lo), float(hi)
        if gamma is not None:
            self._gamma = max(float(gamma), 1e-3)
        regional = getattr(self.parent(), "_display_regions", None) if self.parent() is not None else None
        if not regional or regional[0] is None:
            self._pool.set_levels((self._display_lo, self._display_hi))
            self._pool.set_lookup_table(build_display_lut(self._tint, self._gamma))
        self._pool._regional_layer = weakref.ref(self)
        if self.parent() is not None:
            self._pool._regional_controller = weakref.ref(self.parent())
        self._announce_display()

    @property
    def display_mapping(self):
        return (self._display_lo, self._display_hi, self._gamma)

    def _announce_display(self):
        """`display_changed`, from a setter that may run on an object built
        without `__init__` (tests drive the setters on bare objects)."""
        try:
            self.display_changed.emit()
        except (AttributeError, RuntimeError, TypeError):
            pass

    # ── calibration ───────────────────────────────────────────────────
    def start_calibration(self, host):
        """Read ONE coarse level of this channel, only to derive its fixed
        display range. The pixels are discarded: this layer never shows an
        overview, and installing one would need a second occluding image
        under an additive layer, which is exactly the doubling this design
        avoids.

        Single-flight, and it never retries in a loop: a failure leaves the
        layer with no pixels and a recorded failure, and does NOT fall back
        to the marker's display range -- which would be a different
        channel's histogram presented as this one's.
        """
        if (self._torn_down or self._calibrating or self.calibrated
                or host is None):
            return
        self._calibrating = True
        provider = self.provider
        source = provider.source_identity()
        level = host._pick_overview_level()
        channel = self.channel

        def work():
            try:
                rec = ExploreController._read_overview_record(
                    provider, source, channel, level)
                self._calibrated.emit(rec)
            except Exception as exc:        # noqa: BLE001 - reported, not raised
                self._calibrated.emit(exc)

        host._overview_pool.submit(work)

    def _handle_calibration(self, rec_or_exc):
        self._calibrating = False
        if self._torn_down:
            return
        if isinstance(rec_or_exc, Exception):
            self._calibration_failed = True
            self.stats["calibration_failures"] += 1
            self._announce_display()
            return
        rec = rec_or_exc
        if (rec.channel != self.channel
                or rec.source != self.provider.source_identity()):
            self.stats["mismatched_dropped"] += 1
            return
        if not self.calibrated:
            # The seed, unless a host already installed the channel's mapping.
            self.set_display_mapping(rec.display_lo, rec.display_hi)
        host = self.parent()
        if self.effective_enabled and host is not None:
            self._resync_from(host)

    # ── the two mount points ──────────────────────────────────────────
    def apply_visibility(self, current_level: int):
        """Called right after the host has settled `level` for this frame.

        `coarser_visible=False` is a hard contract here, not a tuning
        choice: under additive composition a coarse tile left visible under
        a current-level tile adds its brightness to it, so the same pixels
        would read twice as bright wherever the two overlap.
        """
        self._pool.apply_visibility(
            current_level,
            current_level_visible=self.effective_enabled,
            coarser_visible=False,
        )

    def sync(self, level: int, ordered_visible_tiles):
        """Request this channel's missing tiles for the viewport the HOST
        has already planned.

        `level` and the ORDER of `ordered_visible_tiles` both come from the
        marker controller (`_visible_tiles_center_out`); nothing here
        recomputes either, and no bbox is passed because nothing here needs
        one. The overlay filters that sequence down to what its OWN pool is
        missing and preserves the order. Called after the marker's own
        requests have been submitted.
        """
        if self._torn_down or not self.effective_enabled:
            return
        if not self.calibrated:
            # Not an error: the calibration callback resyncs when it lands.
            return
        host = self.parent()
        if host is not None and getattr(host, "suspended", False):
            # A production run holds the GPU and the disk; the host's
            # `resume_from_production` calls back in for the current
            # viewport when it is over.
            return
        self._bump_generation()
        gen = self._generation
        source = self.provider.source_identity()
        missing = [coord for coord in ordered_visible_tiles
                   if self._pool.get(level, *coord) is None]
        for i, (tx, ty) in enumerate(missing):
            addr = TileAddress(grid=self.grid, level=level, tx=tx, ty=ty)
            req = TileRequest(key=RawKey(source=source, channel=self.channel,
                                         tile=addr),
                              generation=gen,
                              priority=OVERLAY_RAW_BASE_PRIORITY + i)
            self.scheduler.request(req, self._on_result)
            self.stats["requests_issued"] += 1

    def _resync_from(self, host):
        """Re-issue for the host's CURRENT viewport, without waiting for the
        user to move the camera.

        Goes through the host's ordering entry point, exactly like the
        range-driven path -- the two must not be able to drift into
        different orders.
        """
        if host is None:
            return
        ordered = host._visible_tiles_center_out()
        if not ordered:
            return
        self.sync(host.level, ordered)
        self.apply_visibility(host.level)

    def prefetch(self, level: int, ordered_ring_tiles):
        """Read this channel's tiles for the host's prefetch RING into the
        raw cache. Nothing is pooled from here (the ring is outside the
        viewport by definition); when a pan makes one visible, `sync`
        requests it and the cache answers at once. Same gates as `sync`,
        same generation, lower priority than any visible tile."""
        if self._torn_down or not self.effective_enabled or not self.calibrated:
            return
        host = self.parent()
        if host is not None and getattr(host, "suspended", False):
            return
        source = self.provider.source_identity()
        cache = getattr(self.scheduler, "raw_cache", None)
        gen = self._generation
        for i, (tx, ty) in enumerate(ordered_ring_tiles):
            if self._pool.get(level, tx, ty) is not None:
                continue
            addr = TileAddress(grid=self.grid, level=level, tx=tx, ty=ty)
            key = RawKey(source=source, channel=self.channel, tile=addr)
            if cache is not None and cache.get(key) is not None:
                continue
            req = TileRequest(key=key, generation=gen,
                              priority=RAW_PREFETCH_RING_BASE_PRIORITY + i)
            self.scheduler.request(req, self._on_prefetch_result)
            self.stats["ring_prefetch_issued"] = self.stats.get("ring_prefetch_issued", 0) + 1

    def _on_prefetch_result(self, _result):
        """A ring tile landed in the raw cache. Nothing to draw."""

    def cancel_inflight(self):
        """Drop every request this layer has outstanding (the host is being
        suspended for a production run). Pooled tiles are kept; the next
        `sync` re-issues only what is missing."""
        self._bump_generation()

    def _bump_generation(self):
        self.scheduler.cancel_generation(self._generation)
        self._generation_n += 1
        self._generation = self._gen_token(self._generation_n)

    # ── delivery ──────────────────────────────────────────────────────
    def _on_result(self, result):
        """Scheduler callback -- worker thread, or synchronous on a cache
        hit. Marshal to the GUI thread."""
        self._delivered.emit(result)

    def _handle_result(self, result):
        """GUI-side delivery guard.

        Every check is load-bearing, and `disconnect` is NOT one of them: a
        queued signal already sitting in Qt's event queue is delivered after
        a disconnect, so teardown and the off switch have to be testable
        here rather than assumed away upstream.
        """
        if self._torn_down or not self.effective_enabled:
            return
        if result.error is not None or result.pixels is None:
            return
        req = result.request
        key = req.key
        if not isinstance(key, RawKey):
            return
        if req.generation != self._generation:
            self.stats["late_rejected"] += 1
            return
        if key.channel != self.channel:
            self.stats["mismatched_dropped"] += 1
            return
        if key.source != self.provider.source_identity():
            self.stats["mismatched_dropped"] += 1
            return
        if not self.calibrated:
            self.stats["mismatched_dropped"] += 1
            return
        host = self.parent()
        tile = key.tile
        if host is not None:
            if tile.level != host.level:
                self.stats["mismatched_dropped"] += 1
                return
            if (tile.tx, tile.ty) not in host._visible_tiles:
                self.stats["late_rejected"] += 1
                return

        arr = result.pixels.handle
        gray = np.asarray(arr)                 # raw values; mapped at paint time
        ds_y, ds_x = self.provider.level_downsample_yx(tile.level)
        rect = ExploreView.world_rect(
            tile.ty * self.grid.tile_size, tile.tx * self.grid.tile_size,
            arr.shape[0], arr.shape[1], ds_y, ds_x)
        self._pool.put(tile.level, tile.tx, tile.ty, rect, gray, key)
        self.stats["tiles_blitted"] += 1
        self.apply_visibility(tile.level)

    # ── teardown ──────────────────────────────────────────────────────
    def teardown(self):
        """Release what this layer owns, and NOTHING it borrows.

        No `scheduler.shutdown()`, no `provider.close()`: the main stack
        owns those and closes them exactly once, after this. Physical reads
        already started for this layer are drained by that single shutdown
        -- there is deliberately no second drain/idle mechanism here.
        Idempotent.
        """
        if self._torn_down:
            return
        self._torn_down = True
        self._enabled = False
        self._bump_generation()
        for signal, slot in ((self._delivered, self._handle_result),
                             (self._calibrated, self._handle_calibration)):
            try:
                signal.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._pool.clear()


# ── ExploreController ────────────────────────────────────────────────────────

class _A9PaintProbe(QtCore.QObject):
    """Block A9-M: after each paint of the view, the coverage of what was
    painted -- the visible, current pool items and the visible overview /
    floor -- as a `coverage` mark (`viewer.coverage_probe.rect_frame`)."""

    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self._queued = False
        self._frame = 0
        #: Step1's host relabels this "cpu-step1": that view is beneath the
        #: GPU layer and its frames are not what is on screen.
        self.where = "cpu"
        try:
            controller.view.graphics.viewport().installEventFilter(self)
        except Exception:                                   # noqa: BLE001 -- measuring only
            pass

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QtCore.QEvent.Paint and not self._queued:
            self._queued = True
            QtCore.QTimer.singleShot(0, self._evaluate)
        return False

    @staticmethod
    def _rect(r):
        return (r.left(), r.right(), r.top(), r.bottom())

    def _evaluate(self):
        self._queued = False
        c = self.controller
        started = time.perf_counter()
        try:
            by_level = {}
            for pool in (c._raw_pool, c._precise_pool):
                for entry in pool.entries.values():
                    if entry.item.isVisible() and entry.item.opacity() > 0:
                        by_level.setdefault(entry.level, []).append(self._rect(entry.rect))
            floors = []
            for item in (c.view.overview_item, c.view.corrected_floor_item):
                if item.isVisible() and item.image is not None:
                    floors.append(self._rect(item.mapRectToParent(item.boundingRect())))
            (vx0, vx1), (vy0, vy1) = c.view.view_box.viewRange()
            h, w = c.provider.level_shape(0)
            result = coverage_probe.rect_frame(by_level, c.level, (vx0, vx1, vy0, vy1),
                                               floor_rects=floors,
                                               slide_world=(0, w, 0, h))
            result["probe_ms"] = round((time.perf_counter() - started) * 1000.0, 3)
            perf_trace.mark("coverage.probe", where=self.where, probe_ms=result["probe_ms"])
        except Exception as exc:                            # noqa: BLE001 -- measuring only
            result = {"error": str(exc)[:120]}
        self._frame += 1
        coverage_probe.publish(result, self.where, self._frame)


class ExploreController(QtCore.QObject):
    """Drives an ExploreView from a provider/scheduler/compute stack.

    Selection state (channel/method/params) plus the viewport define the
    current wanted tile set. Both raw and precise (corrected) tiles are
    requested from the same 30ms motion-coalescing timer (module docstring
    "Camera contract") -- immediately via `jump_to`/`set_selection`, or
    after a burst of camera motion settles for `MOTION_MS`. `settle_ms` is
    retained only as a future-refinement hook (`_on_settle`); it no longer
    gates any interactive request.
    """

    provisional_changed = QtCore.Signal(bool)
    floor_preparing_changed = QtCore.Signal(bool)
    # Emitted from `_handle_floor_result`: True when a floor result was
    # accepted (current generation/context, no error), False when it was
    # dropped as stale or failed to compute. Lets a host (or this class
    # itself, for the in-view status badge) know the floor's outcome
    # without polling `_floor_ready`.
    floor_ready_changed = QtCore.Signal(bool)
    #: S0-B (docs/v17_step0_engine_plan.md §11.6): a gain table installed
    #: for the live selection while the engine owns the picture --
    #: `(ctx, gains per level)` (`current_gains`)
    gains_ready = QtCore.Signal(object, object)

    # ── public, read-only interaction contract ──
    #
    # A background consumer subscribes to these; the controller never
    # depends on a consumer, so the dependency stays one-directional and a
    # consumer can be deleted without touching this class.
    #
    # `interaction_event(kind, snapshot)` -- kind is one of
    # "NAVIGATOR_JUMP" / "PAN" / "ZOOM" / "CHANNEL_SWITCH". The source is
    # EXPLICIT, supplied by whoever caused it; consumers must not infer a
    # jump from displacement. (`prefetch_policy`'s viewport-fraction rule
    # is a fallback for callers that genuinely cannot say, not this path.)
    #
    # `gesture_quiet(snapshot)` fires from the EXISTING `settle_ms` timer
    # (80ms by default), and means only "the display system considers the
    # camera gesture over" -- it is what clears `_viewport_zooming`. It is
    # deliberately NOT called "settled": a background policy's SETTLED is a
    # different, longer judgement ("the user is really staying here, it is
    # worth computing other channels") and belongs to the consumer, which
    # confirms its own additional quiet period on top of this one. The
    # display timing that manual testing validated stays at 80ms and must
    # not be stretched to serve background work.
    #
    # `selection_context_changed(snapshot)` fires whenever channel, method
    # or params change.
    interaction_event = QtCore.Signal(str, object)
    gesture_quiet = QtCore.Signal(object)
    selection_context_changed = QtCore.Signal(object)

    # Internal cross-thread delivery signals (scheduler callbacks fire on
    # worker threads; Qt widgets must only be touched on the GUI thread).
    _raw_delivered = QtCore.Signal(object)
    _precise_delivered = QtCore.Signal(object)
    _floor_delivered = QtCore.Signal(object)
    _dirprefetch_delivered = QtCore.Signal(object)

    # Public: an overview record for (source, channel, level) finished
    # preparing; the bool is success. A background consumer needs this to
    # know a neighbour is genuinely switch-ready, and must not read the
    # cache dict directly.
    overview_prepared = QtCore.Signal(object, str, int, bool)
    # Public (docs/v17_step0_engine_plan.md §10.2): what the marker layer
    # shows may have changed -- colour, mapping, visibility, selection or a
    # newly installed overview record (with its range). A notice only:
    # the reader asks for the state itself.
    display_changed = QtCore.Signal()

    def __init__(self, provider, scheduler, compute, grid: TileGridSpec,
                 view: ExploreView, channel: str, settle_ms: int = 80,
                 probe: bool = False, item_budget: int = DEFAULT_ITEM_BUDGET,
                 intermediate_corrected_fallback: bool = True,
                 directional_prefetch: bool = True, *,
                 gen_ns=None, overview_store=None,
                 floor_cache=None, owns_floor_cache=True):
        """`gen_ns` and `overview_store` exist for the ONE case where
        several controllers share one backend: the compare strip, which is
        three views of the same slide side by side.

        `gen_ns` is an extra, opaque element spliced into every generation
        token this controller issues under. Tokens are compared by equality
        in `TileScheduler._stale_gens`, so two controllers sharing a
        scheduler would otherwise both reach `("raw", 5)` and cancel each
        other's queued work. Default None keeps the historical two-element
        tokens exactly, so a sole controller's tokens are unchanged.

        `overview_store` is a `SharedOverviewStore` whose cache, in-flight
        set and single reader thread this controller uses INSTEAD of
        opening its own. Sharing it is what makes the whole-slide overview
        one disk read for the strip rather than three: the first
        `load_overview` reads it, the other two find the record resident
        and install it with a memcpy. Default None gives this controller a
        private store, which it also owns and shuts down.
        """
        super().__init__()
        # Before anything that builds a generation token (the directional
        # prefetch generation is one of them).
        self._gen_ns = gen_ns
        self.provider = provider
        self.scheduler = scheduler
        self.compute = compute
        self.grid = grid
        self.view = view
        self.settle_ms = settle_ms
        self.probe = probe
        # Intermediate corrected fallback (module docstring): A/B switch.
        self.intermediate_corrected_fallback = intermediate_corrected_fallback
        # Fallback-level tile set computed at issue time, kept for the
        # delivery-side membership test (module docstring "Intermediate
        # corrected fallback"). None/empty when disabled or no fallback
        # level exists.
        self._fallback_level: Optional[int] = None
        self._fallback_visible_tiles = set()
        # RAW level+1 underlay (module docstring "Raw level+1 underlay"):
        # the same shape of state as the corrected fallback above -- the
        # coarser-level tile set computed at issue time, kept for the
        # delivery-side membership test in `_handle_raw_result`.
        self._raw_underlay_level: Optional[int] = None
        self._raw_underlay_tiles = set()
        self._prev_world_area = None
        self._viewport_shrinking = False
        self._viewport_zooming = False

        # Directional prefetch (module docstring "Directional prefetch
        # (pan only)"): A/B switch plus all direction-estimation and
        # in-flight-cap bookkeeping.
        self.directional_prefetch = directional_prefetch
        self._viewport_center_l0: Optional[Tuple[float, float]] = None
        self._dirprefetch_prev_center: Optional[Tuple[float, float]] = None
        self._dirprefetch_velocity: Tuple[float, float] = (0.0, 0.0)
        self._dirprefetch_last_direction: Optional[Tuple[float, float]] = None
        self._dirprefetch_candidates: list = []
        self._dirprefetch_inflight: int = 0
        self._dirprefetch_gen_n = 0
        self._dirprefetch_generation = self._gen_token(
            "dirprefetch", self._dirprefetch_gen_n)

        # ── selection state ──
        self.channel = channel
        self.method: Optional[str] = None
        self.params: Tuple[int, ...] = ()
        self.quality = QualityLevel.INTERACTIVE

        # ── generations (namespaced tuples -- see module docstring) ──
        self._raw_gen_n = 0
        self._settled_gen_n = 0
        self.view_generation = self._gen_token("raw", self._raw_gen_n)
        self._settled_generation = self._gen_token("precise",
                                                   self._settled_gen_n)

        # ── display level / viewport bookkeeping ──
        self.level = 0
        self._current_bbox = None  # (y0, x0, y1, x1) in level-0 coords
        self._visible_tiles = set()  # {(tx, ty)} at self.level

        # ── item pools ──
        num_levels = getattr(provider, "num_levels", 1)
        self._raw_pool = TileItemPool(view.view_box, RAW_BASE_Z, num_levels, item_budget)
        self._precise_pool = TileItemPool(view.view_box, PRECISE_BASE_Z, num_levels, item_budget)
        # block A9-M: the coverage of each painted frame (tracing only)
        self._a9_probe = _A9PaintProbe(self) if perf_trace.enabled() else None

        # ── provisional state ──
        self._provisional = False
        self._precise_visible = False
        self.view.precise_visible = False  # for tests/introspection

        # ── corrected floor state (module docstring) ──
        self._floor_level: Optional[int] = None
        self._floor_stride: int = 1
        self._floor_ready = False
        self._floor_ctx = None
        self._floor_gen = 0
        self._floor_job_running = False
        # FLOORS ALREADY COMPUTED, by the same identity a ready floor is
        # judged against (`_current_floor_ctx`). The tiles have had a cache
        # since the beginning; the floor never did, so flipping the full
        # image between Original / TopHat / cuCIM recomputed a whole level
        # of corrected pixels every time -- with nothing changed but which
        # of the three the user wanted to look at.
        #
        # Small on purpose: a floor is ONE array per (channel, method,
        # params, level), and only a handful of selections are ever flipped
        # between. Cleared wherever the pixels underneath it change.
        # THE FLOOR CACHE, optionally LENT by whoever owns it.
        # `7d7bb5a` gave every controller its own 8-entry OrderedDict, which
        # is why flipping back to a method this controller has already shown
        # recomputes nothing. What it cannot do is let a SECOND controller --
        # the compare strip's three panels -- see the full image's floors, so
        # right-clicking into compare recomputed the very floor that was on
        # screen a moment before. Lending the same OrderedDict fixes that
        # without a second cache: the key already carries the source
        # identity, the channel, the method and the effective parameters, so
        # a floor computed by one controller IS the answer for the other.
        # Every get/put/move_to_end below runs on the GUI thread (worker
        # threads only ever hand back an immutable result through
        # `_floor_delivered`), so the sharing needs no lock.
        self._floor_cache = (collections.OrderedDict()
                             if floor_cache is None else floor_cache)
        self._owns_floor_cache = bool(owns_floor_cache
                                      if floor_cache is not None else True)
        self._floor_cache_limit = 8
        #: At most ONE background floor request waits at a time -- a single
        #: immutable value, not a queue: a newer one simply replaces it.
        self._floor_background_request = None
        self._floor_pending = False
        self._floor_threads = []

        # Identity of the pixels currently held in `_overview_arr` and shown
        # in `view.overview_item`: (source, channel). WITHOUT this, a channel
        # switch left the old channel's overview on screen and, worse, let
        # the corrected floor and the display-gain calibration be computed
        # FROM the old channel's pixels and registered under the NEW
        # channel's identity -- pixels from one channel claiming to be
        # another. See `_overview_matches_selection`.
        self._overview_identity = None
        # (source, channel, level) -> OverviewRecord. Lets a prepared
        # channel be installed with a memcpy instead of a p95-293ms disk
        # read on the GUI thread; see `OverviewRecord`.
        # Shared or private -- see `SharedOverviewStore`. The three
        # attributes below are BOUND to the store's objects rather than
        # copied, so every existing mutation site keeps working unchanged
        # and a shared store sees all of them.
        self._owns_overview_store = overview_store is None
        self._overview_store = (overview_store if overview_store is not None
                                else SharedOverviewStore())
        self._overview_cache = self._overview_store.cache
        # Single-flight: one persistent worker, and one in-flight read per
        # (source, channel, level). Spawning a thread per call duplicated
        # reads whenever a settle, a rapid switch and a prefetch all wanted
        # the same channel, and each new thread makes `RawTileProvider`
        # parse the TIFF again for its own per-thread handle, which then
        # lives until the provider closes. One worker is enough: five
        # records measured 708ms in total.
        self._overview_inflight = self._overview_store.inflight
        self._overview_pool = self._overview_store.pool
        # Bumped on every interaction event and every selection change; see
        # PrefetchSnapshot.epoch.
        self._interaction_epoch = 0

        # ── per-level display gain for corrected pixels (module docstring
        # "Per-level display gain for CORRECTED pixels") ──
        self._level_gain: Dict[int, float] = {}
        self._gain_ctx = None

        # ── stable display levels (finding 6, carried forward): fixed at
        # load_overview, reapplied identically to overview/raw/precise. New
        # tile arrivals must never rescale brightness.
        self._display_lo = 0.0
        self._display_hi = 1.0
        self._overview_arr: Optional[np.ndarray] = None

        # ── display tint (module docstring "Channel tint") ──
        # None = greyscale, which is what every layer draws as until a host
        # sets a colour. Kept as controller state so a channel switch, a
        # newly pooled tile and a floor rebuild all pick up the same table.
        self._tint = None            # (r, g, b) floats or None = grey
        self._marker_visible = True
        # Display mapping (core/display_mapping.py): `_display_lo/_hi` plus
        # `_gamma`, applied at paint time as `levels` and a lookup table to
        # the overview, the floor and both pools. Items hold RAW values.
        # A host that owns the channel's mapping installs it with
        # `set_display_mapping`; that entry then wins over the seed an
        # overview record would otherwise bring for the same channel.
        self._gamma = 1.0
        self._host_mapping = {}      # channel -> (lo, hi, gamma)
        self._host_tint = {}         # channel -> rgb: the host's word on colour
        # Levels callbacks capture VALUES, never `self`: a closure over the
        # controller would put it, its pools and their items in a reference
        # cycle, and a torn-down controller would then die in a cyclic GC
        # pass at an arbitrary moment -- measured as a segfault inside
        # `QPainter::drawImage` while the old view was still painting.
        self._raw_pool.set_levels(self._raw_levels())
        self._precise_pool.set_levels_for_level(self._corrected_levels_fn())

        # ── optional additive overlay (RawOverlayLayer) ──
        # Attached by the host after construction, never created here: this
        # controller stays the single planner of viewport/level/tiles, and
        # the overlay is a consumer of that plan, not a second camera.
        self._overlay = None

        # ── production hand-off (`suspend_for_production`) ──
        # While True a production correction run owns the GPU: nothing is
        # issued, no floor job starts, the camera is locked. The stack stays
        # alive -- pools, caches, provider, scheduler -- so resuming is a
        # re-issue for the current viewport, not a rebuild.
        self._suspended = False
        self._suspend_reason = None
        self._suspend_badge = None

        # ── this controller's OWN viewport supply (`set_viewport_requests_enabled`) ──
        # True everywhere by default, so Step0's full image, the compare
        # strip and the CPU fallback behave exactly as they always have.
        # Step1 turns it off once its GPU layer has really taken the
        # picture over: this controller's own ImageItems are then behind an
        # opacity-0 layer, so every tile it reads for THEM can never reach
        # the screen -- while it goes on being the one camera, the one
        # mouse and the one publisher of interaction/quiet/view-rect.
        self._viewport_requests_enabled = True
        # S0-B (§11.6): the Rust engine draws the corrected picture; the
        # floor is still computed -- it calibrates the per-level display
        # gain -- but drawn by nobody (`set_engine_owns_view`)
        self._engine_owns_view = False

        # ── teardown bookkeeping ──
        self._teardown_order = []
        self._torn_down = False

        # ── stats (exposed for tests / probe) ──
        self.stats = {
            "raw_tiles_blitted": 0,
            # Raw level+1 underlay (module docstring): counted separately
            # from `raw_tiles_blitted`, which stays "current-level raw
            # tiles on screen" so every existing reading of it is unchanged.
            "raw_underlay_issued": 0,
            "raw_underlay_blitted": 0,
            "precise_tiles_blitted": 0,
            "mid_tiles_blitted": 0,
            "mid_requests_issued": 0,
            "stale_precise_dropped": 0,
            "mismatched_key_dropped": 0,
            "mismatched_raw_dropped": 0,
            "late_raw_rejected": 0,
            "late_precise_rejected": 0,
            "items_created": 0,
            "items_pruned": 0,
            "floor_compute_failed": 0,
            "floor_level": None,
            "floor_stride": 1,
            "level_display_gain": {},
            "gain_calibrated": False,
            "gain_calibration_failed": 0,
            "dir_prefetch_issued": 0,
            "dir_prefetch_completed": 0,
            "dir_prefetch_cancelled": 0,
            "dir_prefetch_direction_changes": 0,
        }
        # probe-only timing samples (populated only when probe=True).
        self.timings = {
            "range_handler_ms": [],
            "request_issue_ms": [],
            "tile_item_update_ms": [],
            "viewport_first_raw_tile_ms": [],
            "viewport_full_raw_tile_ms": [],
            "viewport_first_precise_tile_ms": [],
            "viewport_full_precise_ms": [],
            # (timestamp, cost_ms) pairs for range_handler/request_issue/
            # tile_item_update samples -- consumed by g1_render_probe.py's
            # window-aggregation post-processing (bucketed 16.7ms windows,
            # NOT exact vsync frames).
            "frame_events": [],
        }
        self._raw_probe_batch = None
        self._precise_probe_batch = None
        # guard against a jump's manual settle firing twice.
        self._jumping = False

        # ── timers ──
        self._settle_timer = QtCore.QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(self.settle_ms)
        self._settle_timer.timeout.connect(self._on_settle)

        # Coalescing "motion" timer: request ISSUING only (the range handler
        # itself runs on every sigRangeChanged, cheaply -- module docstring
        # "Camera contract").
        self.MOTION_MS = 30
        self._motion_timer = QtCore.QTimer(self)
        self._motion_timer.setSingleShot(True)
        self._motion_timer.setInterval(self.MOTION_MS)
        self._motion_timer.timeout.connect(self._issue_raw_requests)

        # Level-switch hysteresis threshold (fraction) -- avoids z-order /
        # request thrash when the zoom sits right at a level boundary.
        self.LEVEL_HYSTERESIS = 0.2
        #: Block A9 S2a: which level choice this controller uses. The
        #: default is the one every viewer has always used; the Step1/Step3
        #: factory switches its own controller to the log-nearest policy.
        self.level_policy = planning.LEVEL_POLICY_NEAREST_BELOW

        self._raw_delivered.connect(self._handle_raw_result, QtCore.Qt.QueuedConnection)
        self._precise_delivered.connect(self._handle_precise_result, QtCore.Qt.QueuedConnection)
        self._floor_delivered.connect(self._handle_floor_result, QtCore.Qt.QueuedConnection)
        self._dirprefetch_delivered.connect(self._handle_dirprefetch_result, QtCore.Qt.QueuedConnection)

        self.view.view_box.sigRangeChanged.connect(self._on_range_changed)

        # Drive the in-view status badge ourselves (module docstring
        # "make the floor's state observable") -- a host need not connect
        # anything for the badge to work.
        self.floor_preparing_changed.connect(self._on_floor_preparing_changed_for_badge)

    # ── source identity / correction key helpers ─────────────────────────

    def _gen_token(self, kind: str, n: int):
        """A generation token for `kind`.

        Two elements when this controller has the scheduler to itself --
        which is every historical case and what the module docstring
        describes -- and three when it was given a `gen_ns`, so that
        controllers sharing one scheduler cannot cancel each other's work
        by both arriving at `("raw", 5)`. The scheduler only ever compares
        these by equality, so a longer tuple costs nothing.
        """
        if self._gen_ns is None:
            return (kind, n)
        return (kind, self._gen_ns, n)

    def selection_key_context(self):
        """(source, channel, method, effective params, level, quality,
        algorithm version) — the identity tuple a precise tile must match to
        be considered current (design doc §1.2). The algorithm version names
        the saved write a SAVED tile came from, so a re-Save with the same
        method and parameter does not count the old tiles as coverage."""
        source = self.provider.source_identity()
        params, quality, algo = self.correction_identity(self.level)
        return (source, self.channel, self.method, params, self.level, quality,
                algo)

    # ── how a corrected tile at a level is made (viewer/correction_plan) ──
    def _saved_for(self, channel, method, params):
        """The SAVED product for this selection, or None. Memoised per
        Save (`saved_correction.version()`): asked once per key."""
        if method is None or not params:
            return None
        source = self.provider.source_identity()
        path = getattr(source, "dataset_path", None)
        if not path or getattr(source, "stage", "raw") != "raw":
            return None          # a viewer of products, or a stand-in source
        memo_key = (saved_correction.version(), source, str(channel), method,
                    tuple(int(p) for p in params))
        memo = self.__dict__.setdefault("_saved_memo", {})
        if memo_key not in memo:
            if len(memo) > 256:
                memo.clear()
            memo[memo_key] = correction_plan.saved_product(
                path, channel, method, params, self.provider.level_shape(0))
        return memo[memo_key]

    def correction_identity(self, level, channel=None, method=None, params=None):
        """`(params, quality, algorithm_version)` a corrected key at `level`
        carries -- THE rule (`correction_plan.plan`), for this controller's
        live selection unless another one is named."""
        channel = self.channel if channel is None else channel
        method = self.method if method is None else method
        params = tuple(self.params if params is None else params)
        ds = self.provider.level_downsample(level)
        return correction_plan.plan(method, params, level, ds,
                                    self._saved_for(channel, method, params))

    def view_is_approximate(self) -> bool:
        """Is the corrected picture at the live level the approximation?"""
        if self.method is None:
            return False
        _p, quality, _a = self.correction_identity(self.level)
        return correction_plan.is_approximate(
            quality, self.level, self.provider.level_downsample(self.level))

    def _wants_precise(self) -> bool:
        return self.method is not None

    def _make_correction_key(self, tx: int, ty: int, level: Optional[int] = None) -> CorrectionKey:
        """`level` defaults to `self.level` (existing call sites unchanged).
        An explicit `level` (module docstring "Intermediate corrected
        fallback") derives `effective_param` from THAT level's own
        downsample -- the fallback level's tiles carry the same source
        identity, channel, method, algorithm version and quality as the
        current level's; only the level and the level-scaled effective
        params differ."""
        if level is None:
            level = self.level
        source = self.provider.source_identity()
        eff_params, quality, algo = self.correction_identity(level)
        addr = TileAddress(grid=self.grid, level=level, tx=tx, ty=ty)
        return CorrectionKey(
            source=source, channel=self.channel, tile=addr, method=self.method,
            params=eff_params, algorithm_version=algo,
            quality=quality,
        )

    def _visible_tiles_center_out(self):
        """The LIVE visible tiles, in centre-out order.

        The single source of that order. It sorts `self._visible_tiles` --
        it does not recompute which tiles are visible -- using the viewport
        this controller has already settled, and both the marker's own raw
        batch and the overlay's read it, so the two channels can never end
        up fetching the same viewport in different orders.

        Returns an empty tuple when there is no viewport yet.
        """
        bbox_l0 = self._current_bbox
        if bbox_l0 is None:
            return ()
        ds = self.provider.level_downsample(self.level)
        bbox_level = planning.bbox_to_level(bbox_l0, ds)
        cy = (bbox_level[0] + bbox_level[2]) / 2.0
        cx = (bbox_level[1] + bbox_level[3]) / 2.0
        tile_size = self.grid.tile_size

        def dist(coord):
            tx, ty = coord
            tcy = ty * tile_size + tile_size / 2.0
            tcx = tx * tile_size + tile_size / 2.0
            return (tcy - cy) ** 2 + (tcx - cx) ** 2

        # `sorted` is stable and the distance formula is unchanged, so the
        # order -- ties included -- is exactly what the marker batch had
        # before this was factored out.
        return sorted(self._visible_tiles, key=dist)

    def _make_raw_key(self, tx: int, ty: int, level: Optional[int] = None) -> RawKey:
        """`level` defaults to `self.level` so every existing call site is
        unchanged; the raw level+1 underlay passes its own coarser level."""
        source = self.provider.source_identity()
        addr = TileAddress(grid=self.grid,
                           level=self.level if level is None else level,
                           tx=tx, ty=ty)
        return RawKey(source=source, channel=self.channel, tile=addr)

    # ── selection ─────────────────────────────────────────────────────────

    def attach_overlay(self, overlay):
        """Attach an additive `RawOverlayLayer`. It is parented to this
        controller so it can read the live level/viewport/tile set, and it
        is asserted to draw ABOVE every layer this controller owns --
        additive composition under an occluding layer would be invisible.
        """
        if overlay is not None:
            top_marker_z = max(
                self._raw_pool.base_z + self._raw_pool.num_levels,
                self._precise_pool.base_z + self._precise_pool.num_levels)
            assert overlay.pool.base_z > top_marker_z, (
                f"overlay base_z {overlay.pool.base_z} is not above every "
                f"marker layer (max {top_marker_z})")
            overlay.setParent(self)
        self._overlay = overlay

    @property
    def overlay(self):
        return self._overlay

    # ── channel tint / layer visibility ─────────────────────────────────

    @staticmethod
    def build_tint_lut(rgb, gamma=1.0):
        """A 256-entry uint8 RGB colour table for `rgb` (floats 0..1).

        Entry i is `i * rgb`, i.e. the same "grey value scales one colour"
        mapping the compare panels use (`Step0Page._make_colored_rgb`), so
        the full image and the patch preview agree on what a channel looks
        like. No alpha: at this stage there is nothing underneath to show
        through, and a transparent dark end would only reveal the ViewBox
        background.
        """
        return build_display_lut(rgb, gamma)

    def set_tint(self, rgb, *, channel=None):
        """Colour every layer this controller owns. `None` = greyscale.

        Display only: the stored uint8 pixels are unchanged, so this is a
        lookup-table swap -- no re-read, no re-quantisation, no scheduler
        traffic. Applied to the overview, the corrected floor and BOTH tile
        pools, and remembered so tiles that arrive later are coloured too.

        Tagged by channel, the way the display mapping is: the host may know
        the colour of a channel this controller has not switched to yet, and
        painting the pixels it still holds in that colour would say "this is
        the new channel" about the old one's pixels. Such a colour is
        remembered and applied when the switch lands.
        """
        # A controller can be built without `__init__` (tests drive the
        # setters on a bare object), and on such an object even reading an
        # attribute raises. A colour that cannot be remembered is simply
        # applied, which is what those callers are asking for.
        try:
            store = self._host_tint
            if store is None:
                store = self._host_tint = {}
            mine = self.channel
        except (AttributeError, RuntimeError):
            store, mine = None, channel
        if store is not None:
            store[channel or mine] = rgb
        if channel is not None and mine is not None and channel != mine:
            return
        self._tint = rgb
        try:
            gamma = self._gamma
        except (AttributeError, RuntimeError):     # built without __init__ (tests)
            gamma = 1.0
        lut = None if (rgb is None and gamma == 1.0) else build_display_lut(rgb, gamma)
        self.view.overview_item.setLookupTable(lut)
        self.view.corrected_floor_item.setLookupTable(lut)
        self._raw_pool.set_lookup_table(lut)
        self._precise_pool.set_lookup_table(lut)
        self._announce_display()

    def _announce_display(self):
        """`display_changed`, from a setter that may run on an object built
        without `__init__` (tests drive the setters on bare objects)."""
        try:
            self.display_changed.emit()
        except (AttributeError, RuntimeError, TypeError):
            pass

    # ── display mapping (core/display_mapping.py) ─────────────────────

    def _raw_levels(self):
        """Levels for raw pixels: the mapping itself."""
        return (self._display_lo, self._display_hi)

    def _corrected_levels(self, level):
        """Levels for CORRECTED pixels at `level`: the mapping divided by
        that level's display gain, so `clip((v*gain - lo)/(hi - lo))` is
        what the painter computes from the stored, un-gained values."""
        g = self._display_gain_for_level(level)
        return (self._display_lo / g, self._display_hi / g)

    def _corrected_levels_fn(self):
        """`_corrected_levels` as a closure over VALUES (the current mapping
        and gain table), safe to hand to a pool: it must not reference the
        controller (see `__init__`)."""
        lo, hi = float(self._display_lo), float(self._display_hi)
        num_levels = getattr(self.provider, "num_levels", 1)
        gains = {L: float(self._display_gain_for_level(L)) for L in range(num_levels)}

        def levels_for(level, _lo=lo, _hi=hi, _g=gains):
            g = _g.get(level, 1.0)
            return (_lo / g, _hi / g)

        return levels_for

    def set_display_regions(self, regions, outside_roi, outside_mappings):
        """Install the Step0 raw display input and invalidate painted items."""
        spec = (regions, bool(outside_roi), dict(outside_mappings))
        if getattr(self, "_display_regions", None) == spec:
            return False
        self._display_regions = spec
        if hasattr(self, "view"):
            self._apply_display_mapping()
            overlay = getattr(self, "_overlay", None)
            if regions is None and overlay is not None and overlay._display_lo is not None:
                # Leaving regional mode: the DAPI pool gets its own mapping back.
                overlay.pool.set_levels((overlay._display_lo, overlay._display_hi))
                overlay.pool.set_lookup_table(build_display_lut(overlay._tint, overlay._gamma))
            for item in ([self.view.overview_item]
                         + [entry.item for entry in self._raw_pool.entries.values()]
                         + ([entry.item for entry in overlay.pool.entries.values()] if overlay else [])):
                item._renderRequired = True
                item.update()
        announce = getattr(self, "_announce_display", None)
        if announce is not None:
            announce()
        return True

    def _apply_display_mapping(self):
        """Push the current `(lo, hi, gamma)` and tint to every item."""
        self.view.overview_item._regional_controller = weakref.ref(self)
        self._raw_pool._regional_controller = weakref.ref(self)
        overlay = getattr(self, "_overlay", None)
        if overlay is not None:
            overlay.pool._regional_controller = weakref.ref(self)
            overlay.pool._regional_layer = weakref.ref(overlay)
        lut = (None if (self._tint is None and self._gamma == 1.0)
               else build_display_lut(self._tint, self._gamma))
        regional = getattr(self, "_display_regions", None)
        if not regional or regional[0] is None:
            if self._overview_arr is not None:
                _set_levels_if_changed(self.view.overview_item, self._raw_levels())
            _set_lut_if_changed(self.view.overview_item, lut)
        if self.view.corrected_floor_item.image is not None and self._floor_level is not None:
            _set_levels_if_changed(self.view.corrected_floor_item,
                                   self._corrected_levels(self._floor_level))
        _set_lut_if_changed(self.view.corrected_floor_item, lut)
        # Levels callbacks capture VALUES, never `self`: a closure over the
        # controller would put it, its pools and their items in a reference
        # cycle, and a torn-down controller would then die in a cyclic GC
        # pass at an arbitrary moment -- measured as a segfault inside
        # `QPainter::drawImage` while the old view was still painting.
        if not regional or regional[0] is None:
            self._raw_pool.set_levels(self._raw_levels())
            self._raw_pool.set_lookup_table(lut)
        self._precise_pool.set_levels_for_level(self._corrected_levels_fn())
        self._precise_pool.set_lookup_table(lut)

    def set_display_mapping(self, lo, hi, gamma=None, *, channel=None):
        """Install the mapping for `channel` (default: the current one) --
        the host's word, which wins over the seed an overview record brings
        for that channel. Paint-time only: nothing is re-read or
        re-quantised, and a tile that lands later is drawn the same way."""
        lo, hi = float(lo), float(hi)
        if hi <= lo:
            hi = lo + 1.0
        if gamma is None:
            gamma = self._gamma
        gamma = max(float(gamma), 1e-3)
        self._host_mapping[channel or self.channel] = (lo, hi, gamma)
        if channel is not None and channel != self.channel:
            return
        self._display_lo, self._display_hi, self._gamma = lo, hi, gamma
        self._apply_display_mapping()
        self._announce_display()

    @property
    def display_mapping(self):
        return (self._display_lo, self._display_hi, self._gamma)

    def set_marker_visible(self, visible: bool):
        """Show/hide every layer this controller owns.

        Visibility only -- the tiles stay pooled and cached, so toggling
        back is instant and issues no request. Per-level and per-key
        visibility inside the pools is unaffected: this gates on top of it,
        so re-showing does not resurrect a tile the level policy hides.
        """
        self._marker_visible = bool(visible)
        alpha = 1.0 if self._marker_visible else 0.0
        # OPACITY, not `setVisible`: the pools' per-level and per-key
        # visibility policy owns `setVisible` and rewrites it on every range
        # change, so a layer switch expressed that way would be undone by
        # the next pan. Opacity is written by nobody else, so the two
        # mechanisms compose instead of fighting.
        self.view.overview_item.setOpacity(alpha)
        self.view.corrected_floor_item.setOpacity(alpha)
        self._raw_pool.set_layer_opacity(alpha)
        self._precise_pool.set_layer_opacity(alpha)
        self._announce_display()

    def set_selection(self, channel=_UNSET, method=_UNSET, params=_UNSET):
        """Change channel/method/params. Marks the precise layer
        PROVISIONAL and re-issues the settled request for the current
        viewport immediately (no wait). A channel change also invalidates
        both pools outright (a channel change means every already-drawn
        pixel is simply the wrong data -- unlike a method/param change,
        there is no "still technically raw and fine" fallback)."""
        channel_changed = channel is not _UNSET and channel != self.channel
        atomic_kind = None
        atomic_swapped = False
        overview_ready = True
        if channel is not _UNSET:
            self.channel = channel
            if channel_changed and channel in getattr(self, "_host_tint", {}):
                # The colour the host gave for this channel while another one
                # was on screen: now it is this one's turn.
                self._tint = self._host_tint[channel]
        if method is not _UNSET:
            self.method = method
        if params is not _UNSET:
            self.params = params

        if channel_changed:
            # ORDER MATTERS, and it is a correctness order, not a cosmetic
            # one. The overview is dealt with FIRST, because everything
            # after it either displays or consumes overview pixels: leaving
            # the old channel's overview up would show one channel's pixels
            # while the UI claims another, and it would also feed the
            # corrected floor and the gain calibration (see
            # `_overview_matches_selection`). The record also carries
            # `_display_lo`/`_display_hi` for the new channel, which the
            # quantisation in the swap below depends on.
            #
            # Never a synchronous read here: it costs p95 292.9ms on the
            # real 57-channel slide. A resident record installs as a
            # memcpy; otherwise the old pixels are cleared at once and the
            # read runs on a worker (`switch_overview_for_current_channel`).
            overview_ready = self.switch_overview_for_current_channel()

            if overview_ready:
                # Then try to swap in a fully-cached corrected viewport
                # within THIS SAME GUI event -- clear, fill, and one
                # visibility update, with no queued signal in between. The
                # normal request path would leave at least one painted
                # frame showing raw before the corrected tiles land.
                atomic_kind = self._try_atomic_cached_channel_swap()
                atomic_swapped = atomic_kind is not None
                if not atomic_swapped:
                    self._raw_pool.clear()
                    self._precise_pool.clear()
            else:
                # Cold switch: this channel's display range is UNKNOWN until
                # its overview record lands. Quantisation happens once, when
                # a tile arrives, and a pooled tile keeps it -- so anything
                # drawn now would be quantised against the PREVIOUS
                # channel's range and would keep that wrong brightness for
                # good. Draw nothing and ask for nothing; the empty,
                # provisional state is the honest one, and
                # `_handle_overview_result` resumes the work once the range
                # is known.
                self._raw_pool.clear()
                self._precise_pool.clear()

        # Directional prefetch (module docstring): a selection change makes
        # every pending candidate's CorrectionKey stale, so cancel outright
        # rather than let it compute against the old selection.
        self._cancel_directional_prefetch()

        self._enter_provisional()
        # Withheld on a cold switch (see above): the floor and every tile
        # request would quantise against a display range that does not
        # belong to this channel.
        # Readiness, not "did the channel change": a method or param change
        # arriving while a cold switch is still waiting for its record must
        # be withheld too, for exactly the same reason.
        withhold = not self._overview_matches_selection()
        if self._wants_precise() and not withhold:
            self._ensure_corrected_floor()
        if self._current_bbox is not None and not withhold:
            # `_issue_raw_requests` issues the precise batch itself, at the
            # end, so calling both would bump and cancel the precise
            # generation twice and register duplicate waiters for the same
            # keys. Harmless -- the scheduler is single-flight -- but it
            # muddles the raw-before-precise ordering the tick relies on.
            #
            # A RAW atomic swap (a method-less selection, whose visible
            # image IS the raw layer) still comes through here: what it
            # filled is the current level's visible set, and this call's
            # own missing-tiles filter turns that into zero visible reads
            # while still issuing the level+1 underlay and the prefetch
            # ring -- neither of which the swap can supply and both of
            # which the next zoom-out depends on.
            #
            # A selection WITHOUT a method needs the raw batch too, channel
            # change or not: its visible image IS the raw layer, and
            # `_issue_settled_request` asks for nothing without a method.
            # Measured on the real slide (2026-09-23): after a cuCIM channel
            # switch served by the PRECISE swap, which pools no raw, going
            # to Original issued zero requests and the overview stayed up
            # until the camera moved. The missing-tiles filter keeps this at
            # zero visible reads when the raw layer is already pooled.
            need_raw = ((channel_changed and atomic_kind != "precise")
                        or not self._wants_precise())
            if need_raw:
                # Do not wait for the next motion tick: the new channel has
                # nothing pooled, so its raw tiles must be asked for now.
                # This does not make them arrive instantly; until they do,
                # the honest display is the NEW channel's coarse overview
                # (a provisional state), never the old channel's pixels.
                #
                # Skipped when the atomic swap succeeded: the corrected
                # viewport is already complete and the raw layer is hidden,
                # so these reads could never be seen. They would only burn
                # I/O and contend with background channel preparation.
                self._issue_raw_requests()
            else:
                self._issue_settled_request()

        # The atomic cached swap fills the pool BEFORE `_enter_provisional`
        # above, so no later delivery arrives to clear the flag: without
        # this the view would sit in a provisional state for a switch that
        # is in fact already complete. Cheap and idempotent otherwise.
        self._maybe_exit_provisional()

        self._interaction_epoch += 1
        snap = self.snapshot()
        self.selection_context_changed.emit(snap)
        if channel_changed:
            self.interaction_event.emit("CHANNEL_SWITCH", snap)
            # A switch is a discrete event with no camera motion behind it,
            # so nothing else would ever start the quiet period. Without
            # this the 80ms `gesture_quiet` never fires and a background
            # consumer can never reach its own SETTLED.
            self._settle_timer.start(self.settle_ms)
        self._announce_display()

    def _try_atomic_cached_channel_swap(self):
        """If every visible tile of the NEW selection is already cached,
        replace the display in one GUI event: clear the old channel's
        layers and pool the cached tiles synchronously, so the single
        `_update_layer_visibility()` at the end of `set_selection`
        publishes them.

        Returns `"precise"`, `"raw"` or None -- WHICH layer was filled, not
        merely whether one was, because `set_selection` treats the two
        differently (see its `need_raw`). Both count as a swap and both are
        truthy, so a caller that only asks "did it swap?" is unchanged.

        Why synchronous: the normal path issues requests and receives them
        through a queued signal, so even a pure cache HIT lands in a later
        GUI turn and is painted in a later frame. That is the whole of the
        "the three compare panels appear one after another" the compare
        strip's staged publication exists to remove -- measured on the real
        59040x35520 slide with every CorrectionKey resident and correction
        compute 0, the three final images still reached the screen 173 ms
        apart at level 1.

        WHICH LAYER. A selection with a method wants corrected pixels, so
        its visible image is the precise pool and the corrected cache is
        what has to be complete. A selection WITHOUT one (the compare
        strip's Original panel) never produces a precise tile at all --
        `_wants_precise()` is false, so `covered` is false and `raw_on` is
        true forever -- and its visible image IS the raw pool. Refusing to
        swap it, as this used to, left that panel taking the queued raw
        path while the other two swapped: 71.4 ms behind them at level 0
        with everything prepared.

        NO LEVEL RESTRICTION. This used to refuse anything but level 0, on
        the grounds that "these tiles are quantised now and a pooled tile
        keeps its quantisation" while the new channel's gain table is not
        calibrated yet. That has not been true since the corrected pixels
        became float32: `_prepare_corrected` stores the corrected values
        WITHOUT the per-level display gain, the gain lives in the item's
        `levels` (`_corrected_levels`), and `_handle_floor_result`
        re-applies `_corrected_levels_fn()` to every pooled entry the
        moment the new channel's gain table lands. A coarse-level tile
        swapped in here is therefore displayed at gain 1.0 until the floor
        arrives and then re-levelled -- which is EXACTLY what the same tile
        arriving through the queued path does, since it too lands before
        the floor. The restriction was buying nothing and costing the
        seamless switch at every level but one.
        """
        if not self._overview_matches_selection():
            # The range these would be displayed against is not this
            # channel's; see `_blocked_on_overview`.
            return None
        if not self._visible_tiles or self._current_bbox is None:
            return None

        wants_precise = self._wants_precise()
        cache = getattr(self.scheduler,
                        "corrected_cache" if wants_precise else "raw_cache",
                        None)
        if cache is None:
            return None

        pending = []
        for tx, ty in self._visible_tiles:
            key = (self._make_correction_key(tx, ty) if wants_precise
                   else self._make_raw_key(tx, ty))
            arr = cache.get(key)
            if arr is None:
                return None
            pending.append((tx, ty, key, arr))

        # Nothing above this line mutates anything: the probe is read-only
        # and every failure returns before the old channel's pixels are
        # touched, so a refused swap leaves the caller free to take the
        # ordinary path with the display exactly as it found it.
        self._raw_pool.clear()
        self._precise_pool.clear()
        ts = self.grid.tile_size
        ds_y, ds_x = self._downsample_yx(self.level)
        pool = self._precise_pool if wants_precise else self._raw_pool
        prepare = self._prepare_corrected if wants_precise else self._prepare_raw
        for tx, ty, key, arr in pending:
            gray = prepare(arr)
            rect = ExploreView.world_rect(
                ty * ts, tx * ts, arr.shape[0], arr.shape[1], ds_y, ds_x)
            pool.put(self.level, tx, ty, rect, gray, key)
        self.stats["precise_tiles_blitted" if wants_precise
                   else "raw_tiles_blitted"] += len(pending)
        self.stats["atomic_channel_swaps"] = self.stats.get(
            "atomic_channel_swaps", 0) + 1
        if not wants_precise:
            self.stats["atomic_raw_channel_swaps"] = self.stats.get(
                "atomic_raw_channel_swaps", 0) + 1
        return "precise" if wants_precise else "raw"

    def _enter_provisional(self):
        self._provisional = True
        self.provisional_changed.emit(True)
        self._update_layer_visibility()

    def _maybe_exit_provisional(self):
        """Restore full visibility / clear provisional once every visible
        tile has a matching, current precise key."""
        if not self._provisional:
            return
        if not self._visible_tiles:
            return
        if not self._wants_precise():
            return
        if self._coverage_complete():
            self._provisional = False
            self.provisional_changed.emit(False)
        self._update_layer_visibility()

    def _coverage_complete(self) -> bool:
        ctx = self.selection_key_context()
        for tx, ty in self._visible_tiles:
            entry = self._precise_pool.get(self.level, tx, ty)
            if entry is None or entry.key is None or not self._key_matches_context(entry.key, ctx):
                return False
        return True

    def _level_covers_view(self, pool) -> bool:
        """Whether `pool` has an item at the CURRENT level for every tile of
        the current wanted set -- i.e. the current level alone already
        paints the whole viewport, so anything behind it is invisible
        (module docstring "Not painting what nothing can see").

        Deliberately a pool-membership test and not a geometric one: the
        wanted set IS the tiling of the viewport at this level, and an item
        exists only once its pixels have landed."""
        if not self._visible_tiles:
            return False
        return all(pool.get(self.level, tx, ty) is not None
                   for tx, ty in self._visible_tiles)

    def _update_layer_visibility(self):
        """Display-policy gate (module docstring: anti-checkerboard +
        corrected floor + single-stage motion guarantee + progressive
        per-tile corrected coverage).

        `covered` is the CURRENT-LEVEL precise coverage boolean (unchanged
        meaning/contract from the old `_update_precise_visibility` -- it
        still drives `_precise_visible` / `view.precise_visible` and
        `_maybe_exit_provisional`, exactly as before). `floor_ok`
        additionally requires a ready corrected-floor image that matches
        the live selection context. While `wants_precise()` is true and the
        floor is not yet ready, the raw layer stays visible as the honest
        (if brighter) fallback; once the floor IS ready, the raw layer is
        forced entirely invisible so no raw-stage pixel can ever appear
        alongside corrected pixels.

        `covered` is NOT used to gate current-level precise visibility any
        more (module docstring): once the floor is ready, anything under a
        missing current-level tile is itself corrected-stage, so tiles are
        shown progressively, per tile, as they land -- the atomic
        all-or-nothing gate is kept only for the floor-not-ready window,
        where a corrected tile next to raw would still be a hard seam."""
        self._refresh_badge()
        wants = self._wants_precise()
        covered = wants and bool(self._visible_tiles) and self._coverage_complete()
        floor_ctx = self._current_floor_ctx(self._floor_level, self._floor_stride)
        floor_ok = wants and self._floor_ready and self._floor_ctx == floor_ctx

        self._precise_visible = covered
        self.view.precise_visible = covered

        # `floor_ok` remains the READINESS fact every other rule reads (the
        # raw-layer suppression below still keys off it, unchanged). What
        # changed is only whether the floor ITEM is worth painting: when
        # the current precise level covers the viewport, the floor is
        # entirely behind it (module docstring "Not painting what nothing
        # can see").
        # (`covered` alone is the test: `current_level_visible` below is
        # `True if floor_ok else covered`, so a covered viewport always has
        # its current-level precise items visible.)
        self.view.corrected_floor_item.setVisible(floor_ok and not covered)

        raw_on = (not wants) or (not floor_ok)
        # Occlusion (module docstring "Not painting what nothing can see").
        # A coarser pooled item exists to stand in for a MISSING
        # current-level tile; when none is missing it is behind an opaque,
        # exactly-covering current level and painting it is pure cost.
        raw_covers = self._level_covers_view(self._raw_pool)
        self._raw_pool.apply_visibility(
            self.level, current_level_visible=raw_on,
            coarser_visible=raw_on and not raw_covers)

        current_level_visible = True if floor_ok else covered
        self._precise_pool.apply_visibility(
            self.level, current_level_visible=current_level_visible,
            coarser_visible=not covered,
            key_ok=self._precise_key_current_for_level)

        # The pinned overview is the never-black-screen guarantee of last
        # resort, at z=0 under everything. Hide it only when something that
        # is BOTH visible and known to cover completely is in front of it:
        # the corrected floor (covers the whole world rect by construction),
        # a fully covering visible raw level, or a fully covering visible
        # precise level. Anything less and it stays up.
        overview_occluded = (
            floor_ok
            or (raw_on and raw_covers)
            or (current_level_visible and covered))
        self.view.overview_item.setVisible(
            self._overview_arr is not None and not overview_occluded)

    # Backward-compatible alias (pre-rename name).
    _update_precise_visibility = _update_layer_visibility

    @staticmethod
    def _key_matches_context(key: CorrectionKey, ctx) -> bool:
        source, channel, method, eff_params, level, quality, algo = ctx
        return (
            key.source == source and key.channel == channel and key.method == method
            and key.params == eff_params and key.tile.level == level and key.quality == quality
            and key.algorithm_version == algo
        )

    def _precise_key_current_for_level(self, key, level) -> bool:
        """Like `_key_matches_context` but for an arbitrary (typically
        coarser) pooled level: source/channel/method/quality must match the
        LIVE selection and `key.params` must equal the effective params for
        `level` specifically -- `effective_param` is level-dependent, so a
        coarser entry's expected params are NOT the current level's. Used
        as the precise pool's `apply_visibility(key_ok=...)` predicate so a
        stale-method/stale-radius coarse tile is hidden immediately on a
        selection change rather than shown as a fallback."""
        if key is None:
            return False
        source = self.provider.source_identity()
        eff_params, quality, algo = self.correction_identity(level)
        return (
            key.source == source and key.channel == self.channel and key.method == self.method
            and key.params == eff_params and key.tile.level == level and key.quality == quality
            and key.algorithm_version == algo
        )

    # ── interaction contract ─────────────────────────────────────────────

    def snapshot(self) -> PrefetchSnapshot:
        """An immutable picture of the live selection + viewport. See
        `PrefetchSnapshot`."""
        ready = self._overview_matches_selection()
        return PrefetchSnapshot(
            epoch=self._interaction_epoch,
            source=self.provider.source_identity(),
            channel=self.channel,
            method=self.method,
            params=tuple(self.params),
            level=self.level,
            quality=self.correction_identity(self.level)[1],
            algorithm_version=self.correction_identity(self.level)[2],
            bbox_l0=self._current_bbox,
            visible_tiles=frozenset(self._visible_tiles),
            overview_ready=ready,
            display_lo=self._display_lo if ready else None,
            display_hi=self._display_hi if ready else None,
        )

    def _emit_interaction(self, kind: str):
        self._interaction_epoch += 1
        self.interaction_event.emit(kind, self.snapshot())

    def _overview_matches_selection(self) -> bool:
        """Do `_overview_arr` / `view.overview_item` actually hold pixels
        for the LIVE (source, channel)? Anything that consumes the overview
        -- the corrected floor's input and the display-gain calibration's
        tissue-window search -- must check this first. Reusing a mismatched
        overview produces a result whose pixels come from one channel while
        its recorded identity claims another."""
        if self._overview_arr is None or self._overview_identity is None:
            return False
        return self._overview_identity == (self.provider.source_identity(), self.channel)

    # ── startup ───────────────────────────────────────────────────────────

    def _pick_overview_level(self) -> int:
        """Smallest pyramid level with max(h, w) >= 512, else the coarsest."""
        num_levels = self.provider.num_levels
        chosen = num_levels - 1
        for level in range(num_levels - 1, -1, -1):
            h, w = self.provider.level_shape(level)
            if max(h, w) >= 512:
                chosen = level
                break
        return chosen

    @staticmethod
    def _read_overview_record(provider, source, channel, level) -> OverviewRecord:
        """Read one channel's overview level and derive its display range.
        Pure with respect to controller state, so it is safe to call from a
        worker thread."""
        h, w = provider.level_shape(level)
        arr, _offset = provider.read_region(channel, level, 0, h, 0, w)
        arr = arr.astype(np.float32, copy=False)
        lo, hi = ExploreController._compute_display_levels(arr)
        return OverviewRecord(source=source, channel=channel, level=level,
                              arr=arr, display_lo=lo, display_hi=hi, shape=(h, w))

    def _overview_cache_get(self, source, channel, level):
        return self._overview_store.get((source, channel, level))

    @staticmethod
    def _record_bytes(rec: OverviewRecord) -> int:
        arr = rec.arr
        return int(getattr(arr, "nbytes", 0))

    def _overview_cache_put(self, rec: OverviewRecord):
        """Cache and trim through the STORE, so controllers sharing one do
        not each carry a copy of the eviction policy -- and so the copy a
        waiter installs is the same object the initiator cached."""
        self._overview_store.put(rec)

    def overview_record(self, channel: str, level: Optional[int] = None,
                        source=None):
        """`channel`'s RESIDENT overview record, or None. No I/O, ever.

        Public because the page's display seed wants exactly these pixels:
        the whole slide at `_pick_overview_level`, which is the level the
        loader's `overview_downsample()` names, and from which
        `_read_overview_record` already derived `display_lo`/`display_hi`
        with the same `seed_display_range` the page applies. A second read
        of the same level for the same purpose is a duplicate, and it was
        costing 170-230 ms on the GUI thread per channel switch.
        """
        src = source if source is not None else self.provider.source_identity()
        lvl = self._pick_overview_level() if level is None else level
        return self._overview_store.get((src, channel, lvl))

    def overview_read_pending(self, channel: str, level: Optional[int] = None,
                              source=None) -> bool:
        """True when SOMEBODY is already reading `channel`'s overview into
        the shared store.

        The page asks this before deciding to read the same level itself:
        a caller that can afford to wait must wait for the one read rather
        than start a second one on the GUI thread.
        """
        src = source if source is not None else self.provider.source_identity()
        lvl = self._pick_overview_level() if level is None else level
        return (src, channel, lvl) in self._overview_store.inflight

    def has_overview_record(self, channel: str, level: Optional[int] = None,
                            source=None) -> bool:
        """Public: is `channel` switch-ready? Having its corrected tiles
        cached is not enough -- without its overview record a switch still
        has to read, and the display range for it is unknown."""
        src = source if source is not None else self.provider.source_identity()
        lvl = self._pick_overview_level() if level is None else level
        return (src, channel, lvl) in self._overview_cache

    def _install_overview_record(self, rec: OverviewRecord):
        """Install a record as the live overview. GUI thread only, and no
        I/O: pixels and the display range that was derived FROM them are
        installed together, so brightness can never be interpreted against
        another channel's range."""
        ds_y, ds_x = self._downsample_yx(rec.level)
        h, w = rec.shape
        host = self._host_mapping.get(rec.channel)
        if host is not None:
            self._display_lo, self._display_hi, self._gamma = host
        else:
            self._display_lo, self._display_hi = rec.display_lo, rec.display_hi
        self._overview_arr = rec.arr
        self._overview_identity = (rec.source, rec.channel)
        self._overview_level = rec.level
        self._overview_shape = rec.shape
        # Whole level read at once, so always fully valid -- plain
        # grayscale, never masked; fixed levels only, never autoLevels.
        self.view.overview_item.setImage(
            rec.arr, autoLevels=False, levels=self._raw_levels())
        self.view.overview_item.setRect(ExploreView.world_rect(0, 0, h, w, ds_y, ds_x))
        self.view.overview_item.setVisible(True)
        self._overview_cache_put(rec)
        # Levels of the pools and the table follow the (possibly new) range.
        self._apply_display_mapping()
        self._announce_display()

    def _clear_overview(self):
        """Drop the live overview and hide it. Used the instant a switch
        lands on a channel whose overview is NOT resident: showing nothing
        is correct, showing the previous channel's pixels is not."""
        self._overview_arr = None
        self._overview_identity = None
        self.view.overview_item.setVisible(False)

    @perf_trace.timed("explore.load_overview")
    def load_overview(self, ensure_floor: bool = True):
        """Read this channel's overview level SYNCHRONOUSLY and install it.

        Used at startup, where a blocking read is fine because there is
        nothing on screen yet. A channel switch must not call this: the read
        costs p50 132.7ms / p95 292.9ms on the real 57-channel slide, which
        is a visible GUI stall. See `switch_overview_for_current_channel`.
        """
        source = self.provider.source_identity()
        level = self._pick_overview_level()
        rec = (self._overview_cache_get(source, self.channel, level)
               or self._read_overview_record(self.provider, source, self.channel, level))
        self._install_overview_record(rec)

        # `ensure_floor=False` is used by the channel-switch path, which
        # calls `_ensure_corrected_floor()` itself once, at the end. Starting
        # it here as well would launch a floor job and then immediately
        # supersede it: the second call bumps `_floor_gen`, so the first
        # job's whole read + correction + gain calibration is computed and
        # then thrown away as stale, and the pending job re-does all of it.
        if ensure_floor and self._wants_precise():
            self._ensure_corrected_floor()

    def switch_overview_for_current_channel(self) -> bool:
        """Make the live overview belong to `self.channel`, without ever
        blocking the GUI thread on a disk read.

        Returns True when a resident record was installed synchronously (a
        memcpy), False when the read had to be started in the background --
        in which case the old pixels are cleared IMMEDIATELY, so the gap is
        an honest empty/provisional state rather than another channel's
        image, and `_handle_overview_result` installs the result when it
        arrives.
        """
        source = self.provider.source_identity()
        level = self._pick_overview_level()
        rec = self._overview_cache_get(source, self.channel, level)
        if rec is not None:
            self._install_overview_record(rec)
            self.stats["overview_cache_hits"] = self.stats.get("overview_cache_hits", 0) + 1
            return True

        self.stats["overview_cache_misses"] = self.stats.get("overview_cache_misses", 0) + 1
        self._clear_overview()
        # LIVE: this is the channel being shown, so an earlier live
        # interest of this controller's is dropped and a queued read for it
        # that no other waiter wants is skipped before it starts.
        self.prepare_overview_async(self.channel, live=True)
        return False

    def _overview_ready_for_current(self) -> bool:
        return self._overview_matches_selection()

    def _blocked_on_overview(self) -> bool:
        """THE invariant: while the live channel's overview record is not
        installed, its display range is unknown, so NOTHING may be drawn or
        requested.

        This is a global guard, not a decision taken once inside
        `set_selection`. During the tens of milliseconds a cold switch waits
        for its record, a pan, a zoom, a navigator jump, a method or param
        change, or simply the 30ms motion timer would otherwise reach
        `_issue_raw_requests` / `_issue_settled_request` / the range
        handler's cache-serve path and quantise tiles against the PREVIOUS
        channel's range -- and quantisation happens once, at arrival, so a
        pooled tile keeps it for good.

        Also cancels the live generations, so work already queued for the
        old range is dropped rather than left to land.
        """
        if self._overview_matches_selection():
            return False
        self.scheduler.cancel_generation(self.view_generation)
        self.scheduler.cancel_generation(self._settled_generation)
        self._cancel_directional_prefetch()
        self.stats["blocked_on_overview"] = self.stats.get("blocked_on_overview", 0) + 1
        return True

    def prepare_overview_async(self, channel: str, *, live: bool = False):
        """Read `channel`'s overview record on the shared overview worker
        and cache it.

        Public because this is exactly what a background consumer must call
        for a neighbour channel: having that channel's corrected tiles
        cached is NOT enough to switch to it instantly -- without its
        overview record the switch still stalls on a read, and this
        channel's display range is unknown until it lands.

        Single-flight per (source, channel, level) ACROSS EVERY CONTROLLER
        sharing the store: a settle, a rapid switch, a prefetch and the two
        other compare panels all wanting the same channel cause one read,
        and every one of them is woken from it (`on_overview_delivered`).
        This used to be single-flight only in the sense that the second and
        third callers did nothing at all -- including never being told the
        record had arrived.

        `live=True` marks this as "the channel I am showing", of which a
        controller has exactly one: moving on drops the previous interest,
        and a queued read nobody is interested in any more is dropped
        before it starts. The default is False, because the caller that is
        not the live selection is the prefetch, and a prefetch's interest
        must never be dropped -- it asks for a channel precisely because
        nobody is looking at it.
        """
        source = self.provider.source_identity()
        level = self._pick_overview_level()
        key = (source, channel, level)
        if self._overview_cache_get(source, channel, level) is not None:
            return
        if self._torn_down:
            return
        reader = functools.partial(self._read_overview_record,
                                   self.provider, source, channel, level)
        self._overview_store.request(key, reader, self, live=live)

    def on_overview_delivered(self, key, rec, err=None):
        """The shared store's GUI-thread wake-up: the ONE read for `key`
        has finished, and this controller was still waiting on it.

        Called for EVERY waiter, not only the controller that happened to
        submit the read -- which is the whole point. The record is already
        in the shared cache by the time this runs, so a waiter that has
        since moved to another channel simply declines to install it and
        keeps the cached copy for later.

        Installing is also what releases the work that a cold switch
        deliberately withheld. Until the record lands, this channel's
        display range is unknown, and anything quantised against the
        PREVIOUS channel's range would keep that quantisation for the life
        of the pooled tile (`_quantize_*` runs once, at arrival). So the
        cold path draws nothing and asks for nothing; it resumes here.
        """
        if self._torn_down:
            return
        source_k, channel_k, level_k = key
        if rec is None:
            self.stats["overview_read_failed"] = self.stats.get("overview_read_failed", 0) + 1
            self.overview_prepared.emit(source_k, channel_k, level_k, False)
            return
        self.overview_prepared.emit(source_k, channel_k, level_k, True)

        source = self.provider.source_identity()
        if (rec.source, rec.channel) != (source, self.channel):
            return
        self._install_overview_record(rec)

        # The display range is known now, so the withheld work can start.
        atomic_swapped = self._try_atomic_cached_channel_swap()
        # ALWAYS, not only when the swap failed. A successful swap fills the
        # CURRENT level-0 viewport and nothing else; without a floor and a
        # gain table for this channel, the first zoom-out has no
        # corrected-stage fallback at all.
        if self._wants_precise():
            self._ensure_corrected_floor()
        if not atomic_swapped and self._current_bbox is not None:
            # Raw only: it issues the precise batch itself (see above).
            self._issue_raw_requests()
        self._maybe_exit_provisional()
        self._update_layer_visibility()
        self.selection_context_changed.emit(self.snapshot())

    # ── corrected floor (module docstring "corrected floor + single-stage
    # motion guarantee") ────────────────────────────────────────────────

    def _pick_floor_level_and_stride(self) -> Tuple[int, int]:
        """(level, stride) for the corrected floor. Prefers the COARSEST
        pyramid level whose max(h, w) >= FLOOR_MIN_MAX_DIM and whose pixel
        count stays under FLOOR_MAX_PIXELS (stride 1). If no level
        satisfies both, falls back to the coarsest level meeting
        FLOOR_MIN_MAX_DIM alone, decimated by the smallest integer stride
        `k` making `(h // k) * (w // k) <= FLOOR_MAX_PIXELS` (module
        docstring: the floor is an interactive-quality display proxy
        only). If every level is below FLOOR_MIN_MAX_DIM (a tiny image),
        the coarsest level is used at stride 1."""
        num_levels = self.provider.num_levels
        qualifying = []
        for level in range(num_levels):
            h, w = self.provider.level_shape(level)
            if max(h, w) >= FLOOR_MIN_MAX_DIM and h * w <= FLOOR_MAX_PIXELS:
                qualifying.append(level)
        if qualifying:
            return max(qualifying), 1

        big_enough = [
            level for level in range(num_levels)
            if max(self.provider.level_shape(level)) >= FLOOR_MIN_MAX_DIM
        ]
        if not big_enough:
            return num_levels - 1, 1

        level = max(big_enough)
        h, w = self.provider.level_shape(level)
        k = 1
        while (h // k) * (w // k) > FLOOR_MAX_PIXELS:
            k += 1
        return level, k

    def _current_floor_ctx(self, floor_level: Optional[int], stride: int = 1):
        """(source, channel, method, eff_params_at_floor_level) -- the
        identity tuple a ready floor image must match to be considered
        current for the LIVE selection (same scaling the tile path uses,
        via `effective_param`, but against the floor's TOTAL downsample
        `level_downsample(floor_level) * stride`)."""
        return self._floor_ctx_for(self.channel, self.method, self.params,
                                   floor_level, stride)

    def _floor_ctx_for(self, channel, method, params,
                       floor_level: Optional[int], stride: int = 1):
        """The SAME identity rule, for a selection that is not the live one.

        One rule, one place: a floor prepared in the background for the
        other method has to be filed under exactly the key the foreground
        will look it up by, or the preparation is worthless.
        """
        if floor_level is None:
            return None
        source = self.provider.source_identity()
        # THE SAVED PRODUCT, when this selection has one: the floor is then
        # that product at the floor's grid -- exact, nothing corrected
        # (viewer/correction_plan.py). The fifth element names the write.
        saved = self._saved_for(channel, method, tuple(params or ()))
        if saved is not None:
            return (source, str(channel), method,
                    tuple(int(p) for p in params), ("saved", saved.token))
        ds = self.provider.level_downsample(floor_level) * stride
        eff_params = tuple(effective_param(p, floor_level, ds)
                           for p in tuple(params or ()))
        return (source, str(channel), method, eff_params)

    def _display_gain_for_level(self, level: int) -> float:
        """Per-level display gain for CORRECTED pixels (module docstring).
        Returns 1.0 for EVERY level whenever `_gain_ctx` does not match the
        LIVE selection context -- a stale or never-calibrated table must
        never silently scale pixels.

        And 1.0 for a level whose tiles are EXACT (the saved product, or
        corrected at level 0): the gain exists to brighten the
        approximation, and scaling the real result would make it a
        different picture (viewer/correction_plan.py)."""
        if self.method is not None:
            _p, quality, _a = self.correction_identity(level)
            if not correction_plan.is_approximate(
                    quality, level, self.provider.level_downsample(level)):
                return 1.0
        if self._gain_ctx is None or self._gain_ctx != self._current_floor_ctx(
                self._floor_level, self._floor_stride):
            return 1.0
        return self._level_gain.get(level, 1.0)

    def _calibrate_level_gains(self, provider, compute, channel: str, method: str,
                                base_params: Tuple[int, ...],
                                overview_arr: np.ndarray, overview_level: int) -> Dict[int, float]:
        """Calibrate a per-level display gain (module docstring) by
        comparing the p99.5 highlight percentile of the SAME tissue window,
        corrected at every pyramid level with its level-scaled param,
        against level 0's. Runs entirely on the caller's thread (the floor
        worker thread -- see `_start_floor_job`). Returns `{level: gain}`;
        level 0 is always 1.0, a level with no non-degenerate contribution
        from any window is 1.0, every other gain is the MEDIAN ratio across
        `GAIN_WINDOWS` windows, clamped to `GAIN_CLAMP`."""
        num_levels = provider.num_levels
        base_param = int(base_params[0]) if base_params else 0

        # `overview_arr` is None when the resident overview does not belong
        # to THIS channel (see `_start_floor_job`). Read the level for the
        # right channel instead of degrading to an uncalibrated table: this
        # runs on the floor worker thread, so the blocking read is off the
        # GUI thread, and the provider hands out per-thread handles.
        if overview_arr is None:
            try:
                h, w = provider.level_shape(overview_level)
                overview_arr, _off = provider.read_region(
                    channel, overview_level, 0, h, 0, w)
                overview_arr = overview_arr.astype(np.float32, copy=False)
            except Exception:
                # Calibration is best-effort; an unusable overview yields an
                # all-1.0 table rather than a wrong one.
                return {}

        ds_y, ds_x = self._downsample_yx_for(provider, overview_level)
        windows_l0 = _pick_calibration_windows(overview_arr, ds_y, ds_x)

        ratios_by_level: Dict[int, list] = {L: [] for L in range(num_levels)}
        for (y0_l0, x0_l0) in windows_l0:
            p995_by_level: Dict[int, float] = {}
            for L in range(num_levels):
                ds_L = provider.level_downsample(L)
                h_L, w_L = provider.level_shape(L)
                win_L = max(1, int(round(GAIN_WINDOW_L0 / ds_L)))
                y0 = max(0, min(int(y0_l0 / ds_L), max(0, h_L - 1)))
                x0 = max(0, min(int(x0_l0 / ds_L), max(0, w_L - 1)))
                y1 = min(h_L, y0 + win_L)
                x1 = min(w_L, x0 + win_L)
                arr, _off = provider.read_region(channel, L, y0, y1, x0, x1)
                arr = arr.astype(np.float32, copy=False)
                param = effective_param(base_param, L, ds_L)
                corrected = compute.correct_array(arr, method, param)
                p995_by_level[L] = float(np.percentile(corrected, GAIN_PERCENTILE)) if corrected.size else 0.0

            p0 = p995_by_level.get(0, 0.0)
            for L in range(num_levels):
                pL = p995_by_level[L]
                if p0 <= 0 or pL <= 0:
                    continue  # degenerate -- this window contributes nothing for level L
                ratios_by_level[L].append(p0 / pL)

        gain_lo, gain_hi = GAIN_CLAMP
        gains: Dict[int, float] = {}
        for L in range(num_levels):
            if L == 0:
                gains[0] = 1.0
                continue
            vals = ratios_by_level[L]
            if not vals:
                gains[L] = 1.0
                continue
            gains[L] = float(np.clip(np.median(vals), gain_lo, gain_hi))
        return gains

    @staticmethod
    def _downsample_yx_for(provider, level: int) -> Tuple[float, float]:
        fn = getattr(provider, "level_downsample_yx", None)
        if fn is not None:
            return fn(level)
        ds = provider.level_downsample(level)
        return ds, ds

    def _on_floor_preparing_changed_for_badge(self, preparing: bool):
        if self._suspended:
            # A floor job that was joined by `suspend_for_production` still
            # delivers its result through the queued signal afterwards; its
            # "not preparing any more" must not wipe the suspension notice.
            self.view.set_status_text(self._suspend_badge_text())
            return
        self._badge_preparing = bool(preparing)
        self._refresh_badge(force=True)

    def _refresh_badge(self, force=False):
        """The badge when nothing is suspended: "Preparing…" while the
        floor is computed, else -- for a corrected view that is NOT exact at
        this level -- the approximation note (viewer/correction_plan.py; the
        `QualityLevel.INTERACTIVE` contract always promised that label)."""
        if getattr(self, "_suspended", False) or getattr(self, "_torn_down", True):
            return
        if getattr(self, "_badge_preparing", False):
            text = "Preparing corrected preview…"
        elif self.view_is_approximate():
            text = correction_plan.APPROX_BADGE
        else:
            text = None
        if force or text != getattr(self, "_badge_text", None):
            self._badge_text = text
            self.view.set_status_text(text)

    # ── production hand-off: suspend / resume ───────────────────────────

    @property
    def suspended(self) -> bool:
        return self._suspended

    # ── this controller's own viewport supply ────────────────────────────

    @property
    def viewport_requests_enabled(self) -> bool:
        """Whether this controller still reads tiles FOR ITS OWN LAYERS."""
        return self._viewport_requests_enabled

    # ── S0-B: the engine owns the picture (docs/v17_step0_engine_plan.md §11.6) ──
    def _floor_may_run(self) -> bool:
        """A floor job may run now: no production run holds the GPU, and
        either this controller's layers are the picture or the engine is
        (the floor then only calibrates the gain)."""
        return not self._suspended and (self._viewport_requests_enabled
                                        or self._engine_owns_view)

    def set_engine_owns_view(self, owns: bool) -> bool:
        """The Rust engine draws the corrected picture (True), or this
        controller does again (False).

        True: floor jobs still run -- they calibrate the per-level display
        gain, delivered as `gains_ready` -- but nothing is drawn into this
        controller's layers. False hands the picture back and RESTORES it:
        the viewport supply is turned on and the live selection's floor is
        put back from the cache, or computed (codex S0-B review 1, P1-3).
        Returns True when the state changed."""
        owns = bool(owns)
        if owns == self._engine_owns_view:
            return False
        self._engine_owns_view = owns
        if owns or self._torn_down:
            return True
        self.set_viewport_requests_enabled(True)
        if self._wants_precise():
            self._ensure_corrected_floor()
        return True

    @property
    def engine_owns_view(self) -> bool:
        return self._engine_owns_view

    def current_gains(self):
        """`(ctx, [gain of level 0, 1, ...])` for the live selection: the
        display gain the picture divides its window by on each level (1 for
        an exact level, and for every level while no calibration matches
        the live selection)."""
        levels = int(getattr(self.provider, "num_levels", 1) or 1)
        live = self._current_floor_ctx(self._floor_level, self._floor_stride)
        # the context only when the table is the live selection's: a table of
        # another selection reads as "not calibrated" (codex S0-B code 2, P2-2)
        ctx = self._gain_ctx if (self._gain_ctx is not None and self._gain_ctx == live) else None
        return ctx, [float(self._display_gain_for_level(L)) for L in range(levels)]

    def set_viewport_requests_enabled(self, enabled: bool) -> bool:
        """Turn this controller's own camera-driven tile reads on or off.

        WHAT IT STOPS, and nothing else: the reads this controller issues to
        fill ITS OWN raw/marker/precise ImageItems -- the current level's
        visible batch, the level+1 raw underlay, the one-tile prefetch ring,
        the overlay's copies of those, the settled/precise batch and the
        corrected floor. Measured (G3.2b.4B2, real slide, real Step1 GPU
        mount): those are 73 % of everything read on a cold Patch and 79 %
        on a cold Tissue landing, and under the GPU layer not one of their
        pixels can reach the screen.

        WHAT IT LEAVES ALONE -- all of it, deliberately: the ViewBox and the
        camera, the mouse, `jump_to`, both motion and settle timers,
        `interaction_event`, `gesture_quiet`, `selection_context_changed`,
        `overview_prepared`, every camera/view-rect query the Tissue Preview
        reads, and anything a DIFFERENT consumer asks the shared scheduler
        for under its own generation. This is not `suspend_for_production`:
        nothing is locked, nothing is joined, no badge is shown and the
        scheduler is not drained.

        Turning it OFF cancels what this controller had queued under its own
        generations and nobody else's -- the tokens are `("raw", n)` /
        `("precise", n)` / the overlay's `("dapi_raw", n)`, namespaced per
        controller, so a consumer like `Step1GpuBinding` (whose tokens begin
        `"step1-gpu-binding"`) cannot be touched. Work already started is
        left to finish; its result simply starts no further round.

        Turning it ON re-issues for the CURRENT viewport exactly once, so a
        caller that hands the picture back does not need the user to move
        the camera first.

        Returns True when the state actually changed. Idempotent.
        """
        enabled = bool(enabled)
        if enabled == self._viewport_requests_enabled:
            return False
        self._viewport_requests_enabled = enabled
        if self._torn_down:
            return True
        if not enabled:
            # Only this controller's own generations, through the same
            # cancel path everything else here uses.
            self.scheduler.cancel_generation(self.view_generation)
            self.scheduler.cancel_generation(self._settled_generation)
            self._cancel_directional_prefetch()
            if self._overlay is not None:
                try:
                    self._overlay.cancel_inflight()
                except Exception:                           # noqa: BLE001
                    pass
            return True
        # Back on: exactly one re-issue for where the camera is now.
        if self._current_bbox is not None and not self._blocked_on_overview():
            self._issue_raw_requests()
        return True

    def _suspend_badge_text(self) -> str:
        if self._suspend_badge is not None:
            return self._suspend_badge
        return (f"Paused — background correction is running "
                f"({self._suspend_reason}). The view resumes when it finishes.")

    def suspend_for_production(self, reason: str, *,
                               drain_timeout_s: float = 10.0,
                               badge: Optional[str] = None) -> dict:
        """Give the GPU up to a production correction run WITHOUT tearing
        anything down.

        What stops: both timers; every generation this controller and its
        overlay issue under (raw, precise, directional prefetch, overlay),
        so queued work is dropped by the workers when they reach it; the
        floor thread, which is JOINED without a timeout -- this is the
        hand-off, and returning while a floor job is still on the GPU is
        the double use the hand-off exists to prevent; and the scheduler is
        waited out until idle (bounded by `drain_timeout_s`), so a compute
        worker mid-tile has finished before this returns. The camera is
        locked and the badge says why.

        What stays: the pools with their pixels, both caches, the provider
        and the scheduler threads (idle). Nothing here needs the GPU, and
        keeping it is what lets `resume_from_production` put the user back
        exactly where they were -- same pixels, same viewport -- with a
        re-issue for the current viewport instead of a rebuild, a
        synchronous overview read and a fresh floor computation.

        Guards elsewhere hold the promise for as long as this lasts:
        `_issue_raw_requests` issues nothing (it is the single entry for
        raw, precise and prefetch), `_start_floor_job` defers, the overlay's
        `sync` returns, and the badge handler keeps the notice up.

        Idempotent. Returns timings for the log.
        """
        timings = {}
        if not self._begin_suspend(reason, badge):
            return timings

        t0 = time.perf_counter()
        for t in self._floor_threads:
            if t.is_alive():
                t.join()
        timings["floor_join_ms"] = (time.perf_counter() - t0) * 1000.0

        # Producers are stopped above, so "reached idle" here means the
        # scheduler has nothing running and nothing queued that will run.
        t0 = time.perf_counter()
        notify = getattr(self.scheduler, "notify_when_idle", None)
        if notify is not None:
            done = threading.Event()
            notify(done.set)
            timings["scheduler_drained"] = done.wait(drain_timeout_s)
        timings["scheduler_drain_ms"] = (time.perf_counter() - t0) * 1000.0

        self.view.view_box.setMouseEnabled(False, False)
        self.view.set_status_text(self._suspend_badge_text())
        return timings

    def _begin_suspend(self, reason, badge) -> bool:
        """The non-waiting half of a suspend: mark it, stop every producer
        and cancel what is queued. False when there is nothing to do."""
        if self._torn_down or self._suspended:
            return False
        self._suspended = True
        self._suspend_reason = reason
        # A production run is not the only reason to pause any more: the
        # compare strip pauses the full image (and the full image pauses the
        # strip) for exactly the same "keep the pools, stop the GPU work"
        # reason. `badge` lets such a pause say something true instead of
        # claiming a correction run is going.
        self._suspend_badge = badge
        self._settle_timer.stop()
        self._motion_timer.stop()

        self.scheduler.cancel_generation(self.view_generation)
        self.scheduler.cancel_generation(self._settled_generation)
        self._cancel_directional_prefetch()
        if self._overlay is not None:
            self._overlay.cancel_inflight()
        return True

    def begin_suspend_for_production(self, reason: str, *,
                                     badge: Optional[str] = None,
                                     cancelled=None):
        """`suspend_for_production` WITHOUT blocking the caller (block CS P2,
        Step0 Save only; every other caller keeps the synchronous one).

        The producers stop and the camera locks now, on the calling (GUI)
        thread; a waiter thread then joins the floor thread(s) and waits for
        the scheduler to REACH idle -- with no timeout, because a preview
        computation still running is never a reason to start. Returns a
        `threading.Event` set when the hand-off is complete (already set
        when there was nothing to suspend), and a dict the waiter fills with
        the timings. `cancelled()` -- optional -- lets the waiter give up
        (the event is then left unset)."""
        done = threading.Event()
        timings = {}
        if self._torn_down:
            done.set()
            return done, timings
        # Already suspended (e.g. by an earlier synchronous hand-off whose
        # drain timed out) says the producers are stopped, NOT that their
        # work has finished: the same waits below still apply.
        if self._begin_suspend(reason, badge):
            self.view.view_box.setMouseEnabled(False, False)
            self.view.set_status_text(self._suspend_badge_text())
        floors = list(self._floor_threads)
        notify = getattr(self.scheduler, "notify_when_idle", None)
        stop = cancelled or (lambda: False)

        def wait():
            t0 = time.perf_counter()
            for t in floors:
                while t.is_alive():
                    if stop():
                        return
                    t.join(0.05)
            timings["floor_join_ms"] = (time.perf_counter() - t0) * 1000.0
            t0 = time.perf_counter()
            if notify is not None:
                idle = threading.Event()
                notify(idle.set)
                # (a scheduler shut down meanwhile never calls back: the
                # caller's `cancelled` ends this wait)
                while not idle.wait(0.05):
                    if stop():
                        return
            timings["scheduler_drain_ms"] = (time.perf_counter() - t0) * 1000.0
            done.set()

        threading.Thread(target=wait, daemon=True,
                         name="explore-production-handoff").start()
        return done, timings

    def resume_from_production(self) -> None:
        """The production run is over: unlock the camera, start the floor
        job that was deferred (if any) and re-issue for the CURRENT
        viewport. Tiles already pooled are not requested again, so with an
        unchanged viewport this paints nothing new -- the user sees the same
        image they saw before, and can move it again. Idempotent."""
        if self._torn_down or not self._suspended:
            return
        self._suspended = False
        self._suspend_reason = None
        self._suspend_badge = None
        self.view.view_box.setMouseEnabled(True, True)

        start_floor = self._floor_pending and not self._floor_job_running
        # owed while suspended, but already in the (shared) cache: the full
        # image's own preparation, or the strip's, computed it
        restored = start_floor and self._restore_cached_floor(self._floor_gen)
        start_floor = start_floor and not restored
        preparing = self._wants_precise() and (start_floor or self._floor_job_running)
        self._badge_preparing = bool(preparing)
        self._refresh_badge(force=True)
        if start_floor:
            self._floor_pending = False
            self._start_floor_job(self._floor_gen)
        elif restored:
            # after the badge: a background preparation is not the
            # selection's own, so it never shows "preparing" (codex r3 P3)
            self._start_next_floor_job()

        if self._current_bbox is not None and not self._blocked_on_overview():
            self._issue_raw_requests()

    def _ensure_corrected_floor(self):
        """(Re)request the corrected floor for the current selection.
        Called whenever `_wants_precise()` is true from `set_selection()`
        and from `load_overview()` (if a method is already set).
        Immediately hides the floor and marks it not-ready (module
        docstring: never show a stale-context floor).

        At most one floor computation runs at a time
        (`_floor_job_running`); a request that arrives while one is in
        flight is coalesced into a single pending flag rather than
        starting a second worker thread -- the in-flight job's result gets
        dropped as stale on arrival (its `_floor_gen` token no longer
        matches), and `_handle_floor_result` starts the pending job then,
        always against whatever selection is CURRENT at that point."""
        self._floor_gen += 1
        gen = self._floor_gen
        self._floor_ready = False
        self.view.corrected_floor_item.setVisible(False)
        self.floor_preparing_changed.emit(True)
        self._update_layer_visibility()

        if self._overview_arr is None:
            # `_display_lo/_display_hi` are fixed by `load_overview()`.
            # Quantizing a floor before that would bake in the placeholder
            # (0.0, 1.0) range and paint a saturated-white floor over the
            # whole slide. `load_overview()` re-enters here once the levels
            # are set, so deferring is safe -- and `floor_preparing_changed`
            # has already been emitted True, which is honest: the floor IS
            # pending.
            return

        if self._restore_cached_floor(gen):
            return
        if self._floor_job_running:
            self._floor_pending = True
            return
        self._start_floor_job(gen)

    def _floor_cache_key(self):
        """The identity a cached floor is filed under: the selection's own
        context plus the level and stride it was computed at."""
        floor_level, stride = self._pick_floor_level_and_stride()
        ctx = self._current_floor_ctx(floor_level, stride)
        if ctx is None:
            return None, floor_level, stride
        return (ctx, int(floor_level), int(stride)), floor_level, stride

    # ── preparing a floor the user has NOT selected (public) ─────────────

    def has_cached_floor(self, channel, method, params=()) -> bool:
        """Is the floor for this exact selection already in the cache?

        Asked of the SAME key the foreground will use
        (`_floor_ctx_for` + `_pick_floor_level_and_stride`), so a True here
        means the user's next flip to it installs from memory.
        """
        if self._torn_down or method is None:
            return False
        floor_level, stride = self._pick_floor_level_and_stride()
        ctx = self._floor_ctx_for(channel, method, params, floor_level, stride)
        if ctx is None:
            return False
        return (ctx, int(floor_level), int(stride)) in self._floor_cache

    def prepare_floor_async(self, channel, method, params=()) -> bool:
        """Compute a floor for a selection that is NOT on screen, and only
        put it in the cache.

        Nothing visible moves: the live selection, `_floor_ctx`,
        `_floor_ready`, the gain table and every ImageItem are left exactly
        as they are. When the user later flips to this method, the existing
        `_restore_cached_floor()` installs it -- this only means it is
        already there.

        Returns True when a job was started or one is already in flight for
        it, False when it is already cached, refused, or not applicable.
        Never calls `set_selection()`: that would change the real product
        state and the picture.
        """
        if (self._torn_down or method is None or not self._floor_may_run()):
            return False
        floor_level, stride = self._pick_floor_level_and_stride()
        ctx = self._floor_ctx_for(channel, method, params, floor_level, stride)
        if ctx is None:
            return False
        if (ctx, int(floor_level), int(stride)) in self._floor_cache:
            return False
        request = _FloorRequest(
            generation=self._floor_gen, channel=str(channel), method=method,
            base_params=tuple(params or ()), floor_level=int(floor_level),
            stride=int(stride), ctx=ctx, foreground=False)
        if self._floor_job_running:
            # ONE JOB AT A TIME, and one waiting value -- a newer background
            # request simply replaces the older one rather than queueing.
            if (self._floor_background_request is not None
                    and self._floor_background_request.ctx == ctx):
                return True
            self._floor_background_request = request
            return True
        self._run_floor_job(request)
        return True

    def _remember_floor(self, ctx, floor_level, stride, gray, gains):
        key = (ctx, int(floor_level), int(stride))
        cache = self._floor_cache
        if key in cache:
            del cache[key]
        cache[key] = (gray, dict(gains or {}))
        while len(cache) > self._floor_cache_limit:
            cache.popitem(last=False)

    def _restore_cached_floor(self, gen: int):
        """Put back a floor this selection already has. GUI thread, no job.

        Same guards as a computed one: it is installed only if it is still
        what the live selection asks for, and it carries its own gain table,
        so a restored floor is quantised exactly as the computed one was.
        """
        key, floor_level, stride = self._floor_cache_key()
        if key is None or self._suspended:
            return False
        found = self._floor_cache.get(key)
        if found is None:
            return False
        gray, gains = found
        if gen != self._floor_gen:
            return False
        self._floor_cache.move_to_end(key)
        # NOTHING IS OWED ANY MORE. A request that arrived while an older job
        # was running left `_floor_pending` set, and `_handle_floor_result`
        # starts a job for whatever is CURRENT when the old one lands -- so a
        # fast Original/TopHat/cuCIM round trip could hand back a cached
        # floor and then recompute that very selection a moment later. The
        # selection now HAS its floor; there is nothing left to compute for
        # it.
        self._floor_pending = False
        ctx = key[0]
        self._floor_level = floor_level
        self._floor_stride = stride
        self.stats["floor_level"] = floor_level
        self.stats["floor_stride"] = stride
        self.stats["floor_cache_hits"] = self.stats.get("floor_cache_hits",
                                                        0) + 1
        self._level_gain = dict(gains)
        self._gain_ctx = ctx if gains else None
        if self._engine_owns_view:
            # S0-B: the gains only -- the engine draws the picture; the
            # floor stays in the cache for a fallback (`set_engine_owns_view`)
            self._floor_ctx = ctx
            self.floor_preparing_changed.emit(False)
            self.gains_ready.emit(*self.current_gains())
            return True
        ds_y, ds_x = self._downsample_yx(floor_level)
        ds_y, ds_x = ds_y * stride, ds_x * stride
        h, w = gray.shape
        self.view.corrected_floor_item.setImage(
            gray, autoLevels=False, levels=self._corrected_levels(floor_level))
        self.view.corrected_floor_item.setLookupTable(
            None if (self._tint is None and self._gamma == 1.0)
            else build_display_lut(self._tint, self._gamma))
        self.view.corrected_floor_item.setRect(
            ExploreView.world_rect(0, 0, h, w, ds_y, ds_x))
        self._floor_ready = True
        self._floor_ctx = ctx
        self._precise_pool.set_levels_for_level(self._corrected_levels_fn())
        self.floor_ready_changed.emit(True)
        self.floor_preparing_changed.emit(False)
        self._update_layer_visibility()
        return True

    def _start_floor_job(self, gen: int):
        """Read the floor array (GUI thread; reuses `_overview_arr` when
        levels match) and dispatch `compute.correct_array` on a worker
        thread. Exactly one such job is ever in flight (enforced by
        `_ensure_corrected_floor`/`_handle_floor_result`)."""
        if not self._floor_may_run():
            # A production run holds the GPU, or this controller's own
            # layers are not the picture. Deferred, not dropped:
            # `resume_from_production` / `set_viewport_requests_enabled(True)`
            # start the pending job against whatever selection is current
            # then.
            self._floor_pending = True
            return
        floor_level, stride = self._pick_floor_level_and_stride()
        self._floor_level = floor_level
        self._floor_stride = stride
        self.stats["floor_level"] = floor_level
        self.stats["floor_stride"] = stride
        self._run_floor_job(_FloorRequest(
            generation=gen, channel=self.channel, method=self.method,
            base_params=tuple(self.params or ()), floor_level=int(floor_level),
            stride=int(stride),
            ctx=self._current_floor_ctx(floor_level, stride),
            foreground=True))

    def _run_floor_job(self, request):
        """Run ONE frozen floor request on the existing single worker.

        Identical arithmetic for both kinds -- the only difference is what
        `_handle_floor_result` is allowed to do with what comes back.
        """
        self._floor_job_running = True
        gen = request.generation
        floor_level = request.floor_level
        stride = request.stride
        ctx = request.ctx

        # Reuse the already-resident overview array when the floor lands on
        # the same level (the common case -- both pickers land on the
        # coarsest level above their min-dimension threshold). Otherwise the
        # read happens on the WORKER thread below: a whole-level
        # `read_region` is blocking I/O and must never run on the GUI
        # thread. The provider hands out per-thread persistent handles, so
        # reading from the worker is safe.
        # Reuse the resident overview ONLY when it is the same level AND
        # holds pixels for the live (source, channel). Without the identity
        # test a channel switch fed the OLD channel's pixels into this
        # correction and then registered the result under the NEW channel's
        # context -- pixels from one channel, identity claiming another.
        # When it does not match, `work()` reads the level itself, on the
        # worker thread.
        # The overview is per (source, channel) and carries no method, so
        # it is reusable for a BACKGROUND request for the other method of
        # the same channel -- but only when it really is that channel's.
        overview_arr = None
        if (floor_level == getattr(self, "_overview_level", None)
                and self._overview_matches_selection()
                and request.channel == self.channel):
            overview_arr = self._overview_arr

        method = request.method
        eff_params = ctx[3]
        param = int(eff_params[0]) if eff_params else 0
        compute = self.compute
        provider = self.provider
        channel = request.channel
        k = stride
        base_params = request.base_params
        # Same hazard, second site: the gain calibration picks its
        # tissue-dense sampling windows by block means over this array. Fed
        # a stale channel's overview it would choose windows by the WRONG
        # channel's intensity distribution and calibrate the whole per-level
        # gain table against it. None here means "no usable overview" and
        # the calibration falls back to reading what it needs.
        cal_overview_arr = (self._overview_arr
                            if (self._overview_matches_selection()
                                and request.channel == self.channel)
                            else None)
        cal_overview_level = getattr(self, "_overview_level", floor_level)

        saved = (self._saved_for(channel, method, base_params)
                 if ctx is not None and len(ctx) > 4 else None)

        def work():
            try:
                if saved is not None:
                    # the saved product on the floor's grid: what the box
                    # downsample of this level would cover, block-averaged
                    h, w = provider.level_shape(floor_level)
                    s_total = correction_plan.stride_of(
                        provider.level_downsample(floor_level)) * k
                    result_arr = saved.tile((0, h // k, 0, w // k), s_total)
                else:
                    arr_in = overview_arr
                    if arr_in is None:
                        h, w = provider.level_shape(floor_level)
                        arr_in, _off = provider.read_region(channel, floor_level, 0, h, 0, w)
                        arr_in = arr_in.astype(np.float32, copy=False)
                    arr_in = _box_downsample(arr_in, k)
                    result_arr = compute.correct_array(arr_in, method, param)
                error = None
            except Exception as exc:  # noqa: BLE001 -- reported via signal, never raised on worker thread
                result_arr = None
                error = exc

            # Calibration (module docstring "Per-level display gain for
            # CORRECTED pixels"): folded into this same floor job/thread --
            # no second thread, no second single-flight mechanism. A
            # calibration failure must never cost the user their floor, so
            # it is caught independently of the floor computation above.
            gains: Dict[int, float] = {}
            gain_error = None
            try:
                if saved is None:   # nothing approximate to brighten
                    gains = self._calibrate_level_gains(
                        provider, compute, channel, method, base_params,
                        cal_overview_arr, cal_overview_level)
            except Exception as exc:  # noqa: BLE001 -- reported via signal
                gains = {}
                gain_error = exc

            self._floor_delivered.emit(
                (gen, ctx, floor_level, stride, result_arr, error, gains,
                 gain_error, request))

        t = threading.Thread(target=work, daemon=True, name="explore-floor-compute")
        # Drop already-finished threads so a long session with many
        # selection changes does not retain one dead Thread per change.
        self._floor_threads = [x for x in self._floor_threads if x.is_alive()]
        self._floor_threads.append(t)
        t.start()

    def _handle_floor_result(self, payload):
        """GUI-side delivery guard (module docstring), same discipline as
        `_handle_precise_result`: drop the result if its generation token
        no longer matches the live `_floor_gen`, or if the selection
        context has since changed. Then, if a newer request was coalesced
        in while this job ran, start it -- never two jobs in flight."""
        # THE REQUEST IS OPTIONAL, and its absence means FOREGROUND. The
        # payload grew a ninth element when background preparation was
        # added; callers that still deliver the historical eight (the
        # controller's own gates drive this slot directly) keep meaning
        # exactly what they always meant.
        gen, ctx, floor_level, stride, result_arr, error, gains, gain_error = \
            payload[:8]
        request = payload[8] if len(payload) > 8 else None
        foreground = request is None or request.foreground
        self._floor_job_running = False
        if self._torn_down:
            # NOTHING IS WRITTEN BACK after teardown, cached or not: the
            # cache may belong to somebody who is still using it.
            self._floor_pending = False
            self._floor_background_request = None
            return

        if not foreground:
            # A BACKGROUND PREPARATION. It may put its result in the cache
            # under its OWN key and do nothing else -- the live selection,
            # the gain table, `_floor_ctx`, `_floor_ready` and every
            # ImageItem are somebody else's business. A selection change
            # while it ran therefore costs nothing: the answer is still the
            # right answer for the key it was asked under.
            if error is None and result_arr is not None:
                self._remember_floor(
                    ctx, floor_level, stride,
                    np.asarray(result_arr, dtype=np.float32), gains)
                self.stats["floor_background_prepared"] = self.stats.get(
                    "floor_background_prepared", 0) + 1
            else:
                self.stats["floor_background_failed"] = self.stats.get(
                    "floor_background_failed", 0) + 1
            # THE FOREGROUND STILL GOES FIRST -- the same rule, and the same
            # two lines, the foreground branch below already runs. A user who
            # changes to a selection whose floor is NOT cached while a
            # background preparation is running has `_floor_pending` set by
            # `_ensure_corrected_floor` (the one-job-at-a-time rule). Serving
            # `_start_next_floor_job()` here instead put the NEXT background
            # preparation ahead of the floor the user is waiting for -- and
            # left the owed foreground job unstarted altogether, since
            # nothing else consumes `_floor_pending`.
            if self._floor_pending:
                self._floor_pending = False
                if self._restore_cached_floor(self._floor_gen):
                    self._start_next_floor_job()
                else:
                    self._start_floor_job(self._floor_gen)
            else:
                self._start_next_floor_job()
            return

        current = gen == self._floor_gen and ctx == self._current_floor_ctx(floor_level, stride)
        accepted = False
        if current:
            if gain_error is not None:
                self.stats["gain_calibration_failed"] += 1
                gains = {}
            # Install the gain table under the same context guard as the
            # floor -- independent of whether the floor computation itself
            # succeeded (module docstring: "a failed calibration must not
            # cost the user their floor", and symmetrically a failed floor
            # must not cost the user a successful calibration).
            self._level_gain = gains
            self._gain_ctx = ctx if gains else None
            if error is not None or result_arr is None:
                self.stats["floor_compute_failed"] += 1
            elif self._engine_owns_view:
                # S0-B: cached for a fallback, drawn by nobody; the gains
                # go to the engine below
                self._floor_level = floor_level
                self._floor_stride = stride
                self._floor_ctx = ctx
                self._remember_floor(ctx, floor_level, stride,
                                     np.asarray(result_arr, dtype=np.float32), gains)
            else:
                # NOTE (module docstring): when stride > 1 the floor's
                # effective downsample exceeds its level's, so
                # gain[floor_level] slightly under-corrects the floor
                # specifically -- accepted, and inactive on the real data
                # (stride is 1 there).
                gray = np.asarray(result_arr, dtype=np.float32)   # raw corrected values
                ds_y, ds_x = self._downsample_yx(floor_level)
                ds_y, ds_x = ds_y * stride, ds_x * stride
                h, w = result_arr.shape
                rect = ExploreView.world_rect(0, 0, h, w, ds_y, ds_x)
                self.view.corrected_floor_item.setImage(
                    gray, autoLevels=False, levels=self._corrected_levels(floor_level))
                self.view.corrected_floor_item.setLookupTable(
                    None if (self._tint is None and self._gamma == 1.0)
                    else build_display_lut(self._tint, self._gamma))
                self.view.corrected_floor_item.setRect(rect)
                self._floor_ready = True
                self._floor_ctx = ctx
                self._remember_floor(ctx, floor_level, stride, gray, gains)
                accepted = True
        self.stats["level_display_gain"] = dict(self._level_gain)
        self.stats["gain_calibrated"] = bool(self._level_gain)
        if current and self._engine_owns_view:
            self.gains_ready.emit(*self.current_gains())
        if current:
            # The gain table changed: the precise pool's levels closure holds
            # the previous table by value, so hand it the new one.
            self._precise_pool.set_levels_for_level(self._corrected_levels_fn())
        self.floor_ready_changed.emit(accepted)

        if self._floor_pending:
            self._floor_pending = False
            if self._restore_cached_floor(self._floor_gen):
                self._start_next_floor_job()
            else:
                self._start_floor_job(self._floor_gen)
        else:
            self.floor_preparing_changed.emit(False)
            self._start_next_floor_job()

        self._update_layer_visibility()

    def _start_next_floor_job(self):
        """Let a waiting BACKGROUND preparation run, if one still wants to.

        The foreground always goes first: this is only ever reached once no
        foreground job is running and none is owed. A request whose answer
        has arrived in the meantime, or whose controller has gone, is
        dropped rather than run.
        """
        request = self._floor_background_request
        self._floor_background_request = None
        if request is None or self._torn_down or self._floor_job_running:
            return
        if not self._floor_may_run():
            return
        key = (request.ctx, request.floor_level, request.stride)
        if key in self._floor_cache:
            return
        self._run_floor_job(request)

    def _downsample_yx(self, level: int) -> Tuple[float, float]:
        """(ds_y, ds_x) for `level`, using the provider's unrounded
        per-axis API when available, else falling back to the single
        rounded factor (for minimal fakes in older tests)."""
        fn = getattr(self.provider, "level_downsample_yx", None)
        if fn is not None:
            return fn(level)
        ds = self.provider.level_downsample(level)
        return ds, ds

    @staticmethod
    def _compute_display_levels(arr: np.ndarray) -> Tuple[float, float]:
        """The SEED of a channel's display mapping: the QuPath-style
        automatic window over the level's tissue pixels (zeros excluded),
        the same rule the compare panels seed with (core/display_mapping.py).
        A host that owns the mapping overrides it via `set_display_mapping`."""
        return seed_display_range(arr)

    def set_display_levels(self, lo: float, hi: float):
        """Compatibility alias for `set_display_mapping(lo, hi)`. Since the
        pools hold raw values, this now reaches every pooled tile at once."""
        self.set_display_mapping(lo, hi)

    # ── level selection ───────────────────────────────────────────────────

    def _pick_display_level_with_hysteresis(self, screen_px_per_world_px: float) -> int:
        if self.level_policy == planning.LEVEL_POLICY_NEAREST_LOG:
            downsamples = [self.provider.level_downsample(level)
                           for level in range(self.provider.num_levels)]
            return planning.apply_level_hysteresis_log(
                ideal_level=planning.pick_display_level_nearest(
                    downsamples, screen_px_per_world_px),
                current_level=self.level, downsamples=downsamples,
                screen_px_per_world_px=screen_px_per_world_px)
        return planning.apply_level_hysteresis(
            ideal_level=self._pick_display_level(screen_px_per_world_px),
            current_level=self.level,
            current_downsample=self.provider.level_downsample(self.level),
            screen_px_per_world_px=screen_px_per_world_px,
            threshold=self.LEVEL_HYSTERESIS)

    def _pick_display_level(self, screen_px_per_world_px: float) -> int:
        """Nearest-below choice: for a given zoom (screen pixels per WORLD
        pixel), the ideal pyramid level has downsample ~= 1 /
        screen_px_per_world_px. Picks the level whose downsample is the
        largest one that does not exceed that ideal ratio, falling back to
        the finest level if none qualifies, and the coarsest if the ideal
        ratio is smaller than every available downsample."""
        downsamples = [self.provider.level_downsample(level)
                       for level in range(self.provider.num_levels)]
        return planning.pick_display_level(downsamples, screen_px_per_world_px)

    # ── viewport / range-change handling ─────────────────────────────────

    def _on_range_changed(self, *_args):
        """Runs on EVERY sigRangeChanged (no debounce here -- module
        docstring "Camera contract"). Cheap-only work: recompute the wanted
        tile set + z-order/visibility bookkeeping and run the prune check.
        Actual scheduler request issuing is what's debounced (below)."""
        t0 = time.perf_counter() if self.probe else None

        vb = self.view.view_box
        (x0, x1), (y0, y1) = vb.viewRange()
        screen_w = max(1, vb.width())
        world_w = max(1e-9, x1 - x0)
        screen_px_per_world_px = screen_w / world_w
        new_level = self._pick_display_level_with_hysteresis(screen_px_per_world_px)

        # Directional prefetch (module docstring): viewport centre in
        # level-0 WORLD coordinates, tracked on every range event (the
        # motion-timer tick reads this to compute per-tick displacement).
        self._viewport_center_l0 = ((x0 + x1) / 2.0, (y0 + y1) / 2.0)

        h0, w0 = self.provider.level_shape(0)
        bbox_l0 = planning.clamp_viewport_to_level0(y0, x0, y1, x1, h0, w0)
        self._current_bbox = bbox_l0

        old_level = self.level
        self.level = new_level
        if new_level != old_level:
            # Directional prefetch (module docstring): a display-level
            # change makes every pending candidate's level/effective-params
            # stale -- cancel rather than let it compute against the old
            # level.
            self._cancel_directional_prefetch()
        ds = self.provider.level_downsample(self.level)
        # `_viewport_shrinking` is the cheap zoom-direction signal for the
        # fallback look-ahead ring (see `_issue_settled_request`);
        # `_viewport_zooming` disqualifies the tick from directional
        # prefetch, which is pan-only.
        world_area = max(0.0, (x1 - x0)) * max(0.0, (y1 - y0))
        self._viewport_shrinking, self._viewport_zooming = (
            planning.classify_zoom(self._prev_world_area, world_area))
        self._prev_world_area = world_area

        prev_visible = self._visible_tiles
        prev_level = getattr(self, "_prev_level_for_serve", None)
        self._visible_tiles = planning.visible_tiles_for_viewport(
            bbox_l0, ds, self.grid.tile_size)
        # Serve a newly-visible tile IMMEDIATELY when its corrected result
        # is already in the cache, instead of waiting for the next 30ms
        # motion tick to issue the request (module docstring "Serving
        # prefetched tiles without tick latency"). `TileScheduler.request`
        # returns a cache hit synchronously, so this is a dict lookup plus
        # a queued signal per newly-exposed tile -- typically one tile
        # column, about four -- which keeps this handler cheap.
        #
        # Without it the directional prefetch could not show up in the
        # metric at all: every configuration measured coarser-fallback p95
        # pinned at exactly 20.0% (4 of 20 visible tiles, i.e. one full
        # column), because the leading column was computed and cached in
        # time but not BLITTED until the next tick. Prefetch alone moved
        # mean coarser fallback 14.6% -> 11.4%; with this, the same
        # prefetch reaches 1.6%.
        # A level switch is exactly when EVERY visible tile is new, and the
        # previous visible set is in a different level's tile coordinates,
        # so it is not comparable -- treat the whole set as newly exposed.
        # An earlier revision guarded this whole block with
        # `prev_level == self.level`, which switched the fast path off at
        # precisely the moment it is most useful: measured, coverage of the
        # new level was 0.0% at the instant of a switch even for tiles
        # already computed and resident in the corrected cache.
        if self._wants_precise() and not self._blocked_on_overview():
            level_switched = prev_level is not None and prev_level != self.level
            newly = (set(self._visible_tiles) if level_switched
                     else self._visible_tiles - prev_visible)
            if newly:
                # A zoom-out USED to try to build the new level's tiles
                # locally here, by downsampling the level that was just
                # current (module docstring "No synthesized coarse
                # fallback"). It does not any more: the result was not the
                # same pixels a computed tile of this level produces, and
                # it was pooled under a key indistinguishable from a
                # computed one, so the real tile was never requested and
                # the mismatch was permanent. What remains is the plain
                # cache-serve path: a tile whose CORRECTED result is
                # already in the cache is blitted immediately; everything
                # else is requested by `_issue_settled_request` and shows
                # the coarser fallback until it actually arrives.
                cache = getattr(self.scheduler, "corrected_cache", None)
                if cache is not None and self._viewport_requests_enabled:
                    gen = self._settled_generation
                    for tx, ty in newly:
                        k = self._make_correction_key(tx, ty)
                        if cache.get(k) is not None:
                            self.scheduler.request(
                                TileRequest(key=k, generation=gen, priority=0),
                                self._on_precise_cache_hit)
        self._prev_level_for_serve = self.level
        self._update_layer_visibility()
        # Mount point 1 (module docstring "RawOverlayLayer"): `self.level`,
        # `self._current_bbox` and `self._visible_tiles` are all settled for
        # this frame, so the overlay's per-level visibility can be brought
        # in line IMMEDIATELY -- before its new tiles are even asked for.
        # Without this, a level change would leave the previous level's
        # overlay tiles on screen, and under additive composition they would
        # ADD to the incoming ones rather than being covered by them.
        if self._overlay is not None:
            self._overlay.apply_visibility(self.level)

        viewport_rect = QRectF(x0, y0, x1 - x0, y1 - y0)
        margin_world = self.grid.tile_size * ds * PRUNE_MARGIN_TILES
        keep = {(self.level, tx, ty) for tx, ty in self._visible_tiles}
        # The raw level+1 UNDERLAY must survive a level switch (module
        # docstring "Raw level+1 underlay"): its whole point is to be there
        # already when the target level is not. `TileItemPool.prune`
        # already spares anything intersecting the viewport plus margin, so
        # this is the explicit statement of the same intent rather than a
        # new rule -- and it is recomputed from the LIVE viewport every
        # range event, so an underlay tile that leaves the view stops being
        # kept and prunes on the existing margin like everything else.
        underlay_level, underlay_tiles = self._raw_underlay_tiles_for_view()
        keep_raw = keep if underlay_level is None else keep | {
            (underlay_level, tx, ty) for tx, ty in underlay_tiles}
        self._raw_pool.prune(self.level, viewport_rect, margin_world, keep_raw)
        self._precise_pool.prune(self.level, viewport_rect, margin_world, keep)
        self.stats["items_created"] = self._raw_pool.items_created + self._precise_pool.items_created
        self.stats["items_pruned"] = self._raw_pool.items_pruned + self._precise_pool.items_pruned

        # PAN vs ZOOM is decided here, where the viewport geometry that
        # distinguishes them is already computed, and handed to consumers
        # explicitly rather than left to be guessed from displacement.
        # Suppressed while `jump_to` is driving the camera: the contract is
        # that the source is EXPLICIT, and a jump would otherwise announce
        # itself twice -- once as PAN/ZOOM from `setRange`, then again as
        # NAVIGATOR_JUMP -- advancing the epoch twice and making a consumer
        # cancel and restart for no reason.
        if not self._jumping:
            self._emit_interaction("ZOOM" if self._viewport_zooming else "PAN")

        # Debounced: ISSUING requests (both raw and precise, from
        # `_issue_raw_requests`) waits for motion to settle for MOTION_MS
        # (module docstring "Camera contract"). `_settle_timer` is also
        # (re)started here but no longer gates any interactive request --
        # it is a future-refinement hook only (see `_on_settle`).
        # THROTTLE, not debounce: restarting the timer on every range event
        # means it never fires at all while the camera keeps moving (events
        # arrive faster than MOTION_MS), which is the same class of bug as
        # the settle gate this replaced -- a continuous drag would still
        # compute nothing. Leaving an already-running timer alone makes it
        # fire every MOTION_MS *during* motion instead.
        if not self._motion_timer.isActive():
            self._motion_timer.start(self.MOTION_MS)
        self._settle_timer.start(self.settle_ms)

        if self.probe and t0 is not None:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.timings["range_handler_ms"].append(dt_ms)
            self.timings["frame_events"].append((time.perf_counter(), dt_ms))

    def _issue_raw_requests(self):
        """The 30ms motion-timer callback (module docstring "Camera
        contract") -- the single place both layers' requests are issued
        from. Cancels the previous raw generation and issues center-out
        requests for the current wanted set's cache misses, then does the
        same for the precise (corrected) layer via `_issue_settled_request`
        (missing-tiles-only; a no-op when no method is selected). Despite
        the name (kept for the timer connection / existing call sites),
        this is no longer raw-only."""
        t0 = time.perf_counter() if self.probe else None

        if (self._blocked_on_overview() or self._suspended
                or not self._viewport_requests_enabled):
            return

        self.scheduler.cancel_generation(self.view_generation)
        self._raw_gen_n += 1
        self.view_generation = self._gen_token("raw", self._raw_gen_n)

        bbox_l0 = self._current_bbox
        if bbox_l0 is None:
            return
        ds = self.provider.level_downsample(self.level)
        bbox_level = planning.bbox_to_level(bbox_l0, ds)
        visible = self._visible_tiles

        if self.probe:
            self._raw_probe_batch = {
                "start": time.perf_counter(), "visible": set(visible),
                "first": False, "full": False,
            }

        gen = self.view_generation

        # ── (0) RAW level+1 UNDERLAY, issued FIRST (module docstring "Raw
        # level+1 underlay"). One coarser pyramid level covering the SAME
        # viewport: a quarter of the tiles, each a plain pyramid read, so
        # the whole view has correct-intensity pixels after one round of
        # raw I/O instead of jumping straight from the overview to full
        # detail. Kept pooled and visible under the target level by the
        # existing coarser-fallback rules; pruned only once out of view. ──
        self._issue_raw_underlay(gen)

        # ONE centre-out ordering, computed here and reused by the overlay
        # (module docstring "RawOverlayLayer"): two copies of this sort is
        # how the two channels would end up fetching in different orders.
        ordered = self._visible_tiles_center_out()
        missing = [coord for coord in ordered
                   if self._raw_pool.get(self.level, *coord) is None]
        for i, (tx, ty) in enumerate(missing):
            key = self._make_raw_key(tx, ty)
            req = TileRequest(key=key, generation=gen,
                              priority=RAW_CURRENT_BASE_PRIORITY + i)
            self.scheduler.request(req, self._on_raw_result)

        # Mount point 2 (module docstring "RawOverlayLayer"): AFTER the
        # marker batch is submitted, and handed the SAME ordered sequence
        # the marker just filtered its own missing set out of -- the overlay
        # runs no request planning and no ordering of its own.
        if self._overlay is not None:
            self._overlay.sync(self.level, ordered)

        # Raw prefetch ring (module docstring): after every visible tile of
        # both layers has been asked for, the band around the viewport.
        self._issue_raw_prefetch_ring(bbox_level, visible, gen)

        self._maybe_exit_provisional()

        if self.probe and t0 is not None:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.timings["request_issue_ms"].append(dt_ms)
            self.timings["frame_events"].append((time.perf_counter(), dt_ms))

        self._issue_settled_request()

        # Directional prefetch (module docstring): issued LAST, after the
        # visible raw batch, the intermediate-fallback urgent batch, the
        # current-level precise batch, and the fallback ring -- its
        # priority base sits above all of them regardless of order, but
        # issuing last keeps this call site's ordering self-documenting.
        self._issue_directional_prefetch()

    def _raw_layer_visible(self) -> bool:
        """Whether the raw layer can currently reach the screen at all --
        the same expression `_update_layer_visibility` computes for
        `raw_on`, kept in one place so the underlay issuing path and the
        visibility policy can never disagree. False exactly when a
        correction method is selected AND its corrected floor is ready, at
        which point the whole raw layer is forced invisible (module
        docstring "corrected floor")."""
        wants = self._wants_precise()
        if not wants:
            return True
        floor_ctx = self._current_floor_ctx(self._floor_level, self._floor_stride)
        floor_ok = self._floor_ready and self._floor_ctx == floor_ctx
        return not floor_ok

    def _raw_underlay_tiles_for_view(self):
        """`(level, {(tx, ty), ...})` for the raw level+1 underlay covering
        the current viewport, or `(None, set())` when there is no coarser
        level or no viewport yet."""
        if self._current_bbox is None:
            return None, set()
        level = self.level + 1
        if level >= self.provider.num_levels:
            return None, set()
        ds = self.provider.level_downsample(level)
        bbox_level = planning.bbox_to_level(self._current_bbox, ds)
        return level, tiles_covering(bbox_level, self.grid.tile_size)

    def _issue_raw_underlay(self, gen):
        """Request the RAW pyramid at `self.level + 1` over the current
        viewport, ahead of everything else in this tick (module docstring
        "Raw level+1 underlay").

        Skipped when the raw layer cannot be seen at all -- i.e. a
        correction method is selected and its corrected floor is ready, so
        `_update_layer_visibility` forces the whole raw layer invisible.
        Issuing there would be pure waste: a corrected tile stages its halo
        from its OWN level's raw, never level+1, so these reads would not
        even warm anything the corrected path uses.

        The tile set is recorded on the controller for the delivery-side
        membership test, exactly as the intermediate CORRECTED fallback
        does, so a result that arrives after the camera moved on is
        dropped rather than pooled at a coordinate nothing wants."""
        if (self._suspended or not self._viewport_requests_enabled
                or not self._raw_layer_visible()):
            self._raw_underlay_level = None
            self._raw_underlay_tiles = set()
            return
        level, tiles = self._raw_underlay_tiles_for_view()
        self._raw_underlay_level = level
        self._raw_underlay_tiles = set(tiles)
        if level is None or not tiles:
            return

        ts = self.grid.tile_size
        ds = self.provider.level_downsample(level)
        y0, x0, y1, x1 = planning.bbox_to_level(self._current_bbox, ds)
        cy, cx = (y0 + y1) / 2.0, (x0 + x1) / 2.0

        def dist(coord):
            tx, ty = coord
            return ((ty * ts + ts / 2.0 - cy) ** 2 + (tx * ts + ts / 2.0 - cx) ** 2)

        missing = [c for c in tiles if self._raw_pool.get(level, *c) is None]
        issued = 0
        for i, (tx, ty) in enumerate(sorted(missing, key=dist)):
            key = self._make_raw_key(tx, ty, level=level)
            req = TileRequest(key=key, generation=gen,
                              priority=RAW_UNDERLAY_BASE_PRIORITY + i)
            self.scheduler.request(req, self._on_raw_result)
            issued += 1
        self.stats["raw_underlay_issued"] = (
            self.stats.get("raw_underlay_issued", 0) + issued)

    def _ring_tiles_center_out(self, bbox_level, visible):
        """The tiles of the band `RAW_PREFETCH_RING_TILES` wide around
        `bbox_level` (this level's coordinates), minus the visible set,
        clamped to the level, ordered centre-out, capped."""
        ts = self.grid.tile_size
        pad = ts * RAW_PREFETCH_RING_TILES
        lh, lw = self.provider.level_shape(self.level)
        y0, x0, y1, x1 = bbox_level
        ring_bbox = (max(0, int(y0) - pad), max(0, int(x0) - pad),
                     min(int(lh), int(y1) + pad), min(int(lw), int(x1) + pad))
        ring = tiles_covering(ring_bbox, ts) - set(visible)
        cy = (y0 + y1) / 2.0
        cx = (x0 + x1) / 2.0

        def dist(coord):
            tx, ty = coord
            return ((ty * ts + ts / 2.0 - cy) ** 2 + (tx * ts + ts / 2.0 - cx) ** 2)

        return sorted(ring, key=dist)[:RAW_PREFETCH_RING_MAX]

    def _issue_raw_prefetch_ring(self, bbox_level, visible, gen):
        """Read the ring's raw tiles (marker, and the overlay's channel) into
        the raw cache under the current raw generation and a priority below
        every visible request. Never pooled from here: `_on_raw_ring_result`
        draws nothing, so a ring tile can never be mistaken for a visible one.
        A pan that exposes a ring tile has the next motion tick request it
        as visible, and the cache answers synchronously."""
        if (self._suspended or not self._viewport_requests_enabled
                or RAW_PREFETCH_RING_TILES <= 0):
            return
        ring = self._ring_tiles_center_out(bbox_level, visible)
        if not ring:
            return
        cache = getattr(self.scheduler, "raw_cache", None)
        issued = 0
        for i, (tx, ty) in enumerate(ring):
            if self._raw_pool.get(self.level, tx, ty) is not None:
                continue
            key = self._make_raw_key(tx, ty)
            if cache is not None and cache.get(key) is not None:
                continue
            req = TileRequest(key=key, generation=gen,
                              priority=RAW_PREFETCH_RING_BASE_PRIORITY + i)
            self.scheduler.request(req, self._on_raw_ring_result)
            issued += 1
        self.stats["ring_prefetch_issued"] = self.stats.get("ring_prefetch_issued", 0) + issued
        if self._overlay is not None:
            self._overlay.prefetch(self.level, ring)

    def _on_raw_ring_result(self, _result):
        """A ring tile landed in the raw cache. Nothing to draw; the visible
        path pools it if and when it comes into view."""

    def jump_to(self, y0: int, x0: int, w: int, h: int):
        """Navigator / checkpoint jump: level-0 coordinates. Actually moves
        the camera (ViewBox.setRange with the world rect, padding=0) so the
        real range-changed handling path runs. Both the raw and precise
        request batches are then fired immediately (bypassing the motion
        timer) via `_issue_raw_requests`, which now issues both layers
        (module docstring "Camera contract")."""
        rect = QRectF(float(x0), float(y0), float(w), float(h))
        self._move_camera(lambda vb: vb.setRange(rect=rect, padding=0))

    def set_view_rect_l0(self, x0: float, y0: float, w: float, h: float):
        """Put EXACTLY this level-0 rect on the camera: both axes are set
        independently, so nothing is re-fitted.

        `jump_to` hands the ViewBox a `rect`, which an aspect-locked box
        FITS -- the scale it ends up with is whatever makes the rect fit the
        widget. That is right for a navigator jump ("show me this region")
        and wrong for the compare-panel drill-down, whose whole promise is
        that the pixels stay at the same size in the same place on screen:
        the caller has already solved for a rect whose aspect IS the
        widget's, and any refit would break it by a fraction of a percent
        and shift what the user was looking at.

        Otherwise identical to `jump_to`: the camera really moves, so the
        range-changed path runs, and both request batches are issued at once
        rather than after the motion timer.
        """
        x0, y0, w, h = float(x0), float(y0), float(w), float(h)
        self._move_camera(lambda vb: vb.setRange(xRange=(x0, x0 + w),
                                                 yRange=(y0, y0 + h),
                                                 padding=0))

    def _move_camera(self, apply_range):
        """The shared body of `jump_to` / `set_view_rect_l0`: move the
        camera with `apply_range`, then do everything a jump owes the rest
        of the machine."""
        self._jumping = True
        try:
            apply_range(self.view.view_box)
        finally:
            self._jumping = False
        self._motion_timer.stop()
        self._issue_raw_requests()
        # The navigator KNOWS it jumped; it does not have to be inferred
        # from displacement. This is the explicit source a background
        # consumer consumes (module docstring / `interaction_event`).
        self._emit_interaction("NAVIGATOR_JUMP")
        # RESTART, do not stop. A jump ends with the camera stationary and
        # no further range events coming, so if the settle timer is left
        # stopped here `gesture_quiet` never fires after a jump and a
        # background consumer can never reach its own SETTLED.
        self._settle_timer.start(self.settle_ms)

    # ── settle / precise request ─────────────────────────────────────────

    def _clear_zoom_gesture_state(self):
        """`_viewport_zooming` is only recomputed when a range event
        arrives, so once the user stops moving it keeps whatever the LAST
        event set -- typically True at the end of a zoom. Anything that
        reads it as "a zoom is in progress" therefore stays wrong until the
        next camera event. This is called from the settle timer, i.e. after
        `settle_ms` with no range events, which is exactly "the gesture is
        over".

        A previous revision drove an atomic display gate off this flag and
        shipped that latent staleness as a visible fault: the gate held the
        new level hidden and re-based its own timeout on every delivery, so
        after the user stopped zooming the screen stayed on the blurrier
        coarse level indefinitely. That gate has been reverted; the flag is
        reset here so nothing else inherits the same trap."""
        self._viewport_zooming = False
        self._viewport_shrinking = False

    def _on_settle(self):
        """`_settle_timer`'s timeout callback. Interactive corrected-tile
        issuing no longer happens here (module docstring "Camera contract")
        -- it moved onto the 30ms motion timer alongside raw, because
        gating it on this 80ms-by-default quiet period meant a continuous
        drag never requested a single corrected tile until the user
        stopped moving (measured on the real slide: a 40-step drag went
        from 561ms drag-stop-to-full-coverage with 0 tiles computed during
        the drag, to 243ms with 23 computed during it).

        This hook is kept deliberately as a place for a FUTURE pass -- e.g.
        requesting a higher-quality / native-resolution refinement of the
        settled viewport once the camera has been still for a while -- that
        has not been built yet; do not route interactive precise-tile
        issuing back through it. It does do one small thing: mark the end
        of a camera gesture, since `settle_ms` with no range events is the
        only signal we get that the user stopped moving.

        `gesture_quiet` is emitted here, AFTER the gesture state is
        cleared, and means exactly that and nothing more. It is not a
        background policy's SETTLED: deciding the user is staying put long
        enough to be worth computing other channels is a longer, separate
        judgement that belongs to the consumer, which confirms its own
        additional quiet period on top of this one. The 80ms display timing
        that manual testing validated must not be stretched to serve
        background work."""
        self._clear_zoom_gesture_state()
        self.gesture_quiet.emit(self.snapshot())

    def _issue_settled_request(self):
        """Cancel the previous precise generation, start a new one, and
        issue `CorrectionKey` requests for visible tiles that are MISSING
        under the current selection context -- i.e. `self._precise_pool`
        has no entry at `(self.level, tx, ty)` whose key matches
        `selection_key_context()` (`_key_matches_context`, the same
        predicate `_coverage_complete` uses -- one definition of "current"
        shared by both). A tile that already has a matching pooled entry,
        or is already in flight, needs no special handling here: the
        scheduler's cache check and single-flight dedup
        (`TileScheduler._pending`) cover both, so this only needs to filter
        out tiles that are demonstrably already covered.

        Called from `_issue_raw_requests` (the 30ms motion-timer callback)
        for coalesced, in-motion issuing, and directly from `set_selection`
        for immediate re-issuing on a selection change. A selection change
        needs no separate "force all" path: every visible tile's pooled key
        (if any) was computed against the OLD selection context, so it
        stops matching `selection_key_context()` the instant the selection
        changes, and every visible tile becomes "missing" here naturally.

        Skips entirely (after bumping/cancelling the generation) when no
        method is selected or there is no current viewport yet.

        Every missing tile -- current level and fallback level alike -- is
        REQUESTED from the scheduler. This used to take an
        `allow_local_synthesis` flag that let the fallback batch build its
        tiles on the GUI thread by downsampling finer pooled ones; that
        whole mechanism is gone (module docstring "No synthesized coarse
        fallback"), so the previously-exceptional asynchronous path is now
        the only path."""
        if self._blocked_on_overview():
            return
        self.scheduler.cancel_generation(self._settled_generation)
        self._settled_gen_n += 1
        self._settled_generation = self._gen_token(
            "precise", self._settled_gen_n)
        gen = self._settled_generation

        # Reset every call -- a disabled switch, or no fallback level
        # existing for the current level, must leave no stale membership
        # set behind for `_handle_precise_result` to accept against.
        self._fallback_level = None
        self._fallback_visible_tiles = set()

        if (not self._wants_precise() or self._current_bbox is None
                or not self._viewport_requests_enabled):
            return

        ds = self.provider.level_downsample(self.level)
        bbox_level = planning.bbox_to_level(self._current_bbox, ds)
        tile_size = self.grid.tile_size
        visible = tiles_covering(bbox_level, tile_size)

        cy = (bbox_level[0] + bbox_level[2]) / 2.0
        cx = (bbox_level[1] + bbox_level[3]) / 2.0

        def dist(coord):
            tx, ty = coord
            tcy = ty * tile_size + tile_size / 2.0
            tcx = tx * tile_size + tile_size / 2.0
            return (tcy - cy) ** 2 + (tcx - cx) ** 2

        if self.probe:
            self._precise_probe_batch = {
                "start": time.perf_counter(), "visible": set(visible),
                "first": False, "full": False,
            }

        # ── (1) intermediate corrected fallback batch, at level + 1,
        # priorities starting at 0 (module docstring "Intermediate
        # corrected fallback") -- issued BEFORE the current level's batch
        # below, so it costs the current level almost nothing while buying
        # a complete, visually consistent underlay quickly. ──
        # The fallback batch is for PANNING, which exposes world area the
        # viewport has not shown before. A zoom-IN exposes none: the
        # viewport shrinks, and the level being left is already pooled and
        # already serving as the coarser fallback -- measured, the floor
        # stayed at 0.0% of the screen through a 12-step zoom with this
        # batch OFF as well, so it buys nothing there. Skipped while the
        # viewport is shrinking, purely to avoid pointless work.
        #
        # HONEST LIMIT: this guard does what it says (measured, zero
        # fallback requests are issued during a zoom) but it did NOT
        # recover the coverage gap that motivated it. With the fallback
        # enabled, current-level coverage during a zoom measured 64-67%
        # against 75-80% with it disabled, across three repeats, even
        # though both start from 100% coverage at the same level and
        # neither issues a fallback request during the zoom itself. The
        # cause is not identified. It is not the floor -- that stays at
        # 0.0% either way -- so the visible difference is more of the
        # screen showing 4x-blurred level+1 instead of sharp current-level
        # during the gesture. `intermediate_corrected_fallback` exists so
        # this can be A/B'd by eye (`--no-intermediate-fallback`).
        if self.intermediate_corrected_fallback and not self._viewport_shrinking:
            fallback_level = self.level + 1
            if fallback_level < self.provider.num_levels:
                fds = self.provider.level_downsample(fallback_level)
                fbbox_level = (
                    int(self._current_bbox[0] / fds), int(self._current_bbox[1] / fds),
                    int(self._current_bbox[2] / fds), int(self._current_bbox[3] / fds),
                )
                # One-tile look-ahead RING at the fallback level (module
                # docstring "Intermediate corrected fallback"). Without it
                # the fallback is only requested once the viewport already
                # needs it, so every crossing of a fallback-level tile
                # boundary reopens a window where the floor shows through:
                # measured, floor stayed at 6.4% of the screen during a
                # drag (p95 20.0%) with no ring, and 0.0% (p95 0.0%) with
                # it. It is cheap precisely because it is at the COARSER
                # level -- one fallback tile spans FALLBACK_HALO_TILES
                # times more world area than a current-level tile, so the
                # ring is a handful of tiles (measured 3 -> 15 requests
                # over a 25-step drag) and current-level throughput was
                # unchanged (36 tiles blitted either way). This is NOT the
                # current-level halo prefetch that measured as a
                # regression; see "Worker counts".
                fh, fw = self.provider.level_shape(fallback_level)
                pad = FALLBACK_HALO_TILES * tile_size
                fbbox_pad = (
                    max(0, fbbox_level[0] - pad), max(0, fbbox_level[1] - pad),
                    min(fh, fbbox_level[2] + pad), min(fw, fbbox_level[3] + pad),
                )
                fvisible = tiles_covering(fbbox_pad, tile_size)
                self._fallback_level = fallback_level
                self._fallback_visible_tiles = set(fvisible)

                fcy = (fbbox_level[0] + fbbox_level[2]) / 2.0
                fcx = (fbbox_level[1] + fbbox_level[3]) / 2.0

                def fdist(coord):
                    tx, ty = coord
                    tcy = ty * tile_size + tile_size / 2.0
                    tcx = tx * tile_size + tile_size / 2.0
                    return (tcy - fcy) ** 2 + (tcx - fcx) ** 2

                def is_missing_fallback(coord):
                    tx, ty = coord
                    entry = self._precise_pool.get(fallback_level, tx, ty)
                    return (entry is None or entry.key is None
                            or not self._precise_key_current_for_level(entry.key, fallback_level))

                # The batch splits by urgency. Fallback tiles that cover
                # the viewport RIGHT NOW are what keeps the floor off the
                # screen, so they go first, above the current level. The
                # look-ahead RING is speculative -- it only pays off on a
                # pan that has not happened yet -- so it queues BELOW the
                # current level, at FALLBACK_RING_BASE_PRIORITY, and gets
                # computed in the slack between motion ticks.
                #
                # Measured why this split is necessary: with the whole
                # ring at top priority, a zoom regressed current-level
                # coverage from 81.9% to 65.6%, because during a zoom the
                # previous level's own tiles are ALREADY serving as the
                # coarser fallback (floor was 0.0% either way), so the ring
                # was pure competition for the current level.
                finner = tiles_covering(fbbox_level, tile_size)
                fmissing = [c for c in fvisible if is_missing_fallback(c)]
                furgent = sorted((c for c in fmissing if c in finner), key=fdist)
                fring = sorted((c for c in fmissing if c not in finner), key=fdist)

                # Every missing fallback tile is REQUESTED. This batch used
                # to try to build them locally first, by downsampling the
                # already-pooled finer tiles (module docstring "No
                # synthesized coarse fallback"); it no longer does, because
                # a downsample of corrected pixels is not the corrected
                # pixels of the coarser level and the difference showed as
                # a seam against the computed fallback tiles beside it.
                furgent_to_request, fring_to_request = furgent, fring
                for i, (tx, ty) in enumerate(furgent_to_request):
                    key = self._make_correction_key(tx, ty, level=fallback_level)
                    req = TileRequest(key=key, generation=gen, priority=i)
                    self.scheduler.request(req, self._on_precise_result)
                for i, (tx, ty) in enumerate(fring_to_request):
                    key = self._make_correction_key(tx, ty, level=fallback_level)
                    req = TileRequest(key=key, generation=gen,
                                      priority=FALLBACK_RING_BASE_PRIORITY + i)
                    self.scheduler.request(req, self._on_precise_result)
                self.stats["mid_requests_issued"] += len(furgent_to_request) + len(fring_to_request)

        # ── (2) current level's precise batch, priorities starting at
        # PRECISE_CURRENT_BASE_PRIORITY (strictly above every fallback
        # priority above). ──
        ctx = self.selection_key_context()

        def is_missing(coord):
            tx, ty = coord
            entry = self._precise_pool.get(self.level, tx, ty)
            return (entry is None or entry.key is None
                    or not self._key_matches_context(entry.key, ctx))

        missing = [coord for coord in visible if is_missing(coord)]
        ordered = sorted(missing, key=dist)
        for i, (tx, ty) in enumerate(ordered):
            key = self._make_correction_key(tx, ty)
            req = TileRequest(key=key, generation=gen, priority=PRECISE_CURRENT_BASE_PRIORITY + i)
            self.scheduler.request(req, self._on_precise_result)

    # ── directional prefetch (module docstring "Directional prefetch
    # (pan only)") ───────────────────────────────────────────────────────

    def _cancel_directional_prefetch(self):
        """Bump the `("dirprefetch", n)` generation, cancel it on the
        scheduler, and drop the pending candidate list. Work already
        dispatched under the OLD generation is left to run to completion
        (module docstring: `TileScheduler._run_compute` caches it
        regardless), so this only stops FUTURE issuing under the stale
        generation -- it never reaches back into the scheduler's already-
        running jobs. `stats["dir_prefetch_cancelled"]` only counts a
        cancellation that actually had pending candidates or in-flight
        requests to drop, not routine bumps against an already-empty
        state (e.g. the very first call)."""
        had_activity = bool(self._dirprefetch_candidates) or self._dirprefetch_inflight > 0
        self.scheduler.cancel_generation(self._dirprefetch_generation)
        self._dirprefetch_gen_n += 1
        self._dirprefetch_generation = self._gen_token(
            "dirprefetch", self._dirprefetch_gen_n)
        self._dirprefetch_candidates = []
        self._dirprefetch_inflight = 0
        if had_activity:
            self.stats["dir_prefetch_cancelled"] += 1

    def _compute_dirprefetch_candidates(self, direction: Tuple[float, float]) -> list:
        """Candidate corridor (module docstring): the current viewport's
        tile-space rect at `self.level`, translated forward along
        `direction` (a unit vector, level-0-world axes) by
        `DIRECTIONAL_PREFETCH_CORRIDOR` viewports, unioned with the
        original rect and covered by tiles. Already-visible tiles and
        tiles already covered under the live selection are subtracted;
        the remainder is sorted by (a proxy for) distance from the
        leading edge of the viewport along the direction of travel --
        projecting each candidate's centre onto `direction` relative to
        the viewport CENTRE, which differs from the leading edge only by
        a per-tick constant offset and so preserves ordering -- nearest
        first, truncated to `DIRECTIONAL_PREFETCH_BUDGET`."""
        ux, uy = direction
        bbox_l0 = self._current_bbox
        if bbox_l0 is None:
            return []
        ds = self.provider.level_downsample(self.level)
        y0 = int(bbox_l0[0] / ds)
        x0 = int(bbox_l0[1] / ds)
        y1 = int(bbox_l0[2] / ds)
        x1 = int(bbox_l0[3] / ds)
        width = max(1, x1 - x0)
        height = max(1, y1 - y0)

        trans_x = ux * DIRECTIONAL_PREFETCH_CORRIDOR * width
        trans_y = uy * DIRECTIONAL_PREFETCH_CORRIDOR * height
        translated = (y0 + trans_y, x0 + trans_x, y1 + trans_y, x1 + trans_x)

        union_bbox = (
            min(y0, translated[0]), min(x0, translated[1]),
            max(y1, translated[2]), max(x1, translated[3]),
        )
        h_level, w_level = self.provider.level_shape(self.level)
        clamped = (
            max(0, int(union_bbox[0])), max(0, int(union_bbox[1])),
            min(h_level, int(round(union_bbox[2]))), min(w_level, int(round(union_bbox[3]))),
        )
        tile_size = self.grid.tile_size
        corridor_tiles = tiles_covering(clamped, tile_size)

        ctx = self.selection_key_context()

        def already_covered(coord) -> bool:
            tx, ty = coord
            entry = self._precise_pool.get(self.level, tx, ty)
            return (entry is not None and entry.key is not None
                    and self._key_matches_context(entry.key, ctx))

        candidates = [
            c for c in corridor_tiles
            if c not in self._visible_tiles and not already_covered(c)
        ]

        cx = (x0 + x1) / 2.0
        cy = (y0 + y1) / 2.0

        def advancement(coord):
            tx, ty = coord
            tcx = tx * tile_size + tile_size / 2.0
            tcy = ty * tile_size + tile_size / 2.0
            return (tcx - cx) * ux + (tcy - cy) * uy

        candidates.sort(key=advancement)
        return candidates[:DIRECTIONAL_PREFETCH_BUDGET]

    def _issue_directional_prefetch(self):
        """Motion-timer-tick entry point (called last from
        `_issue_raw_requests`, module docstring "Directional prefetch
        (pan only)"). Pan-only, cache-only, bounded by an in-flight cap
        rather than by priority alone -- see the module docstring for why
        priority alone regressed the earlier (rejected) symmetric halo
        design."""
        gate_ok = (
            self.directional_prefetch and self._wants_precise()
            and self._viewport_requests_enabled
            and not self._viewport_zooming and self._current_bbox is not None
        )
        if not gate_ok:
            self._cancel_directional_prefetch()
            self._dirprefetch_velocity = (0.0, 0.0)
            self._dirprefetch_prev_center = None
            self._dirprefetch_last_direction = None
            return

        center = self._viewport_center_l0
        prev = self._dirprefetch_prev_center
        dx = dy = 0.0
        if prev is not None and center is not None:
            dx = center[0] - prev[0]
            dy = center[1] - prev[1]
        self._dirprefetch_prev_center = center

        ema = DIRECTIONAL_PREFETCH_EMA
        vx = ema * dx + (1.0 - ema) * self._dirprefetch_velocity[0]
        vy = ema * dy + (1.0 - ema) * self._dirprefetch_velocity[1]
        self._dirprefetch_velocity = (vx, vy)

        ds = self.provider.level_downsample(self.level)
        tile_world = max(1e-9, self.grid.tile_size * ds)
        mag_tiles = ((vx * vx + vy * vy) ** 0.5) / tile_world
        valid = mag_tiles > DIRECTIONAL_PREFETCH_MIN_TILES

        direction = None
        if valid:
            norm = (vx * vx + vy * vy) ** 0.5
            direction = (vx / norm, vy / norm)

        last_dir = self._dirprefetch_last_direction
        material_change = False
        if last_dir is not None:
            if not valid:
                material_change = True
            else:
                dot = direction[0] * last_dir[0] + direction[1] * last_dir[1]
                if dot < 0.0:
                    material_change = True

        if material_change:
            self._cancel_directional_prefetch()
            self.stats["dir_prefetch_direction_changes"] += 1

        self._dirprefetch_last_direction = direction

        if not valid:
            self._dirprefetch_candidates = []
            return

        self._dirprefetch_candidates = self._compute_dirprefetch_candidates(direction)
        self._dirprefetch_fill_inflight()

    def _dirprefetch_fill_inflight(self):
        """Issue candidates one at a time until `DIRECTIONAL_PREFETCH_
        INFLIGHT` are outstanding under the CURRENT generation -- the
        in-flight cap (module docstring), not priority, is what bounds
        compute-worker occupancy."""
        gen = self._dirprefetch_generation
        while (self._dirprefetch_inflight < DIRECTIONAL_PREFETCH_INFLIGHT
               and self._dirprefetch_candidates):
            tx, ty = self._dirprefetch_candidates.pop(0)
            priority = DIRECTIONAL_PREFETCH_BASE_PRIORITY + self._dirprefetch_inflight
            key = self._make_correction_key(tx, ty)
            req = TileRequest(key=key, generation=gen, priority=priority)
            self.scheduler.request(req, self._on_dirprefetch_result)
            self._dirprefetch_inflight += 1
            self.stats["dir_prefetch_issued"] += 1

    def _on_dirprefetch_result(self, result):
        """Scheduler callback -- fires on a worker thread (or synchronously
        on a cache hit). Marshal to the GUI thread via a queued signal,
        same discipline as every other delivery path."""
        self._dirprefetch_delivered.emit(result)

    def _handle_dirprefetch_result(self, result):
        """GUI-side handler: pixels are discarded unconditionally -- a
        directional-prefetch result is CACHE-ONLY and must never be
        blitted or pooled (module docstring). If the request's generation
        still matches the live one, free its in-flight slot and refill
        from the pending candidate list (the natural back-pressure that
        keeps at most `DIRECTIONAL_PREFETCH_INFLIGHT` outstanding). A
        stale-generation result (the generation was cancelled while this
        was in flight) still counts as completed -- the scheduler already
        cached it regardless -- but does not touch the (already-reset)
        in-flight counter or candidate list for the new generation."""
        self.stats["dir_prefetch_completed"] += 1
        req = result.request
        if req.generation != self._dirprefetch_generation:
            return
        self._dirprefetch_inflight = max(0, self._dirprefetch_inflight - 1)
        self._dirprefetch_fill_inflight()

    # ── delivery: raw ─────────────────────────────────────────────────────

    def _on_raw_result(self, result):
        """Scheduler callback — fires on a worker thread (or synchronously
        on a cache hit). Marshal to the GUI thread via a queued signal."""
        self._raw_delivered.emit(result)

    def _handle_raw_result(self, result):
        """GUI-side delivery guard (module docstring): the generation must
        match the LIVE view_generation exactly (not merely "not stale" --
        immune to the queued-signal race), the tile must still be in the
        current wanted set at the current level, and channel/source/level
        must match."""
        if result.error is not None or result.pixels is None:
            return
        req = result.request
        key = req.key
        if not isinstance(key, RawKey):
            return
        if not self._overview_matches_selection():
            # Defence in depth behind `_blocked_on_overview`: a result that
            # was already in flight when the channel changed would be
            # quantised against a range that is not this channel's, and a
            # pooled tile keeps its quantisation.
            self.stats["mismatched_raw_dropped"] += 1
            return
        if req.generation != self.view_generation:
            self.stats["late_raw_rejected"] += 1
            return
        tile = key.tile
        current_source = self.provider.source_identity()
        if key.channel != self.channel or key.source != current_source:
            self.stats["mismatched_raw_dropped"] += 1
            return
        # Two accepted levels: the current one, and the level+1 UNDERLAY
        # (module docstring "Raw level+1 underlay"). Each has its OWN
        # membership test against the set that was computed when the batch
        # was issued -- an underlay tile is not in `_visible_tiles` (that
        # set is in the CURRENT level's tile coordinates), so testing it
        # there would reject every underlay tile or, worse, accept one
        # whose (tx, ty) happens to collide with a current-level address.
        if tile.level == self.level:
            if (tile.tx, tile.ty) not in self._visible_tiles:
                self.stats["late_raw_rejected"] += 1
                return
        elif (self._raw_underlay_level is not None
                and tile.level == self._raw_underlay_level
                and self._raw_underlay_level == self.level + 1):
            if (tile.tx, tile.ty) not in self._raw_underlay_tiles:
                self.stats["late_raw_rejected"] += 1
                return
        else:
            self.stats["mismatched_raw_dropped"] += 1
            return

        t0 = time.perf_counter() if self.probe else None
        arr = result.pixels.handle
        rgba_or_gray = self._prepare_raw(arr)
        ds_y, ds_x = self._downsample_yx(tile.level)
        rect = ExploreView.world_rect(
            tile.ty * self.grid.tile_size, tile.tx * self.grid.tile_size,
            arr.shape[0], arr.shape[1], ds_y, ds_x)
        self._raw_pool.put(tile.level, tile.tx, tile.ty, rect, rgba_or_gray, key)
        if tile.level == self.level:
            self.stats["raw_tiles_blitted"] += 1
        else:
            self.stats["raw_underlay_blitted"] += 1
        self.stats["items_created"] = self._raw_pool.items_created + self._precise_pool.items_created
        if self.probe and t0 is not None:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.timings["tile_item_update_ms"].append(dt_ms)
            self.timings["frame_events"].append((time.perf_counter(), dt_ms))
            # Viewport-fill probing is defined against the CURRENT level's
            # wanted set; an underlay tile is not a member of it.
            if tile.level == self.level:
                self._probe_note_raw_progress(tile.tx, tile.ty)

        self._update_layer_visibility()

    # ── delivery: precise ─────────────────────────────────────────────────

    def _on_precise_cache_hit(self, result):
        """Callback for the range handler's cache-serve path. A cache hit
        resolves SYNCHRONOUSLY inside `TileScheduler.request`, i.e. still on
        the GUI thread inside `_on_range_changed`, so it is handled inline.

        Routing it through the usual queued signal would lose it: the 30ms
        motion tick bumps `_settled_generation`, and a queued delivery that
        lands after that bump fails `_handle_precise_result`'s exact
        generation check and is dropped. Most hits survived that race,
        which is why the improvement still measured, but some were silently
        discarded. Anything that does NOT resolve synchronously (a miss
        that completes on a worker thread) still goes through the queued
        path, which is the only thread-safe option there."""
        if QtCore.QThread.currentThread() is self.thread():
            self._handle_precise_result(result)
        else:
            self._precise_delivered.emit(result)

    def _on_precise_result(self, result):
        self._precise_delivered.emit(result)

    def _handle_precise_result(self, result):
        """GUI-side delivery guard (module docstring). Accepts a tile at
        `self.level` (as before) OR, when `intermediate_corrected_fallback`
        is enabled, at `self.level + 1` (module docstring "Intermediate
        corrected fallback") -- each validated against its OWN level's
        identity/membership, never the current level's. A fallback tile
        never touches `_visible_tiles` / `selection_key_context()` / the
        coverage machinery, so it can never count toward "the viewport is
        covered"."""
        req = result.request
        if req.generation != self._settled_generation:
            self.stats["stale_precise_dropped"] += 1
            return
        if result.error is not None or result.pixels is None:
            return
        if not self._overview_matches_selection():
            # Same defence as the raw path: this channel's display range is
            # not installed, so nothing may be quantised yet.
            self.stats["mismatched_key_dropped"] += 1
            return
        key = req.key
        if not isinstance(key, CorrectionKey):
            return
        tile = key.tile

        is_fallback = False
        if tile.level == self.level:
            current_ctx = self.selection_key_context()
            if not self._key_matches_context(key, current_ctx):
                self.stats["mismatched_key_dropped"] += 1
                return
            if (tile.tx, tile.ty) not in self._visible_tiles:
                self.stats["late_precise_rejected"] += 1
                return
        elif (self.intermediate_corrected_fallback
              and self._fallback_level is not None
              and tile.level == self._fallback_level
              and self._fallback_level == self.level + 1):
            if not self._precise_key_current_for_level(key, tile.level):
                self.stats["mismatched_key_dropped"] += 1
                return
            if (tile.tx, tile.ty) not in self._fallback_visible_tiles:
                self.stats["late_precise_rejected"] += 1
                return
            is_fallback = True
        else:
            self.stats["late_precise_rejected"] += 1
            return

        t0 = time.perf_counter() if self.probe else None
        arr = result.pixels.handle
        gray = self._prepare_corrected(arr)
        ds_y, ds_x = self._downsample_yx(tile.level)
        rect = ExploreView.world_rect(
            tile.ty * self.grid.tile_size, tile.tx * self.grid.tile_size,
            arr.shape[0], arr.shape[1], ds_y, ds_x)
        self._precise_pool.put(tile.level, tile.tx, tile.ty, rect, gray, key)
        if is_fallback:
            self.stats["mid_tiles_blitted"] += 1
        else:
            self.stats["precise_tiles_blitted"] += 1
        self.stats["items_created"] = self._raw_pool.items_created + self._precise_pool.items_created
        if self.probe and t0 is not None:
            dt_ms = (time.perf_counter() - t0) * 1000.0
            self.timings["tile_item_update_ms"].append(dt_ms)
            self.timings["frame_events"].append((time.perf_counter(), dt_ms))
            if not is_fallback:
                self._probe_note_precise_progress(tile.tx, tile.ty)

        self._maybe_exit_provisional()
        self._update_layer_visibility()

    # ── quantization (once, at arrival) ─────────────────────────────────

    @staticmethod
    def _prepare_raw(arr: np.ndarray) -> np.ndarray:
        """A raw tile as pooled: the source's native values (uint16 on the
        real slides), untouched. The display mapping is paint-time
        (`_raw_levels` + the table), so there is no quantisation step and
        nothing to re-do when the mapping changes."""
        return np.ascontiguousarray(arr)

    @staticmethod
    def _prepare_corrected(arr: np.ndarray) -> np.ndarray:
        """A corrected tile as pooled: float32 corrected values, WITHOUT the
        per-level display gain -- that is folded into the item's levels
        (`_corrected_levels`), so the same stored tile is right under any
        mapping and any gain table."""
        return np.ascontiguousarray(arr, dtype=np.float32)

    # ── probe-only viewport-first/full progress tracking ─────────────────

    def _probe_note_raw_progress(self, tx, ty):
        batch = self._raw_probe_batch
        if batch is None or (tx, ty) not in batch["visible"]:
            return
        now = time.perf_counter()
        blitted = {(e.tx, e.ty) for e in self._raw_pool.entries.values() if e.level == self.level}
        if not batch["first"]:
            batch["first"] = True
            self.timings["viewport_first_raw_tile_ms"].append((now - batch["start"]) * 1000.0)
        if not batch["full"] and batch["visible"] <= blitted:
            batch["full"] = True
            self.timings["viewport_full_raw_tile_ms"].append((now - batch["start"]) * 1000.0)

    def _probe_note_precise_progress(self, tx, ty):
        batch = self._precise_probe_batch
        if batch is None or (tx, ty) not in batch["visible"]:
            return
        now = time.perf_counter()
        ctx = self.selection_key_context()
        covered = {
            (e.tx, e.ty) for e in self._precise_pool.entries.values()
            if e.level == self.level and e.key is not None and self._key_matches_context(e.key, ctx)
        }
        if not batch["first"]:
            batch["first"] = True
            self.timings["viewport_first_precise_tile_ms"].append((now - batch["start"]) * 1000.0)
        if not batch["full"] and batch["visible"] <= covered:
            batch["full"] = True
            self.timings["viewport_full_precise_ms"].append((now - batch["start"]) * 1000.0)

    # ── teardown ──────────────────────────────────────────────────────────

    def teardown(self, shutdown_backend: bool = True, *,
                 wait_for_floor: bool = False):
        """Stop timers, disconnect signals, then (if `shutdown_backend`)
        scheduler.shutdown(), then provider.close(). Order recorded in
        `_teardown_order`.

        `wait_for_floor` decides what happens to a floor computation that is
        still running, and the two answers are for two different callers:

        * False (default) -- the ordinary path, e.g. closing the window.
          Each floor thread is joined with a TIMEOUT and teardown proceeds
          either way. A late result is harmless (`_handle_floor_result`
          drops it once `_torn_down` is set), so finishing quickly matters
          more than finishing tidily.
        * True -- a HAND-OFF, where something else is about to use the GPU
          this floor job is on. Here the join must NOT time out: returning
          while the floor thread is still computing is exactly the double
          GPU use the hand-off exists to prevent. It blocks for as long as
          the job takes (measured 0.36s on the real slide; jobs run
          0.4-1.1s), on the caller's thread, deliberately -- correctness
          before responsiveness, and no event re-entry to keep a spinner
          alive.
        """
        if self._torn_down:
            return
        self._torn_down = True
        # The cached floors go with the view: they are whole levels of
        # corrected pixels and nothing will ask for them again -- UNLESS
        # this controller only borrowed the cache, in which case its owner
        # is still using it and emptying it here would throw away exactly
        # what the sharing exists to reuse.
        if self._owns_floor_cache:
            self._floor_cache.clear()
        self._floor_background_request = None

        # The overlay goes FIRST and it releases only what it owns -- its
        # generation, its signals, its pool. It never shuts the scheduler or
        # the provider down: those are shared, this controller owns them,
        # and they are closed exactly once, below. Physical reads already
        # started for the overlay are drained by that one shutdown; there is
        # deliberately no second drain mechanism.
        if self._overlay is not None:
            self._teardown_order.append("overlay.teardown")
            self._overlay.teardown()

        self._settle_timer.stop()
        self._motion_timer.stop()
        try:
            self.view.view_box.sigRangeChanged.disconnect(self._on_range_changed)
        except (TypeError, RuntimeError):
            pass
        try:
            self._raw_delivered.disconnect(self._handle_raw_result)
        except (TypeError, RuntimeError):
            pass
        try:
            self._precise_delivered.disconnect(self._handle_precise_result)
        except (TypeError, RuntimeError):
            pass
        try:
            self._floor_delivered.disconnect(self._handle_floor_result)
        except (TypeError, RuntimeError):
            pass
        try:
            self._dirprefetch_delivered.disconnect(self._handle_dirprefetch_result)
        except (TypeError, RuntimeError):
            pass
        try:
            self.floor_preparing_changed.disconnect(self._on_floor_preparing_changed_for_badge)
        except (TypeError, RuntimeError):
            pass

        # Floor-compute worker threads are plain daemon threads (not owned
        # by Qt); join them here so teardown leaves nothing running behind
        # it. With `wait_for_floor` false this is best-effort cleanup and
        # not a correctness requirement -- a result arriving after
        # `_torn_down = True` is a no-op (`_handle_floor_result`'s guard
        # above). With it true the join is the whole point and must not
        # give up: see this method's docstring.
        floor_join_timeout = None if wait_for_floor else 2.0
        for t in self._floor_threads:
            if t.is_alive():
                t.join(timeout=floor_join_timeout)
        # Off every waiter list FIRST. A shared store outlives this
        # controller and may deliver a record moments from now; the
        # delivery must not reach an object that has been dismantled, and
        # `_torn_down` alone is a guard rather than a guarantee.
        store = getattr(self, "_overview_store", None)
        if store is not None:
            try:
                store.forget(self)
            except Exception:                               # noqa: BLE001
                pass

        # Before `provider.close()` below: an overview read in flight would
        # otherwise touch a closed provider.
        # Only a store this controller OWNS. A shared one outlives it --
        # its other users are still reading through that pool, and shutting
        # it here would leave them unable to switch channels.
        if getattr(self, "_owns_overview_store", True):
            store = getattr(self, "_overview_store", None)
            if store is not None:
                store.shutdown()

        if not shutdown_backend:
            return

        self._teardown_order.append("scheduler.shutdown")
        self.scheduler.shutdown()
        self._teardown_order.append("provider.close")
        self.provider.close()
