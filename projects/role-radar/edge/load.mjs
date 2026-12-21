// Fixed target. Bounded load on our own service, larger sweeps on an isolated runner.
import {service} from './worker.mjs';
import {readFileSync,writeFileSync} from 'node:fs';
import {setTimeout as wait} from 'node:timers/promises';
import {availableParallelism} from 'node:os';
import assert from 'node:assert/strict';
const live=process.argv.includes('--public');
const host="https://role-radar.narendranath9.chatgpt.site";
const source=JSON.parse(readFileSync(process.env.RADAR_INDEX||'out/latest.json'));
const report={started:new Date().toISOString(),runtime:process.version,cpu:availableParallelism(),
  runner:process.env.GITHUB_RUN_ID||'local',sha:process.env.GITHUB_SHA,origin:host,controlled:[],live:[]};
const paths=['?track=data&group=1','?track=agents&group=1','?track=stream&limit=5','?track=ml&q=python','?track=data&q=sql','?track=ml&aging=1&offset=8'];
const round=v=>Math.round(v*100)/100;
function summarize(latency,elapsed,concurrency){
  const sorted=latency.slice().sort((a,b)=>a-b);
  const pct=p=>round(sorted[Math.ceil(p*sorted.length)-1]);
  return {requests:sorted.length,concurrency,seconds:round(elapsed/1000),rps:round(sorted.length*1000/elapsed),
      p50_ms:pct(.50),p95_ms:pct(.95),p99_ms:pct(.99),errors:0};
}
async function trial(send,count,concurrency,period=0){
  const lat=[],modes={};let i=0;
  const start=performance.now();
  async function client(slot){
    while(i<count){
      const j=i++,path=paths[j%paths.length];
      const t=performance.now();
      const r=await send(new Request(host+'/api/search'+path,{signal:AbortSignal.timeout(8000)}));
      if(!r.ok)throw Error('Aborting on HTTP '+r.status);
      const data=await r.json();
      assert.equal(data.track,new URLSearchParams(path).get('track'));
      assert(Array.isArray(data.matches)&&data.matches.length<=data.limit);
      assert.equal(data.stale,false);
      assert(data.matches.every(row=>row.url.startsWith('https://')&&Number.isFinite(row.score)));
      modes[data.mode]=(modes[data.mode]||0)+1;
      lat.push(performance.now()-t);
      if(period)await wait(Math.max(0,period-(performance.now()-t)));
    }
  }
  await Promise.all(Array.from({length:concurrency},(_,i)=>client(i)));
  return {...summarize(lat,performance.now()-start,concurrency),modes};
}
if(live) {
  const health=await fetch(host+'/healthz',{signal:AbortSignal.timeout(8000)});
  assert.equal(health.status,200);
  report.health=await health.json();
  console.log('HEALTH',JSON.stringify(report.health));
  assert.equal(report.health.mode,'verified');
  for(const c of [1,3,6]){
    // At most six in flight. Rate limited with a one-second rest after each level.
    const row=await trial(r=>fetch(r),36,c,Math.max(250,c*125));
    console.log('PUBLIC',JSON.stringify(row));report.live.push(row);
    await wait(1000);
  }
}
for(const size of [100,500,1000,2000]){
  const jobs=Array.from({length:size},(_,i)=>({...source.jobs[i%source.jobs.length],id:String(i)}));
  const snapshot={...source,jobs,audit:{...source.audit,expected:size,received:size}};
  const api=service({},snapshot,async()=>snapshot);
  await trial(api.fetch,60,1);
  const row={size,...await trial(api.fetch,1200,8)};
  console.log('ISOLATED',JSON.stringify(row));report.controlled.push(row);
}
report.finished=new Date().toISOString();
console.log('REPORT '+JSON.stringify(report));
writeFileSync('report.json',JSON.stringify(report,null,2)+'\n');

