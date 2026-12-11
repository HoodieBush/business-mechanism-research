"""Citable spec -> durable prevalidation -> reopen -> patch -> real import."""
import json
import sqlite3
import unittest
from copy import deepcopy
import test_agent_repairs as fixtures
from business_mechanism import authorize_capacity
from business_mechanism.engine import Reviewer, source_identity
from business_mechanism.engine import ReviewerRuntime
from business_mechanism.transport import ExecutionJournal
from business_mechanism.allocations import review_allocation
from business_mechanism.review_drafts import ReviewDrafts
from experiments.insight_research.common import digest


class ReferenceRecovery(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.AgentRepairs();self.f.setUp();self.ws=self.f.ws
        h=self.ws.call('save_hypothesis',{'kind':'data_quality','statement':'Values are nonnegative.',
            'scope':'Synthetic full table','prediction':'Minimum is zero.','falsification':'Negative values.',
            'alternatives':['Possible censoring.'],'evidence_refs':[],'parent_ref':None},'spec-h')
        with self.ws.db:
            self.target=self.ws.add('assessment',{'hypothesis_ref':h['ref'],'result_refs':[],
                'status':'inconclusive','rationale':'Synthetic reference contract; not a scientific finding.'})
        code=self.ws.science/'declared.py';code.write_text('print("independent computation still required")\n')
        self.spec={'dataset_ref':self.ws.file_ref(self.ws.public/'business.sqlite')['ref'],'filter':'all rows',
            'sampling':'census','entity':['id'],'grouping':{},'transformations':[],
            'estimator':'minimum','uncertainty':'none','required_components':['numeric_claim'],
            'code_ref':self.ws.file_ref(code)['ref'],'claim_level':'descriptive','sampling_mode':'census'}
        item=self.ws.call('register_analysis_spec',{'target_ref':self.target['ref'],'spec':self.spec},'spec')
        self.ref=item['analysis_spec_ref']
        self.job=next(j for j in self.ws.jobs('pending')if j['target_ref']==self.target['ref'])
        self.inputs=self.f.backend.prepare_job(self.job)
        self.settings={'research_profile':'paired_critic_v1','model_config':self.f.model,
            'limits':self.ws.settings['limits'],'release_sources':source_identity()}
        self.peer=Reviewer(self.f.project/'reviews'/self.job['ref']/'critic',self.inputs,self.settings)

    def tearDown(self):
        self.peer.close();self.f.tearDown()

    def body(self):
        body=fixtures.example('review_clean')
        body.update(target_conclusion='insufficient_evidence',source_refs=[self.target['ref'],self.ref],
            checks_performed=[],coverage_checks=[],issues=[],open_issue_ids=[],
            next_action='No new computation was performed. Preserve the unknown scientific result.')
        return body

    def test_frozen_spec_is_readable_citable_and_importable_without_factual_clearance(self):
        contract=self.peer.call('get_review_contract',{},'get-contract')
        self.assertEqual(contract['citable_analysis_metadata'][0]['ref'],self.ref)
        read=self.peer.call('read_memory',{'ref':self.ref,'offset':0,'limit':12000},'read-spec')
        self.assertEqual(json.loads(read['text'])['spec'],self.spec|{'identification_strategy':None,'identification_evidence_refs':[]})
        raw=json.dumps(self.body());result=self.peer.call('validate_review_submission',{'raw_arguments':raw},'validate-spec')
        self.assertTrue(result['valid'],result)
        self.assertEqual(ReviewDrafts(self.peer).read(result['draft_ref'])['raw_arguments'],raw)
        self.peer.call('commit_review',result['commit_call']['arguments'],'commit-spec')
        self.f.backend.import_feedback(self.job,self.peer)
        review=self.ws.record(self.ws.job(self.job['ref'])['review_ref'])
        self.assertIn(self.ref,review['source_refs']);self.assertFalse(self.ws.clearance(self.target['ref']))

    def test_invalid_reference_has_field_path_and_survives_reopen_for_local_patch(self):
        body=self.body();body['source_refs'][1]='analysis:'+'f'*24
        raw=json.dumps(body);result=self.peer.call('validate_review_submission',{'raw_arguments':raw},'bad-spec')
        self.assertFalse(result['valid']);self.assertIn('/source_refs/1',[e['path']for e in result['validation_errors']])
        self.peer.close();self.peer=Reviewer(self.peer.root,self.inputs,self.settings,reopen=True)
        packet=ReviewDrafts(self.peer).packet();self.assertEqual(packet['draft_ref'],result['draft_ref'])
        repaired=self.peer.call('patch_review_draft',{'draft_ref':result['draft_ref'],'expected_hash':result['draft_hash'],
            'field_changes':[{'op':'set','path':'/source_refs/1','value':self.ref}]},'patch-spec')
        self.assertTrue(repaired['valid'],repaired)
        authored=json.loads(ReviewDrafts(self.peer).read(repaired['draft_ref'])['raw_arguments'])
        self.assertEqual(authored,self.body())
        self.peer.call('commit_review',repaired['commit_call']['arguments'],'commit-patched')
        self.assertEqual(self.peer.report()['next_action'],body['next_action'])

    def test_metadata_is_not_an_affected_object_or_fact_or_computation(self):
        with self.assertRaises(ValueError):self.ws.premise(self.ref)
        body=self.body();issue=deepcopy(next(a['issues'][0]for _,_,a in fixtures.examples('critic')if a.get('issues')))
        issue['affected_refs']=[self.ref];body.update(issues=[issue],open_issue_ids=[issue['issue_id']])
        errors=ReviewDrafts(self.peer).validate(json.dumps(body))
        self.assertTrue(any(e['error_code']=='invalid_affected_ref'for e in errors))
        with self.assertRaises(ValueError):self.peer.action(self.ref)

    def test_changed_or_foreign_spec_cannot_be_cited(self):
        with self.assertRaises(ValueError):self.peer.references(['analysis:'+'0'*24])
        with self.ws.db:self.ws.db.execute('UPDATE release_analysis_specs SET version=?',('changed',))
        with self.assertRaises(ValueError):self.ws.references([self.ref])

    def test_compaction_retains_the_actual_failed_prevalidation_repair_head(self):
        body=self.body();body['source_refs'][1]='analysis:'+'e'*24
        saved=self.peer.call('validate_review_submission',{'raw_arguments':json.dumps(body)},'precompact')
        self.peer.review_allocation=review_allocation(self.ws,self.f.backend.budget,self.job['ref'])
        journal=ExecutionJournal(self.peer,self.f.model,self.f.backend.budget,'critic:'+self.job['ref'],memory=False,guard=self.f.backend.guard)
        rt=ReviewerRuntime(self.peer,self.f.model,journal=journal)
        rt.cp['messages']=rt.initial();rt.save();rt.compact()
        wire=rt.payload()
        self.assertIn(saved['draft_ref'],json.dumps(wire))
        self.assertIn('/source_refs/1',json.dumps(wire))
        self.assertEqual(ReviewDrafts(self.peer).current()['raw_arguments'],json.dumps(body))
        self.assertEqual(self.f.backend.budget.snapshot()['http_attempts'],0)


class AdditionalCapacity(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.AgentRepairs();self.f.setUp()

    def tearDown(self):self.f.tearDown()

    def test_new_capacity_preserves_rows_unknown_cost_and_is_idempotent(self):
        budget=self.f.backend.budget;payload={'max_tokens':32,'messages':[{'role':'user','content':'synthetic'}]}
        budget.reserve('historical','researcher',payload);budget.settle('historical',digest(payload),{'total_tokens':25})
        budget.reserve('historical-unknown','critic',payload);budget.settle('historical-unknown',digest(payload),None)
        before=budget.snapshot()
        with budget.connect()as db:rows=db.execute('SELECT * FROM attempts').fetchall();identity=db.execute('SELECT * FROM identity').fetchall()
        args={'tokens':5000,'requests':8,'event_id':'explicit-new-test','reason':'Synthetic explicit finite additional authorization.'}
        receipt=authorize_capacity(self.f.project,**args)
        self.assertEqual(receipt,authorize_capacity(self.f.project,**args))
        after=budget.snapshot();self.assertEqual(after['remaining_tokens'],5000);self.assertEqual(after['remaining_http_attempts'],8)
        self.assertEqual(after['unknown_reserve'],before['unknown_reserve'])
        with budget.connect()as db:
            self.assertEqual(rows,db.execute('SELECT * FROM attempts').fetchall());self.assertEqual(identity,db.execute('SELECT * FROM identity').fetchall())
        with self.assertRaises(ValueError):authorize_capacity(self.f.project,**(args|{'tokens':6000}))
        with budget.connect()as db:
            with self.assertRaises(sqlite3.IntegrityError):db.execute('DELETE FROM release_capacity_grants')


if __name__=='__main__':unittest.main()
