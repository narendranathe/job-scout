"""Time one scrape cycle on a large synthetic database, offline.

Run from the backend directory:

    python tools/bench_cycle.py                    # about 17,000 postings
    python tools/bench_cycle.py --postings 2000    # a quick look
    python tools/bench_cycle.py --profile          # where the time goes
    python tools/bench_cycle.py --digest out.json  # database and feed digests

The job boards are faked at the HTTP call, so the real scrapers, orchestrator,
scorer, database and export run. The first cycle fills an empty database. The
cycles that are timed then see the same boards again ("unchanged"), and the
last one sees a few postings added, edited and removed ("churn").

The time printed is processing time: a fake board answers at once and the pause
between companies is set to zero. The short pauses that let other writers in
while a board is stored are kept and also shown on their own.

With --digest the clock is fixed, so two versions of the code that store and
publish the same things print the same digests. Everything is written to a
temporary directory that is deleted afterwards.
"""
from __future__ import annotations

import argparse
import cProfile
import hashlib
import html
import io
import json
import logging
import os
import pstats
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

_BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
sys.path.insert(0, _BACKEND)

_HEALTH_SCRIPT = os.path.join(_BACKEND, os.pardir, ".github", "scripts", "check_feed_health.sh")

# Share of companies and of postings on each board type, roughly as published.
_BOARDS = (("greenhouse", 0.65), ("ashby", 0.25), ("lever", 0.10))

_RELEVANT_TITLES = (
    "Data Engineer", "Senior Data Engineer", "Machine Learning Engineer",
    "Analytics Engineer", "Data Platform Engineer", "Staff Data Engineer",
    "AI Engineer", "Data Scientist", "Quantitative Researcher", "MLOps Engineer",
)
_OTHER_TITLES = (
    "Account Executive", "Product Manager", "Software Engineer", "Product Designer",
    "Recruiter", "Customer Success Manager", "Financial Analyst", "Office Manager",
    "Site Reliability Engineer", "Frontend Engineer", "Legal Counsel", "Sales Engineer",
    "Security Engineer", "Marketing Lead", "Solutions Architect", "Data Center Technician",
)
_LEVELS = ("", "", "", "Senior ", "Staff ", "Lead ", "Principal ")
_LOCATIONS = (
    "Remote - US", "New York, NY", "San Francisco, CA", "London, UK", "Seattle, WA",
    "Austin, TX", "Chicago, IL", "Toronto, Canada", "Bengaluru, India", "Dublin, Ireland",
)
_WORDS = (
    "the team builds and you will work with our customers to own the product from "
    "design to launch we value clear writing careful review and steady delivery "
    "experience with large systems is expected you have shipped services that other "
    "people rely on per year performance impact growth partner across groups to plan "
    "measure and improve reliability quality security cost and speed of the platform"
).split()
_SKILLS = (
    "Python", "SQL", "Spark", "Kafka", "Airflow", "ETL", "data pipeline", "AWS", "Azure",
    "Databricks", "dbt", "Snowflake", "Docker", "Kubernetes", "Terraform", "PostgreSQL",
    "machine learning", "PyTorch", "Java", "C++", "distributed systems", "CI/CD",
)
_SPONSORSHIP = (
    "We are unable to sponsor visas for this position.",
    "Visa sponsorship is available for this role.",
    "We do sponsor visas, although not every role and candidate qualifies.",
    "Applicants must be authorized to work without sponsorship now or in the future.",
    "We are proud to sponsor local community events and conferences.",
    "This role is not eligible for visa sponsorship.",
    "Sponsorship: not available",
)
_BOILERPLATE = (
    "We are an equal opportunity employer and welcome applicants from every background. "
    "If you need an accommodation during the process, write to people@example.com. "
    "We comply with all laws in the U.S. and elsewhere, e.g. fair chance rules."
)


# --- the synthetic boards ------------------------------------------------------

def _sentence(rng: random.Random, skills: int) -> str:
    words = rng.choices(_WORDS, k=rng.randrange(9, 24))
    for _ in range(skills):
        words.insert(rng.randrange(len(words)), rng.choice(_SKILLS))
    return " ".join(words).capitalize() + "."


def _posting(rng: random.Random, number: int) -> dict:
    """One posting, before it is shaped for a board type."""
    relevant = rng.random() < 0.09
    title = rng.choice(_LEVELS) + rng.choice(_RELEVANT_TITLES if relevant else _OTHER_TITLES)
    blocks, size, target = [], 0, rng.randrange(3500, 9500)
    while size < target:
        skills = 1 if rng.random() < (0.5 if relevant else 0.08) else 0
        if rng.random() < 0.4:
            items = [_sentence(rng, skills) for _ in range(rng.randrange(3, 7))]
            blocks.append(("ul", items))
        else:
            items = [_sentence(rng, skills) for _ in range(rng.randrange(2, 6))]
            blocks.append(("p", items))
        size += sum(len(i) + 1 for i in items)
    if rng.random() < 0.55:
        low = rng.randrange(90, 240)
        blocks.append(("p", [f"The base salary range is ${low},000 - ${low + 60},000 USD."]))
    if rng.random() < 0.12:
        blocks.insert(rng.randrange(len(blocks)), ("p", [rng.choice(_SPONSORSHIP)]))
    if rng.random() < 0.3:
        blocks.append(("p", [_BOILERPLATE]))
    if rng.random() < 0.6:
        blocks.append(("p", ["Benefits & perks: health, dental & vision, 401(k) match."]))
    return {"id": number, "title": title, "location": rng.choice(_LOCATIONS),
            "blocks": blocks, "day": rng.randrange(1, 28)}


def _as_html(blocks: list) -> str:
    parts = []
    for tag, items in blocks:
        if tag == "ul":
            parts.append("<ul>" + "".join(f"<li>{html.escape(i)}</li>" for i in items) + "</ul>")
        else:
            parts.append("<p>" + html.escape(" ".join(items)) + "</p>")
    return "<div>" + "\n".join(parts) + "</div>"


def _as_plain(blocks: list) -> str:
    parts = []
    for tag, items in blocks:
        parts.append("\n".join(f"- {i}" for i in items) if tag == "ul" else " ".join(items))
    return "\n\n".join(parts)


def _payload(ats: str, postings: list[dict]) -> bytes:
    """The body the board's public API would answer with."""
    if ats == "greenhouse":
        data = {"jobs": [{
            "id": p["id"], "title": p["title"], "location": {"name": p["location"]},
            "departments": [{"name": "Engineering"}],
            "content": html.escape(_as_html(p["blocks"])),
            "updated_at": f"2026-12-{p['day']:02d}T10:00:00-05:00",
            "first_published": f"2026-12-{p['day']:02d}T09:00:00-05:00",
        } for p in postings]}
    elif ats == "ashby":
        data = {"jobs": [{
            "id": str(p["id"]), "title": p["title"], "location": p["location"],
            "department": "Engineering", "descriptionPlain": _as_plain(p["blocks"]),
            "publishedAt": f"2026-12-{p['day']:02d}T09:00:00.000+00:00",
        } for p in postings]}
    else:
        data = [{
            "id": str(p["id"]), "text": p["title"],
            "categories": {"location": p["location"], "team": "Engineering"},
            "descriptionPlain": _as_plain(p["blocks"]),
            "createdAt": 1_796_000_000_000 + p["day"] * 86_400_000,
            "hostedUrl": f"https://jobs.lever.co/bench/{p['id']}",
        } for p in postings]
    return json.dumps(data).encode("utf-8")


class Boards:
    """`postings` postings on `companies` boards, the same for the same seed."""

    def __init__(self, postings: int, companies: int, seed: int):
        rng = random.Random(seed)
        self.companies = []
        for ats, share in _BOARDS:
            for i in range(max(1, round(companies * share))):
                slug = f"{ats[:2]}-bench-{i}"
                self.companies.append({"name": f"Bench {ats} {i}", "ats": ats, "slug": slug,
                                       "tier": rng.choice((0, 1, 1, 2, 2, 3))})
        # Board sizes are uneven: a few large boards, many small ones.
        weights = [rng.paretovariate(1.3) for _ in self.companies]
        sizes = [max(1, int(postings * w / sum(weights))) for w in weights]
        sizes[sizes.index(max(sizes))] += postings - sum(sizes)
        number = 0
        self.postings = {}
        for company, size in zip(self.companies, sizes):
            self.postings[company["slug"]] = [_posting(rng, number + n) for n in range(size)]
            number += size
        self.total = number
        self._seed = seed
        self.render()

    def render(self) -> None:
        self.bodies = {c["slug"]: _payload(c["ats"], self.postings[c["slug"]])
                       for c in self.companies}

    def churn(self, share: float = 0.01) -> None:
        """Add, edit and remove about `share` of the postings."""
        rng = random.Random(self._seed + 1)
        number = 10_000_000
        for company in self.companies:
            board = self.postings[company["slug"]]
            kept = [p for p in board if rng.random() >= share]
            kept = [{**p, "blocks": p["blocks"] + [("p", ["This posting was edited."])]}
                    if rng.random() < share else p for p in kept]
            for _ in range(sum(rng.random() < share for _ in board)):
                kept.append(_posting(rng, number))
                number += 1
            self.postings[company["slug"]] = kept
        self.render()

    def answer(self, method: str, url: str, **kwargs):
        slug = url.rstrip("/").split("/")
        slug = slug[-2] if slug[-1] == "jobs" else slug[-1]
        return _Response(self.bodies[slug])


class _Response:
    status_code = 200
    headers: dict = {}

    def __init__(self, body: bytes):
        self._body = body

    def json(self):
        return json.loads(self._body)


# --- the clock -----------------------------------------------------------------

_FIXED_START = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


class _Clock:
    now = _FIXED_START


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _Clock.now if tz else _Clock.now.replace(tzinfo=None)


def _fix_clock() -> None:
    """Make every timestamp written from here on come from _Clock."""
    import alerts.scheduled
    import core.ingest
    import export_data
    import storage.db

    for module in (alerts.scheduled, core.ingest, export_data, storage.db):
        module.datetime = _FixedDatetime


# --- one cycle -----------------------------------------------------------------

class _Sleeps:
    """Counts the seconds the code under test asks to sleep."""

    def __init__(self):
        self.total = 0.0
        self._sleep = time.sleep
        time.sleep = self

    def __call__(self, seconds):
        self.total += seconds
        self._sleep(seconds)


def _run_cycle(db: str, out: str, sleeps: _Sleeps, previous_feed: str) -> dict:
    """The steps of the scheduled run that do not wait for a network."""
    from alerts import scheduled
    from core.scrape_orchestrator import run_scrape
    from export_data import export
    from storage.db import get_conn, get_stats

    steps = {}

    def timed(name, call):
        wall, cpu = time.perf_counter(), time.process_time()
        result = call()
        steps[name] = (time.perf_counter() - wall, time.process_time() - cpu)
        return result

    def scrape():
        conn = get_conn(db)
        try:
            return run_scrape(conn, mode="all")
        finally:
            conn.close()

    def health():
        if not (shutil.which("bash") and shutil.which("jq") and os.path.exists(_HEALTH_SCRIPT)):
            return
        env = {**os.environ, "NEW_FEED": out, "PREV_FEED": previous_feed,
               "STATS_FILE": "", "FORCE_COMMIT": "true"}
        subprocess.run(["bash", _HEALTH_SCRIPT], env=env, check=True,
                       stdout=subprocess.DEVNULL)

    slept = sleeps.total
    stats = timed("scrape", scrape)
    pauses = sleeps.total - slept
    timed("stats", lambda: get_stats(db))
    timed("export", lambda: export(db, out, cycle_counter=stats["cycle"]))
    timed("health check", health)
    timed("alerts", lambda: scheduled.send_alerts(db))
    if stats["errors"] or stats["bad_postings"]:
        raise SystemExit(f"the benchmark boards were not read cleanly: {stats}")
    return {"steps": steps, "pauses": pauses, "stats": stats,
            "wall": sum(w for w, _ in steps.values()),
            "cpu": sum(c for _, c in steps.values())}


def _report(label: str, run: dict) -> None:
    stats = run["stats"]
    print(f"\n{label}: {run['wall']:.2f} s wall, {run['cpu']:.2f} s CPU "
          f"({run['pauses']:.2f} s of the wall time is pauses for other writers)")
    print(f"  found {stats['found']}, new {stats['new']}, updated {stats['updated']}, "
          f"closed {stats['closed']}, shown {stats['visible']}")
    for name, (wall, cpu) in run["steps"].items():
        print(f"  {name:<13}{wall:8.2f} s wall {cpu:8.2f} s CPU")


# --- digests -------------------------------------------------------------------

def _database_digest(db: str) -> dict:
    """A digest of every table's rows.

    The text index is checked against the jobs table, so equal rows also mean
    that it finds the same things.
    """
    conn = sqlite3.connect(db)
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'jobs_fts%' "
        "ORDER BY name")]
    result = {}
    for table in tables:
        digest = hashlib.sha256()
        columns = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
        if table == "user_profile":
            # Filled in by SQLite's own clock when the schema is made, and not
            # touched by a scrape.
            columns = [c for c in columns if c not in ("created_at", "updated_at")]
        order = ", ".join(f'"{c}"' for c in columns)
        count = 0
        for row in conn.execute(f'SELECT {order} FROM "{table}" ORDER BY {order}'):
            digest.update(repr(tuple(row)).encode("utf-8"))
            count += 1
        result[table] = [count, digest.hexdigest()[:16]]
    # Raises when the index and the rows disagree.
    conn.execute("INSERT INTO jobs_fts(jobs_fts, rank) VALUES ('integrity-check', 1)")
    conn.close()
    return result


def _feed_digest(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


# --- main ------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--postings", type=int, default=17000)
    parser.add_argument("--companies", type=int, default=140)
    parser.add_argument("--cycles", type=int, default=3, help="unchanged cycles to time")
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--resume", action="store_true",
                        help="store a resume, so that scoring also compares text with it")
    parser.add_argument("--profile", action="store_true",
                        help="profile one more unchanged cycle and print the largest costs")
    parser.add_argument("--digest", metavar="FILE",
                        help="fix the clock and write database and feed digests to FILE")
    args = parser.parse_args()

    logging.basicConfig(level=logging.ERROR)
    os.environ["SCRAPE_DELAY"] = "0"
    os.environ.pop("SCRAPE_ONLY", None)
    os.environ.pop("SCRAPE_BROWSER", None)
    os.environ.pop("ENABLED_ATS", None)
    # A made-up address: nothing is sent, the delivery call is replaced below.
    os.environ["DISCORD_WEBHOOK_URL"] = "https://discord.invalid/bench"

    from alerts import scheduled
    from core import scrape_orchestrator
    from scrapers import utils
    from storage.db import get_conn, init_db, upsert_resume_version

    boards = Boards(args.postings, args.companies, args.seed)
    scrape_orchestrator.COMPANIES = boards.companies
    utils.requests.request = boards.answer
    scheduled._deliver = lambda webhook, payload: True
    if args.digest:
        _fix_clock()
    sleeps = _Sleeps()
    digests = {}

    with tempfile.TemporaryDirectory(prefix="jobscout-bench-") as tmp:
        db = os.path.join(tmp, "bench.db")
        out = os.path.join(tmp, "api-data.json")
        previous = os.path.join(tmp, "previous.json")
        os.environ["DB_PATH"] = db
        init_db(db)
        if args.resume:
            conn = get_conn(db)
            upsert_resume_version(conn, "bench", "Bench resume",
                                  " ".join(random.Random(3).choices(_WORDS, k=500)
                                           + list(_SKILLS)))
            conn.commit()
            conn.close()

        def cycle(label: str) -> dict:
            _Clock.now += timedelta(hours=2)
            if os.path.exists(out):
                shutil.copyfile(out, previous)
            run = _run_cycle(db, out, sleeps, previous)
            _report(label, run)
            if args.digest:
                digests[label] = {"feed": _feed_digest(out), "database": _database_digest(db)}
            return run

        print(f"{boards.total} postings on {len(boards.companies)} boards")
        cycle("first load")
        print(f"database {os.path.getsize(db) / 1e6:.0f} MB, feed {os.path.getsize(out) / 1e6:.1f} MB")
        runs = [cycle(f"unchanged {n}") for n in range(1, args.cycles + 1)]
        if args.profile:
            profile = cProfile.Profile()
            _Clock.now += timedelta(hours=2)
            profile.enable()
            _run_cycle(db, out, sleeps, out)
            profile.disable()
            for order in ("tottime", "cumulative"):
                text = io.StringIO()
                pstats.Stats(profile, stream=text).strip_dirs().sort_stats(order).print_stats(30)
                print(text.getvalue())
        boards.churn()
        cycle("churn")

    best = sorted(runs, key=lambda r: r["wall"])[len(runs) // 2]
    print(f"\nunchanged cycle, median of {len(runs)}: {best['wall']:.2f} s wall, "
          f"{best['cpu']:.2f} s CPU")
    if args.digest:
        with open(args.digest, "w") as f:
            json.dump(digests, f, indent=1, sort_keys=True)
        print(f"digests written to {args.digest}")


if __name__ == "__main__":
    main()
