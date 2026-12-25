# Block01 UI surface rules

**Authority: the user's ruling of 2026-09-15. Highest and longest-lived rule
in this repository. It outranks any architectural argument, review note or
refactor plan, including anything written later that contradicts it.**

## 1. What "making a component global" means

Reusing an existing component's **instance, state, style and lifetime** across
steps. That is the whole of it.

It does **not** authorise:

* a new visible button, window, checkbox, menu, dock, toolbar or panel;
* a change to an existing product interaction in the name of internal purity;
* exposing an internal model concept as a new control.

## 2. Without an explicit request from the user

* Do not add visible UI.
* Do not change what an existing control means.
* If an implementation appears to *require* new UI: **stop and ask first.**

## 3. Why this is written down

Three regressions came out of ignoring it:

* an `f` participation checkbox was added to every Step1 row because the
  domain model had a `fusion_enabled` field. It split one product gesture --
  "use this channel" -- into two controls, and a slide then fused to DAPI
  alone because ticking a channel no longer put it into the fusion;
* `Intensity…` and `Weights…` buttons appeared in the top step bar;
* a whole `Channel Weights` window was built to host weights that Step1's own
  rows already edit.

None of them was asked for. Each cost a review round and a rollback.

A second sweep (2026-09-15) removed five more pieces of Step0 surface the
user had not asked for either: the coarse-level banner, `Compare current
center`, `Reopen full image`, the `Patch geometry saved…` line in the Load
row, and the duplicate Tissue Preview button in the step bar.

## 4. What the current product surface is

* **Step0 ROIs** (R12 / F1, 2026-12-18) -- ROIs in one workspace cannot overlap in area; shared edges and points are allowed. A rejected drawing is cleared with its reason in the hint; a conflicting load is refused. New ROIs receive an unused default name. The Tissue Navigator has no ROI name / close / undo / delete control row and no `Load ROIs` button (user ruling 2026-12-24: the preview keeps its size in every mode); Enter and right-click finish drawing and Z undoes a vertex. A successful Step0 Save reports the ROI count or Full slide.

* **Step0, Step0.5, Step1, Step2 and Step3 ROI blocks** (V17-R3a / S3; Step2 since 2026-12-24) -- the ROI selector keeps its existing layout, menu, at most seven inline blocks and busy lock; a Step2 segmentation alone does not lock the blocks in any step -- choosing, hiding and showing change the picture only, never the run or its results -- while every other job (a Step0 Save, a Generate, a pre-segmentation, random patches, a Step4 extraction), also beside a Step2 run, does (user ruling 2026-12-25). It is the last thing in the tool row, flush with its right end and as wide as its blocks need, so it stands at the same place in all five steps; when a row is short of room the patch blocks go into their menu first, then the last ROI blocks into theirs (user ruling 2026-12-24). Left-click selects a Shown ROI and moves the picture to it, in Step0 (its full image or its Compare panes) as in the others; clicking the current ROI recentres it (Step0 since the user ruling of 2026-12-25). Choosing a patch goes to the patch, not to its ROI. Hidden does nothing. Right-click offers Hide or Show. Current is coloured with a white border, Shown is coloured and Hidden is transparent. Hiding current selects the next Shown ROI cyclically; hiding the last leaves no current, and showing one with no current selects it. Hide and Show never move the picture (user ruling 2026-12-24); only a left click does. Visibility is saved in the workspace; focus is not. Hidden affects display only, not analysis. Hidden ROI patches cannot activate or navigate to their ROI. The Navigator keeps the tissue thumbnail and model, hiding the ROI's outline, fill, name and highlight. Step0's full picture and Compare panes cover Hidden polygons with opaque black. The Step0 `Outside ROI` toggle starts on at each open or dataset switch; off covers the outside of the union of all ROI polygons, including Hidden ones. It is forced on and disabled for Full slide. Step0.5, Step1, Step2 and Step3 show all Shown ROIs together; all Hidden gives a black picture whose zoom and drag still work, with the Tissue Navigator's rectangle following in Step0.5, Step1 and Step3 (a step whose viewer has not opened yet is plain black until an ROI is shown). In Step2 the TMA cores and Exclusions are those of every Shown ROI; every Shown ROI that goes by grid draws its own tile grid, one that goes by cores draws none (user ruling 2026-12-24); clicks on tiles stay with the input's own ROI; choosing an ROI changes neither the input, its parameters nor the run, and a run includes Hidden ROIs. Intensity windows and other parameters are shared across ROIs; histograms and Auto sample the union of all ROIs, including Hidden ones.

* **Step1 Generate transition** (V3, user ruling 2026-12-18) -- Generate uses the shared intensity windows frozen by Save Fusion Settings for all ROIs.

* **Step0 ROI Intensity defaults** (V3-fix, user ruling 2026-12-18) -- every unadjusted ROI channel uses the same automatic window from the whole-slide overview. Manual edits and Auto change the shared channel window; Reset restores the whole-slide default for ROI and Full slide. Histograms and Auto use pixels in the union of all ROIs, including Hidden ROIs, and Auto is unavailable when the union has no overview samples. Save writes complete windows for every ROI and reports only adjusted channels. With all ROIs Hidden the last display windows remain in use; Intensity editing, Auto and Reset are disabled until an ROI is shown.

* **Step1 row** -- `tick | swatch | name | weight slider + spin`. The tick is
  ONE command: show the channel **and** put it into the fusion; a channel with
  no weight answer enters at 1.0. There is no second participation control.
  **Editing the weight is the same command** (user ruling, 2026-09-16): giving
  a channel a weight shows it and puts it into the fusion, keeping the number
  the user asked for. Nothing here ever takes a channel OUT -- winding a
  weight back to zero is an explicit zero, and the tick is the one gesture
  that removes a channel.
* **Step1's page** (user ruling, 2026-09-16; `docs/step1_rework_plan.md`
  block A) -- TWO columns, holding the ONE channel-column share of every
  framed page (since block A9-W1 a fixed 0.278 until the user drags; it was
  Step0's 4/3-of-minimum rule, which works out near 0.28. A hard 1:2 looked
  wider than Step0 and was rejected on the real machine.) The left column is two tabs, `Fusion` and `Pre-segmentation` (named `Channels` and `Method & Parameters` until 2026-09-24; the FRAME inside `Fusion` is still titled `Channels`, as in Step0);
  the right column is two tabs on screen, `Viewer` and
  `Pre-seg Results` (the montage of a pre-segmentation run, plan block D,
  user ruling 2026-09-24). The old `Patch Results` tab is kept but not
  shown since block E (user ruling 2026-09-25). Patch
  Results is a TAB beside the picture, never a strip stacked over it; so is
  Pre-seg Results: one canvas with every patch of the run (packed in rows,
  its name at its corner, one camera, F fits all, a click selects without
  moving, a double-click on a patch shows it alone and a second one -- or
  one between patches -- shows them all again), composed like the viewer
  from the same channels, Intensity and Overlay / Fusion, with its own
  `Overlay` / `Fusion` buttons above the canvas that are the Viewer's two
  (one command, kept in step; user ruling 2026-09-24). The picture is drawn by
  Step1's own GPU layer (user ruling 2026-09-25) -- Intensity, colours,
  ticks and the mode redraw on the card at once; names, frames and the
  selection are drawn above it. Without a GPU layer the CPU picture is
  used and the terminal says why. In Fusion mode two more toggles follow them,
  `Membrane` and the nucleus channel's name (e.g. `DAPI`), both on,
  in the mode buttons' style but lit in their layer's colour (red / blue):
  either can be left out of the montage's picture (user ruling 2026-09-25)
  -- the Fusion settings, the Viewer and every run are unchanged. The title line
  reads `Step 1 — Channel Fusion + Preliminary Segmentation` and carries the
  step's one `Tissue Navigator` entry at its right end -- Step0's name and
  Step0's look, no icon, in both steps (user ruling, 2026-09-23). The title
  bar is exactly as tall as Step0's Load bar and sits where it does, so the
  two steps' tabs start on the same line. There is
  no `① ROI / Patch Overview` heading, no `③ Preview` heading over the picture
  and no `Red=cyto Blue=nucleus` legend -- the two mode buttons say which
  picture is up. `Intensity…` sits INSIDE the `Channels` frame, at its top,
  right-aligned, where Step0 keeps it. No outer scroll area wraps the page.
  The Channels frame's header row IS Step0's (user ruling, 2026-09-23):
  `Show all` on the left, in Step0's look -- the Step1 tick swept over every
  row, so it means exactly what ticking each row means, and the nucleus is
  left alone -- in the place Step0's `Method ▾` takes and as wide as Step0
  draws it, and `Intensity…` in Step0's exact look right after it, as in
  Step0 (compact, third round). The frame is titled `Channels`, as in Step0.
  There is no `Nucleus: … (weight …)` line and no `Unsaved fusion changes` /
  `Fusion settings saved` or ROI/patch summary. `Save Fusion Settings` (no
  icon) sits in the page's bottom bar where `← Back to Step 0` was -- that
  button is gone from the screen. It is as wide as the Channels frame and
  directly under it, following the column as its handle is dragged, and as
  tall as the BORDER of Step0's Per-Channel Decision frame (not the title
  above it), level with that border. It belongs to the `Fusion` tab
  (block B3, user ruling 2026-09-27): while `Pre-segmentation` is up it is
  hidden and its place is kept, so nothing below moves. The Channels frame
  takes the column's height, and the two steps' Channels frames start and
  end on the same lines.
  The column behaves as Step0's (fourth round): the same scroll bar. The
  column follows the user's width ALONE (block A9-W1, user ruling
  2026-10-08, for every step with a channel column, replacing ruling 2 of
  2026-09-30): content wider than the column keeps its own layout and is
  covered from the column's right edge -- rows, header row, the frame's
  right edge, the scroll bar and `Save Fusion Settings` alike -- and
  widening the column shows it again. The weight box sits at the row's right edge
  and the slider takes the spare width; a read-only weight (the nucleus) is
  shown (`1.00`) and centred in its box, without arrows. The Viewer tab's Patch row carries the
  `Overlay` / `Fusion` mode buttons and then the ROI blocks at its right
  end -- there is no row above it for the mode buttons -- and no status row
  under it: `Loading patch…`, `Loading channels…`, warnings and errors go to
  the terminal, and the height goes to the viewer.
  There are no `Load Step0 ROI Result`, `Load Previous Step1 Session`,
  `Save Session` and `Update` buttons (user ruling 2026-12-24): entering
  Step1 reads Step0's result and the last Step1 session, and Step1 saves its
  session, by itself. `Load weights` restores a session's channels only.
* **Step1's `Pre-segmentation` tab** is three titled frames, `Patches`,
  `Methods` and `Results` (user ruling 2026-09-25), in the look of the
  old controls' boxes. The old Phase1 / Phase2 controls that followed them
  are kept but not shown since block E (user ruling 2026-09-25). Step1's
  bottom button is `Generate DAPI input zarr` for every method (user ruling
  2026-11-10, docs/v17_step1_generate_decouple_plan.md): enabled by saved
  fusion settings alone, no pre-segmentation needed; it saves parameters
  only for a result chosen with `Use` (old Phase 2 parameters, an old
  session's included, are never saved). Step2 then takes those parameters,
  or, after a Generate without a chosen result, `None / Manual default`.
  Step2 asks before a run (`Run anyway` / `Cancel`) when the index
  parameters were found on other fusion settings than the input image's.
* **Step1's `Pre-segmentation` tab** opens with the PATCHES strip (user
  ruling, 2026-09-24; `docs/step1_presegmentation_redesign_plan.md` block
  A1): one tile per patch, showing the patch's name and nothing else, all
  ticked by default -- the ticks say which patches a pre-segmentation run
  takes. No hover text. A ticked tile has a small `×` in its top right corner
  that deletes the patch; double-clicking a tile renames it; both are the
  same edit as in the Tissue Navigator. Under the tiles: `Select all`,
  `Select none` and `k/n selected`; with no patches, the line `No patches
  yet — draw them in Step0 or the Tissue Navigator`. The tiles wrap, and past
  three rows the strip scrolls instead of growing. `Random…` sits on its own
  line under them (block A2, user ruling 2026-09-24): count, width and height
  in a small dialog; the patches are drawn inside the ROI polygon, or in the
  tissue without an ROI -- in a TMA project with a saved Regions result,
  inside the selected cores, each core in turn, clear of the exclusions
  (F4-2) -- never more than 40 % blank and never overlapping, and
  join the patch list as drawn ones do. With several ROIs (user ruling
  2026-12-23) the count is the total, shared evenly, at least one per ROI,
  hidden ones included; what an ROI has no room for goes to the others. One
  that would overlap a patch added meanwhile is left out and counts as
  missing. Only a shortfall, or an ROI that got none, is announced.
  With a Regions result the results summary has a second line (F4-2):
  `Regions: n cores` (plus how many ticked cores do not run, listed in the
  terminal, and `a newer Regions result exists` after a later Save); a run
  of a TMA project without a usable Regions Save is refused in a message.
  `Delete` beside it deletes the TICKED patches after one confirmation
  (user ruling, 2026-09-24): with `Select all` that is every patch; with no
  tick it is disabled. There is no separate "Delete all".
  Under the Patches strip is the METHODS part (plan block B, user ruling
  2026-09-24): a `Methods` caption, one block per method (its name, a summary
  of its values, its combination count, `Edit`, `×`; `No method yet — add one
  with +` when empty), then `+`, `Save plan`, `Load plan…` and the line
  `Total: k patches × m combinations = N tasks`. `+` opens the method dialog:
  the methods the seg_runner engine runs (HQ / HQ2 / CDS were removed,
  Windows plan W2; Mesmer disabled with the reason where its model is missing), comma-separated values for a list
  parameter, one value otherwise (the StarDist model is fixed and read-only,
  block M), each field checked as typed, the live
  combination count, Save / Cancel. A method already in the plan asks to
  merge (R9, revised 2026-09-24): Yes merges, No keeps the new values as a
  block of their own. `Edit` may change the method as well. `Save plan`
  keeps every patch (position and size) and the ticks; `Load plan…` asks
  whether to bring the patches back, and when there are patches already,
  whether to replace them or keep both. Everything is asked and checked
  before anything changes; without the patches the methods still load. A plan
  patch with exactly the rectangle of one already there is not added again
  (its tick goes to that one), and the selected patch stays selected. `Run`
  and `Save plan` wait until edited patch positions are saved (about 6 s at
  most); if that fails nothing starts and a message says so. All ROIs
  together are the image (user ruling 2026-12-23): the patch list, `Run`,
  the results, `Use` and the plans cover the patches of every ROI, hidden ones included; only the
  pictures of a hidden ROI's patches are not laid out.
  Under the total are `Run` and `Stop` and a progress line (plan block C,
  authorised 2026-09-24): Run is off while a run is going (said, not
  silent) and asks first above 10 tasks; Stop cancels what is left. Under
  them is the RESULTS part: a `Results` caption, what is in use, and one row
  per combination of the current run (method, its parameters excluding split cells by nuclei,
  cells, cells from a nucleus and nuclei shared; methods without nuclei show only cells;
  nonzero failed / cancelled counts, `out of date`, and `Use`; user ruling 2026-12-17). A LIST ONLY --
  no outlines until the montage view (block D, user ruling (a)). A result
  arriving is never a choice: Save stays disabled until the user presses
  `Use`, and a choice that goes out of date (other pixels or other saved
  Fusion settings) is dropped and Save is disabled again.
  Each row also carries how that combination draws on the montage (block D
  step 2, user ruling 2026-09-25): `Cells` / `Nuclei` (greyed where the
  method makes no such mask), a colour swatch, and a `▾` menu with the line
  width (1 / 1.5 / 2 / 3 px) and dashed cell / nucleus outlines; under the
  `Results` caption, one `Cells` and one `Nuclei` tick (user ruling
  2026-09-25, replacing All / None): ticked shows that kind for every box,
  unticked for none, off at first; half-ticked when the boxes disagree, and
  a click from there shows them all. Each row is framed like a Methods block
  (the same grey border; green while it is in use). Outlines start
  off, in a fixed palette; they are left out while cells are smaller than
  about 3 screen pixels; a failed patch is tagged `failed`, a patch with no
  cell `0 cells`. Many rows scroll rather than squeeze. The rows start at
  the top of the `Results` frame and go down; spare height is below them
  (user ruling 2026-09-26).
  `Save plan` and Step1's `Save Fusion settings` say when they worked
  (user ruling, 2026-09-24), not only when they fail.
* **Patch names** (user ruling, 2026-09-24; plan block P) -- a patch keeps
  its id for life and every view shows its NAME: a new patch is `P<n>`, one
  after the highest `P<n>` there is now, `P1` when there is none (user ruling
  2026-12-24), until the user renames it (double-click its row in the Tissue Navigator's patch list, or
  its tile in the Patches strip). In the Tissue Navigator, ROI and patch rows
  also rename via right-click → `Rename`; ROI rows rename on double-click.
  There is no pencil button, navigation-mode instruction line or bottom status
  line; edit refusals and load errors use the existing hint area. Deleting a patch renumbers nobody, and an
  id is never reused (its colour follows the id, not the name). The navigator's patch list shows the name alone.
* **Step0 save dots** (2026-12-19) -- all ROIs show the same ○ for unchanged, yellow ● for unsaved changes and green ● for saved changes; correction decisions and their effective parameters are shared by all ROIs. Hiding all ROIs keeps the last dots. The nucleus keeps ★. After reopening a workspace, a window previously saved with Auto shows ○ if there is no draft adjustment marker. Manually entering exactly the seed value still counts as an edit.

* **Step0 row** -- tick, correction state slot, swatch, name, preview-method
  combo. THE TICK IS THE PICTURE (user ruling, 2026-09-17): a new slide shows
  the nucleus and no marker, and clicking a row or ticking its box shows THAT
  marker and takes the one that was showing off -- Step0 draws one marker at
  a time. The nucleus is a reference layer with a switch of its own and is
  untouched by either gesture. Step1 is not affected: its tick is the fusion
  command and it shows as many channels as the user ticks.
* **What a step keeps to itself** (user ruling, 2026-09-16; Step1 <-> Step3
  revised by block 2b, user ruling 2026-09-26) -- the display tick and the
  current channel are PER STEP for Step0 and Step2: ticking or selecting in
  one leaves every other step's own answers untouched, and each gets its own
  back on return. **Step1 and Step3 are ONE scope**: they share their ticks,
  their current channel, the weights and the fusion draft, so a fusion built
  in Step3 against the mask is the one Step1 runs again; a Step3 edit is saved
  in the session exactly like a Step1 edit, and the committed snapshot moves
  only when the user saves in Step1. Step2 does not start empty: the first
  time it is opened, and the first time after Step1 commits again, its ticks
  are SEEDED from Step1's committed snapshot -- the channels that snapshot
  enabled, an explicit `0.0` included, and never a channel disabled with a
  weight still in its history. Never from Step0, and never from an
  uncommitted draft. Afterwards Step2's ticks are its own and write back to
  nobody -- and that separation reaches the PAGES, not only the store:
  Step0's consumers act on Step0's scope, Step1's (and Step3's) on Step1's,
  and a page replays its own answers once when its scope comes back on
  screen. A session names the scope it restores, so a Step1 session reloaded
  from Step0 leaves Step0 untouched. Colour, Min/Max/Gamma, the channel order
  and names stay shared, and so do the dock instance, its rows (which are
  therefore the same widgets in every step), its search text and its scroll
  position. Fusion participation and weights belong to Step1's scientific
  draft; Step3 edits that same draft. Entering a step is a redraw, never a
  command: no tick, no weight, no fusion revision and no session save comes
  out of it. The Tissue Preview in Step3 composes Step1's live context.
* **The channel column's width** -- ONE share of the page, with two handles:
  dragging Step0's or Step1's moves both, and a window resize keeps them
  together because the share is normalised. Step0 is written through its own
  left-column mechanism so its hidden peer splitter stays at the same width.
  Block A1b S1-S3 (user rulings 2026-09-30): the pages built on the page
  frame with columns (Step0, Step1, Step2, Step3) show ONE PIXEL WIDTH.
  Block A9-W1 (user ruling 2026-10-08): that width is the user's share and
  nothing else -- no page's content widens it or is written back into it
  (Step0's hidden peer splitter follows the width but never widens Step0) --
  and every column holds ONE floor, the hard floor of 120 px
  (`step_frame.CHANNEL_COLUMN_HARD_FLOOR`), below which content is covered,
  not avoided. Every framed page opens at ONE FIXED SHARE, 0.278 of its
  width (`step_frame.CHANNEL_COLUMN_OPENING_FRACTION`, the value Step0's old
  4/3 rule measured), until the user drags; so entering a page, loading a
  slide or visiting Step0 never moves the column.
* **The page frame** (block A1b, user ruling 2026-09-30;
  `docs/v16_A1b_application.md`, `ui/step_frame.py`) -- every step page is
  one `StepFrame`: a title slot, one tab row (left tabs over the left
  column, right tabs over the right column), the two columns, a fixed-height
  tool row at the top of each right tab, and a fixed-height bottom slot. All
  of it comes from ONE `StepFrameMetrics` (page margins 6/6/6/11, spacing 4,
  tool row 25 px, title and bottom heights taken once from Step0's load bar
  and Per-Channel Decision frame, measured when Step0 assembles its frame).
  The frame knows no step. S1 + S2: Step0, Step1 and Step3 are on it --
  every part of the three pages occupies the same window rectangle to the
  pixel (`tests/test_v16_frame_lock.py`); Step1's Reset / Load weights row
  has no extra inset any more (as in Step3); Step3's `← Back to Step 2` row
  is the bottom slot's height. Step0's work area is two tabs,
  `Background Correction` (the Channels column) and `Viewer` (its toolbar is
  the tool row, the full image / compare area below); Per-Channel Decision
  and `Save` are the bottom slot, Decision under the Channels frame's left
  edge; its Channels frame has Step1's 4 px margins. S3 + S4: Step2 is on
  it -- tabs `Parameters` (the parameter panel) and `Tile Status` (tool row
  = `Tile Status Overview`, then the overview and progress), `← Back to
  Step 1` | Run | Stop in the bottom slot; Step4 is the frame's WIDE mode --
  the same title slot and bottom slot, a blank tab row, and ONE slot where
  the other pages have their two columns and the handle, holding Step4's
  single column as before. Every page's title is a left-aligned title bar
  as Step3's (Step2, Step4: no button on its right).
* **Step2 rows** -- tick, swatch, name. Nothing else. **Step3 rows** are
  Step1's rows (block 2b): tick (the fusion command), swatch, name, weight.
* **Step3's page** (block 2c-1, user ruling 2026-09-26) -- Step1's layout
  and look, the channel panel and the viewer only: the title bar with
  `Tissue Navigator`; LEFT, the `Fusion` tab with Step1's `Channels` frame --
  `Show all` (Step1's sweep) and `Intensity…`, the rule, `Reset weights` and
  `Load weights`, then the one dock with Step1's rows, in a host of Step3's
  own; RIGHT, the `Viewer` tab with ONE row over Step3's viewer (plan step
  3, user ruling 2026-09-27: one row, never two) -- Step1's patch strip (the
  SAME component, `ui/patch_strip.py`: `Patch ▾` listing every patch, at
  most seven inline buttons in the patches' own colours, no load glyphs; a
  click lands Step3's viewer on the patch and is THE patch selection, the one
  Step1's strip marks and its session keeps), then the `Overlay` / `Fusion` pair (the
  SAME mode as Step1's pair), then the shared ROI strip at its right end. `Results…` sits at the right
  of the TAB BAR's row, beside the `Viewer` tab and outside its content
  (block S3M, docs/v17_step3_multi_results_plan.md, user rulings
  2026-10-30; it replaced the run drop-down and the `Cell mask ▾` /
  `Nucleus mask ▾` buttons). It opens ONE non-modal floating tool window,
  `Segmentation results`, above the main window; closing it only hides it.
  Step3 is a GENERAL RESULT VIEWER (block B3): the window has one row per
  entry -- the finished Step2 runs of EVERY ROI workspace of the project
  made on the open slide (the current workspace's first, the others newest
  first, labelled `[workspace · time]`; a run of several ROIs is one row per
  ROI, each shown on ITS OWN region) plus any run brought in with `Load…`
  at the window's top (accepted only when made on the open slide, else the
  hint says `Not loaded: …` and why). Each row, as Step1's Results rows: its
  title (the run's display name `MM-DD HH:MM · <summary>`, or `method ·
  date time` when it has none) and upstream tag, a red `×` where the run may
  be deleted, `Use` (the run Step4 quantifies, all its ROIs, and the TMA cores follow;
  the `In use` row has Step1's green frame; `Use` ticks nothing), a `Cells`
  and a `Nuclei` tick (greyed when the record has no such mask), each
  followed by a swatch opening that mask's panel -- 7 preset colours and
  `Custom…`, `Opacity`, `Width` 1-4, `Solid` / `Dashed` (outline only; no
  fill) -- and a status line of its own (zoomed-out masks being prepared,
  cannot be shown zoomed out, not readable, part outside the current ROI).
  At the top: `Load…`, the "all Cells" / "all Nuclei" tri-state ticks and
  one viewer-wide hint (cut to fit, whole on hover, printed to the terminal
  once per change). Ticked masks are drawn except for Hidden ROIs and changed outlines, rows from the
  bottom of the list up (the top row on top), cells then nuclei within a
  row; no limit on how many. Default colours are given once per entry in
  the order first seen (Step1's palette); ticks and styles are kept per
  entry for the session. Once, when Step3's scene first starts, the
  `Use` record's cells are ticked (its nuclei if it has no cell mask); with
  several ROIs every record of that run receives the same default, including
  Hidden ROIs. The picture, masks, cores and exclusions follow ROI visibility;
  all Hidden gives a black picture that still zooms and drags. Choosing an ROI moves the camera to it.
  Coming back to Step3 keeps the ticks as they were. `Load…` ticks every ROI of the
  loaded run's cells (its nuclei if it has no cell mask) and does not `Use`
  it. The viewer is Step3's own (block 2c-2): a
  second Step1 viewer, resident, paused while Step3 is not on screen (and
  Step1's paused while Step3 is), sharing Step1's camera; a navigator click
  moves the viewer of the step on screen. Block A1 (user ruling 2026-09-30):
  switching Step0 / Step0.5 / Step1 / Step2 / Step3 keeps the camera exactly -- the same centre
  and the same magnification on the slide (the pages' layouts still differ, so
  the viewer frames are not yet at the same window position: block A1b); the Step1 / Step3 picture covers the ViewBox
  only, with the same 9 px frame as Step0's; resizing the window or a splitter
  keeps Step1 / Step3's magnification (the visible area changes, the zoom
  does not). Step2's picture shares the same camera both ways (user ruling
  2026-12-25) but still never draws the Tissue Navigator's rectangle; without
  its zoomable picture it has no camera. Step0 still fits on a resize. When it cannot open, the slot's
  notice says why. `← Back to Step 2` below. No Save, no pre-segmentation, no
  second patch strip of its own (it shows Step1's). The column joins the one
  channel-column share. A refusal to open Step3 is said in a (non-modal)
  dialog on the page the user is on. The Tissue Navigator in Step3 (block
  S5, user ruling 2026-09-26): the ROIs are Step0/Step1's and FROZEN -- no
  ROI is created, deleted or reshaped there -- while patches are added,
  moved, renamed and deleted there and synced everywhere, exactly like
  Step1's patch edits (written through Step0's one writer).
* **Step2's page** (block L2, user ruling 2026-09-25) -- TWO columns: the
  parameter panel on the LEFT, as wide as Step0's and Step1's channel column
  (the same one width, block A1b S3: dragging any page's handle moves all),
  and the Tile Status Overview with the progress on the right. Each
  parameter row's label is exactly as wide as its text and is never cut;
  the control after it gives way (a drop-down shows its choice elided and
  still opens as wide as its items, a box narrows). A horizontal scroll bar
  appears only when the column is dragged narrower than the panel. Short
  names, so the panel fits the column on a fresh start: `Index:` (was
  `Segmentation Index:`), `Source:`, `Method:` and `Version:` (were
  `Parameter Source:`, `Index method:`, `Parameter version:`); ONE `Method:`
  row is on screen -- from the index it is the index's method, and Step2's
  own method box is kept, hidden; the box `Recovery from .npy` (its old
  title is the tooltip); the hints wrap; the tile line has no VRAM estimate
  (it was not accurate). Tile Status (block S2T, user ruling 2026-10-01):
  a run's tile states (running yellow, done green) are drawn ONLY while the
  Rows / Cols boxes show the run's own grid; changing them during a run
  shows the new grid with no state at all (the run is not affected), and
  changing back shows every state recorded so far. While a run computes,
  a line under the tile line reads `Running grid: R×C — its progress shows
  on this grid only`. Under Overlap, the checkbox `Skip tiles without
  tissue` (off by default; locked while a run computes): ticked, the tiles
  whose read window (with its overlap) holds no tissue on the slide's ~16x
  level are PROPOSED, but ticking skips nothing (user, 2026-11-09): every
  tile starts segmented and `Skip all empty` applies the proposal. A skipped tile (user request 2026-11-08,
  `docs/v17_step2_skip_tiles_ux_plan.md`) is filled with translucent purple
  and bordered with a 4 px solid purple line, before and during the run; a
  tile WITH tissue the user chose to skip is also hatched (it stays hatched
  during the run); the running yellow and done green borders are drawn over
  the purple. The same in Tile Status and the zoomable DAPI picture. A
  click on a tile toggles it at once -- back to segmenting without a
  question, skipping a tile WITH tissue only after the `Skip a tile with
  tissue` Yes / No question. While Shift is held (in both pictures) tiles
  are only COLLECTED, never asked about (user, 2026-11-09): Shift + click
  collects one tile toggled (a second Shift + click takes it back out),
  Shift + drag boxes several -- all skipped when the start tile was
  segmented, all restored when it was skipped; collected and boxed tiles
  are framed white and show the result. Letting go of Shift commits
  everything at once, with ONE question (`Skip tiles with tissue` / `Skip a
  tile with tissue`) naming the collected tiles that hold tissue (No: those
  stay segmented, the rest is applied); a plain click first commits what
  was collected. A box being dragged and the collected tiles are dropped by
  a grid change, unticking, a run or a button. Under the checkbox, while it is ticked, two buttons:
  `Skip all empty` (apply the proposal, the user's changes cleared) and
  `Skip none` (every tile segmented), both locked while a run computes; a
  line under them counts the tiles left out; changing Rows / Cols / Overlap
  recomputes the proposal and resets to nothing skipped (the line says so
  when something had been skipped). The Tile Status overview's long side is at
  most 4096 px (was a fixed 1/32). The
  public `Channels` panel is NOT shown in Step2: its frame and the dock
  mounted in it are kept, hidden, not deleted; Step2's own ticks are kept.
  The Input Data line under `Load zarr info` names no config file (block
  U1, user ruling 2026-09-26: Step1 writes no fusion_config.json).
  Block M (user ruling 2026-09-26): ONE `GPU:` row (`Use GPU if
  available`) for every method, manual or from the index -- unticked, the
  engine runs on the CPU. Mesmer shows Step1's parameters only
  (`maxima_threshold`, `interior_threshold`, `image_mpp`,
  `postprocess_min_size`); nuclear_channel, membrane_channels, input_mode,
  use_gpu, tile_size, overlap, batch_size, normalize_input and the
  percentiles are gone, and so are the `tile size` / `batch size` rows. The
  StarDist model is shown, read-only (`2D_versatile_fluo`). Run on a params
  file with settings the engine does not use lists them with the reason;
  the buttons are `Run per contract` and `Cancel` only. Block A0.5 (user
  ruling 2026-09-29): when the engine a Step1 hand-over would run on has
  another behaviour version or another model than the one the Step1 result
  ran on, a `Segmentation engine` warning lists each difference before the
  run; the buttons are `Run anyway` and `Cancel` only, and the confirmed
  differences are recorded with the result. No dialog when nothing differs,
  and none for a Step1 result from before block A0.5 (recorded only).
* **Step4's page** (block S4-1, user ruling 2026-09-27) -- one column (the
  page frame's wide slot, block A1b S4).
  For a multi-ROI run, `Region:` defaults to `All ROIs (N)`, including hidden ROIs, with the inclusion note and any skipped ROI reasons. Individual ROIs remain selectable. The source count sums the selected ROIs; nuclear options require nuclei in every selected ROI.
  `Input Files`: `Run:` (a Step2 run folder + Browse) and `Region:` (the
  run's regions; disabled when it has one), both handed over from Step3's
  `Use` record when Step4 opens; `Slide:` read-only (the run's own slide -- there
  is no OME-TIFF field any more), a one-line source summary (`N labelled
  cells · C channels: R raw, K from Step 0's correction`, or `nuclei (this
  result has no cell mask)`), and a red reason line when the run cannot be
  quantified (an old run without a label store, another slide, a missing or
  mismatching Step0 corrected product) -- then `Extract Features` is
  disabled. `What to quantify` (block S4-2, user ruling 2026-09-27; it
  replaced `Intensity Statistics`): four groups, open by default, each folded
  by the arrow on its title line -- `Statistics` (Mean, Sum, Std dev, Min,
  Max; all checked by default; under them `Distribution (slow):` Median, P90,
  P95, Gini, unchecked, and -- only while one of them is checked -- a
  checkable list of the slide's markers, none checked; with a distribution
  statistic but no marker `Extract Features` is disabled and the outputs line
  says to choose markers; block S4-3), `Expression regions  (for the expression
  values only)` (Whole cell -- `Nucleus` for a nuclei-only result -- always
  on and greyed; Nucleus, Cytoplasm), `Features` (Expression always on and
  greyed; Morphology, checked; Nuclear summary), `Outputs` (h5ad always on
  and greyed; CSV, unchecked -- written only when checked; SpatialData,
  unchecked -- ticking it without a usable Python that has spatialdata opens
  a file chooser for one, remembered; a cancelled or unusable choice puts the
  tick back off; docs/v17_spatialdata_export_plan.md). Nucleus,
  Cytoplasm and Nuclear summary are greyed with the reason in the tooltip
  when the result has no nuclei beside its cells, and checked by default when
  it has; the user's choice is kept while the same result stays chosen. An
  orange `Risk:` line appears when a result made before Step 2's tile-seam
  fix is quantified with nucleus / cytoplasm / nuclear summary (it does not
  block the run). No Median / 90th percentile. `Output`: the folder (default
  `<workspace>/step4/quantification_runs/<run>/<region>/`, editable) and the
  prefix; one line names the output files (h5ad, `_provenance.json`, the CSV
  and `.spatialdata.zarr` when checked) and says `X = cell mean` (the primary region and the first
  checked statistic). Progress, `← Back to Step 3`, `Batch...`, `⏹ Stop`,
  `▶ Extract Features` as before. The `Batch...` dialog has `Also write CSV`
  next to its statistics, unchecked.
* **Step1's Save progress** (block L1, user ruling 2026-09-25) -- the modal
  progress dialog alone (with Cancel). The bar that used to sit at the
  bottom of the page is kept, hidden, and never shown; its words go to the
  terminal.
* **Top step bar** -- the sole button exception is the Settings gear at the far right, with exactly `Update`, `Light/Dark` (G1, user ruling 2026-12-19) and `Export settings…` (v17L, approved by the user) as menu items. Three other buttons were added there and none was asked
  for; the last of them was a second `🗺 Tissue Preview` beside the one Step0
  already has next to Load.
* **Step0's Channels panel** -- a `Method ▾` button at the top. Its popup
  carries TopHat and cuCIM as lit-or-not toggles with their own parameter
  beside each (radius, sigma), and a `Save` that applies the pair to every
  correction-eligible channel. Both lit = both, neither = original. There is
  no separate `Method Parameters` box: those two numbers live here.
  EVERYTHING IN THE POPUP IS A DRAFT -- the toggles AND the numbers. Nothing
  recomputes until Save. Save applies the METHOD first and then BOTH numbers:
  a parameter is a setting, so an unlit method's number is remembered too --
  what an unlit method does not get is a computation.
  No `Show all` on screen (user ruling, 2026-09-23): Step0 draws one marker at
  a time. The control is kept, hidden, not deleted. `Method ▾` leads the
  header row, where Step1 has `Show all`, and `Intensity…` follows it right
  away, where Step1 has it. No status line under the
  channel list -- no `Ready.` and no run messages -- and the list moves up
  into its place.
* **Step0's Background Correction workspace** -- no `Quantitative Metrics`
  panel (user ruling, 2026-09-23). The patch selector is Step1's -- a
  `Patch ▾` menu with every patch and at most seven inline buttons -- at the
  left end of the viewer's toolbar, before `Original | TopHat | cuCIM`; there
  is no `Preview Patch` box. `Per-Channel Decision` is laid out across one
  row at the bottom, left of `Save`, and nothing else sits under the
  picture. Its four groups -- parameters, method, `Apply`, status -- are
  spaced apart; its frame ends right after the status line, which is as wide
  as the longest `Saved: <channel> <method> (r=…, σ=…)` the slide can produce
  plus one `Background Correction` tab (fifth round), and keeps that width
  (longer messages are elided, whole in the tooltip).
  No `Remap: …` line. There is no status line under `Save` (no `No background
  correction applied …`).
* **Step0's Full Image toolbar** -- no `Compare current center` (a right-click
  opens the comparison and Esc / a right-click leave it), no `Reopen full
  image`, and no `downsampled ×N preview` banner over the picture.
* **Step0's Load row** -- the project's own status. A patch geometry save that
  worked announces nothing there. Once a workspace is open it ends with
  `Workspace: <workspace id>` (block A6 W1). `Apply settings…` stands directly
  right of `▶ Load` (v17L): enabled with a loaded slide, disabled while Step0
  saves or a job computes.
* **Settings reuse** (v17L, approved by the user) -- the gear's `Export
  settings…` (with a loaded slide) writes what is on screen now, unsaved edits
  included, to one file; Step0's `Apply settings…` puts such a file on the open
  slide. Both dialogs list Background correction, Intensity, Fusion,
  Segmentation and Step4 statistics with a tick each; a part never set is a
  greyed `not set` and is not exported. ROIs, cores, patches, the tile grid,
  the choice of tiles to skip and Step4's file prefix are never carried.
  Channels are matched by exact name, never guessed; one that is not found is
  given a channel of this slide or `Leave out` before `Apply` is enabled, two
  never the same one, the nucleus channel has no `Leave out`, and a marker
  never goes on this slide's nucleus channel. A channel only the new slide has
  takes no part in the fusion and gets no background correction; its Intensity
  stays. Another pixel size or data type is a warning line; every number is
  applied unchanged. Applying computes nothing and keeps every result: Step0
  is filled at once (the correction still waits for `Save`), Step1, Step2 and
  Step4 when they are entered; from then on the user's edits win. In a
  workspace with applied segmentation settings a Generate without a chosen
  pre-segmentation result puts Step2 to those instead of the software default;
  a chosen result still wins. A file that cannot be used says why in one
  message and changes nothing.
* **Step0's workspaces** (block A6 W1-W3, user rulings 2026-10-01 / 2026-10-02)
  -- `▶ Load` into a project that already has workspaces of the same slide
  (A3 `slide_id`, not the path) opens one: the only one directly, several
  through an `Open a workspace` chooser (with `Start a new workspace (open
  none)`). Block RM (docs/v16_run_model_application.md, user rulings
  2026-10-03; it replaced data versions): one row per workspace, newest
  first, each followed by a row per Step0 result (correct run) of it,
  newest first (`      Step0 result  <MM-DD HH:MM · …>`, the one being
  edited tagged `editing`). Every Step0 result row starts with a red `×`:
  it moves that result AND every run made from it (pre-segmentations,
  fused images, Step2 runs, Step4 results) into `<project>/.trash/` after
  one confirmation listing all of them, downstream first (deleting the
  result being edited says Step1 and Step2 cannot be used until Step0 is
  saved again); trash entries are removed 30 days after the deletion, when
  a project is opened. There is no `Empty trash` button and no Restore.
  Nothing is deleted while a Step0 Save, a pre-segmentation, a Generate, a
  Step2 run or a Step4 extraction runs; a move that fails stops the deletion
  there and says what moved and what stays. A project written before block
  RM is not opened (`Not a project of this version`) and not written. The
  chooser is shown even for a single workspace (ruling 2026-10-03), the
  newest preselected so Enter opens it. Its region, patches, channel decisions, parameters and Intensity
  come back, so an unchanged Save says `No changes. Nothing saved.` under
  `No changes`. A successful Save says `Saved!` and lists nonempty remap,
  tophat and cucim channel groups; it does not ask about raw channels.
  `Save` writes the open
  workspace; the `▾` joined to its right holds one item, `Save as new
  workspace`. A Save whose analysis region differs from the open workspace's
  asks first: `Save as new workspace` (default) / `Overwrite this workspace`
  / Cancel. Ordinary new workspaces and Step0 Save as start with empty Regions.
  Save as is offered only in Step0 and retains the existing new-workspace
  and Step0 recalculation behavior.
* **Step4 while it computes** (block A6 G4) -- every control of the page is
  disabled except `⏹ Stop`, and each gets its own state back afterwards. Combined runs report ROI progress and the completion title includes the ROI count.
  The Batch dialog's Close during a run stops the current sample, waits for
  it (`Stopping…`), then closes.
* **Step2's old-run line** (block A6, user ruling 2026-10-02) -- under
  `Progress`: when a run started for another workspace / dataset is still
  computing (or has just ended), one amber line says so with the folder it
  writes to; that run's progress and tiles are never drawn on the page.
* **Step4's hand-over line** (block A6) -- a run chosen in Step3 while Step4
  computes is announced in one amber line under the progress and opened when
  the extraction ends.
* **Step3's result rows** (block A6 W4; block RM) -- each row's title is
  followed by its upstream tag (the fused image it was made from);
  whole in the tooltip.
* **Step1's fusion Cancel** (block A6 G1) -- the progress dialog stays, says
  `Stopping…` with Cancel disabled, and the page unlocks only when the job's
  thread has ended.
* **Weights** -- edited in Step1's rows, and in Step3's, which are the same
  rows (block 2b). There is no separate weight window.
* **Intensity** -- the shared window, opened from Step0's and Step1's own
  existing entries, and from Regions' `Channels` tab (Regions' own current
  channel, user ruling 2026-10-20). In BOTH steps that entry lives inside the `Channels`
  frame: it edits the selected channel, so it belongs with the channel list.
* **Step 0.5: Regions** (user rulings 2026-10-17/18;
  `docs/region_qc_module_plan.md`, `ui/regions/`) -- replaces F3's
  stand-alone TMA page and its `○ TMA` entry. Reached from the step bar's
  LABEL `○ Step 0.5: Regions` between `Step 0` and `Step 1` (a label like
  theirs, not a button), only after Step0's Save (the same handoff
  readiness as Step1; a refusal is said in a message box). The page is the
  stack's last page (after Step1.5), so the steps keep indices 0-4; its
  internal step id is 5. A framed page: title bar `Step 0.5 — Regions` with
  `Tissue Navigator` (as Step1's / Step3's; a click lands the Regions viewer
  whatever tool is in use; ROIs and patches read-only there) and the slide /
  study, the saved line (`Saved hh:mm · n open · unsaved changes`; its
  tooltip lists what is still open), `Revert to saved` and `Save` (user
  2026-10-18: Save at any time, never refused for unfinished work, including unclassified masks listed as non-blocking open issues, one
  result per workspace replaced by each Save; no versions, no lock); left tabs `Channels` (the one channel dock with
  display-only rows, as Step2's: Regions has its OWN ticks and current
  channel, seeded once per dataset from Step1's current ticks; a tick only
  shows -- every ticked channel at full strength in Overlay -- and never
  changes Step1's fusion or Step1's ticks; colours and Intensity windows are
  shared as in every step (user ruling 2026-10-20,
  `docs/f5_tma_display_plan.md` §13) -- and `Intensity…`) and `Cores` (`Choose map sheet…`, `Find
  cores`, the numbering panel -- `Start` / `End` record boxes you can type
  into (any part of the position or donor matches) or pick from, no order to
  choose (records run start to end: along a column, a row, or by position),
  the cores taken in the order selected (`Select ▸ Click`, Shift+click for
  more) or lined up (`Select ▸ Line`, available in every tab; numbering only in Cores with an attached matching map);
  `Reverse`, `Confirm`, `Cancel`; the preview lists the records in order,
  each with the number of the core that gets it, and the viewer labels each
  core `1 → X1-Y01`; Reverse turns only the numbers round (1 2 3 -> 3 2 1,
  in the list and on the viewer), never which core gets which record (user
  2026-10-19: to give the records the other way round, swap Start and End);
  the core table has one search box and editable Position cells for numbering
  and Custom, and one tri-state `Select all` for visible Run rows. Bound
  positions allow Donor / Sample edits after confirmation; overrides apply
  to the current workspace, enter later analyses only after Save, and do not alter
  historical results or the original map. In an ROI these edits are limited
  to intersecting bound cores. Formal exclusions are numbered with Start =
  End and Confirm, then set a Custom label in the core row. A core-origin
  exclusion may instead have its reason cleared to restore the core, subject
  to the existing ROI restriction, then be edited in that row.) and `Exclusions` (R3: the
  mask and exclusion list -- number, reasons, channels, area, core --;
  masks have no exclusion effect until Blur, Fold or Other is chosen;
  the reason boxes `Blur` / `Fold` / `Other`, `All channels` + `Channels…`
  (a channel checklist dialog) and `Note`); right tab `Viewer` whose tool
  row is, after `Patch`, three drop-down buttons and two icon buttons, with the ROI blocks at the right end
  (user 2026-10-18, docs/regions_tools_redesign.md §9): `Select ▾`
  (`Click` -- Shift+click adds / removes --, `Rectangle`, `Ellipse`,
  `Polygon`: the shapes whose centre is inside; `Line` for ordered selection in every tab, including shapes crossed by the line;  with `Click` the one
  selected shape has Photoshop's free-transform box -- drag inside to move,
  a handle to resize (Shift keeps the ratio, Alt about the centre), just
  outside a corner to rotate (Shift: 15°), Ctrl+corner to distort; a
  dashed preview until Enter, Esc cancels it; drag a selected outline edge to
  insert and move a vertex, with handles taking priority; a pending transform
  keeps control until Enter or Esc), `Mask ▾` (`Circle`: an
  ellipse through the press and the pointer, diagonally opposite (the press
  stays on the outline), Shift a circle on that diameter, Alt from the
  centre; `Polygon`: a vertex at each press; `Vertex`; a shape
  drawn in a full-slide workspace without a map is its own core; with a map study or in an ROI it is unclassified),
  a click on the button opens its menu, the lit one reads e.g.
  `Select: Rectangle ▾`, `Select: Click ▾` is lit on opening and there is no "none"
  item (Esc turns the tool off); `Region ▾` (in Cores or Channels, two or more selected pieces:
  `Group (same core)` or `Union (fuse outlines)` -- they must touch; the
  smallest number stays, a dialog names the numbers released; in Exclusions,
  Merge joins same-class masks with matching channel scopes and Subtract
  removes their intersection from both); `↶` / `↷`
  (undo / redo). No outline toggle, no Prev / Next. Selection covers pieces and masks across tabs; unclassified masks are editable across tabs, while ROI core pieces are selectable and read-only and classified exclusions are edited in Exclusions; Line and
  Circle are drags, so while one is lit a left drag never pans; the wheel
  zooms unless a drag is under way (during a Line drag it sets the band
  width); with no tool or `Select: Click` a drag on blank ground pans, and
  Space held pans with any tool. Ctrl+Z steps back one level (the
  half-done gesture, then an unconfirmed numbering, then the last edit)
  and keeps the tool; Delete removes selected shapes across all three tabs and types in one undoable edit. In an ROI, selected pieces of an intersecting core can be deleted without a dialog; an unowned piece is checked on its own. Out-of-scope pieces remain and a status message explains. Read-only documents cannot be changed. Over a third
  resident Step1 viewer with a
  transparent overlay (outlines, labels, the numbering line). Right-click
  menus on a shape (an exclusion: `Delete exclusion`; a
  piece: `Delete`, `Make exclusion ▸ Blur / Fold / Other`, no `Leave out…`;
  in the Exclusions tab `Select ▸ Click` picks core masks too, and masks
  selected in either tab stay selected across it: ticking a reason there
  makes them exclusions; unticking every reason returns a native exclusion
  to an unclassified mask, or restores a core-origin exclusion to a core mask
  (back into its core when that is still there; in an ROI workspace restoration
  is refused)) and on a table row as in F3. `Revert to saved` and
  Merge ask for confirmation. Reasons classify selected unclassified masks and eligible core pieces in one undoable edit; a numbered core conversion warns about released positions or review. Numbering an exclusion creates an independent core. Pure hand drawing can be attached to a map and numbered from the table, Click or Line.
  Only Regions → Step1 / Step2 checks unclassified masks from the current workspace: after confirmation they become unnumbered cores on a full slide, or Other exclusions in an ROI, and are formally saved. A study without an attached map asks for Attach and stays in Regions. Other unsaved changes are listed separately for explicit save-together confirmation; the object list uses canvas labels in the details. Wait for Find cores to finish; if the draft changes during confirmation, stay and confirm again. Cancel stays on the page. Unclassified masks have no downstream effect until classified. No new permanent controls or windows.

  **Regions B display (2026-12-17):** Core outlines use the Step1 run
  colours; with an attached map unnumbered cores have dotted outlines.
  Line-selected objects have dashed outlines and a white halo. Selected
  cores rise together in their original stacking order. A core has one
  centred label, based on the geometry of all its pieces; ordinary labels
  appear at 60 logical pixels, while selection reveals smaller labels. Labels
  scale from 10 to 16 pixels (at least 12 when selected). Number previews
  appear only for a valid pairing. Transform previews move the core label.
  Outside every ROI, cores remain yellow and retain their outlines and labels;
  what lies only in Hidden ROIs is not drawn.

  **ROI-TMA ruling (2026-12-17):** Each workspace has its own Regions document, map, candidates,
  numbering and Run settings. Step1 and Step2 use that workspace’s formal
  result; content in another workspace cannot change its analysis domain. In an ROI, Choose / Attach
  map, Find, numbering and Run are available for intersecting objects; the
  piece menu permits Remove number and Confirm number. Geometry, QC and
  missing remain restricted, and a number held outside the Shown ROIs cannot be
  taken there. One Find covers every ROI of the workspace, hidden ones included, and appends candidates without replacing existing annotations (2026-12-23).
  An ROI's analysis mode follows cores intersecting its actual pixels in the
  latest Save: with a map it is TMA, without one it is cores; without an
  intersecting core it is the ordinary ROI domain, including its formal
  exclusions. A core mode with no eligible cores never silently expands to
  the ROI. Full-slide rules remain unchanged. Thus a TMA and a tonsil on the
  same slide can be analysed separately; an old ROI previously blocked by
  another area's cores may now run as an ordinary ROI. Step1 sampling and
  Step2's core or grid layout follow that same parent. The earlier wording
  above about ROI pieces being read-only refers to their geometry, not these
  explicitly permitted numbering, Run and Delete operations. With multiple
  ROIs, Regions draws, lists and edits what meets any Shown ROI, whichever is current; what lies only in Hidden ROIs cannot be reached. One Step2 Run
  segments every ROI, hidden ones included, with the same method and
  parameters: an ROI with cores core by core, the others by the grid, each
  with its own cores and exclusions from the one last formal Regions Save.
  An ROI whose cores cannot run is named with the reason before anything
  starts, and is left out only after the user's Yes. While it runs the page
  shows `ROI 2/3 · R2 · grid · 18234 cells so far`, and in every Shown ROI
  each core, or each tile of a grid ROI, takes its own state's colour, as in a
  run of one ROI, kept until the next run (user ruling 2026-12-24).
  Step2's input box says only why an input cannot be found or opened.

## 5. How this rule is enforced

`tests/test_ui_surface_contract.py` fails if any of the removed controls comes
back or if a new top-level window or step-bar button appears. A model's
persistence is not what keeps this rule: this file and that test are.
