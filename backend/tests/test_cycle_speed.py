"""The shortcuts that keep a scrape cycle fast give the same results as the plain steps.

Each test holds the plain version of a step next to the one in use, then runs
both on many strings. The timing itself is measured by tools/bench_cycle.py,
which is run by hand; here it only has to keep working.
"""
import html
import json
import os
import random
import re
import subprocess
import sys

from config.profile import PROFILE
from core import relevance
from scrapers import utils

_BACKEND = os.path.join(os.path.dirname(__file__), "..")


def _random_texts(pieces: list[str], count: int, longest: int, seed: int):
    rng = random.Random(seed)
    for _ in range(count):
        yield "".join(rng.choices(pieces, k=rng.randrange(1, longest)))


# --- skill matching ------------------------------------------------------------

def _with_word_search(skill: str, text: str) -> bool:
    """Skill matching with the whole-word search after the substring test."""
    if skill in text:
        return True
    if " " in skill:
        return skill in text
    return bool(re.search(rf"\b{re.escape(skill)}\b", text))


def test_skill_matching_is_the_same_without_the_word_search():
    skills = [s.lower() for s in PROFILE["core_skills"] + PROFILE["secondary_skills"]]
    skills += ["r", "go", "c#", ".net", "a.b", "(x)", "s3*", ""]
    pieces = skills + [" ", "  ", "\n", ".", ",", "-", "+", "#", "/", "x", "s", "_", "é", "ſ"]
    for text in _random_texts(pieces, 400, 30, seed=1):
        for skill in skills:
            assert relevance._skill_match(skill, text) == _with_word_search(skill, text), (skill, text)


def test_a_skill_that_is_not_there_costs_no_pattern_search(monkeypatch):
    def no_search(*args, **kwargs):
        raise AssertionError("a pattern search was run to match a skill")

    with monkeypatch.context() as patched:
        patched.setattr(re, "search", no_search)
        missing = relevance._skill_match("kafka", "we use spark")
        inside = relevance._skill_match("aws", "our bylaws")
    assert missing is False
    assert inside is True  # still a match inside a longer word, as before


# --- descriptions --------------------------------------------------------------

def _every_step(raw: str | None, cap: int | None = 8000) -> str:
    """html_to_text with every substitution run on every text."""
    if not raw:
        return ""
    text = raw
    for _ in range(3):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        text = unescaped
    parser = utils._TextExtractor()
    parser.feed(text.replace("&", "&amp;"))
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    text = utils._EMAIL_RE.sub("[email]", text)
    return text if cap is None else text[:cap]


_PIECES = [
    "a", "b", "word", " ", "  ", "\t", "\n", "\r", "\xa0", "\x00", ".", ",", "-", "@",
    ".com", "me", "&", ";", "amp", "amp;", "lt;", "#39;", "&lt;", "&gt;", "&amp;",
    "&nbsp;", "&#64;", "&copy", "<", ">", "/", "!", "?", "=", '"', "'", "<p>", "</p>",
    "<li>", "</li>", "<br/>", "<script>", "</script>", "<!--", "-->", "<![CDATA[",
    "]]>", "<a href='x'>", "</",
]


def test_text_comes_out_the_same_when_every_substitution_is_run():
    # Short strings of a few pieces often lack what one of the substitutions looks for.
    spacing = ["a", "b", ".", " ", "  ", "\t", "\n", "@", "&", "\xa0"]
    for pieces, longest, seed in ((_PIECES, 40, 2), (spacing, 8, 3), (spacing, 30, 4)):
        for raw in _random_texts(pieces, 4000, longest, seed):
            assert utils.html_to_text(raw, cap=None) == _every_step(raw, cap=None), repr(raw)
            assert utils.html_to_text(raw, cap=20) == _every_step(raw, cap=20), repr(raw)


def test_clean_text_is_not_rewritten(monkeypatch):
    """Ingest cleans text the scraper already cleaned, so this is the usual case."""
    class _NoEmailSearch:
        def sub(self, *args, **kwargs):
            raise AssertionError("text without an @ was searched for addresses")

    def no_sub(*args, **kwargs):
        raise AssertionError("a substitution was run on text that needs none")

    with monkeypatch.context() as patched:
        patched.setattr(re, "sub", no_sub)
        patched.setattr(utils, "_EMAIL_RE", _NoEmailSearch())
        cleaned = utils.html_to_text("Data &amp; AI\n\n- Python and SQL.\n- Spark.", cap=None)
    assert cleaned == "Data & AI\n\n- Python and SQL.\n- Spark."


# --- the benchmark -------------------------------------------------------------

def test_the_benchmark_runs_and_gives_the_same_digests_twice(tmp_path):
    digests = []
    for n in (1, 2):
        out = tmp_path / f"digest{n}.json"
        subprocess.run(
            [sys.executable, os.path.join("tools", "bench_cycle.py"), "--postings", "60",
             "--companies", "6", "--cycles", "1", "--digest", str(out)],
            cwd=_BACKEND, check=True, capture_output=True, timeout=120,
        )
        digests.append(json.loads(out.read_text()))
    assert digests[0] == digests[1]
    first, again = digests[0]["first load"], digests[0]["unchanged 1"]
    assert first["database"]["jobs"][0] == again["database"]["jobs"][0] == 60
