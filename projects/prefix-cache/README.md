# Can a job search reuse prompt work?

[Portfolio](https://narendranathe.github.io/#kv) · [Business case](https://narendranathe.github.io/case-studies/#kv) · [Edit a cached prompt](https://narendranathe.github.io/lab/#kv) · [33-second MP4](https://narendranathe.github.io/static/demos/kv.mp4) · [Run output](example.json)

A job search dashboard needs three details from each new listing. What is the base pay? Where can I work? Which technologies does the job require? The instructions repeat across employers. On a worker that keeps just the last request’s attention state, switching tasks after each request discards most of that work.

I tested a different dispatch order. Collect one bounded batch, run the pay requests together, then location and skills, and return the responses in their original order. The input text of each request stays identical.

## Run it in under a minute

From the repository root with Node 20 or newer. No package install, API key or server is needed.

```sh
cd projects/prefix-cache
node replay.mjs
node replay.mjs fixtures 64
node --test cache.test.mjs
```

## What changed

Nine archived listings across [Greenhouse, Ashby and Lever fixtures](../../backend/tests/direct/fixtures/ats) give 27 requests. The test runner checks every output vector against an uncached calculation and fails on a difference.

| Run | K/V projections | Positions reused | Matching requests |
| --- | ---: | ---: | ---: |
| No cache | 24,828 | 0 | 27 |
| Arrival order, 512 positions | 24,684 | 36 | 27 |
| [Grouped, 512 positions](example.json) | 13,788 | 2,760 | 27 |
| [Grouped, 64 positions](small-cache.json) | 18,668 | 1,540 | 27 |

**44.14% fewer projections** with grouping at 512 positions, relative to the same cache in arrival order. With room for only 64 positions, that benefit drops to 24.37%. I would try grouping background work and leave interactive requests alone until queueing delay is measured.

```mermaid
flowchart TD
  A[Archived listings] --> B[Create 27 requests]
  B --> C[Uncached reference]
  B --> D[Arrival order]
  B --> E[Group by scope and task]
  D --> F[Restore request order]
  E --> F
  F --> G{Same outputs as reference?}
  C --> G
  G -->|Yes| H[Compare projection counts]
  G -->|No| I[Stop]
```

## How to use it on a batch

The [scheduler](replay.mjs) exports `plan(batch)`. Call it only for independent requests already waiting in the same batch. Populating `scope` from trusted identity and permission context is the caller’s responsibility. The [attention kernel](cache.mjs) checks exact tokens, scope and model revision before reusing anything. Editing one word invalidates everything after the first difference. Requests are capped at 2,048 test tokens, with 128 requests per replay.

Run `node replay.mjs requests.jsonl 512` with one object per line, for example

```json
{"id":"a","model":"v1","scope":"public","task":"location","prompt":"Extract the location. Role A, Austin"}
{"id":"b","model":"v1","scope":"public","task":"location","prompt":"Extract the location. Role B, Boston"}
```

The default experiment runs two causal attention layers with fixed weights and a reversible teaching tokenizer. It measures computation during prompt processing. It does not generate answers or establish API savings. JobScout’s existing [rerank stage](../../backend/direct/stages/rerank.py) separately caches finished responses to identical requests. This project tests sharing partial work across different requests and leaves scheduled searches untouched.

## Optional model-server measurement

With an installed local Ollama model, run `node measure.mjs YOUR_LOCAL_MODEL`. The [adapter](measure.mjs) submits the same public fixture prompts in four passes, reversing the order in the second pair. It summarizes 108 local calls using the server’s prompt timing fields and flags changed reply text. The server may retain state between passes. Keep the system idle, repeat trials and measure queueing delay before making a deployment decision. The committed results above use the offline kernel. The adapter is covered by a test double.

[Tests](cache.test.mjs) · [vLLM prefix reuse](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching/) · [Ollama timing fields](https://docs.ollama.com/api/generate) · [All JobScout features](../../README.md)
