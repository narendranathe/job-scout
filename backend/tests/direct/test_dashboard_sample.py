"""07: the committed sample JSON stays in step with the exporter's schema (offline)."""

import json
from pathlib import Path

from direct.exporters import coverage as cov

SAMPLE = Path(__file__).resolve().parents[3] / "frontend" / "public" / "direct-coverage.sample.json"
SECTIONS = {"schema_version", "generated_at", "latest_run", "health", "alarms", "targets", "funnel",
            "freshness", "posted_lag", "flags", "not_covered", "roles"}


def test_sample_matches_exporter_schema():
    doc = json.loads(SAMPLE.read_text("utf-8"))
    assert doc["schema_version"] == cov.COVERAGE_EXPORT_SCHEMA_VERSION
    assert SECTIONS <= set(doc)
    assert len(SAMPLE.read_bytes()) < cov.MAX_DOCUMENT_BYTES
    row_keys = {"company", "ats", "status", "http_status", "count", "previous_count", "delta", "last_ok_at",
                "tenant_used", "detail"}
    assert all(row_keys <= set(t) for t in doc["targets"])
    assert doc["alarms"] and doc["not_covered"] and doc["funnel"]["collected"] > 0


def test_sample_is_synthetic_and_links_are_safe():
    text = SAMPLE.read_text("utf-8")
    doc = json.loads(text)
    assert "javascript:" not in text.lower()
    for item in doc["not_covered"]:
        assert item["careers_url"] is None or item["careers_url"].startswith("https://")
        assert item["careers_url"] is None or ".example.test/" in item["careers_url"]
