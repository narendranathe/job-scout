"""Sweep progress lines: stderr only, counts only, throttled by count, silent for library callers."""

import io
import json
import re
import time
from pathlib import Path

import pytest

from direct import store
from direct.cli import main
from direct.collectors.base import CollectResult
from direct.commands.sweep import ProgressPrinter
from direct.models import CoverageEntry, NormalizedRole, Target
from direct.pipeline import run_sweep
from direct.scoring.embedder import Embedder
from direct.stages import rerank as R
from direct.stages.base import Stage, StageContext
from direct.stages.rerank import RerankStage
from direct.stages.semantic import SemanticStage
from direct.testing import make_candidate

from .test_foundation_cli import FIXTURES, StripeCollector
from .test_scoring_support import NOW, chat_reply, make_ctx, make_pr, ollama_client, profile_path
from .test_scoring_rerank import cand as rerank_cand, scored

LINE = re.compile(r"^progress: (collect \d+/\d+ targets|semantic embedded \d+/\d+ passages \(\d+%\)|rerank \d+/\d+)$")


def printed(calls, **kw):
    """Feed ``calls`` ((stage, done, total) tuples) to a printer; return the lines it wrote."""
    buf = io.StringIO()
    printer = ProgressPrinter(buf, **kw)
    for call in calls:
        printer(*call)
    printer.flush()                                               # the end of the sweep
    return buf.getvalue().splitlines()


# ------------------------------------------------------------------ the printer


def test_line_formats_for_the_three_stages():
    assert printed([("collect", 12, 163)]) == ["progress: collect 12/163 targets"]
    assert printed([("semantic", 3200, 9800)]) == ["progress: semantic embedded 3200/9800 passages (33%)"]
    assert printed([("rerank", 4, 30)]) == ["progress: rerank 4/30"]


def test_first_line_is_immediate_and_the_last_line_is_final():
    lines = printed([("collect", d, 163) for d in range(0, 164)])
    assert lines[0] == "progress: collect 0/163 targets"
    assert lines[-1] == "progress: collect 163/163 targets"
    assert len(lines) == len(set(lines))                           # never the same line twice


@pytest.mark.parametrize("total", [1, 7, 20, 163, 5000, 10 ** 6])
def test_at_most_about_twenty_lines_per_stage(total):
    step = max(1, total // 1000)                                   # keep the 10**6 case quick: coarse calls
    calls = [("collect", d, total) for d in list(range(0, total, step)) + [total]]
    lines = printed(calls)
    assert 2 <= len(lines) <= 20 or total == 1
    assert lines[0].startswith("progress: collect 0/") and lines[-1] == f"progress: collect {total}/{total} targets"


def test_semantic_batches_are_throttled_and_end_on_the_total():
    total = 9800
    calls = [("semantic", min(d, total), total) for d in range(0, total + 64, 64)]
    lines = printed(calls)
    assert len(calls) > 150 and len(lines) <= 20
    assert lines[-1] == "progress: semantic embedded 9800/9800 passages (100%)"
    assert lines[0] == "progress: semantic embedded 0/9800 passages (0%)"


def test_each_stage_has_its_own_budget_and_state():
    calls = [("collect", d, 100) for d in range(101)] + [("rerank", d, 30) for d in range(31)]
    lines = printed(calls)
    assert sum(1 for ln in lines if "collect" in ln) <= 20 and sum(1 for ln in lines if "rerank" in ln) <= 20
    assert lines[-1] == "progress: rerank 30/30"


def test_a_stage_that_stops_early_still_gets_a_final_line():
    lines = printed([("rerank", 0, 30), ("rerank", 1, 30), ("rerank", 2, 30), ("rerank", 3, 30), ("rerank", 3, 30)])
    assert lines == ["progress: rerank 0/30", "progress: rerank 2/30", "progress: rerank 3/30"]   # 3 was throttled, then flushed


def test_the_last_count_of_a_stage_is_printed_before_the_next_stage_starts():
    buf = io.StringIO()
    printer = ProgressPrinter(buf)
    for call in [("semantic", 0, 100), ("semantic", 1, 100), ("rerank", 0, 30)]:
        printer(*call)
    assert buf.getvalue().splitlines() == ["progress: semantic embedded 0/100 passages (0%)",
                                           "progress: semantic embedded 1/100 passages (1%)",
                                           "progress: rerank 0/30"]


def test_a_restarted_stage_starts_over_instead_of_going_silent():
    lines = printed([("semantic", 0, 100), ("semantic", 90, 100), ("semantic", 0, 80), ("semantic", 80, 80)])
    assert lines[-2:] == ["progress: semantic embedded 0/80 passages (0%)", "progress: semantic embedded 80/80 passages (100%)"]


def test_empty_stage_prints_nothing_and_unknown_stage_is_ignored():
    assert printed([("collect", 0, 0), ("rerank", 0, 0), ("mystery", 1, 2)]) == []


def test_no_clock_and_no_sleep(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("progress throttling must be count based: no clock, no sleep")

    for name in ("time", "monotonic", "perf_counter", "sleep"):
        monkeypatch.setattr(time, name, boom)
    assert printed([("collect", d, 50) for d in range(51)])[-1] == "progress: collect 50/50 targets"


def test_lines_carry_counts_only():
    for stage, total in (("collect", 40), ("semantic", 900), ("rerank", 30)):
        for line in printed([(stage, d, total) for d in range(0, total + 1, max(1, total // 40))] + [(stage, total, total)]):
            assert LINE.match(line), line


def test_a_closed_or_broken_stream_never_breaks_the_sweep():
    class Broken(io.StringIO):
        def write(self, s):
            raise OSError("broken pipe")

    ProgressPrinter(Broken())("collect", 1, 2)               # must not raise


# ------------------------------------------------------------------ the pipeline hook


class OneRole:
    ats = "examplehub"
    order = 0

    def __init__(self, n=1):
        self.n = n

    def collect(self, target, client, ctx):
        roles = [NormalizedRole(url=f"https://jobs.example.test/{target.company}/{i}", company=target.company,
                                title=f"Data Engineer {i}", ats=target.ats) for i in range(self.n)]
        return CollectResult(roles, CoverageEntry(target.company, target.ats, "ok"))


def targets(n, tier=1):
    return [Target(f"ExampleCo{i}", "examplehub", tier=tier) for i in range(n)]


def test_run_sweep_reports_collect_progress(tmp_db, fake_client, synthetic_candidate, fixed_now):
    events = []
    run_sweep(tmp_db, targets(3), {"examplehub": [OneRole()]}, [], fake_client, synthetic_candidate, fixed_now,
              progress=lambda stage, done, total: events.append((stage, done, total)))
    assert events == [("collect", 0, 3), ("collect", 1, 3), ("collect", 2, 3), ("collect", 3, 3)]


def test_fast_mode_counts_only_the_targets_it_will_collect(tmp_db, fake_client, synthetic_candidate, fixed_now):
    events = []
    mixed = targets(2, tier=1) + targets(3, tier=3)
    mixed = [Target(f"Co{i}", "examplehub", tier=t.tier) for i, t in enumerate(mixed)]
    run_sweep(tmp_db, mixed, {"examplehub": [OneRole()]}, [], fake_client, synthetic_candidate, fixed_now, "fast",
              progress=lambda *a: events.append(a))
    assert events[0] == ("collect", 0, 2) and events[-1] == ("collect", 2, 2)


def test_library_callers_without_a_callback_stay_silent(tmp_db, fake_client, synthetic_candidate, fixed_now, capsys):
    res = run_sweep(tmp_db, targets(2), {"examplehub": [OneRole()]}, [], fake_client, synthetic_candidate, fixed_now)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "" and res.coverage["summary"]["roles_seen"] == 2
    assert StageContext(conn=None, candidate=None, client=None, now=NOW).progress is None


def test_stages_get_the_callback_through_the_context(tmp_db, fake_client, synthetic_candidate, fixed_now):
    seen = []

    class Ticker(Stage):
        name, order = "ticker", 50

        def apply(self, ctx, roles):
            ctx.tick("rerank", 1, 2)
            return roles

    run_sweep(tmp_db, targets(1), {"examplehub": [OneRole()]}, [Ticker()], fake_client, synthetic_candidate, fixed_now,
              progress=lambda *a: seen.append(a))
    assert ("rerank", 1, 2) in seen
    seen.clear()
    run_sweep(tmp_db, targets(1), {"examplehub": [OneRole()]}, [Ticker()], fake_client, synthetic_candidate, fixed_now)
    assert seen == []                                           # tick without a callback is a no-op


def test_a_progress_callback_cannot_change_the_result(tmp_db, fake_client, synthetic_candidate, fixed_now):
    plain = run_sweep(tmp_db, targets(2), {"examplehub": [OneRole(2)]}, [], fake_client, synthetic_candidate, fixed_now)
    withcb = run_sweep(tmp_db, targets(2), {"examplehub": [OneRole(2)]}, [], fake_client, synthetic_candidate, fixed_now,
                       progress=lambda *a: None)
    assert plain.coverage["summary"]["roles_seen"] == withcb.coverage["summary"]["roles_seen"] == 4
    assert plain.cut_counts == withcb.cut_counts


# ------------------------------------------------------------------ the stages


class Scripted(Embedder):
    backend, model_id, degraded, calibration = "scripted", "scripted:v1", False, (0.0, 1.0)

    def embed(self, texts):
        return [[1.0, 0.0] for _ in texts]


def test_semantic_reports_embedded_passages(tmp_db, fake_client, tmp_path, monkeypatch):
    from direct.stages import semantic as S

    monkeypatch.setattr(S, "EMBED_BATCH", 4)
    profile = tmp_path / "profile.txt"
    profile.write_text("synthetic profile text about pipelines", "utf-8")
    prs = [make_pr("Senior Data Engineer", location=f"Place {i}", description=f"fakeskill-a pipelines number {i} " * 4,
                   url=f"https://jobs.example.test/p/{i}") for i in range(6)]
    events = []
    ctx = make_ctx(tmp_db, fake_client, make_candidate(profile_text_path=str(profile)), embedder=Scripted())
    ctx.progress = lambda *a: events.append(a)
    SemanticStage().apply(ctx, prs)
    sem = [e for e in events if e[0] == "semantic"]
    assert len(sem) >= 3 and sem[0][1] == 0
    total = sem[0][2]
    assert total >= 6 and all(t == total for _s, _d, t in sem)
    assert [d for _s, d, _t in sem] == sorted(d for _s, d, _t in sem) and sem[-1][1] == total


def test_semantic_with_no_passages_to_embed_reports_nothing(tmp_db, fake_client, tmp_path):
    profile = tmp_path / "profile.txt"
    profile.write_text("synthetic profile text", "utf-8")
    events = []
    ctx = make_ctx(tmp_db, fake_client, make_candidate(profile_text_path=str(profile)), embedder=Scripted())
    ctx.progress = lambda *a: events.append(a)
    SemanticStage().apply(ctx, [])                                # nothing live: the stage returns at once
    assert events == []


def test_rerank_reports_each_role_and_a_final_count(tmp_db, fake_client, tmp_path):
    events = []
    client, _t = ollama_client(tmp_path, chat_reply())
    ctx = make_ctx(tmp_db, fake_client, rerank_cand(), ollama_client=client)
    ctx.progress = lambda *a: events.append(a)
    RerankStage().apply(ctx, scored(4, prefix="r"))
    assert events[0] == ("rerank", 0, 4) and events[-1] == ("rerank", 4, 4)
    assert [d for _s, d, _t in events] == sorted(d for _s, d, _t in events)


def test_rerank_that_stops_early_reports_where_it_stopped(tmp_db, fake_client, tmp_path):
    import itertools

    events = []
    client, _t = ollama_client(tmp_path, chat_reply())
    ticks = itertools.count()
    # the stage clock reads 0 for the deadline, then 1, 2, 3 ...: the third role is past the 2.5 deadline
    ctx = make_ctx(tmp_db, fake_client, rerank_cand(), ollama_client=client, monotonic=lambda: next(ticks),
                   rerank_deadline=2.5)
    ctx.progress = lambda *a: events.append(a)
    RerankStage().apply(ctx, scored(5, prefix="e"))
    assert events[0] == ("rerank", 0, 5) and events[-1] == ("rerank", 2, 5)
    assert ("rerank", 5, 5) not in events


# ------------------------------------------------------------------ the command


@pytest.fixture
def patched_discovery(monkeypatch):
    from direct.collectors import base

    monkeypatch.setattr(base, "discover_collectors", lambda *a, **k: {"greenhouse": [StripeCollector()]})


def test_sweep_writes_progress_to_stderr_only(tmp_path, patched_discovery, capsys):
    rc = main(["--db", str(tmp_path / "p.db"), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES)])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.err.splitlines() == ["progress: collect 0/1 targets", "progress: collect 1/1 targets"]
    assert "progress" not in captured.out
    assert captured.out == ("sweep (run #1): 1 targets [ok=1]\n"
                            "roles seen=2 new=2 PASS=0 requests=2\n"
                            "note: using candidate.example.json (placeholder profile); see 'show-config'\n"
                            "degraded: semantic: lane-only mode (profile text missing or unreadable)\n"
                            "degraded: rerank: rerank=skipped (profile text missing; semantic order kept)\n")


def test_sweep_json_stdout_is_pure_json(tmp_path, patched_discovery, capsys):
    assert main(["--db", str(tmp_path / "j.db"), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES),
                 "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["summary"]["targets"] == 1          # nothing but JSON on stdout
    assert captured.err.startswith("progress: collect 0/1 targets")


def test_progress_lines_contain_no_company_title_or_url(tmp_path, patched_discovery, capsys):
    main(["--db", str(tmp_path / "c.db"), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES)])
    err = capsys.readouterr().err
    assert all(LINE.match(ln) for ln in err.splitlines())
    for needle in ("Stripe", "stripe", "example.test", "Engineer", "http"):
        assert needle not in err


def test_budget_abort_keeps_stdout_and_exit_code(tmp_path, patched_discovery, capsys):
    assert main(["--db", str(tmp_path / "b.db"), "sweep", "--targets", "Stripe", "--fixtures-dir", str(FIXTURES),
                 "--max-requests", "1"]) == 3
    captured = capsys.readouterr()
    assert captured.out.startswith("aborted:") and "progress" not in captured.out


def test_budget_abort_still_prints_the_final_throttled_progress_line(tmp_path, monkeypatch, capsys):
    from direct import config
    from direct.collectors import base
    from direct.http import BudgetExceeded

    class RunsOutOfBudget:
        ats = "examplehub"
        order = 0
        calls = 0

        def collect(self, target, client, ctx):
            RunsOutOfBudget.calls += 1
            if RunsOutOfBudget.calls == 3:                          # the third of 40 targets hits the cap
                raise BudgetExceeded("request budget of 2 exhausted")
            return CollectResult([], CoverageEntry(target.company, target.ats, "ok"))

    monkeypatch.setattr(base, "discover_collectors", lambda *a, **k: {"examplehub": [RunsOutOfBudget()]})
    monkeypatch.setattr(config, "load_targets", lambda *a, **k: targets(40))
    assert main(["--db", str(tmp_path / "abort.db"), "sweep", "--fixtures-dir", str(FIXTURES)]) == 3
    captured = capsys.readouterr()
    # 0/40 printed at once; 1/40 and 2/40 were throttled (step 3), so 2/40 is pending when the abort lands
    assert captured.err.splitlines() == ["progress: collect 0/40 targets", "progress: collect 2/40 targets"]
    assert captured.out.startswith("aborted:") and "progress" not in captured.out


def test_contract_documents_the_progress_argument_and_tick():
    text = (Path(__file__).resolve().parents[2] / "direct" / "CONTRACT.md").read_text("utf-8")
    section5 = text.split("## 5. Stages", 1)[1].split("## 6. ", 1)[0]
    section6 = text.split("## 6. Sweep / coverage", 1)[1].split("## 7. ", 1)[0]
    assert "mode, degraded, progress)" in section5 and "ctx.tick(stage, done, total)" in section5
    assert "progress=None" in section6 and "ctx.tick" in section6
