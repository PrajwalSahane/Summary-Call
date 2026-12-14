"""Install/start/stop the pinned, project-private local model. No global changes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import secrets
import subprocess
import tarfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / 'var' / 'local-slm'
LOCK = json.loads((ROOT / 'scripts/fixtures/local_slm_runtime.json').read_text())


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def install():
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    RUNTIME_DIR.chmod(0o700)
    for kind, filename in (('runtime', 'runtime.tar.gz'), ('model', 'model.gguf')):
        target = RUNTIME_DIR / filename
        if target.exists() and digest(target) == LOCK[kind + '_sha256']:
            continue
        partial = target.with_suffix(target.suffix + '.partial')
        subprocess.run(['curl', '--fail', '--location', '--retry', '3', '--continue-at', '-',
                        '--output', str(partial), LOCK[kind + '_url']], check=True)
        if digest(partial) != LOCK[kind + '_sha256']:
            raise ValueError(f'{kind} checksum mismatch; not installing')
        partial.replace(target)
    with tarfile.open(RUNTIME_DIR / 'runtime.tar.gz') as archive:
        archive.extractall(RUNTIME_DIR / 'runtime', filter='data')
    print('Verified pinned runtime and model installed.')


def server():
    matches = list((RUNTIME_DIR / 'runtime').rglob('llama-server'))
    if len(matches) != 1:
        raise RuntimeError('Run install first')
    return matches[0]


def running():
    try:
        pid = int((RUNTIME_DIR / 'server.pid').read_text())
        cmd = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        return pid if cmd[0] == str(server()).encode() else None
    except (OSError, ValueError, RuntimeError):
        return None


def start():
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    RUNTIME_DIR.chmod(0o700)
    if running():
        print('Local SLM already running.')
        return
    binary = server()
    if digest(RUNTIME_DIR / 'model.gguf') != LOCK['model_sha256']:
        raise ValueError('Model checksum mismatch')
    env = {name: os.environ[name] for name in ('PATH', 'LANG', 'LC_ALL', 'XDG_RUNTIME_DIR',
           'DISPLAY', 'WAYLAND_DISPLAY', 'VK_ICD_FILENAMES', 'VK_DRIVER_FILES') if name in os.environ}
    env['LD_LIBRARY_PATH'] = str(binary.parent)
    devices = subprocess.run([str(binary), '--list-devices'], env=env, capture_output=True, text=True, check=True)
    lines = (devices.stdout + devices.stderr).splitlines()
    devices = [line.strip().split(':')[0] for line in lines if 'RTX 4060' in line and 'Vulkan' in line]
    if len(devices) != 1:
        raise RuntimeError('Expected one RTX 4060 Vulkan device; no silent CPU fallback')
    token = RUNTIME_DIR / 'server.key'
    if not token.exists():
        with os.fdopen(os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
            stream.write(secrets.token_urlsafe(32) + '\n')
    command = [str(binary), '-m', str(RUNTIME_DIR / 'model.gguf'), '--alias', LOCK['model'],
               '--host', '127.0.0.1', '--port', '18081', '--ctx-size', '8192',
               '--parallel', '1', '--device', devices[0], '--n-gpu-layers', '99',
               '--jinja', '--reasoning', 'off', '--no-reasoning-preserve', '--no-ui',
               '--api-key-file', str(token), '--cors-origins', 'http://127.0.0.1:18081']
    with (RUNTIME_DIR / 'server.log').open('ab') as output:
        process = subprocess.Popen(command, env=env, stdout=output, stderr=output, start_new_session=True)
    (RUNTIME_DIR / 'server.pid').write_text(str(process.pid))
    for _ in range(60):
        if process.poll() is not None:
            raise RuntimeError('Local model exited; inspect var/local-slm/server.log')
        try:
            with urlopen('http://127.0.0.1:18081/health', timeout=1) as response:
                if response.status == 200:
                    print('Local SLM ready at http://127.0.0.1:18081')
                    return
        except OSError:
            time.sleep(1)
    os.kill(process.pid, signal.SIGTERM)
    raise RuntimeError('Local model startup timed out')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('install', 'start', 'stop', 'status'))
    args = parser.parse_args()
    if args.command == 'install':
        install()
    elif args.command == 'start':
        start()
    elif args.command == 'stop':
        if pid := running():
            os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                if running() != pid:
                    break
                time.sleep(.1)
            else:
                raise RuntimeError('Local model did not stop within ten seconds')
            (RUNTIME_DIR / 'server.pid').unlink(missing_ok=True)
        print('Local SLM stopped.')
    else:
        print('running' if running() else 'stopped')


if __name__ == '__main__':
    main()
