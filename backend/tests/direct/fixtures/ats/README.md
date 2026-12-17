# Fixtures for stream 01 (ATS collectors)

Recorded through `direct.http.PoliteClient` on 2026-12-16, trimmed to 3-5 postings
and with long descriptions cut (public employer job postings; nothing personal):

| file | source |
|------|--------|
| `greenhouse_board.json` | Greenhouse `jobs?content=true&pay_transparency=true`, 3 postings of a small public board |
| `lever_page1.json`, `lever_page2.json` | two real one-posting pages of a Lever board (`limit=1`, `limit=1&skip=1`) |
| `ashby_board.json` | 3 postings recorded with `includeCompensation=true` (real compensation objects) + 1 without compensation |
| `workday_paypal_list.json` | Workday CXS list page (POST), first 5 of 20 postings |
| `workday_walmart_wd504_list.json` | Workday CXS list page for the migrated Walmart tenant (wd504), first 3 postings |

SYNTHETIC (shape taken from the vendors' public API behaviour, not recorded):

| file | why synthetic |
|------|---------------|
| `workday_detail_synthetic.json` | the live CXS detail GET answered HTTP 429 with a bot-wall page from the build container (not worked around, R2) |
| `bamboohr_*.json` | all three configured BambooHR tenants have been retired (redirect to the marketing site) |
| `smartrecruiters_page*.json` | `api.smartrecruiters.com/robots.txt` disallows everything for our agent, so no request was made |

Tests derive error/empty/pagination variants in code from these files.
