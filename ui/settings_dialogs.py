"""The two dialogs of settings reuse (v17L): `Export settings` and
`Apply settings`. They show and ask; `core/settings_file.py` knows what the
settings are and the main window reads and fills the pages."""

from ..core import settings_file as sf
from ..qt import QtCore, QtWidgets
from ..utils import segmentation_param_schema as ps
from . import theme

TITLES = {"correction": "Background correction", "intensity": "Intensity", "fusion": "Fusion",
          "segmentation": "Segmentation", "step4": "Step4 statistics"}

_STEP4_LABELS = {"mean": "Mean", "sum": "Sum", "std": "Std dev", "min": "Min", "max": "Max",
                 "median": "Median", "p90": "P90", "p95": "P95", "gini": "Gini"}

CHOOSE = "Choose…"
LEAVE_OUT = "Leave out"


def _count(n, what):
    return f"{n} {what}" + ("" if n == 1 else "s")


def summary(key, part):
    """One line on what a part holds."""
    if not part:
        return "not set"
    if key == "correction":
        return "radius, sigma, choice per channel"
    if key == "intensity":
        return f"Min / Max / Gamma of {_count(len(part), 'channel')}"
    if key == "fusion":
        return "groups, weights, colours, nucleus channel"
    if key == "segmentation":
        bits = ([ps.display_name(part["step2"]["method"]), "parameters"] if "step2" in part else [])
        return ", ".join(bits + (["pre-segmentation methods"] if "preseg_methods" in part else []))
    names = [_STEP4_LABELS[k] for k in part["statistics"] + part["distribution"]]
    markers = f" · {_count(len(part['markers']), 'marker')}" if part["markers"] else ""
    return ", ".join(names) + markers


def _label(text, role="", bold=False):
    out = QtWidgets.QLabel(text)
    out.setTextFormat(QtCore.Qt.PlainText)
    if role:
        theme.role(out, role)
    if bold:
        out.setStyleSheet("font-weight:bold;")
    return out


class _PartsDialog(QtWidgets.QDialog):
    """What both dialogs show: a headline, the five parts, the buttons."""

    def __init__(self, parent, title, headline, parts, action):
        super().__init__(parent)
        self.setWindowTitle(title)
        self._lay = QtWidgets.QVBoxLayout(self)
        self._lay.setSpacing(8)
        self._lay.addStrut(538)             # wider when a line needs it, never cut
        self._lay.addWidget(_label(headline, bold=True))
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(8, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setColumnStretch(1, 1)
        self.checks = {}
        for row, key in enumerate(sf.PARTS):
            box = QtWidgets.QCheckBox(TITLES[key])
            known = bool(parts.get(key))
            box.setChecked(known)
            box.setEnabled(known)
            box.toggled.connect(lambda _on: self._parts_changed())
            grid.addWidget(box, row, 0)
            grid.addWidget(_label(summary(key, parts.get(key)), "" if known else "caption"), row, 1)
            self.checks[key] = box
        self._lay.addLayout(grid)
        self._buttons = QtWidgets.QHBoxLayout()
        self._buttons.addStretch()
        self.ok_button = QtWidgets.QPushButton(action)
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self.accept)
        self.cancel_button = QtWidgets.QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        self._buttons.addWidget(self.ok_button)
        self._buttons.addWidget(self.cancel_button)

    def parts(self):
        return [key for key, box in self.checks.items() if box.isChecked()]

    def _parts_changed(self):
        self.ok_button.setEnabled(bool(self.parts()))


class ExportSettingsDialog(_PartsDialog):
    def __init__(self, parent, slide, parts):
        super().__init__(parent, "Export settings", f"From: {slide}", parts, "Export…")
        self._lay.addWidget(_label("Not included: ROIs, cores, patches.", "caption"))
        self._lay.addLayout(self._buttons)
        self._parts_changed()


class _Combo(QtWidgets.QComboBox):
    def wheelEvent(self, event):                            # noqa: N802
        event.ignore()              # scrolling the list never changes a match


class ApplySettingsDialog(_PartsDialog):
    """`target` is `settings_file.slide_info` of the open slide."""

    def __init__(self, parent, file_name, data, target):
        super().__init__(parent, "Apply settings", f"{file_name}  →  {target['slide']}",
                         data["parts"], "Apply")
        self._data, self._channels = data, list(target["channels"])
        self._nucleus = target.get("nucleus")
        self._combos, self._chosen = {}, {}         # source channel -> combo / its text
        self._heading = _label("", bold=True)
        self._lay.addWidget(self._heading)
        self._scroll = QtWidgets.QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._lay.addWidget(self._scroll)
        self._only_here = _label("", "caption")
        self._only_here.setWordWrap(True)
        self._lay.addWidget(self._only_here)
        for text in self._differences(data["source"], target):
            line = _label(text, "g3_warning")
            line.setWordWrap(True)
            self._lay.addWidget(line)
        self._lay.addWidget(_label("Current settings on this slide are replaced. "
                                   "Existing results are kept. Nothing is computed."))
        self._lay.addLayout(self._buttons)
        self._parts_changed()

    @staticmethod
    def _differences(source, target):
        out = []
        a, b = source.get("pixel_size_um"), target.get("pixel_size_um")
        if a and b and any(abs(p - q) > 0.001 * max(p, q) for p, q in zip(a, b)):
            def shown(size, digits):
                y, x = (f"{v:.{digits}f}" for v in size)
                return y if y == x else f"{y} × {x}"
            digits = 2 if shown(a, 2) != shown(b, 2) else 4
            out.append(f"⚠ Pixel size differs: {shown(a, digits)} µm → {shown(b, digits)} µm. "
                       "Sizes in pixels are applied unchanged.")
        a, b = source.get("dtype"), target.get("dtype")
        if a and b and a != b:
            out.append(f"⚠ Data type differs: {a} → {b}. Min / Max are applied unchanged.")
        return out

    def _parts_changed(self):
        """The channels the ticked parts need, with the answers given so far."""
        names = sf.carrying(self._data, self.parts())
        missing = [ch for ch in names if ch not in self._channels]
        self._heading.setText(f"Channels: {len(names) - len(missing)} matched by name, "
                              f"{len(missing)} not found on this slide")
        self._heading.setVisible(bool(names))
        body = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(body)
        grid.setContentsMargins(8, 0, 8, 0)
        grid.setHorizontalSpacing(14)
        grid.setColumnStretch(1, 1)
        self._combos = {}
        self._matched = [ch for ch in names if ch in self._channels]
        used = set()
        for row, ch in enumerate(names):
            grid.addWidget(_label(ch), row, 0)
            if ch not in missing:
                grid.addWidget(_label(f"✓ {ch}", "status_success"), row, 1)
                continue
            combo = _Combo()
            combo.addItem(CHOOSE)
            for target in self._channels:
                # (a marker never goes on this slide's nucleus channel)
                if target not in self._matched and (
                        target != self._nucleus or ch == sf.nucleus_of(self._data)):
                    combo.addItem(target, target)
            if ch != sf.nucleus_of(self._data):
                combo.addItem(LEAVE_OUT)
            before = self._chosen.get(ch, CHOOSE)
            combo.setCurrentIndex(0 if before in used else max(0, combo.findText(before)))
            used.add(combo.currentData())
            combo.currentIndexChanged.connect(lambda _i: self._answers_changed())
            self._combos[ch] = combo
            grid.addWidget(combo, row, 1)
        self._scroll.setWidget(body)
        self._scroll.setVisible(bool(names))
        self._scroll.setFixedHeight(min(260, body.sizeHint().height() + 4))
        self._answers_changed()

    def _answers_changed(self):
        self._chosen.update({ch: c.currentText() for ch, c in self._combos.items()})
        taken = {c.currentData(): ch for ch, c in self._combos.items() if c.currentData()}
        for ch, combo in self._combos.items():          # one channel here, one channel there
            for i in range(combo.count()):
                target = combo.itemData(i)
                combo.model().item(i).setEnabled(not target or taken.get(target, ch) == ch)
        rest = sf.only_here(self._data, dict({ch: ch for ch in self._matched}, **{
            ch: c.currentData() for ch, c in self._combos.items() if c.currentData()}), self._channels)
        self._only_here.setText("Only on this slide, not set: " + ", ".join(rest))
        self._only_here.setVisible(bool(rest) and bool(self._matched or self._combos))
        self.ok_button.setEnabled(bool(self.parts()) and all(
            c.currentText() != CHOOSE for c in self._combos.values()))

    def combo(self, channel):
        return self._combos[channel]

    def answers(self):
        """{source channel: this slide's channel, or None for Leave out}."""
        return {ch: c.currentData() for ch, c in self._combos.items()}
