"""Update checks exercise only disposable Git repositories."""
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('block01_update', Path(__file__).parents[1] / 'scripts/block01_update.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


WINDOWS = sys.platform == 'win32'          # the real machine; some tests patch sys.platform


@pytest.fixture(autouse=True)
def no_failure_marker(monkeypatch):
    """run_helper sets it in this process; it must not reach the next test."""
    monkeypatch.setenv('BLOCK01_UPDATE_FAILURE', '')
    monkeypatch.delenv('BLOCK01_UPDATE_FAILURE')


@pytest.fixture
def on_windows(monkeypatch):
    monkeypatch.setattr(updater.sys, 'platform', 'win32')
    monkeypatch.setattr(updater.subprocess, 'CREATE_NEW_CONSOLE', 0x10, raising=False)


def git(path, *args):
    return subprocess.check_output(['git', '-C', str(path), *args], encoding='utf-8', errors='replace').strip()


@pytest.fixture
def repos(tmp_path):
    upstream = tmp_path / 'upstream.git'
    subprocess.run(['git', 'init', '--bare', str(upstream)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    seed = tmp_path / 'seed'
    subprocess.run(['git', 'clone', str(upstream), str(seed)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    git(seed, 'config', 'user.email', 'test@example.invalid')
    git(seed, 'config', 'user.name', 'Test')
    (seed / 'readme').write_text('one')
    git(seed, 'add', 'readme')
    git(seed, 'commit', '-m', 'one')
    git(seed, 'push', '-u', 'origin', 'HEAD')
    clone = tmp_path / 'clone'
    subprocess.run(['git', 'clone', str(upstream), str(clone)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return seed, clone


def test_latest_then_fast_forward_to_confirmed_commit(repos):
    seed, clone = repos
    assert updater.check(clone)['head'] == updater.check(clone)['target']
    (seed / 'readme').write_text('two')
    git(seed, 'commit', '-am', 'two')
    git(seed, 'push')
    decision = updater.check(clone)
    updater.update(clone, decision)
    assert git(clone, 'rev-parse', 'HEAD') == decision['target']


def test_untracked_file_refuses_and_head_change_refuses(repos):
    seed, clone = repos
    decision = updater.check(clone)
    (clone / 'new').write_text('local')
    with pytest.raises(updater.UpdateError):
        updater.update(clone, decision)
    (clone / 'new').unlink()
    git(clone, 'checkout', '-b', 'different')
    with pytest.raises(updater.UpdateError):
        updater.update(clone, decision)


def test_deployment_requires_matching_install_record_before_merge(repos):
    seed, clone = repos
    (seed / 'envs' / 'ci').mkdir(parents=True)
    (seed / 'envs' / 'ci' / 'requirements-cpu.txt').write_text('new')
    git(seed, 'add', 'envs')
    git(seed, 'commit', '-m', 'requirements')
    git(seed, 'push')
    decision = updater.check(clone)
    with pytest.raises(updater.UpdateError, match='installation record'):
        updater.update(clone, decision)
    assert git(clone, 'rev-parse', 'HEAD') == decision['head']


def test_divergence_and_network_failure_refuse(repos):
    seed, clone = repos
    git(clone, 'config', 'user.email', 'test@example.invalid')
    git(clone, 'config', 'user.name', 'Test')
    (clone / 'local').write_text('local')
    git(clone, 'add', 'local')
    git(clone, 'commit', '-m', 'local')
    (seed / 'remote').write_text('remote')
    git(seed, 'add', 'remote')
    git(seed, 'commit', '-m', 'remote')
    git(seed, 'push')
    with pytest.raises(updater.UpdateError, match='fast-forward'):
        updater.check(clone)
    git(clone, 'remote', 'set-url', 'origin', str(clone / 'missing'))
    with pytest.raises(updater.UpdateError):
        updater.check(clone)


def test_uses_confirmed_sha_even_if_upstream_moves(repos):
    seed, clone = repos
    (seed / 'readme').write_text('two')
    git(seed, 'commit', '-am', 'two')
    git(seed, 'push')
    decision = updater.check(clone)
    (seed / 'readme').write_text('three')
    git(seed, 'commit', '-am', 'three')
    git(seed, 'push')
    updater.update(clone, decision)
    assert git(clone, 'rev-parse', 'HEAD') == decision['target']


@pytest.mark.skipif(WINDOWS, reason='Linux: runs a #!/bin/sh installer')
def test_installer_receives_saved_options_and_has_no_tty(repos, tmp_path, monkeypatch):
    monkeypatch.setattr(updater.sys, "platform", "linux")
    seed, clone = repos
    (seed / 'scripts').mkdir()
    installer = seed / 'scripts' / 'install_block01.sh'
    output = tmp_path / 'installer-args'
    installer.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > ' + str(output) + '\n[ ! -t 0 ] || exit 1\n')
    installer.chmod(0o755)
    git(seed, 'add', 'scripts')
    git(seed, 'commit', '-m', 'installer')
    git(seed, 'push')
    state = clone / '.block01'
    state.mkdir()
    (clone / '.git' / 'info' / 'exclude').write_text('.block01/\n')
    (state / 'install.env').write_text(f'BLOCK01_CHECKOUT={clone}\nBLOCK01_ROOT={tmp_path}/root\nBLOCK01_QT_VERSION=6.9.3\n')
    updater.update(clone, updater.check(clone))
    assert output.read_text().splitlines() == ['--root', str(tmp_path / 'root'), '--no-repair-cuda', '--no-spatialdata', '--older-qt']


def test_restart_command_prefers_installed_launcher(repos, tmp_path, monkeypatch):
    monkeypatch.setattr(updater.sys, 'platform', 'linux')
    _, clone = repos
    launcher = clone / 'scripts' / 'block01'
    launcher.parent.mkdir(exist_ok=True)
    launcher.write_text('#!/bin/sh\n')
    record = {'BLOCK01_CHECKOUT': str(clone)}
    assert updater.restart_command(clone, record, ['/python', '-m', 'block01.main', '--demo'], ['--demo']) == [str(launcher), '--demo']
    assert updater.restart_command(clone, None, ['/python', '-m', 'block01.main'], []) == ['/python', '-m', 'block01.main']


def test_failure_marker_is_passed_to_restart(repos, monkeypatch):
    monkeypatch.setattr(updater.sys, 'platform', 'linux')
    _, clone = repos
    decision = updater.check(clone)
    (clone / 'untracked').write_text('local edit')
    called = []
    def fake_exec(path, args):
        called.append((path, args, json.loads(updater.os.environ['BLOCK01_UPDATE_FAILURE'])))
    monkeypatch.setattr(updater.os, 'execv', fake_exec)
    monkeypatch.delenv('BLOCK01_UPDATE_FAILURE', raising=False)
    updater.run_helper(clone, decision, ['/python', '-m', 'block01.main'], [])
    assert called[0][0] == '/python'
    assert 'local changes' in called[0][2]['reason']
    assert called[0][2]['log'] == str(clone / '.block01' / 'update.log')
    assert 'git pull --ff-only' in called[0][2]['manual']
    assert 'Update failed' in (clone / '.block01' / 'update.log').read_text()


def test_gui_busy_refuses_update(monkeypatch):
    from block01.qt import QtWidgets
    from block01.ui.main_window import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = MainWindow()
    notices = []
    monkeypatch.setattr(window, '_busy_reason', lambda: 'a task is running')
    monkeypatch.setattr(QtWidgets.QMessageBox, 'information', lambda *args: notices.append(args[2]))
    try:
        window._start_update_check()
        assert notices and 'wait' in notices[0]
        assert window._update_action.isEnabled()
    finally:
        window._display.shutdown('test')
        window.deleteLater()
        app.processEvents()


def test_cancelled_close_clears_pending_update(monkeypatch):
    from block01.qt import QtGui, QtWidgets
    from block01.ui.main_window import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = MainWindow()
    window._update_pending = {'target': 'pending'}
    monkeypatch.setattr(window, '_rm_save_view', lambda *args: ['draft'])
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *args: QtWidgets.QMessageBox.No)
    event = QtGui.QCloseEvent()
    try:
        window.closeEvent(event)
        assert not event.isAccepted()
        assert window._update_pending is None
        assert not window._update_close_accepted
    finally:
        window._display.shutdown('test')
        window.deleteLater()
        app.processEvents()


def test_native_rename_and_unicode_paths_require_deployment(repos, monkeypatch):
    monkeypatch.setattr(updater.sys, 'platform', 'linux')
    seed, clone = repos
    (seed / 'native').mkdir()
    (seed / 'native' / '核代码').write_text('code')
    git(seed, 'add', 'native')
    git(seed, 'commit', '-m', 'native source')
    old = git(seed, 'rev-parse', 'HEAD')
    git(seed, 'mv', 'native/核代码', '核代码')
    git(seed, 'commit', '-m', 'move out')
    assert updater._deployment_needed(seed, old, git(seed, 'rev-parse', 'HEAD'))


def test_non_linux_deployment_refused_before_merge(repos, tmp_path, monkeypatch):
    seed, clone = repos
    (seed / 'native').mkdir()
    (seed / 'native' / 'source').write_text('code')
    git(seed, 'add', 'native')
    git(seed, 'commit', '-m', 'native')
    git(seed, 'push')
    state = clone / '.block01'
    state.mkdir()
    (clone / '.git' / 'info' / 'exclude').write_text('.block01/\n')
    (state / 'install.env').write_text(
        f'BLOCK01_CHECKOUT={shlex.quote(str(clone))}\nBLOCK01_ROOT={shlex.quote(str(tmp_path / "root"))}\n')
    decision = updater.check(clone)
    monkeypatch.setattr(updater.sys, 'platform', 'darwin')
    with pytest.raises(updater.UpdateError, match='only on Linux'):
        updater.update(clone, decision)
    assert git(clone, 'rev-parse', 'HEAD') == decision['head']


def test_restart_uses_absolute_current_interpreter(monkeypatch):
    from block01 import main
    monkeypatch.setattr(main.sys, 'executable', '/opt/env/bin/python')
    monkeypatch.setattr(main.sys, 'orig_argv', ['python', '-m', 'block01.main'])
    assert main._restart_arguments() == ['/opt/env/bin/python', '-m', 'block01.main']
    monkeypatch.setattr(main.sys, 'orig_argv', [])
    monkeypatch.setattr(main.sys, 'argv', ['main', '--demo'])
    assert main._restart_arguments() == ['/opt/env/bin/python', '-m', 'block01.main', '--demo']


def test_deployment_failure_marker_names_installer(repos, monkeypatch):
    monkeypatch.setattr(updater.sys, 'platform', 'linux')
    _, clone = repos
    observed = []
    def fail_update(*args, **kwargs):
        raise updater.DeploymentError('Installation failed')
    def fake_exec(path, args):
        observed.append(json.loads(updater.os.environ['BLOCK01_UPDATE_FAILURE']))
    monkeypatch.setattr(updater, 'update', fail_update)
    monkeypatch.setattr(updater.os, 'execv', fake_exec)
    updater.run_helper(clone, {}, ['/python', '-m', 'block01.main'], [])
    assert 'install_block01.sh' in observed[0]['manual']
    assert 'git pull' not in observed[0]['manual']


def test_failure_restarts_real_interpreter_with_marker(repos, tmp_path):
    _, clone = repos
    decision = updater.check(clone)
    (clone / 'local-file').write_text('local edit')
    result = tmp_path / 'restart.json'
    code = ('import json,os,sys; '
            'open(sys.argv[1], "w").write(os.environ["BLOCK01_UPDATE_FAILURE"])')
    payload = {'repo': str(clone), 'decision': decision,
               'original': [sys.executable, '-c', code, str(result)], 'app_args': []}
    env = os.environ.copy()
    env.pop('BLOCK01_UPDATE_FAILURE', None)
    completed = subprocess.run([sys.executable, str(Path(__file__).parents[1] / 'scripts/block01_update.py'),
                                json.dumps(payload)], env=env, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    marker = json.loads(result.read_text())
    assert 'local changes' in marker['reason']
    assert 'pull --ff-only' in marker['manual']


# ── Windows ───────────────────────────────────────────────────────────────

def windows_record(checkout, *lines):
    """As install_block01.ps1 writes it: raw values, UTF-8 with a BOM, CRLF."""
    path = Path(checkout) / '.block01' / 'install.env'
    path.parent.mkdir(parents=True, exist_ok=True)
    text = '\r\n'.join(['# written by scripts\\install_block01.ps1 a=b', f'BLOCK01_CHECKOUT={checkout}', *lines, ''])
    path.write_bytes(b'\xef\xbb\xbf' + text.encode('utf-8'))
    return path


def push(seed, *names, text='new'):
    for name in names:
        (seed / name).parent.mkdir(parents=True, exist_ok=True)
        (seed / name).write_text(text)
    git(seed, 'add', '.')
    git(seed, 'commit', '-m', 'change')
    git(seed, 'push')


def test_windows_record_values_are_raw(tmp_path, on_windows):
    checkout = tmp_path / "O'Brien 数据 lab"
    windows_record(checkout, r'BLOCK01_ROOT=C:\block01\new root', r'BLOCK01_SPATIALDATA_PYTHON=C:\sd\python.exe')
    record = updater._record(checkout)
    assert record['BLOCK01_CHECKOUT'] == str(checkout)
    assert record['BLOCK01_ROOT'] == r'C:\block01\new root'
    assert record['BLOCK01_SPATIALDATA_PYTHON'] == r'C:\sd\python.exe'
    path = checkout / '.block01' / 'install.env'
    path.write_bytes(path.read_bytes()[3:])                       # no BOM
    assert updater._record(checkout) == record
    path.write_bytes(b'BLOCK01_CHECKOUT=\xff\xfe\n')
    with pytest.raises(updater.UpdateError, match='Invalid installation record'):
        updater._record(checkout)


@pytest.mark.parametrize('recorded, matches', [
    (r'C:\block01\fresh', True), ('c:\\BLOCK01\\Fresh\\', True), (r'C:\block01\other', False)])
def test_windows_record_names_this_checkout(tmp_path, on_windows, recorded, matches):
    path = tmp_path / 'install.env'
    path.write_text(f'BLOCK01_CHECKOUT={recorded}\nBLOCK01_ROOT=C:\\root\n', encoding='utf-8')
    assert (updater._windows_record(r'C:\block01\fresh', path) is not None) == matches


@pytest.mark.parametrize('name, windows, linux', [
    ('native/fusion_viewer_core/wheels.lock', False, True),
    ('native/fusion_viewer_core/src/lib.rs', False, True),
    ('envs/windows/requirements.txt', True, True),
    ('envs/ci/requirements-cpu.txt', True, True),
    ('envs/block01_spatialdata/requirements-pip.txt', True, True),
    ('envs/fusion_mesmer/models.json', True, True),
    ('scripts/install_block01.ps1', True, False),
    ('scripts/install_block01.sh', False, True),
    ('envs/block01_spatialdata/conda-linux-64.lock', False, True),
    ('envs/macos/requirements.txt', False, True),
    ('uv.lock', False, True),
    ('ui/main_window.py', False, False)])
def test_deployment_rule_per_platform(repos, monkeypatch, name, windows, linux):
    seed, _ = repos
    old = git(seed, 'rev-parse', 'HEAD')
    push(seed, name)
    new = git(seed, 'rev-parse', 'HEAD')
    for platform, needed in (('win32', windows), ('linux', linux), ('darwin', linux)):
        monkeypatch.setattr(updater.sys, 'platform', platform)
        assert updater._deployment_needed(seed, old, new) == needed, platform


def test_windows_deployment_follows_the_core_version_and_the_installed_parts(repos, on_windows):
    seed, _ = repos
    cargo = seed / 'native' / 'fusion_viewer_core' / 'Cargo.toml'
    cargo.parent.mkdir(parents=True)
    commits = [git(seed, 'rev-parse', 'HEAD')]
    for text in ('version = "0.3.1"\n', 'version = "0.3.1"\n# a note\n', 'version = "0.3.2"\n'):
        cargo.write_text('[package]\n' + text)
        git(seed, 'add', '.')
        git(seed, 'commit', '-m', 'core')
        commits.append(git(seed, 'rev-parse', 'HEAD'))
    assert [updater._deployment_needed(seed, a, b) for a, b in zip(commits, commits[1:])] == [True, False, True]
    push(seed, 'envs/block01_spatialdata/requirements-pip.txt')
    new = git(seed, 'rev-parse', 'HEAD')
    assert not updater._deployment_needed(seed, commits[-1], new, {'BLOCK01_ROOT': 'r'})       # -NoSpatialData
    assert updater._deployment_needed(seed, commits[-1], new, {'BLOCK01_SPATIALDATA_PYTHON': 'p'})


def test_windows_deployment_refused_before_merge(repos, on_windows):
    seed, clone = repos
    push(seed, 'envs/windows/requirements.txt')
    (clone / '.git' / 'info' / 'exclude').write_text('.block01/\n')
    windows_record(clone, r'BLOCK01_ROOT=C:\root')
    decision = updater.check(clone)
    with pytest.raises(updater.DeploymentError, match='new components'):
        updater.update(clone, decision)
    assert git(clone, 'rev-parse', 'HEAD') == decision['head']


def test_windows_restart_goes_through_the_cmd_launcher(tmp_path, on_windows, monkeypatch):
    monkeypatch.setenv('COMSPEC', r'C:\Windows\System32\cmd.exe')
    checkout = tmp_path / 'R&D lab'
    launcher = checkout / 'scripts' / 'block01.cmd'
    original = ['python.exe', '-m', 'block01.main', '--demo']
    record = {'BLOCK01_CHECKOUT': str(checkout)}
    assert updater.restart_command(checkout, record, original, ['--demo']) == original     # no launcher
    launcher.parent.mkdir(parents=True)
    launcher.write_text('')
    assert updater.restart_command(checkout, None, original, ['--demo']) == original
    cmd = r'"C:\Windows\System32\cmd.exe" /d /s /c '
    assert updater.restart_command(checkout, record, original, []) == f'{cmd}""{launcher}""'
    assert updater.restart_command(checkout, record, original, ['--demo', 'my file', 'a&b', 'C:\\x\\', '']) == (
        f'{cmd}""{launcher}" "--demo" "my file" "a&b" "C:\\x\\\\" """')


def test_windows_manual_commands(on_windows):
    record = {'BLOCK01_CHECKOUT': "C:\\O'Brien lab\\", 'BLOCK01_ROOT': 'D:\\my root\\'}
    pull = "git -C 'C:\\O''Brien lab' pull --ff-only"
    assert updater._windows_manual('unused', record, False).splitlines()[1:] == [pull]
    installer = ("powershell -ExecutionPolicy Bypass -File 'C:\\O''Brien lab\\scripts\\install_block01.ps1'"
                 " -Root 'D:\\my root'")
    expected = f'{pull}; if ($LASTEXITCODE -eq 0) {{ {installer} -NoSpatialData }}'
    assert updater._windows_manual('unused', record, True).splitlines()[1:] == [expected]
    record['BLOCK01_SPATIALDATA_PYTHON'] = 'D:\\sd\\python.exe'
    assert '-NoSpatialData' not in updater._windows_manual('unused', record, True)
    curly = {**record, 'BLOCK01_CHECKOUT': 'C:\\O\u2019Brien'}
    assert "'C:\\O\u2019\u2019Brien'" in updater._windows_manual('unused', curly, False)
    without = updater._windows_manual('C:\\block01', None, True)
    assert "-File 'C:\\block01\\scripts\\install_block01.ps1' }" in without and '-Root' not in without


@pytest.mark.parametrize('error, script', [('UpdateError', False), ('DeploymentError', True)])
def test_windows_failure_marker_and_restart_in_this_window(repos, on_windows, monkeypatch, error, script):
    _, clone = repos
    calls = []

    def fail_update(*args, **kwargs):
        raise getattr(updater, error)('the reason')

    def fake_call(command):
        calls.append((command, json.loads(os.environ['BLOCK01_UPDATE_FAILURE'])))
        return 0
    monkeypatch.setattr(updater, 'update', fail_update)
    monkeypatch.setattr(updater.subprocess, 'call', fake_call)
    monkeypatch.setattr(updater.os, 'execv', lambda *args: pytest.fail('execv on Windows'))
    updater.run_helper(clone, {}, ['python.exe', '-m', 'block01.main'], [])
    (command, marker), = calls
    assert command == ['python.exe', '-m', 'block01.main']
    assert marker['reason'] == 'the reason'
    assert 'pull --ff-only' in marker['manual']
    assert ('install_block01.ps1' in marker['manual']) == script
    assert 'install_block01.sh' not in marker['manual']


@pytest.mark.parametrize('result, text', [(OSError('gone'), 'Could not restart: gone'), (3, 'ended with code 3'), (0, '')])
def test_windows_window_waits_only_when_the_restart_failed(tmp_path, on_windows, monkeypatch, capsys, result, text):
    log = tmp_path / 'update.log'
    prompts = []

    class Console:
        def isatty(self):
            return True

    def fake_call(command):
        if isinstance(result, OSError):
            raise result
        return result
    monkeypatch.setattr(updater.subprocess, 'call', fake_call)
    monkeypatch.setattr(updater.sys, 'stdin', Console())
    monkeypatch.setattr('builtins.input', prompts.append)
    updater._windows_restart(['app'], log)
    assert len(prompts) == bool(text)
    assert log.exists() == bool(text)
    if text:
        assert text in log.read_text(encoding='utf-8')
        assert text in capsys.readouterr().err


def test_launch_arguments(tmp_path, on_windows, monkeypatch):
    import inspect
    from block01 import main
    started = []
    monkeypatch.setattr(updater.subprocess, 'Popen', lambda command, **options: started.append((command, options)))
    monkeypatch.setattr(updater.os, 'execv', lambda path, command: started.append((command, path)))
    payload = {'repo': str(tmp_path), 'decision': {'target': 'x'}, 'original': ['a "b"'], 'app_args': ['c d']}
    updater.launch(tmp_path, payload['decision'], payload['original'], payload['app_args'])
    monkeypatch.setattr(updater.sys, 'platform', 'linux')
    updater.launch(tmp_path, payload['decision'], payload['original'], payload['app_args'])
    (command, options), (posix_command, path) = started
    assert options == {'creationflags': 0x10}
    assert command == posix_command
    assert command[:2] == [sys.executable, str(tmp_path / 'scripts' / 'block01_update.py')]
    assert json.loads(command[2]) == payload
    assert path == sys.executable
    source = inspect.getsource(main.main)
    assert 'block01_update.launch(' in source and 'os.execv' not in source


# Stand-ins for the app and its launchers: what the restart received.
APP = """import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
seen = {'args': sys.argv[1:], 'version': open(os.path.join(here, '..', 'readme')).read(),
        'failure': os.environ.get('BLOCK01_UPDATE_FAILURE'), 'console': sys.stdout.isatty()}
out = os.environ['GEAR_UPDATE_RESULT']
with open(out + '.tmp', 'w', encoding='utf-8') as stream:
    json.dump(seen, stream)
os.replace(out + '.tmp', out)
"""
# What main.py does last, in a process of its own.
STARTER = """import importlib.util, json, sys
spec = importlib.util.spec_from_file_location('block01_update', sys.argv[1])
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)
updater.launch(**json.loads(sys.argv[2]))
"""


@pytest.mark.parametrize('blocked', [False, True])
def test_real_helper_updates_and_restarts_through_the_launcher(repos, tmp_path, blocked):
    seed, _ = repos
    (seed / 'scripts').mkdir()
    shutil.copy(updater.__file__, seed / 'scripts' / 'block01_update.py')
    (seed / 'scripts' / 'app.py').write_text(APP)
    (seed / 'scripts' / 'block01.cmd').write_text(f'@echo off\n"{sys.executable}" "%~dp0app.py" %*\n')
    posix = seed / 'scripts' / 'block01'
    posix.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/app.py" "$@"\n')
    posix.chmod(0o755)
    push(seed, 'readme', text='one')
    checkout = tmp_path / 'my checkout'
    subprocess.run(['git', 'clone', git(seed, 'remote', 'get-url', 'origin'), str(checkout)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (checkout / '.git' / 'info' / 'exclude').write_text('.block01/\n__pycache__/\n')
    if WINDOWS:
        windows_record(checkout, f'BLOCK01_ROOT={tmp_path}')
    else:
        (checkout / '.block01').mkdir()
        (checkout / '.block01' / 'install.env').write_text(
            f'BLOCK01_CHECKOUT={shlex.quote(str(checkout))}\nBLOCK01_ROOT={shlex.quote(str(tmp_path))}\n')
    push(seed, 'readme', text='two')
    decision = updater.check(checkout)
    if blocked:
        (checkout / 'local').write_text('local edit')

    result = tmp_path / 'restarted.json'
    args = ['--demo', 'my slide.tif', 'R&D']
    payload = {'repo': str(checkout), 'decision': decision, 'app_args': args,
               'original': [sys.executable, '-c', 'raise SystemExit("not through the launcher")']}
    env = {**os.environ, 'GEAR_UPDATE_RESULT': str(result)}
    started = subprocess.run([sys.executable, '-c', STARTER, str(checkout / 'scripts' / 'block01_update.py'),
                              json.dumps(payload)], env=env, capture_output=True, encoding='utf-8',
                             errors='replace', timeout=60)
    assert started.returncode == 0, started.stderr
    log = checkout / '.block01' / 'update.log'
    deadline = time.monotonic() + 60            # on Windows the helper outlives its starter
    while not result.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    written = log.read_text(encoding='utf-8') if log.exists() else 'no update.log'
    assert result.exists(), written
    seen = json.loads(result.read_text(encoding='utf-8'))
    assert seen['args'] == args
    assert '--- Update ---' in written
    if WINDOWS:
        assert seen['console']                  # its own window, not the starter's captured output
    if blocked:
        assert 'local changes' in json.loads(seen['failure'])['reason']
        assert 'Update failed' in written
        assert (seen['version'], git(checkout, 'rev-parse', 'HEAD')) == ('one', decision['head'])
    else:
        assert seen['failure'] is None and 'failed' not in written
        assert (seen['version'], git(checkout, 'rev-parse', 'HEAD')) == ('two', decision['target'])
