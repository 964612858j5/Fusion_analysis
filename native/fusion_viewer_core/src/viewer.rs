//! `ViewerCore`: one Step1 viewer's Rust side, for one raw source. It
//! wires the planner, the reader pool, the CPU cache and the GPU parts
//! together; each of those does its own job (see their modules).
//!
//! Threads: everything here runs on the GUI thread with the GIL held,
//! except the pool's readers. GL calls only happen inside `frame::paint`,
//! `attach_gl` / `release_gl`, with Qt's context current.

use crate::admit::Budgets;
use crate::cache::{Key, Tile};
use crate::clock::monotonic;
use crate::geom::Pyramid;
use crate::gpu_store::Store;
use crate::notify::Notifier;
use crate::plan::{Ch, Planner, View};
use crate::pool::Pool;
use crate::reader::RawSource;
use crate::render::Render;
use crate::trace::Trace;
use crate::vt::{RowParams, Vt};
use std::collections::HashMap;
use std::sync::Arc;

/// Tunables the Python side passes (budgets from `demo_budgets()` and the
/// resource tier; timings from the binding's constants).
#[derive(Clone, Debug)]
pub struct Config {
    pub max_raw_texture_bytes: usize,
    pub max_fine_tiles: usize,
    pub max_fine_bytes_per_channel: u64,
    /// `max_coarse_plane_bytes_per_channel` (None: no limit)
    pub max_coarse_bytes_per_channel: Option<u64>,
    pub max_coarse_tiles: usize,
    /// the CPU cache's two allowances (`STEP1_VIEWER_RAW_CACHE_BYTES`,
    /// `STEP1_VIEWER_CORRECTED_CACHE_BYTES`)
    pub cpu_cache_bytes: usize,
    pub corrected_cache_bytes: usize,
    pub threads: usize,
    /// input this recent: no GPU block is reserved ahead (`top_up`)
    pub input_hot_s: f64,
    /// input this recent: ordinary uploads stop `hot_upload_ms` after the
    /// upload starts (R5; the binding's `input_hot_s` when not given)
    pub upload_hot_s: f64,
    pub hot_upload_ms: f64,
    pub frame_budget_ms: f64,
    pub growth_quiet_s: f64,
    /// byte bound of the reader result queue (`pool::RESULT_BYTES`)
    pub result_bytes: usize,
    /// test only: delay before each read (`pool::Shared::read_delay`)
    pub test_read_delay_ms: f64,
    /// test only: bind at most this many blocks in the single pass (to
    /// reach the sampler-capacity fallback on a small project)
    pub test_block_units: Option<usize>,
    /// test only: request fine tiles channel by channel (the old order)
    pub legacy_order: bool,
    /// R7b B1.1: decoded corrected chunks kept per viewer, carved out of
    /// `corrected_cache_bytes` (0: off)
    pub chunk_cache_bytes: usize,
    /// R6 measurement only: with the trace on, record per paint what was
    /// drawn and what was in hand (`frame::drawlog`); default off
    pub draw_log: bool,
}

mod demand;
mod failures;
mod formats;
mod issue;
mod gate_tiles;
mod gl_life;
pub mod labels;
mod memory;

pub struct Gpu {
    pub gl: glow::Context,
    pub store: Store,
    pub vt: Vt,
    pub render: Render,
    /// what the picture in `final` was composed from (`frame::compose`)
    pub composed: Option<crate::frame::ComposeKey>,
    /// the view and clip `final` was composed for (masks drawn alone use them)
    pub composed_for: Option<([f32; 4], crate::render::Clip)>,
    /// R7a measurement only: this context's GPU timer queries
    pub timers: crate::frame::phase_time::GpuTimers,
}

#[derive(Clone, Debug, PartialEq)]
pub struct DisplayRegion {
    pub id: String,
    pub rect: [f64; 4],
    pub polygon: Option<Vec<[f32; 2]>>,
    pub visible: bool,
    pub rows: Vec<(Ch, RowParams)>,
}

pub struct ViewerCore {
    pub cfg: Config,
    /// what each channel's pixels are (raw / corrected / missing)
    pub sources: Arc<crate::corrected::Step1Sources>,
    pub pyr: Pyramid,
    /// the region `(y0, y1, x0, x1)` (level 0) and as a world rect
    pub roi_world: Option<[f64; 4]>,
    pub focus_world: Option<[f64; 4]>,
    pub whole_slide_raw: bool,
    pub regions: Option<Vec<DisplayRegion>>,
    pub outside_roi: bool,
    pub outside_rows: Vec<(Ch, RowParams)>,
    pub planner: Planner,
    pub pool: Pool,
    pub notifier: Option<Arc<Notifier>>,
    pub trace: Arc<Trace>,
    /// R7b B1.1 (None when off)
    pub chunk_cache: Option<Arc<crate::chunk_cache::ChunkCache>>,
    pub gpu: Option<Gpu>,
    /// the rows drawn, in order (Fusion: a channel may have several)
    pub display: Vec<(Ch, RowParams)>,
    pub smooth: bool,
    /// Fusion (else Overlay)
    pub fusion: bool,
    /// the region polygon (level-0 world x, y), already checked by Python
    /// (`sanitize_roi_polygon`); None: the rectangle alone clips
    pub polygon: Option<Vec<[f32; 2]>>,
    /// the slide's sample type (what a raw channel is stored as)
    pub raw_kind: crate::step1_tile::RawKind,
    pub last_input: f64,
    pub paused: bool,
    /// tiles delivered to the planner and still held by it
    pub held: HashMap<Key, Arc<Tile>>,
    pub frames: u64,
    pub last_error: String,
    /// keys asked for and still owed: only a NEW want is a trace "req"
    issued: std::collections::HashSet<Key>,
    /// R7c step 2: read-ahead keys asked for (kept apart from `issued`, the
    /// picture's own, which failed-read checks look at)
    issued_ahead: std::collections::HashSet<Key>,
    /// test-only fault injection (`fault`); inert in the product
    pub faults: Arc<crate::fault::Faults>,
    /// GL initialisations so far (`attach_gl`)
    pub attaches: u32,
    /// Step3's masks (`label_store`)
    pub labels: crate::label_store::Labels,
    /// Step3's masks planned and read here (R3b; `labels`)
    pub lab: labels::LabelState,
    /// S0-B: the Python sources registered, and their tiles' demand
    pub python: crate::python_source::PythonSources,
    pub demand: demand::Demand,
    /// S0-B: set for one paint only (`frame::paint`'s `trial`)
    pub trial: Option<crate::frame::Trial>,
}

fn read_extent(sources: &mut crate::corrected::Step1Sources, whole_slide_raw: bool) -> Option<[f64; 4]> {
    let focus = sources.roi.map(|[y0, y1, x0, x1]| [x0 as f64, x1 as f64, y0 as f64, y1 as f64]);
    if whole_slide_raw { sources.roi = None; }
    focus
}

impl ViewerCore {
    /// `sources`: per channel raw / corrected / missing and the region
    /// (`build_corrected_manifest`); `raw_kind`: the slide's sample type.
    #[allow(clippy::too_many_arguments)]
    pub fn new(source: RawSource, cfg: Config, sources: crate::corrected::Step1Sources,
               raw_kind: crate::step1_tile::RawKind, budget: usize,
               notifier: Option<Arc<Notifier>>, trace: Arc<Trace>, whole_slide_raw: bool) -> ViewerCore {
        crate::read_split::set_on(cfg.draw_log && trace.on());     // R7a, measurement only
        let mut sources = sources;
        let roi_world = read_extent(&mut sources, whole_slide_raw);
        let chunk_bytes = cfg.chunk_cache_bytes.min(cfg.corrected_cache_bytes);
        let chunk_cache = (chunk_bytes > 0).then(|| Arc::new(crate::chunk_cache::ChunkCache::new(chunk_bytes)));
        if let Some(cc) = &chunk_cache {
            for src in sources.channels.values_mut() {
                if let crate::corrected::Source::Corrected { region, planes, .. } = src {
                    region.array.cache = Some(Arc::clone(cc));
                    for p in planes.values_mut() {
                        p.array.cache = Some(Arc::clone(cc));
                    }
                }
            }
        }
        let missing: Vec<Ch> = sources.names.keys().copied().filter(|c| sources.missing(*c).is_some()).collect();
        let shapes = source.manifest().levels.iter().map(|l| (l.height, l.width)).collect();
        let pyr = Pyramid { shapes };
        let budgets = Budgets { max_fine_tiles: cfg.max_fine_tiles,
                                max_fine_bytes_per_channel: cfg.max_fine_bytes_per_channel,
                                total: Some(cfg.max_raw_texture_bytes as u64),
                                max_coarse_bytes: cfg.max_coarse_bytes_per_channel };
        let planner = Planner::new(pyr.clone(), budgets, cfg.max_coarse_tiles);
        let mut planner = planner;
        planner.unavailable.extend(missing);              // drawn by nobody, read by nobody
        planner.prefetch = crate::plan::prefetch::Mode::from_env();      // R7c step 2
        planner.tune = crate::plan::prefetch::Tune::from_env();
        planner.order = crate::plan::levels::Order::from_env();          // R7c step 3
        let sources = Arc::new(sources);
        let faults = Arc::new(crate::fault::Faults::from_env());
        let pool = Pool::start(Arc::new(source), pyr.clone(), Arc::clone(&sources), raw_kind, budget,
                               [cfg.cpu_cache_bytes, cfg.corrected_cache_bytes - chunk_bytes], cfg.threads, cfg.result_bytes, cfg.test_read_delay_ms,
                               notifier.clone(), Arc::clone(&trace), Arc::clone(&faults));
        ViewerCore { cfg, pyr, roi_world, focus_world: roi_world, whole_slide_raw, regions: None, outside_roi: false, outside_rows: Vec::new(), planner, pool, sources, notifier, trace, chunk_cache, gpu: None,
                     display: Vec::new(), smooth: true, fusion: false, polygon: None, raw_kind,
                     last_input: -1e9, paused: false,
                     held: HashMap::new(), frames: 0, last_error: String::new(),
                     issued: Default::default(), issued_ahead: Default::default(), faults, attaches: 0, labels: Default::default(),
                     lab: Default::default(), python: Default::default(), demand: Default::default(),
                     trial: None }
    }

    /// The rows drawn and their display parameters (Overlay: one per
    /// channel; Fusion: groups in order, then the nucleus), the mode.
    pub fn set_display(&mut self, rows: Vec<(Ch, RowParams)>, smooth: bool, fusion: bool,
                       regions: Option<Vec<DisplayRegion>>, outside_roi: bool, outside_rows: Vec<(Ch, RowParams)>) {
        let regional = regions.is_some();
        self.roi_world = if regional { None } else { self.focus_world };
        self.regions = regions;
        self.outside_roi = regional && outside_roi;
        self.outside_rows = if regional { outside_rows } else { Vec::new() };
        self.smooth = smooth;
        self.fusion = fusion;
        let mut active: Vec<Ch> = Vec::new();
        for (c, _) in &rows {
            if !active.contains(c) {
                active.push(*c);                     // a channel is read once
            }
        }
        self.display = rows;
        let texels = active.iter().filter_map(|c| self.format_of(*c).map(|f| (*c, f.bytes() as u64))).collect();
        self.planner.set_texels(texels);
        self.update_total();
        if !self.paused {
            self.planner.set_active(active);
            self.issue();
        }
    }

    /// The controller's camera position; `input` true for a user gesture.
    pub fn set_view(&mut self, view: View, input: bool) {
        if input {
            self.last_input = monotonic();
        }
        if self.paused {
            return;
        }
        self.planner.set_view(view);
        self.issue();
        self.plan_labels();
    }

    /// R5: the two hot windows, read once per frame.
    pub fn pacing(&self) -> crate::frame::Pacing {
        crate::frame::Pacing { since: monotonic() - self.last_input, input_hot_s: self.cfg.input_hot_s,
                               upload_hot_s: self.cfg.upload_hot_s, hot_upload_ms: self.cfg.hot_upload_ms,
                               frame_budget_ms: self.cfg.frame_budget_ms }
    }

    /// A tile in hand: the planner takes it or not (late / not wanted).
    pub fn deliver(&mut self, key: Key, tile: Arc<Tile>) -> bool {
        // a coarsest-level tile while that channel's coarse is loading is
        // the coarse tier's; anything else is fine
        let coarse = key.1.level == self.pyr.coarsest() && !self.planner.coarse_complete(key.0);
        let ok = self.planner.deliver(key.0, key.1);
        self.trace.stamp("recv", Some(key), vec![("ok", ok as i32 as f64), ("fine", !coarse as i32 as f64)]);
        if ok {
            self.held.insert(key, tile);
        }
        ok
    }

    /// Drop the tiles the planner no longer holds.
    pub fn prune_held(&mut self) {
        let planner = &self.planner;
        self.held.retain(|k, _| planner.keeps(k.0, k.1));
    }

    pub fn pause(&mut self) {
        self.paused = true;
        self.pool.set_jobs(Vec::new());
        // S0-B: the Python sources' wants stay -- work under way finishes and
        // is cached (§11.7); the adapter stops asking for more while paused
        if let Some(p) = self.lab.pool.as_ref() {
            p.clear_jobs();
        }
    }

    pub fn resume(&mut self) {
        self.paused = false;
        let mut active: Vec<Ch> = Vec::new();
        for (c, _) in &self.display {
            if !active.contains(c) {
                active.push(*c);
            }
        }
        self.planner.set_active(active);
        self.issue();
        self.plan_labels();
    }

    /// Stop: no notice, no new read after this (the Python side then
    /// closes the socket pair). Never waits for a read under way. The tiles
    /// and label planes held in host memory go too (a retired core may be
    /// kept a while longer by its Python owner: viewer release plan §2).
    pub fn close(&mut self) {
        self.pool.close();
        if let Some(c) = &self.chunk_cache {
            c.close();                                   // waiting readers return now
        }
        self.close_labels();
        if let Some(n) = &self.notifier {
            n.close();
        }
        self.held.clear();
        self.labels.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn extent_keeps_focus_and_changes_only_raw_read_crop() {
        let mut legacy = crate::corrected::Step1Sources::all_raw(1, Some([10, 20, 30, 40]));
        assert_eq!(read_extent(&mut legacy, false), Some([30., 40., 10., 20.]));
        assert_eq!(legacy.roi, Some([10, 20, 30, 40]));
        let mut whole = crate::corrected::Step1Sources::all_raw(1, Some([10, 20, 30, 40]));
        let focus = read_extent(&mut whole, true);
        assert_eq!(focus, Some([30., 40., 10., 20.]));
        assert_eq!(whole.roi, None);
    }
}
