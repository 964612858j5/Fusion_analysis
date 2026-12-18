//! CPU-only experiment. This is not ViewerCore's GL renderer.
use crate::cache::{Cache, Tile};
use crate::family::Format;
use crate::fuse_kernel::{fuse_all, GroupTerms, Term};
use crate::fuse_window::Params;
use crate::geom::TileAt;
use std::collections::{HashMap, HashSet};
use std::sync::Arc;
use std::time::Instant;

const N: usize = 128;
#[derive(Clone)]
struct Row { source: u16, channel: u16, min: f64, max: f64, gamma: f64, weight: f32 }
#[derive(Clone)]
struct Region { polygon: Vec<[f64; 2]>, rows: Vec<Row> }
struct Experiment { cache: Cache, ids: HashMap<(u16,u16), u16>, loads: HashMap<(u16,u16), usize> }
impl Experiment {
    fn new() -> Self { Self { cache: Cache::new([32*N*N,32*N*N], HashSet::new()), ids: HashMap::new(), loads: HashMap::new() } }
    fn plane(&mut self, source: u16, channel: u16) -> Arc<Tile> {
        let next = self.ids.len() as u16;
        let id = *self.ids.entry((source, channel)).or_insert(next);
        let key = (id, TileAt {level: 0, ty: 0, tx: 0});
        if let Some(t) = self.cache.get(&key) { return t; }
        // Deterministic synthetic TMA-like spots and tonsil-like texture.
        let data = (0..N*N).map(|i| { let (x,y) = (i%N,i/N); let spot = ((x%32) as i32-16).pow(2)+((y%32) as i32-16).pow(2)<100; ((x*3+y*5+source as usize*61+channel as usize*29+if spot {80} else {0})%256) as u8 }).collect();
        let t = Arc::new(Tile { rows:N, cols:N, format:Format::U8, data, valid:Some([0,N as u32,0,N as u32]) });
        *self.loads.entry((source,channel)).or_default() += 1;
        self.cache.insert(key, t.clone()); t
    }
    fn paint(&mut self, regions: &[Region], view: [f64;4], size: usize) -> Vec<[u16;2]> {
        let mut out = vec![[0,0];size*size];
        for region in regions {
            let planes: Vec<_> = region.rows.iter().map(|r| self.plane(r.source,r.channel)).collect();
            let tables: Vec<Vec<f32>> = region.rows.iter().map(|r| { let w = Params { min:Some(r.min),max:Some(r.max),gamma:r.gamma,..Default::default() }.resolve(None); (0..256).map(|v|w.map(v as f32)*r.weight).collect() }).collect();
            let group = GroupTerms {weight:1.0, terms:planes.iter().zip(&tables).map(|(p,t)| Term::U8 {raw:&p.data,table:t}).collect()};
            let mut fused = vec![0u16;N*N*2];
            fuse_all(&[group],None,N*N,1024,&mut fused);
            for y in 0..size { for x in 0..size {
                let wx=view[0]+(x as f64+0.5)*(view[1]-view[0])/size as f64;
                let wy=view[2]+(y as f64+0.5)*(view[3]-view[2])/size as f64;
                if wx>=0.0 && wx<N as f64 && wy>=0.0 && wy<N as f64 && inside(&region.polygon,wx,wy) {
                    let i=wy as usize*N+wx as usize; out[y*size+x]=[fused[2*i],fused[2*i+1]];
                }
            }}
        }
        out
    }
}
fn inside(p:&[[f64;2]], x:f64,y:f64)->bool {
    let mut hit=false;
    for i in 0..p.len() { let a=p[i]; let b=p[(i+1)%p.len()]; if (a[1]>y)!=(b[1]>y) && x < (b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0] { hit=!hit; } }
    hit
}
fn rect(x0:f64,y0:f64,x1:f64,y1:f64)->Vec<[f64;2]> {vec![[x0,y0],[x1,y0],[x1,y1],[x0,y1]]}
fn region(source:u16, polygon:Vec<[f64;2]>) -> Region { Region {polygon,rows:vec![Row{source,channel:0,min:20.,max:230.,gamma:1.,weight:0.7},Row{source,channel:1,min:40.,max:255.,gamma:2.,weight:0.2}]} }
const VIEW:[f64;4]=[0.,128.,0.,128.];
#[test]
fn separate_sources_windows_and_same_tile_geometry() {
    let a=region(1,rect(0.,0.,64.,128.));
    let mut b=region(2,rect(64.,0.,128.,128.)); b.rows[0].gamma=0.5; b.rows[1].weight=0.6; b.rows.remove(0);
    let mut e=Experiment::new(); let single_a=e.paint(&[a.clone()],VIEW,N); let single_b=e.paint(&[b.clone()],VIEW,N);
    let both=e.paint(&[a.clone(),b.clone()],VIEW,N);
    for i in 0..N*N { assert_eq!(both[i],if i%N<64 {single_a[i]} else {single_b[i]}); }
    // Same channel names and different sources have separate cache slots.
    assert_ne!(e.ids[&(1,1)],e.ids[&(2,1)]); assert_ne!(single_a[32*N+32],single_b[32*N+96]);
    // Overlapping bounding boxes, disjoint triangles; explicit pixel-centre oracle.
    let mut c=a.clone(); c.polygon=vec![[0.,0.],[128.,0.],[0.,128.]];
    let mut d=b.clone(); d.polygon=vec![[128.,128.],[128.,0.],[0.,128.]];
    let ca=e.paint(&[c.clone()],VIEW,N); let db=e.paint(&[d.clone()],VIEW,N); let cd=e.paint(&[c,d],VIEW,N);
    for y in 0..N { for x in 0..N {let i=y*N+x; assert_eq!(cd[i],if x+y<127 {ca[i]} else {db[i]});}}
    // Later ROI overwrites earlier ROI, including black pixels.
    let mut overlap=b.clone(); overlap.polygon=rect(32.,16.,96.,112.);
    let aa=e.paint(&[a.clone()],VIEW,N); let bb=e.paint(&[overlap.clone()],VIEW,N); let ab=e.paint(&[a.clone(),overlap.clone()],VIEW,N);
    for y in 0..N {for x in 0..N {let i=y*N+x; assert_eq!(ab[i],if (32..96).contains(&x)&&(16..112).contains(&y) {bb[i]} else {aa[i]});}}
    let ba=e.paint(&[overlap,a],VIEW,N); assert_ne!(ab[40*N+40],ba[40*N+40]);
}
#[test]
fn switching_view_and_parameter_edits_reuse_cached_planes() {
    let a=region(1,rect(0.,0.,64.,128.)); let b=region(2,rect(64.,0.,128.,128.));
    let mut e=Experiment::new(); let reference=e.paint(&[a.clone(),b.clone()],VIEW,N);
    let count=e.loads.clone();
    for view in [VIEW,[16.,80.,8.,72.],[32.,128.,0.,96.],VIEW] {e.paint(&[b.clone()],view,N); e.paint(&[a.clone(),b.clone()],view,N);}
    assert_eq!(e.paint(&[a.clone(),b.clone()],VIEW,N),reference); assert_eq!(e.loads,count);
    let mut changed=a.clone(); changed.rows[0].gamma=0.5; changed.rows[1].weight=0.8;
    let now=e.paint(&[changed,b],VIEW,N); assert_eq!(e.loads,count);
    for y in 0..N {for x in 64..N {assert_eq!(now[y*N+x],reference[y*N+x]);}}
    // Same raw identity is shared across regions.
    e.paint(&[a.clone(),a],VIEW,N); assert_eq!(e.loads,count);
}
#[test]
fn timings_and_memory() {
    let a=region(1,rect(0.,0.,64.,128.)); let b=region(2,rect(64.,0.,128.,128.)); let mut e=Experiment::new();
    e.paint(&[a.clone()],VIEW,N); let one_bytes=e.cache.bytes();
    let measure=|e:&mut Experiment,r:&[Region]| {let start=Instant::now(); for _ in 0..100 {std::hint::black_box(e.paint(r,VIEW,N));} start.elapsed().as_secs_f64()*10.0};
    let single=measure(&mut e,&[a.clone()]); e.paint(&[a.clone(),b.clone()],VIEW,N); let two_bytes=e.cache.bytes(); let double=measure(&mut e,&[a,b]);
    eprintln!("SPIKE 128x128 CPU mean_ms single={single:.4} double={double:.4} cache_bytes single={one_bytes} double={two_bytes}; canvas_bytes={} temporary_fused_bytes_per_region={}",N*N*4,N*N*4);
}
