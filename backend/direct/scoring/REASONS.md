# `roles.reasons` written by the scoring stages

`roles.reasons` is a JSON list of objects. Every object has

| key      | meaning |
|----------|---------|
| `stage`  | `knockouts_title`, `knockouts_desc`, `semantic` or `rerank` |
| `rule`   | the reason code (table below); `"<stage>.<rule>"` is also the `cut_counts` key |
| `detail` | one human sentence; never contains candidate configuration values |
| ...      | extra keys per code (below). Readers must ignore unknown keys. |

Evidence quoted in a reason (`evidence`, `snippets`) is text taken from the
posting itself. No reason repeats a configured threshold, floor, phrase or skill
list. Reasons from `rerank` are derived from the candidate profile and carry
`"private": true`: exporters that publish data must drop them.

A role carrying a `KO_*` reason has `verdict = KNOCKOUT` and `score = 0.0`. It is
stored, never deleted, and re-evaluated on every sweep.

## Order of evaluation

```
10 knockouts_title  title / location / seniority   (cheap, no description needed)
15 detail_fetch     (stream 01) may fill description and compensation
20 knockouts_desc   description + disclosed compensation
30 semantic         PASS / MAYBE / LOW from the similarity score   (skips KNOCKOUT)
40 rerank           top 30 PASS+MAYBE by score -> LLM fit          (skips KNOCKOUT)
```

Knockouts always run before any score threshold.

## `knockouts_title`

| `rule` | extra keys | fires when |
|--------|------------|------------|
| `KO_TITLE_REJECT_TERM` | `evidence`, `lane_title` | the title contains a word from `title_reject_terms` |
| `KO_SENIORITY_JUNIOR` | `evidence`, `lane_title` | the title contains a word from `seniority.junior_terms` |
| `KO_SENIORITY_MANAGER` | `evidence`, `lane_title` | the title contains a word from `seniority.manager_terms` |
| `KO_SENIORITY_BELOW_MIN` / `KO_SENIORITY_ABOVE_MAX` | `evidence` (levels the title announces) | none of the levels the title announces (`junior`, `senior`, `staff`, roman numerals I-III ...) lies in `seniority.min..max`; a title announcing no level never fires |
| `KO_LOCATION_REJECT_TERM` | `evidence` | EVERY listed location (split on `;` `\|` `/` `or`) contains a `locations.reject_terms` word, unless the role is remote and `allow_remote` is true |
| `KO_LOCATION_COUNTRY` | `evidence` (countries named) | every location segment names only countries outside `locations.allow_countries` (and `relocate` is false); a segment naming no known country never fires |
| `KO_LOCATION_REMOTE_EXCLUDED` | `evidence` | `allow_remote` is false and the role is remote-only |
| `TITLE_NOT_LANE` | - | not a knockout: the title matches no `lane_titles` entry, verdict `LOW`; the semantic stage may still raise it to `PASS` |

`lane_title` is true when the title also matches a lane title, so a reviewer can
see that a lane role was knocked out. It is also counted as
`knockouts_title.lane_title_knocked_out`.

Lane matching is word-boundary on normalised text (`engineering`/`engineers`
count as `engineer`).

## `knockouts_desc`

All phrase lists come from `work_authorization`; matching ignores hits that are
negated or qualified (see "Phrase matching").

| `rule` | extra keys | fires when |
|--------|------------|------------|
| `KO_SPONSORSHIP_REFUSED` | `evidence` | `needs_sponsorship` is true and the description contains a real `refusal_phrases` hit |
| `KO_CLEARANCE_REQUIRED` | `evidence` | a real `clearance_terms` hit |
| `KO_CITIZENSHIP_REQUIRED` | `evidence` | a real `citizenship_terms` hit |
| `KO_COMP_BELOW_FLOOR` | `evidence` (the posting's own figure) | `comp.knockout_when_disclosed_below_floor`, compensation is disclosed (ceiling = `comp_max`, else `comp_min`), same currency as `comp.currency`, and the ceiling is below `comp.relaxed_floor`. Undisclosed compensation, a different currency or an implausible unit never fires |
| `KO_HARD_GAP_REQUIRED` | `evidence`, `snippets`, `required_count` | at least `skills.hard_gap_required_threshold` distinct `skills.hard_gaps` are REQUIRED (see below) |

### Phrase matching

* whole-word, case-insensitive; `*` in a configured phrase matches up to three words
* a hit is ignored when a negator ("not", "no", "never", "no longer", "without")
  sits within two words before it in the same clause, or a qualifier follows it
  ("... restrictions", "... is not required", "... is a plus")
* clause boundaries are `. ; : ! ? , ( )` and line breaks

### "Required" skill

A hard-gap skill counts as required when a sentence mentions it (whole word) and
* it is inside a requirements-type section (`Requirements`, `Qualifications`,
  `What you'll need` ...) or the sentence carries a requirement marker
  (`required`, `must`, `minimum`, `N+ years` ...), and
* the sentence has no optional marker (`preferred`, `nice to have`, `a plus`,
  `bonus`, `familiarity` ...), the section is not a preferred section, the skill
  is not one side of an "or" / "/" alternative, and it is not negated ("no X").

A mention with no section and no marker is "unlabeled" and never counts.

## `semantic`

| `rule` | extra keys | meaning |
|--------|------------|---------|
| `SEM_PASS` | `score`, `cosine`, `embedder`, `lane_title` | score >= `thresholds.pass` (verdict `PASS`) |
| `SEM_LANE_MAYBE` | + `below_lane_floor` | lane title, score < pass (verdict `MAYBE`); `below_lane_floor` is true when score < `thresholds.lane_floor` |
| `SEM_LOW` | same | non-lane title, score < pass (verdict `LOW`) |
| `SEM_LANE_ONLY` | - | no profile text: lane title -> `MAYBE`, no score |
| `SEM_TITLE_ONLY` | `embedder` (model id, `none` in lane-only mode), `description_chars` | additive marker, never changes verdict or score: the role was scored while its description was empty or shorter than 120 plain-text characters (`direct.scoring.provenance.MIN_DESCRIPTION_CHARS`), e.g. a Workday role the detail-fetch cap left without a description. Digest shows `title-only`; MCP `scored_with` carries it |

`score` is `roles.score` (0-1): the mean cosine against the best 3 profile
passages mapped through the embedder's calibration range. `embedder` is the
exact `roles.embedding_model` id. A role whose title is outside the lane keeps
its `TITLE_NOT_LANE` reason if the semantic score lifts it to `PASS`.

Run flags (coverage `flags.degraded` entries): `semantic: embedder=hash (...)`,
`semantic: lane-only mode (...)`.

## `rerank`

| `rule` | extra keys | meaning |
|--------|------------|---------|
| `RERANK_FIT` | `fit` (0-100), `strengths`, `risks`, `knockouts_missed`, `model`, `cached`, `private` | one LLM assessment; within the top group order by `fit` desc, then `score` |
| `RERANK_DEMOTED` | `private` | the model reported `knockouts_missed` for a `PASS`: verdict becomes `MAYBE` (never a knockout) |

`strengths` never contains an entry that mentions a `never_claim` or `hard_gaps`
skill (counted as `rerank.never_claim_stripped`). Other counters:
`rerank.unparseable`, `rerank.request_failed`.

Run flags: `rerank: rerank=skipped (...)`, `rerank: rerank=partial (...)`.

## `cut_counts` keys written

`knockouts_title.<KO_*>`, `knockouts_title.TITLE_NOT_LANE`,
`knockouts_title.lane_title_knocked_out`, `knockouts_desc.<KO_*>`,
`semantic.SEM_PASS|SEM_LANE_MAYBE|SEM_LOW|SEM_LANE_ONLY|SEM_TITLE_ONLY`,
`rerank.RERANK_FIT|RERANK_DEMOTED|never_claim_stripped|unparseable|request_failed`.

## Embeddings

`roles.embedding` holds the pooled role vector (`direct.models.pack_embedding`:
float32, L2-normalised) and `roles.embedding_model` the embedder id
(`BAAI/bge-small-en-v1.5`, `sentence-transformers:<name>`, `ollama:<tag>`,
`hash:v2:d256`). A stored vector is reused only when the model id is identical
and the content hash is unchanged; a model change re-embeds.

Unscorable vectors: a role whose pooled vector is all-zero or non-finite (e.g. an
empty / symbol-only text) scores cosine 0.0 and is still given a verdict; the run
flag `semantic_unscorable_roles` counts them (`semantic_search_errors` counts
vector-store failures that were absorbed the same way). Both vector backends
define the similarity of a zero vector as 0.0. The hash embedder turns non-ASCII
words into character trigrams, so non-Latin postings do not collapse to zero.
