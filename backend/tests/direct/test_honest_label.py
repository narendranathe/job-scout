"""PRD #158 slice 4: ``python -m direct label`` - a resumable labelling loop (piped stdin, offline)."""

import io
import json
import logging
import os
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from direct import store
from direct.cli import main
from direct.models import NormalizedRole
from direct.scoring import labels

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
SECRET_JD = "SECRETVALUE123 internal description text that must not be shown unless asked. " * 3


def add(conn, n, *, verdict="PASS", company="ExampleCo", closed=False, score=0.7, hours=5, reasons=None):
    role = NormalizedRole(url=f"https://jobs.example.test/{company.lower()}/{n}", company=company,
                          title=f"Data Engineer {n}", location=f"Fakeville {n}", ats="examplehub", description=SECRET_JD)
    first = datetime.fromtimestamp(NOW.timestamp() - hours * 3600, tz=timezone.utc)
    store.upsert_role(conn, role, first, verdict=verdict, score=score, status="new",
                      reasons=reasons if reasons is not None else [
                          {"stage": "semantic", "rule": "SEM_PASS", "detail": "x", "cosine": 0.8, "embedder": "e"}])
    if closed:
        conn.execute("UPDATE roles SET closed_at = ? WHERE url = ?", ("2026-12-15T00:00:00Z", role.url))
    return role.url


@pytest.fixture
def path(tmp_path):
    return tmp_path / "labels.local.jsonl"


def session(conn, path, text, **kw):
    out = io.StringIO()
    kw.setdefault("now", NOW)
    result = labels.label_session(conn, path, io.StringIO(text), out, **kw)
    return result, out.getvalue()


# ------------------------------------------------------------------ storage


def test_append_load_last_wins_unset_and_corrupt_lines(path):
    labels.append_label(path, "u1", "keep", NOW)
    labels.append_label(path, "u2", "skip", NOW)
    labels.append_label(path, "u1", "maybe", NOW)
    labels.append_label(path, "u2", labels.UNSET, NOW)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("not json\n" + json.dumps({"url": "u3", "label": "bogus"}) + "\n\n")
    loaded = labels.load_labels(path)
    assert {u: r["label"] for u, r in loaded.items()} == {"u1": "maybe"}
    assert labels.load_labels(path.parent / "missing.jsonl") == {}


def test_labels_file_is_private_to_the_user(path):
    labels.append_label(path, "u1", "keep", NOW)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_invalid_label_is_rejected(path):
    with pytest.raises(ValueError):
        labels.append_label(path, "u1", "great", NOW)


def test_default_path_honours_the_env_and_the_gitignore_covers_the_default(monkeypatch, tmp_path):
    monkeypatch.setenv("DIRECT_LABELS_PATH", str(tmp_path / "x.jsonl"))
    assert labels.default_path() == tmp_path / "x.jsonl"
    monkeypatch.delenv("DIRECT_LABELS_PATH")
    default = labels.default_path()
    assert default.name == "labels.local.jsonl" and default.parent.name == "direct"
    repo = Path(__file__).resolve().parents[3]
    res = subprocess.run(["git", "check-ignore", "-q", str(default.relative_to(repo))], cwd=repo)
    assert res.returncode == 0, "the labels file must be gitignored"


# ------------------------------------------------------------------ selection


def test_selection_filters_and_is_deterministic(tmp_db, path):
    a = add(tmp_db, 1)
    b = add(tmp_db, 2, verdict="MAYBE")
    c = add(tmp_db, 3, company="OtherCo")
    add(tmp_db, 4, closed=True)
    d = add(tmp_db, 5, verdict="LOW")
    labels.append_label(path, d, "skip", NOW)
    allr = [r["url"] for r in labels.select_roles(tmp_db, path)]
    assert sorted(allr) == sorted([a, b, c])            # closed and already-labelled roles are left out
    assert allr == [r["url"] for r in labels.select_roles(tmp_db, path)]   # stable order
    assert {r["url"] for r in labels.select_roles(tmp_db, path, verdicts=["MAYBE"])} == {b}
    assert {r["url"] for r in labels.select_roles(tmp_db, path, company="OtherCo")} == {c}
    with_labelled = {r["url"] for r in labels.select_roles(tmp_db, path, unlabelled=False)}
    assert d in with_labelled and len(with_labelled) == 4
    assert len(labels.select_roles(tmp_db, path, limit=2)) == 2


def test_order_does_not_follow_score(tmp_db, path):
    for i in range(1, 9):
        add(tmp_db, i, score=i / 10)
    scores = [r["score"] for r in labels.select_roles(tmp_db, path)]
    assert scores != sorted(scores) and scores != sorted(scores, reverse=True)


# ------------------------------------------------------------------ the loop


def test_loop_records_keep_maybe_skip_from_piped_input(tmp_db, path):
    urls = [add(tmp_db, i) for i in (1, 2, 3)]
    order = [r["url"] for r in labels.select_roles(tmp_db, path)]
    result, out = session(tmp_db, path, "k\nmaybe\nSKIP\n")
    assert result.labelled == 3 and result.remaining == 0
    stored = labels.load_labels(path)
    assert [stored[u]["label"] for u in order] == ["keep", "maybe", "skip"]
    assert all(stored[u]["at"] == "2026-12-16T12:00:00Z" for u in urls)
    assert "labels: keep 1, maybe 1, skip 1" in out


def test_loop_shows_the_facts_but_not_description_or_score(tmp_db, path):
    add(tmp_db, 1, hours=30, reasons=[{"stage": "semantic", "rule": "SEM_PASS", "detail": "SECRETVALUE123 detail"},
                                      {"stage": "semantic", "rule": "SEM_TITLE_ONLY", "detail": ""}])
    _, out = session(tmp_db, path, "s\n")
    assert "Data Engineer 1" in out and "ExampleCo" in out and "Fakeville 1" in out
    assert "1d old" in out and "semantic.SEM_PASS" in out and "semantic.SEM_TITLE_ONLY" in out
    assert "SECRETVALUE123" not in out and "0.7" not in out and "PASS" not in out.replace("SEM_PASS", "")


def test_description_only_when_asked(tmp_db, path):
    add(tmp_db, 1)
    _, out = session(tmp_db, path, "d\nk\n")
    assert "SECRETVALUE123" in out


def test_quit_resume_and_undo(tmp_db, path):
    for i in range(1, 5):
        add(tmp_db, i)
    first, _ = session(tmp_db, path, "k\nq\n")
    assert first.labelled == 1 and first.remaining == 3
    second, out = session(tmp_db, path, "s\nu\nm\n")  # label, undo it (back to the same role), relabel
    assert "undone" in out and second.labelled == 1
    stored = labels.load_labels(path)
    assert sorted(r["label"] for r in stored.values()) == ["keep", "maybe"]    # the skip was undone, not kept
    third, _ = session(tmp_db, path, "k\nk\n")        # resumed: only the two unlabelled roles are offered
    assert third.labelled == 2 and third.remaining == 0 and len(labels.load_labels(path)) == 4


def test_undo_while_relabelling_restores_the_previous_label(tmp_db, path):
    url = add(tmp_db, 1)
    session(tmp_db, path, "k\n")
    session(tmp_db, path, "s\nu\nq\n", unlabelled=False)   # relabel keep -> skip, then undo
    assert labels.load_labels(path)[url]["label"] == "keep"


def test_undo_relabel_undo_leaves_the_role_unlabelled(tmp_db, path):
    url = add(tmp_db, 1)
    session(tmp_db, path, "k\nu\ns\nu\nq\n")     # keep, undo, skip, undo: nothing may be resurrected
    assert url not in labels.load_labels(path)


def test_undo_relabel_undo_restores_an_earlier_session_label(tmp_db, path):
    url = add(tmp_db, 1)
    session(tmp_db, path, "m\n")
    session(tmp_db, path, "k\nu\ns\nu\nq\n", unlabelled=False)
    assert labels.load_labels(path)[url]["label"] == "maybe"


def test_invalid_input_reprompts_and_eof_ends_cleanly(tmp_db, path):
    add(tmp_db, 1)
    add(tmp_db, 2)
    result, out = session(tmp_db, path, "zzz\n\nk\n")   # junk, blank, then a label, then EOF
    assert result.labelled == 1 and result.remaining == 1
    assert out.count("keep / maybe / skip") >= 2


def test_nothing_to_label(tmp_db, path):
    result, out = session(tmp_db, path, "")
    assert result.labelled == 0 and "nothing to label" in out


def test_nothing_is_logged(tmp_db, path, caplog):
    add(tmp_db, 1)
    with caplog.at_level(logging.DEBUG):
        session(tmp_db, path, "k\n")
    assert [r for r in caplog.records if "jobs.example.test" in r.getMessage() or "keep" in r.getMessage()] == []


# ------------------------------------------------------------------ CLI


def test_cli_label_reads_stdin(tmp_db, db_path, path, monkeypatch, capsys):
    add(tmp_db, 1)
    add(tmp_db, 2, verdict="LOW")
    monkeypatch.setattr(sys, "stdin", io.StringIO("k\n"))
    assert main(["--db", db_path, "label", "--labels", str(path), "--verdict", "PASS"]) == 0
    out = capsys.readouterr().out
    assert "Data Engineer 1" in out and "Data Engineer 2" not in out
    assert [r["label"] for r in labels.load_labels(path).values()] == ["keep"]


def test_cli_company_all_and_limit_flags(tmp_db, db_path, path, monkeypatch, capsys):
    u = add(tmp_db, 1, company="OtherCo")
    add(tmp_db, 2)
    labels.append_label(path, u, "skip", NOW)
    monkeypatch.setattr(sys, "stdin", io.StringIO("k\n"))
    assert main(["--db", db_path, "label", "--labels", str(path), "--company", "OtherCo", "--all", "--limit", "1"]) == 0
    assert "Data Engineer 1" in capsys.readouterr().out
    assert labels.load_labels(path)[u]["label"] == "keep"
