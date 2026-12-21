"""Tests for the career-field taxonomy (config/taxonomy.toml, search/taxonomy.py)."""
import pytest

from search.taxonomy import (
    classify,
    families_for_text,
    load_taxonomy,
    normalise_title,
    seniority,
)

REQUIRED_IDS = {
    "data_engineering", "data_science", "data_analytics", "analytics_engineering",
    "ml_engineering", "ml_infrastructure", "ai_research", "ai_engineering",
    "software_backend", "software_frontend", "software_fullstack", "mobile",
    "infrastructure_sre", "security", "quant_research", "quant_development",
    "product_management", "technical_program_management", "product_design",
    "ux_research", "solutions_engineering", "sales", "customer_success",
    "marketing", "recruiting", "finance_accounting", "legal", "people_operations",
}

OPAQUE_CODES = {"se", "sde", "ae", "da", "dq", "be", "pe", "as", "aiq", "sa", "pm", "ds", "de", "mle"}


@pytest.fixture(scope="module")
def tax():
    return load_taxonomy()


def test_taxonomy_loads_with_at_least_28_families(tax):
    assert tax.version == 1
    assert len(tax.families) >= 28


def test_family_ids_unique_and_related_ids_exist(tax):
    for fid, fam in tax.families.items():
        assert fid == fam.id
        for rel in fam.related:
            assert rel in tax.families, (fid, rel)
            assert rel != fid
    # Duplicate ids in a file are rejected by the loader.
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "dup.toml")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('version = 1\n[[family]]\nid = "a"\nlabel = "A"\n[[family]]\nid = "a"\nlabel = "B"\n')
        with pytest.raises(ValueError):
            load_taxonomy(path)
        bad = os.path.join(tmp, "rel.toml")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write('version = 1\n[[family]]\nid = "a"\nlabel = "A"\nrelated = ["zzz"]\n')
        with pytest.raises(ValueError):
            load_taxonomy(bad)


def test_required_family_ids_present(tax):
    assert REQUIRED_IDS <= set(tax.families)


def test_classify_data_engineer_title(tax):
    result = classify("Senior Data Engineer, Platform", "", tax)
    assert result[0] == ("data_engineering", 1.0)


def test_classify_research_engineer_is_ai_research(tax):
    result = dict(classify("Research Engineer, Pretraining", "", tax))
    assert result["ai_research"] == 1.0


def test_classify_member_of_technical_staff_is_ai_research(tax):
    result = dict(classify("Member of Technical Staff", "", tax))
    assert result["ai_research"] == 1.0


def test_classify_product_designer(tax):
    result = classify("Product Designer", "Design", tax)
    assert result[0][0] == "product_design"
    assert result[0][1] == 1.0


def test_classify_department_only_weight_half(tax):
    result = dict(classify("Wizard of Oz", "Legal", tax))
    assert result == {"legal": 0.5}
    assert classify("", "", tax) == []


def test_classify_returns_at_most_three(tax):
    result = classify("Staff Software Engineer, Machine Learning Platform Data Security", "Engineering", tax)
    assert len(result) <= 3
    weights = [w for _, w in result]
    assert weights == sorted(weights, reverse=True)
    ties = [(-w, fid) for fid, w in result]
    assert ties == sorted(ties)
    many = classify("data engineer data scientist data analyst product manager sales recruiter", "", tax)
    assert len(many) == 3


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Software Engineering Intern", 0),
        ("Junior Data Analyst", 1),
        ("Associate Product Manager", 1),
        ("New Grad Software Engineer", 1),
        ("Entry Level Accountant", 1),
        ("Data Engineer", 2),
        ("Member of Technical Staff", 2),
        ("Senior Data Engineer", 3),
        ("Sr. Backend Engineer", 3),
        ("Staff Machine Learning Engineer", 4),
        ("Lead Designer", 4),
        ("Principal Research Scientist", 5),
        ("Distinguished Engineer", 5),
    ],
)
def test_seniority_ladder(title, expected):
    level, _ = seniority(title)
    assert level == expected


def test_manager_titles_flagged():
    assert seniority("Engineering Manager") == (3, True)
    assert seniority("Senior Engineering Manager") == (3, True)
    assert seniority("Director of Data") == (5, True)
    assert seniority("Head of Product") == (5, True)
    assert seniority("VP, Engineering") == (5, True)
    assert seniority("Staff Engineer") == (4, False)
    assert seniority("Data Engineer") == (2, False)
    assert seniority("") == (None, False)


def test_normalise_title_drops_brackets_and_punctuation():
    assert normalise_title("Senior Data Engineer (Remote, US) [Contract]") == "senior data engineer"
    assert normalise_title("  C++ / C#  Developer - Tools ") == "c++ c# developer tools"
    assert normalise_title("R&amp;D Engineer") == "r d engineer"
    assert normalise_title("") == ""


def test_ai_alias_maps_to_ai_families(tax):
    assert set(families_for_text("AI", tax)) == {
        "ai_research", "ai_engineering", "ml_engineering", "ml_infrastructure",
    }
    # Taxonomy order is kept.
    order = list(tax.families)
    found = families_for_text("AI/ML", tax)
    assert found == sorted(found, key=order.index)
    assert "data_engineering" in families_for_text("data engineer", tax)
    assert families_for_text("zzzz qqqq", tax) == []


def test_opaque_filename_codes_not_used_as_aliases(tax):
    aliases = {a.lower() for fam in tax.families.values() for a in fam.query_aliases}
    assert not (aliases & OPAQUE_CODES)
    for allowed in ("ai", "ml", "quant", "sre", "swe"):
        assert allowed in aliases
