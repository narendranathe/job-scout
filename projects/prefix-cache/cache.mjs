// Small causal attention kernel for repeatable CPU experiments. No API calls.
const D = 8, layers = 2;
const vector = fn => Array.from({ length: D }, (_, i) => fn(i));
const dot = (a, b) => a.reduce((sum, n, i) => sum + n * b[i], 0);
const weights = Array.from({ length: layers * 3 }, (_, seed) =>
  vector(j => vector(i => Math.sin((i + 1) * (j + 2) + seed * .71) / Math.sqrt(D))));
const project = (x, seed) => weights[seed].map(row => dot(x, row));

export function tokens(text) {
  // Keep whitespace. Joining the pieces must recover the exact original input.
  return text.match(/\s+|[\p{L}\p{N}_]+|[^\s]/gu) ?? [];
}

function embed(word, pos) {
  // Fixed features let the test run offline. Equality uses exact token strings.
  const chars = Array.from(word, c => c.codePointAt(0));
  return vector(i => Math.cos((pos + 1) / (i + 1)) +
    chars.reduce((sum, cp, j) => sum + Math.sin(cp * (j + 1) * (i + 1) * .37), 0) / chars.length);
}

function attend(q, k, v) {
  const scores = k.map(row => dot(row, q) / Math.sqrt(D));
  const max = Math.max(...scores);
  const scaled = scores.map(n => Math.exp(n - max));
  const total = scaled.reduce((a, b) => a + b, 0);
  return vector(j => scaled.reduce((sum, n, i) => sum + n * v[i][j], 0) / total);
}

export class Prefill {
  #slot;
  constructor(limit = 512) {
    if (!Number.isSafeInteger(limit) || limit < 0 || limit > 2048) throw Error('Invalid capacity');
    this.limit = limit;
  }
  clear() { this.#slot = undefined; }
  run({ scope, model, prompt }) {
    if (![scope, model, prompt].every(t => typeof t === 'string' && t.trim())) {
      throw Error('Missing scope, model version or prompt');
    }
    if (prompt.length > 32768) throw Error('Request exceeds 32,768 characters');
    const words = tokens(prompt);
    if (words.length > 2048) throw Error('Request exceeds 2,048 test tokens');
    const hit = this.#slot?.scope === scope && this.#slot?.model === model ? this.#slot : null;
    let reused = 0;
    while (hit && reused < words.length && reused < hit.words.length &&
           words[reused] === hit.words[reused]) reused++;
    const state = Array.from({ length: layers }, (_, l) => ({
      k: hit?.state[l].k.slice(0, reused) ?? [], v: hit?.state[l].v.slice(0, reused) ?? []
    }));
    // Keep output rows for parity checks only. A cache hit never runs the
    // projection or attention loop for a saved position.
    const outputs = hit?.outputs.slice(0, reused) ?? [];
    let projections = 0;
    for (let i = reused; i < words.length; i++) {
      let x = embed(words[i], i);
      for (let l = 0; l < layers; l++) {
        const { k, v } = state[l];
        const q = project(x, 3 * l);
        k.push(project(x, 3 * l + 1));
        v.push(project(x, 3 * l + 2));
        projections += 2;
        const y = attend(q, k, v);
        x = vector(j => Math.tanh(x[j] + y[j]));
      }
      outputs.push(x);
    }
    const keep = Math.min(this.limit, words.length);
    this.#slot = {
      model, scope, words: words.slice(0, keep), outputs: outputs.slice(0, keep),
      state: state.map(({ k, v }) => ({ k: k.slice(0, keep), v: v.slice(0, keep) }))
    };
    // Outputs are private until copied. A caller cannot poison a later hit.
    return { length: words.length, reused, projections, outputs: outputs.map(row => row.slice()) };
  }
}
