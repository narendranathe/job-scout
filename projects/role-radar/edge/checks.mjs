// Run RADAR_INDEX=path/to/latest.json node --test edge/checks.mjs
import {service,valid,index,search} from './worker.mjs';
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
import {test} from 'node:test';
const data=JSON.parse(readFileSync(process.env.RADAR_INDEX||'out/latest.json'));
const ix=index(data);
const at=Date.parse(data.exported);
const get=(options={},t=at)=>search(ix,new URLSearchParams(options),t);
const req=(path='/api/search',method='GET')=>new Request('https://example.test'+path,{method});
test('real feed and independent release gate',()=>{
  assert(valid(data)); assert(!valid({...data,negative_control:'READY'}));
  assert(!valid({...data,jobs:data.jobs.slice(1)}));
  assert(!valid({...data,jobs:[data.jobs[1], ...data.jobs.slice(1)]}));
});
test('bad link fails the release',()=>{
  const bad=structuredClone(data);bad.jobs[0].url='javascript:false';
  assert(!valid(bad));
});
test('filters, safe bounds and empty results',()=>{
  for(const q of [{track:'unknown'},{limit:-1},{offset:1.2},{q:'*'.repeat(81)},{limit:26}]) assert.equal(get(q),null);
  assert.equal(get({q:'no-job-with-this-name-demo'}).total,0);
  assert.equal(get({q:'test'}).total,get({q:'TEST'}).total);
});
test('aging and window edges',()=>{
  assert.equal(get({aging:1}).total,data.jobs.length);
  assert.equal(get().total,data.jobs.length-data.aging);
  assert.equal(get({},at+49*3600000).total,0);
});
test('grouped card retains all original links',()=>{
  const g=get({group:1,limit:25,aging:1});
  const seen=new Set();
  for(let start=0;start<g.total;start+=25){
    for(const row of get({group:1,limit:25,aging:1,offset:start}).matches){
      for(const item of [row,...row.alternatives])seen.add(item.url+' '+item.location+' '+row.title);
    }
  }
  assert.equal(seen.size,data.jobs.length);
});
test('four tracks, receipts and ordering',()=>{
  for(const track of ['data','agents','ml','stream']){
    const {matches}=get({track});
    matches.forEach((row,i)=>{assert(i===0||matches[i-1].score>=row.score);assert(row.evidence.every(t=>row.skills.includes(t)))});
  }
});
test('concurrent refresh requests share a fetch',async()=>{
  let calls=0;
  const worker=service({},null,async()=>{calls++;return data});
  const codes=await Promise.all(Array.from({length:16},async()=> (await worker.fetch(req())).status));
  assert.equal(calls,1);assert(codes.every(x=>x===200));
});
test('outage with and without a fallback',async()=>{
  const down=async()=>{throw Error('simulated outage')};
  const a=await service({},data,down).fetch(req('/api/status'));
  assert.equal((await a.json()).mode,'fallback');
  assert.equal((await service({},null,down).fetch(req())).status,503);
});
test('older data cannot displace the packaged release',async()=>{
  const a=await service({},data,async()=>({...data,exported:'2010-01-01T00:00:00Z'})).fetch(req('/api/status'));
  assert.equal((await a.json()).exported,data.exported)
});
test('read only, valid errors',async()=>{
  const worker=service({},data,async()=>data);
  assert.equal((await worker.fetch(req('/api/search','POST'))).status,405);
  assert.equal((await worker.fetch(req('/unknown'))).status,404);
  assert.equal((await worker.fetch(req('/api/search?limit=300'))).status,400);
});

