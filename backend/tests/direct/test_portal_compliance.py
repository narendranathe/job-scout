"""Stream 02: static compliance scan of the owned files (A4) and request-shape guards."""

import ast
import json
import re
from pathlib import Path

import pytest

from direct.collectors.portal_eightfold import EightfoldCollector
from direct.collectors.portal_oracle_hcm import OracleHcmCollector
from direct.collectors.portal_sitemap import SitemapJsonLdCollector
from direct.http import USER_AGENT
from direct.models import Target
from tests.direct.test_portal_support import ctx, html_reply, json_reply, xml_reply

ROOT = Path(__file__).resolve().parents[2] / "direct"
OWNED = sorted((ROOT / "collectors").glob("portal_*.py"))

FORBIDDEN = (
    "user-agent", "user_agent", "useragent", "cookie", "proxy", "proxies", "captcha", "cloudscraper", "undetected",
    "selenium", "playwright", "puppeteer", "stealth", "fingerprint", "headless", "referer", "x-forwarded",
    "authorization", "bearer", "api_key", "apikey", "token", "session",
)
FORBIDDEN_IMPORTS = {"requests", "urllib3", "httpx", "aiohttp", "socket", "http", "cloudscraper", "selenium",
                     "playwright", "mechanize", "scrapy"}


def code_tokens(path: Path):
    """Identifiers, attribute names, import names and non-docstring string constants of a module."""
    tree = ast.parse(path.read_text("utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.id, node
        elif isinstance(node, ast.Attribute):
            yield node.attr, node
        elif isinstance(node, ast.arg):
            yield node.arg, node
        elif isinstance(node, ast.keyword) and node.arg:
            yield node.arg, node
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.value, node
        elif isinstance(node, ast.Import):
            for a in node.names:
                yield "import:" + a.name, node
        elif isinstance(node, ast.ImportFrom):
            yield "import:" + (node.module or ""), node


def test_the_scanner_itself_detects_evasion_code(tmp_path):
    bad = tmp_path / "portal_bad.py"
    bad.write_text(
        '"""docstring may say cookie and proxy."""\n'
        "import requests\n"
        "def f(client):\n"
        "    return client.get('https://x.test', headers={'Cookie': 'a=b', 'User-Agent': 'Mozilla'})\n"
    )
    tokens = [t for t, _ in code_tokens(bad)]
    assert "import:requests" in tokens and "Cookie" in tokens and "User-Agent" in tokens
    assert not any("docstring" in t for t in tokens)  # docstrings are not scanned, code is
    clean = tmp_path / "portal_clean.py"
    clean.write_text("def f(client):\n    return client.get('https://x.test')\n")
    assert not [t for t, _ in code_tokens(clean) if any(b in t.lower() for b in FORBIDDEN)]


def test_owned_collector_files_exist():
    names = {p.name for p in OWNED}
    assert {"portal_common.py", "portal_eightfold.py", "portal_oracle_hcm.py", "portal_sitemap.py",
            "portal_unsupported.py"} <= names


@pytest.mark.parametrize("path", OWNED, ids=lambda p: p.name)
def test_no_spoofing_cookie_proxy_captcha_or_stealth_code(path):
    offenders = []
    for token, node in code_tokens(path):
        low = token.lower()
        if token.startswith("import:"):
            root = low[len("import:"):].split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                offenders.append((node.lineno, token))
            continue
        for bad in FORBIDDEN:
            if bad in low:
                offenders.append((node.lineno, token))
    assert not offenders, f"{path.name}: {offenders}"


@pytest.mark.parametrize("path", OWNED, ids=lambda p: p.name)
def test_all_io_goes_through_the_polite_client(path):
    text = path.read_text("utf-8")
    assert not re.search(r"\brequests\.(get|post|Session|request)|urlopen|urllib\.request|socket\.", text), path.name
    assert not re.search(r"\bheaders\s*=", text), f"{path.name} must not set request headers"


def test_owned_files_contain_no_candidate_facts():
    """R5: public repo. Scan every owned file for private-fact vocabulary."""
    files = list(OWNED) + [ROOT / "targets" / "portals.json", ROOT / "docs" / "portals.md"]
    files += list((Path(__file__).parent / "fixtures" / "portals").glob("*"))
    pattern = re.compile(r"\b(visa|h-?1b|opt\b|stem opt|green card|sponsorship|salary floor|resume|my name)\b", re.I)
    hits = []
    for f in files:
        for n, line in enumerate(f.read_text("utf-8", errors="replace").splitlines(), 1):
            if pattern.search(line):
                hits.append((f.name, n))
    assert not hits, hits


@pytest.mark.parametrize("which", ["eightfold", "oracle", "sitemap"])
def test_requests_carry_only_the_generic_identity(fake_client, which):
    tr = fake_client.transport
    if which == "eightfold":
        tr.add("GET", "https://c.example.test/api/apply/v2/jobs[?]*", json_reply("eightfold_apply_v2_list.json"))
        tr.add("GET", "https://c.example.test/api/apply/v2/jobs/*", json_reply("eightfold_apply_v2_detail_1001.json"))
        EightfoldCollector().collect(Target("X", "eightfold", params={"host": "c.example.test", "domain": "d", "queries": ["q"]}),
                                     fake_client, ctx())
    elif which == "oracle":
        tr.add("GET", "https://c.example.test/hcmRestApi/*", json_reply("oracle_hcm_list.json"))
        OracleHcmCollector().collect(Target("X", "oracle_hcm", params={"host": "c.example.test", "site": "S", "queries": ["q"]}),
                                     fake_client, ctx())
    else:
        tr.add("GET", "https://c.example.test/sitemap.xml", xml_reply("sitemap_urlset.xml"))
        tr.add("GET", "https://c.example.test/*", html_reply("posting_100.html"))
        SitemapJsonLdCollector().collect(
            Target("X", "sitemap_jsonld", params={"sitemap_url": "https://c.example.test/sitemap.xml",
                                                  "url_include": ["/en/jobs/"]}), fake_client, ctx())
    calls = tr.calls
    assert calls
    for c in calls:
        assert c.method == "GET"  # read-only: nothing is ever posted (R1)
        keys = {k.lower() for k in c.headers}
        assert not keys & {"cookie", "authorization", "referer", "x-forwarded-for", "origin"}, c.headers
        assert c.headers["User-Agent"] == USER_AGENT
        assert re.fullmatch(r"JobScoutDirect/1\.0 \(personal job-search tool\)", USER_AGENT)
        assert c.body is None


def test_no_collector_submits_or_posts_anything():
    for path in OWNED:
        text = path.read_text("utf-8")
        assert not re.search(r"\.post\(|\"POST\"|'POST'|apply_url|submit", text, re.I), path.name


def test_portals_json_contains_no_secrets_or_credentials():
    text = (ROOT / "targets" / "portals.json").read_text("utf-8").lower()
    for bad in ("cookie", "bearer", "api_key", "password", "token=", "session="):
        assert bad not in text, bad
    json.loads(text)
