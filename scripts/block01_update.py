"""Git checks and fast-forward for the desktop updater; standard library only."""
import os
import contextlib
import ntpath
from pathlib import Path
import re
import shlex
import sys
import subprocess


class UpdateError(RuntimeError):
    pass


class DeploymentError(UpdateError):
    pass


def _windows():
    return sys.platform == 'win32'


def _git(repo, *args, timeout=30):
    env = os.environ.copy()
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='')
    try:
        result = subprocess.run(['git', '-C', str(repo), *args], env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, encoding='utf-8', errors='replace',
                                timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateError(str(exc)) from exc
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or 'git command failed'
        message = re.sub(r'([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@\s]+@', r'\1', message)
        raise UpdateError(message)
    return result.stdout.strip()


def _clean(repo):
    if _git(repo, 'status', '--porcelain', '--untracked-files=normal'):
        raise UpdateError('Working tree has local changes or untracked files.')


def _ancestor(repo, old, new):
    try:
        _git(repo, 'merge-base', '--is-ancestor', old, new)
    except UpdateError as exc:
        raise UpdateError('Local and upstream histories are not a fast-forward.') from exc


def _windows_record(repo, path):
    """install_block01.ps1 writes raw KEY=VALUE lines (UTF-8 with a BOM), read as block01.ps1 does."""
    try:
        lines = path.read_text(encoding='utf-8-sig').split('\n')
    except UnicodeDecodeError as exc:
        raise UpdateError('Invalid installation record.') from exc
    values = {}
    for line in lines:
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            values[key.strip()] = value

    def same(path):
        return ntpath.normcase(ntpath.normpath(os.path.realpath(path)))
    if not values.get('BLOCK01_CHECKOUT') or same(values['BLOCK01_CHECKOUT']) != same(repo):
        return None
    if not values.get('BLOCK01_ROOT'):
        raise UpdateError('Installation record has no root.')
    return values


def _record(repo):
    path = Path(repo) / '.block01' / 'install.env'
    if not path.is_file():
        return None
    if _windows():
        return _windows_record(repo, path)
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith('export '):
            line = line[7:]
        if '=' not in line or line.startswith('#'):
            continue
        key, value = line.split('=', 1)
        if key in ('BLOCK01_CHECKOUT', 'BLOCK01_ROOT', 'BLOCK01_QT_VERSION', 'BLOCK01_SPATIALDATA_PYTHON'):
            try:
                words = shlex.split(value)
            except ValueError as exc:
                raise UpdateError('Invalid installation record.') from exc
            values[key] = words[0] if len(words) == 1 else ''
    if not values.get('BLOCK01_CHECKOUT') or Path(values['BLOCK01_CHECKOUT']).resolve() != Path(repo).resolve():
        return None
    if not values.get('BLOCK01_ROOT'):
        raise UpdateError('Installation record has no root.')
    return values


def _core_version(repo, commit):
    """The viewer core version of a commit, read as install_block01.ps1 does."""
    try:
        text = _git(repo, 'show', f'{commit}:native/fusion_viewer_core/Cargo.toml')
    except UpdateError:
        return ''
    found = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    return found[1] if found else ''


def _deployment_needed(repo, head, target, record=None):
    paths = _git(repo, 'diff', '--no-renames', '--name-only', '-z', head, target).split('\0')
    if _windows():          # what install_block01.ps1 installs from; the other envs/ are Linux's and macOS's
        used = ['envs/ci/requirements-cpu.txt', 'envs/fusion_mesmer/models.json', 'scripts/install_block01.ps1']
        if record is None or record.get('BLOCK01_SPATIALDATA_PYTHON'):
            used.append('envs/block01_spatialdata/requirements-pip.txt')
        return (any(p.startswith('envs/windows/') or p in used for p in paths)
                or _core_version(repo, head) != _core_version(repo, target))
    return any(p.startswith(('native/', 'envs/')) or p == 'scripts/install_block01.sh'
               or Path(p).name in ('uv.lock', 'poetry.lock', 'Pipfile.lock', 'requirements.lock')
               or Path(p).name.endswith('.lock') for p in paths)


def check(repo):
    _clean(repo)
    branch = _git(repo, 'symbolic-ref', '--quiet', '--short', 'HEAD')
    head = _git(repo, 'rev-parse', 'HEAD')
    upstream = _git(repo, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{upstream}')
    remote = _git(repo, 'config', '--get', f'branch.{branch}.remote')
    _git(repo, 'fetch', '--no-tags', remote, timeout=60)
    target = _git(repo, 'rev-parse', upstream)
    _ancestor(repo, head, target)
    return {'branch': branch, 'head': head, 'target': target}


def installer_command(repo, record):
    args = [str(Path(repo) / 'scripts' / 'install_block01.sh'), '--root', record['BLOCK01_ROOT'], '--no-repair-cuda']
    if not record.get('BLOCK01_SPATIALDATA_PYTHON'):
        args.append('--no-spatialdata')
    if record.get('BLOCK01_QT_VERSION', '').startswith('6.9'):
        args.append('--older-qt')
    return args


def update(repo, decision, log_stream=None):
    _clean(repo)
    branch = _git(repo, 'symbolic-ref', '--quiet', '--short', 'HEAD')
    head = _git(repo, 'rev-parse', 'HEAD')
    if branch != decision['branch'] or head != decision['head']:
        raise UpdateError('Branch or HEAD changed after confirmation.')
    target = decision['target']
    if not re.fullmatch(r'[0-9a-f]{40,64}', target):
        raise UpdateError('Invalid confirmed commit.')
    _ancestor(repo, head, target)
    record = _record(repo)
    deploy = _deployment_needed(repo, head, target, record)
    if deploy and record is None:
        raise DeploymentError('This update needs installation; no matching installation record was found.')
    if deploy and _windows():
        raise DeploymentError('This update needs new components installed; nothing was changed.')
    if deploy and not sys.platform.startswith('linux'):
        raise DeploymentError('This update needs deployment, which is supported only on Linux.')
    if head != target:
        _git(repo, 'merge', '--ff-only', '--no-overwrite-ignore', target)
    if deploy:
        args = installer_command(repo, record)
        try:
            subprocess.run(args, cwd=repo, stdin=subprocess.DEVNULL, stdout=log_stream, stderr=log_stream, start_new_session=True, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise DeploymentError(f'Installation failed; run manually: {shlex.join(args)}') from exc


def _windows_manual(repo, record, deployment):
    """What the user pastes into Windows PowerShell, from any folder."""
    def quote(text):        # PowerShell takes the curly apostrophes for quotes too
        return "'" + re.sub("(['\u2018\u2019\u201a\u201b])", r'\1\1', text) + "'"
    # the recorded spelling: the installer and the launcher compare it
    repo = record['BLOCK01_CHECKOUT'] if record else str(repo)
    pull = f'git -C {quote(ntpath.normpath(repo))} pull --ff-only'
    if not deployment:
        return f'Inspect the Git working tree and branch, then run in Windows PowerShell:\n{pull}'
    install = ('powershell -ExecutionPolicy Bypass -File '
               + quote(ntpath.join(repo, 'scripts', 'install_block01.ps1')))
    if record:
        install += f" -Root {quote(ntpath.normpath(record['BLOCK01_ROOT']))}"
        if not record.get('BLOCK01_SPATIALDATA_PYTHON'):
            install += ' -NoSpatialData'
    return ('Close FusionFlux, then run in Windows PowerShell:\n'
            f'{pull}; if ($LASTEXITCODE -eq 0) {{ {install} }}')


def _windows_restart_command(record, original, app_args):
    """block01.cmd through cmd.exe, as one command line. Every word is quoted,
    so spaces and & survive both cmd.exe and the .cmd's own %*; /s makes
    cmd.exe take off the outer pair of quotes only."""
    if record:
        launcher = os.path.join(record['BLOCK01_CHECKOUT'], 'scripts', 'block01.cmd')
        if os.path.isfile(launcher):
            words = ' '.join('"' + subprocess.list2cmdline([' ' + word])[2:] for word in (launcher, *app_args))
            return f'"{os.environ.get("COMSPEC", "cmd.exe")}" /d /s /c "{words}"'
    return list(original)


def _windows_restart(command, log):
    """Run the application in this window until it ends. When that fails the
    window stays until Enter, so the reason can be read."""
    try:
        code = subprocess.call(command)
        problem = f'The application ended with code {code}' if code else ''
    except OSError as exc:
        problem = f'Could not restart: {exc}'
    if not problem:
        return
    try:
        with log.open('a', encoding='utf-8') as stream:
            stream.write(f'{problem}\n')
    except OSError:
        pass
    print(f'{problem}; log: {log}', file=sys.stderr)
    if sys.stdin is not None and sys.stdin.isatty():
        try:
            input('Press Enter to close')
        except EOFError:
            pass


def restart_command(repo, record, original, app_args):
    if _windows():
        return _windows_restart_command(record, original, app_args)
    launcher = Path(repo) / 'scripts' / 'block01'
    if record and launcher.is_file():
        return [str(launcher), *app_args]
    return list(original)


def launch(repo, decision, original, app_args):
    """Start this file as the update helper; main.py's last act."""
    import json
    payload = json.dumps({'repo': str(repo), 'decision': decision, 'original': original, 'app_args': app_args})
    command = [sys.executable, str(Path(repo) / 'scripts' / 'block01_update.py'), payload]
    if _windows():
        # os.execv there joins the words without quoting them, which breaks
        # the JSON. A process with its own window lets the old launcher end.
        subprocess.Popen(command, creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        os.execv(sys.executable, command)


def run_helper(repo, decision, original, app_args):
    """Run after GUI shutdown, then replace this process with the application
    (on Windows: run it in this window)."""
    import json
    import sys
    repo = Path(repo).resolve()
    log = repo / '.block01' / 'update.log'
    failure = None
    deployment_failure = False
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open('a', encoding='utf-8') as stream:
            stream.write('\n--- Update ---\n')
            stream.flush()
            with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                update(repo, decision, log_stream=stream)
    except Exception as exc:
        failure = str(exc)
        deployment_failure = isinstance(exc, DeploymentError)
        try:
            with log.open('a', encoding='utf-8') as stream:
                stream.write(f'Update failed: {failure}\n')
        except OSError:
            pass
        print(f'Update failed: {failure}; log: {log}', file=sys.stderr)
    try:
        record = _record(repo)
    except Exception:
        record = None
    command = restart_command(repo, record, original, app_args)
    if failure:
        if _windows():
            manual = _windows_manual(repo, record, deployment_failure)
        elif deployment_failure:
            installer = (installer_command(repo, record) if record else
                         [str(repo / 'scripts' / 'install_block01.sh')])
            manual = shlex.join(['bash', *installer])
        else:
            manual = 'Inspect the Git working tree and branch, then run: git pull --ff-only'
        os.environ['BLOCK01_UPDATE_FAILURE'] = json.dumps({'reason': failure, 'log': str(log),
                                                          'manual': manual})
    if _windows():
        _windows_restart(command, log)
        return
    try:
        os.execv(command[0], command)
    except OSError as exc:
        print(f'Could not restart: {exc}; log: {log}', file=sys.stderr)
        try:
            with log.open('a', encoding='utf-8') as stream:
                stream.write(f'Could not restart: {exc}\n')
        except OSError:
            pass


if __name__ == '__main__':
    import json
    import sys
    payload = json.loads(sys.argv[1])
    run_helper(payload['repo'], payload['decision'], payload['original'], payload['app_args'])
