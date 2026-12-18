"""Repository hygiene checks.

These tests keep the tracked source free of editor-tool references, process
labels, personal names, decorative emoji and other leftovers. Every forbidden
pattern is built by string concatenation so this file does not match itself.
"""
import os
import re
import subprocess

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

# Roots that are scanned. Directories end with "/".
ROOTS = (
    "backend/",
    "frontend/src/",
    "frontend/index.html",
    "frontend/vite.config.js",
    "frontend/.env.example",
    ".github/",
    "README.md",
    "CHANGELOG.md",
)

SKIP_DIR_PARTS = ("__pycache__", "resume_vault", "node_modules")
SKIP_PATH_FRAGMENTS = ("tests/fixtures/",)

# The docstring of this file is rewritten in a parallel change; delete the entry afterwards.
CLEANED_ELSEWHERE = ('backend/tests/test_roster_routes.py',)

# Workflow file that is rewritten by a later change; it is left out of the emoji scan.
EMOJI_EXEMPT = ('.github/workflows/scrape-and-deploy.yml',)

EMOJI_RANGES = (
    (0x1F300, 0x1FAFF),
    (0x2600, 0x27BF),
    (0x2B00, 0x2BFF),
    (0xFE0F, 0xFE0F),
)


def _in_git_checkout():
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "true"


def _git_ls_files():
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, check=True,
    )
    return [p for p in out.stdout.split("\0") if p]


def _skipped(path):
    parts = path.split("/")
    if any(part in SKIP_DIR_PARTS for part in parts):
        return True
    if any(frag in path for frag in SKIP_PATH_FRAGMENTS):
        return True
    name = parts[-1]
    if ".db" in name:
        return True
    return False


def _under_roots(path, roots):
    for root in roots:
        if root.endswith("/"):
            if path.startswith(root):
                return True
        elif path == root:
            return True
    return False


def tracked_files(roots=ROOTS):
    """Return repo-relative paths (forward slashes) of files under ``roots``.

    Inside a git checkout this lists what ``git ls-files`` reports, so untracked
    local files never affect the result. Outside a checkout it walks the same
    roots on disk and applies the same skip list.
    """
    if _in_git_checkout():
        candidates = _git_ls_files()
    else:
        candidates = []
        for root in roots:
            abs_root = os.path.join(REPO_ROOT, root)
            if os.path.isfile(abs_root):
                candidates.append(root)
            elif os.path.isdir(abs_root):
                for dirpath, dirnames, filenames in os.walk(abs_root):
                    dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_PARTS]
                    for fname in filenames:
                        full = os.path.join(dirpath, fname)
                        candidates.append(os.path.relpath(full, REPO_ROOT).replace(os.sep, "/"))
    result = []
    for path in sorted(set(candidates)):
        if not _under_roots(path, roots) or _skipped(path):
            continue
        if not os.path.isfile(os.path.join(REPO_ROOT, path)):
            continue
        result.append(path)
    return result


def _read_text(path):
    full = os.path.join(REPO_ROOT, path)
    with open(full, "rb") as fh:
        data = fh.read()
    if b"\0" in data:
        return None
    return data.decode("utf-8", errors="replace")


def _find(patterns, skip=()):
    hits = []
    for path in tracked_files():
        if path in skip:
            continue
        text = _read_text(path)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pat in patterns:
                if pat.search(line):
                    hits.append("%s:%d: %s" % (path, lineno, line.strip()[:120]))
                    break
    return hits


def _read_root(name):
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def test_no_tooling_file_references():
    patterns = [
        re.compile(re.escape("CLAUDE" + ".md")),
        re.compile(re.escape("AGENTS" + ".md")),
        re.compile(re.escape("UBIQUITOUS" + "_LANGUAGE")),
        re.compile(re.escape("super" + "powers")),
        re.compile(re.escape("claude" + ".ai/code")),
    ]
    hits = _find(patterns)
    assert not hits, "tooling references found:\n" + "\n".join(hits)


def test_no_process_labels_in_source():
    patterns = [
        re.compile(re.escape("tech-debt" + " #")),
        re.compile("PRD" + r" #\d"),
    ]
    hits = _find(patterns, skip=CLEANED_ELSEWHERE)
    assert not hits, "process labels found:\n" + "\n".join(hits)


def test_bulk_upload_examples_have_no_personal_names():
    paths = (
        "frontend/src/components/BulkUploadHelpCard.jsx",
        "backend/tools/bulk_upload_to_render.py",
    )
    names = ("jay" + "anth", "lanki" + "palli", "naru_" + "kiran", "sai_" + "maruthi", "si" + "va")
    for path in paths:
        text = _read_text(path)
        for name in names:
            assert name not in text.lower(), "%s contains %r" % (path, name)
        assert "^Draft_" in text, "%s should use the generic ^Draft_ example" % path


def test_gitignore_covers_sqlite_sidecars():
    lines = [ln.strip() for ln in _read_root(".gitignore").splitlines()]
    assert "*.db-wal" in lines
    assert "*.db-shm" in lines


def test_gitignore_has_no_personal_lines():
    text = _read_root(".gitignore")
    assert "resume_" + "narendranath" not in text
    assert ".claude" + "-memory" not in text


def test_routes_is_a_regular_package():
    routes = os.path.join(REPO_ROOT, "backend", "routes")
    assert os.path.isfile(os.path.join(routes, "__init__.py"))
    assert not os.path.exists(os.path.join(routes, "routes__init__.py"))


def test_readme_does_not_link_specs():
    assert ("specs" + "/README.md") not in _read_root("README.md")


def test_no_emoji_in_source():
    hits = []
    for path in tracked_files():
        if path in EMOJI_EXEMPT:
            continue
        text = _read_text(path)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for ch in line:
                cp = ord(ch)
                if any(lo <= cp <= hi for lo, hi in EMOJI_RANGES):
                    hits.append("%s:%d: U+%04X" % (path, lineno, cp))
    assert not hits, "emoji found:\n" + "\n".join(hits)


@pytest.mark.skipif(not _in_git_checkout(), reason="needs a git checkout")
def test_tool_instruction_files_untracked():
    tracked = _git_ls_files()
    exact = {"CLA" + "UDE.md", "AGE" + "NTS.md", "UBIQUITOUS_" + "LANGUAGE.md"}
    prefixes = ("spe" + "cs/", "docs/" + "super" + "powers/")
    for path in tracked:
        assert path not in exact, "%s is tracked" % path
        assert not path.startswith(prefixes), "%s is tracked" % path


def test_license_is_mit_with_holder():
    text = _read_root("LICENSE")
    assert text.splitlines()[0] == "MIT License"
    holder = "Copyright (c) 2026 " + "Nar" + "endranath " + "Ed" + "ara"
    assert holder in text
    assert "Permission is hereby granted, free of charge" in text
    assert "](LICENSE)" in _read_root("README.md")


@pytest.mark.skipif(not _in_git_checkout(), reason="needs a git checkout")
def test_no_tool_config_dirs_tracked():
    prefixes = (".cla" + "ude", ".cur" + "sor", ".co" + "dex", ".ai" + "der")
    for path in _git_ls_files():
        first = path.split("/")[0]
        assert not first.startswith(prefixes), "%s is tracked" % path
