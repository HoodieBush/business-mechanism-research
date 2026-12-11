"""Lawful history, real review routing and append-only management; zero inference."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_agent_repairs as fixtures
from business_mechanism import create_project
from business_mechanism.service import open_project
from business_mechanism.history import export_history, inspect_history, validate_histories
from business_mechanism.management import Registry
from business_mechanism.research_methods import load_policy
from business_mechanism.migration import migrate_project_copy
import business_mechanism
from experiments.insight_research.common import Pending, digest


class InheritanceManagement(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AgentRepairs(); self.f.setUp()

    def tearDown(self):
        self.f.tearDown()

    def history(self):
        f = self.f
        peer, job, target = f.peer(); peer.close()
        (f.ws.private/'model-canary.txt').write_text('PRIVATE_MODEL_CANARY')
        (f.ws.science/'unregistered-canary.txt').write_text('UNREGISTERED_CANARY')
        output = f.root/'history'
        descriptor = export_history(f.project, output, 'HIST-001')
        return output, descriptor, target

    def receive(self, output, mode='manual'):
        f = self.f; new = f.root/'received'
        create_project(new, 'Values are nonnegative', f.model, data=f.root/'data', histories=[output], experience_mode=mode)
        return new

    def test_history_excludes_private_and_unregistered_and_preserves_originals(self):
        output, descriptor, target = self.history()
        manifest = json.loads((output/'manifest.json').read_text())
        self.assertTrue(all(n == 'catalog.sqlite' or n.startswith(('public/','science/')) for n in manifest['files_sha256']))
        self.assertFalse(list(output.rglob('*canary*')))
        with sqlite3.connect(output/'catalog.sqlite') as db:
            raw = db.execute('SELECT body FROM docs WHERE ref=?',(target['ref'],)).fetchone()[0]
            self.assertEqual(json.loads(raw), target)
        self.assertEqual(descriptor['stage_id'],'HIST-001')

    def test_owned_history_both_roles_search_and_read_exact_originals(self):
        output, descriptor, target = self.history()
        new = self.receive(output, 'episode')
        # The new project owns bytes; external archive disappearance is harmless.
        output.rename(output.with_name('old-history'))
        f = self.f; f.ws.close()
        _,cfg,f.ws,f.backend = open_project(new); f.project = new
        self.assertEqual(f.ws.records('assessment'), [])
        args = {'query':'','archive_stage':'HIST-001','offset':0,'limit':8}
        search = f.ws.call('search_memory',args,'history-search')
        self.assertGreater(search['total'],0)
        ref = 'archive:HIST-001:'+target['ref']
        owner = f.ws.call('read_memory',{'ref':ref},'history-read')
        self.assertEqual(json.loads(owner['text'])['original'],target)
        peer, job, current = f.peer()
        try:
            self.assertEqual(peer.settings['project_archives'],cfg['settings']['project_archives'])
            got = peer.call('read_memory',{'ref':ref},'peer-history-read')
            self.assertEqual(json.loads(got['text'])['original'],target)
            listed = peer.call('search_memory',args,'peer-history-search')
            self.assertEqual(listed['total'],search['total'])
            self.assertNotIn('research_component',peer.tools)
        finally: peer.close()

    def test_tampering_traversal_and_duplicate_stage_rejected_before_create(self):
        output, descriptor, target = self.history()
        with self.assertRaisesRegex(ValueError,'unique'): validate_histories([output,output],'manual')
        with self.assertRaisesRegex(ValueError,'no-history'): validate_histories([output],'none')
        manifest = json.loads((output/'manifest.json').read_text())
        manifest['files_sha256']['../outside'] = '0'*64
        (output/'manifest.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError,'paths|scientific'): self.receive(output)
        self.assertFalse((self.f.root/'received').exists())

    def test_undrained_source_refuses_export_without_creating_destination(self):
        f = self.f
        (f.ws.private/'transport.json').write_text(json.dumps({'inflight':{'id':'already-paid'}}))
        with self.assertRaisesRegex(Pending,'undrained'): export_history(f.project,f.root/'blocked','HIST-X')
        self.assertFalse((f.root/'blocked').exists())

    def test_history_copy_migration_rebinds_owned_paths(self):
        output, descriptor, target = self.history(); new = self.receive(output)
        alias = self.f.root/'migration-alias'
        alias.symlink_to(self.f.root, target_is_directory=True)
        copied = alias/'migrated'
        migrate_project_copy(new,copied,baseline_package=Path(business_mechanism.__file__).parent,event_id='owned-history-copy')
        _,cfg,ws,_ = open_project(copied)
        try:
            path = Path(cfg['settings']['project_archives'][0]['path'])
            self.assertEqual(path, copied.resolve()/'history'/descriptor['stage_id'])
            self.assertEqual(inspect_history(path)['manifest_sha256'],descriptor['manifest_sha256'])
        finally:ws.close()

    def test_manual_history_read_enters_the_next_actual_request_payload(self):
        output, descriptor, target = self.history(); new = self.receive(output)
        f = self.f;f.ws.close();_,_,f.ws,f.backend = open_project(new);f.project = new
        calls = []
        def response(config,payload):
            calls.append(deepcopy(payload))
            if len(calls) == 1:
                self.assertIn('research_component',[t['function']['name'] for t in payload['tools']])
                name,args = 'read_memory',{'ref':'archive:HIST-001:'+target['ref']}
            else:
                self.assertIn(target['rationale'],json.dumps(payload,ensure_ascii=False))
                name,args = 'research_component',{'action':'list'}
            return {'response':{'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':'',
                'tool_calls':[{'id':'history-call-'+str(len(calls)),'type':'function',
                               'function':{'name':name,'arguments':json.dumps(args)}}]}}], 'usage':{'total_tokens':17}}}
        with patch('business_mechanism.transport.call_model',side_effect=response):
            f.backend.runtime.run(1);f.backend.runtime.run(1);f.backend.runtime.run(0)
        self.assertEqual(len(calls),2)
        self.assertEqual(f.ws.experience_context()['mode'],'manual')
        self.assertEqual(f.ws.experience_context()['items'],[])

    def test_policy_rejects_duplicate_keys_and_missing_applicability(self):
        with self.assertRaisesRegex(ValueError,'Duplicate'):
            load_policy('{"instructions":"a","instructions":"b"}')
        with self.assertRaises(ValueError): load_policy('{"instructions":"check"}')

    def policy(self):
        f = self.f
        f.ws.call('query_data',{'sql':'SELECT MIN(value) FROM observations','purpose':'Actual evidence for method proposal'},'method-evidence')
        event = f.ws.db.execute("SELECT id FROM events WHERE json_extract(body,'$.tool')='query_data' ORDER BY id DESC LIMIT 1").fetchone()[0]
        policy = {'instructions':'Check the denominator before comparing rates.', 'expected_improvement':'Avoid denominator substitution.',
                  'applicability':'Tasks with received count definitions.', 'stop_or_revert_conditions':'Keep unresolved if definitions are missing.'}
        file = f.ws.science/'policy.json';file.write_text(json.dumps(policy))
        ref = f.ws.file_ref(file,nature='unvalidated_policy')['ref'];f.ws.db.commit()
        return {'action':'register','artifact_ref':ref,'statement':'Check count definitions first.',
                'scope':'Unvalidated count-analysis procedure.','experience_event_refs':['event:'+str(event)]}

    def test_method_registration_review_dedup_and_no_factual_promotion(self):
        f = self.f; args = self.policy()
        first = f.ws.call('research_component',args,'method-1');self.assertTrue(first.get('ok',True),first)
        second = f.ws.call('research_component',args,'method-2')
        self.assertEqual(first['candidate_ref'],second['candidate_ref'])
        request = {'action':'request_review','candidate_ref':first['candidate_ref']}
        review = f.ws.call('research_component',request,'method-review-1');self.assertTrue(review.get('ok',True),review)
        again = f.ws.call('research_component',request,'method-review-2')
        self.assertEqual(review['review_job_ref'],again['review_job_ref'])
        self.assertFalse(review['policy_activated'])
        with self.assertRaisesRegex(ValueError,'never a factual premise'): f.ws.premise(review['method_target_ref'])
        job = f.ws.job(review['review_job_ref'])
        packet = json.loads((f.backend.prepare_job(job)/'packet.json').read_text())
        self.assertEqual(packet['candidate_record']['record_type'],'knowledge')
        self.assertIn('method_candidate_review',packet['candidate_record']['tags'])
        self.assertTrue(packet['release_review_contract']['ready'])
        before = f.backend.budget.snapshot();f.ws.close()
        _,_,f.ws,f.backend = open_project(f.project)
        listed = f.ws.call('research_component',{'action':'list'},'list-method')
        self.assertEqual(listed['total'],1);self.assertEqual(f.backend.budget.snapshot(),before)

    def test_method_rejects_invented_experience_and_stale_source(self):
        f = self.f; args = self.policy(); invalid = {**args,'experience_event_refs':['event:999999']}
        rejected = f.ws.call('research_component',invalid,'invented-method')
        self.assertFalse(rejected['ok'])
        first = f.ws.call('research_component',args,'actual-method')
        (f.ws.science/'policy.json').write_text('{}')
        rejected = f.ws.call('research_component',{'action':'request_review','candidate_ref':first['candidate_ref']},'stale-method')
        self.assertFalse(rejected['ok'])
        self.assertEqual(f.ws.jobs(),[])

    def test_registry_freeze_outcomes_idempotence_and_evidence_tampering(self):
        f = self.f;r = Registry.create(f.root/'registry')
        r.register({'id':'PROJ-BMR','kind':'project','title':'Framework research'})
        protocol = {'category':'engineering','question':'Can evidence survive history transfer?',
                    'comparison':'Exact source bytes','independent_unit':'Isolated fixture',
                    'success_criteria':'Originals and boundaries preserved','stop_conditions':'Stop on failed check',
                    'exposure':'development'}
        spec = {'id':'ENG-HISTORY','kind':'study','title':'History acceptance','parent_id':'PROJ-BMR','protocol':protocol}
        r.register(spec)
        with self.assertRaisesRegex(ValueError,'Freeze'):r.record('ENG-HISTORY','early-run',kind='status',value='running',reason='Invalid early launch')
        r.record('ENG-HISTORY','early-pause',kind='status',value='paused',reason='Paused before any actual execution')
        with self.assertRaisesRegex(ValueError,'Freeze'):r.record('ENG-HISTORY','pause-bypass',kind='status',value='running',reason='A pause cannot bypass freezing')
        # Use a successor after this deliberately premature pause; no counter reset.
        r.register({**spec,'id':'ENG-HISTORY-V2','supersedes_id':'ENG-HISTORY'})
        file = f.root/'protocol.json';file.write_text(json.dumps(protocol))
        first = r.record('ENG-HISTORY-V2','freeze-1',kind='freeze',reason='Frozen before checks',paths=[file])
        self.assertNotEqual(first['evidence'][0]['path'],str(file))
        self.assertEqual(first,r.record('ENG-HISTORY-V2','freeze-1',kind='freeze',reason='Frozen before checks',paths=[file]))
        run = r.register({'id':'RUN-HISTORY','kind':'run','title':'Fixture invocation','parent_id':'ENG-HISTORY-V2','workspace':str(f.project)})
        self.assertTrue(run['source_identity'])
        r.record('ENG-HISTORY-V2','eng-pass',kind='outcome',dimension='engineering',value='passed',reason='Actual engineering evidence',paths=[file])
        state = next(x for x in r.board()['entries'] if x['spec']['id']=='ENG-HISTORY-V2')
        self.assertEqual(state['outcomes'],{'engineering':'passed'})
        self.assertTrue(r.verify()['passed'])
        with sqlite3.connect(r.path) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError,'append-only'):db.execute("UPDATE events SET hash='bad'")
        file.write_text('changed')
        self.assertFalse(r.verify()['passed'])

    def test_registry_spec_changes_require_successor_and_cas_detects_race(self):
        r = Registry.create(self.f.root/'registry');spec = {'id':'PROJ-BMR','kind':'project','title':'Original'}
        r.register(spec)
        with self.assertRaisesRegex(ValueError,'successor'):r.register({**spec,'title':'Changed'})
        r.record('PROJ-BMR','note',kind='note',reason='History remains immutable')
        with self.assertRaisesRegex(ValueError,'head changed'):
            r.record('PROJ-BMR','race',kind='note',reason='Stale concurrent writer',expected_head='old')

    def test_frozen_source_can_evolve_without_rewriting_old_protocol_bytes(self):
        r = Registry.create(self.f.root/'registry')
        r.register({'id':'PROJ-BMR','kind':'project','title':'Frozen inputs'})
        file = self.f.root/'source.py';file.write_text('original')
        frozen = r.record('PROJ-BMR','freeze',kind='freeze',reason='Save original bytes',paths=[file])
        file.write_text('next version')
        self.assertTrue(r.verify()['passed'])
        self.assertEqual(Path(frozen['evidence'][0]['path']).read_text(),'original')


if __name__ == '__main__': unittest.main()
