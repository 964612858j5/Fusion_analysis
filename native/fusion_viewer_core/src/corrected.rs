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

pub struct Product {
    pub region: CorrectedRegion,
    pub planes: HashMap<usize, Plane>,
    pub u16: bool,
}

pub enum Source {
    Raw { index: usize },
    /// `u16`: every stride the viewer draws has an accepted display layer
    /// (R7c 1E): its tiles are uint16 (R16UI), not float32
    Corrected { region: CorrectedRegion, planes: HashMap<usize, Plane>, u16: bool, products: Vec<Option<Product>> },
    /// R7c 1B: a corrected channel drawn from a second, already-built tiled
    /// pyramid (the merged OME-TIFF), read like a raw channel of that file
    DisplayTiff { src: std::sync::Arc<crate::reader::RawSource>, kind: crate::step1_tile::RawKind, index: usize },
    Missing { reason: String },
}

impl Source {
    pub fn has_group_product(&self, group: usize) -> bool {
        match self {
            Source::Corrected { products, .. } if !products.is_empty() => products.get(group).is_some_and(Option::is_some),
            Source::Missing { .. } => false,
            _ => true,
        }
    }
}

#[derive(Clone, Debug)]
pub struct Group {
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
    Ok(Source::Corrected { region: CorrectedRegion { array: product.meta, bbox }, planes: by_stride, u16, products: Vec::new() })
}

pub fn exists(dir: &Path) -> bool {
    dir.join(".zarray").is_file()
}

/// Validate membership and geometry when the optional groups key is present.
pub fn validate_groups(groups: &[Group]) -> std::result::Result<(), String> {
    for g in groups {
        let [y0, y1, x0, x1] = g.bbox;
        if y0 < 0 || x0 < 0 || y1 <= y0 || x1 <= x0 { return Err("group bbox must be nonnegative and nonempty".into()); }
        if g.polygon.as_ref().is_some_and(|p| p.len() < 3) { return Err("group polygon needs at least 3 points".into()); }
    }
    Ok(())
}

#[cfg(test)]
mod group_tests {
    use super::*;
    use crate::{reader::RawSource, manifest::{RawManifest, LevelTable}, decode::{BlockFormat, Compression}, step1_tile::{self, RawKind, Values, Valid}};
    fn group(_ch: u16, bbox: [i64; 4]) -> Group { Group { bbox, polygon: None, visible: true } }
    fn raw() -> RawSource {
        let path = std::env::temp_dir().join(format!("block01-group-{}-{:?}", std::process::id(), std::thread::current().id()));
        std::fs::write(&path, [7u8; 16]).unwrap();
        let expected = crate::fileid::of(&std::fs::File::open(&path).unwrap()).unwrap();
        let level = LevelTable { height: 4, width: 4, block_rows: 4, block_cols: 4, stripped: false, format: BlockFormat { compression: Compression::None, horizontal_predictor: false, sample_bytes: 1, big_endian: false }, channels: 1, offsets: vec![0], counts: vec![16] };
        let src = RawSource::open(RawManifest { path: path.clone(), expected, levels: vec![level] }).unwrap();
        std::fs::remove_file(path).unwrap(); src
    }
    fn read(s: &Step1Sources, raw: &RawSource, ch: u16) -> step1_tile::Tile {
        step1_tile::read(s.of(ch).unwrap(), raw, RawKind::U8, s.roi, 0, [0,4,0,4], 1, 4, 1024, &|| true, &s.groups, (1.0, 1.0)).unwrap().unwrap()
    }
    #[test]
    fn outside_groups_keeps_storage_kind_without_reading() {
        let raw = raw();
        let groups = vec![group(0, [10, 12, 10, 12])];
        for kind in [RawKind::U8, RawKind::U16, RawKind::F32] {
            let tile = step1_tile::read(&Source::Raw { index: 999 }, &raw, kind, None, 0,
                [0,4,0,4], 1, 4, 1024, &|| true, &groups, (1.0,1.0)).unwrap().unwrap();
            assert_eq!(tile.valid, Valid::Nothing);
            assert!(matches!((kind, tile.values), (RawKind::U8, Values::U8(_)) |
                (RawKind::U16, Values::U16(_)) | (RawKind::F32, Values::F32(_))));
        }
    }
    #[test]
    fn groups_share_one_raw_channel() {
        let raw = raw(); let mut s = Step1Sources::all_raw(2, None);
        s.channels.insert("1".into(), Source::Raw { index: 0 });
        s.groups = vec![group(0,[0,2,0,4]), group(1,[2,4,0,4])];
        let a = read(&s,&raw,0); let b = read(&s,&raw,1);
        assert_eq!(a.valid, Valid::Rect([0,4,0,4])); assert_eq!(b.valid, Valid::Rect([0,4,0,4]));
        if let (Values::U8(a), Values::U8(b)) = (a.values,b.values) { assert_eq!(&a[..8], &[7;8]); assert_eq!(&b[8..], &[7;8]); } else { panic!("wrong type") }
    }
    #[test]
    fn groups_overlapping_bboxes_read_their_own_product() {
        let raw = raw(); let mut s = Step1Sources::all_raw(2, None);
        for (i, fill, bbox) in [(0, 3.0, [0,3,0,3]), (1, 9.0, [1,4,1,4])] {
            let array = ArrayMeta::new(std::env::temp_dir().join(format!("block01-empty-{}-{i}", std::process::id())), [3,3], [3,3], "<f4", "C", "blosc", "lz4", true, fill, '.').unwrap();
            s.channels.insert(i.to_string(), Source::Corrected { region: CorrectedRegion { array, bbox }, planes: HashMap::new(), u16: false, products: Vec::new() });
            s.groups.push(group(i, bbox));
        }
        for (ch, expected) in [(0,3.0),(1,9.0)] { if let Values::F32(v) = read(&s,&raw,ch).values { assert_eq!(v[5], expected); } else { panic!("wrong type") } }
    }
    #[test]
    fn shared_products_choose_last_containing_polygon_and_preserve_uncontested_values() {
        let raw = raw();
        let make = |name: &str, fill: f32, bbox| {
            let array = ArrayMeta::new(std::env::temp_dir().join(format!("block01-shared-{}-{name}", std::process::id())),
                [3,3], [3,3], "<f4", "C", "blosc", "lz4", true, fill, '.').unwrap();
            Product { region: CorrectedRegion { array, bbox }, planes: HashMap::new(), u16: false }
        };
        let first = make("a", 3.0, [0,3,0,3]);
        let second = make("b", 9.0, [1,4,1,4]);
        let region = CorrectedRegion { array: first.region.array.clone(), bbox: first.region.bbox };
        let source = Source::Corrected { region, planes: HashMap::new(), u16: false,
            products: vec![Some(first), Some(second)] };
        let groups = vec![group(0, [0,3,0,3]), group(1, [1,4,1,4])];
        let tile = step1_tile::read(&source, &raw, RawKind::U8, None, 0, [0,4,0,4], 1, 4, 1024,
                                    &|| true, &groups, (1.0,1.0)).unwrap().unwrap();
        let Values::F32(v) = tile.values else { panic!("expected float") };
        assert_eq!(v[0], 3.0);
        assert_eq!(v[5], 9.0);
        assert_eq!(v[15], 9.0);
        assert!(v[3].is_nan());
    }
    #[test]
    fn shared_owner_nonfinite_and_no_owner() {
        let raw = raw();
        let make = |name: &str, fill: f32| {
            let array = ArrayMeta::new(std::env::temp_dir().join(format!("block01-owner-{}-{name}", std::process::id())),
                [4,4], [4,4], "<f4", "C", "blosc", "lz4", true, fill, '.').unwrap();
            Product { region: CorrectedRegion { array, bbox: [0,4,0,4] }, planes: HashMap::new(), u16: false }
        };
        let first = make("a", 9.0);
        let second = make("b", f32::NAN);
        let region = CorrectedRegion { array: first.region.array.clone(), bbox: first.region.bbox };
        let source = Source::Corrected { region, planes: HashMap::new(), u16: false, products: vec![Some(first), Some(second)] };
        let mut groups = vec![group(0, [0,4,0,4]), group(1, [0,4,0,4])];
        let get = |groups: &[Group]| {
            let tile = step1_tile::read(&source, &raw, RawKind::U8, None, 0, [0,4,0,4], 1, 4, 1024, &|| true, groups, (1.0,1.0)).unwrap().unwrap();
            let Values::F32(v) = tile.values else { panic!("expected float") }; v[0]
        };
        assert!(get(&groups).is_nan());
        let away = Some(vec![[3.,3.], [4.,3.], [4.,4.], [3.,4.]]);
        groups[0].polygon = away.clone(); groups[1].polygon = away;
        assert_eq!(get(&groups), 9.0);
    }
    #[test]
    fn shared_concave_polygon_owns_only_its_own_texels() {
        let raw = raw();
        let make = |name: &str, fill: f32| {
            let array = ArrayMeta::new(std::env::temp_dir().join(format!("block01-concave-{}-{name}", std::process::id())),
                [8,8], [8,8], "<f4", "C", "blosc", "lz4", true, fill, '.').unwrap();
            Product { region: CorrectedRegion { array, bbox: [0,8,0,8] }, planes: HashMap::new(), u16: false }
        };
        let (first, second) = (make("a", 3.0), make("b", 9.0));
        let region = CorrectedRegion { array: first.region.array.clone(), bbox: first.region.bbox };
        let source = Source::Corrected { region, planes: HashMap::new(), u16: false, products: vec![Some(first), Some(second)] };
        let mut groups = vec![group(0, [0,8,0,8]), group(1, [0,8,0,8])];
        groups[1].polygon = Some(vec![[0.,0.], [8.,0.], [8.,8.], [6.,8.], [6.,2.], [2.,2.], [2.,8.], [0.,8.]]);
        let tile = step1_tile::read(&source, &raw, RawKind::U8, None, 0, [0,8,0,8], 1, 8, 1024, &|| true, &groups, (1.0,1.0)).unwrap().unwrap();
        let Values::F32(v) = tile.values else { panic!("expected float") };
        assert_eq!(&v[..8], &[9.0; 8]);
        assert_eq!(&v[32..40], &[9.0, 9.0, 3.0, 3.0, 3.0, 3.0, 9.0, 9.0]);
    }
    #[test]
    fn shared_u16_fills_diagonal_corner_holes() {
        let raw = raw();
        let make = |name: &str, fill: f32, bbox| {
            let array = ArrayMeta::new(std::env::temp_dir().join(format!("block01-corner-{}-{name}", std::process::id())),
                [1,1], [1,1], "<f4", "C", "blosc", "lz4", true, fill, '.').unwrap();
            Product { region: CorrectedRegion { array, bbox }, planes: HashMap::new(), u16: true }
        };
        let first = make("a", 7.0, [0,1,0,1]);
        let second = make("b", 19.0, [3,4,3,4]);
        let region = CorrectedRegion { array: first.region.array.clone(), bbox: first.region.bbox };
        let source = Source::Corrected { region, planes: HashMap::new(), u16: true, products: vec![Some(first), Some(second)] };
        let groups = vec![group(0,[0,1,0,1]), group(1,[3,4,3,4])];
        let tile = step1_tile::read(&source, &raw, RawKind::U8, None, 0, [0,4,0,4], 1, 4, 1024, &|| true, &groups, (1.0,1.0)).unwrap().unwrap();
        assert_eq!(tile.valid, Valid::Rect([0,4,0,4]));
        let Values::U16(v) = tile.values else { panic!("expected u16") };
        assert_eq!(v[0], 7); assert_eq!(v[15], 19);
        assert_eq!(v, vec![7, 7, 0, 0, 7, 7, 0, 0, 0, 0, 19, 19, 0, 0, 19, 19]);
    }
    #[test]
    fn tile_outside_all_groups_does_not_read() {
        let raw = raw();
        let mut sources = Step1Sources::all_raw(1, None);
        sources.channels.insert("0".into(), Source::Raw { index: 999 });
        sources.groups.push(group(0, [10, 12, 10, 12]));
        let tile = read(&sources, &raw, 0);
        assert_eq!(tile.valid, Valid::Nothing);
        assert!(matches!(tile.values, Values::U8(v) if v.iter().all(|v| *v == 0)));
    }
    #[test]
    fn groups_bad_manifests_are_refused() {
        let good = group(0,[0,2,0,2]);
        assert!(validate_groups(&[good.clone()]).is_ok());
        assert!(validate_groups(&[good.clone(), good.clone()]).is_ok());
        for bbox in [[0,0,0,2],[-1,2,0,2]] { assert!(validate_groups(&[group(0,bbox)]).unwrap_err().contains("bbox")); }
        let mut bad = good; bad.polygon = Some(vec![[0.,0.];2]);
        assert!(validate_groups(&[bad]).unwrap_err().contains("polygon"));
    }
}
