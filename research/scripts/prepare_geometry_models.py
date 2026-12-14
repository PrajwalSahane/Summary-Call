"""Download/verify only the pinned TableFormer Accurate and Heron trial weights.

Run with the isolated Docling environment. No uploaded document is an input.
Model files remain under ignored var/geometry-trial; inference stays offline.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / 'var/geometry-trial/docling-models'
PINS = ROOT / 'scripts/fixtures/geometry_models.json'


def verify():
    for model in json.loads(PINS.read_text())['models']:
        for item in model['files']:
            path = DIRECTORY / model['repo'].replace('/', '--') / item['path']
            if not path.is_file() or path.stat().st_size != item['bytes']:
                raise ValueError('Missing or incomplete pinned model file: ' + str(path.relative_to(DIRECTORY)))
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if digest != item['sha256']:
                raise ValueError('Model checksum mismatch: ' + str(path.relative_to(DIRECTORY)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true')
    args = parser.parse_args()
    if args.download:
        os.environ.setdefault('HF_HOME', str(ROOT / 'var/geometry-trial/hf-cache'))
        os.environ['HF_HUB_DISABLE_IMPLICIT_TOKEN'] = '1'
        from huggingface_hub import snapshot_download
        for model in json.loads(PINS.read_text())['models']:
            snapshot_download(repo_id=model['repo'], revision=model['revision'], token=False,
                              local_dir=DIRECTORY / model['repo'].replace('/', '--'),
                              allow_patterns=[f['path'] for f in model['files']], max_workers=4)
    verify()
    print('Verified pinned TableFormer Accurate and Heron artifacts.')


if __name__ == '__main__':
    main()
