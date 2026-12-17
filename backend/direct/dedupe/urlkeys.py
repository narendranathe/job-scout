"""Canonical URL / id keys and the fuzzy "same posting" key.

Three layers, strongest first:

1. :func:`canonicalize_url` - the URL with tracking noise removed, host /
   trailing slash / case normalized.  The result is a *comparison key*, not a
   URL to fetch (it is lower-cased as a whole).
2. :func:`extract_ids` - stable per-ATS identifiers pulled out of a URL
   (Greenhouse job id including ``gh_jid`` on company-hosted pages, Lever and
   Ashby UUIDs, Workday requisition ids such as ``R-12345`` / ``JR12345``,
   SmartRecruiters ids, ...).  Two URLs with one id key in common point at the
   same posting even when the host or path differs.
3. :func:`fuzzy_parts` / :func:`fuzzy_match` - normalized company + title +
   location with *token-set* comparison, for cross-source duplicates that share
   no URL or id (Workday vs an aggregator).  Precision beats recall here: a
   false merge hides a role, a missed merge only shows one extra row, so two
   roles merge only when the company is the same, the core title tokens are the
   SAME SET and the locations are compatible.

Pure stdlib, no I/O, no candidate data.
"""

from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

__all__ = [
    "canonicalize_url",
    "extract_ids",
    "role_id_keys",
    "norm_company",
    "title_tokens",
    "location_parts",
    "FuzzyKey",
    "fuzzy_parts",
    "fuzzy_match",
    "fuzzy_similarity",
    "token_set_similarity",
    "id_namespace",
]

# --------------------------------------------------------------------------- #
# URL canonicalization
# --------------------------------------------------------------------------- #

#: query parameters that only carry attribution / session noise.  ``gh_jid`` is
#: NOT in this list: on company-hosted Greenhouse pages it is the job id.
TRACKING_PARAMS = frozenset(
    {
        "gh_src", "lever-source", "lever-origin", "source", "ref", "referrer", "referral", "src",
        "gclid", "fbclid", "msclkid", "dclid", "mc_cid", "mc_eid", "trk", "trkid", "trackingid",
        "tracking_id", "trackid", "campaign", "cid", "ccuid", "sid", "jsessionid", "sessionid", "iis",
        "iisn", "source_id", "sourceid", "s_cid", "_ga", "_gl", "referer", "refid", "ref_id", "vs",
        "lang", "locale", "utm", "li_fat_id", "trk_info", "tracking", "origin", "channel", "medium",
    }
)
TRACKING_PREFIXES = ("utm_", "rx_", "mkt_", "pk_", "hsa_", "ga_", "_hs", "mc_")

_WS_RE = re.compile(r"\s+")
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UUID_RE = re.compile(_UUID)
_LOCALE_SEGMENT_RE = re.compile(r"^/[a-z]{2}(?:-[a-z]{2})?(?=/)")
_APPLY_SUFFIX_RE = re.compile(r"/(?:apply|application|applynow|apply-now)(?:/[a-z]*)*$")


def _is_tracking(key: str) -> bool:
    key = key.lower()
    return key in TRACKING_PARAMS or key.startswith(TRACKING_PREFIXES)


def _split(url: str):
    """urlsplit that tolerates scheme-less ``host/path`` input; None on junk."""
    if not isinstance(url, str):
        return None
    text = url.strip().replace(" ", "%20")
    if not text:
        return None
    if "://" not in text:
        if text.startswith("//"):
            text = "https:" + text
        elif re.match(r"^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?:[/:?#]|$)", text, re.I):
            text = "https://" + text
        else:
            return None
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return parts


def canonicalize_url(url: str) -> str:
    """Comparison key for ``url`` ("" when it is not a usable URL).

    Lower-cased scheme-less ``host/path?sorted-query``: ``http``/``https`` and
    a leading ``www.`` are ignored, default ports and fragments dropped,
    duplicate / trailing slashes collapsed, tracking parameters removed, and
    the boilerplate ``/apply`` suffix and Workday locale prefix (``/en-US``)
    stripped.  Idempotent.
    """
    parts = _split(url)
    if parts is None:
        return ""
    host = (parts.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    port = parts.port
    if port and port not in (80, 443):
        host = f"{host}:{port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/").lower()
    if host.endswith(("myworkdayjobs.com", "myworkdaysite.com")):
        path = _LOCALE_SEGMENT_RE.sub("", path, count=1) or "/"
    path = _APPLY_SUFFIX_RE.sub("", path)
    if len(path) > 1:
        path = path.rstrip("/")
    path = path or "/"
    query = [
        (k.lower(), v.lower())
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k and not _is_tracking(k)
    ]
    query.sort()
    out = host + (path if path != "/" else "")
    if query:
        out += "?" + urlencode(query, safe=":/,")
    return out


# --------------------------------------------------------------------------- #
# Stable per-ATS ids
# --------------------------------------------------------------------------- #

_WORKDAY_REQ_RE = re.compile(r"(?<![a-z0-9])(jr|req|r|p)[-_]?(\d{3,10})(?:[-_]\d{1,2})?(?=$|[^a-z0-9])", re.I)
_SR_ID_RE = re.compile(r"/(\d{9,})(?=$|[-/?])")


def _first_label(host: str) -> str:
    label = host.split(".", 1)[0]
    for prefix in ("careers-", "jobs-", "career-", "career", "jobs"):
        if label.startswith(prefix) and len(label) > len(prefix):
            return label[len(prefix):]
    return label


def _ids_for(parts) -> list[str]:
    host = (parts.hostname or "").lower().rstrip(".")
    path = (parts.path or "").lower()
    query = {k.lower(): v.lower() for k, v in parse_qsl(parts.query, keep_blank_values=True)}
    out: list[str] = []

    def add(key: str) -> None:
        if key not in out:
            out.append(key)

    # Greenhouse: hosted board, embed form, public API and company-hosted gh_jid
    if query.get("gh_jid", "").isdigit():
        add(f"greenhouse:{query['gh_jid']}")
    if host.endswith("greenhouse.io"):
        m = re.search(r"/jobs/(\d+)(?=$|[/?])", path)
        if m:
            add(f"greenhouse:{m.group(1)}")
        if query.get("token", "").isdigit() and "job_app" in path:
            add(f"greenhouse:{query['token']}")

    # Lever (hosted + EU + api) and Ashby (hosted + api + company-hosted ashby_jid)
    if host.endswith("lever.co"):
        m = _UUID_RE.search(path)
        if m:
            add(f"lever:{m.group(0)}")
    if host.endswith("ashbyhq.com"):
        m = _UUID_RE.search(path)
        if m:
            add(f"ashby:{m.group(0)}")
    if _UUID_RE.fullmatch(query.get("ashby_jid", "")):
        add(f"ashby:{query['ashby_jid']}")

    # Workday: tenant (host label or recruiting/<tenant>/) + requisition id
    if host.endswith(("myworkdayjobs.com", "myworkdaysite.com")):
        tenant = _first_label(host)
        m = re.match(r"^/(?:[a-z]{2}-[a-z]{2}/)?recruiting/([^/]+)/", path)
        if m:
            tenant = m.group(1)
        segs = [s for s in path.split("/") if s]
        segs = [s for s in segs if s not in ("apply", "application", "autofillwithresume", "applymanually")]
        if segs:
            last = segs[-1].rsplit("_", 1)[-1] if "_" in segs[-1] else segs[-1]
            matches = list(_WORKDAY_REQ_RE.finditer(last))
            if matches:
                prefix, digits = matches[-1].group(1).upper(), matches[-1].group(2)
                add(f"workday:{tenant}:{prefix}-{digits}")

    # SmartRecruiters
    if host.endswith("smartrecruiters.com"):
        m = _SR_ID_RE.search(path)
        if m:
            add(f"smartrecruiters:{m.group(1)}")

    # iCIMS / Oracle HCM / Eightfold / Taleo / SuccessFactors
    if host.endswith("icims.com"):
        m = re.search(r"/jobs/(\d+)(?=$|[/?])", path)
        if m:
            add(f"icims:{_first_label(host)}:{m.group(1)}")
    if host.endswith("oraclecloud.com"):
        m = re.search(r"/job/(\d+)(?=$|[/?])", path)
        if m:
            add(f"oracle_hcm:{_first_label(host)}:{m.group(1)}")
    if host.endswith("eightfold.ai"):
        m = re.search(r"/job/(\d+)(?=$|[/?])", path)
        pid = m.group(1) if m else (query.get("pid") if query.get("pid", "").isdigit() else None)
        if pid:
            add(f"eightfold:{_first_label(host)}:{pid}")
    if host.endswith("taleo.net"):
        jid = query.get("job") or query.get("jobid") or query.get("rid")
        if not jid:
            m = re.search(r"/job/(\d+)(?=$|[/?])", path)
            jid = m.group(1) if m else None
        if jid and re.fullmatch(r"[a-z0-9-]{3,}", jid):
            add(f"taleo:{_first_label(host)}:{jid}")
    if host.endswith(("successfactors.com", "successfactors.eu", "sapsf.com", "sapsf.eu")):
        jid = query.get("career_job_req_id") or query.get("jobid") or query.get("jobreqid")
        if not jid:
            m = re.search(r"/job/[^/]+/(\d+)(?=$|[/?])", path)
            jid = m.group(1) if m else None
        if jid:
            add(f"successfactors:{_first_label(host)}:{jid}")

    # smaller ATSs
    if host == "apply.workable.com" or host.endswith(".workable.com"):
        m = re.search(r"/j/([a-z0-9]{6,})(?=$|[/?])", path)
        if m:
            add(f"workable:{m.group(1)}")
    if host.endswith("bamboohr.com"):
        m = re.search(r"/careers/(\d+)(?=$|[/?])", path) or None
        jid = m.group(1) if m else (query.get("id") if query.get("id", "").isdigit() else None)
        if jid:
            add(f"bamboohr:{_first_label(host)}:{jid}")
    if host.endswith("jobvite.com"):
        m = re.search(r"/job/([a-z0-9]{6,})(?=$|[/?])", path)
        if m:
            add(f"jobvite:{m.group(1)}")

    # aggregators (their ids never match an employer id, but the same
    # aggregator posting reached through two URL shapes does match itself)
    if host.endswith("linkedin.com"):
        m = re.search(r"/jobs/view/(?:[a-z0-9%-]*-)?(\d{6,})(?=$|[/?])", path)
        jid = m.group(1) if m else (query.get("currentjobid") if query.get("currentjobid", "").isdigit() else None)
        if jid:
            add(f"linkedin:{jid}")
    if host.endswith("indeed.com"):
        jid = query.get("jk") or query.get("vjk")
        if jid and re.fullmatch(r"[0-9a-f]{8,}", jid):
            add(f"indeed:{jid}")
    return out


def extract_ids(url: str) -> list[str]:
    """Stable id keys found in ``url`` (``[]`` when none), e.g.
    ``["greenhouse:1234567"]`` or ``["workday:acme:R-12345"]``.  Case-folded."""
    parts = _split(url)
    return _ids_for(parts) if parts is not None else []


def role_id_keys(url: str, company: str = "", ats: str = "", external_id: Optional[str] = None) -> list[str]:
    """Id keys of a stored role: the URL-derived ones plus, when the collector
    recorded an ``external_id``, ``ext:<ats>:<company>:<id>`` (scoped by company
    so ids that are only unique per tenant can never collide across employers)."""
    keys = extract_ids(url)
    ext = (str(external_id).strip().lower() if external_id not in (None, "") else "")
    if ext and ats and company:
        key = f"ext:{ats.strip().lower()}:{norm_company(company)}:{ext}"
        if key not in keys:
            keys.append(key)
    return keys


def id_namespace(key: str) -> str:
    """Everything before the id itself: ``workday:acme`` for ``workday:acme:R-1``."""
    return key.rsplit(":", 1)[0]


# --------------------------------------------------------------------------- #
# Fuzzy key
# --------------------------------------------------------------------------- #

_COMPANY_SUFFIXES = frozenset(
    {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "gmbh",
     "plc", "lp", "llp", "sa", "ag", "bv", "pty", "and"}
)
_TOKEN_RE = re.compile(r"[a-z0-9+#]+")


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower().replace("&", " and ")


def norm_company(name: str) -> str:
    """``"Acme, Inc."`` -> ``"acme"``; punctuation, accents, legal suffixes and a
    leading "the" removed.  Never returns None; "" for an empty name."""
    text = _fold(name)
    text = re.sub(r"\.com\b", " ", text)
    tokens = _TOKEN_RE.findall(re.sub(r"['\u2019]", "", text))
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    while tokens and tokens[-1] in _COMPANY_SUFFIXES and len(tokens) > 1:
        tokens.pop()
    return " ".join(tokens)


_TITLE_SYNONYMS = {
    "sr": "senior", "snr": "senior", "jr": "junior", "eng": "engineer", "engr": "engineer",
    "engineers": "engineer", "engineering": "engineer", "developer": "engineer", "dev": "engineer",
    "1": "i", "2": "ii", "3": "iii", "4": "iv", "scientists": "scientist", "analysts": "analyst",
}
_TITLE_PHRASES = (
    (re.compile(r"\bmachine learning\b"), "ml"),
    (re.compile(r"\bartificial intelligence\b"), "ai"),
    (re.compile(r"\bu\.?s\.?a?\.?(?=\W|$)"), "us"),
    (re.compile(r"\bfull[\s-]?time\b"), " "),
    (re.compile(r"\bon[\s-]?site\b"), "onsite"),
    (re.compile(r"\bwork from home\b"), "remote"),
    (re.compile(r"\(\s*[mwfdx](?:\s*/\s*[mwfdx])+\s*\)"), " "),  # German "(m/f/d)" suffix
)
#: tokens that describe where/how the job is done, never what it is
_TITLE_NOISE = frozenset(
    {"remote", "hybrid", "onsite", "us", "united", "states", "america", "usa", "anywhere", "distributed",
     "permanent", "new", "opening", "job", "position", "role", "the", "a", "an", "of", "for", "and", "to",
     "in", "at", "with", "wfh", "nationwide", "emea", "apac", "latam", "north"}
)
_REQ_LIKE = re.compile(r"^(?:#?\d{3,}|[a-z]{0,3}#?\d{4,})$")


def title_tokens(title: str, location: str = "") -> frozenset:
    """Core title tokens: lower-cased, abbreviations expanded (sr -> senior,
    "machine learning" -> ml), separators / noise ("remote", "US", req ids) and
    any word that merely repeats the posting's own location removed.  A SET:
    word order does not matter ("Senior Data Engineer" == "Data Engineer, Senior")."""
    text = _fold(title)
    for rx, repl in _TITLE_PHRASES:
        text = rx.sub(repl, text)
    tokens = [_TITLE_SYNONYMS.get(t, t) for t in _TOKEN_RE.findall(text)]
    core = [t for t in tokens if t not in _TITLE_NOISE and not _REQ_LIKE.match(t)]
    loc_words = set(_TOKEN_RE.findall(_fold(location))) - _TITLE_NOISE - {"engineer", "data", "ml", "ai"}
    trimmed = [t for t in core if t not in loc_words] if loc_words else core
    if len(trimmed) >= 2:
        core = trimmed
    return frozenset(core)


_REMOTE_RE = re.compile(r"\b(?:remote|work from home|wfh|anywhere|distributed|telecommut\w*)\b")
_LOC_SPLIT_RE = re.compile(r"[;|\n]|\s/\s|\sor\s")
_COUNTRY_WORDS = frozenset(
    {"united states", "united states of america", "usa", "us", "u.s.", "u.s.a.", "america", "united kingdom",
     "uk", "canada", "india", "germany", "france", "ireland", "netherlands", "spain", "italy", "poland",
     "australia", "singapore", "brazil", "mexico", "japan", "global", "worldwide", "north america", "emea",
     "apac", "latam", "europe"}
)
_US_STATES = frozenset(
    "al ak az ar ca co ct de dc fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd "
    "oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy".split()
)
_CITY_ALIASES = {"nyc": "new york", "sf": "san francisco", "la": "los angeles", "dc": "washington",
                 "sfo": "san francisco", "bay area": "san francisco", "washington dc": "washington",
                 "washington d.c.": "washington", "the bay area": "san francisco"}


def location_parts(location: str) -> tuple[frozenset, bool]:
    """``(cities, remote)`` for a free-text location.  ``cities`` are
    normalized first segments ("Austin, TX, United States" -> ``{"austin"}``);
    country-only / state-only segments contribute nothing.  Empty input gives
    ``(frozenset(), False)`` which callers treat as "unknown"."""
    text = _fold(location)
    remote = bool(_REMOTE_RE.search(text))
    cities: set[str] = set()
    for chunk in _LOC_SPLIT_RE.split(text):
        chunk = _REMOTE_RE.sub(" ", chunk)
        chunk = re.sub(r"\([^)]*\)", " ", chunk)
        first = chunk.split(",")[0]
        first = re.sub(r"[^a-z0-9.\s]", " ", first)
        first = re.sub(r"\s*-\s*", " ", first)
        first = _WS_RE.sub(" ", first).strip(" .")
        first = re.sub(r"\s+city$", "", first)
        if not first or first in _COUNTRY_WORDS or first in _US_STATES and "," not in chunk.strip():
            continue
        cities.add(_CITY_ALIASES.get(first, first))
    return frozenset(cities), remote


class FuzzyKey(NamedTuple):
    company: str
    title: frozenset
    cities: frozenset
    remote: bool

    @property
    def usable(self) -> bool:
        """Enough information to compare at all (a company and a >= 2-token title)."""
        return bool(self.company) and len(self.title) >= 2

    @property
    def location_known(self) -> bool:
        return bool(self.cities) or self.remote

    @property
    def key(self) -> str:
        """Exact-match string form: ``company|sorted title tokens|cities|remote``."""
        return "|".join(
            [self.company, " ".join(sorted(self.title)), ",".join(sorted(self.cities)), "r" if self.remote else ""]
        )


def fuzzy_parts(company: str, title: str, location: str = "") -> FuzzyKey:
    cities, remote = location_parts(location)
    return FuzzyKey(norm_company(company), title_tokens(title, location), cities, remote)


def token_set_similarity(a: frozenset, b: frozenset) -> float:
    """Jaccard similarity of two token sets (1.0 identical, 0.0 disjoint/empty)."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _locations_compatible(a: FuzzyKey, b: FuzzyKey) -> bool:
    if not a.location_known or not b.location_known:
        return True  # unknown on one side: cannot contradict
    if a.cities & b.cities:
        return True
    return a.remote and b.remote


def fuzzy_match(a: FuzzyKey, b: FuzzyKey) -> Optional[str]:
    """Why ``a`` and ``b`` look like the same posting, or None.

    Returns ``"fuzzy"`` (everything known agrees) or ``"fuzzy_no_location"``
    (a side had no location, so only company + title agreed).  Requires the
    same normalized company, the SAME core title token set and compatible
    locations; any extra distinguishing word ("Platform", "Risk", a roman
    level) or a different known city keeps two roles apart."""
    if not (a.usable and b.usable):
        return None
    if a.company != b.company or a.title != b.title:
        return None
    if not _locations_compatible(a, b):
        return None
    return "fuzzy" if a.location_known and b.location_known else "fuzzy_no_location"


def fuzzy_similarity(a: FuzzyKey, b: FuzzyKey) -> float:
    """Diagnostic 0-1 score: 0 for different companies, else title Jaccard,
    halved when both locations are known and incompatible.  Not used to decide
    merges (see :func:`fuzzy_match`)."""
    if not a.company or a.company != b.company:
        return 0.0
    score = token_set_similarity(a.title, b.title)
    if not _locations_compatible(a, b):
        score *= 0.5
    return round(score, 4)
