// Package one Cloudflare Worker with an approved last-known-good snapshot.
import { readFileSync as read, writeFileSync } from 'node:fs';
import { valid } from './worker.mjs';
const [file,dest]=process.argv.slice(2);
const data=JSON.parse(read(file));
if(!valid(data)) throw Error('Refusing to embed an invalid snapshot');
const src=path=>read(new URL(path,import.meta.url),'utf8');
const assets={'/':[src('index.html'),'text/html'],'/app.js':[src('app.js'),'text/javascript'],'/style.css':[src('style.css'),'text/css']};
writeFileSync(dest,src('worker.mjs')+'\nexport default service('+JSON.stringify(assets)+','+JSON.stringify(data)+',remote);\n');

