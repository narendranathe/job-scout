"""check-models: prove the configured open-source model paths work on this machine.

``python -m direct check-models`` loads the configured embedder (fastembed
bge-small-en-v1.5 by default), embeds a fixed sanity set, probes the Ollama rerank
model and prints dimension, latency, the ordering check and the degraded flags a
sweep would record.  See ``docs/direct-sourcing.md`` ("Honest scoring") for the
offline path when model downloads are blocked.

Exit codes: 0 every configured model is usable, 1 a configured model is unusable
or fails the ordering check, 2 the candidate file could not be loaded.
"""

from __future__ import annotations

import json
import os


def register(subparsers):
    p = subparsers.add_parser("check-models", help="check that the configured embedder / rerank model work here")
    p.add_argument("--candidate", metavar="PATH", help="candidate JSON to read the models section from")
    p.add_argument("--skip-embedder", action="store_true", help="do not check the embedder")
    p.add_argument("--skip-rerank", action="store_true", help="do not probe the Ollama rerank model")
    p.add_argument("--offline", action="store_true",
                   help="never download: set HF_HUB_OFFLINE=1 so a missing model file fails fast (see the docs)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=run)


def run(args) -> int:
    from direct.config import ConfigError, load_candidate
    from direct.scoring import modelcheck

    try:
        candidate = load_candidate(args.candidate)
    except ConfigError as exc:
        print(f"check-models cannot run: {exc}")
        return 2
    if args.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
    report = modelcheck.run_check(candidate.models, skip_embedder=args.skip_embedder, skip_rerank=args.skip_rerank)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.format())
    return report.exit_code
