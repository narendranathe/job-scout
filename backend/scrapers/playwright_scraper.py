"""
Playwright-based scraper for quant/HFT firms that block standard HTTP scrapers.

These companies use custom career portals (not Greenhouse/Lever/Ashby) and
require a real browser session to render job listings.

Usage:
    from scrapers.playwright_scraper import scrape_all_playwright
    jobs = scrape_all_playwright()
"""
import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Generator

from scrapers.utils import USER_AGENT, FetchResult, ScrapeError, parse_posted_date

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Target company definitions
# ---------------------------------------------------------------------------

PLAYWRIGHT_TARGETS = [
    {
        "name": "Jane Street",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.janestreet.com/join-jane-street/open-roles/",
        "job_container": ".opportunity-row, .job-listing, [data-role]",
        "title_selector": ".opportunity-title, .job-title, h3",
        "link_selector": "a[href]",
    },
    {
        "name": "Two Sigma",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://careers.twosigma.com/careers/JobList",
        "job_container": ".job-list-item, .career-row, tr[data-job]",
        "title_selector": ".job-title, td.position, a.job-link",
        "link_selector": "a[href]",
    },
    {
        "name": "HRT",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.hudsonrivertrading.com/careers/",
        "job_container": ".job-item, .opening-row, .career-position",
        "title_selector": ".job-title, .position-title, h3",
        "link_selector": "a[href]",
    },
    {
        "name": "D.E. Shaw",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.deshaw.com/careers/choose-your-path",
        "job_container": ".position-item, .job-card, .opening",
        "title_selector": ".position-title, .job-name, h4",
        "link_selector": "a[href]",
    },
    {
        "name": "AQR",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://careers.aqr.com/jobs",
        "job_container": ".job-result, .position-row, li.opening",
        "title_selector": ".job-title, .position-name, a.job-link",
        "link_selector": "a[href]",
    },
    {
        "name": "Jump Trading",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.jumptrading.com/careers/",
        "job_container": ".job-row, .career-item, .opening-card",
        "title_selector": ".job-title, .role-title, h3",
        "link_selector": "a[href]",
    },
    # ── Expanded quant/HFT/market-maker coverage ──
    {
        "name": "Citadel Securities",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.citadelsecurities.com/careers/open-positions/",
        "job_container": ".job-listing, .position-card, [data-job], .opportunity-item",
        "title_selector": ".job-title, .position-title, h3, h4",
        "link_selector": "a[href]",
    },
    {
        "name": "SIG",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://careers.sig.com/job-search",
        "job_container": ".job-result, .career-listing, .vacancy-row, tr[class*='job']",
        "title_selector": ".job-title, .position-name, h3, td.title",
        "link_selector": "a[href]",
    },
    {
        "name": "IMC Trading",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://careers.imc.com/us/en/search-results",
        "job_container": ".job-listing, .phenom-card, li[class*='job'], .job-item",
        "title_selector": ".job-title, .card-title, h3, .position-title",
        "link_selector": "a[href]",
    },
    {
        "name": "Bridgewater Associates",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.bridgewater.com/career-opportunities/open-roles",
        "job_container": ".job-card, .role-card, .opening-row, [class*='position']",
        "title_selector": ".job-title, .role-title, h3, h4",
        "link_selector": "a[href]",
    },
    {
        "name": "Flow Traders",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.flowtraders.com/careers/vacancies",
        "job_container": ".vacancy-item, .job-listing, .career-item, article[class*='job']",
        "title_selector": ".vacancy-title, .job-title, h3, h2",
        "link_selector": "a[href]",
    },
    {
        "name": "Tower Research Capital",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.tower-research.com/open-positions",
        "job_container": ".position-row, tr.job-row, .opening-item, li[class*='position']",
        "title_selector": "td.position-title, .job-title, a, h3",
        "link_selector": "a[href]",
    },
    {
        "name": "Millennium Management",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.mlp.com/careers/",
        "job_container": ".job-listing, .vacancy-card, .position-item, [class*='career']",
        "title_selector": ".job-title, .position-title, h3, h4",
        "link_selector": "a[href]",
    },
    # ── Non-Workday finance firms ──
    {
        "name": "Optiver",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://optiver.com/working-at-optiver/career-opportunities/",
        "job_container": ".job-listing, .vacancy-item, [class*='job'], article[class*='position']",
        "title_selector": ".job-title, h3, .vacancy-title, .position-title",
        "link_selector": "a[href]",
    },
    {
        "name": "BlackRock",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://careers.blackrock.com/job-search",
        "job_container": ".job-result, .job-card, [class*='job-listing'], li[class*='job']",
        "title_selector": ".job-title, h3, h2, .position-title",
        "link_selector": "a[href]",
    },
    {
        "name": "Morgan Stanley",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.morganstanley.com/people-opportunities/careers",
        "job_container": ".job-listing, .opportunity-card, [class*='position'], li[class*='job']",
        "title_selector": ".job-title, h3, h4, .position-title",
        "link_selector": "a[href]",
    },
    # ── Big Tech (proprietary portals) ──
    {
        "name": "Apple",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://jobs.apple.com/en-us/search?team=apps-and-frameworks-SFTWR-AF,machine-learning-and-ai-MLAI,devops-and-site-reliability-DOPS",
        "job_container": "[class*='table-col'], .table-row, [data-row-id], li[class*='result']",
        "title_selector": "[class*='table-col-1'] a, .job-title, h3",
        "link_selector": "a[href*='/details/']",
    },
    {
        "name": "Google",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.google.com/about/careers/applications/jobs/results/?q=data+engineer&employment_type=FULL_TIME",
        "job_container": "li[class*='lLd3Je'], .sMn82b, [jsname='N818Id']",
        "title_selector": "h3[class*='QJPWVe'], .job-title, h3",
        "link_selector": "a[href*='/jobs/results/']",
    },
    {
        "name": "Amazon",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.amazon.jobs/en/search?base_query=data+engineer&category%5B%5D=software-development",
        "job_container": ".job-tile, [class*='job-tile'], .result",
        "title_selector": "h3.job-title, .job-title, h3",
        "link_selector": "a[href*='/jobs/']",
    },
    {
        "name": "Meta",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.metacareers.com/jobs/?offices[]=Remote&q=data+engineer",
        "job_container": "._9ata, [class*='_8g0h'], div[role='listitem']",
        "title_selector": "._8muv, .job-title, h2, h3",
        "link_selector": "a[href*='/jobs/']",
    },
    {
        "name": "Goldman Sachs",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://www.goldmansachs.com/careers/students/programs-and-internships",
        "job_container": ".program-card, .career-card, [class*='program'], li[class*='result']",
        "title_selector": ".program-title, .card-title, h3, h4",
        "link_selector": "a[href]",
    },
    {
        "name": "Bloomberg",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://careers.bloomberg.com/job/search?category=Engineering",
        "job_container": ".job-listing, .job-item, [class*='job-result'], li[class*='job']",
        "title_selector": ".job-title, h3, h2, .position-title",
        "link_selector": "a[href*='/job/']",
    },
    {
        "name": "JP Morgan Chase",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://jobs.jpmorganchase.com/search?keyword=data+engineer",
        "job_container": ".job-listing, .opportunity-row, [class*='job-card'], li[class*='job']",
        "title_selector": ".job-title, h3, .position-title",
        "link_selector": "a[href*='/job/']",
    },
    {
        "name": "OpenAI",
        "ats": "custom",
        "tier": "platinum",
        "url": "https://openai.com/careers/",
        "job_container": "[class*='PostingCard'], .job-listing, [data-id], li[class*='job']",
        "title_selector": "[class*='PostingTitle'], h3, .job-title",
        "link_selector": "a[href*='/careers/']",
    },
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_external_id(company_name: str, title: str, url: str) -> str:
    """Generate a stable, deterministic external_id for a Playwright-scraped job.

    Format: pw-<company-slug>-<8-char-hash>
    The hash is computed from (company, title, url) so the same job always
    gets the same id across scrape runs, enabling deduplication via upsert.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", company_name.lower()).strip("-")
    payload = f"{company_name.lower()}|{title.lower()}|{url.lower()}"
    digest = hashlib.sha256(payload.encode()).hexdigest()[:8]
    return f"pw-{slug}-{digest}"


# ---------------------------------------------------------------------------
# Core scrape functions
# ---------------------------------------------------------------------------


class BrowserUnavailable(ScrapeError):
    """The browser could not be started on this machine.

    This says nothing about any company's board (no Chromium installed, for
    example), so a sweep stops on it instead of marking every target failed.
    """


def fetch_playwright_company(target: dict) -> FetchResult:
    """Scrape one company's career page using Playwright.

    Raises BrowserUnavailable (a ScrapeError) when the browser cannot start,
    and ScrapeError when the page fails to load. Returns complete=False when
    no postings were extracted: an empty result from a rendered page is more
    likely a render failure than an empty board. Raises ImportError if
    playwright is not installed.
    """
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    name = target["name"]
    jobs: list[dict] = []

    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:
                raise BrowserUnavailable(f"Playwright [{name}] could not start a browser: {exc}",
                                         company=name, ats="playwright") from exc
            try:
                context = browser.new_context(user_agent=USER_AGENT)
                page = context.new_page()
                page.goto(target["url"], timeout=30_000, wait_until="networkidle")
                page.wait_for_timeout(2_000)  # let JS finish rendering

                containers = page.query_selector_all(target["job_container"])
                if not containers:
                    log.warning("[%s] No job containers found with selector: %s",
                                name, target["job_container"])

                for container in containers:
                    job = _extract_job(container, target)
                    if job:
                        jobs.append(job)
            finally:
                browser.close()
    except ScrapeError:
        raise
    except Exception as exc:
        raise ScrapeError(f"Playwright [{name}] failed: {exc}",
                          company=name, ats="playwright") from exc

    log.info("[%s] scraped %d jobs", name, len(jobs))
    return FetchResult(jobs, complete=bool(jobs))


def _extract_job(container, target: dict) -> dict | None:
    """Build one job dict from a listing element; None if it has no title."""
    try:
        title_el = container.query_selector(target["title_selector"])
        title = (title_el.inner_text().strip() if title_el else "").strip()
        if not title:
            return None

        link_el = container.query_selector(target["link_selector"])
        href = ""
        if link_el:
            href = link_el.get_attribute("href") or ""
            if href.startswith("/"):
                from urllib.parse import urlparse  # noqa: PLC0415
                parsed = urlparse(target["url"])
                href = f"{parsed.scheme}://{parsed.netloc}{href}"

        job_url = href or target["url"]

        # Try to lift a posted date from the card's visible text. Custom
        # portals rarely surface a structured field, but many render
        # "N days ago" or "2026-04-12" next to the title.
        try:
            card_text = container.inner_text() or ""
        except Exception:
            card_text = ""

        return {
            "external_id": _make_external_id(target["name"], title, job_url),
            "title": title,
            "company": target["name"],
            "location": "",
            "department": "",
            "description": title,  # full description requires a second page load
            "url": job_url,
            "ats": target["ats"],
            "tier": target["tier"],
            "is_remote": 0,
            "posted_at": parse_posted_date(card_text),
            "ats_published_at": None,
            "salary_min": 0,
            "salary_max": 0,
        }
    except Exception as exc:
        log.warning("[%s] listing parse error: %s", target.get("name", "?"), exc)
        return None


def scrape_playwright_company(target: dict) -> list[dict]:
    """Scrape one company's career page; a failed page yields an empty list.

    Raises ImportError if playwright is not installed.
    """
    try:
        return fetch_playwright_company(target).jobs
    except ScrapeError as exc:
        log.error("[%s] Playwright error: %s", target["name"], exc)
        return []


@dataclass
class PlaywrightSweep:
    """Outcome of reading every Playwright target once.

    ``complete`` holds the names whose board was read in full. ``incomplete``
    names came back with a partial or empty read, ``failed`` names raised. The
    jobs of every target are in ``jobs``, whatever its outcome.
    """

    jobs: list[dict] = field(default_factory=list)
    complete: set[str] = field(default_factory=set)
    incomplete: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)


def fetch_all_playwright(targets: list[dict] | None = None) -> PlaywrightSweep:
    """Read all Playwright targets and report, per company, how it went.

    Unlike scrape_all_playwright() this does not hide a failed page behind an
    empty list: the caller can tell a read board from one it could not read.
    Raises ImportError when playwright is not installed and BrowserUnavailable
    when no browser can start: both mean the sweep cannot run at all.
    """
    targets = targets if targets is not None else PLAYWRIGHT_TARGETS
    sweep = PlaywrightSweep()
    for target in targets:
        name = target.get("name", "?")
        try:
            result = fetch_playwright_company(target)
        except (ImportError, BrowserUnavailable):
            raise
        except Exception as exc:  # ScrapeError, or anything the page threw
            log.error("[%s] Playwright error: %s", name, exc)
            sweep.failed.add(name)
            continue
        sweep.jobs.extend(result.jobs)
        (sweep.complete if result.complete else sweep.incomplete).add(name)
    return sweep


def scrape_all_playwright(targets: list[dict] | None = None) -> list[dict]:
    """Scrape all Playwright targets and return a flat list of raw job dicts.

    Args:
        targets: Override the default PLAYWRIGHT_TARGETS list (useful for tests).

    Returns:
        List of raw job dicts ready for scoring + upsert.

    Note:
        If playwright is not installed this raises ImportError immediately —
        the caller in main.py wraps this in try/except and logs a warning.
    """
    targets = targets if targets is not None else PLAYWRIGHT_TARGETS
    all_jobs: list[dict] = []
    for target in targets:
        try:
            jobs = scrape_playwright_company(target)
            all_jobs.extend(jobs)
        except Exception as exc:
            log.error("[%s] failed: %s", target.get("name", "?"), exc)
    return all_jobs
