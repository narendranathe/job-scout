"""Shared data contracts for search and the profile graph.

The CLI, the HTTP API and the web view all read and write the shapes defined
here. Every type has ``to_dict`` and ``from_dict``. ``None`` becomes JSON null.
This module uses the standard library only.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Self

COMPONENT_KEYS = ('lex', 'skill_cov', 'title_fit', 'sem', 'domain', 'freshness', 'company')
CARD_COMPONENT_KEYS = (
    'open_match', 'net_new_30d', 'closures_30d', 'history_days', 'momentum_pct', 'multiplier',
)

NODE_KINDS = ('role', 'company', 'skill', 'project', 'achievement', 'education', 'domain')
EDGE_KINDS = ('at_company', 'used_skill', 'achieved', 'evidences', 'studied', 'in_domain')

PROFILE_FORMAT = 'jobscout-profile'
PROFILE_VERSION = 1

MAX_QUERY_CHARS = 200
MAX_LIMIT = 100


def _list(value) -> list:
    return list(value) if value else []


# ---------------------------------------------------------------------------
# Search response types
# ---------------------------------------------------------------------------

@dataclass
class QueryInfo:
    text: str = ''
    families: list[str] = field(default_factory=list)
    expanded_terms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'text': self.text,
            'families': list(self.families),
            'expanded_terms': list(self.expanded_terms),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            text=d.get('text', ''),
            families=_list(d.get('families')),
            expanded_terms=_list(d.get('expanded_terms')),
        )


@dataclass
class CorpusInfo:
    source: str = 'local'  # local, sync or sample
    generated_at: str | None = None
    postings_active: int = 0
    companies: int = 0
    sample: bool = False

    def to_dict(self) -> dict:
        return {
            'source': self.source,
            'generated_at': self.generated_at,
            'postings_active': self.postings_active,
            'companies': self.companies,
            'sample': self.sample,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            source=d.get('source', 'local'),
            generated_at=d.get('generated_at'),
            postings_active=d.get('postings_active', 0),
            companies=d.get('companies', 0),
            sample=d.get('sample', False),
        )


@dataclass
class Evidence:
    node_id: str
    label: str
    kind: str

    def to_dict(self) -> dict:
        return {'node_id': self.node_id, 'label': self.label, 'kind': self.kind}

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(node_id=d['node_id'], label=d['label'], kind=d['kind'])


@dataclass
class MatchedSkill:
    skill: str
    strength: float
    evidence: list[Evidence] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'skill': self.skill,
            'strength': self.strength,
            'evidence': [e.to_dict() for e in self.evidence],
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            skill=d['skill'],
            strength=d['strength'],
            evidence=[Evidence.from_dict(e) for e in d.get('evidence') or []],
        )


@dataclass
class MissingSkill:
    skill: str
    weight: float
    kind: str  # required or preferred

    def to_dict(self) -> dict:
        return {'skill': self.skill, 'weight': self.weight, 'kind': self.kind}

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(skill=d['skill'], weight=d['weight'], kind=d['kind'])


@dataclass
class TitleMatch:
    job_title: str
    nearest_role: str | None = None
    level_delta: int | None = None

    def to_dict(self) -> dict:
        return {
            'job_title': self.job_title,
            'nearest_role': self.nearest_role,
            'level_delta': self.level_delta,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            job_title=d['job_title'],
            nearest_role=d.get('nearest_role'),
            level_delta=d.get('level_delta'),
        )


@dataclass
class JobSummary:
    id: int | None
    external_id: str | None
    title: str
    company: str
    location: str | None = None
    department: str | None = None
    url: str | None = None
    ats: str | None = None
    is_remote: bool | None = None
    salary_min: int | None = None
    salary_max: int | None = None
    first_seen_at: str | None = None
    last_seen_at: str | None = None
    ats_published_at: str | None = None
    closed_at: str | None = None
    families: list[str] = field(default_factory=list)
    seniority: int | None = None
    snippet: str = ''
    duplicates: int = 0

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'external_id': self.external_id,
            'title': self.title,
            'company': self.company,
            'location': self.location,
            'department': self.department,
            'url': self.url,
            'ats': self.ats,
            'is_remote': self.is_remote,
            'salary_min': self.salary_min,
            'salary_max': self.salary_max,
            'first_seen_at': self.first_seen_at,
            'last_seen_at': self.last_seen_at,
            'ats_published_at': self.ats_published_at,
            'closed_at': self.closed_at,
            'families': list(self.families),
            'seniority': self.seniority,
            'snippet': self.snippet,
            'duplicates': self.duplicates,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            id=d.get('id'),
            external_id=d.get('external_id'),
            title=d['title'],
            company=d['company'],
            location=d.get('location'),
            department=d.get('department'),
            url=d.get('url'),
            ats=d.get('ats'),
            is_remote=d.get('is_remote'),
            salary_min=d.get('salary_min'),
            salary_max=d.get('salary_max'),
            first_seen_at=d.get('first_seen_at'),
            last_seen_at=d.get('last_seen_at'),
            ats_published_at=d.get('ats_published_at'),
            closed_at=d.get('closed_at'),
            families=_list(d.get('families')),
            seniority=d.get('seniority'),
            snippet=d.get('snippet', ''),
            duplicates=d.get('duplicates', 0),
        )


@dataclass
class Result:
    job: JobSummary
    score: float
    components: dict[str, float | None] = field(
        default_factory=lambda: dict.fromkeys(COMPONENT_KEYS))
    matched: list[MatchedSkill] = field(default_factory=list)
    missing: list[MissingSkill] = field(default_factory=list)
    title_match: TitleMatch | None = None
    reserved_slot: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'job': self.job.to_dict(),
            'score': self.score,
            'components': {k: self.components.get(k) for k in COMPONENT_KEYS},
            'matched': [m.to_dict() for m in self.matched],
            'missing': [m.to_dict() for m in self.missing],
            'title_match': self.title_match.to_dict() if self.title_match else None,
            'reserved_slot': self.reserved_slot,
            'notes': list(self.notes),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        comps = d.get('components') or {}
        title_match = d.get('title_match')
        return cls(
            job=JobSummary.from_dict(d['job']),
            score=d['score'],
            components={k: comps.get(k) for k in COMPONENT_KEYS},
            matched=[MatchedSkill.from_dict(m) for m in d.get('matched') or []],
            missing=[MissingSkill.from_dict(m) for m in d.get('missing') or []],
            title_match=TitleMatch.from_dict(title_match) if title_match else None,
            reserved_slot=d.get('reserved_slot', False),
            notes=_list(d.get('notes')),
        )


@dataclass
class CompanyMeta:
    categories: list[str] = field(default_factory=list)
    stage: str | None = None
    stage_as_of: str | None = None
    source_url: str | None = None
    last_funding_date: str | None = None
    stale: bool = False

    def to_dict(self) -> dict:
        return {
            'categories': list(self.categories),
            'stage': self.stage,
            'stage_as_of': self.stage_as_of,
            'source_url': self.source_url,
            'last_funding_date': self.last_funding_date,
            'stale': self.stale,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            categories=_list(d.get('categories')),
            stage=d.get('stage'),
            stage_as_of=d.get('stage_as_of'),
            source_url=d.get('source_url'),
            last_funding_date=d.get('last_funding_date'),
            stale=d.get('stale', False),
        )


@dataclass
class CompanyCard:
    company: str
    hot_score: float = 0.0
    components: dict[str, float | None] = field(
        default_factory=lambda: dict.fromkeys(CARD_COMPONENT_KEYS))
    meta: CompanyMeta | None = None
    pinned: bool = False

    def to_dict(self) -> dict:
        return {
            'company': self.company,
            'hot_score': self.hot_score,
            'components': {k: self.components.get(k) for k in CARD_COMPONENT_KEYS},
            'meta': self.meta.to_dict() if self.meta else None,
            'pinned': self.pinned,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        comps = d.get('components') or {}
        meta = d.get('meta')
        return cls(
            company=d['company'],
            hot_score=d.get('hot_score', 0.0),
            components={k: comps.get(k) for k in CARD_COMPONENT_KEYS},
            meta=CompanyMeta.from_dict(meta) if meta else None,
            pinned=d.get('pinned', False),
        )


@dataclass
class WatchItem:
    company: str
    reason: str = 'curated'  # curated or pinned
    last_match_seen_at: str | None = None
    tracked: bool = False
    meta: CompanyMeta | None = None

    def to_dict(self) -> dict:
        return {
            'company': self.company,
            'reason': self.reason,
            'last_match_seen_at': self.last_match_seen_at,
            'tracked': self.tracked,
            'meta': self.meta.to_dict() if self.meta else None,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        meta = d.get('meta')
        return cls(
            company=d['company'],
            reason=d.get('reason', 'curated'),
            last_match_seen_at=d.get('last_match_seen_at'),
            tracked=d.get('tracked', False),
            meta=CompanyMeta.from_dict(meta) if meta else None,
        )


@dataclass
class SearchResponse:
    query: QueryInfo = field(default_factory=QueryInfo)
    profile_used: bool = False
    weights: dict[str, float] = field(default_factory=dict)
    results: list[Result] = field(default_factory=list)
    companies: list[CompanyCard] = field(default_factory=list)
    watchlist: list[WatchItem] = field(default_factory=list)
    corpus: CorpusInfo = field(default_factory=CorpusInfo)
    total_candidates: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            'query': self.query.to_dict(),
            'profile_used': self.profile_used,
            'weights': dict(self.weights),
            'results': [r.to_dict() for r in self.results],
            'companies': [c.to_dict() for c in self.companies],
            'watchlist': [w.to_dict() for w in self.watchlist],
            'corpus': self.corpus.to_dict(),
            'total_candidates': self.total_candidates,
            'notes': list(self.notes),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            query=QueryInfo.from_dict(d.get('query') or {}),
            profile_used=d.get('profile_used', False),
            weights=dict(d.get('weights') or {}),
            results=[Result.from_dict(r) for r in d.get('results') or []],
            companies=[CompanyCard.from_dict(c) for c in d.get('companies') or []],
            watchlist=[WatchItem.from_dict(w) for w in d.get('watchlist') or []],
            corpus=CorpusInfo.from_dict(d.get('corpus') or {}),
            total_candidates=d.get('total_candidates', 0),
            notes=_list(d.get('notes')),
        )


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------

_TRUE = ('1', 'true')
_FALSE = ('0', 'false')


def _first(value):
    if isinstance(value, (list, tuple)):
        return value[0] if value else None
    return value


def _scalar(args, key: str) -> str | None:
    value = _first(args.get(key))
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _int_arg(args, key: str) -> int | None:
    raw = _scalar(args, key)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f'{key} must be an integer') from None


def _bool_arg(args, key: str) -> bool | None:
    raw = _scalar(args, key)
    if raw is None:
        return None
    low = raw.lower()
    if low in _TRUE:
        return True
    if low in _FALSE:
        return False
    raise ValueError(f'{key} must be one of 1, 0, true, false')


def _seniority_arg(args, key: str) -> int | None:
    value = _int_arg(args, key)
    if value is not None and not 0 <= value <= 5:
        raise ValueError(f'{key} must be between 0 and 5')
    return value


def _multi_arg(args, key: str) -> list[str]:
    getlist = getattr(args, 'getlist', None)
    if callable(getlist):
        values = getlist(key)
    else:
        raw = args.get(key)
        if raw is None:
            values = []
        elif isinstance(raw, (list, tuple)):
            values = list(raw)
        else:
            values = [raw]
    out: list[str] = []
    for value in values:
        for part in str(value).split(','):
            part = part.strip()
            if part:
                out.append(part)
    return out


@dataclass
class SearchRequest:
    text: str = ''
    location: str | None = None
    remote: bool | None = None
    posted_within_days: int | None = None
    seniority_min: int | None = None
    seniority_max: int | None = None
    companies: list[str] = field(default_factory=list)
    exclude_companies: list[str] = field(default_factory=list)
    include_closed: bool = False
    use_profile: bool = True
    limit: int = 20
    offset: int = 0

    @classmethod
    def from_query_args(cls, args) -> 'SearchRequest':
        """Build a request from a mapping or a werkzeug style MultiDict."""
        text = _first(args.get('q'))
        text = str(text).strip()[:MAX_QUERY_CHARS] if text is not None else ''

        posted = _int_arg(args, 'posted_within_days')
        if posted is not None and posted < 0:
            raise ValueError('posted_within_days must not be negative')

        limit = _int_arg(args, 'limit')
        offset = _int_arg(args, 'offset')
        include_closed = _bool_arg(args, 'include_closed')
        profile = _bool_arg(args, 'profile')

        return cls(
            text=text,
            location=_scalar(args, 'location'),
            remote=_bool_arg(args, 'remote'),
            posted_within_days=posted,
            seniority_min=_seniority_arg(args, 'seniority_min'),
            seniority_max=_seniority_arg(args, 'seniority_max'),
            companies=_multi_arg(args, 'company'),
            exclude_companies=_multi_arg(args, 'exclude_company'),
            include_closed=bool(include_closed),
            use_profile=True if profile is None else profile,
            limit=20 if limit is None else max(1, min(MAX_LIMIT, limit)),
            offset=0 if offset is None else max(0, offset),
        )


# ---------------------------------------------------------------------------
# Profile graph
# ---------------------------------------------------------------------------

def node_id(user_id: str, kind: str, canonical: str, start_ym: str | None) -> str:
    """Stable 16 character id for a profile node."""
    raw = f'{user_id}|{kind}|{canonical}|{start_ym or ""}'
    return hashlib.sha1(raw.encode('utf-8')).hexdigest()[:16]


@dataclass
class Node:
    id: str
    kind: str
    label: str
    canonical: str
    start_ym: str | None = None
    end_ym: str | None = None
    attrs: dict = field(default_factory=dict)
    source_span: str | None = None
    evidence: str | None = None
    status: str = 'auto'

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'kind': self.kind,
            'label': self.label,
            'canonical': self.canonical,
            'start_ym': self.start_ym,
            'end_ym': self.end_ym,
            'attrs': dict(self.attrs),
            'source_span': self.source_span,
            'evidence': self.evidence,
            'status': self.status,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            id=d['id'],
            kind=d['kind'],
            label=d['label'],
            canonical=d['canonical'],
            start_ym=d.get('start_ym'),
            end_ym=d.get('end_ym'),
            attrs=dict(d.get('attrs') or {}),
            source_span=d.get('source_span'),
            evidence=d.get('evidence'),
            status=d.get('status', 'auto'),
        )


@dataclass
class Edge:
    src: str
    dst: str
    kind: str
    weight: float = 1.0
    evidence: str | None = None

    def to_dict(self) -> dict:
        return {
            'src': self.src,
            'dst': self.dst,
            'kind': self.kind,
            'weight': self.weight,
            'evidence': self.evidence,
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        return cls(
            src=d['src'],
            dst=d['dst'],
            kind=d['kind'],
            weight=d.get('weight', 1.0),
            evidence=d.get('evidence'),
        )


@dataclass
class ProfileGraph:
    user_id: str
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    summary: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            'format': PROFILE_FORMAT,
            'version': PROFILE_VERSION,
            'user_id': self.user_id,
            'nodes': [n.to_dict() for n in self.nodes.values()],
            'edges': [e.to_dict() for e in self.edges],
            'summary': dict(self.summary),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        if d.get('format') != PROFILE_FORMAT:
            raise ValueError(f'not a {PROFILE_FORMAT} document')
        if d.get('version') != PROFILE_VERSION:
            raise ValueError(f'unsupported {PROFILE_FORMAT} version: {d.get("version")!r}')
        nodes = [Node.from_dict(n) for n in d.get('nodes') or []]
        return cls(
            user_id=d['user_id'],
            nodes={n.id: n for n in nodes},
            edges=[Edge.from_dict(e) for e in d.get('edges') or []],
            summary=dict(d.get('summary') or {}),
        )


# ---------------------------------------------------------------------------
# Weights and composite score
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Weights:
    lex: float = 0.0
    skill_cov: float = 0.0
    title_fit: float = 0.0
    sem: float = 0.0
    domain: float = 0.0
    freshness: float = 0.0
    company: float = 0.0

    @classmethod
    def query_and_profile(cls) -> 'Weights':
        return cls(lex=0.30, skill_cov=0.30, title_fit=0.15, sem=0.10,
                   domain=0.05, freshness=0.05, company=0.05)

    @classmethod
    def query_only(cls) -> 'Weights':
        return cls(lex=0.55, title_fit=0.25, domain=0.10, freshness=0.05, company=0.05)

    @classmethod
    def profile_only(cls) -> 'Weights':
        return cls(skill_cov=0.45, title_fit=0.25, domain=0.15, freshness=0.10, company=0.05)

    def to_dict(self) -> dict[str, float]:
        return {k: getattr(self, k) for k in COMPONENT_KEYS}

    def applied(self, components: dict[str, float | None]) -> dict[str, float]:
        """Weights renormalised over components that are present and weighted."""
        active = {
            k: getattr(self, k)
            for k in COMPONENT_KEYS
            if components.get(k) is not None and getattr(self, k) > 0
        }
        total = sum(active.values())
        if total <= 0:
            return {}
        return {k: w / total for k, w in active.items()}


def composite(components: dict[str, float | None], weights: Weights) -> float:
    """Weighted sum of the components using the renormalised weights."""
    applied = weights.applied(components)
    return sum(w * components[k] for k, w in applied.items())
