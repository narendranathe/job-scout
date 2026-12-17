"""Digest order inside the reranked top group: RERANK_FIT.fit first, then score (REASONS.md)."""

from __future__ import annotations

from direct.scheduler import digest

from tests.direct.test_scheduler_support import NOW, add_role, add_run, cov_target, hours_ago


def _fit(n):
    return [{"stage": "rerank", "rule": "RERANK_FIT", "detail": "private text", "fit": n, "private": True}]


def test_reranked_roles_lead_ordered_by_fit_then_score_and_fit_is_not_printed(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("ExampleCo")])
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    add_role(tmp_db, 1, company="Plain Co", score=0.99)                        # not reranked
    add_role(tmp_db, 2, company="Low Fit Co", score=0.90, reasons=_fit(61))
    add_role(tmp_db, 3, company="High Fit Co", score=0.70, reasons=_fit(88))
    d = digest.build_digest(tmp_db, True, NOW)
    assert [e["company"] for e in d.pass_roles] == ["High Fit Co", "Low Fit Co", "Plain Co"]
    text = d.render("discord")
    assert text.index("High Fit Co") < text.index("Low Fit Co") < text.index("Plain Co")
    assert "88" not in text and "private text" not in text


def test_same_fit_falls_back_to_score(tmp_db):
    add_run(tmp_db, hours_ago(13), [cov_target("ExampleCo")])
    add_run(tmp_db, hours_ago(1), [cov_target("ExampleCo")])
    add_role(tmp_db, 1, score=0.60, reasons=_fit(70))
    add_role(tmp_db, 2, score=0.80, reasons=_fit(70))
    d = digest.build_digest(tmp_db, True, NOW)
    assert [e["score"] for e in d.pass_roles] == [0.8, 0.6]
