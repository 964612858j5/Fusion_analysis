"""Plan step 3: the shared patch strip (`ui/patch_strip.py`).

  * the look Step1 had before the move, letter for letter: the menu button's
    style sheet, the 42 x 22 buttons, the spacing, the menu's minimum width;
  * at most seven inline buttons, a menu action for every patch;
  * a click on a button or a menu action is `chosen(index)`;
  * the selection marks the button and the action; labels and styles per
    patch; no patches -> the menu button is disabled, "No patches yet";
  * `buttons` / `menu_actions` stay the SAME list objects across rebuilds
    (the window's old names are aliases of them).
"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from block01.qt import QtWidgets  # noqa: E402

from block01.ui import patch_strip as ps  # noqa: E402

@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def strip(app):
    made = ps.PatchStrip()
    made.seen = []
    made.chosen.connect(made.seen.append)
    return made


def test_the_look_is_step1s(strip):
    # the one shared definition (the theme's "ghost" button since the desktop UI
    # redesign, 5501cf9), no longer the pre-theme copy below
    assert strip.menu_button.styleSheet() == ps.MENU_BUTTON_QSS
    assert strip.menu_button.text() == "Patch" and strip.menu_button.height() == 22
    assert ps.STEP1_INLINE_PATCH_BUTTONS == 7
    assert (ps.STEP1_PATCH_BTN_W, ps.STEP1_PATCH_BTN_H, ps.STEP1_PATCH_BTN_SPACING) == (42, 22, 4)
    assert ps.step1_patch_menu_width() == 7 * 42 + 6 * 4
    assert strip.menu.minimumWidth() == ps.step1_patch_menu_width()
    assert strip.container.spacing() == 4
    strip.rebuild(3, lambda i: f"P{i + 1}")
    assert all(b.width() == 42 and b.height() == 22 and b.isCheckable() for b in strip.buttons)


def test_seven_inline_and_every_patch_in_the_menu(strip):
    buttons, actions = strip.buttons, strip.menu_actions
    strip.rebuild(20, lambda i: f"P{i + 1}")
    assert len(strip.buttons) == 7 and len(strip.menu_actions) == 20
    assert [a.text() for a in strip.menu_actions][-1] == "P20"
    assert strip.menu.minimumWidth() == ps.step1_patch_menu_width()
    strip.rebuild(2, lambda i: f"P{i + 1}")
    assert len(strip.buttons) == 2 and len(strip.menu_actions) == 2
    assert strip.buttons is buttons and strip.menu_actions is actions      # the same lists


def test_clicks_and_menu_actions_are_chosen(strip):
    strip.rebuild(10, lambda i: f"P{i + 1}")
    strip.buttons[3].click()
    strip.menu_actions[8].trigger()
    assert strip.seen == [3, 8]


def test_the_selection_labels_and_styles(strip):
    strip.rebuild(9, lambda i: f"P{i + 1}")
    strip.set_selected(8)
    assert [a.isChecked() for a in strip.menu_actions] == [False] * 8 + [True]
    assert not any(b.isChecked() for b in strip.buttons)
    strip.set_selected(2)
    assert [b.isChecked() for b in strip.buttons] == [False, False, True] + [False] * 4
    strip.set_entry(2, "Mark A ✓", "QPushButton{background:#123456;}")
    assert strip.buttons[2].text() == "Mark A ✓" and strip.menu_actions[2].text() == "Mark A ✓"
    assert strip.buttons[2].styleSheet() == "QPushButton{background:#123456;}"
    strip.set_entry(8, "P9 ⟳", "ignored for a menu-only patch")
    assert strip.menu_actions[8].text() == "P9 ⟳"


def test_no_patches(strip):
    strip.rebuild(0, lambda i: "")
    assert not strip.menu_button.isEnabled() and strip.menu_button.toolTip() == "No patches yet"
    strip.rebuild(1, lambda i: "P1")
    assert strip.menu_button.isEnabled() and strip.menu_button.toolTip() == "1 patch — click to choose"


def test_the_holder_puts_both_parts_in_one_widget(strip):
    holder = strip.holder()
    assert strip.holder() is holder
    assert strip.menu_button.parent() is holder


def test_holder_fits_buttons_on_resize(app, strip):
    holder = strip.holder()
    strip.rebuild(10, lambda i: f'P{i + 1}')
    holder.show()
    for count, extra in ((3, 20), (6, 15), (1, 9), (7, 20)):
        width = strip.menu_button.sizeHint().width() + count * (ps.STEP1_PATCH_BTN_W + ps.STEP1_PATCH_BTN_SPACING) + extra
        holder.resize(width, 22)
        app.processEvents()
        shown = [b for b in strip.buttons if b.isVisible()]
        assert len(shown) == count
        assert all(a.geometry().right() < b.geometry().left() for a, b in zip(shown, shown[1:]))
        assert strip.menu_button.x() == 0
        assert shown[0].x() - strip.menu_button.geometry().right() - 1 == ps.STEP1_PATCH_BTN_SPACING
        assert all(b.x() - a.geometry().right() - 1 == ps.STEP1_PATCH_BTN_SPACING
                   for a, b in zip(shown, shown[1:]))
        assert len(strip.menu_actions) == 10
    strip.set_selected(8)
    app.processEvents()
    assert strip.menu_actions[8].isChecked()
    holder.close()


def test_rebuild_uses_the_parent_layout_width_immediately(app, strip):
    host = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(host)
    holder = strip.holder()
    layout.addWidget(holder)
    layout.addStretch(1)
    strip.rebuild(0, lambda i: '')
    host.resize(600, 60)
    host.show()
    app.processEvents()
    strip.rebuild(10, lambda i: f'P{i + 1}')
    assert sum(not b.isHidden() for b in strip.buttons) == 7
    assert holder.minimumSizeHint().width() >= strip.menu_button.sizeHint().width()
    host.close()
