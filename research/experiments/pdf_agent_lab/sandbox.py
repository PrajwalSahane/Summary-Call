"""Disposable Docker worker with an allowlisted build context and no host fallback."""
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
import uuid

from .common import ROOT, digest, dumps, file_hash, write_json

IMAGE = 'accounting-pdf-agent-lab:v1'


def snapshot_sources(destination):
    destination = Path(destination)
    files = [ROOT / name for name in ('settings.py', 'config.toml', 'date_norm.py')]
    for directory in ('accounting', 'AI', 'structured_outputs', 'experiments/pdf_agent_lab'):
        files += sorted((ROOT / directory).glob('*.py'))
    # No databases, .env, customer documents, scripts/fixtures or reference answers.
    hashes = {}
    for source in files:
        relative = source.relative_to(ROOT)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        hashes[str(relative)] = file_hash(source)
    return hashes


def build_image(output, image=IMAGE):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix='pdf-agent-image-') as directory:
        context = Path(directory)
        hashes = snapshot_sources(context / 'source')
        for name in ('Dockerfile', 'requirements.lock'):
            shutil.copyfile(ROOT / 'experiments/pdf_agent_lab' / name, context / name)
        subprocess.run(['docker', 'build', '--label', 'pdf-agent-lab.source=' + digest(hashes), '--tag', image, str(context)], check=True)
    identifier = subprocess.check_output(['docker', 'image', 'inspect', image, '--format', '{{.Id}}'], text=True).strip()
    write_json(output / 'image.json', {'image': image, 'image_id': identifier, 'source_hashes': hashes,
                                     'requirements_sha256': file_hash(ROOT / 'experiments/pdf_agent_lab/requirements.lock')})
    return identifier


class Sandbox:
    def __init__(self, image=IMAGE, timeout=60):
        self.image = image
        self.timeout = timeout

    def command(self, path, name):
        path = Path(path).resolve(strict=True)
        if ',' in str(path):
            raise ValueError('mount_path_contains_comma')
        return ['docker', 'run', '--rm', '--name', name, '--network=none', '--read-only',
                '--user=65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                '--cpus=2', '--memory=2g', '--memory-swap=2g', '--pids-limit=64',
                '--ulimit=nofile=128:128', '--ulimit=core=0', '--log-driver=none',
                '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777',
                '--mount', f'type=bind,src={path},dst=/input.pdf,readonly', '-i', self.image]

    def run(self, path, *, code=None, request=None):
        request = request or ({'operation': 'python', 'code': code} if code is not None else {'operation': 'baseline'})
        name = 'pdf-lab-' + uuid.uuid4().hex
        environment = {key: os.environ[key] for key in ('PATH', 'HOME', 'DOCKER_HOST', 'XDG_RUNTIME_DIR') if key in os.environ}
        def limit_output():
            resource.setrlimit(resource.RLIMIT_FSIZE, (10 * 1024 * 1024, 10 * 1024 * 1024))
        try:
            with tempfile.TemporaryDirectory(prefix='pdf-agent-input-') as staging, \
                    tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
                source = Path(staging) / 'input.pdf'
                shutil.copyfile(path, source)
                source.chmod(0o444)
                process = subprocess.run(self.command(source, name), input=dumps(request).encode(),
                                         stdout=stdout, stderr=stderr, env=environment,
                                         timeout=self.timeout, preexec_fn=limit_output)
                stdout.seek(0)
                raw = stdout.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    raise ValueError('worker_output_too_large')
                try:
                    result = json.loads(raw)
                except ValueError:
                    raise RuntimeError('sandbox_unavailable_or_invalid_output') from None
                if process.returncode or 'error' in result:
                    raise RuntimeError('sandbox_execution_failed: ' + str(result.get('reason', 'unknown'))[:300])
                return result
        except subprocess.TimeoutExpired:
            raise TimeoutError('sandbox_execution_timeout') from None
        finally:
            subprocess.run(['docker', 'rm', '-f', name], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, env=environment, timeout=10, check=False)
