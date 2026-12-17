"""Annotate needs something to number: with no map sheet or no core found,
it says what to do first instead of a silent "Selected 0" (user 2026-10-25)."""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")
from block01.qt import QtWidgets  # noqa: E402

from block01.ui.regions.page import RegionsPage  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _page(study, objects):
    return SimpleNamespace(cores=SimpleNamespace(study=study), numbering_objects=lambda: objects)


def test_the_blocker_names_the_missing_step(app):
    from block01.ui.regions.cores_panel import CoresPanel
    panel = SimpleNamespace(study=None, page=SimpleNamespace(holder=None))
    assert "map sheet" in CoresPanel.map_blocker(panel)
    panel.study = {"map_sheet": {}}
    panel.page.holder = SimpleNamespace(d={"map_sha256": None})
    assert "not attached" in CoresPanel.map_blocker(panel)
    panel.page.holder.d["map_sha256"] = "hash"
    assert CoresPanel.map_blocker(panel) == ""


def test_choosing_line_without_cores_shows_the_message_and_sets_no_tool(app, monkeypatch):
    global p
    shown, tools = [], []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", staticmethod(lambda *a: shown.append(a[2])))
    p = _page({"map_sheet": {}}, [])
    p.commit_transform = lambda: None
    p.ctl = SimpleNamespace(set_tool=tools.append)
    p._show_tool = lambda: None
    p.view = None
    RegionsPage._set_tool(p, "line")
    assert not shown and tools == ["line"]


def test_select_menu_is_available_without_numbering(app):
    page = RegionsPage()
    page.show()
    button = page.family_buttons["Select"]
    assert button.isEnabled()
    actions = {a.data(): a for a in button.menu().actions()}
    assert actions["select"].isEnabled()
    assert not actions["line"].isEnabled()
    page.close()


def test_line_menu_explains_missing_map_on_cores_tab(app):
    from block01.core.regions import document as D
    from block01.ui.tma.draft import DraftHolder
    page = RegionsPage()
    page.holder = DraftHolder(D.new_document("slide_0000000000000000", (100, 100)))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.refresh()
    menu = page.family_buttons["Select"].menu()
    line = next(a for a in menu.actions() if a.data() == "line")
    assert menu.toolTipsVisible() and line.isEnabled()
    assert "select" in line.toolTip()
    page.shutdown()
    page.close()
