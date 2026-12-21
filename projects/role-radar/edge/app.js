const $=id=>document.getElementById(id),n=v=>Number(v).toLocaleString('en-US');
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;'}[c]));
const stamp=x=>new Date(x).toLocaleString('en-US',{month:'short',day:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'});
const git='https://github.com/narendranathe/job-scout';
const run=id=>git+'/actions/runs/'+id;
const date=x=>new Date(x).toLocaleString('en-US',{month:'short',day:'numeric',timeZone:'UTC'});
const href=(url,label)=>`<a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(label)}</a>`;
let track='agents',offset=0,tick=0;
async function request(url){
  const r=await fetch(url);
  if(!r.ok)throw Error('Service unavailable');
  return r.json();
}
function notice(r){
  $('notice').textContent=r.stale?'This export is over 24 hours old. Treat results as historical and check each employer’s site.':
    r.mode==='fallback'?'The feed is unavailable. Showing the last checked snapshot.':'';
}
function failed(){
  $('notice').innerHTML='The search service could not load. <button class="link" id="retry">Try again</button>';
  $('retry').onclick=()=>location.reload();
}
function role(j){
  const other=j.alternatives, skills=j.evidence.length?j.evidence:j.skills;
  const label=j.board?'Search employer board':'View original posting';
  return `<article class="role">
    <h3>${href(j.url,j.title)}</h3>
    <div class="info"><strong>${esc(j.company)}</strong><span>·</span><small>${esc(j.location||'Location unspecified')}</small></div>
    <div class="tags" aria-label="Skills found in the job description">${skills.slice(0,6).map(s=>'<span class="tag">'+esc(s)+'</span>').join('')||'<span class="minor">No tracked terms in the description</span>'}</div>
    <div class="details"><span class="${j.aging?'old':''}">Seen ${esc(stamp(j.seen))}${j.aging?' · Older listing':''}</span>${href(j.url,label)}</div>
    ${other.length?`<details><summary style="margin-top:.9rem">${other.length} more ${other.length===1?'posting':'postings'} with this title</summary><ul>${other.map(k=>'<li>'+href(k.url,k.location||'Employer board')+(k.aging?' · Older listing':'')+'</li>').join('')}</ul></details>`:''}
  </article>`;
}
async function find(){
  const id=++tick, q=$('query').value.trim();
  $('reset').hidden=!q&&!$('aging').checked;
  const params=new URLSearchParams({track,q,aging:+$('aging').checked,group:+$('group').checked,offset});
  const result=await request('/api/search?'+params);
  if(id!==tick)return;
  notice(result);
  $('stamp').textContent='Feed updated '+stamp(result.exported);
  $('count').textContent=n(result.total)+' '+(result.total===1?'role':'roles')+' at '+n(result.companies)+' '+(result.companies===1?'company':'companies');
  $('sample').textContent=result.sample?'In the first '+result.sample+' ranked roles':'No matching roles';
  $('bars').innerHTML=result.topSkills.map(([name,count])=>`<button class="bar" data-term="${esc(name)}"><b>${count}</b>${esc(name)}<div class="track"><i style="width:${Math.round(count*100/result.sample)}%"></i></div></button>`).join('');
  $('matches').innerHTML=result.matches.map(role).join('')||'<article class="role"><h3>No matches for this filter</h3><p>Try one skill or a shorter location. The index covers a sample of job boards.</p></article>';
  $('paging').hidden=result.total<=result.limit;
  $('next').disabled=offset+result.matches.length>=result.total;
  $('prev').disabled=offset===0;
  $('range').textContent=`${offset+1}–${offset+result.matches.length} of ${result.total}`;
}
function reset(){offset=0;find().catch(failed)}
$('filters').onsubmit=e=>{e.preventDefault();reset()};
$('query').addEventListener('search',()=>{if(!$('query').value)reset()});
$('tracks').onclick=e=>{
  if(!e.target.dataset.key)return;
  track=e.target.dataset.key;
  document.querySelectorAll('[data-key]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.key===track)));
  reset();
};
$('bars').onclick=e=>{
  const b=e.target.closest('button[data-term]');
  if(b){$('query').value=b.dataset.term;reset();$('count').scrollIntoView({block:'center'})}
};
$('aging').onchange=$('group').onchange=reset;
$('reset').onclick=()=>{$('aging').checked=false;$('query').value='';reset()};
for(const id of ['prev','next'])$(id).onclick=()=>{
  offset=Math.max(0,offset+(id==='prev'?-8:8));
  find().then(()=>$('count').scrollIntoView({block:'start'})).catch(failed)
};
const tile=(v,s)=>`<div><b>${esc(v)}</b><span>${esc(s)}</span></div>`;
const fact=(label,v)=>`<div class="facts"><span>${esc(label)}</span><b>${esc(v)}</b></div>`;
const heading=(m,tag,title,detail)=>`<div class="eyeline"><span class="label">JOBSCOUT / ${tag}</span>${href(run(m.run),'View the cloud run')}</div><h1>${title}</h1><p class="lede">${detail}</p>`;
function model(m){
  const t=m.window.totals,c=m.checks,avoid=100*(1-t.tokens_incremental/t.tokens_full);
  $('model').innerHTML=heading(m,'MEASUREMENT','Is it worth reprocessing every role?','A posting may appear in several exports. Compare rebuilding every embedding with reusing an identical input from the previous export or the same batch.')+
  `<div class="tiles">${tile(n(t.rows),'records across 7 public exports')}${tile(n(t.computed),'new document embeddings')}${tile(avoid.toFixed(1)+'%','fewer estimated API input tokens')}</div>
  <div class="panels"><section class="panel"><h2>New work per export</h2><p>Green shows new embeddings. The lighter portion shows reuse. Open a date for its source commit.</p>
  ${m.window.history.map(h=>`<div class="tinychart">${href(git+'/commit/'+h.sha,date(h.at))}<div><i style="width:${h.computed*100/h.rows}%"></i></div><b>${h.computed}/${h.rows}</b></div>`).join('')}
  <p class="minor">Fixed replay window · UTC dates. A model revision or input change invalidates the cached vector.</p></section>
  <section class="panel"><h2>What would the API cost?</h2>
  <p>The running system embeds jobs on a CPU with MiniLM. This estimate prices the same input strings using the published text-embedding-3-small rate.</p>
  ${fact('All document inputs',n(t.tokens_full)+' tokens')}${fact('With reuse',n(t.tokens_incremental)+' tokens')}
  <label class="cost">Price per million tokens · <strong id="rate"></strong><input id="price" type="range" min="0" max="0.20" step="0.01" value="${t.usd_per_million}"></label>
  <div class="estimate" id="estimate" aria-live="polite"></div><p class="minor">Estimated USD for this sample only. Excludes model checks, query vectors, hosting and labor. No API bill was incurred. ${href('https://developers.openai.com/api/docs/models/text-embedding-3-small','Pricing reference')}</p></section>
  <section class="panel"><h2>Did ranking improve?</h2><p>Each of 12 written queries has one expected result in the same small test set. Here’s how often that result came first.</p>
  ${fact('Keyword search · BM25',c.bm25.top1+' / '+c.queries)}${fact('Sentence similarity · MiniLM',c.semantic.top1+' / '+c.queries)}${fact('Combined ranking',c.hybrid.top1+' / '+c.queries)}
  <p class="minor">This checks for regressions. Candidate preferences and recruiter decisions would require separate evaluation.</p></section>
  <section class="panel"><h2>What gets embedded?</h2><p>Each input includes the role title, detected skill names and the first 470 characters of the description. MiniLM uses up to 256 word pieces.</p><p>The score blends 65% semantic similarity with 35% normalized BM25. Search terms filter the results across title, company, skills and location.</p><p>The token estimate uses cl100k_base on document strings. The live model uses its own tokenizer.</p>${href(git+'/blob/main/projects/role-radar/radar.py','Review the ranker')}</section></div>`;
  const update=()=>{
    const p=Number($('price').value),cost=v=>'$'+(v*p/1e6).toFixed(6);
    $('rate').textContent='$'+p.toFixed(2);
    $('estimate').textContent=cost(t.tokens_full)+' full · '+cost(t.tokens_incremental)+' with reuse';
  };
  $('price').oninput=update;update();
}
function health(m){
  const a=m.audit,kv=m.kv;
  $('health').innerHTML=heading(m,'OPERATIONS','Can we trust this release?','JobScout checks each posting against a ranking receipt before making a new index available. If a check fails, the previous approved version stays online.')+
  `<div class="tiles">${tile(m.stale?'Stale':m.mode==='fallback'?'Fallback':'Current','export age check')}${tile(a.received+' / '+a.expected,'ranking receipts')}${tile(m.aging,'older listings at export')}</div>
  <div class="panels">
  <section class="panel"><h2>Feed freshness</h2>
  ${fact('Public export',stamp(m.exported))}${fact('Index built',stamp(m.built))}
  <p>Search hides postings unseen for over 48 hours by default. The feed itself is stale after 24 hours. Check each employer’s page for availability.</p>${href('/healthz','Health endpoint')}</section>
  <section class="panel"><h2>Release checks</h2>
  ${fact('Reconcile by posting ID',a.decision)}${fact('Replace one result with a duplicate',m.negative_control)}${fact('Python and Rust checks',m.rust.lab_cases+' cases')}
  <p>Both rules must agree. The duplicate test deliberately drops one receipt while keeping the row count unchanged.</p></section>
  <section class="panel"><h2>Cache verification</h2>
  ${fact('Computed in this update',m.current.computed)}${fact('Reused in this update',m.current.reused)}
  ${fact('Top tens matching full rebuild',m.parity.matching_top10+' / 4')}
  <p>${esc(m.parity.note||'The verification run re-encoded every posting independently. Its cost is separate from the incremental path.')}</p>
  ${href('/api/status','Full measurement record')}</section>
  <section class="panel"><h2>Separate KV cache experiment</h2><p>A small causal attention model replays 36 prompts built from 12 titles. Grouping tasks changes how much repeated prompt work the model can skip.</p>
  ${fact('Arrival order',n(kv.arrival.projections)+' projections')}${fact('Grouped',n(kv.grouped.projections)+' projections')}
  <p>MiniLM uses whole-document reuse. These experimental projections are excluded from the cost estimate.</p>${href(git+'/tree/main/projects/prefix-cache','View the experiment')}</section></div>`;
}
async function route(){
  const page=['model','health'].includes(location.hash.slice(1))?location.hash.slice(1):'roles';
  document.querySelectorAll('nav a').forEach(a=>{if(a.hash==='#'+page)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')});
  for(const id of ['roles','model','health'])$(id).hidden=id!==page;
  window.scrollTo(0,0);
  if(page==='roles')await find();
  else {const m=await request('/api/status');notice(m);model(m);health(m)}
}
window.onhashchange=()=>route().catch(failed);
route().catch(failed);

