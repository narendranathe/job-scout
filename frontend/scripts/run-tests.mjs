// Finds every *.test.js under src/ and runs them with the built-in test
// runner. Works on Node 18+ and on Windows, where `node --test "<glob>"`
// is not portable (glob support in the CLI arrived in Node 21).
import { readdirSync, statSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "src");

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : p.endsWith(".test.js") ? [p] : [];
  });
}

const files = walk(root).sort();
if (!files.length) {
  console.log("no test files found");
  process.exit(0);
}
const r = spawnSync(process.execPath, ["--test", ...files], { stdio: "inherit" });
process.exit(r.status ?? 1);
