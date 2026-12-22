//! Step1's per-channel sources, as Python resolved them (plan R1 §2,
//! §4.5): `step1_core_adapter.build_corrected_manifest` turns a
//! `Step1SourceTable` into this, and Rust never asks Python again.
//!
//! A corrected channel names the array `open_corrected_channel_array`
//! opened and the persisted coarse planes Python accepted, each with the
//! identity of its `.zarray` / `.zattrs` as Python saw them; `open` checks
//! them and refuses a product that is not the one described. Assumed
//! unchanged while it is viewed (a Save republishes the handoff and the
//! manifest is rebuilt); a rewrite of chunks alone is not detected, as it
//! is not for Python's zarr reads.

use crate::error::{CoreError, Result};
use crate::fileid::FileId;
use crate::reduce::CorrectedRegion;
use crate::zarr_v2::ArrayMeta;
use std::collections::HashMap;
use std::path::Path;

/// One zarr array plus the identity of its two metadata files.
pub struct ArraySpec {
    pub meta: ArrayMeta,
    pub zarray: FileId,
    pub zattrs: Option<FileId>,
}

/// A persisted coarse plane for one stride (`CoarsePlane`): blocks of the
/// level-0-anchored grid starting at `origin` (block coordinates).
pub struct Plane {
    pub array: ArrayMeta,
    pub origin: [i64; 2],
    /// R7b B2: a uint16 display layer Python accepted, not the float32
    /// coarse plane
    pub display: bool,
}

pub enum Source {
    Raw { index: usize },
    /// `u16`: every stride the viewer draws has an accepted display layer
    /// (R7c 1E): its tiles are uint16 (R16UI), not float32
    Corrected { region: CorrectedRegion, planes: HashMap<usize, Plane>, u16: bool },
    /// R7c 1B: a corrected channel drawn from a second, already-built tiled
    /// pyramid (the merged OME-TIFF), read like a raw channel of that file
    DisplayTiff { src: std::sync::Arc<crate::reader::RawSource>, kind: crate::step1_tile::RawKind, index: usize },
    Missing { reason: String },
}

#[derive(Clone, Debug)]
pub struct Group {
    pub channels: Vec<u16>,
    pub bbox: [i64; 4],
    pub polygon: Option<Vec<[f32; 2]>>,
    pub visible: bool,
}

pub struct Step1Sources {
    pub channels: HashMap<String, Source>,
    /// the slide's channel index -> its name in `channels`
    pub names: HashMap<u16, String>,
    /// the analysis region (y0, y1, x0, x1), level 0; None = whole slide
    pub roi: Option<[i64; 4]>,
    pub groups: Vec<Group>,
    /// `Step1SourceTable.identity_token()`: cache keys carry it
    pub revision: String,
}

impl Step1Sources {
    /// Every channel raw, as the thin slice read them (no table given).
    pub fn all_raw(channels: usize, roi: Option<[i64; 4]>) -> Self {
        let names: HashMap<u16, String> = (0..channels).map(|i| (i as u16, i.to_string())).collect();
        let channels = names.iter().map(|(i, n)| (n.clone(), Source::Raw { index: *i as usize })).collect();
        Step1Sources { channels, names, roi, groups: Vec::new(), revision: String::new() }
    }

    pub fn roi_of(&self, ch: u16) -> Option<[i64; 4]> {
        self.groups.iter().find(|g| g.channels.contains(&ch)).map(|g| g.bbox).or(self.roi)
    }

    pub fn of(&self, ch: u16) -> Option<&Source> {
        self.names.get(&ch).and_then(|n| self.channels.get(n))
    }

    /// Why `ch` cannot be drawn, if its product is missing.
    pub fn missing(&self, ch: u16) -> Option<&str> {
        match self.of(ch) {
            Some(Source::Missing { reason }) => Some(reason),
            _ => None,
        }
    }
}

/// Check that `spec`'s metadata files are still the ones Python described.
pub fn verify(spec: &ArraySpec) -> Result<()> {
    let check = |name: &str, expected: &FileId| -> Result<()> {
        let path = spec.meta.dir.join(name);
        let file = std::fs::File::open(&path)
            .map_err(|e| CoreError::Identity(format!("{}: {e}", path.display())))?;
        let seen = crate::fileid::of(&file).map_err(|e| CoreError::Identity(format!("{}: {e}", path.display())))?;
        if !seen.matches(expected) {
            return Err(CoreError::Identity(format!(
                "{} changed after the manifest was built", path.display())));
        }
        Ok(())
    };
    check(".zarray", &spec.zarray)?;
    if let Some(z) = &spec.zattrs {
        check(".zattrs", z)?;
    }
    Ok(())
}

/// A corrected channel's sources, verified.
pub fn corrected(product: ArraySpec, bbox: [i64; 4], planes: Vec<(usize, ArraySpec, [i64; 2], bool)>,
                 u16: bool) -> Result<Source> {
    verify(&product)?;
    let mut by_stride = HashMap::new();
    for (stride, spec, origin, display) in planes {
        verify(&spec)?;
        by_stride.insert(stride, Plane { array: spec.meta, origin, display });
    }
    Ok(Source::Corrected { region: CorrectedRegion { array: product.meta, bbox }, planes: by_stride, u16 })
}

pub fn exists(dir: &Path) -> bool {
    dir.join(".zarray").is_file()
}

/// Validate membership and geometry when the optional groups key is present.
pub fn validate_groups(indices: impl Iterator<Item = u16>, groups: &[Group]) -> std::result::Result<(), String> {
    let indices: std::collections::HashSet<_> = indices.collect();
    let mut seen = std::collections::HashSet::new();
    for g in groups {
        let [y0, y1, x0, x1] = g.bbox;
        if y0 < 0 || x0 < 0 || y1 <= y0 || x1 <= x0 { return Err("group bbox must be nonnegative and nonempty".into()); }
        if g.polygon.as_ref().is_some_and(|p| p.len() < 3) { return Err("group polygon needs at least 3 points".into()); }
        for &ch in &g.channels {
            if !indices.contains(&ch) { return Err(format!("unknown group channel {ch}")); }
            if !seen.insert(ch) { return Err(format!("channel {ch} belongs to multiple groups")); }
        }
    }
    if seen.len() != indices.len() { return Err("channel belongs to no group".into()); }
    Ok(())
}

#[cfg(test)]
mod group_tests {
    use super::*;
    use crate::{reader::RawSource, manifest::{RawManifest, LevelTable}, decode::{BlockFormat, Compression}, step1_tile::{self, RawKind, Values, Valid}};
    fn group(ch: u16, bbox: [i64; 4]) -> Group { Group { channels: vec![ch], bbox, polygon: None, visible: true } }
    fn raw() -> RawSource {
        let path = std::env::temp_dir().join(format!("block01-group-{}-{:?}", std::process::id(), std::thread::current().id()));
        std::fs::write(&path, [7u8; 16]).unwrap();
        let expected = crate::fileid::of(&std::fs::File::open(&path).unwrap()).unwrap();
        let level = LevelTable { height: 4, width: 4, block_rows: 4, block_cols: 4, stripped: false, format: BlockFormat { compression: Compression::None, horizontal_predictor: false, sample_bytes: 1, big_endian: false }, channels: 1, offsets: vec![0], counts: vec![16] };
        let src = RawSource::open(RawManifest { path: path.clone(), expected, levels: vec![level] }).unwrap();
        std::fs::remove_file(path).unwrap(); src
    }
    fn read(s: &Step1Sources, raw: &RawSource, ch: u16) -> step1_tile::Tile {
        step1_tile::read(s.of(ch).unwrap(), raw, RawKind::U8, s.roi_of(ch), 0, [0,4,0,4], 1, 4, 1024, &|| true).unwrap().unwrap()
    }
    #[test]
    fn groups_share_one_raw_channel() {
        let raw = raw(); let mut s = Step1Sources::all_raw(2, None);
        s.channels.insert("1".into(), Source::Raw { index: 0 });
        s.groups = vec![group(0,[0,2,0,4]), group(1,[2,4,0,4])];
        let a = read(&s,&raw,0); let b = read(&s,&raw,1);
        assert_eq!(a.valid, Valid::Rect([0,2,0,4])); assert_eq!(b.valid, Valid::Rect([2,4,0,4]));
        if let (Values::U8(a), Values::U8(b)) = (a.values,b.values) { assert_eq!(&a[..8], &[7;8]); assert_eq!(&b[8..], &[7;8]); } else { panic!("wrong type") }
    }
    #[test]
    fn groups_overlapping_bboxes_read_their_own_product() {
        let raw = raw(); let mut s = Step1Sources::all_raw(2, None);
        for (i, fill, bbox) in [(0, 3.0, [0,3,0,3]), (1, 9.0, [1,4,1,4])] {
            let array = ArrayMeta::new(std::env::temp_dir().join(format!("block01-empty-{}-{i}", std::process::id())), [3,3], [3,3], "<f4", "C", "blosc", "lz4", true, fill, '.').unwrap();
            s.channels.insert(i.to_string(), Source::Corrected { region: CorrectedRegion { array, bbox }, planes: HashMap::new(), u16: false });
            s.groups.push(group(i, bbox));
        }
        for (ch, expected) in [(0,3.0),(1,9.0)] { if let Values::F32(v) = read(&s,&raw,ch).values { assert_eq!(v[5], expected); } else { panic!("wrong type") } }
    }
    #[test]
    fn groups_bad_manifests_are_refused() {
        let good = group(0,[0,2,0,2]);
        assert!(validate_groups([0].into_iter(), &[good.clone()]).is_ok());
        assert!(validate_groups([0,1].into_iter(), &[good.clone()]).unwrap_err().contains("no group"));
        assert!(validate_groups([0].into_iter(), &[good.clone(), good.clone()]).unwrap_err().contains("multiple"));
        assert!(validate_groups([1].into_iter(), &[good.clone()]).unwrap_err().contains("unknown"));
        for bbox in [[0,0,0,2],[-1,2,0,2]] { assert!(validate_groups([0].into_iter(), &[group(0,bbox)]).unwrap_err().contains("bbox")); }
        let mut bad = good; bad.polygon = Some(vec![[0.,0.];2]);
        assert!(validate_groups([0].into_iter(), &[bad]).unwrap_err().contains("polygon"));
    }
}
