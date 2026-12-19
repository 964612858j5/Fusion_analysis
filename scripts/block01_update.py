"""Git checks and fast-forward for the desktop updater; standard library only."""
import os
import contextlib
from pathlib import Path
import re
import shlex
import sys
import subprocess


class UpdateError(RuntimeError):
    pass


class DeploymentError(UpdateError):
    pass


def _git(repo, *args, timeout=30):
    env = os.environ.copy()
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='')
    try:
        result = subprocess.run(['git', '-C', str(repo), *args], env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, timeout=timeout)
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


def _record(repo):
    path = Path(repo) / '.block01' / 'install.env'
    if not path.is_file():
        return None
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


def _deployment_needed(repo, head, target):
    paths = _git(repo, 'diff', '--no-renames', '--name-only', '-z', head, target).split('\0')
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
    deploy = _deployment_needed(repo, head, target)
    record = _record(repo)
    if deploy and record is None:
        raise DeploymentError('This update needs installation; no matching installation record was found.')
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


def restart_command(repo, record, original, app_args):
    launcher = Path(repo) / 'scripts' / 'block01'
    if record and launcher.is_file():
        return [str(launcher), *app_args]
    return list(original)


def run_helper(repo, decision, original, app_args):
    """Run after GUI shutdown, then replace this process with the application."""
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
        if deployment_failure:
            installer = (installer_command(repo, record) if record else
                         [str(repo / 'scripts' / 'install_block01.sh')])
            manual = shlex.join(['bash', *installer])
        else:
            manual = 'Inspect the Git working tree and branch, then run: git pull --ff-only'
        os.environ['BLOCK01_UPDATE_FAILURE'] = json.dumps({'reason': failure, 'log': str(log),
                                                          'manual': manual})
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
