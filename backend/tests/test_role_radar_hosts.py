"""Role Radar publishes only job links from approved public boards, and one
unapproved link fails its whole index. Every board JobScout is configured to
read must therefore be on that list, or the next posting from it breaks the run.
"""
import ast
import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(_REPO, "backend"))

from config.companies import COMPANIES  # noqa: E402


def _approved_hosts():
    """Read the HOSTS literal from radar.py without importing it (it needs
    libraries the backend does not install)."""
    path = os.path.join(_REPO, "projects", "role-radar", "radar.py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "HOSTS" for t in node.targets):
            return set(ast.literal_eval(node.value))
    raise AssertionError("HOSTS not found in projects/role-radar/radar.py")


HOSTS = _approved_hosts()

# The hosts each scraper's job links can use.
_SHARED = {
    "greenhouse": {"boards.greenhouse.io", "job-boards.greenhouse.io",
                   "job-boards.eu.greenhouse.io"},
    "ashby": {"jobs.ashbyhq.com"},
    "lever": {"jobs.lever.co"},
    "smartrecruiters": {"jobs.smartrecruiters.com"},
}


def test_shared_board_hosts_are_approved():
    used = {c["ats"] for c in COMPANIES if c["ats"] in _SHARED}
    missing = sorted({h for ats in used for h in _SHARED[ats]} - HOSTS)
    assert not missing, f"add to HOSTS in projects/role-radar/radar.py: {missing}"


def test_every_configured_workday_site_is_approved():
    sites = {f"{c['slug']}.{c['wd_instance']}.myworkdayjobs.com"
             for c in COMPANIES if c["ats"] == "workday"}
    assert sites
    missing = sorted(sites - HOSTS)
    assert not missing, f"add to HOSTS in projects/role-radar/radar.py: {missing}"
