//! A paint's drawing: page tables up to date, the picture composed into
//! `final` -- unless nothing it is made from changed since the last time
//! (`ComposeKey`) -- Step3's masks over it into `shown` when there are any
//! and either changed, and the result blitted. So a new mask snapshot alone
//! composes no channel (`Step1GpuLayer.set_labels`: `image_submissions`
//! stays, `label_compositions` grows; R3 plan §2.1).

use super::phase_time::{self as pt, PhaseClock};
use super::{drawn_rows, shown_rows, FrameReport};
use crate::geom::{roi_scissor_box, TileAt};
use crate::plan::Ch;
use crate::viewer::ViewerCore;
use crate::vt::RowParams;

/// Time a paint may spend uploading Step3's label textures (R3b gate):
/// at least one goes, the rest wait for the next paint. A new texture
/// costs 0.5-2 ms, a reused one 0.3 ms: at 1 ms a screen of new tiles
/// took ~8 paints (~200 ms) to show; at 3 ms ~65 ms, Python's 80-110.
const LABEL_UPLOAD_MS: f64 = 3.0;

/// Ordered regional passes, retaining hidden footprints for outside exclusion.
#[derive(Clone, Debug, PartialEq)]
struct RegionPass {
    id: String,
    rect: [u64; 4],
    polygon: Option<Vec<[u32; 2]>>,
    visible: bool,
    rows: Vec<(Ch, RowParams)>,
}

fn region_passes(regions: &[crate::viewer::DisplayRegion], drawn: &std::collections::HashSet<Ch>,
                 outside: bool) -> Vec<RegionPass> {
    regions.iter().filter(|r| r.visible || outside).map(|r| RegionPass {
        id: r.id.clone(), rect: r.rect.map(f64::to_bits),
        polygon: r.polygon.as_ref().map(|p| p.iter().map(|q| q.map(f32::to_bits)).collect()),
        visible: r.visible,
        rows: if r.visible { r.rows.iter().filter(|(c, p)| drawn.contains(c) && !p.preparing).copied().collect() } else { Vec::new() },
    }).collect()
}

fn focus_raw_bounds(pyr: &crate::geom::Pyramid, focus: Option<[f64; 4]>) -> [[f32; 4]; crate::vt::MAX_LEVELS] {
    let mut bounds = [[0.0; 4]; crate::vt::MAX_LEVELS];
    let Some([x0, x1, y0, y1]) = focus else { return bounds };
    for (level, &(h, w)) in pyr.shapes.iter().enumerate().take(crate::vt::MAX_LEVELS) {
        let roi = [y0 as i64, y1 as i64, x0 as i64, x1 as i64];
        if let Some([a,b,c,d]) = crate::step1_tile::clip_to_roi([0,h as i64,0,w as i64], pyr.ds_planning(level as u8) as usize, Some(roi)) {
            let (dy, dx) = pyr.ds_yx(level as u8);
            bounds[level] = [(c as f64 * dx) as f32, (d as f64 * dx) as f32, (a as f64 * dy) as f32, (b as f64 * dy) as f32];
        }
    }
    bounds
}

/// Everything `final` is composed from.
#[derive(Clone, Debug, PartialEq)]
pub struct ComposeKey {
    size: (i32, i32),
    view: [u64; 4],
    smooth: bool,
    fusion: bool,
    polygon: Option<Vec<[u32; 2]>>,
    roi: Option<[u64; 4]>,
    focus: Option<[u64; 4]>,
    regions: Option<Vec<RegionPass>>,
    outside: bool,
    outside_rows: Vec<(Ch, RowParams)>,
    rows: Vec<(Ch, Vec<TileAt>)>,
    params: Vec<(Ch, RowParams)>,
    rows_drawn: usize,
    generation: u64,
    split: (usize, usize),
    base_overflow: bool,
}

/// Steps 4 of `paint`; the rows drawn and whether the targets were made
/// anew, or None when GL failed (`rep.error` says why; nothing was
/// blitted). `pc` times the segments (R7a, `phase_time`; inert when off).
#[allow(clippy::too_many_arguments)]
pub(super) fn draw(core: &mut ViewerCore, rep: &mut FrameReport, fbo: u32, w: i32, h: i32,
                   view: [f64; 4], base_overflow: bool, pc: &mut PhaseClock)
                   -> Option<(Vec<(Ch, Vec<TileAt>)>, bool)> {
    // R7c step 3: the candidates, less the channels the gate keeps back
    let rows = if base_overflow { Vec::new() } else { let r = drawn_rows(core); shown_rows(core, r, view) };
    // S0-B: rows being prepared are fetched and uploaded, not composed
    let display = super::composed_display(core);
    let rows: Vec<_> = rows.into_iter().filter(|(c, _)| display.iter().any(|(d, _)| d == c)).collect();
    let raw_bounds = focus_raw_bounds(&core.pyr, core.focus_world);
    let crop_raw = core.whole_slide_raw && core.regions.is_none() && core.focus_world.is_some();
    let raw_channels: std::collections::HashSet<_> = display.iter().filter_map(|(c, _)|
        matches!(core.sources.of(*c), Some(crate::corrected::Source::Raw { .. })).then_some(*c)).collect();
    let viewer_frames = core.frames;
    let gpu = core.gpu.as_mut().unwrap();
    if pc.on {
        unsafe { gpu.timers.collect(&gpu.gl, &core.trace, viewer_frames) };
    }
    unsafe { pc.begin(&gpu.gl, &mut gpu.timers, pt::TABLES) };
    if !base_overflow {
        gpu.vt.sync_pages(&rows, &gpu.store);
    }
    gpu.vt.sync_meta(&mut gpu.store);
    unsafe { pc.end(&gpu.gl, &mut gpu.timers, pt::TABLES) };
    // the display's rows in order (a channel may have several, Fusion
    // groups), those of channels drawn now
    let drawn: std::collections::HashSet<_> = rows.iter().map(|(c, _)| *c).collect();
    let params_rows: Vec<_> = display.iter().filter(|(c, _)| drawn.contains(c)).copied().collect();
    let (gl, render, timers) = (&gpu.gl, &mut gpu.render, &mut gpu.timers);
    unsafe { pc.begin(gl, timers, pt::TARGETS) };
    let made = unsafe { render.ensure_targets(gl, w.max(1), h.max(1)) };
    unsafe { pc.end(gl, timers, pt::TARGETS) };
    let made = match made {
        Ok(m) => m,
        Err(e) => {
            rep.error = e;
            return None;
        }
    };
    let rows_drawn = if base_overflow { render.last_rows } else { params_rows.len() };
    let key = ComposeKey {
        size: render.size, view: view.map(f64::to_bits), smooth: core.smooth, fusion: core.fusion,
        polygon: core.polygon.as_ref().map(|p| p.iter().map(|q| [q[0].to_bits(), q[1].to_bits()]).collect()),
        roi: core.roi_world.map(|r| r.map(f64::to_bits)),
        focus: core.focus_world.map(|r| r.map(f64::to_bits)),
        regions: core.regions.as_ref().map(|r| { let all = r.iter().flat_map(|r| r.rows.iter().map(|(c, _)| *c)).collect(); region_passes(r, &all, true) }),
        outside: core.outside_roi,
        outside_rows: core.outside_rows.iter().filter(|(_, p)| !p.preparing).copied().collect(),
        rows: rows.clone(), params: params_rows.clone(), rows_drawn, generation: gpu.store.generation,
        split: (render.u_blocks, render.f_blocks), base_overflow };
    let v32 = [view[0] as f32, view[1] as f32, view[2] as f32, view[3] as f32];
    let focus_visible = core.regions.as_ref().map_or(true, |r| core.focus_world.is_some() && r.iter().any(|r| r.visible && Some(r.rect) == core.focus_world && r.polygon == core.polygon));
    let clip = crate::render::Clip { scissor: if focus_visible { roi_scissor_box(view, core.focus_world, render.size) } else { Some([0, 0, 0, 0]) },
                                     polygon: core.polygon.clone() };
    let regional_overflow = base_overflow && (core.regions.is_some() || gpu.composed.as_ref().is_some_and(|old| old.regions.is_some()));
    let keep_overflow = base_overflow && !made && core.regions.is_some() && gpu.composed.as_ref().is_some_and(|old| {
        !old.base_overflow && old.size == key.size && old.view == key.view && old.smooth == key.smooth && old.fusion == key.fusion &&
        old.polygon == key.polygon && old.roi == key.roi && old.focus == key.focus && old.regions == key.regions &&
        old.outside == key.outside && old.outside_rows == key.outside_rows
    });
    let composed = !keep_overflow && (made || gpu.composed.as_ref() != Some(&key));
    unsafe {
        if composed {
            if core.regions.is_none() && !base_overflow {
                let mut params = gpu.vt.params(&params_rows);
                if crop_raw { for (i, (c, _)) in params_rows.iter().enumerate() {
                    if raw_channels.contains(c) { params[i * crate::vt::PARAM_TEXELS + 2][3] = 1.0; }
                }}
                pc.begin(gl, timers, pt::UPLOAD);
                let uploaded = render.upload(gl, &mut gpu.vt, &params);
                pc.end(gl, timers, pt::UPLOAD);
                if let Err(e) = uploaded { rep.error = e; return None; }
            }
            let state = if core.regions.is_some() || regional_overflow { Some(crate::stencil::State::capture(gl)) } else { None };
            pc.begin(gl, timers, pt::COMPOSE);
            let done: Result<(), String> = (|| {
                if regional_overflow {
                    // A previous regional parameter texture belongs only to its last pass.
                    // A cleared target is safe when an overflowing frame cannot be rebuilt.
                    render.begin_regions(gl);
                    render.restore_focus_clip(gl, v32, &clip);
                } else if let Some(regions) = &core.regions {
                    render.begin_regions(gl);
                    let passes = region_passes(regions, &drawn, core.outside_roi);
                    for pass in &passes {
                        let rect = pass.rect.map(f64::from_bits);
                        let regional_clip = crate::render::Clip {
                            scissor: roi_scissor_box(view, Some(rect), render.size),
                            polygon: pass.polygon.as_ref().map(|p| p.iter().map(|q| q.map(f32::from_bits)).collect()),
                        };
                        if regional_clip.scissor.is_some_and(|s| s[2] <= 0 || s[3] <= 0) { continue; }
                        if !pass.rows.is_empty() {
                            let params = gpu.vt.params(&pass.rows);
                            pc.end(gl, timers, pt::COMPOSE);
                            pc.begin(gl, timers, pt::UPLOAD);
                            let uploaded = render.upload(gl, &mut gpu.vt, &params);
                            pc.end(gl, timers, pt::UPLOAD);
                            pc.begin(gl, timers, pt::COMPOSE);
                            uploaded?;
                        }
                        render.compose(gl, &gpu.vt, &gpu.store, pass.rows.len(), v32, core.smooth, core.fusion,
                            &regional_clip, crate::render::Pass::Region { union: core.outside_roi, draw: !pass.rows.is_empty() }, &raw_bounds)?;
                    }
                    let outside_rows: Vec<_> = key.outside_rows.iter().filter(|(c, _)| drawn.contains(c)).copied().collect();
                    if core.outside_roi && !outside_rows.is_empty() {
                        let params = gpu.vt.params(&outside_rows);
                        pc.end(gl, timers, pt::COMPOSE);
                        pc.begin(gl, timers, pt::UPLOAD);
                        let uploaded = render.upload(gl, &mut gpu.vt, &params);
                        pc.end(gl, timers, pt::UPLOAD);
                        pc.begin(gl, timers, pt::COMPOSE);
                        uploaded?;
                        render.compose(gl, &gpu.vt, &gpu.store, outside_rows.len(), v32, core.smooth, core.fusion,
                            &crate::render::Clip::default(), crate::render::Pass::Outside, &raw_bounds)?;
                    }
                    render.restore_focus_clip(gl, v32, &clip);
                } else if base_overflow {
                    render.compose(gl, &gpu.vt, &gpu.store, rows_drawn, v32, core.smooth, core.fusion,
                        &clip, crate::render::Pass::Legacy, &raw_bounds)?;
                } else {
                    render.compose(gl, &gpu.vt, &gpu.store, rows_drawn, v32, core.smooth, core.fusion,
                        &clip, crate::render::Pass::Legacy, &raw_bounds)?;
                }
                Ok(())
            })();
            if let Some(state) = state { state.restore(gl); }
            pc.end(gl, timers, pt::COMPOSE);
            if let Err(e) = done {
                rep.error = e;
                gpu.composed = None;
                return None;
            }
            render.last_rows = if regional_overflow { 0 } else { rows_drawn };
            gpu.composed = Some(key);
            gpu.composed_for = Some((v32, clip.clone()));
            core.labels.image_submissions += 1;
        }
        if composed || core.labels.dirty {
            let t = std::time::Instant::now();
            // label uploads within ~3 ms a paint: the rest come next paint
            let budget = Some(std::time::Duration::from_secs_f64(LABEL_UPLOAD_MS / 1000.0));
            pc.begin(gl, timers, pt::LABELS);
            let labelled = render.compose_labels(gl, &mut core.labels, v32, &clip, budget);
            pc.end(gl, timers, pt::LABELS);
            match labelled {
                Err(e) => {
                    rep.error = e;
                    return None;
                }
                Ok((_passes, left)) => {
                    core.labels.dirty = left > 0;
                    rep.deferred += left;
                    rep.label_deferred = left;
                }
            }
            let ms = t.elapsed().as_secs_f64() * 1000.0;
            core.lab.gui_ms += ms;
            core.lab.split_ms[2] += ms;
        }
        pc.begin(gl, timers, pt::BLIT);
        render.blit(gl, fbo, w, h, core.labels.shown);
        pc.end(gl, timers, pt::BLIT);
    }
    rep.composed = composed;
    Some((rows, made))
}

/// A new mask snapshot drawn over the picture as it stands, at once and
/// alone (`Step1GpuLayer.set_labels`): no tile taken, no channel composed;
/// `final` -> `shown` -> Qt's framebuffer. False when nothing is composed
/// yet (the next paint draws the masks with the picture).
pub fn draw_labels(core: &mut ViewerCore, fbo: u32, w: i32, h: i32) -> Result<bool, String> {
    let Some(gpu) = core.gpu.as_mut() else { return Ok(false) };
    let Some((view, clip)) = gpu.composed_for.clone().filter(|_| gpu.composed.is_some()) else { return Ok(false) };
    let (gl, render) = (&gpu.gl, &mut gpu.render);
    unsafe {
        let (_passes, left) = render.compose_labels(gl, &mut core.labels, view, &clip, None)?;
        core.labels.dirty = left > 0;
        render.blit(gl, fbo, w, h, core.labels.shown);
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn focus_bounds_use_outward_planning_and_placement_scales() {
        let p = crate::geom::Pyramid { shapes: vec![(100, 120), (30, 40)] };
        let b = focus_raw_bounds(&p, Some([4., 25., 5., 23.]));
        assert_eq!(b[0], [4., 25., 5., 23.]);
        assert_eq!(b[1], [3., 27., 10. / 3., 80. / 3.]);
        assert_eq!(focus_raw_bounds(&p, None), [[0.; 4]; crate::vt::MAX_LEVELS]);
    }

    #[test]
    fn composition_key_tracks_spatial_and_background_state() {
        let key = ComposeKey { size: (100, 100), view: [0; 4], smooth: false, fusion: false,
            polygon: None, roi: None, focus: None, regions: None, outside: false,
            outside_rows: Vec::new(), rows: Vec::new(), params: Vec::new(), rows_drawn: 0,
            generation: 0, split: (0, 0), base_overflow: false };
        let mut other = key.clone(); other.regions = Some(Vec::new()); assert_ne!(key, other);
        let mut other = key.clone(); other.outside = true; assert_ne!(key, other);
        let mut other = key.clone(); other.outside_rows.push((1, RowParams::default())); assert_ne!(key, other);
        let mut other = key.clone(); other.roi = Some([0; 4]); assert_ne!(key, other);
        let mut other = key.clone(); other.polygon = Some(vec![[0, 1]]); assert_ne!(key, other);
        let mut other = key.clone(); other.fusion = true; assert_ne!(key, other);
    }

    #[test]
    fn passes_preserve_rows_and_hidden_footprints() {
        let r = crate::viewer::DisplayRegion { id: "A".into(), rect: [1., 2., 3., 4.],
            polygon: Some(vec![[1., 3.], [2., 3.], [2., 4.]]), visible: true,
            rows: vec![(1, RowParams::default()), (1, RowParams::default()), (2, RowParams::default())] };
        let mut hidden = r.clone(); hidden.id = "B".into(); hidden.visible = false;
        let drawn = [1].into_iter().collect();
        let passes = region_passes(&[r.clone(), hidden.clone()], &drawn, true);
        assert_eq!(passes.len(), 2); assert_eq!(passes[0].rows.len(), 2); assert!(passes[1].rows.is_empty());
        assert_eq!(region_passes(&[hidden.clone()], &drawn, false).len(), 0);
        assert!(region_passes(&[r.clone()], &Default::default(), false)[0].rows.is_empty());
        let key = region_passes(&[r.clone()], &drawn, true);
        let mut changed = r.clone(); changed.rect[0] += 1.; assert_ne!(key, region_passes(&[changed], &drawn, true));
        let mut changed = r.clone(); changed.polygon = None; assert_ne!(key, region_passes(&[changed], &drawn, true));
        let mut changed = r.clone(); changed.visible = false; assert_ne!(key, region_passes(&[changed], &drawn, true));
        let mut changed = r; changed.rows[0].1.mapping[0] = 9.; assert_ne!(key, region_passes(&[changed], &drawn, true));
    }
}
