"""Tests for turning user text into a safe FTS5 MATCH expression (search/query.py)."""
import random
import sqlite3

import pytest

from search.query import QueryPlan, build_match_query, expand
from search.taxonomy import load_taxonomy

TABLE_SQL = (
    "CREATE VIRTUAL TABLE t USING fts5(title, company, department, location, description, "
    "tokenize = \"porter unicode61 remove_diacritics 2 tokenchars '+#'\")"
)


@pytest.fixture(scope="module")
def tax():
    return load_taxonomy()


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.execute(TABLE_SQL)
    rows = [
        ("Research Engineer, Pretraining", "Lab", "Research", "Remote US", "train models"),
        ("Senior Data Engineer", "Co", "Data", "New York", "pipelines in python"),
        ("C++ Developer", "Fin", "Trading", "Chicago", "low latency c++ and c#"),
        ("Member of Technical Staff", "Lab", "Eng", "SF", "node.js .NET services"),
        ("Product Designer", "Co", "Design", "Remote", "figma"),
    ]
    c.executemany("INSERT INTO t(title, company, department, location, description) VALUES (?,?,?,?,?)", rows)
    yield c
    c.close()


def _titles(conn, match):
    return sorted(r[0] for r in conn.execute("SELECT title FROM t WHERE t MATCH ?", (match,)))


def _query(text, tax, title_only=False):
    return build_match_query(text, expand(text, tax), title_only=title_only)


def test_tokens_quoted_and_lowercased(tax):
    plan = expand("Senior Data Engineer", tax)
    assert plan.tokens == ["senior", "data", "engineer"]
    q = build_match_query("Senior Data Engineer", plan)
    assert q.endswith('OR ("senior" AND "data" AND "engineer")')
    assert q.startswith('{title} : ("senior" AND "data" AND "engineer") OR {title} : (')
    assert expand("the data of a engineer", tax).tokens == ["data", "engineer"]


def test_embedded_quotes_doubled():
    plan = QueryPlan(text="x", tokens=['a"b'], families=["f"], expanded_terms=[], title_phrases=['say "hi"'])
    q = build_match_query("x", plan)
    assert '"a""b"' in q
    assert '"say ""hi"""' in q


def test_user_column_filter_neutralised(tax, conn):
    q = _query("title: foo", tax)
    assert '"title"' in q and '"foo"' in q
    assert '{title} : ("title" AND "foo")' in q
    # A bare column filter would match on column names; quoted words only match content.
    assert _titles(conn, _query("company: Lab", tax)) == []
    assert "title :" not in q.replace("{title} :", "")


def test_operators_neutralised(tax):
    q = _query("python NOT java NEAR sql* ^x -y", tax)
    assert " NOT " not in q and " NEAR" not in q and "*" not in q and "^" not in q
    assert '"python" AND "java"' in q
    assert '"sql"' in q and '"x"' in q and '"y"' in q


def test_ai_query_includes_family_phrases(tax):
    q = _query("AI", tax)
    assert '"research engineer"' in q
    assert '"member of technical staff"' in q


def test_title_only_variant(tax):
    full = _query("data engineer", tax)
    title = _query("data engineer", tax, title_only=True)
    assert full.endswith('OR ("data" AND "engineer")')
    assert not title.endswith('OR ("data" AND "engineer")')
    assert full.startswith(title)
    assert title.startswith('{title} : ("data" AND "engineer")')


def test_empty_input_returns_empty_string(tax):
    for text in ("", "   ", "the of and", "!!! ??? ---", "()"):
        assert _query(text, tax) == ""


@pytest.mark.parametrize(
    "text",
    ["AI/ML", "c++", "Remote: US", "C#", ".NET", "node.js", "senior-staff", "(intern)", '"quoted"', "data engineer"],
)
def test_realistic_inputs_execute(text, tax, conn):
    q = _query(text, tax)
    assert q
    conn.execute("SELECT title FROM t WHERE t MATCH ?", (q,)).fetchall()


def test_realistic_inputs_find_rows(tax, conn):
    assert "C++ Developer" in _titles(conn, _query("c++", tax))
    assert "Research Engineer, Pretraining" in _titles(conn, _query("AI", tax))
    assert "Member of Technical Staff" in _titles(conn, _query("AI", tax))
    assert "Senior Data Engineer" in _titles(conn, _query("data engineer", tax))


def test_fuzz_never_raises_operational_error(tax, conn):
    rng = random.Random(0)
    alphabet = list('abcxyz019 "\':(){}[]*^-+#.,;/\\|<>=!?@&%$~`_\t\n') + ["\u00e9", "\u00fc", "\u4e2d", "\u0416", "\u00df"]
    words = ["AND", "OR", "NOT", "NEAR", "NEAR/3", "title", "AI", "c++", "data", "engineer"]
    for _ in range(2000):
        n = rng.randint(0, 12)
        parts = []
        for _ in range(n):
            if rng.random() < 0.25:
                parts.append(rng.choice(words))
            else:
                parts.append("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 6))))
        text = rng.choice([" ", "", ":", "("]).join(parts)
        q = _query(text, tax)
        for variant in (q, _query(text, tax, title_only=True)):
            if variant:
                try:
                    conn.execute("SELECT rowid FROM t WHERE t MATCH ?", (variant,)).fetchall()
                except sqlite3.OperationalError as exc:  # pragma: no cover
                    pytest.fail("MATCH failed for %r -> %r: %s" % (text, variant, exc))
