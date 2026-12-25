"""The automatic restore of a Step1 session when a ROI is opened: a session of
another ROI or project is refused, and that is only printed. (The `Load
Previous Step1 Session` button is gone, user ruling 2026-12-24.)
"""
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest

pytest.importorskip("block01.qt")
from block01.qt import QtWidgets  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def win(app, monkeypatch):
    from block01.ui.main_window import MainWindow
    w = MainWindow()
    said = []
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(QtWidgets.QMessageBox, name,
                            staticmethod(lambda *a, _n=name, **k: said.append((_n, a[2]))))
    w._said = said
    yield w
    w.close()


def test_the_automatic_restore_still_only_prints(win, tmp_path, capsys):
    a = tmp_path / "A" / "step1"
    b = tmp_path / "B" / "step1"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    other = b / "step1_session.json"
    other.write_text(json.dumps({"handoff_schema_version": 2, "version": 2}), encoding="utf-8")
    win.step0_output = {"step1_dir": str(a)}
    assert win._load_previous_step1_session(auto=True, path=str(other)) is False
    assert win._said == []
    assert "another ROI or project" in capsys.readouterr().out
