"""03-A6 / R5: no candidate facts hard-coded in the stream-03 files, none logged."""

import logging
import re
from pathlib import Path

from direct import store

from .test_scoring_integration import sweep
from .test_scoring_support import FIXTURES, ollama_client

DIRECT = Path(__file__).resolve().parents[2] / "direct"
OWNED = [
    DIRECT / "stages" / "knockouts.py",
    DIRECT / "stages" / "semantic.py",
    DIRECT / "stages" / "rerank.py",
    *sorted((DIRECT / "scoring").glob("*.py")),
    DIRECT / "scoring" / "REASONS.md",
    *sorted(FIXTURES.glob("*")),
]

SALARY_LIKE = [
    re.compile(r"\$\s?\d"),
    re.compile(r"\b\d{1,3}[,_]\d{3}\b"),          # 120,000 / 120_000
    re.compile(r"\b\d{5,}\b"),                     # 5+ digit literal
    re.compile(r"\b\d+(?:\.\d+)?\s?[kK]\b"),       # 150k
]
VISA_WORDS = re.compile(
    r"\bvisa\b|\bh-?1b\b|\bf-?1\b|\bl-?1\b|\bopt\b|\bstem opt\b|green card|work permit|\bead\b|\bcpt\b|\btn status\b",
    re.I,
)


def test_owned_files_exist():
    assert len(OWNED) > 12 and all(p.exists() for p in OWNED)


def test_no_salary_figures_or_visa_words_in_owned_non_test_files():
    problems = []
    for path in OWNED:
        text = path.read_text("utf-8")
        for rx in SALARY_LIKE:
            for m in rx.finditer(text):
                problems.append(f"{path.name}: salary-like {m.group(0)!r}")
        for m in VISA_WORDS.finditer(text):
            problems.append(f"{path.name}: visa word {m.group(0)!r}")
    assert problems == []


def test_no_candidate_local_file_is_read_by_the_scoring_code():
    for path in OWNED:
        if path.suffix == ".py":
            assert "candidate.local" not in path.read_text("utf-8"), path


def test_a_full_sweep_logs_no_candidate_values(tmp_db, fake_client, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    client, _ = ollama_client(tmp_path, __import__("direct.testing", fromlist=["error_reply"]).error_reply())
    sweep(tmp_db, fake_client, ollama_client=client)
    logged = caplog.text.lower()
    for needle in ("fakeskill", "unable to sponsor", "fake clearance", "synthetic test profile", "fake-rerank"):
        assert needle not in logged
    # and the stored reasons never carry configuration lists or the profile text
    for row in store.list_roles(tmp_db, limit=100):
        blob = str(row["reasons"]).lower()
        assert "synthetic test profile" not in blob and "fake-rerank" not in blob
