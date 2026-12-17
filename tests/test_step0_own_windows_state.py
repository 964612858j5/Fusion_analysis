"""Step0 keeps its own Min/Max/Gamma: the display state's two window tables.

User ruling 2026-10-27 (docs/v17_step0_own_ranges_plan.md): Step0 has its
own windows (STEP0) and Step1, Step2, Step3 and Regions share one set
(SHARED). Every reader and writer names its table, SHARED by default; a seed
is one pixel answer that fills every table still empty and never an answer.
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")

from block01.qt import QtWidgets  # noqa: E402

from block01.core import display_identity as di  # noqa: E402
from block01.core.display_identity import SHARED_TABLE, STEP0_TABLE  # noqa: E402
from block01.ui import block01_display as bd  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


A = di.DatasetIdentity("/tmp/own_windows_A.ome.tiff", "1:1")
B = di.DatasetIdentity("/tmp/own_windows_B.ome.tiff", "2:2")


def _state():
    state = bd.ChannelDisplayState()
    state.bind(A)
    heard = {"shared": [], "step0": []}
    state.mapping_changed.connect(heard["shared"].append)
    return state, heard


def test_all_scopes_share_one_window_and_signal(app):
    state, heard = _state()
    state.set_mapping("CD3", 1, 2, 1)
    state.set_mapping("CD3", 5, 6, 0.8, table=STEP0_TABLE)
    assert state.mapping("CD3") == state.mapping("CD3", table=STEP0_TABLE) == (5., 6., .8)
    assert heard["shared"] == ["CD3", "CD3"]


def test_a_seed_fills_only_missing_windows(app):
    state, heard = _state()
    state.set_mapping("CD3", 5, 6, 1, table=STEP0_TABLE)
    assert state.missing_tables("CD3") == ()
    assert state.fill_seed("CD3", 1, 9) == ()
    assert state.mapping("CD3") == (5., 6., 1.)
    assert state.fill_seed("CD8", 1, 9) == (SHARED_TABLE,)
    assert state.mapping("CD8", table=STEP0_TABLE) == (1., 9., 1.)


@pytest.mark.parametrize("nucleus_first", [True, False])
def test_dapi_seed_uses_same_window_for_both_roles(app, nucleus_first):
    state, _ = _state()
    state.fill_seed("DAPI", 3, 30, .9, nucleus=nucleus_first)
    state.fill_seed("DAPI", 1, 100, 1, nucleus=not nucleus_first)
    assert state.mapping("DAPI") == state.mapping("DAPI", nucleus=True) == (3., 30., .9)


def test_dapi_seed_reuses_existing_full_record(app):
    state, _ = _state()
    state.window_records()["params"]["DAPI"] = {"min": 3., "max": 30., "gamma": .9}
    state.fill_seed("DAPI", 1, 100, nucleus=True)
    assert state.mapping("DAPI") == state.mapping("DAPI", nucleus=True) == (3., 30., .9)


def test_replace_mappings_installs_exactly_the_set_named(app):
    state, heard = _state()
    state.set_mapping("CD3", 1.0, 2.0, origin="t")
    state.set_mapping("CD8", 1.0, 4.0, origin="t")
    heard["shared"].clear()

    changed = state.replace_mappings({("CD3", False): (7.0, 8.0, 1.0)},
                                     origin="handoff")

    assert state.mappings() == {("CD3", False): (7.0, 8.0, 1.0)}
    assert sorted(changed) == [("CD3", False), ("CD8", False)]
    assert sorted(heard["shared"]) == ["CD3", "CD8"]
    assert heard["step0"] == []


def test_an_install_and_cancelled_restore_keep_one_window(app):
    state, heard = _state()
    state.set_mapping("CD3", 3, 4)
    state.prepare_restore(A, {"mappings": {("CD3", False): (9., 10., 1.)}})
    assert state.mapping("CD3", table=STEP0_TABLE) == (9., 10., 1.)
    state.cancel_restore("test")
    assert state.mapping("CD3") == (3., 4., 1.)
    heard["shared"].clear()
    assert state.install({"mappings": {("CD3", False): (5., 6., 1.)}})
    assert heard["shared"] == ["CD3"]


def test_both_tables_and_their_records_follow_the_slide(app):
    state, _heard = _state()
    state.set_mapping("CD3", 3.0, 4.0, origin="t", table=STEP0_TABLE)
    state.window_records(STEP0_TABLE)["params"]["CD3"] = {"min": 3.0, "max": 4.0}

    state.bind(B)
    assert state.mapping("CD3", table=STEP0_TABLE) is None
    assert state.window_records(STEP0_TABLE)["params"] == {}

    state.bind(A)
    assert state.mapping("CD3", table=STEP0_TABLE) == (3.0, 4.0, 1.0)
    assert state.window_records(STEP0_TABLE)["params"]["CD3"]["max"] == 4.0


class _Worker:
    def __init__(self):
        self.submitted = []

    def submit(self, binding, channel, array, nucleus=False):
        self.submitted.append((channel, nucleus))
        return True


def _services(monkeypatch):
    services = bd.Block01DisplayServices()
    services.state.bind(A)
    worker = _Worker()
    monkeypatch.setattr(services, "_seed_worker_ready", lambda: worker)
    monkeypatch.setattr(services, "lowres_array",
                        lambda ch: np.linspace(1, 50, 64, dtype=np.float32))
    return services, worker


def test_seed_is_not_requested_for_an_existing_window(app, monkeypatch):
    services, worker = _services(monkeypatch)
    state = services.state
    state.set_mapping("CD3", 2., 20., origin="t", table=STEP0_TABLE)
    assert services.request_mapping_seed("CD3") is False
    assert worker.submitted == []


def test_a_late_seed_cannot_overwrite_a_user_window(app, monkeypatch):
    services, worker = _services(monkeypatch)
    state = services.state
    binding = state.binding()
    assert services.request_mapping_seed("CD3") is True
    state.set_mapping("CD3", 3., 30., origin="t", table=STEP0_TABLE)
    services._on_mapping_seeded({"channel": "CD3", "binding": binding,
                                 "min": 1., "max": 50., "gamma": 1.})
    assert state.mapping("CD3") == (3., 30., 1.)
