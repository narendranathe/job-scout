// Web standard fetch handler. All visitors see the same audited public data.
const RAW = "https://raw.githubusercontent.com/narendranathe/job-scout/radar-data/latest.json";
const TTL = 5*60*1000;
const HOUR=3600000;
const TRACKS=['data','agents','ml','stream'];
const safety={
  'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
  'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; object-src 'none'; form-action 'none'"
};

export function valid(data) {
  if (!data || data.schema!==1 || data.audit?.decision!=='READY' ||
      !Array.isArray(data.jobs) || !data.jobs.length || data.jobs.length>2000 ||
      data.jobs.length!==data.audit.expected || data.jobs.length!==data.audit.received ||
      data.audit.missing!==0 || data.negative_control!=='HOLD' ||
      !Number.isFinite(Date.parse(data.exported)) ||
      !/^[a-f0-9]{40}$/.test(data.source) || !/^[0-9]+$/.test(data.run) ||
      !Array.isArray(data.window?.history) || !data.window.totals ||
      !TRACKS.every(k=>Array.isArray(data.terms?.[k])) ||
      new Set(data.jobs.map(x=>x.id)).size!==data.jobs.length) return false;
  return data.jobs.every(r=> typeof r.title==='string' && typeof r.company==='string' &&
      typeof r.location==='string' && Array.isArray(r.skills) && r.skills.every(s=>typeof s==='string') &&
      /^https:\/\/(?:jobs\.ashbyhq\.com|www\.google\.com|(?:job-)?boards\.greenhouse\.io|jobs\.lever\.co|(?:jobs|careers)\.smartrecruiters\.com|jobs\.jobvite\.com|apply\.workable\.com|(?:walmart\.wd504|nvidia\.wd5)\.myworkdayjobs\.com|careers\.microsoft\.com|www\.amazon\.jobs)\//.test(r.url) &&
      Number.isFinite(Date.parse(r.seen)) && TRACKS.every(k=>Number.isFinite(r.scores?.[k])));
}

export function index(data){
  if(!valid(data)) throw Error('Unapproved data');
  const rows=data.jobs.map(j=>({j,seen:Date.parse(j.seen),words:[j.company,j.title,j.location,...j.skills].join(" ").toLowerCase()}));
  return {data,sorted:Object.fromEntries(TRACKS.map(k=>[k,rows.slice().sort((a,b)=>b.j.scores[k]-a.j.scores[k]||a.j.id.localeCompare(b.j.id))]))};
}

export function search(ix,params,at=Date.now()){
  const track=params.get('track')??'agents',size=Number(params.get('limit')??8),offset=Number(params.get('offset')??0);
  const q=(params.get('q')??'').trim().toLowerCase(),include=params.get('aging')??'0';
  if(!TRACKS.includes(track)||!Number.isInteger(size)||size<1||size>25||!Number.isInteger(offset)||offset<0||offset>2000||
     q.length>80 || !['0','1'].includes(include)) return null;
  const words=q.split(/\s+/).filter(Boolean);
  const data=ix.data,terms=data.terms[track];
  const fresh=at-48*HOUR;
  const ranks=ix.sorted[track].filter(x=>(include==='1'||x.seen>=fresh)&&words.every(w=>x.words.includes(w)));
  const groups=new Map(),group=params.get('group')==='1';
  for (const x of ranks){
    const id=group?JSON.stringify([x.j.company,x.j.title]):x.j.id;
    if(!groups.has(id)) groups.set(id,[]);
    groups.get(id).push(x);
  }
  const visible=[...groups.values()].map(a=>a[0]);
  const matches=visible.slice(offset,offset+size).map(x=>{
    const {scores,...record}=x.j;
    const alternatives=group?groups.get(JSON.stringify([record.company,record.title])).slice(1).map(y=>({url:y.j.url,location:y.j.location,board:y.j.board,aging:y.seen<fresh})):[];
    return {...record,alternatives,evidence:record.skills.filter(t=>terms.includes(t)),score:scores[track],aging:x.seen<fresh};
  });
  const skills=new Map();
  for(const x of visible.slice(0,50))for(const term of x.j.skills)
    skills.set(term,(skills.get(term)??0)+1);
  return {track,total:visible.length,listings:ranks.length,offset,limit:size,topSkills:[...skills].sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])).slice(0,7),
          sample:Math.min(50,visible.length),companies:new Set(ranks.map(x=>x.j.company)).size,
          aged:data.jobs.length-ix.sorted[track].filter(x=>x.seen>=fresh).length,matches};
}

const res=(content,type='application/json',code=200,cache='no-store')=>new Response(
    type==='application/json'?JSON.stringify(content):content,
    {status:code,headers:{...safety,'content-type':type+'; charset=utf-8','cache-control':cache,
       ...(type==='application/json'?{'access-control-allow-origin':'*'}:{})}});

export function service(assets,initial,load){
  let current=initial?index(initial):null, checked=-Infinity, pending, state='bundled', issue=null;
  async function resolve(){
    if(Date.now()-checked<TTL&&current) return current;
    if(!pending)pending=(async()=>{
      try{
        const fresh=await load();
        if(Date.parse(fresh.exported)>Date.now()+60000)throw Error('future');
        if(current&&Date.parse(fresh.exported)<Date.parse(current.data.exported)) throw Error('older');
        current=index(fresh); state='verified'; issue=null;
      }catch(error){
        issue=/^(origin [0-9]{3}|older|future|size|Unapproved data)$/.test(error.message)?error.message:error.name;
        console.error('Public index sync failed',issue);
        state='fallback';
      }finally{ checked=Date.now() }
    })().finally(()=>{pending=null});
    await pending;
    return current;
  }
  return {async fetch(request){
    const url=new URL(request.url),path=url.pathname;
    if(!['GET','HEAD'].includes(request.method)) return res({error:'Read-only endpoint'},'application/json',405);
    if(Object.hasOwn(assets,path)){
      const [content,type]=assets[path];
      return res(request.method==='HEAD'?'':content,type,200,'public, max-age=120');
    }
    if(!['/api/search','/api/status','/healthz'].includes(path))return res({error:'Unknown path'},'application/json',404);
    const start=Date.now(),ix=await resolve();
    if(!ix)return res({error:'Index unavailable'},'application/json',503);
    const {jobs,terms,...meta}=ix.data, age=(Date.now()-Date.parse(meta.exported))/HOUR;
    const base={mode:state,issue,stale:age>24,exported:meta.exported,run:meta.run,source:meta.source};
    let result;
    if(path==='/healthz')return res({...base,count:jobs.length,ok:age<=24},'application/json',age>24?503:200);
    if(path==='/api/status')result={...meta,...base,count:jobs.length};
    else{
      const part=search(ix,url.searchParams);
      if(!part)return res({error:'Use track=data|agents|ml|stream, limit=1..25, offset=0..2000, aging=0|1 and q up to 80 characters.'},'application/json',400);
      result={...base,...part};
    }
    const response=res(result);
    response.headers.set('Server-Timing','lookup;dur='+(Date.now()-start));
    response.headers.set('X-Index-Run',String(meta.run));
    return response;
  }};
}

export async function remote(){
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),5000);
  let out;
  try{
    out=await fetch(RAW,{signal:controller.signal,redirect:'manual',headers:{'User-Agent':'JobScout-Role-Radar/1.0','Accept':'application/json'}});
  }finally{clearTimeout(timer)}
  if(!out.ok)throw Error('origin '+out.status);
  const raw=await out.text();
  if(raw.length>3000000)throw Error('size');
  return JSON.parse(raw);
}

