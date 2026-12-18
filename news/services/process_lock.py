from contextlib import contextmanager
import os
from pathlib import Path
from django.conf import settings

try:
    import msvcrt
except ImportError:
    msvcrt = None

try:
    import fcntl
except ImportError:
    fcntl = None


@contextmanager
def cross_process_lock(lock_name: str):
    """
    True OS-level non-blocking advisory/mandatory file lock that works across MULTIPLE
    Python processes on both Windows (msvcrt.locking) and Linux/macOS (fcntl.flock).
    Yields True if lock acquired, False if another process already holds it.
    Automatically released by the OS even if the holding process crashes!
    """
    lock_dir = Path(settings.BASE_DIR) / ".runtime_locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{lock_name}.lock"

    fh = open(lock_path, "a+b")
    acquired = False
    try:
        fh.seek(0)
        # Ensure at least 1 byte exists for msvcrt.locking on Windows
        if os.fstat(fh.fileno()).st_size == 0:
            fh.write(b"0")
            fh.flush()
            fh.seek(0)

        if msvcrt is not None:
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError:
                acquired = False
        elif fcntl is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError:
                acquired = False
        else:
            acquired = True

        yield acquired
    finally:
        if acquired:
            try:
                fh.seek(0)
                if msvcrt is not None:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                elif fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            fh.close()
        except OSError:
            pass
