"""The shipped code must not depend on who wrote it.

Covers the configurable vault filename prefix (``VAULT_OWNER_PREFIX``,
``VAULT_NAME_PREFIXES``, ``VAULT_ROLE_FIRST_PREFIXES``), the neutral template
in ``config/profile.py``, and the removal of the personal resume guide.

Personal-name tokens are built by concatenation so this file does not match
its own scan.
"""
import os
import re
import subprocess

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

VAULT_ENV = ("VAULT_OWNER_PREFIX", "VAULT_NAME_PREFIXES", "VAULT_ROLE_FIRST_PREFIXES")

# Same skip list as tests/test_repo_hygiene.py.
SKIP_DIR_PARTS = ("__pycache__", "resume_vault", "node_modules")
SKIP_PATH_FRAGMENTS = ("tests/fixtures/",)
SCAN_ROOTS = ("backend/", "frontend/src/")

PERSONAL_NAME_RE = re.compile("|".join(("Nar" + "en", "Ed" + "ara")))


@pytest.fixture
def clean_vault_env(monkeypatch):
    for name in VAULT_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def jordan_env(monkeypatch):
    monkeypatch.setenv("VAULT_OWNER_PREFIX", "Jordan")
    monkeypatch.setenv("VAULT_NAME_PREFIXES", "Jordan_Lee_,Lee_Jordan_,JordanLee,Jordan_,Jordan")
    monkeypatch.setenv("VAULT_ROLE_FIRST_PREFIXES", "Jo_,Jo")
    return monkeypatch


# --- prefix helpers ---------------------------------------------------------

def test_default_owner_prefix_is_resume(clean_vault_env):
    from storage.resume_vault import (
        canonical_filename,
        name_prefixes,
        owner_prefix,
        parse_resume_filename,
    )

    assert owner_prefix() == "Resume"
    assert canonical_filename("Stripe", "Analytics Engineer") == "Resume_Stripe_AE.pdf"
    assert canonical_filename("Goldman Sachs").startswith("Resume_")

    parsed = parse_resume_filename("Resume_Stripe_DE.pdf")
    assert parsed["company"] == "Stripe"
    assert parsed["role"] == "Data Engineer"
    assert parsed["version_key"] == "stripe_de"

    # Nothing but the generic prefixes is configured by default.
    assert {p for p, _ in name_prefixes()} == {"Resume_", "Resume", "CV_"}
    assert all(role_first is False for _, role_first in name_prefixes())


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Ana María!", "AnaMara"),
        ("Jordan", "Jordan"),
        ("Jo-Ann", "Jo-Ann"),
        ("Jordan_Lee", "JordanLee"),
        ("  Jordan  ", "Jordan"),
        ("", "Resume"),
        ("   ", "Resume"),
        ("!!!", "Resume"),
        ("___", "Resume"),
    ],
)
def test_owner_prefix_from_env_is_sanitised(clean_vault_env, raw, expected):
    from storage.resume_vault import owner_prefix

    clean_vault_env.setenv("VAULT_OWNER_PREFIX", raw)
    assert owner_prefix() == expected
    assert re.fullmatch(r"[A-Za-z0-9-]+", owner_prefix())


def test_canonical_filename_uses_owner_prefix(clean_vault_env):
    from storage.resume_vault import canonical_filename

    clean_vault_env.setenv("VAULT_OWNER_PREFIX", "Jordan")
    assert canonical_filename("Stripe", "Analytics Engineer") == "Jordan_Stripe_AE.pdf"
    assert canonical_filename("Goldman Sachs") == "Jordan_Goldman_Sachs.pdf"
    assert canonical_filename("Meta") == "Jordan_Meta.pdf"
    assert canonical_filename("Meta", ext=".docx") == "Jordan_Meta.docx"


def test_canonical_filename_round_trips_through_the_parser(clean_vault_env):
    from storage.resume_vault import canonical_filename, parse_resume_filename

    clean_vault_env.setenv("VAULT_OWNER_PREFIX", "Jordan")
    parsed = parse_resume_filename(canonical_filename("Stripe", "Data Engineer"))
    assert parsed["company"] == "Stripe"
    assert parsed["role"] == "Data Engineer"


def test_name_prefixes_from_env_are_stripped_and_role_first_honoured(jordan_env):
    from storage.resume_vault import name_prefixes, parse_resume_filename

    prefixes = dict(name_prefixes())
    assert prefixes["Jordan_Lee_"] is False
    assert prefixes["Jordan_"] is False
    assert prefixes["Jordan"] is False
    assert prefixes["Jo_"] is True
    assert prefixes["Jo"] is True

    lengths = [len(p) for p, _ in name_prefixes()]
    assert lengths == sorted(lengths, reverse=True)

    role_first = parse_resume_filename("Jo_DE_affirm.pdf")
    assert role_first["role"] == "Data Engineer"
    assert role_first["company"] == "Affirm"
    assert role_first["version_key"] == "affirm_de"

    company_first = parse_resume_filename("Jordan_Lee_Disney_Ad_Platforms.docx")
    assert company_first["company"] == "Disney"
    assert company_first["role"] == "Ad Platforms"


def test_default_prefixes_strip_resume_and_cv(jordan_env):
    from storage.resume_vault import parse_resume_filename

    # The generic prefixes stay active whatever the owner configures.
    for name in ("Resume_Stripe_DE.pdf", "CV_Stripe_DE.pdf"):
        parsed = parse_resume_filename(name)
        assert parsed["company"] == "Stripe", name
        assert parsed["role"] == "Data Engineer", name
        assert parsed["version_key"] == "stripe_de", name


def test_default_prefixes_strip_cv_without_any_env(clean_vault_env):
    from storage.resume_vault import parse_resume_filename

    parsed = parse_resume_filename("CV_Stripe_DE.pdf")
    assert parsed["company"] == "Stripe"
    assert parsed["role"] == "Data Engineer"


def test_prefix_lists_ignore_blanks_and_whitespace(clean_vault_env):
    from storage.resume_vault import name_prefixes

    clean_vault_env.setenv("VAULT_NAME_PREFIXES", " Sam_ , ,Sam ,")
    clean_vault_env.setenv("VAULT_ROLE_FIRST_PREFIXES", "")
    got = dict(name_prefixes())
    assert got["Sam_"] is False
    assert got["Sam"] is False
    assert "" not in got
    assert all(p.strip() == p and p for p in got)


def test_prefix_lists_are_read_at_call_time(clean_vault_env):
    from storage.resume_vault import name_prefixes

    before = {p for p, _ in name_prefixes()}
    clean_vault_env.setenv("VAULT_NAME_PREFIXES", "Sam_")
    after = {p for p, _ in name_prefixes()}
    assert "Sam_" not in before
    assert "Sam_" in after


# Every case below parsed the same way with the previous hard-coded name table.
JORDAN_CASES = [
    # (filename, company, role, version_key, job_id)
    ("Jordan_GS_DE.pdf", "Goldman Sachs", "Data Engineer", "gs_de", None),
    ("Jordan_Lee_Disney_Ad_Platforms.docx", "Disney", "Ad Platforms", "disney_ad_platforms", None),
    ("Jo_DE_affirm.pdf", "Affirm", "Data Engineer", "affirm_de", None),
    ("JoML.pdf", "Standard", "ML Engineer", "standard_ml", None),
    ("Jo_DE.pdf", "Standard", "Data Engineer", "standard_de", None),
    ("JoDE_affirm.pdf", "Affirm", "Data Engineer", "affirm_de", None),
    ("JordanGS.pdf", "Goldman Sachs", None, "gs", None),
    ("JordanGS_DE.pdf", "Goldman Sachs", "Data Engineer", "gs_de", None),
    ("Jordan_Meta.pdf", "Meta", None, "meta", None),
    ("Lee_Jordan_Foo.pdf", "Foo", None, "foo", None),
    ("JordanLeeFoo.pdf", "Foo", None, "foo", None),
    ("Jordan_MS_240.pdf", "Morgan Stanley", None, "ms", "240"),
    ("Jordan_Goldman_Sachs_DE.pdf", "Goldman Sachs", "Data Engineer", "goldman_sachs_de", None),
    # Glued prefixes only fire when a tag follows, so bare names are kept.
    ("Jordan.pdf", "Jordan", None, "jordan", None),
    ("Jo.pdf", "Jo", None, "jo", None),
    # The glued guard: lowercase or a space after the prefix is not a tag.
    ("Jordana_Foo.pdf", "Jordana", "Foo", "jordana_foo", None),
    ("Jordan Lee_Foo.pdf", "Jordan Lee", "Foo", "jordan_lee_foo", None),
    ("bloomberg ai.pdf", "Bloomberg Ai", None, "bloomberg_ai", None),
]


@pytest.mark.parametrize("filename, company, role, version_key, job_id", JORDAN_CASES)
def test_parser_cases_with_fictional_prefixes(jordan_env, filename, company, role, version_key, job_id):
    from storage.resume_vault import parse_resume_filename

    parsed = parse_resume_filename(filename)
    assert parsed["company"] == company
    assert parsed["role"] == role
    assert parsed["version_key"] == version_key
    assert parsed["job_id"] == job_id


def test_longest_prefix_wins(clean_vault_env):
    from storage.resume_vault import parse_resume_filename

    clean_vault_env.setenv("VAULT_OWNER_PREFIX", "Sam")
    clean_vault_env.setenv("VAULT_NAME_PREFIXES", "Sam_Rivera_")
    parsed = parse_resume_filename("Sam_Rivera_Stripe_DE.pdf")
    assert parsed["company"] == "Stripe"
    assert parsed["role"] == "Data Engineer"


# --- personal names ---------------------------------------------------------

def _in_git_checkout():
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "true"


def _skipped(path):
    parts = path.split("/")
    if any(part in SKIP_DIR_PARTS for part in parts):
        return True
    if any(frag in path for frag in SKIP_PATH_FRAGMENTS):
        return True
    return ".db" in parts[-1]


def _scan_candidates():
    """Repo-relative paths under backend/ and frontend/src/.

    Inside a git checkout only the files git lists are returned, so the local
    database and stored resumes are never read. Outside a checkout the same
    roots are walked on disk with the same skip list.
    """
    if _in_git_checkout():
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", "backend", "frontend/src"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, check=True,
        )
        paths = [p for p in out.stdout.split("\0") if p]
    else:
        paths = []
        for root in SCAN_ROOTS:
            for dirpath, dirnames, filenames in os.walk(os.path.join(REPO_ROOT, root)):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_PARTS]
                for fname in filenames:
                    full = os.path.join(dirpath, fname)
                    paths.append(os.path.relpath(full, REPO_ROOT).replace(os.sep, "/"))
    return [
        p for p in sorted(set(paths))
        if not _skipped(p) and os.path.isfile(os.path.join(REPO_ROOT, p))
    ]


def test_no_personal_names_in_backend_or_frontend_src():
    candidates = _scan_candidates()
    assert any(p.startswith("backend/storage/") for p in candidates), "scan found no backend files"
    assert any(p.startswith("frontend/src/") for p in candidates), "scan found no frontend files"

    hits = []
    for path in candidates:
        with open(os.path.join(REPO_ROOT, path), "rb") as fh:
            data = fh.read()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            if PERSONAL_NAME_RE.search(line):
                hits.append("%s:%d: %s" % (path, lineno, line.strip()[:100]))
    assert not hits, "personal names found:\n" + "\n".join(hits)


# --- profile template -------------------------------------------------------

def test_profile_template_is_neutral():
    from config import profile

    assert profile.PROFILE["needs_sponsorship"] is False
    assert profile.PROFILE["preferred_locations"] == ["Remote"]

    with open(profile.__file__, encoding="utf-8") as fh:
        text = fh.read()
    for word in ("dallas", "plano", "austin", "texas"):
        assert word not in text.lower(), word
    assert not re.search(r"\btx\b", text, re.IGNORECASE)


def test_profile_company_examples_are_short_and_labelled():
    from config import profile

    examples = profile.PROFILE["_dream_companies_reference"]
    assert 1 <= len(examples) <= 5
    with open(profile.__file__, encoding="utf-8") as fh:
        text = fh.read()
    assert "example" in text.lower()


def test_profile_docstring_points_to_profile_import():
    from config import profile

    doc = profile.__doc__ or ""
    assert "legacy keyword scorer" in doc
    assert "alerts" in doc
    assert "profile graph" in doc
    assert "python backend/cli.py profile import" in doc
    assert "personal profile" not in doc.lower()


def test_resume_md_removed():
    if _in_git_checkout():
        out = subprocess.run(
            ["git", "ls-files", "--", "resume.md"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=True,
        )
        assert out.stdout.strip() == ""
    else:
        assert not os.path.exists(os.path.join(REPO_ROOT, "resume.md"))
