"""
block01/main.py — Entry point for the Fusion GUI application.
"""

import errno
import os
import json
from pathlib import Path
import sys
import multiprocessing as mp

# Windows (W1b): a Chinese console encodes with GBK and a "✓" in a status
# line raised UnicodeEncodeError inside a Qt slot. A character the console
# cannot show is escaped instead; set before anything below prints.
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):        # None (pythonw) or not a text stream
            pass


class _LostConsoleSafeStream:
    """sys.stdout / sys.stderr that survive the console going away.

    Started from the desktop icon, the app's output is a pipe owned by the
    desktop-icons extension (GNOME DING); when that extension restarts the
    pipe's reader is gone and every later `print` raises BrokenPipeError.
    The app prints in hundreds of places, often just before the work a click
    asked for -- on 2026-12-16 such a print stopped the full image from
    following PDL1 out of compare mode. Output that cannot be written is
    dropped; everything else is the wrapped stream's.
    """

    def __init__(self, stream):
        self._stream = stream
        self._lost = False

    @staticmethod
    def _console_gone(exc):
        """Only a console that is really gone: a pipe with no reader, a
        closed or invalid descriptor, a closed file. Anything else -- a
        character the encoding cannot write, say -- is raised as before."""
        if isinstance(exc, UnicodeError):
            return False
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return True
        if isinstance(exc, OSError):
            return exc.errno in (errno.EPIPE, errno.EBADF, errno.EIO)
        return isinstance(exc, ValueError)          # I/O on a closed file

    def write(self, text):
        if self._lost:
            return len(text)
        try:
            return self._stream.write(text)
        except (OSError, ValueError) as exc:
            if not self._console_gone(exc):
                raise
            self._lost = True
            return len(text)

    def flush(self):
        if self._lost:
            return
        try:
            self._stream.flush()
        except (OSError, ValueError) as exc:
            if not self._console_gone(exc):
                raise
            self._lost = True

    def __getattr__(self, name):
        return getattr(self._stream, name)


def survive_a_lost_console():
    """Wrap stdout/stderr once (idempotent); a missing stream is left alone."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and not isinstance(stream, _LostConsoleSafeStream):
            setattr(sys, name, _LostConsoleSafeStream(stream))


from .qt import QtCore, QtGui, QtWidgets
import pyqtgraph as pg

pg.setConfigOptions(antialias=True, imageAxisOrder="row-major")

from .ui.main_window import MainWindow
from .utils.gui_watchdog import start_gui_watchdog


class _DecimalCommaIsAPoint(QtCore.QObject):
    """Turns a comma key typed into a QDoubleSpinBox into a decimal point."""

    def eventFilter(self, obj, event):
        if (event.type() == QtCore.QEvent.Type.KeyPress
                and event.text() == ","
                and self._decimal_box(obj) is not None):
            point = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress,
                                    QtCore.Qt.Key.Key_Period,
                                    event.modifiers(), ".")
            QtWidgets.QApplication.sendEvent(obj, point)
            return True
        return False

    @staticmethod
    def _decimal_box(obj):
        if isinstance(obj, QtWidgets.QDoubleSpinBox):
            return obj
        if isinstance(obj, QtWidgets.QLineEdit) and isinstance(
                obj.parent(), QtWidgets.QDoubleSpinBox):
            return obj.parent()
        return None


def use_decimal_point_numbers():
    """Every number box reads and shows a decimal POINT: "0.5" is a half.

    Qt's spin boxes follow the system's LC_NUMERIC. Under de_DE (a German
    numeric format on a Chinese desktop, as on the 4090 machine) the comma is
    the decimal mark and the point a group separator, so typing 0.5 into an
    Intensity min/max box gave 5.0 and only "0,5" worked. The C locale is the
    one decimal mark everywhere, and it shows no group separators. Set before
    the first widget is made: a widget takes the default locale when built.
    """
    from .qt import QtCore
    QtCore.QLocale.setDefault(QtCore.QLocale.c())
    # ...and a COMMA typed into a decimal box is a decimal mark too, so the
    # "0,5" a user got used to still means a half -- under the C locale it
    # would otherwise be read as 5.0 or refused (Astra review, 2026-12-16).
    app = QtWidgets.QApplication.instance()
    if app is not None and getattr(app, "_decimal_comma_filter", None) is None:
        app._decimal_comma_filter = _DecimalCommaIsAPoint(app)
        app.installEventFilter(app._decimal_comma_filter)


def _restart_arguments():
    """Keep the active interpreter even when the launch used a PATH name."""
    original = getattr(sys, "orig_argv", None)
    return ([sys.executable, *original[1:]] if original else
            [sys.executable, "-m", "block01.main", *sys.argv[1:]])


def main():
    # First: a console that goes away later must not break the app.
    survive_a_lost_console()
    # The code version results record, captured before anything runs
    # (docs/v17_review_fixes_plan.md §6c).
    from .core import provenance
    provenance.git_commit()
    # Block A9 §35: how long a thread may hold the GIL while the GUI thread
    # waits for it (CPython's default is 5 ms). Measurement switch for now.
    import os
    interval = os.environ.get("BLOCK01_SWITCH_INTERVAL_MS")
    if interval:
        sys.setswitchinterval(float(interval) / 1000.0)
    # Block A9: with BLOCK01_PERF_DISPATCH=1 (and BLOCK01_PERF=1) slow Qt
    # event deliveries are traced; otherwise this is a plain QApplication.
    # Block A9 §40: swaps that do not hold the GUI thread for the refresh
    from .ui.gpu_warmup import configure_surface_format
    configure_surface_format()
    # FusionFlux's name and logo, not python's, in the taskbar / Dock
    from .ui import app_identity
    app_identity.before_application()
    from .utils import perf_dispatch
    app = perf_dispatch.make_application(sys.argv)
    use_decimal_point_numbers()
    app_identity.apply(app)
    app.setStyle("Fusion")
    # An unexpected error is logged and said, not the end of the program
    # (docs/v17_error_guard_plan.md §1); before any worker starts.
    from .utils import error_hook
    error_hook.install(app)

    # The theme (docs/v17_desktop_ui_plan.md): DeepSeek Harness's colours,
    # dark by default (BLOCK01_THEME / the `ui/theme` setting choose light).
    from .ui import theme
    theme.apply(app)

    # Reports, with the GUI thread's stack, whenever the event loop stops
    # for 2 s or more -- see utils/gui_watchdog.py. A diagnostic for freezes
    # that offscreen runs cannot reproduce; off unless BLOCK01_GUI_WATCHDOG=1.
    watchdog = start_gui_watchdog()
    # Block A9 §32: full garbage collections wait for an idle moment
    # instead of pausing a wheel gesture (utils/gc_pacer.py)
    from .utils import gc_pacer
    app._gc_pacer = gc_pacer.start(app)

    win = MainWindow()
    from .ui.gpu_warmup import compose_with_gl_before_show
    win._gl_composition = compose_with_gl_before_show(win)   # no blink on the first Load (B17)
    win.show()
    failure = os.environ.pop("BLOCK01_UPDATE_FAILURE", "")
    if failure:
        from .qt import QtCore, QtWidgets
        try:
            details = json.loads(failure)
            message = (f"Update failed: {details['reason']}\n\n"
                       f"Log: {details['log']}\n\nManual command: {details['manual']}")
        except (ValueError, KeyError, TypeError):
            message = f"Update failed: {failure}"
        QtCore.QTimer.singleShot(0, lambda: QtWidgets.QMessageBox.warning(win, "Update failed", message))
    # Block A9-O3-1: the GPU display path is warmed while Step0 is up
    from .ui import gpu_warmup
    win._gpu_warmup = gpu_warmup.start(win)
    try:
        exit_code = app.exec()
    finally:
        if watchdog is not None:
            watchdog.stop()
        # R3 plan §2.5: reader threads told to stop (closed or fallen-back
        # viewers) get one shared second in all, then are left to the OS
        from .utils import closing_threads
        from .ui.step1_core_adapter import core_unavailable_reason
        left = closing_threads.wait_all(rust_ok=lambda: not core_unavailable_reason())
        if left["python_left"] or left["rust_left"]:
            print(f"[Block01] at exit, reader threads still running (left to the OS): "
                  f"{left['python_left']} + {left['rust_left']} Rust")

    if win._update_close_accepted and win._update_pending:
        repo = Path(__file__).resolve().parent
        payload = json.dumps({"repo": str(repo), "decision": win._update_pending,
                              "original": _restart_arguments(),
                              "app_args": sys.argv[1:]})
        os.execv(sys.executable, [sys.executable, str(repo / "scripts" / "block01_update.py"), payload])
    sys.exit(exit_code)


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    main()
