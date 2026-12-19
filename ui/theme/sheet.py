"""One application style sheet and palette from a token dict
(docs/v17_desktop_ui_plan.md §7-§8).

SCOPED: the sheet styles only widgets that carry a role -- the dynamic
property `ds` -- plus tool tips, menus and scroll bars. Nothing matches a
bare QWidget, so viewer canvases, GL widgets, pyqtgraph and overlays are
never touched. The palette gives unstyled chrome its base colours.

Roles (phase 1):
  ds=bar       the step bar and Step0's load row (a QFrame / QWidget)
  ds=step      a step in the step bar (QLabel); on=1 for the current one
  ds=stepsep   the arrow between two steps
  ds=field     a text field (QLineEdit)
  ds=primary   the main action of its row (Load, Save)
  ds=outline   a secondary button with a hairline (Browse, Tissue Navigator)
  ds=split     the triangle beside a primary button (Save's menu)
  ds=caption   a quiet status line

Buttons, tool buttons, tab bars and message boxes WITHOUT a role get the
neutral in-panel look (user rulings 2026-11-03: every button and tab
hovers); a widget's own sheet still wins property by property.

Menus and scroll bars take the palette's colours only: a sheet rule on them
changes their metrics (codex review: scroll bar 14 -> 10 px, the Save menu's
size), and geometry is not this phase's to change (plan §8).
"""

from ...qt import QtGui

from . import tokens as T


def _qcolor(value):
    value = str(value)
    if value.startswith("rgba("):
        r, g, b, a = (float(v) for v in value[5:-1].split(","))
        return QtGui.QColor(int(r), int(g), int(b), int(round(a * 255)))
    return QtGui.QColor(value)


def palette(t):
    """The base colours of everything the sheet does not style."""
    pal = QtGui.QPalette()
    roles = {
        QtGui.QPalette.Window: t["canvas"],
        QtGui.QPalette.WindowText: t["text"],
        QtGui.QPalette.Base: t["layer1"],
        QtGui.QPalette.AlternateBase: t["layer2"],
        QtGui.QPalette.Text: t["text"],
        QtGui.QPalette.Button: t["layer2"],
        QtGui.QPalette.ButtonText: t["text"],
        QtGui.QPalette.BrightText: t["danger"],
        QtGui.QPalette.Highlight: t["accent"],
        QtGui.QPalette.HighlightedText: t["on_primary"] if t["name"] == "dark" else "#FFFFFF",
        QtGui.QPalette.ToolTipBase: t["tooltip_bg"],
        QtGui.QPalette.ToolTipText: t["tooltip_text"],
        QtGui.QPalette.Link: t["accent"],
        QtGui.QPalette.PlaceholderText: t["caption"],
    }
    for role, value in roles.items():
        pal.setColor(role, _qcolor(value))
    for role in (QtGui.QPalette.WindowText, QtGui.QPalette.Text, QtGui.QPalette.ButtonText):
        pal.setColor(QtGui.QPalette.Disabled, role, _qcolor(t["disabled_text"]))
    return pal


def stylesheet(t):
    r_sm, r_md = T.RADIUS_SM, T.RADIUS_MD
    from .widgets import button_qss
    roles = "\n".join(
        button_qss(role, cls=f'{cls}[ds="{role}"]', _tokens=t)
        for cls in ("QPushButton", "QToolButton")
        for role in ("panel", "run", "danger", "ghost", "toggle", "seg")
    )
    return f"""
QPushButton:!flat {{ background:{t['layer2']}; color:{t['text2']}; border:1px solid {t['border']};
    border-radius:{r_sm}px; padding:3px 10px; }}
QPushButton:!flat:hover {{ background:{t['layer3']}; color:{t['text']}; }}
QPushButton:!flat:pressed {{ background:{t['active']}; }}
QPushButton:!flat:checked {{ background:{t['active']}; color:{t['text']}; border:1px solid {t['border_strong']}; }}
QPushButton:!flat:disabled {{ background:{t['layer1']}; color:{t['disabled_text']}; }}
QToolButton {{ background:transparent; color:{t['text2']}; border:1px solid transparent;
    border-radius:{r_sm}px; padding:1px 2px; }}
QToolButton:hover {{ background:{t['hover']}; color:{t['text']}; }}
QToolButton:pressed {{ background:{t['pressed']}; }}
QTabWidget::pane {{ border:1px solid {t['border']}; }}
QTabBar::tab {{ background:transparent; color:{t['text3']}; padding:5px 12px;
    border:1px solid transparent; border-top-left-radius:{r_sm}px; border-top-right-radius:{r_sm}px; }}
QTabBar::tab:hover {{ background:{t['hover']}; color:{t['text2']}; }}
QTabBar::tab:pressed {{ background:{t['pressed']}; }}
QTabBar::tab:selected {{ background:{t['layer1']}; color:{t['text']};
    border:1px solid {t['border']}; border-bottom-color:{t['layer1']}; }}
*[ds="bar"] {{ background:{t['bar']}; }}
QLabel[ds="step"] {{ font-size:12px; color:{t['caption']}; padding:4px 12px;
    border-radius:{r_md}px; background:transparent; }}
QLabel[ds="step"]:hover {{ color:{t['text2']}; background:{t['hover']}; }}
QLabel[ds="step"][on="1"] {{ color:{t['text']}; font-weight:bold;
    background:{t['active']}; }}
QLabel[ds="stepsep"] {{ color:{t['caption']}; background:transparent; }}
QLabel[ds="caption"] {{ color:{t['text3']}; background:transparent; }}
QLabel[ds="accent_caption"] {{ color:{t['accent']}; background:transparent; }}
QLabel[ds="text_caption"] {{ color:{t['text']}; background:transparent; }}
QGroupBox[ds="neutral_box"] {{ border-color:{t['border']}; color:{t['text2']}; }}
QLabel[ds="status_success"] {{ color:{'#16723a' if t['name'] == 'light' else '#6bffa0'}; }}
QLabel[ds="status_warning"] {{ color:{'#a65100' if t['name'] == 'light' else '#ffb86c'}; }}
QLabel[ds="status_error"] {{ color:{'#b02020' if t['name'] == 'light' else '#ff6b6b'}; }}
QPushButton[ds="patch_color"]:hover {{ background:{t['hover']}; }}
QLineEdit[ds="field"] {{ font-size:11px; background:{t['layer1']}; color:{t['text']};
    border:1px solid {t['border_strong']}; border-radius:{r_sm}px; padding:2px 6px;
    selection-background-color:{t['accent']}; }}
QLineEdit[ds="field"]:focus {{ border:1px solid {t['accent']}; }}
QPushButton[ds="outline"] {{ font-size:10px; color:{t['text']}; background:transparent;
    border:1px solid {t['border_strong']}; border-radius:{r_sm}px; padding:2px 8px; }}
QPushButton[ds="outline"]:hover {{ background:{t['hover']}; color:{t['text']}; }}
QPushButton[ds="outline"]:pressed {{ background:{t['pressed']}; color:{t['text']}; }}
QPushButton[ds="outline"]:disabled {{ color:{t['disabled_text']}; border-color:{t['border']}; }}
QPushButton[ds="primary"] {{ font-weight:bold; color:{t['on_primary']};
    background:{t['primary']}; border:none; border-radius:{r_md}px; padding:2px 14px; }}
QPushButton[ds="primary"]:hover {{ background:{t['primary_hover']}; color:{t['on_primary']}; }}
QPushButton[ds="primary"]:pressed {{ background:{t['text3']}; color:{t['on_primary']}; }}
QPushButton[ds="primary"]:disabled {{ background:{t['layer3']}; color:{t['disabled_text']}; }}
QPushButton[ds="primary"][corner="left"] {{ border-top-right-radius:0px;
    border-bottom-right-radius:0px; }}
QToolButton[ds="split"] {{ color:{t['on_primary']}; background:{t['primary']}; border:none;
    border-left:1px solid {t['border_strong']}; border-top-right-radius:{r_md}px;
    border-bottom-right-radius:{r_md}px; padding:0 6px; }}
QToolButton[ds="split"]:hover {{ background:{t['primary_hover']}; color:{t['on_primary']}; }}
QToolButton[ds="split"]:disabled {{ background:{t['layer3']}; color:{t['disabled_text']}; }}
QToolButton[ds="split"]::menu-indicator {{ image:none; width:0px; }}
{roles}
QWidget#ChannelDockRoot {{ background:{t['layer1']}; }}
QWidget#ChannelDockRoot QLineEdit {{ background:{t['layer2']}; color:{t['text']};
    border:1px solid {t['border_strong']}; border-radius:4px; padding:2px 6px; font-size:10px; }}
QGroupBox[ds="channel_frame"] {{ border:1px solid {t['accent']}; color:{t['accent']}; }}
QGroupBox[ds="intensity_frame"] {{ border:1px solid {'#8E44C8' if t['name'] == 'light' else '#c678dd'}; color:{'#8E44C8' if t['name'] == 'light' else '#c678dd'}; }}
QGroupBox[ds="step0_patch_frame"] {{ border:1px solid {'#3E9C45' if t['name'] == 'light' else '#98c379'}; color:{'#3E9C45' if t['name'] == 'light' else '#98c379'}; }}
QGroupBox[ds="step0_metrics_frame"] {{ border:1px solid {'#1F8C9A' if t['name'] == 'light' else '#56b6c2'}; color:{'#1F8C9A' if t['name'] == 'light' else '#56b6c2'}; }}
QGroupBox[ds="step0_decision_frame"] {{ border:1px solid {'#D13B47' if t['name'] == 'light' else '#e06c75'}; color:{'#D13B47' if t['name'] == 'light' else '#e06c75'}; }}
QLabel[ds="warning_notice"] {{ color:{'#a65100' if t['name'] == 'light' else '#ffb86c'};
    background:{'#fff4e5' if t['name'] == 'light' else '#2a1f14'};
    border:1px solid {'#c77d24' if t['name'] == 'light' else '#704b1f'}; }}
QListWidget[ds="channel_list"] {{ background:{t['layer1']}; border:1px solid {t['border']}; }}
QListWidget[ds="channel_list"]::item {{ border-bottom:1px solid {t['border']}; }}
QListWidget[ds="channel_list"]::item:hover {{ background:{t['hover']}; }}
QListWidget[ds="channel_list"]::item:selected, QListWidget[ds="channel_list"]::item:selected:hover {{ background:{t['active']}; }}
QListWidget[ds="navigator_list"] {{ background:{t['layer1']}; color:{t['text']}; border:1px solid {t['border']}; }}
QListWidget[ds="navigator_list"]::item:selected {{ background:{t['active']}; color:{t['text']}; }}
QLabel[ds="channel_name"] {{ color:{t['text']}; background:transparent; }}
QLabel[ds="channel_state"] {{ color:{t['text3']}; background:transparent; }}
QWidget[ds="channel_row"] {{ background:transparent; }}
QWidget[ds="channel_row"][correction="computing"] {{ background:{'#fff4d8' if t['name'] == 'light' else '#2a2a1a'}; border-radius:3px; }}
QWidget[ds="channel_row"][correction="done"] {{ background:{'#e3f4e3' if t['name'] == 'light' else '#1a2e1a'}; border-radius:3px; }}
QLabel[ds="channel_swatch"] {{ border:1px solid {t['border_strong']}; }}
QProgressBar[ds="correction_progress"] {{ border:1px solid {t['border_strong']}; border-radius:4px; background:{t['layer1']}; color:{t['text']}; }}
QProgressBar[ds="correction_progress"]::chunk {{ background:{'#d8e8ff' if t['name'] == 'light' else '#30527a'}; border-radius:3px; }}
QWidget[ds="channel_row"] QCheckBox::indicator {{ border:1px solid {t['text3']}; background:{t['layer2']}; }}
QWidget[ds="channel_row"] QCheckBox::indicator:checked {{ border:1px solid {t['accent']}; background:{t['layer2']}; }}
QWidget[ds="channel_row"] QCheckBox::indicator:disabled {{ border:1px solid {t['border']}; background:{t['layer3']}; }}
QToolTip {{ color:{t['tooltip_text']}; background:{t['tooltip_bg']}; border:none;
    border-radius:{r_sm}px; padding:4px 8px; }}
QMessageBox {{ background:{t['layer1']}; }}
QMessageBox QLabel {{ color:{t['text']}; }}
QMessageBox QPushButton {{ background:transparent; color:{t['text']};
    border:1px solid {t['border_strong']}; border-radius:{r_md}px; padding:4px 14px; min-width:64px; }}
QMessageBox QPushButton:hover {{ background:{t['hover']}; }}
QMessageBox QPushButton:pressed {{ background:{t['pressed']}; }}
QMessageBox QPushButton:default {{ background:{t['primary']}; color:{t['on_primary']};
    border:1px solid {t['primary']}; font-weight:bold; }}
QMessageBox QPushButton:default:hover {{ background:{t['primary_hover']}; color:{t['on_primary']}; }}
QMessageBox QPushButton:default:pressed {{ background:{t['text3']}; color:{t['on_primary']}; }}
QMessageBox QPushButton[ds="danger"] {{ background:transparent; color:{t['danger']};
    border:1px solid {t['danger']}; font-weight:normal; }}
QMessageBox QPushButton[ds="danger"]:hover {{ background:{t['hover']}; color:{t['danger']}; }}
"""
