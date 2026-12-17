"""Golden-set evaluation of the funnel (dedupe -> knockouts -> semantic).

``python -m direct eval`` runs :func:`direct.evalkit.runner.run_eval` over
``golden.jsonl`` (synthetic labelled roles) on a throw-away database with a
synthetic candidate and the deterministic ``HashEmbedder`` (no model, no
network), prints per-rule precision / recall, the false-knockout rate on
must-keep roles, PASS precision / recall, dedupe accuracy and the invariants,
and exits non-zero when ``thresholds.json`` is not met.

Importing this package is cheap; the stages are imported inside the runner.
"""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
GOLDEN_PATH = PACKAGE_DIR / "golden.jsonl"
THRESHOLDS_PATH = PACKAGE_DIR / "thresholds.json"
PROFILE_PATH = PACKAGE_DIR / "profile_synthetic.txt"
