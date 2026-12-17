# Dedupe: never show a role you already handled

The `dedupe` stage (`direct/stages/dedupe.py`, order 5) hides roles you have
already applied to, and the second URL of a posting you can already see. It
**hides, never deletes**: the role keeps its row, `first_seen_at` and verdict;
only `status` becomes `skipped` (digests list `new` roles only) and the reason
names the matching record.

```
roles.reasons  ->  {"stage": "dedupe", "rule": "DUP_APPLIED" | "DUP_SOURCE",
                    "match_kind": "url" | "id" | "fuzzy" | "fuzzy_no_location",
                    "matched": {"source": "registry|notion|db", "ref": "row 7", "url": ..., "company": ..., "title": ...},
                    "private": true}          # DUP_APPLIED only: drop it before publishing anything
cut_counts     ->  dedupe.DUP_APPLIED, dedupe.DUP_SOURCE, dedupe.restored
```

## Where "already handled" comes from

| source | what | how it gets in |
|--------|------|----------------|
| apply `registry.json` | jobs you applied to | `python -m direct import-registry --registry PATH` |
| Notion applications database | your tracker | `python -m direct import-registry --notion PATH` |
| the roles table | roles with status `applied`, or `skipped` by a person | automatic |
| the roles table | the same posting under another URL, seen earlier and still open | automatic (`DUP_SOURCE`) |

`import-registry` builds / refreshes the local table `applied_index` (created by
`direct/dedupe/index.py` inside the same SQLite file as the roles; gitignored
with the DB). Each run replaces the rows of the source(s) it was given, so
re-running it after a new export is the way to refresh. With no options it uses
`registry_path` / `notion_snapshot_path` from the candidate config; during a
sweep the stage re-imports a configured file by itself whenever its size or
mtime changed. A configured file that is missing or unparseable shows up as
`degraded: dedupe: ...` in run coverage and leaves the old index in place.

The command prints counts only (rows, entries, skipped, shape), never a path,
URL, company or title.

## What the files must contain

Both loaders are deliberately tolerant. A row needs **at least one** of: a job
URL, a job id, or a company plus a title. Everything else is optional and any
unknown field is ignored (and never copied).

| meaning | accepted field names (case-insensitive; space, `-` and `_` are the same) |
|---------|--------------------------------------------------------------------------|
| job URL | `url`, `apply_url`, `application_url`, `job_url`, `link`, `href`, `posting_url`, `careers_url` |
| company | `company`, `employer`, `company_name`, `organization`, `org` |
| title | `title`, `role`, `position`, `job_title`, `job` |
| job id | `id`, `job_id`, `req_id`, `requisition_id`, `external_id`, `jid`, `gh_jid` |
| status | `status`, `state`, `stage`, `application_status`, `outcome` |
| date | `date`, `applied_at`, `applied_on`, `date_applied`, `created_at` |
| location | `location`, `city`, `office` |

Accepted file shapes:

* a JSON list of objects (the usual shape)
* JSON lines (one object per line)
* an object wrapping a list under `applications`, `entries`, `jobs`, `items`,
  `records`, `rows`, `roles`, `results`, `data`, `pages`, `applied`, `history`
  or `registry` (metadata keys such as `version` are ignored)
* an object keyed by URL or id: `{"https://...": {"company": ...}}` or
  `{"https://...": "applied"}`
* a single object
* CSV with a header row (Notion's export; a leading BOM is fine)
* the raw Notion API query result: `{"results": [{"properties": {...}}]}`.
  Property values of type `title`, `rich_text`, `url`, `select`, `status`, `date`,
  `number`, `email` are flattened to text. In Notion the default title column is
  called `Name`: it is read as the company when a role column exists, otherwise as
  the title.

A row that is not an object, or that yields none of the above, is **skipped and
counted** (`skipped=` in the command output); a bad row never aborts the import.
A file that cannot be parsed at all (truncated JSON, not UTF-8, larger than
25 MB) is reported as an error and the existing index for that source is left
untouched, as is a file whose rows are all unusable.

Rows whose status is a bookmark rather than an application (`saved`, `wishlist`,
`to apply`, `interested`, `backlog`, ...) are stored but do not hide anything.

## Producing the Notion snapshot

Any of these works; no integration token is needed for the first one.

1. **CSV export (simplest):** open the applications database in Notion, click the
   `...` menu of the database view, choose **Export**, format **Markdown & CSV**
   (or just **CSV**), and keep the `.csv` file. Make sure the columns include
   the company, the role and, if you have it, the job URL.
2. **API / MCP query result:** save the JSON that a Notion database query
   (`POST /v1/databases/<id>/query`, or the Notion MCP `query-data-sources` tool)
   returns. Pass the whole document; paginated results can be concatenated into
   one `{"results": [...]}`.
3. **Hand-made JSON:** `[{"company": "...", "role": "...", "url": "...", "status": "Applied"}]`.

Point the config at it with `notion_snapshot_path` in the (gitignored)
`candidate.local.json`, or pass `--notion PATH` once. **Never commit the export**
or the real `registry.json`: both are private application history (R5). The tests
and the golden set use only synthetic rows on `example.test` hosts.

## How two postings are matched

1. **Canonical URL** (`urlkeys.canonicalize_url`): tracking parameters (`utm_*`,
   `gh_src`, `lever-source`, `source`, `ref`, ...) removed, host / case / trailing
   slash / `www.` / `http` vs `https` / fragments normalized, the `/apply`
   suffix and the Workday locale prefix (`/en-US`) dropped. The result is a
   comparison key, not a fetchable URL.
2. **Stable ATS id** (`urlkeys.extract_ids`): Greenhouse job id (also `gh_jid` on a
   company-hosted page and the embed `token`), Lever and Ashby UUID (also
   `ashby_jid`), Workday requisition (`R-12345`, `JR12345`, `R-12345-1`; scoped by
   tenant, so a wd1 -> wd504 host move keeps matching), SmartRecruiters id, iCIMS,
   Oracle HCM, Eightfold, Taleo, SuccessFactors, Workable, BambooHR, Jobvite,
   plus LinkedIn / Indeed ids. A collector's `external_id` is used too, scoped by
   company.
3. **Fuzzy key** for copies that share no URL or id (Workday vs an aggregator):
   the same normalized company (`Acme, Inc.` = `Acme`), the **same set** of core
   title tokens (`Sr. Data Engineer` = `Senior Data Engineer - Remote (US)`;
   `ML` = `machine learning`; location-only words and req numbers dropped) and
   compatible locations (same city, or both remote; an unknown location on one
   side cannot contradict, reported as `fuzzy_no_location`).

Precision beats recall on purpose: a false merge hides a role you wanted, a
missed merge only shows one extra row. So an extra distinguishing word
(`Payments` vs `Risk`, `Platform`), a different level (`II` vs `III`, `Senior`
vs `Staff`), a different known city, or two different requisition ids of the same
ATS (multi-headcount postings) keep two roles apart. Tuning lives in
`direct/dedupe/urlkeys.py`; `python -m direct eval` guards it (false merges must
stay at 0).

A fuzzy match against a registry / Notion row that has no location can hide a
same-title role in another city at the same employer; if that matters, put a
`location` column in the export.

## Self-healing

A role hidden by this stage that no longer has a reason (the registry row was
removed, the earlier copy closed) goes back to `new` on the next sweep
(`dedupe.restored`). A role you skipped yourself is never restored, and a role of
this system with status `applied` is never touched.
