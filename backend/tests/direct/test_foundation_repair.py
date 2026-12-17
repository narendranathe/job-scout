"""Regression tests for the foundation repair round.

Covers: RFC 9309 robots matching (wildcards / longest match on EVERY Python
version), persistence isolation in run_sweep, tolerant discovery
(instantiation errors, sys.exit at import), CLI option clashes, and config
errors that must never echo candidate values.
"""

import json
import sys
import textwrap
import types
from datetime import datetime, timezone

import pytest

from direct import cli, store
from direct.collectors import base as cbase
from direct.collectors.base import CollectResult, Collector, discover_collectors
from direct.config import ConfigError, candidate_from_dict
from direct.http import PoliteClient, RobotsRules
from direct.models import CoverageEntry, NormalizedRole, Target
from direct.pipeline import run_sweep
from direct.stages import base as sbase
from direct.stages.base import discover_stages
from direct.testing import SYNTHETIC_CANDIDATE, FakeClock, FakeTransport, Reply

T0 = datetime(2026, 12, 16, 8, 0, 0, tzinfo=timezone.utc)
HOST = "https://api.example.test"


# --------------------------------------------------------------------------- #
# robots.txt matcher
# --------------------------------------------------------------------------- #


def rules(text):
    return RobotsRules.parse(text)


@pytest.mark.parametrize(
    "path,allowed",
    [
        ("/a/jobs", False),          # '*' wildcard in the middle
        ("/a/b/jobs/1", False),
        ("/jobs", True),             # '/*/jobs' needs a segment before /jobs
        ("/search?q=1", False),      # '*' after '?'
        ("/search", True),
        ("/x.json", False),          # '$' anchors the end
        ("/x.json?a=1", True),       # query makes '$' no longer match
        ("/x.jsonl", True),
        ("/ok", True),
    ],
)
def test_wildcards_and_end_anchor(path, allowed):
    r = rules("User-agent: *\nDisallow: /*/jobs\nDisallow: /search?*\nDisallow: /*.json$\n")
    assert r.allows(path) is allowed


def test_longest_match_wins_regardless_of_order():
    text = "User-agent: *\nAllow: /public/*.json$\nDisallow: /public/\nDisallow: /*.json$\n"
    r = rules(text)
    assert r.allows("/public/x.json") is True      # longer Allow beats shorter Disallow
    assert r.allows("/public/page") is False
    assert r.allows("/other/x.json") is False
    # first-match (stdlib <= 3.12 behaviour) would get this wrong: Disallow listed FIRST
    r2 = rules("User-agent: *\nDisallow: /a\nAllow: /a/b\n")
    assert r2.allows("/a/b/c") is True
    assert r2.allows("/a/c") is False


def test_allow_wins_a_tie():
    r = rules("User-agent: *\nDisallow: /same\nAllow: /same\n")
    assert r.allows("/same") is True


def test_empty_disallow_and_no_rules_allow_everything():
    assert rules("User-agent: *\nDisallow:\n").allows("/anything") is True
    assert rules("").allows("/anything") is True
    assert rules("# only a comment\n").allows("/x") is True


def test_specific_agent_group_beats_star_and_groups_merge():
    text = (
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: otherbot\nDisallow: /o\n\n"
        "User-agent: jobscoutdirect\nDisallow: /private\n\n"
        "User-agent: JobScoutDirect\nDisallow: /more\n"
    )
    r = rules(text)
    assert r.allows("/anything") is True        # '*' group ignored, ours applies
    assert r.allows("/private/x") is False
    assert r.allows("/more") is False           # same-token groups merge
    assert r.allows("/o") is True


def test_consecutive_user_agent_lines_share_one_group():
    r = rules("User-agent: foo\nUser-agent: *\nDisallow: /x\n")
    assert r.allows("/x") is False


def test_crawl_delay_per_group_and_garbage_ignored():
    assert rules("User-agent: *\nCrawl-delay: 2.5\n").crawl_delay == 2.5
    assert rules("User-agent: *\nCrawl-delay: soon\n").crawl_delay is None
    assert rules("User-agent: other\nCrawl-delay: 9\nUser-agent: *\nCrawl-delay: 1\n").crawl_delay == 1.0


def test_comments_bom_case_and_percent_encoding():
    r = rules("\ufeffUSER-AGENT: *  # everyone\nDISALLOW: /%7Euser/  # tilde\n")
    assert r.allows("/~user/page") is False
    assert r.allows("/%7euser/page") is False
    assert r.allows("/other") is True


@pytest.mark.parametrize(
    "robots,path",
    [
        ("User-agent: *\nDisallow: /*/jobs\n", "/acme/jobs"),
        ("User-agent: *\nDisallow: /search?*\n", "/search?q=data"),
        ("User-agent: *\nDisallow: /*.json$\n", "/feed/jobs.json"),
        ("User-agent: *\nDisallow: /a\nAllow: /a/b\nDisallow: /a/b/c\n", "/a/b/c"),
    ],
)
def test_client_makes_no_data_request_for_wildcard_disallows(tmp_path, robots, path):
    """These slipped through urllib.robotparser on Python 3.11/3.12 (R3)."""
    transport = FakeTransport()
    transport.add("GET", f"{HOST}/robots.txt", Reply(text=robots))
    transport.add_json("GET", HOST + path.split("?")[0], {"jobs": []})
    client = PoliteClient(transport, FakeClock(), cache_dir=tmp_path / "c")
    res = client.get(HOST + path)
    assert res.robots_disallowed and not res.ok
    assert transport.data_calls() == []


def test_client_allows_what_a_longer_allow_rule_permits_and_reuses_disk_cache(tmp_path):
    robots = "User-agent: *\nDisallow: /v1/\nAllow: /v1/jobs$\n"
    transport = FakeTransport()
    transport.add("GET", f"{HOST}/robots.txt", Reply(text=robots))
    transport.add_json("GET", f"{HOST}/v1/jobs", {"jobs": [1]})
    client = PoliteClient(transport, FakeClock(), cache_dir=tmp_path / "c")
    assert client.get(f"{HOST}/v1/jobs").ok
    # a second client in the same cache dir loads the robots text from disk
    transport2 = FakeTransport()
    transport2.add_json("GET", f"{HOST}/v1/other", {})
    client2 = PoliteClient(transport2, FakeClock(), cache_dir=tmp_path / "c")
    res = client2.get(f"{HOST}/v1/other")
    assert res.robots_disallowed
    assert transport2.calls == []


# --------------------------------------------------------------------------- #
# run_sweep persistence isolation
# --------------------------------------------------------------------------- #


class Scripted(Collector):
    def __init__(self, ats, data):
        self.ats, self.data = ats, data

    def collect(self, target, client, ctx):
        roles = self.data[target.company]
        return CollectResult(list(roles), CoverageEntry(target.company, target.ats, "ok"))


def mk(url, title, company="Acme", **kw):
    return NormalizedRole(url=url, company=company, title=title, location="Remote", ats="fake",
                          description="d", **kw)


def test_role_with_none_title_does_not_abort_other_targets(tmp_db, fake_client, synthetic_candidate):
    bad = mk("https://x.test/bad", "placeholder")
    bad.title = None  # what j.get("title") yields for a malformed posting
    data = {"Acme": [mk("https://x.test/ok1", "Data Engineer"), bad],
            "Beta": [mk("https://x.test/b1", "ML Engineer", company="Beta")]}
    res = run_sweep(tmp_db, [Target("Acme", "fake", tier=0), Target("Beta", "fake", tier=0)],
                    {"fake": [Scripted("fake", data)]}, [], fake_client, synthetic_candidate, T0)
    assert res.run_id
    assert store.get_role(tmp_db, "https://x.test/ok1") is not None
    assert store.get_role(tmp_db, "https://x.test/b1") is not None   # later target still collected
    assert store.get_role(tmp_db, "https://x.test/bad") is None
    assert res.cut_counts["collect.invalid_role"] == 1
    assert any(e["kind"] == "role" and e["error"] == "InvalidRole" for e in res.errors)
    statuses = {t["company"]: t["status"] for t in res.coverage["targets"]}
    assert statuses == {"Acme": "ok", "Beta": "ok"}


def test_non_role_objects_and_blank_titles_are_dropped(tmp_db, fake_client, synthetic_candidate):
    blank = mk("https://x.test/blank", "placeholder")
    blank.title = "   "
    data = {"Acme": [{"url": "https://x.test/dict", "title": "t"}, blank, mk("https://x.test/fine", "Data Engineer")]}
    res = run_sweep(tmp_db, [Target("Acme", "fake")], {"fake": Scripted("fake", data)}, [],
                    fake_client, synthetic_candidate, T0)
    assert res.coverage["targets"][0]["count"] == 1
    assert res.cut_counts["collect.invalid_role"] == 2


def test_all_roles_invalid_is_error_not_empty_and_never_closes(tmp_db, fake_client, synthetic_candidate):
    good = {"Acme": [mk("https://x.test/a", "Data Engineer")]}
    run_sweep(tmp_db, [Target("Acme", "fake")], {"fake": Scripted("fake", good)}, [], fake_client,
              synthetic_candidate, T0)
    broken = mk("https://x.test/a", "placeholder")
    broken.title = None
    for i in range(1, 4):
        res = run_sweep(tmp_db, [Target("Acme", "fake")],
                        {"fake": Scripted("fake", {"Acme": [broken]})}, [], fake_client,
                        synthetic_candidate, T0.replace(hour=8 + i))
        assert res.coverage["targets"][0]["status"] == "error"
    assert store.get_role(tmp_db, "https://x.test/a")["closed_at"] is None


def test_persistence_failure_becomes_error_coverage_and_rolls_back(tmp_db, fake_client, synthetic_candidate,
                                                                    monkeypatch):
    real = store.upsert_role

    def flaky(conn, role, now, **kw):
        if getattr(role, "title", "") == "Explodes":
            raise RuntimeError("disk on fire")
        return real(conn, role, now, **kw)

    monkeypatch.setattr(store, "upsert_role", flaky)
    data = {"Acme": [mk("https://x.test/p1", "Data Engineer"), mk("https://x.test/p2", "Explodes")],
            "Beta": [mk("https://x.test/b1", "ML Engineer", company="Beta")]}
    res = run_sweep(tmp_db, [Target("Acme", "fake"), Target("Beta", "fake")],
                    {"fake": Scripted("fake", data)}, [], fake_client, synthetic_candidate, T0)
    by = {t["company"]: t for t in res.coverage["targets"]}
    assert by["Acme"]["status"] == "error" and "RuntimeError" in by["Acme"]["detail"]
    assert by["Beta"]["status"] == "ok"
    assert store.get_role(tmp_db, "https://x.test/p1") is None       # rolled back as a unit
    assert store.get_role(tmp_db, "https://x.test/b1") is not None
    assert any(e["kind"] == "persist" and e["error"] == "RuntimeError" for e in res.errors)
    assert store.latest_runs(tmp_db, 1)                                # run recorded


def test_company_mismatch_is_rewritten_so_roles_can_still_close(tmp_db, fake_client, synthetic_candidate):
    def run(roles, hour):
        return run_sweep(tmp_db, [Target("Acme", "fake")], {"fake": Scripted("fake", {"Acme": roles})}, [],
                         fake_client, synthetic_candidate, T0.replace(hour=hour))

    res = run([mk("https://x.test/a", "Data Engineer", company="Acme, Inc."),
               mk("https://x.test/b", "ML Engineer")], 8)
    assert res.cut_counts["collect.company_rewritten"] == 1
    assert store.get_role(tmp_db, "https://x.test/a")["company"] == "Acme"
    run([mk("https://x.test/b", "ML Engineer")], 9)
    run([mk("https://x.test/b", "ML Engineer")], 10)
    assert store.get_role(tmp_db, "https://x.test/a")["closed_at"] is not None


# --------------------------------------------------------------------------- #
# Tolerant discovery
# --------------------------------------------------------------------------- #


@pytest.fixture
def hostile_package(tmp_path, monkeypatch):
    pkg = tmp_path / "tmp_hostile_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "fine.py").write_text(textwrap.dedent('''
        from direct.collectors.base import Collector, CollectResult, register_collector
        from direct.models import CoverageEntry
        from direct.stages.base import Stage, register_stage

        @register_collector("hostile_fine")
        class Fine(Collector):
            def collect(self, target, client, ctx):
                return CollectResult([], CoverageEntry(target.company, target.ats, "empty"))

        @register_stage
        class FineStage(Stage):
            name = "hostile_fine_stage"
            order = 7
            def apply(self, ctx, roles):
                return roles
    '''))
    (pkg / "abstract_one.py").write_text(textwrap.dedent('''
        from direct.collectors.base import Collector, register_collector

        @register_collector("hostile_abstract")
        class NoCollect(Collector):
            pass
    '''))
    (pkg / "raising_init.py").write_text(textwrap.dedent('''
        from direct.collectors.base import Collector, CollectResult, register_collector
        from direct.stages.base import Stage, register_stage

        @register_collector("hostile_init")
        class BadInit(Collector):
            def __init__(self):
                raise RuntimeError("init exploded")
            def collect(self, target, client, ctx):
                raise NotImplementedError

        @register_stage
        class BadInitStage(Stage):
            name = "hostile_bad_stage"
            order = 8
            def __init__(self):
                raise RuntimeError("stage init exploded")
            def apply(self, ctx, roles):
                return roles
    '''))
    (pkg / "exits.py").write_text("import sys\nsys.exit(3)\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield "tmp_hostile_pkg"
    for name in [m for m in sys.modules if m.startswith("tmp_hostile_pkg")]:
        del sys.modules[name]
    for ats in ("hostile_fine", "hostile_abstract", "hostile_init"):
        cbase.clear_registry(ats)
    for n in ("hostile_fine_stage", "hostile_bad_stage"):
        sbase._REGISTRY.pop(n, None)
    for mod in (cbase, sbase):
        for key in [k for k in mod.IMPORT_ERRORS if k.startswith("tmp_hostile_pkg")]:
            mod.IMPORT_ERRORS.pop(key)


def test_collector_discovery_survives_abstract_raising_init_and_sys_exit(hostile_package):
    found = discover_collectors(hostile_package)
    assert list(found) == ["hostile_fine"]
    errors = cbase.discovery_errors()
    assert any(k.endswith("NoCollect") and "TypeError" in v for k, v in errors.items())
    assert any(k.endswith("BadInit") and "RuntimeError: init exploded" in v for k, v in errors.items())
    assert f"{hostile_package}.exits" in errors and "SystemExit" in errors[f"{hostile_package}.exits"]


def test_stage_discovery_survives_raising_init_and_sys_exit(hostile_package):
    stages = discover_stages(hostile_package)
    assert [s.name for s in stages] == ["hostile_fine_stage"]
    errors = sbase.discovery_errors()
    assert any(k.endswith("BadInitStage") and "stage init exploded" in v for k, v in errors.items())
    assert f"{hostile_package}.exits" in errors


def test_discovery_errors_reach_sweep_coverage(hostile_package, tmp_db, fake_client, synthetic_candidate):
    colls = discover_collectors(hostile_package)
    discover_stages(hostile_package)
    res = run_sweep(tmp_db, [Target("Acme", "hostile_fine")], colls, [], fake_client, synthetic_candidate, T0,
                    import_errors={**cbase.discovery_errors(), **sbase.discovery_errors()})
    mods = {e.get("module", "") for e in res.errors if e["kind"] == "import"}
    assert any(m.endswith("NoCollect") for m in mods) and any(m.endswith("exits") for m in mods)


# --------------------------------------------------------------------------- #
# CLI: reserved --db / -v
# --------------------------------------------------------------------------- #


def fake_command(name, define_db=False, define_v=False, rc=0):
    mod = types.ModuleType(f"direct.commands.{name}")

    def register(sub):
        p = sub.add_parser(name)
        if define_db:
            p.add_argument("--db", default="own")
        if define_v:
            p.add_argument("-v", "--verbose", action="store_true")
        p.set_defaults(func=lambda args: rc)

    mod.register = register
    return mod


def test_command_declaring_reserved_options_does_not_break_the_cli(monkeypatch, tmp_path, capsys):
    real = cli.import_package_modules

    def patched(package, errors):
        return real(package, errors) + [fake_command("clash_db", define_db=True),
                                        fake_command("clash_v", define_v=True),
                                        fake_command("clash_both", define_db=True, define_v=True, rc=7),
                                        fake_command("plain")]

    monkeypatch.setattr(cli, "import_package_modules", patched)
    cli.COMMAND_IMPORT_ERRORS.clear()
    parser = cli.build_parser()
    assert not cli.COMMAND_IMPORT_ERRORS
    assert cli.main(["clash_both"]) == 7
    assert cli.main(["clash_v", "-v"]) == 0
    assert cli.main(["plain", "--db", str(tmp_path / "x.db"), "-v"]) == 0
    # built-in commands keep working next to the clashing ones
    assert cli.main(["status", "--db", str(tmp_path / "s.db")]) == 0
    assert parser.parse_args(["clash_db"]).db == "own"
    capsys.readouterr()


def test_broken_register_is_still_isolated(monkeypatch, tmp_path):
    bad = types.ModuleType("direct.commands.bad")

    def register(sub):
        raise RuntimeError("nope")

    bad.register = register
    real = cli.import_package_modules
    monkeypatch.setattr(cli, "import_package_modules", lambda p, e: real(p, e) + [bad])
    cli.COMMAND_IMPORT_ERRORS.clear()
    cli.build_parser()
    assert "direct.commands.bad" in cli.COMMAND_IMPORT_ERRORS
    assert cli.main(["status", "--db", str(tmp_path / "s.db")]) == 0
    cli.COMMAND_IMPORT_ERRORS.clear()


def test_command_module_that_exits_at_import_is_isolated(tmp_path, monkeypatch):
    pkg = tmp_path / "tmp_cmd_pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "dies.py").write_text("raise SystemExit(5)\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    from direct._discovery import import_package_modules

    errors = {}
    assert import_package_modules("tmp_cmd_pkg", errors) == []
    assert "SystemExit" in errors["tmp_cmd_pkg.dies"]
    for name in [m for m in sys.modules if m.startswith("tmp_cmd_pkg")]:
        del sys.modules[name]


# --------------------------------------------------------------------------- #
# Config errors never echo candidate values (R5)
# --------------------------------------------------------------------------- #


def _with(path, value):
    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    section, key = path
    data.setdefault(section, {})[key] = value
    return data


@pytest.mark.parametrize(
    "path,value",
    [
        (("comp", "target"), "SECRETVALUE123"),
        (("comp", "relaxed_floor"), "SECRETVALUE123"),
        (("work_authorization", "needs_sponsorship"), "SECRETYES"),
        (("locations", "allow_remote"), "SECRETYES"),
        (("seniority", "min"), "SECRETLEVEL"),
        (("seniority", "max"), "SECRETLEVEL"),
        (("models", "embedder"), "SECRETEMBEDDER"),
        (("thresholds", "pass"), 98765.4321),
        (("skills", "hard_gap_required_threshold"), "SECRETVALUE123"),
        (("skills", "claimed"), "SECRETVALUE123"),
        (("skills", "claimed"), [{"SECRETVALUE123": 1}]),
    ],
)
def test_config_error_text_never_contains_the_offending_value(path, value):
    with pytest.raises(ConfigError) as info:
        candidate_from_dict(_with(path, value))
    text = str(info.value)
    assert "SECRET" not in text and "98765" not in text
    assert f"{path[0]}.{path[1]}" in text                 # still tells you WHERE


def test_config_error_for_overlap_names_no_skill():
    data = json.loads(json.dumps(SYNTHETIC_CANDIDATE))
    data["skills"]["claimed"] = ["fakeskill-SECRETOVERLAP"]
    data["skills"]["never_claim"] = ["fakeskill-SECRETOVERLAP"]
    with pytest.raises(ConfigError) as info:
        candidate_from_dict(data)
    assert "SECRETOVERLAP" not in str(info.value)


# --------------------------------------------------------------------------- #
# Embedding column layout (CONTRACT.md section 1)
# --------------------------------------------------------------------------- #


def test_embedding_layout_is_unit_norm_little_endian_float32():
    from direct.models import pack_embedding, unpack_embedding

    blob = pack_embedding([3.0, 4.0])
    assert len(blob) == 8
    vec = unpack_embedding(blob)
    assert vec == pytest.approx([0.6, 0.8])
    assert sum(v * v for v in vec) == pytest.approx(1.0)
    import struct

    assert struct.unpack("<2f", blob) == pytest.approx((0.6, 0.8))
    assert unpack_embedding(pack_embedding([0.0, 0.0])) == [0.0, 0.0]
    with pytest.raises(ValueError):
        unpack_embedding(b"abc")


def test_embedding_roundtrips_through_the_store(tmp_db, make_role):
    from direct.models import pack_embedding, unpack_embedding

    role = make_role()
    store.upsert_role(tmp_db, role, T0)
    store.set_embedding(tmp_db, role.url, pack_embedding([1, 2, 2]), "fake/model-1")
    row = store.get_role(tmp_db, role.url, include_embedding=True)
    assert unpack_embedding(row["embedding"]) == pytest.approx([1 / 3, 2 / 3, 2 / 3])
    assert row["embedding_model"] == "fake/model-1"
