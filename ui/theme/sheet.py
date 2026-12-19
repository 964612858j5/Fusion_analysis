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
    from .widgets import button_qss, _LIGHT_ACCENT, _rgba
    roles = "\n".join(
        button_qss(role, cls=f'{cls}[ds="{role}"]', _tokens=t)
        for cls in ("QPushButton", "QToolButton")
        for role in ("panel", "run", "danger", "ghost", "toggle", "seg")
    )
    panel_rules = []
    for color, light in _LIGHT_ACCENT.items():
        active = light if t['name'] == 'light' else color
        role = color[1:]
        panel_rules.append(f'QGroupBox[ds="g2_panel_{role}"]{{border-color:{_rgba(active, 0.55 if t["name"] == "light" else 0.45)};color:{active};}}')
        panel_rules.append(f'QGroupBox[ds="g2_s15_{role}"]{{border-color:{active};color:{active};}}')
    panels = "\n".join(panel_rules)
    g3_dark_fields = ('QWidget[ds="g3_channels"] QWidget#ChannelDockRoot QLineEdit, '
                      'QWidget[ds="g3_channels"] QWidget#ChannelDockRoot QDoubleSpinBox '
                      '{ background:#1c1c1c; }') if t['name'] == 'dark' else ''
    return f"""
{panels}
QPushButton[ds="patch_color"][roi_current="1"]:checked {{ border-color:{'#111111' if t['name'] == 'light' else '#ffffff'}; }}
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
QWidget[ds="g3_channels"] {{ background:{'#fff' if t['name'] == 'light' else '#1c1c1c'}; }}
QWidget[ds="g3_channels"] QWidget#ChannelDockRoot {{ background:{t['layer1'] if t['name'] == 'light' else '#1c1c1c'}; }}
QWidget[ds="g3_channels"] QListWidget[ds="channel_list"] {{ background:{t['layer1'] if t['name'] == 'light' else '#1c1c1c'}; }}
QWidget[ds="g3_channels"] QPushButton[ds="panel"] {{ background:{t['layer2'] if t['name'] == 'light' else '#1c1c1c'}; }}
{g3_dark_fields}
QFrame[ds="g3_rule"] {{ color:{'#aaa' if t['name'] == 'light' else '#333'}; }}
QWidget[ds="g3_results"] {{ background:{t['layer1']}; }}
QFrame[ds="g3_mask_panel"] {{ background:{t['layer1']};color:{t['text2']}; }}
QFrame[ds="g3_mask_panel"] QLabel {{ color:{t['text3']}; background:{t['layer1']}; }}
QFrame[ds="g3_mask_panel"] QRadioButton {{ color:{t['text2']}; }}
QLabel[ds="g3_text2"], QCheckBox[ds="g3_text2"] {{ color:{t['text2']}; }}
QLabel[ds="g3_text3"] {{ color:{t['text3']}; }}
QLabel[ds="g3_danger"] {{ color:{t['danger']}; }}
QLabel[ds="g3_warning"] {{ color:{'#965300' if t['name'] == 'light' else t['warning']}; }}
QLabel[ds="g3_grey"] {{ color:{'#61666b' if t['name'] == 'light' else '#999'}; }}
QLabel[ds="g3_warn"] {{ color:{'#965300' if t['name'] == 'light' else '#ffd166'}; }}
QLabel[ds="g3_tag"] {{ color:{'#805000' if t['name'] == 'light' else '#e5c07b'}; }}
QLabel[ds="g3_group"] {{ color:{'#31363b' if t['name'] == 'light' else '#ddd'}; }}
QLabel[ds="g3_dist"] {{ color:{'#31363b' if t['name'] == 'light' else '#ccc'}; }}
QLabel[ds="g3_title"] {{ color:{'#31363b' if t['name'] == 'light' else '#eee'}; }}
QLabel[ds="g2_heading"] {{ color:{'#31363b' if t['name'] == 'light' else '#eee'}; background:{'#f1f3f5' if t['name'] == 'light' else '#1a1a1a'}; }}
QLabel[ds="g2_prompt"] {{ color:{'#31363b' if t['name'] == 'light' else '#eee'}; }}
QLabel[ds="g2_metrics"] {{ color:{'#31363b' if t['name'] == 'light' else '#ddd'}; background:{'#f1f3f5' if t['name'] == 'light' else '#111'}; }}
QLabel[ds="g2_progress"] {{ color:{'#31363b' if t['name'] == 'light' else '#ccc'}; background:{'#f1f3f5' if t['name'] == 'light' else '#111'}; }}
QLabel[ds="g2_notice"] {{ color:{'#965300' if t['name'] == 'light' else '#fa8'}; background:{'#fff4e5' if t['name'] == 'light' else '#221'}; }}
QListWidget[ds="g2_list"] {{ background:{'#fff' if t['name'] == 'light' else '#111'}; border:1px solid {'#aaa' if t['name'] == 'light' else '#333'}; }}
QListWidget[ds="g2_list"]::item:selected {{ background:{'#d8e6fa' if t['name'] == 'light' else '#1f2f3f'}; }}
QPushButton[ds="g2_choice"] {{ background:{'#f1f3f5' if t['name'] == 'light' else '#1a1a1a'}; }}
QLabel[ds="g2_hint"] {{ color:{'#61666b' if t['name'] == 'light' else '#555'}; }}
QLabel[ds="g2_blue"] {{ color:{'#245cbb' if t['name'] == 'light' else '#8fb8ff'}; }}
QLabel[ds="g2_selection"] {{ color:{'#245cbb' if t['name'] == 'light' else '#4af'}; border-color:{'#245cbb' if t['name'] == 'light' else '#4af'}; }}
QLabel[ds="g2_grid_header"] {{ color:{'#31363b' if t['name'] == 'light' else '#ccc'}; border-color:{'#999' if t['name'] == 'light' else '#444'}; }}
QLabel[ds="g2_grid_header_fill"] {{ color:{'#31363b' if t['name'] == 'light' else '#ccc'}; background:{'#f1f3f5' if t['name'] == 'light' else '#1c1c1c'}; border-color:{'#999' if t['name'] == 'light' else '#444'}; }}
QWidget[ds="g2_grid_surface"] {{ background:{'#fff' if t['name'] == 'light' else '#0d0d0d'}; }}
QPushButton[ds="g2_select"] {{ background:{'#f1f3f5' if t['name'] == 'light' else '#333'}; color:{'#31363b' if t['name'] == 'light' else '#aaa'}; border-color:{'#888' if t['name'] == 'light' else '#555'}; }}
QPushButton[ds="g2_select"]:hover {{ background:{'#d8e6fa' if t['name'] == 'light' else '#445'}; color:{'#0f1115' if t['name'] == 'light' else '#fff'}; }}
QPushButton[ds="g2_selected"] {{ background:#246;color:#fff;border-color:#4af; }}
QPushButton[ds="g2_fullscreen"] {{ background:{'#e9f1ff' if t['name'] == 'light' else '#335'};color:{'#245cbb' if t['name'] == 'light' else '#8cf'};border-color:{'#245cbb' if t['name'] == 'light' else '#8cf'}; }}
QPushButton[ds="g2_fullscreen"]:hover {{ background:{'#d8e6fa' if t['name'] == 'light' else '#446'}; }}
QPushButton[ds="g2_fullscreen"]:disabled {{ background:{'#f1f3f5' if t['name'] == 'light' else '#222'};color:{'#81858c' if t['name'] == 'light' else '#444'}; }}
QGroupBox[ds="g2_search_box"] {{ border-color:{'#888' if t['name'] == 'light' else '#666'}; color:{'#31363b' if t['name'] == 'light' else '#ccc'}; }}
QLabel[ds="g2_777"] {{ color:{'#61666b' if t['name'] == 'light' else '#777'}; }}
QCheckBox[ds="g2_aaa"] {{ color:{'#61666b' if t['name'] == 'light' else '#aaa'}; }}
QComboBox[ds="g2_s15_combo"] {{ background:{'#fff' if t['name'] == 'light' else '#1a1a1a'}; color:{'#31363b' if t['name'] == 'light' else '#ddd'}; border-color:{'#999' if t['name'] == 'light' else '#444'}; }}
QComboBox[ds="g2_s15_combo"]:disabled {{ color:{'#81858c' if t['name'] == 'light' else '#555'}; }}
QLabel[ds="g2_s15_note"] {{ color:{'#314656' if t['name'] == 'light' else '#cdd'}; background:{'#eaf2f8' if t['name'] == 'light' else '#202830'}; border-color:{'#8aa8bc' if t['name'] == 'light' else '#2c3e50'}; }}
QLabel[ds="g2_badge_running"] {{ color:{'#965300' if t['name'] == 'light' else '#e5c07b'}; }}
QLabel[ds="g2_badge_done"] {{ color:{'#16723a' if t['name'] == 'light' else '#6bffa0'}; }}
QLabel[ds="g2_badge_stopped"] {{ color:{'#965300' if t['name'] == 'light' else '#ffb86c'}; }}
QLabel[ds="g2_badge_failed"] {{ color:{'#b02020' if t['name'] == 'light' else '#ff6b6b'}; }}
QLabel[ds="g2_badge_queued"] {{ color:{'#245c88' if t['name'] == 'light' else '#8ecae6'}; }}
QLabel[ds="g2_badge_idle"] {{ color:{'#61666b' if t['name'] == 'light' else '#777'}; }}
QLabel[ds="g2_badge_excluded"] {{ color:{'#61666b' if t['name'] == 'light' else '#666'}; }}
QWidget[ds="g2_row_running"] {{ background:{'#fff4dc' if t['name'] == 'light' else '#2a2416'}; }}
QWidget[ds="g2_row_done"] {{ background:{'#e5f4e8' if t['name'] == 'light' else '#2a2a2a'}; }}
QWidget[ds="g2_row_stopped"] {{ background:{'#fff4e5' if t['name'] == 'light' else '#2a2016'}; }}
QWidget[ds="g2_row_failed"] {{ background:{'#ffebeb' if t['name'] == 'light' else '#2a1616'}; }}
QLabel[ds="g2_old_warning"] {{ color:{'#965300' if t['name'] == 'light' else '#e5c07b'}; }}
QLabel[ds="g2_teal"] {{ color:{'#1f6e78' if t['name'] == 'light' else '#56b6c2'}; }}
QLabel[ds="g2_loaded"] {{ color:{'#16723a' if t['name'] == 'light' else '#4c4'}; }}
QLabel[ds="g2_loaded_warn"] {{ color:{'#965300' if t['name'] == 'light' else '#fa8'}; }}
QProgressBar[ds="g2_progress_bar"] {{ color:{'#111' if t['name'] == 'light' else '#fff'};border-color:{'#888' if t['name'] == 'light' else '#444'}; }}
QProgressBar[ds="g2_progress_bar"]::chunk {{ background:#2a5; }}
QProgressBar[ds="g2_s15_progress"] {{ background:{'#fff' if t['name'] == 'light' else '#111'};border-color:#4a9; }}
QProgressBar[ds="g2_s15_progress"]::chunk {{ background:#4a9; }}
QPushButton[ds="g2_apply"] {{ background:{'#e3f2f1' if t['name'] == 'light' else '#255'};color:{'#165b58' if t['name'] == 'light' else 'white'}; }}
QPushButton[ds="g2_apply"]:hover {{ background:{'#c6e8e5' if t['name'] == 'light' else '#377'}; }}
QPushButton[ds="g2_apply"]:disabled {{ background:{'#f1f3f5' if t['name'] == 'light' else '#333'};color:{'#81858c' if t['name'] == 'light' else '#555'}; }}
QPushButton[ds="g2_back"] {{ color:{'#965300' if t['name'] == 'light' else '#fa8'};border-color:{'#965300' if t['name'] == 'light' else '#fa8'}; }}
QPushButton[ds="g2_back"]:hover {{ background:{'#fff4e5' if t['name'] == 'light' else '#321'}; }}
QLabel[ds="g2_run_warning"] {{ color:{'#965300' if t['name'] == 'light' else t['warning']}; }}
QLineEdit[ds="g2_resolved_path"] {{ color:{t['text'] if t['name'] == 'light' else '#aaa'}; }}
QPushButton[ds="g2_browse"] {{ color:{'#245cbb' if t['name'] == 'light' else '#4d96ff'};border-color:{'#245cbb' if t['name'] == 'light' else '#4d96ff'}; }}
QPushButton[ds="g2_browse"]:hover {{ background:{'#e9f1ff' if t['name'] == 'light' else '#1a2a4a'}; }}
QPushButton[ds="g2_manual"] {{ background:{'#e9eef6' if t['name'] == 'light' else '#444'};color:{'#31363b' if t['name'] == 'light' else '#ccc'}; }}
QPushButton[ds="g2_manual"]:hover {{ background:#258;color:white; }}
QLabel[ds="g2_fusion_unsaved"] {{ color:{'#965300' if t['name'] == 'light' else '#f4c45e'}; }}
QLabel[ds="g2_fusion_saved"] {{ color:{'#16723a' if t['name'] == 'light' else '#6bffa0'}; }}
QPushButton[ds="g2_yes"] {{ color:{'#247342' if t['name'] == 'light' else '#4fa36d'};border-color:{'#247342' if t['name'] == 'light' else '#4fa36d'};background:{'#f1f3f5' if t['name'] == 'light' else '#1a1a1a'}; }}
QPushButton[ds="g2_yes"]:checked {{ background:#4fa36d;color:#111; }}
QPushButton[ds="g2_no"] {{ color:{'#914646' if t['name'] == 'light' else '#a35f5f'};border-color:{'#914646' if t['name'] == 'light' else '#a35f5f'};background:{'#f1f3f5' if t['name'] == 'light' else '#1a1a1a'}; }}
QPushButton[ds="g2_no"]:checked {{ background:#a35f5f;color:#111; }}
QPushButton[ds="g2_continue"] {{ background:{'#18783f' if t['name'] == 'light' else '#2a5'};color:white; }}
QPushButton[ds="g2_continue"]:hover {{ background:{'#126b38' if t['name'] == 'light' else '#3b6'}; }}
QLabel[ds="g2_bbb"] {{ color:{'#52575c' if t['name'] == 'light' else '#bbb'}; }}
QLabel[ds="g2_aaa"] {{ color:{'#61666b' if t['name'] == 'light' else '#aaa'}; }}
QLabel[ds="g2_999"] {{ color:{'#61666b' if t['name'] == 'light' else '#999'}; }}
QLabel[ds="g2_888"] {{ color:{'#61666b' if t['name'] == 'light' else '#888'}; }}
QLabel[ds="g2_ddd"] {{ color:{'#31363b' if t['name'] == 'light' else '#ddd'}; }}
QLabel[ds="g2_warn"] {{ color:{'#965300' if t['name'] == 'light' else '#ffd166'}; }}
QLabel[ds="g2_bad"] {{ color:{'#b02020' if t['name'] == 'light' else '#ff6b6b'}; }}
QLabel[ds="g2_text3"] {{ color:{t['text3']}; }}
QLabel[ds="g2_tile_label"] {{ color:{'#31363b' if t['name'] == 'light' else '#ddd'}; background:{'#f1f3f5' if t['name'] == 'light' else '#1a1a1a'}; }}
QFrame[ds="g2_patch"][checked="0"] {{ background:{'#f1f3f5' if t['name'] == 'light' else '#1a1a1a'}; }}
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
QLabel[ds="channel_state"][state="unchanged"] {{ color:{t['text3']}; font-size:11px; }}
QLabel[ds="channel_state"][state="unsaved"] {{ color:{'#a66a00' if t['name'] == 'light' else '#f4c45e'}; font-size:11px; }}
QLabel[ds="channel_state"][state="saved"] {{ color:{'#178348' if t['name'] == 'light' else '#56d990'}; font-size:11px; }}
QLabel[ds="channel_state"][state="nucleus"] {{ color:{'#1f8c9a' if t['name'] == 'light' else '#56b6c2'}; font-size:11px; }}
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
