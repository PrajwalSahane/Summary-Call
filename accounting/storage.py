"""Fail startup before accepting files when the configured evidence directory is unusable."""
from pathlib import Path
from tempfile import NamedTemporaryFile

from settings import ROOT, get_settings


def initialize():
    config = get_settings()
    directory = Path(config.DOCS_DIR)
    if config.production and (not directory.is_absolute() or directory.resolve().is_relative_to((ROOT / 'Docs').resolve())):
        raise RuntimeError('Production DOCS_DIR must be an absolute persistent-storage path outside the source Docs directory')
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, prefix='.storage-check-') as probe:
            probe.write(b'storage-check')
            probe.flush()
    except OSError:
        raise RuntimeError('DOCS_DIR is not writable; processing cannot preserve source evidence') from None
    return directory
