"""Small, deterministic artifact primitives shared by the lab and its worker."""
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT = ROOT / 'var' / 'pdf-agent-lab'
VERSION = 'pdf-agent-lab-1'


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else dumps(value).encode()).hexdigest()


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(dumps(value) + '\n')
    temporary.chmod(0o600)
    os.replace(temporary, path)


def read_json(path):
    return json.loads(Path(path).read_text())


def money(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError('nonfinite_money')
    return result
