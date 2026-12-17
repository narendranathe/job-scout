"""Shared helpers for the stream-06 eval tests.  Contains no tests."""

from functools import lru_cache

import pytest

from direct.evalkit import simulate as S

MISSING = S.missing_stages()

#: golden tests run the real stage chain; they are skipped (naming the missing
#: stage) while a stage module does not exist yet.  The integrator reruns them unskipped.
needs_stages = pytest.mark.skipif(
    bool(MISSING), reason="golden-set tests need stage(s) that are not available yet: " + ", ".join(MISSING)
)


@lru_cache(maxsize=1)
def default_report():
    """The eval report of the packaged golden set (computed once per process)."""
    from direct.evalkit.runner import run_eval

    return run_eval()
