import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Prefill, tokens } from './cache.mjs';
import { workload, replay, plan } from './replay.mjs';
import { measure } from './measure.mjs';

const request = (prompt, scope = 'a', model = 'v1') => ({prompt, scope, model});
test('archived ATS inputs reproduce the published run', () => {
  const expected = JSON.parse(readFileSync(new URL('example.json', import.meta.url)));
  const run = replay(workload());
  assert.deepEqual(run, expected);
  assert.equal(run.requests, 27);
  assert.ok(run.grouped.projections < run.arrival.projections);
});
test('tokenization is reversible including whitespace and non-ASCII characters', () => {
  for (const p of ['Résumé   ₿','x\ny\t中文','AI 👋🏽']) assert.equal(tokens(p).join(''), p);
});
test('edits invalidate the suffix, truncation and identical requests reuse outputs', () => {
  const cache = new Prefill();
  for (const [phrase, expected] of [['one two',0],['one two three',3],['one five',2],['one',1],['one',1],['new',0]]) {
    const a = cache.run(request(phrase));
    assert.equal(a.reused, expected);
    assert.deepEqual(a.outputs, new Prefill(0).run(request(phrase)).outputs);
  }
});
test('tenant, model revision and manual invalidation block reuse', () => {
  const cache = new Prefill();
  for (const item of [request('abc'),request('abc','b'),request('abc','b','v2')])
    assert.equal(cache.run(item).reused, 0);
  cache.clear();
  assert.equal(cache.run(request('abc','b','v2')).reused, 0);
});
test('mutating returned arrays cannot affect a subsequent run', () => {
  const c = new Prefill(2), r = request('two words');
  c.run(r).outputs[0][0] = NaN;
  const result = c.run(r);
  assert.equal(result.reused, 2);
  assert.deepEqual(result.outputs, new Prefill(0).run(r).outputs);
});
test('invalid inputs and duplicate IDs are rejected', () => {
  assert.throws(() => new Prefill(-1));
  assert.throws(() => new Prefill().run(request('a '.repeat(1200))));
  assert.throws(() => new Prefill().run(request('hi','')));
  assert.throws(() => replay([]));
  const r = workload()[0];
  assert.throws(() => replay([r, r]));
});
test('no cache gives no gain and stable grouping keeps every ID', () => {
  const batch = workload().slice(0, 5);
  const result = replay(batch, 0);
  assert.equal(result.fewerThanArrivalPct, 0);
  assert.equal(result.recommendation, 'keep arrival order');
  assert.deepEqual(plan(batch).map(j => j.id), [0,3,1,4,2].map(i => batch[i].id));
});
test('optional model adapter uses only loopback and preserves answer alignment', async () => {
  const result = await measure('fixture', async (url, init) => {
    assert.equal(url, 'http://127.0.0.1:11434/api/generate');
    return {ok:true, json:async () => ({done:true, prompt_eval_count:3, prompt_eval_duration:2e6,
      response:JSON.stringify({value:JSON.parse(init.body).prompt})})};
  });
  assert.deepEqual(result.runs.map(r=>r.promptEvalMs), [54,54,54,54]);
  assert.equal(result.runs.some(r=>r.differences), false);
  await assert.rejects(measure('fixture', async () => ({ok:false, status:503})));
  await assert.rejects(measure('fixture', async () => ({ok:true, json: async()=>({done:false})})));
});
