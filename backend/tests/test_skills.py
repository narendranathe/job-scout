"""Tests for dictionary-based skill extraction (config/skills.toml, search/skills.py)."""
import os
import re
import shutil

import pytest

from search.skills import extract_skills, load_skills, tokenize
from search.taxonomy import load_taxonomy
from storage.profile_manager import SKILL_PATTERNS

SHIPPED = os.path.join(os.path.dirname(__file__), "..", "config", "skills.toml")


def _ids(text, **kw):
    return {sid for sid, _ in extract_skills(text, **kw)}


def test_tokenize_keeps_symbols_and_strips_trailing_punctuation():
    assert tokenize("C++, CI/CD and Node.js. Scikit-learn-") == ["c++", "ci/cd", "and", "node.js", "scikit-learn"]
    assert tokenize("") == []


def test_extracts_multiword_and_symbol_skills():
    found = _ids("We use C++, CI/CD, scikit-learn, Apache Spark and Node.js daily.")
    assert {"c++", "ci/cd", "scikit-learn", "spark", "node.js"} <= found


def test_no_substring_false_positives():
    found = _ids("Experience with NoSQL and JavaScript, plus digital marketing")
    assert "sql" not in found
    assert "java" not in found
    assert "git" not in found
    assert "javascript" in found


def test_go_requires_context():
    assert "go" not in _ids("Ready to go the extra mile. Go ahead and apply.")
    assert "go" in _ids("Backend services written in Go and Python")
    assert "go" in _ids("Experience with golang")
    assert "go" not in _ids("we go fast, with python")  # lowercase go is a verb


def test_r_requires_context():
    assert "r" not in _ids("Plan R for the team")
    assert "r" in _ids("Statistics with R and Python")
    assert "r" in _ids("R, Python, SQL")


def test_required_and_preferred_sections():
    text = (
        "About the role\n"
        "We use Docker in our stack.\n"
        "Requirements:\n"
        "- 5 years of Python\n"
        "- Strong SQL\n"
        "Nice to have\n"
        "- Kafka\n"
        "- Airflow\n"
        "Benefits:\n"
        "Free Terraform lessons.\n"
    )
    kinds = dict(extract_skills(text))
    assert kinds["python"] == "required"
    assert kinds["sql"] == "required"
    assert kinds["kafka"] == "preferred"
    assert kinds["airflow"] == "preferred"
    assert kinds["docker"] == "other"
    assert kinds["terraform"] == "other"
    flat = dict(extract_skills(text, sections=False))
    assert set(flat.values()) == {"other"}


def test_strongest_kind_wins():
    text = "Preferred qualifications:\n- Python\nMinimum qualifications:\n- Python and Java\nPython is great."
    result = extract_skills(text)
    assert result.count(("python", "required")) == 1
    assert len([r for r in result if r[0] == "python"]) == 1
    assert dict(result)["java"] == "required"
    inline = dict(extract_skills("Bonus: Kafka and Python.\nWe also run Python in production.\n"))
    assert inline["python"] == "preferred"
    assert inline["kafka"] == "preferred"


def _covered(index, name):
    name = name.lower()
    for sid, skill in index.skills.items():
        if sid == name or name in {a.lower() for a in skill.aliases} or skill.label.lower() == name:
            return True
    return False


def test_every_skill_patterns_key_is_covered():
    index = load_skills()
    missing = [k for k in SKILL_PATTERNS if not _covered(index, k)]
    assert not missing
    assert len(index.skills) >= 150
    # The legacy regex alternatives resolve to the same skill.
    assert "spark" in _ids("PySpark jobs")
    assert "powerbi" in _ids("Power BI dashboards")
    assert "kubernetes" in _ids("k8s clusters")
    assert "postgresql" in _ids("Postgres tuning")
    assert "gcp" in _ids("Google Cloud")


def test_profile_skills_are_covered():
    from config.profile import PROFILE, RARE_SKILLS_WATCH

    index = load_skills()
    names = set(PROFILE["core_skills"]) | set(PROFILE["secondary_skills"]) | set(RARE_SKILLS_WATCH)
    missing = sorted(n for n in names if not _covered(index, n))
    assert not missing


def test_every_taxonomy_typical_skill_is_defined():
    index = load_skills()
    tax = load_taxonomy()
    for fam in tax.families.values():
        for skill in fam.typical_skills:
            assert skill in index.skills, (fam.id, skill)


def test_ambiguous_names_have_context():
    index = load_skills()
    for sid in ("go", "r", "c", "ray", "spark", "rust", "swift", "dart"):
        assert index.skills[sid].require_context, sid


POSTING = (
    "Senior Data Engineer\n"
    "About the role\n"
    + "We build streaming pipelines in Python, SQL and Kafka on AWS with Spark and Airflow. " * 8
    + "\nRequirements:\n"
    + "- Experience with Go, Terraform, Docker, Kubernetes, CI/CD and PostgreSQL.\n" * 10
    + "Nice to have:\n"
    + "- Rust, R, Snowflake, dbt and a sense of humour about nosql databases.\n" * 10
    + "We value people who go the extra mile. " * 25
)


def test_extraction_is_dictionary_lookup(tmp_path, monkeypatch):
    assert len(POSTING) > 3000
    plain = tmp_path / "plain.toml"
    bigger = tmp_path / "bigger.toml"
    shutil.copy(SHIPPED, plain)
    extra = ["\n"]
    for i in range(200):
        extra.append(
            '[[skill]]\nid = "synthetic%03d"\nlabel = "Synthetic %03d"\naliases = ["synth tool %03d"]\n'
            "case_sensitive = false\nrequire_context = []\n\n" % (i, i, i)
        )
    with open(SHIPPED, encoding="utf-8") as fh:
        base = fh.read()
    bigger.write_text(base + "".join(extra), encoding="utf-8")

    calls = {"n": 0}
    originals = {name: getattr(re, name) for name in ("compile", "search", "match", "finditer", "findall")}

    def counting(name):
        def wrapper(*args, **kwargs):
            calls["n"] += 1
            return originals[name](*args, **kwargs)
        return wrapper

    for name in originals:
        monkeypatch.setattr(re, name, counting(name))

    calls["n"] = 0
    small_index = load_skills(str(plain))
    small_load = calls["n"]
    calls["n"] = 0
    big_index = load_skills(str(bigger))
    big_load = calls["n"]
    assert small_load == big_load
    assert len(big_index.skills) == len(small_index.skills) + 200

    calls["n"] = 0
    small = extract_skills(POSTING, index=small_index)
    small_calls = calls["n"]
    calls["n"] = 0
    big = extract_skills(POSTING, index=big_index)
    big_calls = calls["n"]
    assert small_calls == big_calls
    assert small == big
    assert ("nosql", "other") not in small
    assert "sql" in dict(small)
    monkeypatch.undo()
    assert extract_skills("synth tool 007 and Python", index=big_index)[0] == ("synthetic007", "other")


def test_hyphen_and_slash_names_match():
    assert "a/b testing" in dict(extract_skills("Experience running A/B testing"))
    assert "financial reporting" in dict(extract_skills("month-end close process"))


def test_unambiguous_names_need_no_context():
    for text, sid in [("Experience with PyTorch", "pytorch"), ("Proficient in Excel", "excel"), ("Strong .NET experience", "dotnet")]:
        assert sid in dict(extract_skills(text)), text


def test_nice_to_have_with_hyphens_is_preferred():
    kinds = dict(extract_skills("What you'll need\nPython\n\nNice-to-have\nKafka"))
    assert kinds["python"] == "required"
    assert kinds["kafka"] == "preferred"
    assert dict(extract_skills("Nice-to-haves:\n- Kafka"))["kafka"] == "preferred"
