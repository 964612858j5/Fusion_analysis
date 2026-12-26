"""One settings file on a folder of slides, without a window (v17M).

    block01-batch <settings file> <slides folder> <results folder> [--map A=B ...]

This process checks every slide (nothing is computed or written), asks, then
starts one process per slide (`ui/batch_slide.py`: the app's own steps in the
real, unshown window), shows how far it is and writes the report. A slide that
fails or crashes does not stop the next one. The settings file is the one
`Export settings` writes; the results folder is the app's `Output dir`.
"""

import argparse
import contextlib
import csv
import io
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time

from .core import settings_file as sf

EXTENSIONS = (".tif", ".tiff", ".qptiff")
#: The launchers set it to the folder the command was typed in (they change
#: directory); it is also what makes them start this module.
CWD_ENV = "BLOCK01_BATCH_CWD"
ONE_SLIDE = "--one-slide"           # internal: this process does one slide
STOP_WAIT_S = 60                    # after Ctrl+C: how long a slide may take to stop
COLUMNS = ("slide", "status", "notes", "region", "cells", "h5ad", "workspace", "seconds", "log")


class Skip(Exception):
    """This slide cannot run; the text says why."""


def say(text="", end="\n"):
    """Print; a console that has gone away does not end the batch."""
    try:
        print(text, end=end, flush=True)
    except (OSError, ValueError):
        pass


def one_line(text):
    return " ".join(str(text).split())


# ── the settings file ───────────────────────────────────────────────────

def missing_settings(data):
    """What a run needs and the file does not have, for the user."""
    parts, out = data["parts"], []
    if "intensity" not in parts:
        out.append("Intensity")
    if "fusion" not in parts:
        out.append("Fusion")
    if "step2" not in parts.get("segmentation", {}):
        out.append("Segmentation (Step2)")
    if "fusion" in parts and "intensity" in parts:
        used = {sf.nucleus_of(data)} | set(parts["fusion"]["draft"]["enabled"])
        out += [f"Min / Max of {ch}" for ch in data["source"]["channels"]
                if ch in used and ch not in parts["intensity"]]
    if "step4" in parts and not parts["step4"]["statistics"]:
        out.append("a Step4 statistic")
    return out


def with_correction(data):
    """The file as it is run: without a correction part nothing is corrected,
    also on a slide whose saved workspace has a correction."""
    if "correction" in data["parts"]:
        return data
    from .config import CUCIM_SIGMA_DEFAULT, TOPHAT_RADIUS_DEFAULT
    none = {"method_params": {"tophat_radius": TOPHAT_RADIUS_DEFAULT,
                              "cucim_sigma": CUCIM_SIGMA_DEFAULT},
            "channel_decisions": {}, "channel_params": {}}
    return dict(data, parts=dict(data["parts"], correction=none))


def read_map(pairs, data):
    """{settings channel: slide channel} of the `--map A=B` options."""
    known, out = data["source"]["channels"], {}
    for pair in pairs:
        # (a channel name may hold a "=" itself: the settings file decides)
        source = next((ch for ch in known if pair.startswith(ch + "=")), None)
        if source is None:
            raise sf.SettingsFileError(
                f"--map {pair}: write it as A=B, where A is a channel of the settings file "
                f"({', '.join(known)}).")
        target = pair[len(source) + 1:]
        if not target or source in out:
            raise sf.SettingsFileError(f"--map {pair}: one channel of the slides for {source}.")
        out[source] = target
    return out


# ── the check, before anything is computed ──────────────────────────────

def check_slide(path, data, names, results):
    """What will be done with this slide: {text, notes, workspace, mode,
    later, answers, slide_id}. Skip says why nothing can. Reads only."""
    from .config import CHANNEL_NAME_MAP, NUCLEUS_CONFIG
    from .core.io_loader import OMETIFFLoader
    from .ui.settings_dialogs import ApplySettingsDialog
    from .ui.step0.step0_page import _nucleus_channel_of
    from .utils import run_store, workspace_session
    try:
        channels = [str(c) for c in OMETIFFLoader(path, CHANNEL_NAME_MAP).channel_names()]
    except Exception as exc:                                # noqa: BLE001 -- any unreadable file
        raise Skip(f"cannot be read: {one_line(exc) or type(exc).__name__}") from exc
    needed = [ch for ch in sf.carrying(data, sf.PARTS) if ch not in channels]
    missing = [f"{ch} (--map: no {names[ch]} here)" if ch in names else ch
               for ch in needed if names.get(ch) not in channels]
    if missing:
        raise Skip("channel not found: " + ", ".join(missing))
    answers = {ch: names[ch] for ch in needed}

    _sid, found = workspace_session.find_workspaces(results, path)
    ws = found[0] if found else None                        # the newest
    # the slide's nucleus channel as Step0 has it after the Load
    nucleus = NUCLEUS_CONFIG["channel"]
    if nucleus not in channels:
        nucleus = _nucleus_channel_of(channels) or channels[0]
    if ws is not None:
        applied = run_store.load_session(ws.workspace_dir).get("applied_settings") or {}
        if applied.get("nucleus") in channels:
            nucleus = applied["nucleus"]
    try:
        mapped = sf.map_to_slide(data, list(sf.PARTS), answers, channels, nucleus)
    except sf.SettingsFileError as exc:
        raise Skip(one_line(str(exc).split("\n\n")[0])) from exc

    info = sf.slide_info(path, channels, nucleus)
    notes = [t.lstrip("⚠ ") for t in ApplySettingsDialog._differences(data["source"], info)]
    notes += [f"--map {ch}={target} not used: this slide has {ch}"
              for ch, target in names.items() if ch in channels and target != ch]
    plan = {"text": "full slide (no ROI saved)", "notes": notes, "workspace": "", "mode": "new",
            "later": False, "answers": answers, "slide_id": workspace_session.slide_id_of(path)}
    if ws is not None:
        plan["workspace"] = ws.workspace_id
        plan["text"], plan["mode"], plan["later"] = _check_workspace(ws, mapped)
    return plan


def _check_workspace(ws, mapped):
    """(text, mode, has later results) of a slide with a saved workspace.
    Mode: "in_place" (Save writes into it) or "save_as" (its correction is
    another one and has results: a new workspace with the same ROIs)."""
    from .core import mps_kernels, step0_handoff
    from .core.bg_correction import normalize_save_signature
    from .core.regions.lock import saved_path
    from .ui.step0.step0_page import Step0Page
    from .utils import run_store, workspace_session
    published = step0_handoff.published_handoff(ws.step0_dir)
    if published is None:
        raise Skip("its saved workspace cannot be read")
    _dir, _manifest_path, zarr_path, _config, manifest = published
    if "full_wsi" in (manifest.get("analysis_region_type"), ws.region_type):
        text = "full slide (saved)"
    else:
        n = len(workspace_session.workspace_regions(ws))
        text = f"{n} ROI{'s' if n != 1 else ''} (saved)"
    cores = os.path.isfile(saved_path(ws.workspace_dir))
    if cores:
        text += ", Regions saved"
    later = any(run_store.list_runs(ws.workspace_dir, kind) for kind in ("fuse", "segment", "quant"))
    # "The same correction" is what Save itself compares, channel by channel:
    # method, parameter, algorithm version and this machine's way to compute
    # it. Whatever Save would write again is another correction.
    mps_kernels.ensure_ready()                  # a Mac's GPU: the way it is computed here
    wanted = {ch: list(Step0Page._save_signature(mapped["correction"], ch, method))
              for ch, method in mapped["correction"]["channel_decisions"].items()
              if method in ("tophat", "cucim")}
    run = os.path.dirname(zarr_path)
    have = {ch: list(normalize_save_signature(sig))
            for ch, sig in (run_store.read_params(run).get("corrected") or {}).items()}
    if json.loads(json.dumps(have)) == json.loads(json.dumps(wanted)) or not later:
        return text, "in_place", later
    if cores:
        raise Skip("it has results made with another background correction, and saved cores / "
                   "Regions, which cannot be taken along to a new workspace")
    return (f"{text}; has results made with another background correction: "
            "a new workspace is made, they are kept"), "save_as", later


def find_slides(folder):
    return [os.path.join(folder, n) for n in sorted(os.listdir(folder), key=str.lower)
            if n.lower().endswith(EXTENSIONS) and not n.startswith(".")
            and os.path.isfile(os.path.join(folder, n))]


def stem(path):
    name = os.path.basename(path)
    for ext in (".ome.tiff", ".ome.tif", *EXTENSIONS):
        if name.lower().endswith(ext):
            return name[:-len(ext)]
    return name


def log_name(slide, i, stamp):
    """The slide's log file; a name too long for a file system is cut (its
    number `i` keeps it unique)."""
    end = f"_{stamp}.log"
    if len((slide + end).encode("utf-8")) > 200:
        slide = slide.encode("utf-8")[:150].decode("utf-8", "ignore") + f"~{i}"
    return slide + end


# ── one slide, in its own process ───────────────────────────────────────

class CtrlC:
    """Counts Ctrl+C while slides run, instead of the exception: it is
    noticed whatever this process does at that moment. The first one stops
    the batch, one more does not wait for the slide."""

    def __enter__(self):
        self.count = 0
        self._before = signal.signal(signal.SIGINT, self._pressed)
        return self

    def _pressed(self, *_a):
        self.count += 1

    def __exit__(self, *_a):
        signal.signal(signal.SIGINT, self._before)


class Progress:
    """The slide's one line. On a terminal it is rewritten in place; into a
    file or a pipe each step is added once it is finished."""

    def __init__(self, head):
        self._head, self._done, self._shown = head, [], 0
        self._live = bool(getattr(sys.stdout, "isatty", lambda: False)())
        say(head, end="")

    def _draw(self, now):
        if not self._live:
            return say(now, end="")
        width = (shutil.get_terminal_size().columns or 80) - 1
        text = self._head + "".join(self._done) + now
        if len(text) > width:                   # what it does now matters most
            text = (self._head + (now or self._done[-1]))[:width]
        say("\r" + text.ljust(self._shown), end="")
        self._shown = len(text)

    def step(self, name, percent=None, state=""):
        now = f"   {name} {state or f'{percent} %'}"
        if state and self._live:
            self._done.append(now)
            self._draw("")
        elif state or self._live:
            self._draw(now)

    def end(self, text):
        if self._live:                          # whole, also when wider than the window
            say("\r" + (self._head + "".join(self._done) + text).ljust(self._shown))
        else:
            say(text)


def run_slide(job, log_path, progress, ctrl_c):
    """Start the slide's process and follow it. Returns its own result, or a
    failed one made from how the process ended."""
    from .seg_runner import proc as tree
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    env.pop(CWD_ENV, None)
    if sys.platform == "darwin":
        # On a Mac starting a helper program (git, the engine) forks, and numpy's
        # OpenBLAS then waits for its threads: with one of them at work for a
        # preview picture that is for ever (seen in the first trial). The
        # measured values are the same with one thread.
        env["OPENBLAS_NUM_THREADS"] = "1"
    with open(log_path, "wb") as log:
        # its own group: Ctrl+C reaches this process only, which then asks
        child = subprocess.Popen([sys.executable, "-u", "-m", "block01.batch", ONE_SLIDE],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                 env=env, **tree.group_kwargs())
    lines = queue.Queue()

    def read():
        for raw in child.stdout:
            lines.put(raw)
        lines.put(None)
    threading.Thread(target=read, daemon=True).start()

    def send(text):
        try:
            child.stdin.write(text.encode("utf-8") + b"\n")
            child.stdin.flush()
        except OSError:                         # it has ended already: seen below
            pass
    send(json.dumps(job))
    result, deadline, ended, asked = None, None, False, False
    while child.poll() is None or not ended:
        if ctrl_c.count and not asked:
            send("stop")
            asked = True
            deadline = deadline or time.monotonic() + STOP_WAIT_S
        if ctrl_c.count > 1 or (deadline is not None and time.monotonic() > deadline):
            break
        try:
            raw = lines.get(timeout=0.2)
        except queue.Empty:
            continue
        if raw is None:                         # nothing more to come: it ends now
            ended = True
            deadline = deadline or time.monotonic() + STOP_WAIT_S
            continue
        try:
            message = json.loads(raw)
        except ValueError:
            continue
        if "result" in message:
            result = message["result"]          # it only closes its window now
            deadline = deadline or time.monotonic() + STOP_WAIT_S
        else:
            progress.step(**message)
    tree.end_tree(child)                        # (nothing when it has ended)
    for stream in (child.stdin, child.stdout):
        try:
            stream.close()
        except OSError:
            pass
    if result is None:
        result = {"status": "failed", "notes": "stopped by Ctrl+C" if asked
                  else f"the slide's process ended unexpectedly ({exit_text(child.returncode)}); "
                       "see its log"}
    return result


def exit_text(code):
    if code < 0:
        try:
            return signal.Signals(-code).name
        except ValueError:
            return f"signal {-code}"
    return f"exit code {code}" + (f" = 0x{code:08X}" if code > 255 else "")


# ── the command ─────────────────────────────────────────────────────────

def write_report(path, rows):
    # (utf-8-sig: Excel reads names in any language)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        out = csv.DictWriter(f, COLUMNS, restval="", extrasaction="ignore")
        out.writeheader()
        out.writerows(rows)


def run(settings, slides_dir, results, pairs):
    try:
        data = sf.read(settings)
        missing = missing_settings(data)
        if missing:
            raise sf.SettingsFileError("Missing in the settings file: " + ", ".join(missing) + ".")
        names = read_map(pairs, data)
        if not os.path.isdir(slides_dir):
            raise sf.SettingsFileError(f"No such folder: {slides_dir}")
        if os.path.exists(results) and not os.path.isdir(results):
            raise sf.SettingsFileError(f"Not a folder: {results}")
        if data["parts"].get("step4", {}).get("spatialdata"):
            from .utils import spatialdata_python
            if spatialdata_python.find()[0] is None:        # else every slide fails at its end
                raise sf.SettingsFileError("The settings file asks for SpatialData files, but no Python "
                                           "with spatialdata was found on this computer.")
        from .utils.workspace_session import old_layout_workspaces
        if old_layout_workspaces(results):
            raise sf.SettingsFileError(f"The results folder holds a project of an older version, which "
                                       f"cannot be used: {results}")
    except sf.SettingsFileError as exc:
        say(f"Cannot start. {exc}")
        return 2
    data = with_correction(data)
    slides = find_slides(slides_dir)
    say(f"Settings: {os.path.basename(settings)}        Slides found: {len(slides)}")
    if not slides:
        say(f"No .tif, .tiff or .qptiff file in {slides_dir}")
        return 2
    say("Checking all slides before the start ...")
    width = max(len(os.path.basename(p)) for p in slides)
    rows, plans = [], []
    for path in slides:
        name = os.path.basename(path)
        row = {"slide": name, "status": "skipped", "notes": "", "path": path}
        rows.append(row)
        try:
            with contextlib.redirect_stdout(io.StringIO()):      # the app's own console lines
                plan = check_slide(path, data, names, results)
        except Skip as exc:
            row["notes"] = str(exc)
            say(f"  {name:<{width}}    SKIP    {exc}")
            continue
        plans.append((row, plan))
        say(f"  {name:<{width}}    ok      {plan['text']}")
        for note in plan["notes"]:
            say(f"  {'':<{width}}            note: {note}")
    if "step4" not in data["parts"]:
        say("The settings file has no Step4 settings: every slide ends after the segmentation "
            "(no h5ad).")
    if not plans:
        say(f"0 of {len(slides)} slides can run.")
        return 1
    # a whole line: a launcher may pass the output on line by line
    say(f"{len(plans)} of {len(slides)} slides can run. Continue? [y/N]")
    if sys.stdin is None or sys.stdin.readline().strip().lower() not in ("y", "yes"):
        say("Nothing was started.")
        return 0

    stamp = time.strftime("%Y%m%d_%H%M%S")
    logs = os.path.join(results, "batch_logs")
    try:
        os.makedirs(logs, exist_ok=True)
    except OSError as exc:
        say(f"Cannot start. The results folder cannot be written: {exc}")
        return 2
    for row, _plan in plans:
        row["notes"] = "not started: the batch was stopped"
    say()
    with CtrlC() as ctrl_c:
        for i, (row, plan) in enumerate(plans, 1):
            name, started = stem(row["path"]), time.monotonic()
            log = os.path.join(logs, log_name(row["slide"], i, stamp))
            progress = Progress(f"[{i}/{len(plans)}] {name}")
            job = dict(plan, data=data, settings=os.path.basename(settings),
                       slide=row["path"], results=results)
            try:
                result = run_slide(job, log, progress, ctrl_c)
            except OSError as exc:              # its log, its process: the next slide goes on
                result = {"status": "failed", "notes": f"the slide could not be started: {exc}"}
            row.update(result, seconds=round(time.monotonic() - started), log=log)
            row["notes"] = "; ".join([t for t in [one_line(row.get("notes") or "")] if t]
                                     + plan["notes"])
            if row["status"] == "ok":
                progress.end(f"    {row['cells']:,} cells")
            else:
                progress.end(f"   FAILED: {one_line(result['notes'])}")
            if ctrl_c.count:
                say("Stopped. The same command goes on where this one ended.")
                break
        report, written = os.path.join(results, f"batch_report_{stamp}.csv"), True
        try:
            write_report(report, rows)
        except OSError as exc:
            report, written = f"could not be written ({exc})", False
    count = {s: [r for r in rows if r["status"] == s] for s in ("ok", "failed", "skipped")}
    failed = "; ".join(f"{stem(r['path'])}: {r['notes']}" for r in count["failed"])
    say(f"Finished: {len(count['ok'])} ok, {len(count['failed'])} failed"
        + (f" ({failed})" if failed else "")
        + f", {len(count['skipped'])} skipped.  Report: {report}")
    return 1 if count["failed"] or ctrl_c.count or not written else 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == [ONE_SLIDE]:
        from .ui import batch_slide
        return batch_slide.main()
    for stream in (sys.stdout, sys.stderr):     # a console that cannot show a name
        try:
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(
        prog="block01-batch", allow_abbrev=False,
        description="Process every slide of a folder with one settings file (Export settings).")
    parser.add_argument("settings", help="the settings file")
    parser.add_argument("slides", help="the folder with the slides (.tif, .tiff, .qptiff)")
    parser.add_argument("results", help="the results folder (the app's Output dir)")
    parser.add_argument("--map", action="append", default=[], metavar="A=B", dest="pairs",
                        help="channel A of the settings file is channel B on the slides")
    args = parser.parse_args(argv)
    typed_in = os.environ.get(CWD_ENV) or os.getcwd()
    paths = [os.path.abspath(os.path.join(typed_in, p))
             for p in (args.settings, args.slides, args.results)]
    try:
        return run(*paths, args.pairs)
    except KeyboardInterrupt:
        say("\nStopped.")
        return 1


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.set_start_method("spawn", force=True)
    sys.exit(main())
