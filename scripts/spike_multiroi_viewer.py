#!/usr/bin/env python3
"""Isolated two-session GL experiment. Generates only synthetic OME-TIFFs.
Run in a venv with this branch's extension. --baseline uses an unmodified core.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import resource
import sys
import tempfile
import time

os.environ.setdefault('QT_SCALE_FACTOR', '1')
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('block01', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
module = importlib.util.module_from_spec(spec)
sys.modules['block01'] = module
spec.loader.exec_module(module)
import numpy as np
import tifffile
import zarr
from block01.qt import QtCore, QtGui, QtWidgets, QOpenGLWidget
from OpenGL import GL
import fusion_viewer_core as fvc
from block01.ui.core_gl_session import CoreGlSession
from block01.ui.step1_core_adapter import build_raw_manifest, build_corrected_manifest
from block01.ui.step1_core_binding import core_config
from block01.ui.step1_viewer_mount import demo_budgets
from block01.viewer.raw_tile_provider import RawTileProvider
from block01.viewer.step1_source import Step1SourceTable

N = 256
VIEW = [0., N, 0., N]
ROWS = [[(0, 5., 240., 1.2, 1., 0.1, 0., .8), (1, 10., 210., .8, 0., .8, .2, .5)],
        [(0, 20., 200., .7, 0., .2, 1., .7), (1, 5., 230., 1.4, .8, 0., .5, .6)]]
POLYS = [[(12., 20.), (170., 20.), (170., 210.), (12., 210.)],
         [(90., 65.), (242., 65.), (242., 235.), (90., 235.)]]

class Host(QOpenGLWidget):
    def __init__(self, cores, baseline):
        super().__init__()
        fmt = self.format()
        fmt.setRenderableType(QtGui.QSurfaceFormat.RenderableType.OpenGL)
        fmt.setVersion(3, 3); fmt.setProfile(QtGui.QSurfaceFormat.OpenGLContextProfile.CoreProfile)
        fmt.setStencilBufferSize(8); fmt.setSamples(0); fmt.setSwapInterval(0); self.setFormat(fmt)
        self.setFixedSize(N, N); self.cores = cores; self.baseline = baseline
        self.order = [0] if baseline else [0, 1]; self.reports = []; self.sessions = []
        self.paint_error = None; self.paint_samples = []; self.paint_count = 0
    def initializeGL(self):
        try:
            for core in self.cores:
                session = CoreGlSession(core, owner=self, on_notice=lambda: None, tag=lambda: 'spike', channel_name=str)
                session.attach_gl(self.context()); self.sessions.append(session)
            print('GL', GL.glGetString(GL.GL_VERSION), GL.glGetString(GL.GL_RENDERER), 'requested/actual format stencil', self.format().stencilBufferSize(), flush=True)
        except Exception as exc:
            self.paint_error = exc
    def check_error(self):
        if self.paint_error is not None:
            raise RuntimeError('GL callback failed') from self.paint_error
    def paintGL(self):
        if self.paint_error is not None:
            return
        try:
            start = time.perf_counter()
            self.reports = []
            dpr = self.devicePixelRatioF()
            w, h = round(self.width()*dpr), round(self.height()*dpr)
            for i, index in enumerate(self.order):
                if i == 0:
                    report = self.sessions[index].paint(self.defaultFramebufferObject(), w, h, VIEW)
                else:
                    report = self.cores[index].paint(self.defaultFramebufferObject(), w, h, VIEW, keep_colour=True)
                if report.get('error') or report.get('read_failure'):
                    raise RuntimeError(str(report))
                self.reports.append(report)
            GL.glFinish()
            self.paint_samples.append((time.perf_counter()-start)*1000)
            self.paint_count += 1
        except Exception as exc:
            self.paint_error = exc
    def capture(self, order):
        self.order = order
        self.check_error()
        count = self.paint_count
        image = self.grabFramebuffer().convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
        self.check_error()
        if image.isNull() or self.paint_count != count + 1:
            raise RuntimeError('Expected one paint and a framebuffer; use a graphical OpenGL session')
        w, h = image.width(), image.height()
        expected = (round(self.width()*self.devicePixelRatioF()), round(self.height()*self.devicePixelRatioF()))
        if (w, h) != expected or image.bytesPerLine() != w*4:
            raise RuntimeError(f'Unexpected framebuffer {(w,h)}, expected {expected}, stride {image.bytesPerLine()}')
        return np.frombuffer(image.constBits(), dtype=np.uint8).reshape(h, w, 4).copy()

def pct(values):
    return {f'p{q}': round(float(np.percentile(values, q)), 4) for q in (50, 95, 99)}

def run(args):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    with tempfile.TemporaryDirectory(prefix='v1_synthetic_') as td:
        y, x = np.indices((N, N)); sources = []; tables = []
        for i in range(1 if args.baseline else 2):
            if i == 0:
                v = (((x-72)**2+(y-90)**2 < 48**2)*170 + ((x-145)**2+(y-140)**2 < 35**2)*70 + (x+y)%23).clip(0,255)
            else:
                v = (45 + (np.sin(x/11.)*np.cos(y/13.)+1)*75 + (x*y)%35).clip(0,255)
            data = np.stack([v, (v * .47 + (x*3+y*2)%77).clip(0,255)]).astype('uint8')
            path = Path(td)/f'synthetic_{i}.ome.tif'
            tifffile.imwrite(path, data, tile=(256,256), metadata={'axes':'CYX','Channel':{'Name':['same', 'other']}}, ome=True)
            sources.append(RawTileProvider(str(path)))
            zp=Path(td)/f'corrected_{i}.zarr'
            root=zarr.open_group(str(zp),mode='w'); root.attrs['mode']='roi_only'
            group=root.require_group('R'); group.attrs.update({'roi_name':'R','bbox_fullres':[0,N,0,N]})
            for k,name in enumerate(('same','other')):
                corrected = np.clip(data[k].astype(np.float32)*.3 + 95, 0, 255)
                corrected[100:120, 120:140] = 0
                arr=group.create_dataset(name,data=corrected,chunks=(256,256))
                arr.attrs.update({'channel_name':name,'correction_method':'tophat','roi_name':'R','roi_bbox_fullres':[0,N,0,N],'source_shape':[N,N],'source_identity':f'synthetic-{i}-{name}'})
            tables.append(Step1SourceTable(decisions={'same':'tophat','other':'tophat'},corrected_zarr_path=str(zp),roi_name='R',roi_bbox=[0,N,0,N]))
        manifests = [build_corrected_manifest(table, src, [1]) for src, table in zip(sources, tables)]
        assert all(m['channels']['same']['source'] == 'corrected' for m in manifests)
        cores = [fvc.ViewerCore(build_raw_manifest(src), dict(core_config(demo_budgets()), threads=2), roi=[0,N,0,N], sources=(None if i == 0 else manifests[i])) for i, src in enumerate(sources)]
        if args.prepare_only:
            print('synthetic sources and sessions constructed:', len(cores), flush=True)
            for source in sources: source.close()
            return
        for i, core in enumerate(cores):
            core.set_display(ROWS[i], False); core.set_polygon(POLYS[i]); core.set_view(0,[0,0,N,N],1,False)
        host = Host(cores, args.baseline); host.show()
        deadline = time.monotonic()+20
        while time.monotonic()<deadline:
            app.processEvents(); host.capture([0] if args.baseline else [0,1]); app.processEvents()
            if all(c.idle() for c in cores) and all(r['shown'] >= r['wanted'] and r['channels'] >= 2 for r in host.reports): break
            time.sleep(.01)
        else: raise RuntimeError('timed out waiting for actual tiles: '+str(host.reports))
        a = host.capture([0]); print('single_A_sha256',hashlib.sha256(a.tobytes()).hexdigest(), flush=True)
        if args.baseline:
            print('single_rss_max',resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, 'gpu_bytes_A',cores[0].gpu_bytes(),flush=True)
            for session in host.sessions: session.close()
            host.makeCurrent()
            for session in host.sessions: session.release_gl()
            host.doneCurrent()
            for source in sources: source.close()
            host.close()
            return
        b = host.capture([1]); both = host.capture([0,1]); reverse = host.capture([1,0])
        h, w = a.shape[:2]
        yy, xx = np.indices((h, w)); wx=(xx+.5)*N/w; wy=(yy+.5)*N/h
        def rect(x0,y0,x1,y1,margin):
            return (wx>x0+margin)&(wx<x1-margin)&(wy>y0+margin)&(wy<y1-margin)
        ma=rect(12,20,170,210,2); mb=rect(90,65,242,235,2)
        outer_a=rect(12,20,170,210,-2); outer_b=rect(90,65,242,235,-2)
        def diff(u,v,m):
            assert np.any(m)
            return int(np.max(np.abs(u[m].astype(int)-v[m].astype(int))))
        assert diff(both,a,ma & ~outer_b)==0 and diff(both,b,mb)==0
        assert diff(reverse,b,mb & ~outer_a)==0 and diff(reverse,a,ma)==0
        assert not np.any(both[~(outer_a | outer_b),:3])
        assert np.any(a[ma & mb,:3] != b[ma & mb,:3])
        # Equal parameters isolate source identity from the display settings.
        cores[1].set_display(ROWS[0], False)
        same_b=host.capture([1]); same_both=host.capture([0,1])
        assert np.any(a[ma & mb,:3] != same_b[ma & mb,:3])
        assert diff(same_both,same_b,mb)==0 and diff(same_both,a,ma & ~outer_b)==0
        black=(wx>122)&(wx<138)&(wy>102)&(wy<118)
        assert np.all(same_b[black,:3]==0) and np.any(a[black,:3])
        assert np.all(same_both[black,:3]==0)
        cores[1].set_display(ROWS[1], False)
        before_image=host.capture([0,1]); before=cores[1].stats().copy(); gpu_before=cores[1].gpu_bytes()
        edit=list(ROWS[0]); edit[0]=(0,30.,180.,1.5,1.,.1,0.,.8); cores[0].set_display(edit,False)
        after_image=host.capture([0,1]); after=cores[1].stats().copy()
        assert after['reads'] == before['reads'] and after['gpu_uploads'] == before['gpu_uploads']
        assert np.any(before_image[ma & ~outer_b,:3] != after_image[ma & ~outer_b,:3])
        assert diff(before_image,after_image,mb)==0
        # Adjacent and overlapping bounding boxes with disjoint triangles.
        cases = [
            ([(10,10),(128,10),(128,240),(10,240)], [(128,10),(246,10),(246,240),(128,240)]),
            ([(10,10),(230,10),(10,230)], [(230,230),(230,20),(20,230)]),
        ]
        for polys in cases:
            for i, poly in enumerate(polys): cores[i].set_polygon(poly)
            ia=host.capture([0]); ib=host.capture([1]); combined=host.capture([0,1]); reversed_image=host.capture([1,0])
            masks=[]; outer_masks=[]
            for poly in polys:
                path=QtGui.QPainterPath(); path.moveTo(*poly[0])
                for point in poly[1:]: path.lineTo(*point)
                path.closeSubpath()
                mask=np.array([[path.contains(QtCore.QPointF((x+.5)*N/w,(y+.5)*N/h)) for x in range(w)] for y in range(h)])
                # Erode by two pixels to exclude GL rasterisation boundaries.
                masks.append(np.logical_and.reduce([np.roll(np.roll(mask,dy,0),dx,1) for dy in range(-2,3) for dx in range(-2,3)]))
                outer_masks.append(np.logical_or.reduce([np.roll(np.roll(mask,dy,0),dx,1) for dy in range(-2,3) for dx in range(-2,3)]))
            assert diff(combined,ia,masks[0] & ~outer_masks[1])==0
            assert diff(combined,ib,masks[1])==0
            assert diff(reversed_image,ib,masks[1] & ~outer_masks[0])==0
            assert diff(reversed_image,ia,masks[0])==0
            assert not np.any(combined[~(outer_masks[0] | outer_masks[1]),:3])
        for i, poly in enumerate(POLYS): cores[i].set_polygon(poly)
        host.capture([1,0]); restored=host.capture([0,1])
        assert diff(restored,host.capture([1]),mb)==0
        # Pan and zoom, then restore: compare each complete picture with its
        # single-session readback (interior pixels, 2-pixel edge margin).
        for epoch, view in enumerate(([20.,220.,15.,215.], [0.,256.,0.,256.]), 2):
            VIEW[:] = view
            for core in cores: core.set_view(0,[int(view[2]),int(view[0]),int(view[3]),int(view[1])],epoch,False)
            for _ in range(50):
                host.capture([0,1])
                if all(c.idle() for c in cores): break
                time.sleep(.01)
            ia=host.capture([0]); ib=host.capture([1]); combined=host.capture([0,1])
            # Both ROI interiors transformed to screen coordinates.
            yy,xx=np.indices((h,w)); wx=view[0]+(xx+.5)*(view[1]-view[0])/w; wy=view[2]+(yy+.5)*(view[3]-view[2])/h
            interior_b=(wx>92)&(wx<240)&(wy>67)&(wy<233)
            interior_a=(wx>14)&(wx<88)&(wy>22)&(wy<208)
            assert diff(combined,ia,interior_a)==0 and diff(combined,ib,interior_b)==0
        timings={}
        for order,name in [([0],'single'),([0,1],'double')]:
            for mode in ('steady', 'window_edit'):
                samples=[]
                for i in range(100):
                    if mode == 'window_edit':
                        row=list(ROWS[0]); row[0]=(0, 10.+(i%2)*20, 200., 1.2, 1., .1, 0., .8)
                        cores[0].set_display(row,False)
                    host.capture(order)
                    host.check_error()
                    samples.append(host.paint_samples[-1])
                timings[name+'_'+mode]=pct(samples)
        print(json.dumps({'geometry':'overlap, later wins','max_diff':0,'B_stats_before':before,'B_stats_after':after,'gpu_bytes_A':cores[0].gpu_bytes(),'gpu_bytes_B':gpu_before,'rss_max':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,'timing_ms':timings,'framebuffer':[w,h],'capacity_exceeded':[r['capacity_exceeded'] for r in host.reports]},indent=2),flush=True)
        for session in host.sessions: session.close()
        host.makeCurrent()
        for session in host.sessions: session.release_gl()
        host.doneCurrent()
        for source in sources: source.close()
        host.close()

if __name__ == '__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--baseline', action='store_true'); parser.add_argument('--prepare-only', action='store_true'); run(parser.parse_args())
