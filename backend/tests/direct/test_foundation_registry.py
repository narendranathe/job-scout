import sys
import textwrap

import pytest

from direct.collectors import base as cbase
from direct.collectors.base import (
    CollectContext,
    CollectResult,
    Collector,
    discover_collectors,
    make_coverage,
    register_collector,
)
from direct.models import Target
from direct.stages import base as sbase
from direct.stages.base import Stage, discover_stages, register_stage


@pytest.fixture
def temp_package(tmp_path, monkeypatch):
    """A throwaway package: one good module, one broken module, one syntax error."""
    pkg = tmp_path / "tmp_direct_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "good.py").write_text(textwrap.dedent('''
        from direct.collectors.base import Collector, CollectResult, register_collector
        from direct.models import CoverageEntry

        @register_collector("goodats")
        class Good(Collector):
            def collect(self, target, client, ctx):
                return CollectResult([], CoverageEntry(target.company, target.ats, "empty"))
    '''))
    (pkg / "broken.py").write_text("import module_that_does_not_exist_xyz\n")
    (pkg / "syntax.py").write_text("def nope(:\n")
    (pkg / "stage_good.py").write_text(textwrap.dedent('''
        from direct.stages.base import Stage, register_stage

        @register_stage
        class GoodStage(Stage):
            name = "tmp_good_stage"
            order = 7
            def apply(self, ctx, roles):
                return roles
    '''))
    monkeypatch.syspath_prepend(str(tmp_path))
    yield "tmp_direct_pkg"
    for name in [m for m in sys.modules if m.startswith("tmp_direct_pkg")]:
        del sys.modules[name]
    cbase.clear_registry("goodats")
    sbase._REGISTRY.pop("tmp_good_stage", None)
    for key in [k for k in cbase.IMPORT_ERRORS if k.startswith("tmp_direct_pkg")]:
        cbase.IMPORT_ERRORS.pop(key)
    for key in [k for k in sbase.IMPORT_ERRORS if k.startswith("tmp_direct_pkg")]:
        sbase.IMPORT_ERRORS.pop(key)


def test_collector_discovery_tolerates_broken_modules(temp_package):
    found = discover_collectors(temp_package)
    assert list(found) == ["goodats"]
    assert isinstance(found["goodats"][0], Collector)
    errors = cbase.discovery_errors()
    assert f"{temp_package}.broken" in errors and "ModuleNotFoundError" in errors[f"{temp_package}.broken"]
    assert f"{temp_package}.syntax" in errors


def test_stage_discovery_tolerates_broken_modules(temp_package):
    stages = discover_stages(temp_package)
    assert [s.name for s in stages] == ["tmp_good_stage"]
    assert f"{temp_package}.broken" in sbase.discovery_errors()


def test_discovery_of_missing_package_records_error_not_exception():
    assert discover_collectors("no_such_pkg_for_direct") == {}
    assert "no_such_pkg_for_direct" in cbase.discovery_errors()
    cbase.IMPORT_ERRORS.pop("no_such_pkg_for_direct", None)


def test_default_discovery_imports_cleanly():
    discover_collectors()
    discover_stages()  # must not raise even with other streams' files mid-edit


def test_multiple_collectors_for_one_ats_are_ordered():
    try:
        @register_collector("multi", order=10)
        class Second(Collector):
            def collect(self, target, client, ctx):  # pragma: no cover
                raise NotImplementedError

        @register_collector("multi", order=0)
        class First(Collector):
            def collect(self, target, client, ctx):  # pragma: no cover
                raise NotImplementedError

        assert [c.__name__ for c in cbase.registered_collectors()["multi"]] == ["First", "Second"]
        assert First.ats == "multi" and Second.order == 10
    finally:
        cbase.clear_registry("multi")


def test_re_registering_same_class_does_not_duplicate():
    try:
        for _ in range(2):
            @register_collector("dup")
            class Again(Collector):
                def collect(self, target, client, ctx):  # pragma: no cover
                    raise NotImplementedError

        assert len(cbase.registered_collectors()["dup"]) == 1
    finally:
        cbase.clear_registry("dup")


def test_stage_requires_name_and_sorts_by_order():
    with pytest.raises(TypeError):
        @register_stage
        class Nameless(Stage):
            def apply(self, ctx, roles):  # pragma: no cover
                return roles

    assert sbase.STAGE_ORDERS == {"dedupe": 5, "knockouts_title": 10, "detail_fetch": 15,
                                  "knockouts_desc": 20, "semantic": 30, "rerank": 40}


def test_make_coverage_prefills_identity():
    entry = make_coverage(Target("Acme", "lever"), "ok", count=3)
    assert (entry.company, entry.ats, entry.status, entry.count) == ("Acme", "lever", "ok", 3)
    assert CollectContext(now=None).mode == "full" and CollectResult
