"""Remove a staged ``atomic_write`` temp file that a Windows handle still holds.

A handle opened without ``FILE_SHARE_DELETE`` (an indexer, a scanner) refuses the
cleanup unlink for the same reason it refused the rename, so one try leaves a full
copy of the unpublished payload beside the target. :func:`_unlink_held_temp` keeps
trying on a daemon thread and logs the file before it starts and when it gives up.
"""

from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger("kiro_crew.atomic_write")

# Staged temps whose cleanup retry is still running (see _unlink_held_temp).
# Its window is its own, about 3 s at the rename's backoff: it starts only after the
# rename's window ran out and runs on a daemon thread, so no caller waits for it.
_HELD_TEMP_CLEANUP_ATTEMPTS = 60
_HELD_TEMP_CLEANUPS: set[str] = set()
_HELD_TEMP_CLEANUPS_LOCK = threading.Lock()


def _unlink_held_temp(tmp: str) -> None:
    """Keep removing a staged temp file that a Windows handle still holds.

    A handle opened without ``FILE_SHARE_DELETE`` (an indexer, a scanner)
    refuses the unlink for the same reason it refused the rename, so one try
    leaves a full copy of the unpublished payload beside the target. The retry
    sleeps, so it always runs on a daemon thread: the caller, which may hold a
    lock or run on the event loop, pays only one unlink attempt and a thread start. A second
    call for a temp whose retry is still running starts nothing.
    """
    with _HELD_TEMP_CLEANUPS_LOCK:
        if tmp in _HELD_TEMP_CLEANUPS:
            return
        _HELD_TEMP_CLEANUPS.add(tmp)
    # Logged before the retry, so a process that exits inside its window still
    # leaves a line naming the file.
    logger.warning("staged temp file %s is held open; removing it in the background", tmp)
    try:
        threading.Thread(
            target=_retry_unlink_held_temp,
            args=(tmp,),
            name="atomic-write-temp-cleanup",
            daemon=True,
        ).start()
    except RuntimeError:
        # No new thread at interpreter shutdown; never mask the caller's error.
        with _HELD_TEMP_CLEANUPS_LOCK:
            _HELD_TEMP_CLEANUPS.discard(tmp)
        logger.warning("could not remove staged temp file %s; it was left in place", tmp)


def _retry_unlink_held_temp(tmp: str) -> None:
    """Retry the unlink for ``_HELD_TEMP_CLEANUP_ATTEMPTS`` backoffs, then log what stayed."""
    # Read at call time, so the rename's backoff (and a test's patch of it) applies.
    from kiro_crew import atomic_write as _aw

    last: OSError | None = None
    try:
        for _ in range(_HELD_TEMP_CLEANUP_ATTEMPTS):
            time.sleep(_aw._REPLACE_BACKOFF_SECONDS)
            if not os.path.lexists(tmp):
                return
            try:
                os.unlink(tmp)
                return
            except FileNotFoundError:
                return
            except PermissionError as exc:
                last = exc
                continue
            except OSError as exc:
                last = exc
                break
        logger.warning("could not remove staged temp file %s (%r); it was left in place", tmp, last)
    finally:
        with _HELD_TEMP_CLEANUPS_LOCK:
            _HELD_TEMP_CLEANUPS.discard(tmp)
