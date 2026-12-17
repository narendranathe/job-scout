"""JobScout Direct Sourcing: employer-ATS sourcing pipeline.

Importing this package must stay cheap and side-effect free: no network, no
optional/ML dependencies (sqlite-vec, fastembed, mcp, ollama ...).  Heavy
imports belong inside the functions that need them.  See CONTRACT.md.
"""

__version__ = "0.1.0"

#: Version of the coverage JSON document produced by ``direct.pipeline``.
COVERAGE_SCHEMA_VERSION = 1
