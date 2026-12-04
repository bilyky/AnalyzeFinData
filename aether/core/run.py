"""One daily run's scope: facts read once per run and reused (R&D #78 S5/S6).

``aether.scenario.runners.run_daily_management`` opens ``run_scope()`` around a run. A service
that reads something expensive or slow (the live E*TRADE clock, the Research sheet) keeps the
answer in ``run_cache()`` for the rest of that run. Outside a scope ``run_cache()`` is None and
every call reads afresh, as before. Transitional: from S8 the run builds its facts once and
passes them to each stage, and this goes away.
"""
import contextlib
import contextvars

_RUN = contextvars.ContextVar("aether_run", default=None)


@contextlib.contextmanager
def run_scope():
    token = _RUN.set({})
    try:
        yield
    finally:
        _RUN.reset(token)


def run_cache():
    """This run's cache (a dict), or None outside a run."""
    return _RUN.get()
