import hashlib
import json

import numpy as np
import pytest
import tifffile

from block01.qt import QtWidgets
from block01.ui.step0 import step0_page as sp
from block01.utils.roi_project import ensure_project_manifest
from test_step0_workspace_geometry_ready import app, geometry, overviews, roi, settle


def snapshot(folder):
    return {str(path.relative_to(folder)): (hashlib.sha256(path.read_bytes()).hexdigest()
                                           if path.is_file() else None)
            for path in folder.rglob('*')}


def test_save_new_project_uses_schema_2(app, tmp_path, monkeypatch):
    slide = tmp_path / 'synthetic.ome.tif'
    data = np.zeros((2, 64, 64), dtype=np.uint16)
    data[:, 10:50, 10:50] = 1000
    tifffile.imwrite(str(slide), data, ome=True,
                     metadata={'axes': 'CYX', 'Channel': {'Name': ['DAPI', 'CD8']}})
    project = tmp_path / 'project'
    project.mkdir()
    for name in ('information', 'warning', 'critical'):
        monkeypatch.setattr(QtWidgets.QMessageBox, name, staticmethod(lambda *_a, **_k: None))
    page = sp.Step0Page()
    try:
        page._ome_path_edit.setText(str(slide))
        page._out_path_edit.setText(str(project))
        page._reload_from_paths()
        overviews(page)
        geometry(page, [roi()])
        settle(page)
        page._save_and_continue()
        settle(page)
        assert json.loads((project / 'project_manifest.json').read_text())['project_schema_version'] == 2
    finally:
        page.stop_background_jobs()
        page.close()


@pytest.mark.parametrize('manifest', [b'{"project_schema_version": 1}', b'{"version": 1}',
                                      b'{"project_schema_version": 7}', b'{not json'])
def test_incompatible_project_is_refused_without_writes(app, tmp_path, monkeypatch, manifest):
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project_manifest.json').write_bytes(manifest)
    (project / 'nested').mkdir()
    (project / 'nested' / 'data.bin').write_bytes(b'synthetic project data')
    slide = tmp_path / 'synthetic.ome.tif'
    data = np.zeros((2, 64, 64), dtype=np.uint16)
    data[:, 10:50, 10:50] = 1000
    tifffile.imwrite(str(slide), data, ome=True,
                     metadata={'axes': 'CYX', 'Channel': {'Name': ['DAPI', 'CD8']}})
    warnings = []
    for name in ('information', 'critical'):
        monkeypatch.setattr(QtWidgets.QMessageBox, name, staticmethod(lambda *_a, **_k: None))
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning',
                        staticmethod(lambda *args, **_k: warnings.append(args)))
    before = snapshot(project)
    page = sp.Step0Page()
    try:
        page._ome_path_edit.setText(str(slide))
        page._out_path_edit.setText(str(project))
        page._reload_from_paths()                     # Load: the workspace chooser is refused
        settle(page)
        assert len(warnings) == 1 and warnings[0][1] == "Not a project of this version"
        assert snapshot(project) == before
        overviews(page)
        geometry(page, [roi()])
        settle(page)
        page._save_and_continue()                     # Save: refused, nothing written
        settle(page)
        assert len(warnings) == 2
        assert snapshot(project) == before
    finally:
        page.stop_background_jobs()
        page.close()


def test_ensure_manifest_does_not_upgrade_schema_1(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    path = project / 'project_manifest.json'
    path.write_bytes(b'{"project_schema_version": 1, "custom": "unchanged"}\n')
    before = snapshot(project)
    ensure_project_manifest(str(project), str(tmp_path / 'synthetic.ome.tif'))
    assert snapshot(project) == before
