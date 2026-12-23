//! One Step1 tile of one channel, as `Step1TileProvider.read_tile_native`
//! makes it (plan R1 §2.5): values in their own format plus where they are
//! valid. `rect` is (y0, y1, x0, x1) in the tile's level, `stride` that
//! level's `round(h0/hk)` (`_level_rect`).
//!
//! * RAW: the ROI taken to the level outward (`clip_to_roi`), read from the
//!   pyramid's own level. u8/u16 stay integers, zero outside, valid on the
//!   clipped rectangle; other types become f32, NaN outside, valid where
//!   finite. A tile outside the ROI is zeros (u8), nothing valid.
//! * CORRECTED: the accepted coarse plane's slice at this stride (at
//!   stride 1 only a uint16 display layer, R7c 1A), or the reduction of the
//!   level-0 rectangle (`reduce`); f32, NaN where not valid, valid where
//!   finite.
//! * MISSING: nothing valid; Python's tile is `tile_size` square of NaN.

use crate::corrected::{Plane, Source};
use crate::error::Result;
use crate::reader::{RawSource, Region};
use crate::reduce::{CorrectedRegion, Reduced, reduce};

#[derive(Debug)]
pub enum Values {
    U8(Vec<u8>),
    U16(Vec<u16>),
    F32(Vec<f32>),
}

#[derive(Debug, PartialEq)]
pub enum Valid {
    Nothing,
    /// tile-local (y0, y1, x0, x1)
    Rect([usize; 4]),
    /// where the f32 value is finite
    Finite,
}

#[derive(Debug)]
pub struct Tile {
    pub rows: usize,
    pub cols: usize,
    pub values: Values,
    pub valid: Valid,
}

/// What a raw channel's samples are (the manifest's dtype).
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum RawKind {
    U8,
    U16,
    I16,
    U32,
    I32,
    F32,
}

impl RawKind {
    pub fn parse(dtype: &str) -> Option<Self> {
        Some(match dtype.trim_start_matches(['<', '>', '=', '|']) {
            "uint8" | "u1" => RawKind::U8,
            "uint16" | "u2" => RawKind::U16,
            "int16" | "i2" => RawKind::I16,
            "uint32" | "u4" => RawKind::U32,
            "int32" | "i4" => RawKind::I32,
            "float32" | "f4" => RawKind::F32,
            _ => return None,
        })
    }
}

/// `clip_to_roi(rect, stride)`: the ROI taken outward to the level.
pub fn clip_to_roi(rect: [i64; 4], stride: usize, roi: Option<[i64; 4]>) -> Option<[i64; 4]> {
    let [y0, y1, x0, x1] = rect;
    let Some([mut by0, mut by1, mut bx0, mut bx1]) = roi else { return Some(rect) };
    let s = stride.max(1) as i64;
    if s > 1 {
        by0 = by0.div_euclid(s);
        bx0 = bx0.div_euclid(s);
        by1 = -((-by1).div_euclid(s));
        bx1 = -((-bx1).div_euclid(s));
    }
    let (cy0, cy1, cx0, cx1) = (y0.max(by0), y1.min(by1), x0.max(bx0), x1.min(bx1));
    (cy1 > cy0 && cx1 > cx0).then_some([cy0, cy1, cx0, cx1])
}

fn sample(kind: RawKind, b: &[u8]) -> f32 {
    match kind {
        RawKind::I16 => i16::from_ne_bytes([b[0], b[1]]) as f32,
        RawKind::U32 => u32::from_ne_bytes([b[0], b[1], b[2], b[3]]) as f32,
        RawKind::I32 => i32::from_ne_bytes([b[0], b[1], b[2], b[3]]) as f32,
        RawKind::F32 => f32::from_ne_bytes([b[0], b[1], b[2], b[3]]),
        RawKind::U8 => b[0] as f32,
        RawKind::U16 => u16::from_ne_bytes([b[0], b[1]]) as f32,
    }
}

fn raw_tile(raw: &RawSource, kind: RawKind, index: usize, level: usize, rect: [i64; 4],
            stride: usize, roi: Option<[i64; 4]>) -> Result<Tile> {
    let [y0, y1, x0, x1] = rect;
    let (rows, cols) = ((y1 - y0) as usize, (x1 - x0) as usize);
    let Some([cy0, cy1, cx0, cx1]) = clip_to_roi(rect, stride, roi) else {
        return Ok(Tile { rows, cols, values: Values::U8(vec![0; rows * cols]), valid: Valid::Nothing });
    };
    let bytes = raw.read_region(&Region { channel: index, level, y0: cy0 as usize, y1: cy1 as usize,
                                           x0: cx0 as usize, x1: cx1 as usize })?;
    let (ly0, lx0, h, w) = ((cy0 - y0) as usize, (cx0 - x0) as usize, (cy1 - cy0) as usize, (cx1 - cx0) as usize);
    let local = [ly0, ly0 + h, lx0, lx0 + w];
    let _pack = crate::read_split::span("pack");
    Ok(match kind {
        RawKind::U8 => {
            let mut v = vec![0u8; rows * cols];
            for r in 0..h {
                v[(ly0 + r) * cols + lx0..(ly0 + r) * cols + lx0 + w].copy_from_slice(&bytes[r * w..(r + 1) * w]);
            }
            Tile { rows, cols, values: Values::U8(v), valid: Valid::Rect(local) }
        }
        RawKind::U16 => {
            let mut v = vec![0u16; rows * cols];
            for r in 0..h {
                for c in 0..w {
                    let i = (r * w + c) * 2;
                    v[(ly0 + r) * cols + lx0 + c] = u16::from_ne_bytes([bytes[i], bytes[i + 1]]);
                }
            }
            Tile { rows, cols, values: Values::U16(v), valid: Valid::Rect(local) }
        }
        other => {
            let width = if matches!(other, RawKind::I16) { 2 } else { 4 };
            let mut v = vec![f32::NAN; rows * cols];
            for r in 0..h {
                for c in 0..w {
                    let i = (r * w + c) * width;
                    v[(ly0 + r) * cols + lx0 + c] = sample(other, &bytes[i..i + width]);
                }
            }
            Tile { rows, cols, values: Values::F32(v), valid: Valid::Finite }
        }
    })
}

/// `CoarsePlane.tile(rect)`: (values, valid) from the plane, rect level-k.
fn plane_tile(plane: &Plane, rect: [i64; 4], wanted: &dyn Fn() -> bool) -> Result<Option<Reduced>> {
    let [y0, y1, x0, x1] = rect;
    let (rows, cols) = ((y1 - y0).max(0) as usize, (x1 - x0).max(0) as usize);
    let mut values = vec![0f32; rows * cols];
    let mut valid = vec![false; rows * cols];
    let [by0, bx0] = plane.origin;
    let (ph, pw) = (plane.array.shape[0] as i64, plane.array.shape[1] as i64);
    let (sy0, sy1) = ((y0 - by0).max(0), (y1 - by0).min(ph));
    let (sx0, sx1) = ((x0 - bx0).max(0), (x1 - bx0).min(pw));
    if rows > 0 && cols > 0 && sy1 > sy0 && sx1 > sx0 {
        let Some(block) = plane.array.read_rect(sy0 as usize, sy1 as usize, sx0 as usize, sx1 as usize, wanted)?
        else { return Ok(None) };
        let (oy, ox) = ((sy0 + by0 - y0) as usize, (sx0 + bx0 - x0) as usize);
        let (h, w) = ((sy1 - sy0) as usize, (sx1 - sx0) as usize);
        for r in 0..h {
            let at = (oy + r) * cols + ox;
            values[at..at + w].copy_from_slice(&block[r * w..(r + 1) * w]);
            valid[at..at + w].iter_mut().for_each(|v| *v = true);
        }
    }
    if !wanted() {
        return Ok(None);
    }
    Ok(Some(Reduced { values, valid, rows, cols }))
}

fn corrected_tile(region: &CorrectedRegion, planes: &std::collections::HashMap<usize, Plane>,
                  rect: [i64; 4], stride: usize, budget: usize, wanted: &dyn Fn() -> bool)
                  -> Result<Option<Tile>> {
    let mut got = None;
    // stride 1: only a full-resolution display layer (R7c 1A) stands for level 0
    if let Some(plane) = planes.get(&stride).filter(|p| stride > 1 || p.display) {
        match plane_tile(plane, rect, wanted) {
            Ok(None) => return Ok(None),
            Ok(Some(t)) => {
                // measurement evidence (R7c 1D): this tile came from a saved
                // plane (src 3), not the product (1); a failed plane read
                // falls back below and the product's chunk reads mark it 1
                crate::read_split::count(0, 0, 3);
                got = Some(t)
            }
            Err(_) => {}                // a plane read that failed: reduce instead
        }
    }
    let red = match got {
        Some(t) => t,
        None => {
            let s = stride as i64;
            let level0 = [rect[0] * s, rect[1] * s, rect[2] * s, rect[3] * s];
            let Some(r) = reduce(Some(region), level0, stride, budget, wanted)? else { return Ok(None) };
            r
        }
    };
    let _pack = crate::read_split::span("pack");
    let values = red.values.iter().zip(&red.valid).map(|(&v, &ok)| if ok { v } else { f32::NAN }).collect();
    Ok(Some(Tile { rows: red.rows, cols: red.cols, values: Values::F32(values), valid: Valid::Finite }))
}

/// R7c 1E: a channel whose every stride has an accepted display layer, as
/// uint16 (R16UI): the layer's values as they are, valid on the rectangle
/// the layer covers; a layer read that fails falls back to the reduction
/// quantised the layers' way (`reduce_u16`).
fn corrected_u16_tile(region: &CorrectedRegion, planes: &std::collections::HashMap<usize, Plane>,
                      rect: [i64; 4], stride: usize, budget: usize, wanted: &dyn Fn() -> bool)
                      -> Result<Option<Tile>> {
    let (values, valid, rows, cols) = match planes.get(&stride).filter(|p| p.display)
        .map(|plane| plane_tile(plane, rect, wanted)) {
        Some(Ok(None)) => return Ok(None),
        Some(Ok(Some(t))) => {
            crate::read_split::count(0, 0, 3);        // from a saved plane (see `corrected_tile`)
            (t.values.iter().map(|&v| v as u16).collect(), t.valid, t.rows, t.cols)
        }
        _ => {
            let s = stride as i64;
            let level0 = [rect[0] * s, rect[1] * s, rect[2] * s, rect[3] * s];
            let Some(r) = crate::reduce::reduce_u16(Some(region), level0, stride, budget, wanted)? else {
                return Ok(None);
            };
            r
        }
    };
    let _pack = crate::read_split::span("pack");
    // the valid samples are one rectangle (a layer's or the region's cover)
    let (mut y0, mut y1, mut x0, mut x1) = (rows, 0, cols, 0);
    for i in (0..valid.len()).filter(|&i| valid[i]) {
        let (y, x) = (i / cols.max(1), i % cols.max(1));
        (y0, y1, x0, x1) = (y0.min(y), y1.max(y + 1), x0.min(x), x1.max(x + 1));
    }
    let valid = if y1 > y0 { Valid::Rect([y0, y1, x0, x1]) } else { Valid::Nothing };
    Ok(Some(Tile { rows, cols, values: Values::U16(values), valid }))
}

fn row_crossings(polygon: &[[f32; 2]], y: f64) -> Vec<f64> {
    let mut crossings = Vec::new();
    for i in 0..polygon.len() {
        let a = polygon[i];
        let b = polygon[(i + 1) % polygon.len()];
        if (a[1] as f64 > y) != (b[1] as f64 > y) {
            crossings.push((b[0] - a[0]) as f64 * (y - a[1] as f64)
                / (b[1] - a[1]) as f64 + a[0] as f64);
        }
    }
    crossings.sort_by(f64::total_cmp);
    crossings
}

fn fill_neighbours(values: &mut [f32], rows: usize, cols: usize, bounds: [usize; 4]) {
    let original = values.to_vec();
    for y in bounds[0]..bounds[1] {
        for x in bounds[2]..bounds[3] {
            let i = y * cols + x;
            if original[i].is_finite() { continue; }
            for (dy, dx) in [(0, -1), (0, 1), (-1, 0), (1, 0),
                             (-1, -1), (-1, 1), (1, -1), (1, 1)] {
                let yy = y as isize + dy;
                let xx = x as isize + dx;
                if yy >= 0 && yy < rows as isize && xx >= 0 && xx < cols as isize {
                    let v = original[yy as usize * cols + xx as usize];
                    if v.is_finite() { values[i] = v; break; }
                }
            }
        }
    }
}

fn shared(products: &[Option<crate::corrected::Product>], groups: &[crate::corrected::Group],
          rect: [i64; 4], stride: usize, ds: (f64, f64), u16_output: bool, budget: usize,
          wanted: &dyn Fn() -> bool) -> Result<Option<Tile>> {
    let (rows, cols) = ((rect[1]-rect[0]) as usize, (rect[3]-rect[2]) as usize);
    let mut values = vec![f32::NAN; rows*cols];
    let mut chosen = vec![false; rows*cols];
    let mut coverage = vec![0u8; rows*cols];
    for p in products.iter().flatten() {
        if let Some(sub) = clip_to_roi(rect, stride, Some(p.region.bbox)) {
            for y in sub[0]..sub[1] { for x in sub[2]..sub[3] {
                let i = (y-rect[0]) as usize*cols + (x-rect[2]) as usize;
                coverage[i] = coverage[i].saturating_add(1);
            }}
        }
    }
    for (n, product) in products.iter().enumerate() {
        let Some(p) = product else { continue };
        let Some(sub) = clip_to_roi(rect, stride, Some(p.region.bbox)) else { continue };
        let tile = if p.u16 { corrected_u16_tile(&p.region, &p.planes, sub, stride, budget, wanted)? }
                   else { corrected_tile(&p.region, &p.planes, sub, stride, budget, wanted)? };
        let Some(tile) = tile else { return Ok(None) };
        for y in 0..tile.rows {
            let start = (sub[0]-rect[0]) as usize*cols + y*cols + (sub[2]-rect[2]) as usize;
            if coverage[start..start+tile.cols].iter().all(|count| *count == 1) {
                match &tile.values {
                    Values::F32(v) => values[start..start+tile.cols].copy_from_slice(&v[y*tile.cols..(y+1)*tile.cols]),
                    Values::U16(v) => if let Valid::Rect([a,b,c,d]) = tile.valid {
                        if y >= a && y < b { for x in c..d { values[start+x] = v[y*tile.cols+x] as f32; } }
                    },
                    _ => {},
                }
                continue;
            }
            let group = groups.get(n);
            let py = (sub[0] as f64 + y as f64 + 0.5) * ds.0;
            let crossings = group.and_then(|g| g.polygon.as_ref())
                .map(|poly| row_crossings(poly, py));
            for x in 0..tile.cols {
                let j = y * tile.cols + x;
                let value = match &tile.values {
                    Values::U16(v) => if matches!(tile.valid, Valid::Rect([a,b,c,d]) if y>=a && y<b && x>=c && x<d) { v[j] as f32 } else { f32::NAN },
                    Values::F32(v) => v[j], _ => f32::NAN,
                };
                let i = start + x;
                if coverage[i] == 1 { values[i] = value; continue; }
                let px = (sub[2] as f64 + x as f64 + 0.5) * ds.1;
                let inside = group.is_some_and(|g| match &crossings {
                    Some(xs) => (xs.len() - xs.partition_point(|crossing| *crossing <= px)) % 2 == 1,
                    None => px >= g.bbox[2] as f64 && px < g.bbox[3] as f64 &&
                        py >= g.bbox[0] as f64 && py < g.bbox[1] as f64,
                });
                if inside || (!chosen[i] && value.is_finite() && (!values[i].is_finite() || value > values[i])) {
                    values[i] = value;
                }
                chosen[i] |= inside;
            }
        }
    }
    if !wanted() { return Ok(None) }
    if !u16_output { return Ok(Some(Tile { rows, cols, values: Values::F32(values), valid: Valid::Finite })) }
    let mut bounds = [rows,0,cols,0];
    for i in 0..values.len() { if values[i].is_finite() { let (y,x)=(i/cols,i%cols); bounds=[bounds[0].min(y),bounds[1].max(y+1),bounds[2].min(x),bounds[3].max(x+1)]; } }
    if bounds[1]==0 { return Ok(Some(Tile { rows, cols, values: Values::U16(vec![0;rows*cols]), valid: Valid::Nothing })) }
    fill_neighbours(&mut values, rows, cols, bounds);
    Ok(Some(Tile { rows, cols, values: Values::U16(values.iter().map(|v| *v as u16).collect()), valid: Valid::Rect(bounds) }))
}

/// One tile; None when `wanted` turned false on the way (cancelled).
#[allow(clippy::too_many_arguments)]
pub fn read(source: &Source, raw: &RawSource, raw_kind: RawKind, roi: Option<[i64; 4]>, level: usize,
            rect: [i64; 4], stride: usize, tile_size: usize, budget: usize,
            wanted: &dyn Fn() -> bool, groups: &[crate::corrected::Group], ds: (f64, f64)) -> Result<Option<Tile>> {
    if !groups.is_empty() && matches!(source, Source::Raw { .. } | Source::DisplayTiff { .. })
        && !groups.iter().any(|g| clip_to_roi(rect, stride, Some(g.bbox)).is_some()) {
        let (rows, cols) = ((rect[1] - rect[0]) as usize, (rect[3] - rect[2]) as usize);
        let kind = match source { Source::DisplayTiff { kind, .. } => *kind, _ => raw_kind };
        let values = match kind {
            RawKind::U8 => Values::U8(vec![0; rows * cols]),
            RawKind::U16 => Values::U16(vec![0; rows * cols]),
            _ => Values::F32(vec![0.0; rows * cols]),
        };
        return Ok(Some(Tile { rows, cols, values, valid: Valid::Nothing }));
    }
    match source {
        Source::Raw { index } => raw_tile(raw, raw_kind, *index, level, rect, stride, roi).map(Some),
        Source::Corrected { products, u16, .. } if !products.is_empty() =>
            shared(products, groups, rect, stride, ds, *u16, budget, wanted),
        Source::Corrected { region, planes, u16: false, .. } => corrected_tile(region, planes, rect, stride, budget, wanted),
        Source::Corrected { region, planes, u16: true, .. } => corrected_u16_tile(region, planes, rect, stride, budget, wanted),
        Source::DisplayTiff { src, kind, index } => raw_tile(src, *kind, *index, level, rect, stride, roi).map(Some),
        Source::Missing { .. } => Ok(Some(Tile { rows: tile_size, cols: tile_size,
                                                  values: Values::F32(vec![f32::NAN; tile_size * tile_size]),
                                                  valid: Valid::Nothing })),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roi_goes_outward() {
        assert_eq!(clip_to_roi([0, 10, 0, 10], 4, Some([5, 9, 3, 37])), Some([1, 3, 0, 10]));
        assert_eq!(clip_to_roi([0, 10, 0, 10], 1, None), Some([0, 10, 0, 10]));
        assert_eq!(clip_to_roi([0, 10, 0, 10], 4, Some([80, 90, 0, 4])), None);
    }
}
