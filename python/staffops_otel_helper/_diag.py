"""Process-wide helper diagnostics that must be emitted at most once per process.

``TelemetryOptions`` de-duplicates its own warnings per instance; deprecations
(R8/D8) and unsupported-instrumentation warnings (P18) are "once per process",
whatever the number of options objects or ``setup_telemetry()`` calls.
"""

from __future__ import annotations

import logging
import threading

_lock = threading.Lock()
_emitted: set[str] = set()


def warn_once_per_process(logger: logging.Logger, key: str, msg: str, *args: object) -> None:
    """Log ``msg`` at WARNING on ``logger`` the first time ``key`` is seen in this process."""
    with _lock:
        if key in _emitted:
            return
        _emitted.add(key)
    logger.warning(msg, *args)


def error_once_per_process(logger: logging.Logger, key: str, msg: str, *args: object) -> None:
    """Log ``msg`` at ERROR on ``logger`` the first time ``key`` is seen in this process."""
    with _lock:
        if key in _emitted:
            return
        _emitted.add(key)
    logger.error(msg, *args)


#: How many distinct (site, exception type) pairs :func:`warn_contained` reports
#: per process. The sites are fixed strings, but an exception type can be any
#: class (dynamically created ones included): past the bound, one last warning
#: says that further contained failures are not reported (design D16
#: amendment 2026-12-09, task A70).
CONTAINED_MAX = 128
_contained_count = [0]


def warn_contained(logger: logging.Logger, site: str, error: BaseException, msg: str, *args: object) -> None:
    """Report a failure of the helper's own code once per process, ``site`` and exception type. Never raises.

    The key holds the type, so a later, different failure at the same site is
    reported too (task A70). Only the type is printed: callers pass
    ``type(error).__name__`` in ``args``, never the exception's text, which may
    quote the call. The number of keys is bounded by :data:`CONTAINED_MAX`.
    """
    try:
        cls = type(error)
        key = f"contained:{site}:{cls.__module__}.{cls.__qualname__}"
        with _lock:
            if key in _emitted:
                return
            if _contained_count[0] >= CONTAINED_MAX:
                overflow = "contained:overflow" not in _emitted
                if not overflow:
                    return
                _emitted.add("contained:overflow")
            else:
                overflow = False
                _contained_count[0] += 1
                _emitted.add(key)
        if overflow:
            logger.warning("[OtelHelper] %d different failures of the helper's own code were reported; "
                           "further ones in this process are not.", CONTAINED_MAX)
        else:
            logger.warning(msg, *args)
    except Exception:  # noqa: BLE001 - an application's log handler or filter raised: never into the call
        pass


def _reset() -> None:
    """Forget what was emitted. For tests only."""
    with _lock:
        _emitted.clear()
        _contained_count[0] = 0
