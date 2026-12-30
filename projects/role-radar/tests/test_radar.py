import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
import numpy as np
import radar as r
import pipeline as p

AT='2026-12-20T18:00:00+00:00'


def data():
    base=dict(company='Example',title='Data engineer',description='Use Kafka and dbt. Refresh SQL tables.',
              location='CA',is_active=True,last_seen_at=AT)
    return dict(exported_at=AT,jobs=[dict(base,url='https://jobs.ashbyhq.com/demo/'+str(i)) for i in range(2)])


class Unit:
    def embed(self,texts):
        return np.eye(1,r.DIM,dtype='<f4').repeat(len(texts),axis=0)


class Case(unittest.TestCase):
    def test_distinct_roles_one_input(self):
        rows=r.batch(data())
        mat,c,usage=r.refresh(rows,Unit(),{},len)
        self.assertEqual(usage['computed'],1)
        self.assertEqual(len(mat),2)
        self.assertEqual(r.refresh(rows,Unit(),c,len)[2]['computed'],0)
        self.assertNotEqual(rows[0][0]['id'],rows[1][0]['id'])

    def test_model_or_text_change_forces_recompute(self):
        rows=r.batch(data())
        _,c,_=r.refresh(rows,Unit(),{},len)
        with patch.object(r,'VERSION','new'):
            self.assertEqual(r.refresh(rows,Unit(),c,len)[2]['computed'],1)
        rows[0]=(rows[0][0],rows[0][1]+' Kafka')
        self.assertEqual(r.refresh(rows,Unit(),c,len)[2]['computed'],1)

    def test_denies_duplicate_url_and_empty(self):
        d=data()
        d['jobs'][0]=d['jobs'][1]
        with self.assertRaises(ValueError):r.batch(d)
        with self.assertRaises(ValueError):r.batch(dict(jobs=[]))

    def test_unsafe_links_and_future_clock(self):
        for field,value in [('url','javascript:alert(1)'),('url','https://example.org/job/3'),
                            ('last_seen_at','2030-02-01T00:00:00Z'),('last_seen_at','2026-12-20')]:
            d=data()
            d['jobs'][0][field]=value
            with self.assertRaises(ValueError):r.batch(d)

    def test_postings_outside_approved_boards_are_left_out_not_fatal(self):
        d=data()
        d['jobs'].append(dict(d['jobs'][0],url='https://careers.example.org/job/9'))
        kept=r.on_approved_boards(d)
        self.assertEqual(len(kept['jobs']),2)
        self.assertEqual(len(d['jobs']),3)
        self.assertEqual(len(r.batch(kept)),2)
        with self.assertRaises(ValueError):r.batch(d)

    def test_unsafe_links_are_never_filtered_away(self):
        for url in ('javascript:alert(1)','http://jobs.ashbyhq.com/demo/9',''):
            d=data()
            d['jobs'][0]['url']=url
            kept=r.on_approved_boards(d)
            self.assertEqual(len(kept['jobs']),2)
            with self.assertRaises(ValueError):r.batch(kept)

    def test_columns_are_limited(self):
        d=data()
        d['jobs'][0]['private_note']='test note'
        row,_=r.batch(d)[0]
        self.assertFalse({'private_note','description','application_status'} & set(row))
        self.assertEqual(row['skills'],['Kafka','dbt','SQL'])

    def test_aging_boundary(self):
        rows=r.batch(data())
        rows[0][0]['seen']='2026-12-18T17:59:59Z'
        rows[1][0]['seen']='2026-12-18T18:00:00Z'
        self.assertEqual(p.apply_freshness(rows,AT),1)
        self.assertTrue(rows[0][0]['aging'])

    def test_fails_on_missing_result_and_partial_scores(self):
        rows=r.batch(data())
        p.apply_freshness(rows,AT)
        good=[dict(row,scores=dict.fromkeys(r.TRACKS,.21)) for row,_ in rows]
        self.assertEqual(p.release(rows,good,True)['decision'],'READY')
        self.assertEqual(p.release(rows,good,False)['decision'],'HOLD')
        self.assertEqual(p.release(rows,[good[0],good[0]],True)['missing'],1)
        good[0]['scores']['data']=float('nan')
        self.assertEqual(p.release(rows,good,True)['decision'],'HOLD')

    def test_corrupt_cache(self):
        with self.assertRaises(ValueError):r.decode('AAAA')

    def test_cost_inputs_only(self):
        t=p.measure([dict(tokens_full=1_000_000,tokens_incremental=100_000,rows=10,computed=1)])
        self.assertEqual((t['estimated_full'],t['estimated_incremental']),(.02,.002))

    def test_lexical(self):
        self.assertEqual(r.lexical(['data warehouse','model inference'],'inference').argmax(),1)
        self.assertEqual(r.lexical(['a','the'],'unseen').sum(),0)

