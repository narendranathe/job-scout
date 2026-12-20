// Optional end-to-end check. The default benchmark never needs a model server.
import { pathToFileURL } from 'node:url';
import { workload, plan } from './replay.mjs';

export async function measure(model, send = fetch) {
  if (!model || !/^[a-zA-Z0-9_./:-]+$/.test(model)) throw Error('Specify a local Ollama model tag');
  async function request(prompt) {
    const reply = await send('http://127.0.0.1:11434/api/generate', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, redirect: 'error',
      signal: AbortSignal.timeout(120000),
      body: JSON.stringify({ model, prompt, stream: false, format: 'json',
        options: { temperature: 0, seed: 7, num_predict: 128 } })
    });
    if (!reply.ok) throw Error('Model server returned HTTP ' + reply.status);
    const r = await reply.json();
    if (!r.done || r.done_reason === 'length' || !Number.isFinite(r.prompt_eval_duration) ||
        !Number.isFinite(r.prompt_eval_count)) throw Error('Incomplete model response');
    const obj = JSON.parse(r.response);
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) throw Error('Expected a JSON object');
    return { text: r.response, ms: r.prompt_eval_duration / 1e6, evaluated: r.prompt_eval_count };
  }
  const batch = workload();
  const answers = new Map();
  const runs = [];
  // Reverse order in the second pair to expose cold starts and server drift.
  for (const order of ['arrival', 'grouped', 'grouped', 'arrival']) {
    let ms = 0, evaluated = 0, differences = 0;
    const jobs = order === 'arrival' ? batch : plan(batch);
    for (const item of jobs) {
      const r = await request(item.prompt);
      if (!answers.has(item.id)) answers.set(item.id, r.text);
      if (answers.get(item.id) !== r.text) differences++;
      ms += r.ms;
      evaluated += r.evaluated;
    }
    runs.push({ order, requests: jobs.length, promptEvalMs: +ms.toFixed(2), evaluated, differences });
  }
  return { model, runs };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  measure(process.argv[2]).then(r => console.log(JSON.stringify(r, null, 2)))
    .catch(() => { console.error('Specify an installed local model. Check Ollama, structured output and timing fields.'); process.exitCode = 1; });
}
