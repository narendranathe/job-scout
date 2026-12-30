"""Rank roles for engineering teams. Publish only evidence from public job postings."""
from __future__ import annotations
import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import math
import re
import time
from urllib.parse import urlsplit
import numpy as np
from model import DIM, VERSION

TRACKS = {
    'data': 'Data engineer building data pipelines, analytics, SQL, Spark, Airflow, dbt and data warehouses.',
    'agents': 'AI engineer building LLM agents, retrieval, RAG, tool calling, evaluation and observability.',
    'ml': 'Machine learning engineer building inference platforms, model deployment, GPUs and training infrastructure.',
    'stream': 'Streaming infrastructure engineer building distributed real time systems with Kafka, Flink and CDC.'
}
TERMS = {
    'data': ['Data engineering', 'SQL', 'Python', 'Spark', 'dbt', 'Snowflake', 'Airflow', 'Databricks', 'ETL', 'data warehouse', 'data pipelines'],
    'agents': ['LLM', 'RAG', 'retrieval', 'MCP', 'agentic', 'AI agents', 'embeddings', 'evaluation', 'vector search', 'observability', 'language models'],
    'ml': ['machine learning', 'PyTorch', 'inference', 'GPU', 'Kubernetes', 'model serving', 'MLOps', 'training infrastructure', 'model deployment'],
    'stream': ['Kafka', 'Flink', 'streaming', 'distributed systems', 'real time', 'CDC', 'Kinesis', 'stream processing'],
}
HOSTS = {'jobs.ashbyhq.com','www.google.com','boards.greenhouse.io','job-boards.greenhouse.io',
         'jobs.lever.co','careers.smartrecruiters.com','jobs.smartrecruiters.com','jobs.jobvite.com',
         'apply.workable.com','walmart.wd504.myworkdayjobs.com','nvidia.wd5.myworkdayjobs.com','careers.microsoft.com','www.amazon.jobs'}
PATTERNS = {t: re.compile(r'(?<!\w)' + re.escape(t).replace(r'\ ',r'[\s-]+') +
                          (r's?' if t.lower() in ('llm','gpu','evaluation','data warehouse') else '') +
                          r'(?!\w)', re.I) for tags in TERMS.values() for t in tags}


def clean(s):
    return ' '.join(re.sub(r'<[^>]{1,250}>', ' ', str(s or '')).split())


def clock(value):
    d = datetime.fromisoformat(value)
    if d.utcoffset() is None:
        raise ValueError('Timestamp missing offset')
    return d.astimezone(timezone.utc)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def prepare(job):
    url = job['url']
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc not in HOSTS or len(url)>1024 or '\\' in url:
        raise ValueError('Source outside the approved public boards')
    title = clean(job['title'])[:155]
    company = clean(job['company'])[:90]
    desc = clean(job['description'])[:40000]
    if not title or not desc or not company:
        raise ValueError('Missing posting fields')
    seen = clock(job['last_seen_at']).isoformat()
    matches = [(hit.start(), hit.end(), term) for term, pattern in PATTERNS.items()
               if (hit := pattern.search(desc))]
    matches.sort()
    skills = [m[2] for m in matches]
    # Only publish observed terms. Avoid exposing full posting text or any job seeker data.
    doc = title + '. ' + ', '.join(skills) + '. ' + desc[:470]
    board=parsed.netloc=='www.google.com' and '/results/' in parsed.path and parsed.path.endswith('/results/')
    identity=url if not board else url+'\n'+title+'\n'+clean(job.get('location'))
    return dict(id=digest(identity)[:24], board=board, title=title, company=company, url=url, seen=seen,
                location=clean(job.get('location'))[:105], skills=skills), doc


def on_approved_boards(feed):
    """The feed without postings whose https link is on a host this index does not
    publish. JobScout reads more boards than Role Radar approves, and those
    postings are left out. Any other bad link stays in, so batch() still refuses
    the whole release."""
    keep, skipped = [], {}
    for job in feed['jobs']:
        parsed = urlsplit(str(job.get('url') or ''))
        if parsed.scheme == 'https' and parsed.netloc and parsed.netloc not in HOSTS:
            skipped[parsed.netloc] = skipped.get(parsed.netloc, 0) + 1
        else:
            keep.append(job)
    if skipped:
        print('SKIPPED outside approved boards', skipped, flush=True)
    return dict(feed, jobs=keep)


def batch(feed):
    rows = [prepare(job) for job in feed['jobs'] if job.get('is_active')]
    if not rows or len(rows)>2000 or len({row[0]['id'] for row in rows}) != len(rows):
        raise ValueError('Empty, oversized or ambiguous feed')
    exported = clock(feed['exported_at'])
    if any(clock(row[0]['seen']) > exported for row in rows):
        raise ValueError('Future observation')
    return rows


def lexical(docs, query):
    words = lambda text: re.findall(r'[a-z0-9]+', text.lower())
    counts = [Counter(words(text)) for text in docs]
    avg = max(1, sum(c.total() for c in counts) / len(docs))
    scores = np.zeros(len(docs))
    for term in set(words(query)) - {'and','the','to','with','a','for','of','in','or'}:
        n = sum(term in c for c in counts)
        idf = math.log1p((len(docs)-n+.5)/(n+.5))
        for i,c in enumerate(counts):
            freq = c[term]
            scores[i] += idf*(freq*2.2)/(freq+1.2*(.25+.75*c.total()/avg))
    return scores


def blend(lex, semantic):
    return .65 * semantic + .35 * lex / max(float(lex.max()),1e-6)


def score(rows, matrix, queries):
    docs = [doc for _,doc in rows]
    for i,(key,query) in enumerate(TRACKS.items()):
        lex = lexical(docs,query)
        cos = matrix @ queries[i]
        combined = blend(lex,cos)
        for j,(row,_) in enumerate(rows):
            row.setdefault('scores',{})[key]=round(float(combined[j]),5)
    return [row for row,_ in rows]


def encode_key(doc):
    return digest(VERSION + '\n' + doc)


def decode(text):
    val = np.frombuffer(base64.b64decode(text, validate=True),dtype='<f4')
    if val.shape != (DIM,) or not np.isfinite(val).all() or abs(np.linalg.norm(val)-1)>.001:
        raise ValueError('Bad cached embedding')
    return val


def refresh(rows,encoder,previous,token_count):
    """Reuse only identical model inputs. Rebuild all metadata and ranks on every run."""
    docs=[doc for _,doc in rows]
    keyed={encode_key(doc): doc for doc in docs}
    new={k:s for k,s in keyed.items() if k not in previous}
    cache={k:previous[k] for k in keyed if k in previous}
    before=time.perf_counter()
    for k,vec in zip(new,encoder.embed(list(new.values())),strict=True):
        cache[k]=base64.b64encode(vec.astype('<f4').tobytes()).decode()
    matrix=np.stack([decode(cache[encode_key(doc)]) for doc in docs])
    elapsed=round((time.perf_counter()-before)*1000,1)
    counts={k:token_count(s) for k,s in keyed.items()}
    stats=dict(rows=len(rows), computed=len(new), reused=len(rows)-len(new),
               tokens_full=sum(counts[encode_key(s)] for s in docs),
               tokens_incremental=sum(counts[k] for k in new), embedding_ms=elapsed)
    return matrix,cache,stats

