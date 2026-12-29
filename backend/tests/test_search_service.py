"""Query-only search: retrieval, filters, dedupe, scoring and the sample corpus."""
import json
import os
from datetime import date, timedelta

import pytest

from search.models import COMPONENT_KEYS, SearchRequest, Weights
from search.sample import load_sample_corpus
from search.service import corpus_info, rescore, search
from search.taxonomy import classify, load_taxonomy, normalise_title
from storage.db import upsert_job

TODAY = date(2026, 1, 15)
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "search_response.json")

CAP_NOTE = "showing the top 400 candidates; add filters to narrow the search"
NO_FTS_NOTE = "no postings match these words; showing field matches only"


def metadata_note(count):
    return (
        "%d of these postings have no description text yet (the synced corpus carries "
        "metadata only); run `python backend/cli.py scrape --company <name>` to fetch "
        "them locally" % count
    )


def _stamp(age_days):
    return (TODAY - timedelta(days=age_days)).isoformat() + "T12:00:00+00:00"


def _classify_into_job_family(conn, external_id):
    """Fill job_family for one posting from its title and department."""
    row = conn.execute(
        "SELECT id, title, department FROM jobs WHERE external_id = ?", (external_id,)
    ).fetchone()
    for family, weight in classify(row["title"], row["department"], load_taxonomy()):
        conn.execute(
            "INSERT OR REPLACE INTO job_family (job_id, family, weight) VALUES (?, ?, ?)",
            (row["id"], family, weight),
        )


@pytest.fixture
def add(db_conn):
    counter = iter(range(1, 100000))

    def _add(title, company="Acme", description="General duties.", location="Berlin",
             department="", remote=False, age_days=5, seniority=None, classified=True,
             external_id=None):
        external_id = external_id or "x-%d" % next(counter)
        upsert_job(db_conn, {
            "external_id": external_id, "title": title, "company": company,
            "description": description, "location": location,
            "department": department, "is_remote": remote,
        })
        db_conn.execute(
            "UPDATE jobs SET norm_title = ?, ats_published_at = ?, first_seen_at = ?, "
            "last_seen_at = ?, seniority = ? WHERE external_id = ?",
            (normalise_title(title), _stamp(age_days), _stamp(age_days), _stamp(0),
             seniority, external_id),
        )
        if classified:
            _classify_into_job_family(db_conn, external_id)
        return external_id

    return _add


def run(conn, text="", **kwargs):
    kwargs.setdefault("limit", 100)
    return search(conn, SearchRequest(text=text, **kwargs), today=TODAY)


def ids(response):
    return [r.job.external_id for r in response.results]


def test_query_ranks_title_matches_above_description_matches(db_conn, add):
    body = add("Office Coordinator", description="You will support the kafka team.")
    title = add("Kafka Operator", description="You will support the platform team.")
    response = run(db_conn, "kafka")
    assert ids(response) == [title, body]
    assert response.results[0].components["lex"] == 1.0
    assert 0 < response.results[1].components["lex"] < 1.0


def test_family_union_surfaces_titles_without_query_term(db_conn, add):
    hit = add("Quant Associate")
    family_only = add("Desk Associate", department="Quantitative Research")
    add("Office Coordinator")
    response = run(db_conn, "quant")
    assert ids(response) == [hit, family_only]
    assert response.results[1].components["lex"] == 0
    assert response.results[1].components["domain"] == 1.0
    assert response.query.families == ["quant_research", "quant_development"]
    assert "quantitative researcher" in response.query.expanded_terms


def test_domain_scores_family_related_and_other(db_conn, add):
    exact = add("Data Engineer")
    related = add("Data Scientist", description="Works beside the data engineer group.")
    other = add("Office Coordinator", description="Books travel for each data engineer.")
    domain = {r.job.external_id: r.components["domain"]
              for r in run(db_conn, "data engineer").results}
    assert domain == {exact: 1.0, related: 0.5, other: 0.0}


def test_filters_location_remote_posted_within(db_conn, add):
    london = add("Data Engineer", location="London, UK", age_days=2)
    remote = add("Data Engineer II", location="Remote, US", remote=True, age_days=10)
    old = add("Data Engineer III", location="London, UK", age_days=40)
    assert set(ids(run(db_conn, "data engineer"))) == {london, remote, old}
    assert set(ids(run(db_conn, "data engineer", location="LONDON"))) == {london, old}
    assert ids(run(db_conn, "data engineer", remote=True)) == [remote]
    assert set(ids(run(db_conn, "data engineer", remote=False))) == {london, old}
    assert set(ids(run(db_conn, "data engineer", posted_within_days=10))) == {london, remote}


def test_location_filter_finds_rows_outside_fts_top_200(db_conn, add):
    for i in range(300):
        add("Data Engineer %d" % i, description="data engineer pipelines", location="Berlin")
    wanted = {
        add("Office Coordinator %d" % i, description="Helps the data engineer group.",
            location="London")
        for i in range(5)
    }
    assert set(ids(run(db_conn, "data engineer", location="London"))) == wanted


def test_family_candidates_respect_filters(db_conn, add):
    keep = add("Desk Associate", department="Quantitative Research", location="London")
    add("Desk Partner", department="Quantitative Research", location="Berlin")
    add("Desk Analyst II", department="Quantitative Research", location="London", age_days=60)
    response = run(db_conn, "quant", location="London", posted_within_days=30)
    assert ids(response) == [keep]


def test_location_like_wildcards_are_escaped(db_conn, add):
    literal = add("Data Engineer", location="100%_! Zone")
    add("Data Engineer II", location="1000 Main Zone")
    add("Data Engineer III", location="Berlin")
    for needle in ("100%_", "%", "_", "!"):
        assert ids(run(db_conn, "data engineer", location=needle)) == [literal], needle


def test_seniority_range_filter(db_conn, add):
    junior = add("Data Engineer I", seniority=1)
    senior = add("Data Engineer II", seniority=3)
    principal = add("Data Engineer III", seniority=5)
    assert ids(run(db_conn, "data engineer", seniority_min=2, seniority_max=4)) == [senior]
    assert set(ids(run(db_conn, "data engineer", seniority_max=3))) == {junior, senior}
    assert set(ids(run(db_conn, "data engineer", seniority_min=3))) == {senior, principal}


def test_company_include_exclude(db_conn, add):
    a = add("Data Engineer", company="Alpha")
    b = add("Data Engineer", company="Beta")
    c = add("Data Engineer", company="Gamma")
    assert set(ids(run(db_conn, "data engineer", companies=["Alpha", "Beta"]))) == {a, b}
    assert set(ids(run(db_conn, "data engineer", exclude_companies=["Beta"]))) == {a, c}


def test_closed_excluded_unless_include_closed(db_conn, add):
    open_id = add("Data Engineer", company="Alpha")
    closed = add("Data Engineer", company="Beta")
    db_conn.execute(
        "UPDATE jobs SET is_active = 0, closed_at = ? WHERE external_id = ?",
        (_stamp(1), closed),
    )
    assert ids(run(db_conn, "data engineer")) == [open_id]
    response = run(db_conn, "data engineer", include_closed=True)
    assert set(ids(response)) == {open_id, closed}
    closed_at = {r.job.external_id: r.job.closed_at for r in response.results}
    assert closed_at == {open_id: None, closed: _stamp(1)}


def test_hidden_job_and_company_excluded(db_conn, add):
    keep = add("Data Engineer", company="Alpha")
    hidden_job = add("Data Engineer", company="Beta")
    hidden_company = add("Data Engineer", company="Gamma")
    for kind, target in (("job", hidden_job), ("company", "Gamma")):
        db_conn.execute(
            "INSERT INTO user_feedback (user_id, action, target_kind, target, created_at) "
            "VALUES ('legacy', 'hide', ?, ?, ?)",
            (kind, target, _stamp(0)),
        )
    assert ids(run(db_conn, "data engineer")) == [keep]
    other = search(db_conn, SearchRequest(text="data engineer"), "someone-else", today=TODAY)
    assert set(ids(other)) == {keep, hidden_job, hidden_company}


def test_duplicates_grouped_with_count(db_conn, add):
    for city in ("Berlin", "Paris", "Madrid"):
        add("Data Engineer", description="Same text for every city.", location=city)
    add("Data Engineer", description="A different team entirely.", location="Berlin")
    response = run(db_conn, "data engineer")
    assert sorted(r.job.duplicates for r in response.results) == [0, 2]
    assert response.total_candidates == 2


def test_rows_without_description_hash_dedupe_by_location(db_conn, add):
    for city in ("Berlin", "Paris", "Madrid"):
        add("Data Engineer", description="", location=city)
    db_conn.execute("UPDATE jobs SET description_hash = NULL")
    response = run(db_conn, "data engineer")
    assert [r.job.duplicates for r in response.results] == [0, 0, 0]

    add("Data Engineer", description="", location="Berlin")
    db_conn.execute("UPDATE jobs SET description_hash = NULL")
    response = run(db_conn, "data engineer")
    assert sorted(r.job.duplicates for r in response.results) == [0, 0, 1]


def test_score_equals_weighted_components(db_conn, add):
    add("Data Engineer", age_days=1)
    add("Analytics Engineer", description="Partner to every data engineer.", age_days=30)
    add("Office Coordinator", description="data engineer onboarding", age_days=90)
    for text in ("data engineer", ""):
        response = run(db_conn, text)
        assert response.results
        for result in response.results:
            total = sum(w * result.components[k] for k, w in response.weights.items())
            assert abs(result.score - total) < 1e-9
        scores = [r.score for r in response.results]
        assert scores == sorted(scores, reverse=True)


def test_weights_reported_are_applied_weights(db_conn, add):
    add("Data Engineer", age_days=21)
    response = run(db_conn, "data engineer")
    result = response.results[0]
    assert set(result.components) == set(COMPONENT_KEYS)
    for name in ("skill_cov", "title_fit", "sem", "company"):
        assert result.components[name] is None
    assert result.components["freshness"] == pytest.approx(0.5)
    assert response.weights == Weights.query_only().applied(result.components)
    assert set(response.weights) == {"lex", "domain", "freshness"}
    assert sum(response.weights.values()) == pytest.approx(1.0)
    assert response.profile_used is False


def test_snippet_comes_from_description(db_conn, add):
    filler = "We value careful work and clear notes. " * 10
    hit = add("Office Coordinator", description=filler + "You will run kafka clusters. " + filler)
    family_only = add("Desk Associate", department="Quantitative Research",
                      description="Start of the text. " + "more words " * 40)
    snippet = run(db_conn, "kafka").results[0].job.snippet
    assert "kafka" in snippet
    assert " ... " in snippet or snippet.startswith("... ") or snippet.endswith(" ...")
    assert len(snippet) < 200
    response = run(db_conn, "quant")
    assert ids(response) == [family_only]
    assert response.results[0].job.snippet == ("Start of the text. " + "more words " * 40)[:200]
    assert hit not in ids(response)


def test_empty_description_rows_add_metadata_only_note(db_conn, add):
    add("Data Engineer", company="Alpha", description="")
    add("Data Engineer", company="Beta", description="")
    add("Data Engineer", company="Gamma", description="Build pipelines.")
    response = run(db_conn, "data engineer")
    empty = [r for r in response.results if r.job.company != "Gamma"]
    assert [r.job.snippet for r in empty] == ["", ""]
    assert metadata_note(2) in response.notes

    full = run(db_conn, "data engineer", companies=["Gamma"])
    assert not any("no description text" in n for n in full.notes)

    # The count covers only the page that is returned.
    page = run(db_conn, "data engineer", limit=1)
    expected = [metadata_note(1)] if page.results[0].job.company != "Gamma" else []
    assert page.notes == expected


def test_common_term_ordering_follows_term_frequency(db_conn, add):
    counts = {}
    for i in range(50):
        times = 0 if i % 5 == 0 else 1 + i % 4
        text = " ".join(["ai"] * times + ["work"] * (20 - times))
        counts[add("Office Coordinator %d" % i, description=text)] = times
    response = run(db_conn, "ai")
    assert len(response.results) == 40
    ordered = [counts[x] for x in ids(response)]
    assert ordered == sorted(ordered, reverse=True)
    lex = [r.components["lex"] for r in response.results]
    assert lex[0] == 1.0 and lex[-1] < 1.0


def test_no_fts_rows_adds_field_matches_note(db_conn, add):
    wanted = add("Desk Associate", classified=False)
    add("Office Coordinator", classified=False)
    db_conn.execute(
        "INSERT INTO job_family (job_id, family, weight) "
        "SELECT id, 'quant_research', 1.0 FROM jobs WHERE external_id = ?",
        (wanted,),
    )
    response = run(db_conn, "quant")
    assert ids(response) == [wanted]
    assert response.results[0].components["lex"] == 0
    assert NO_FTS_NOTE in response.notes

    add("Quant Associate")
    assert NO_FTS_NOTE not in run(db_conn, "quant").notes


def test_candidate_cap_note(db_conn, add):
    for i in range(205):
        add("Office Coordinator %d" % i, description="quant support", classified=False)
    for i in range(205):
        add("Desk Associate %d" % i, department="Quantitative Research")
    response = run(db_conn, "quant")
    assert CAP_NOTE in response.notes
    assert response.total_candidates == 400
    assert CAP_NOTE not in run(db_conn, "quant", companies=["Nobody"]).notes


def test_bad_fts_inputs_never_raise(db_conn, add):
    add("Data Engineer", description="c++ and AI/ML in the US, remote")
    for text in ("AI/ML", "c++", "Remote: US", '"', "NEAR(", "title:x", "***", ""):
        run(db_conn, text)
        run(db_conn, text, location="100%_")
    assert ids(run(db_conn, "c++"))


def test_empty_query_browse_mode_note(db_conn, add):
    old = add("Data Engineer", age_days=30)
    new = add("Office Coordinator", age_days=1)
    add("Recruiter", location="Paris", age_days=0)
    response = run(db_conn, "   ", location="Berlin")
    assert ids(response) == [new, old]
    assert response.weights == {"freshness": 1.0}
    assert response.results[0].components["lex"] is None
    assert response.results[0].components["domain"] is None
    assert response.notes == ["no search words; showing the most recent postings"]
    assert response.total_candidates == 2


def test_pagination_limit_offset(db_conn, add):
    for i in range(7):
        add("Data Engineer %d" % i, age_days=i)
    everything = ids(run(db_conn, "data engineer"))
    assert len(everything) == 7
    first = run(db_conn, "data engineer", limit=3)
    second = run(db_conn, "data engineer", limit=3, offset=3)
    last = run(db_conn, "data engineer", limit=3, offset=6)
    assert ids(first) + ids(second) + ids(last) == everything
    assert first.total_candidates == second.total_candidates == 7


def _assert_same_keys(actual, expected, path):
    if isinstance(expected, dict) and actual is not None:
        assert set(actual) == set(expected), path
        for key in expected:
            _assert_same_keys(actual[key], expected[key], path + "." + key)
    elif isinstance(expected, list) and actual:
        for item in actual:
            _assert_same_keys(item, expected[0], path + "[]")


def test_response_keys_match_contract_fixture(db_conn, add):
    add("Data Engineer")
    with open(FIXTURE, encoding="utf-8") as fh:
        expected = json.load(fh)
    actual = run(db_conn, "data engineer").to_dict()
    assert actual["results"]
    # weights is a map that holds only the components present in this response.
    assert set(actual.pop("weights")) <= set(expected.pop("weights"))
    _assert_same_keys(actual, expected, "response")
    assert actual["companies"] == [] and actual["watchlist"] == []
    assert actual["results"][0]["job"]["families"] == ["data_engineering"]


def test_rescore_without_profile_sets_zero_on_pending_rows(db_conn, add):
    pending = add("Data Engineer")
    scored = add("Office Coordinator")
    db_conn.execute("UPDATE jobs SET relevance_score = 0.7, matched_skills = '[\"sql\"]' "
                    "WHERE external_id = ?", (scored,))

    def scores():
        rows = db_conn.execute("SELECT external_id, relevance_score, matched_skills FROM jobs")
        return {r[0]: (r[1], r[2]) for r in rows}

    assert rescore(db_conn) == 1
    assert scores() == {pending: (0, "[]"), scored: (0.7, '["sql"]')}
    assert rescore(db_conn, only_pending=False) == 2
    assert scores() == {pending: (0, "[]"), scored: (0, "[]")}


def test_corpus_info_reads_meta_and_counts(db_conn, add):
    add("Data Engineer", company="Alpha")
    add("Recruiter", company="Alpha")
    info = corpus_info(db_conn)
    assert (info.source, info.generated_at, info.sample) == ("local", None, False)
    assert (info.postings_active, info.companies) == (2, 1)
    db_conn.execute("INSERT INTO meta VALUES ('corpus_source', 'sync')")
    db_conn.execute("INSERT INTO meta VALUES ('corpus_generated_at', '2026-01-14T00:00:00Z')")
    info = corpus_info(db_conn)
    assert (info.source, info.generated_at) == ("sync", "2026-01-14T00:00:00Z")


def test_load_sample_corpus_uses_relative_dates_and_marks_source(db_conn):
    inserted = load_sample_corpus(db_conn, today=TODAY)
    with open(os.path.join(os.path.dirname(__file__), "..", "config", "sample_corpus.json"),
              encoding="utf-8") as fh:
        data = json.load(fh)
    assert inserted == len(data["postings"])
    posting = next(p for p in data["postings"] if p["age_days"] > 0)
    row = db_conn.execute(
        "SELECT * FROM jobs WHERE external_id = ?", (posting["external_id"],)
    ).fetchone()
    expected = (TODAY - timedelta(days=posting["age_days"])).isoformat()
    assert row["first_seen_at"] == row["ats_published_at"]
    assert row["first_seen_at"].startswith(expected + "T")
    assert row["last_seen_at"].startswith(TODAY.isoformat() + "T")
    assert row["norm_title"] == normalise_title(posting["title"])
    daily = db_conn.execute("SELECT COUNT(*) FROM company_daily").fetchone()[0]
    assert daily == len(data["company_daily"])
    info = corpus_info(db_conn)
    assert info.source == "sample" and info.sample
    assert info.postings_active == len(data["postings"])
    assert load_sample_corpus(db_conn, today=TODAY) == 0


def test_reloading_sample_corpus_on_a_later_day_moves_company_history(db_conn):
    def history():
        rows = db_conn.execute("SELECT * FROM company_daily ORDER BY company, day")
        return [dict(row) for row in rows]

    load_sample_corpus(db_conn, today=TODAY)
    first = history()
    db_conn.execute("INSERT INTO company_daily (company, day, ats, fetch_status) "
                    "VALUES ('Acme', ?, 'lever', 'ok')", (TODAY.isoformat(),))
    for later in (1, 2, 3):
        load_sample_corpus(db_conn, today=TODAY + timedelta(days=later))

    rows = history()
    assert [row for row in rows if row["company"] == "Acme"]
    moved = [dict(row, day=(date.fromisoformat(row["day"]) + timedelta(days=3)).isoformat())
             for row in first]
    assert [row for row in rows if row["company"] != "Acme"] == moved


def test_sample_corpus_shape():
    with open(os.path.join(os.path.dirname(__file__), "..", "config", "sample_corpus.json"),
              encoding="utf-8") as fh:
        data = json.load(fh)
    assert (data["format"], data["version"]) == ("jobscout-sample", 1)
    postings = data["postings"]
    assert 140 <= len(postings) <= 170
    assert len({p["external_id"] for p in postings}) == len(postings)
    assert 14 <= len({p["company"] for p in postings}) <= 17
    taxonomy = load_taxonomy()
    families = {f for p in postings
                for f, _ in classify(p["title"], p["department"], taxonomy)}
    assert len(families) >= 12
    for posting in postings:
        text = posting["description"]
        assert 300 <= len(text) <= 1500, posting["external_id"]
        assert "Requirements" in text and "Nice to have" in text, posting["external_id"]
    for meta in data["company_meta"].values():
        assert set(meta) == {"categories"}
        assert set(meta["categories"]) <= set(taxonomy.families)


def test_sample_query_ai_surfaces_lab_research_role(db_conn):
    load_sample_corpus(db_conn, today=TODAY)
    for row in db_conn.execute("SELECT external_id FROM jobs").fetchall():
        _classify_into_job_family(db_conn, row[0])
    response = run(db_conn, "AI", limit=10)
    assert "Research Engineer, Pretraining" in [r.job.title for r in response.results]


def test_sample_has_curated_zero_match_ai_company():
    with open(os.path.join(os.path.dirname(__file__), "..", "config", "sample_corpus.json"),
              encoding="utf-8") as fh:
        data = json.load(fh)
    taxonomy = load_taxonomy()
    ai = {"ai_research", "ai_engineering"}
    ai_companies = [name for name, meta in data["company_meta"].items()
                    if ai & set(meta["categories"])]
    without_match = []
    for name in ai_companies:
        rows = [p for p in data["postings"] if p["company"] == name]
        families = {f for p in rows
                    for f, _ in classify(p["title"], p["department"], taxonomy)}
        if not ai & families:
            without_match.append(len(rows))
    assert any(n > 0 for n in without_match)
    assert 0 in without_match
    tracked = {row["company"] for row in data["company_daily"]}
    assert any(name in tracked for name in ai_companies)


def test_note_when_one_source_is_cut_off(db_conn, add):
    for i in range(205):
        add("Kafka Operator %d" % i, classified=False)
    response = run(db_conn, "kafka")
    assert response.total_candidates == 200
    assert "some matching postings are left out; add filters to narrow the search" in response.notes


def test_no_cut_note_at_exactly_the_source_limit(db_conn, add):
    for i in range(200):
        add("Kafka Operator %d" % i, classified=False)
    assert not any("left out" in note for note in run(db_conn, "kafka").notes)
