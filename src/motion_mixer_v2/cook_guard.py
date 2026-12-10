"""Defer UI work while a Motion Mixer Python LOP is cooking.

Houdini can run Qt callbacks inside a cook (for example while
``hou.LopSelectionRule.expandedPaths`` runs). UI code that requests a stage,
cooks, or edits parms must go through ``defer_while_cooking``; deferred calls
run later, in arrival order, once no guarded cook is active. Nested cooks
share one process-wide counter.
"""
from collections import deque
from functools import wraps
import traceback

RETRY_MS = 20

_depth = 0
_pending = deque()
_flush_scheduled = False


def busy():
    return _depth > 0


def guarded_cook(callback):
    @wraps(callback)
    def run(*args, **kwargs):
        global _depth
        _depth += 1
        try:
            return callback(*args, **kwargs)
        finally:
            _depth -= 1
    return run


def _receiver_alive(args):
    if not args:
        return True
    import shiboken6
    from PySide6 import QtCore
    return not isinstance(args[0], QtCore.QObject) or shiboken6.isValid(args[0])


def _schedule():
    global _flush_scheduled
    if not _flush_scheduled:
        from PySide6 import QtCore
        _flush_scheduled = True
        QtCore.QTimer.singleShot(RETRY_MS, _flush)


def _flush():
    global _flush_scheduled
    _flush_scheduled = False
    while _pending and not busy():
        callback, args, kwargs = _pending.popleft()
        if _receiver_alive(args):
            try:
                callback(*args, **kwargs)
            except Exception:
                traceback.print_exc()
    if _pending:
        _schedule()


def defer_while_cooking(callback):
    @wraps(callback)
    def run(*args, **kwargs):
        # Queue behind earlier deferred calls too, so input events keep their order.
        if busy() or _pending:
            _pending.append((callback, args, kwargs))
            _schedule()
            return None
        return callback(*args, **kwargs)
    return run
