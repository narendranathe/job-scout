"""comp_currency is persisted next to comp_min/comp_max (additive column)."""

from __future__ import annotations

from direct import store


def test_currency_is_stored_from_extra_and_normalised(tmp_db, make_role, fixed_now):
    r = make_role(comp_min=40000, comp_max=50000, extra={"comp_currency": " eur "})
    store.upsert_role(tmp_db, r, fixed_now)
    assert store.get_role(tmp_db, r.url)["comp_currency"] == "EUR"


def test_thin_recollect_keeps_figures_and_currency_together(tmp_db, make_role, fixed_now):
    r = make_role(comp_min=40000, comp_max=50000, extra={"comp_currency": "EUR"})
    store.upsert_role(tmp_db, r, fixed_now)
    thin = make_role(url=r.url, title=r.title)  # list endpoint: no comp, no currency
    store.upsert_role(tmp_db, thin, fixed_now)
    got = store.get_role(tmp_db, r.url)
    assert (got["comp_min"], got["comp_max"], got["comp_currency"]) == (40000, 50000, "EUR")


def test_new_figures_replace_the_stored_currency(tmp_db, make_role, fixed_now):
    r = make_role(comp_min=40000, comp_max=50000, extra={"comp_currency": "EUR"})
    store.upsert_role(tmp_db, r, fixed_now)
    again = make_role(url=r.url, title=r.title, comp_min=90000, comp_max=110000)  # currency unknown now
    store.upsert_role(tmp_db, again, fixed_now)
    got = store.get_role(tmp_db, r.url)
    assert (got["comp_min"], got["comp_currency"]) == (90000, None)


def test_scalar_run_flags_reach_coverage_and_services_do_not(tmp_db, fake_client, synthetic_candidate, fixed_now):
    from direct import pipeline

    res = pipeline.run_sweep(
        tmp_db, [], {}, [], fake_client, synthetic_candidate, fixed_now,
        run_flags={"rerank": "skipped", "n": 3, "embedder": object(), "clock": lambda: 0.0, "ids": [1, 2]},
    )
    assert res.coverage["flags"]["run"] == {"n": 3, "rerank": "skipped"}
