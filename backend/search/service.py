"""Server-side job search for a typed query.

Candidates come from two filtered queries, the full-text index and the recent
postings of the career fields the query points at. They are deduplicated and
ranked by lexical match, field match and freshness. Private companies
(core/private.py) are left out unless the caller says it is the owner.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone

from core import private
from search.models import (
    COMPONENT_KEYS, CorpusInfo, JobSummary, QueryInfo, Result, SearchRequest,
    SearchResponse, Weights, composite,
)
from search.query import build_match_query, expand
from search.taxonomy import Taxonomy, load_taxonomy, normalise_title
from storage.db import meta_get

SOURCE_LIMIT = 200
POOL_LIMIT = 400
HALF_LIFE_DAYS = 21
SNIPPET_CHARS = 200

_PUBLISHED = "coalesce(nullif(j.ats_published_at, ''), j.first_seen_at)"
# Everything needed to rank a candidate. Description text is read only for the
# page that is returned.
_CANDIDATE_COLUMNS = (
    "j.id, j.company, j.title, j.norm_title, j.location, j.description_hash, "
    "coalesce(j.description, '') != '' AS has_description, "
    f"{_PUBLISHED} AS published"
)

_CAP_NOTE = "showing the top %d candidates; add filters to narrow the search" % POOL_LIMIT
_CUT_NOTE = "some matching postings are left out; add filters to narrow the search"
_NO_FTS_NOTE = "no postings match these words; showing field matches only"
_BROWSE_NOTE = "no search words; showing the most recent postings"
_METADATA_NOTE = (
    "%d of these postings have no description text yet (the synced corpus carries "
    "metadata only); run `python backend/cli.py scrape --company <name>` to fetch "
    "them locally"
)


def _marks(values) -> str:
    return ",".join("?" * len(values))


def _escape_like(text: str) -> str:
    return text.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _filters(req: SearchRequest, user_id: str, today: date,
             include_private: bool) -> tuple[str, list]:
    """The hard filters shared by every candidate query, as SQL and parameters."""
    clauses: list[str] = [] if include_private else ["NOT private_company(j.company)"]
    params: list = []
    if not req.include_closed:
        clauses.append("j.is_active = 1")
    if req.location:
        clauses.append("lower(j.location) LIKE '%' || lower(?) || '%' ESCAPE '!'")
        params.append(_escape_like(req.location))
    if req.remote is not None:
        clauses.append("j.is_remote = ?")
        params.append(int(req.remote))
    if req.posted_within_days is not None:
        days = min(req.posted_within_days, today.toordinal() - 1)
        clauses.append(f"{_PUBLISHED} >= ?")
        params.append((today - timedelta(days=days)).isoformat())
    if req.seniority_min is not None:
        clauses.append("j.seniority >= ?")
        params.append(req.seniority_min)
    if req.seniority_max is not None:
        clauses.append("j.seniority <= ?")
        params.append(req.seniority_max)
    if req.companies:
        clauses.append(f"j.company IN ({_marks(req.companies)})")
        params.extend(req.companies)
    if req.exclude_companies:
        clauses.append(f"j.company NOT IN ({_marks(req.exclude_companies)})")
        params.extend(req.exclude_companies)
    for kind, column in (("job", "j.external_id"), ("company", "j.company")):
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM user_feedback f WHERE f.user_id = ? "
            f"AND f.action = 'hide' AND f.target_kind = '{kind}' AND f.target = {column})"
        )
        params.append(user_id)
    return " AND ".join(clauses), params


def _fts_candidates(conn, match: str, where: str, params: list) -> list:
    # The inner query ranks ids only, so the other columns are read for the rows
    # that are kept. CROSS JOIN keeps the full-text index as the outer loop.
    return conn.execute(
        f"SELECT {_CANDIDATE_COLUMNS}, top.b FROM ("
        "SELECT j.id AS id, bm25(jobs_fts, 10, 2, 3, 1.5, 1) AS b "
        "FROM jobs_fts CROSS JOIN jobs j ON j.id = jobs_fts.rowid "
        f"WHERE jobs_fts MATCH ? AND {where} ORDER BY b, j.id LIMIT {SOURCE_LIMIT + 1}"
        ") AS top CROSS JOIN jobs j ON j.id = top.id ORDER BY top.b, top.id",
        [match, *params],
    ).fetchall()


def _family_candidates(conn, families: list[str], where: str, params: list) -> list:
    # IN rather than a correlated EXISTS, so the family index drives the query
    # instead of a pass over every posting.
    return conn.execute(
        f"SELECT {_CANDIDATE_COLUMNS} FROM ("
        f"SELECT j.id AS id, {_PUBLISHED} AS published FROM jobs j "
        "WHERE j.id IN (SELECT jf.job_id FROM job_family jf "
        f"WHERE jf.family IN ({_marks(families)})) AND {where} "
        f"ORDER BY published DESC, j.id LIMIT {SOURCE_LIMIT + 1}"
        ") AS top CROSS JOIN jobs j ON j.id = top.id "
        "ORDER BY top.published DESC, top.id",
        [*families, *params],
    ).fetchall()


def _recent_candidates(conn, where: str, params: list) -> list:
    # One row past the cap shows whether the cap cut anything off.
    return conn.execute(
        f"SELECT {_CANDIDATE_COLUMNS} FROM jobs j WHERE {where} "
        f"ORDER BY published DESC, j.id LIMIT {POOL_LIMIT + 1}",
        params,
    ).fetchall()


def _families_of(conn, job_ids: list[int]) -> dict[int, list[str]]:
    found: dict[int, list[str]] = {}
    if not job_ids:
        return found
    rows = conn.execute(
        f"SELECT job_id, family FROM job_family WHERE job_id IN ({_marks(job_ids)}) "
        "ORDER BY job_id, weight DESC, family",
        job_ids,
    )
    for job_id, family in rows:
        found.setdefault(job_id, []).append(family)
    return found


def _freshness(published: str | None, today: date) -> float:
    try:
        day = date.fromisoformat((published or "")[:10])
    except ValueError:
        return 0.0
    return 0.5 ** (max((today - day).days, 0) / HALF_LIFE_DAYS)


def _dedupe_key(row) -> tuple:
    title = row["norm_title"] or normalise_title(row["title"])
    if row["has_description"] and row["description_hash"] is not None:
        return ("text", row["company"], title, row["description_hash"])
    return ("place", row["company"], title, row["location"])


def _snippets(conn, match: str, job_ids: list[int]) -> dict[int, str]:
    """Description snippets for full-text hits, read in one pass over the index."""
    if not job_ids:
        return {}
    # The rowid range bounds the scan; "+rowid" stops SQLite from running the
    # match again for every id.
    rows = conn.execute(
        "SELECT rowid, snippet(jobs_fts, 4, '', '', ' ... ', 16) FROM jobs_fts "
        "WHERE jobs_fts MATCH ? AND rowid BETWEEN ? AND ? "
        f"AND +rowid IN ({_marks(job_ids)})",
        [match, min(job_ids), max(job_ids), *job_ids],
    )
    return {job_id: text or "" for job_id, text in rows}


def _summary(row, snippet: str | None, families: list[str], duplicates: int) -> JobSummary:
    """Build one JobSummary. ``snippet`` is None for a posting the index did not match."""
    description = row["description"] or ""
    if not description:
        snippet = ""
    elif snippet is None:
        snippet = description[:SNIPPET_CHARS]
    return JobSummary(
        id=row["id"],
        external_id=row["external_id"],
        title=row["title"],
        company=row["company"],
        location=row["location"],
        department=row["department"],
        url=row["url"],
        ats=row["ats"],
        is_remote=None if row["is_remote"] is None else bool(row["is_remote"]),
        # The table stores 0 for an unknown salary.
        salary_min=row["salary_min"] or None,
        salary_max=row["salary_max"] or None,
        first_seen_at=row["first_seen_at"],
        last_seen_at=row["last_seen_at"],
        ats_published_at=row["ats_published_at"],
        closed_at=row["closed_at"],
        families=families,
        seniority=row["seniority"],
        snippet=snippet,
        duplicates=duplicates,
    )


def search(conn: sqlite3.Connection, req: SearchRequest, user_id: str = "legacy", *,
           today: date | None = None, taxonomy: Taxonomy | None = None,
           include_private: bool = False) -> SearchResponse:
    """Rank the stored postings for one request.

    ``include_private`` adds the private companies: for the owner only.
    """
    private.register(conn)
    today = today or datetime.now(timezone.utc).date()
    taxonomy = taxonomy or load_taxonomy()
    browse = not req.text.strip()
    plan = expand(req.text, taxonomy)
    match = build_match_query(req.text, plan)
    where, params = _filters(req, user_id, today, include_private)
    notes: list[str] = []

    rows: dict[int, sqlite3.Row] = {}
    lex: dict[int, float] = {}
    if browse:
        recent = _recent_candidates(conn, where, params)
        if len(recent) > POOL_LIMIT:
            notes.append(_CAP_NOTE)
        rows = {r["id"]: r for r in recent[:POOL_LIMIT]}
        notes.append(_BROWSE_NOTE)
    else:
        hits = _fts_candidates(conn, match, where, params) if match else []
        related = (_family_candidates(conn, plan.families, where, params)
                   if plan.families else [])
        # One row past each limit shows whether that source was cut off.
        cut = len(hits) > SOURCE_LIMIT or len(related) > SOURCE_LIMIT
        hits, related = hits[:SOURCE_LIMIT], related[:SOURCE_LIMIT]
        rows = {r["id"]: r for r in related}
        rows.update((r["id"], r) for r in hits)
        # bm25 is negative and lower is better.
        best = max((-r["b"] for r in hits), default=0.0)
        lex = {r["id"]: max(-r["b"], 0.0) / best if best > 0 else 0.0 for r in hits}
        if len(rows) >= POOL_LIMIT:
            notes.append(_CAP_NOTE)
        elif cut:
            notes.append(_CUT_NOTE)
        if not hits and related:
            notes.append(_NO_FTS_NOTE)

    families = _families_of(conn, list(rows))
    wanted = set(plan.families)
    near = {other for fid in plan.families for other in taxonomy.families[fid].related}
    weights = Weights.query_only()

    scored = []
    for job_id, row in rows.items():
        components = dict.fromkeys(COMPONENT_KEYS)
        components["freshness"] = _freshness(row["published"], today)
        if not browse:
            own = set(families.get(job_id, ()))
            components["lex"] = lex.get(job_id, 0.0)
            components["domain"] = 1.0 if own & wanted else 0.5 if own & near else 0.0
        scored.append((composite(components, weights), components, row))
    scored.sort(key=lambda item: (-item[0], -item[1]["freshness"], item[2]["id"]))

    # The list is in rank order, so the first row of each group is the one kept.
    groups: dict[tuple, list] = {}
    for item in scored:
        key = _dedupe_key(item[2])
        if key in groups:
            groups[key][1] += 1
        else:
            groups[key] = [item, 0]
    ranked = list(groups.values())

    offset = max(req.offset, 0)
    page = ranked[offset:offset + max(req.limit, 0)]
    page_ids = [item[2]["id"] for item, _duplicates in page]
    snippets = _snippets(conn, match, [i for i in page_ids if i in lex])
    stored = {
        r["id"]: r for r in conn.execute(
            f"SELECT * FROM jobs WHERE id IN ({_marks(page_ids)})", page_ids)
    } if page_ids else {}
    results = []
    without_text = 0
    for (score, components, row), duplicates in page:
        job_id = row["id"]
        summary = _summary(
            stored[job_id], snippets.get(job_id), families.get(job_id, []), duplicates)
        without_text += not row["has_description"]
        results.append(Result(job=summary, score=score, components=components))
    if without_text:
        notes.append(_METADATA_NOTE % without_text)

    present = ("freshness",) if browse else ("lex", "domain", "freshness")
    return SearchResponse(
        query=QueryInfo(text=req.text, families=list(plan.families),
                        expanded_terms=list(plan.expanded_terms)),
        profile_used=False,
        weights=weights.applied(dict.fromkeys(present, 0.0)),
        results=results,
        companies=[],
        watchlist=[],
        corpus=corpus_info(conn, include_private=include_private),
        total_candidates=len(ranked),
        notes=notes,
    )


def rescore(conn: sqlite3.Connection, user_id: str = "legacy", only_pending: bool = True) -> int:
    """Refresh the cached relevance score. Returns rows written. Commits.

    A user without a profile graph gets a score of zero and no matched skills.
    """
    has_profile = conn.execute(
        "SELECT 1 FROM resume_node WHERE user_id = ? LIMIT 1", (user_id,)
    ).fetchone()
    if has_profile:
        return 0
    sql = "UPDATE jobs SET relevance_score = 0, matched_skills = '[]', score_detail = NULL"
    if only_pending:
        sql += " WHERE relevance_score IS NULL"
    with conn:
        return conn.execute(sql).rowcount


def corpus_info(conn: sqlite3.Connection, *, include_private: bool = False) -> CorpusInfo:
    """Where the stored postings came from and how many are open."""
    private.register(conn)
    counted = "" if include_private else "AND NOT private_company(company) "
    # The (company, is_active) index answers this without reading any posting.
    postings, companies = conn.execute(
        "SELECT coalesce(SUM(n), 0), COUNT(*) FROM ("
        "SELECT COUNT(*) AS n FROM jobs INDEXED BY idx_jobs_company_active "
        f"WHERE is_active = 1 {counted}GROUP BY company)"
    ).fetchone()
    source = meta_get(conn, "corpus_source", "local")
    return CorpusInfo(
        source=source,
        generated_at=meta_get(conn, "corpus_generated_at"),
        postings_active=postings,
        companies=companies,
        sample=source == "sample",
    )
