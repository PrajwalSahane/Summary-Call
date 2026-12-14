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


class StorageUnavailable(OSError):
    """Safe operational failure; never include source paths in the API response."""


def ensure_capacity(directory, required_bytes, *, headroom=None):
    import shutil
    reserve = get_settings().DOCUMENT_STORAGE_HEADROOM_BYTES if headroom is None else headroom
    try:
        if shutil.disk_usage(directory).free < required_bytes + reserve:
            raise StorageUnavailable('Document storage is temporarily unavailable. Please try again later.')
    except OSError:
        raise StorageUnavailable('Document storage is temporarily unavailable. Please try again later.') from None


from contextlib import contextmanager


@contextmanager
def write_guard(directory):
    """Serialize admission plus writes across source and diagnostic workers."""
    import fcntl
    import os
    # ponytail: one filesystem lock; split by filesystem if storage moves to multiple volumes.
    fd = os.open(Path(directory) / '.storage.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a+') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def write_source(path, raw):
    path = Path(path)
    with write_guard(path.parent):
        ensure_capacity(path.parent, len(raw))
        import os
        temporary=None
        try:
            with NamedTemporaryFile(dir=path.parent,prefix='.admission-',delete=False) as output:
                temporary=Path(output.name)
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.link(temporary,path)
            temporary.unlink()
            directory_fd=os.open(path.parent,os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    import logging
                    logging.getLogger(__name__).warning('source_temporary_cleanup_failed')
