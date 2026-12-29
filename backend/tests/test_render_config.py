"""Pins the deploy settings that keep the free Render database from being wiped.

Every redeploy of the Render service resets its SQLite file. Render redeploys
on each push to main, and the export bot pushes a data commit every few hours.
Three settings stop that:

* render.yaml has a build filter, so only changes that can alter the image
  redeploy the service (the Dockerfile copies only backend/).
* The bot's data commit message carries "[skip render]".
* Secrets are declared in render.yaml without values, so a Blueprint sync never
  overwrites what the owner typed into the Render dashboard.
"""
import os
import re
from fnmatch import fnmatchcase

import pytest
import yaml

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
RENDER_YAML = os.path.join(REPO_ROOT, "render.yaml")
DOCKERFILE = os.path.join(REPO_ROOT, "Dockerfile")
WORKFLOW = os.path.join(REPO_ROOT, ".github", "workflows", "scrape-and-deploy.yml")

# What the export bot commits (checked against the workflow below).
DATA_FILE = "frontend/public/api-data.json"

OWNER_SUPPLIED = ("API_SECRET", "OWNER_EMAIL", "ALLOWED_ORIGINS")


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def service():
    doc = yaml.safe_load(_read(RENDER_YAML))
    services = doc["services"]
    assert len(services) == 1
    return services[0]


def _matches(path, patterns):
    """True when ``path`` matches any glob. ``**`` crosses directories, as in
    Render's build filter. fnmatch's ``*`` also crosses directories, which is
    the same result for the plain ``dir/**`` patterns used here."""
    return any(fnmatchcase(path, pat) for pat in patterns)


def _dockerfile_copy_sources():
    sources = []
    for line in _read(DOCKERFILE).splitlines():
        parts = line.split()
        if not parts or parts[0].upper() != "COPY":
            continue
        args = [p for p in parts[1:] if not p.startswith("--")]
        sources.extend(args[:-1])
    return sources


def test_build_filter_exists_with_paths(service):
    build_filter = service.get("buildFilter")
    assert isinstance(build_filter, dict), "render.yaml needs a service-level buildFilter"
    paths = build_filter.get("paths")
    assert isinstance(paths, list) and paths
    assert "backend/**" in paths
    assert "Dockerfile" in paths
    assert "render.yaml" in paths


def test_build_filter_does_not_match_frontend_or_data_file(service):
    paths = service["buildFilter"]["paths"]
    assert not _matches(DATA_FILE, paths)
    assert not _matches("frontend/src/App.jsx", paths)
    assert not _matches("frontend/package.json", paths)
    assert not _matches("README.md", paths)
    assert not _matches("CHANGELOG.md", paths)
    assert not _matches("docs/direct-sourcing.md", paths)
    assert not _matches(".github/workflows/scrape-and-deploy.yml", paths)


def test_build_filter_matches_everything_the_image_is_built_from(service):
    paths = service["buildFilter"]["paths"]
    assert _matches("backend/server.py", paths)
    assert _matches("backend/requirements.txt", paths)
    assert _matches("backend/routes/admin_routes.py", paths)
    assert _matches("Dockerfile", paths)
    assert _matches("render.yaml", paths)
    # If the Dockerfile starts copying something else, the filter must cover it.
    for src in _dockerfile_copy_sources():
        probe = src.rstrip("/") + "/x" if src.endswith("/") else src
        assert _matches(probe, paths), "Dockerfile copies %s but buildFilter skips it" % src


def test_data_file_is_what_the_bot_commits():
    assert re.search(r"git add\s+%s\b" % re.escape(DATA_FILE), _read(WORKFLOW))


def _env_var(service, key):
    entries = [e for e in service["envVars"] if e.get("key") == key]
    assert len(entries) == 1, "%s must be declared exactly once in render.yaml" % key
    return entries[0]


@pytest.mark.parametrize("key", OWNER_SUPPLIED)
def test_owner_supplied_env_vars_have_no_value(service, key):
    entry = _env_var(service, key)
    assert entry.get("sync") is False
    assert "value" not in entry
    assert "generateValue" not in entry
    assert "fromDatabase" not in entry
    assert "fromService" not in entry


def test_existing_env_vars_keep_their_values(service):
    for key in ("DB_PATH", "FAST_INTERVAL", "SCRAPE_DELAY"):
        assert _env_var(service, key).get("value")


def test_data_commit_message_skips_render_and_ci():
    text = _read(WORKFLOW)
    commits = re.findall(r'git commit -m "(data: [^"]*)"', text)
    assert len(commits) == 1
    assert "[skip ci]" in commits[0]
    assert "[skip render]" in commits[0]
