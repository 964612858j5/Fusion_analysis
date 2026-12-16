"""A number typed with a decimal point is that number, whatever the system's
numeric format (block01/main.py `use_decimal_point_numbers`).

Under LC_NUMERIC=de_DE an Intensity box turned "0.5" into 5.0."""

import pytest

from block01.qt import QtCore, QtTest, QtWidgets
from block01 import main as app_main


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_a_point_is_the_decimal_mark_even_under_a_comma_locale(app):
    saved = QtCore.QLocale()
    try:
        # what a German numeric format does to a box built without the fix
        QtCore.QLocale.setDefault(QtCore.QLocale(QtCore.QLocale.Language.German,
                                                 QtCore.QLocale.Country.Germany))
        broken = QtWidgets.QDoubleSpinBox()
        broken.setDecimals(3)
        broken.setRange(0.0, 100000.0)
        assert broken.valueFromText("0.5") != 0.5      # the bug, reproduced

        app_main.use_decimal_point_numbers()
        box = QtWidgets.QDoubleSpinBox()
        box.setDecimals(3)
        box.setRange(0.0, 100000.0)
        assert box.valueFromText("0.5") == 0.5
        assert box.textFromValue(0.5) == "0.500"
        assert box.textFromValue(1234.5) == "1234.500"   # no group separator
    finally:
        QtCore.QLocale.setDefault(saved)


# ── a console that goes away (block01/main.py `survive_a_lost_console`) ──

class _ClosedPipe:
    """A stdout whose reader is gone: what a restarted desktop-icons
    extension leaves an app it started."""
    encoding = "utf-8"

    def write(self, _text):
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


def test_a_print_into_a_closed_desktop_pipe_is_dropped_not_raised(monkeypatch):
    monkeypatch.setattr("sys.stdout", _ClosedPipe())
    monkeypatch.setattr("sys.stderr", _ClosedPipe())
    app_main.survive_a_lost_console()
    app_main.survive_a_lost_console()                   # idempotent
    import sys
    assert not isinstance(sys.stdout._stream, app_main._LostConsoleSafeStream)
    print("[explore] switching source: CK19 -> PDL1", flush=True)
    print("again", file=sys.stderr, flush=True)
    assert sys.stdout.encoding == "utf-8"               # the rest is the stream's


def test_typed_point_and_typed_comma_both_mean_a_half(app):
    """Typed at the keyboard, as a user does: "0.5" and the "0,5" a German
    numeric format taught them are both 0.5 -- never 5.0 or 0.0."""
    saved = QtCore.QLocale()
    try:
        app_main.use_decimal_point_numbers()
        for typed in ("0.5", "0,5"):
            box = QtWidgets.QDoubleSpinBox()
            box.setDecimals(2)
            box.setRange(-10.0, 10000.0)
            box.show()
            box.lineEdit().selectAll()
            QtTest.QTest.keyClicks(box, typed)
            box.interpretText()
            assert box.value() == 0.5, (typed, box.text())
            box.close()
    finally:
        QtCore.QLocale.setDefault(saved)


def test_a_character_the_console_cannot_encode_is_not_a_lost_console(monkeypatch):
    """Only a console that is really gone is dropped; an encoding error is
    raised as before and later output still gets through (Astra review)."""
    import io
    import sys
    buf = io.BytesIO()
    latin = io.TextIOWrapper(buf, encoding="latin-1", errors="strict")
    monkeypatch.setattr("sys.stdout", latin)
    app_main.survive_a_lost_console()
    with pytest.raises(UnicodeEncodeError):
        print("\u2713", flush=True)
    print("still here", flush=True)
    assert b"still here" in buf.getvalue()
