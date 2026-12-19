"""Update checks exercise only disposable Git repositories."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('block01_update', Path(__file__).parents[1] / 'scripts/block01_update.py')
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


def git(path, *args):
    return subprocess.check_output(['git', '-C', str(path), *args], text=True).strip()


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
    (seed / 'native').mkdir()
    (seed / 'native' / 'source').write_text('native')
    git(seed, 'add', 'native')
    git(seed, 'commit', '-m', 'native')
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


def test_restart_command_prefers_installed_launcher(repos, tmp_path):
    _, clone = repos
    launcher = clone / 'scripts' / 'block01'
    launcher.parent.mkdir(exist_ok=True)
    launcher.write_text('#!/bin/sh\n')
    record = {'BLOCK01_CHECKOUT': str(clone)}
    assert updater.restart_command(clone, record, ['/python', '-m', 'block01.main', '--demo'], ['--demo']) == [str(launcher), '--demo']
    assert updater.restart_command(clone, None, ['/python', '-m', 'block01.main'], []) == ['/python', '-m', 'block01.main']


def test_failure_marker_is_passed_to_restart(repos, monkeypatch):
    import json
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


def test_native_rename_and_unicode_paths_require_deployment(repos):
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
    (state / 'install.env').write_text(f'BLOCK01_CHECKOUT={clone}\nBLOCK01_ROOT={tmp_path}/root\n')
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
    import json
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
    import json
    import os
    import sys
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
    assert 'git pull --ff-only' in marker['manual']
