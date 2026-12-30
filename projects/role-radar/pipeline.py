"""Cloud batch. Treat the input as untrusted data and keep publishing in a separate job."""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from urllib.request import urlopen
import tempfile
import subprocess
import numpy as np

from model import Encoder, VERSION, REV
from radar import TRACKS, TERMS, clock, digest, batch, blend, lexical, on_approved_boards, refresh, score

ROOT=Path(__file__).resolve().parent
DEPS=Path(os.environ.get('RADAR_DEPS',ROOT/'deps'))
sys.path.extend([str(DEPS/'watch/projects/feed-watch'), str(DEPS/'audit/projects/score-reconciliation')])
from feed_watch import Watchdog
from reconcile import audit, verify_rust

FEED='frontend/public/api-data.json'
COST_PER_MILLION=.02
PROBES=[
    ('Build a Kafka consumer and handle replayed events', 'Kafka engineer implementing idempotent streaming data ingestion'),
    ('Reduce inference time for models running on GPUs', 'ML systems engineer optimizing GPU serving latency'),
    ('Maintain an enterprise data warehouse', 'Analytics engineer managing SQL tables and warehouse data quality'),
    ('Evaluate generated answers against retrieved documents', 'LLM engineer evaluating retrieval augmented generation with RAG evidence'),
    ('Manage payroll and employee benefits', 'Payroll administrator coordinating benefit plans and compensation'),
    ('Find malicious network traffic and respond to incidents','Cybersecurity analyst monitoring network intrusion alerts'),
    ('Design layouts for mobile apps','Product designer building iOS interfaces and interaction prototypes'),
    ('Close enterprise software deals','Sales executive negotiating software contracts with corporate buyers'),
    ('Provision cloud servers with infrastructure as code','Platform engineer automating cloud infrastructure in Terraform'),
    ('Monitor the quality of machine learning training data','ML data engineer measuring dataset drift and training set quality'),
    ('Build a credit risk model for loans','Quantitative credit analyst estimating default risk for borrowers'),
    ('Analyze experiments on checkout conversion','Product analyst measuring A/B tests on e-commerce purchases'),
]


def evaluate(encoder):
    """A fixed smoke set. This is not a hiring relevance label for live job postings."""
    queries,docs = map(list,zip(*PROBES))
    v=encoder.embed(queries+docs)
    report={}
    for mode in ['bm25','semantic','hybrid']:
        ranks=[]
        for i,q in enumerate(queries):
            lex=lexical(docs,q)
            sem=v[len(queries):] @ v[i]
            scores=dict(bm25=lex,semantic=sem,hybrid=blend(lex,sem))[mode]
            ranks.append(1+int(np.count_nonzero(np.delete(scores,i)>=scores[i])))
        report[mode]=dict(top1=ranks.count(1), mrr=round(float(np.mean([1/r for r in ranks])),4),ranks=ranks)
    return dict(queries=len(queries),**report)


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(Path(path).read_bytes())


def save(path,value):
    Path(path).write_text(json.dumps(value,separators=(',',':'),allow_nan=False)+'\n')


def apply_freshness(rows, exported):
    monitor=Watchdog(target_ms=48*3600*1000, silence_ms=48*3600*1000)
    for r,_ in rows:
        monitor.observe(r['id'],clock(r['seen']),0,r['id'])
    silent=set(monitor.status(clock(exported))['investigate'])
    for row,_ in rows:
        row['aging']=row['id'] in silent
    return len(silent)


def release(rows, ranked, passed):
    # Each receipt represents a newly computed ranking with current metadata.
    stamp=now()
    expected=[dict(transaction_id=row['id']) for row,_ in rows]
    receipts=[dict(transaction_id=r['id'],created_at=stamp,model_version=VERSION,
                   prediction=int(not r['aging'])) for r in ranked
              if set(r.get('scores',{}))==set(TRACKS)
              and all(np.isfinite(v) for v in r['scores'].values())]
    return audit(expected,receipts,now(),VERSION,approved=passed)


def kv_check(rows):
    """Separate attention replay on real job titles. MiniLM uses document caching only."""
    probes=[]
    for r,_ in rows[:12]:
        for track in ('data','agents','ml'):
            probes.append(dict(id=r['id']+track,model='tiny-v1',scope='public',task=track,
                               prompt=TRACKS[track]+' Compare this role with the request. Role '+r['title']))
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/'titles.jsonl'
        p.write_text(''.join(json.dumps(item)+'\n' for item in probes))
        return json.loads(subprocess.check_output(['node',str(ROOT.parent/'prefix-cache/replay.mjs'),str(p),'512']))


def measure(history):
    full=sum(h['tokens_full'] for h in history)
    actual=sum(h['tokens_incremental'] for h in history)
    return dict(rows=sum(h['rows'] for h in history),computed=sum(h['computed'] for h in history),
                tokens_full=full,tokens_incremental=actual,usd_per_million=COST_PER_MILLION,
                estimated_full=round(full*COST_PER_MILLION/1e6,8),
                estimated_incremental=round(actual*COST_PER_MILLION/1e6,8))


def source_window(encoder,count,shas):
    cache={}
    history=[]
    for sha in shas:
        with urlopen('https://raw.githubusercontent.com/narendranathe/job-scout/'+sha+'/'+FEED,timeout=45) as r:
            feed=json.loads(r.read(15000000))
        rows=batch(on_approved_boards(feed))
        matrix,cache,stat=refresh(rows,encoder,cache,count)
        stat.update(sha=sha,at=feed['exported_at'])
        history.append(stat)
        print('MEASURE',stat,flush=True)
    return cache,dict(version=VERSION,history=history,totals=measure(history))


def parity(rows, encoder, cached, qvectors):
    """Cold verification is separate from the cost projection."""
    t=perf_counter()
    full=encoder.embed([doc for _,doc in rows])
    ms=round((perf_counter()-t)*1000,1)
    worst=float(np.max(np.abs(cached-full)))
    if not np.allclose(full,cached,atol=2e-5,rtol=0):
        raise RuntimeError('Unexpected vector drift')
    baseline=score([(dict(row),doc) for row,doc in rows],full,qvectors)
    current=score(rows,cached,qvectors)
    def top(ranked,k):
        return [r['id'] for r in sorted(ranked,key=lambda r:(-r['scores'][k],r['id']))[:10]]
    matching=sum(top(baseline,k)==top(current,k) for k in TRACKS)
    return dict(rows=len(rows),cold_ms=ms,max_error=worst,matching_top10=matching)


def main():
    import tiktoken
    out=Path('out')
    out.mkdir(exist_ok=True)
    before=Path(os.environ.get('RADAR_PREVIOUS','previous'))
    feed=read_json(ROOT.parents[1]/FEED)
    rows=batch(on_approved_boards(feed))
    age=(clock(now())-clock(feed['exported_at'])).total_seconds()
    if not 0<=age<=86400:
        raise RuntimeError('Export expired or future dated. Keep the last good release.')
    aging=apply_freshness(rows,feed['exported_at'])
    if aging>=len(rows):
        raise RuntimeError('All postings are aging')
    print(f'SOURCE {len(rows)} roles, {aging} aging',flush=True)
    tok=tiktoken.get_encoding('cl100k_base')
    count=lambda s:len(tok.encode_ordinary(s))
    encoder=Encoder()
    print('Model loaded',VERSION,flush=True)
    prev=read_json(before/'latest.json') if (before/'latest.json').exists() else {}
    if prev and (clock(prev['exported'])>clock(feed['exported_at']) or len(rows)<.6*len(prev['jobs'])):
        raise RuntimeError('Feed regressed or shrank over 40%. Inspect before rollout.')
    if prev.get('version')==VERSION and (before/'cache.json').exists():
        cache=read_json(before/'cache.json')
        window=prev['window']
    else:
        cache,window=source_window(encoder,count,read_json(ROOT/'window.json'))
    matrix,cache,usage=refresh(rows,encoder,cache,count)
    queries=encoder.embed(list(TRACKS.values()))
    checks=evaluate(encoder)
    # Repeat full verification on change or explicit runs. Scheduled runs keep
    # a small deterministic sample so the cache has a genuine operational benefit.
    if os.getenv("GITHUB_EVENT_NAME")=="schedule" and prev.get('version')==VERSION and prev.get('parity'):
        sample=np.linspace(0,len(rows)-1,min(8,len(rows)),dtype=int)
        fresh=encoder.embed([rows[i][1] for i in sample])
        if not np.allclose(fresh,matrix[sample],atol=2e-5,rtol=0):
            raise RuntimeError("Sample drift. Stop publication.")
        check={**prev['parity'],'verified_sample':len(sample),
               'note':f"Last full rebuild at {prev['parity'].get('verified_at',prev['built'])}. This scheduled run rechecked {len(sample)} evenly spaced vectors."}
    else:
        check=parity(rows,encoder,matrix,queries)
        check['verified_at']=now()
    print('PARITY',check,'EVAL',checks,flush=True)
    ranked=score(rows,matrix,queries)
    approved=checks['hybrid']['top1']>=8 and check['matching_top10']==len(TRACKS)
    report=release(rows,ranked,approved)
    injected=release(rows,ranked[:-1]+ranked[:1],approved)
    if injected['decision']!='HOLD' or injected['missing']!=1:
        raise RuntimeError('Negative control failed')
    verify=verify_rust([report,injected])
    if report['decision']!='READY':
        raise RuntimeError('Release blocked '+str(report['reasons']))
    kv=kv_check(rows)
    result=dict(schema=1,version=VERSION,model_revision=REV,exported=feed['exported_at'],
                built=now(),run=os.getenv('GITHUB_RUN_ID'),source=os.getenv('GITHUB_SHA'),
                jobs=ranked,terms=TERMS,aging=aging,window=window,current=usage,checks=checks,
                parity=check, audit={k:report[k] for k in ('expected','received','missing','decision')},
                negative_control=injected['decision'],rust=verify,kv=kv)
    save(out/'latest.json',result)
    save(out/'cache.json',cache)
    save(out/'evidence.json',{k:v for k,v in result.items() if k not in ['jobs','terms']})
    print('RELEASE',report['decision'],usage,window['totals'],flush=True)


if __name__=='__main__':
    main()

