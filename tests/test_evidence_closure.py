"""Execution and evidence handoffs through real facades; no provider calls."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch
import test_agent_repairs as fixtures
from business_mechanism import convergence, verification_tasks
from business_mechanism.allocations import review_allocation
from business_mechanism.context_window import fit_final_payload
from business_mechanism.discussion import Discussion
from business_mechanism.engine import Reviewer, ReviewerRuntime, source_identity
from business_mechanism.graph import open_graph
from business_mechanism.transport import ExecutionJournal
from business_mechanism.workflow import coverage_errors
from experiments.insight_research.common import Pending, digest, encoded
from experiments.insight_research.cost_context_v01.wire import validate_pairs
from experiments.insight_research.prompt_runtime_v05.examples import examples


class EvidenceClosure(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.AgentRepairs(); self.f.setUp()
        self.ws, self.backend = self.f.ws, self.f.backend
        self.peer, self.job, self.target = self.f.peer()
        self.peers = [self.peer]

    def tearDown(self):
        for p in self.peers: p.close()
        self.f.tearDown()

    def runtime(self, peer=None):
        peer = peer or self.peer
        allocation = review_allocation(self.ws, self.backend.budget, self.job['ref'])
        peer.review_allocation = allocation
        journal = ExecutionJournal(peer, self.f.model, self.backend.budget, 'critic:'+self.job['ref'],
                                   memory=False, guard=self.backend.guard)
        runtime = ReviewerRuntime(peer, self.f.model, journal=journal)
        runtime.cp['messages'] = runtime.initial(); runtime.save()
        return runtime

    def review(self, peer, target, **changes):
        q = peer.call('query_data', {'sql': 'SELECT MIN(value) FROM observations',
                      'purpose': 'Independent exact zero in the synthetic fixture'}, 'minimum')
        body = fixtures.example('review_clean')
        body.update(source_refs=[target['ref']], checks_performed=[{'action_ref': q['action_ref'],
            'finding': 'The actual supplied minimum is zero.', 'artifact_refs': []}],
            coverage_checks=[{'component': 'claim_evidence', 'action_ref': q['action_ref'],
                              'output_pointer': '/preview/0/0', 'relation': 'eq', 'expected': 0}])
        body.update(changes)
        return body

    def directed_rebuttal(self):
        issue = deepcopy(next(a['issues'][0] for _, _, a in examples('critic') if a.get('issues')))
        issue.update(issue_id='original-condition', affected_refs=[self.target['ref']],
                     description='Retain ALL original conditions, NOT only the first three.',
                     action_refs=[], check_artifact_refs=[])
        body = self.review(self.peer, self.target, target_conclusion='changes_needed',
                           issues=[issue], open_issue_ids=[issue['issue_id']])
        self.peer.call('record_review', body, 'first-review')
        self.backend.import_feedback(self.job, self.peer)
        review = self.ws.job(self.job['ref'])['review_ref']
        with self.ws.db:
            self.ws.respond({'review_ref': review, 'issue_id': issue['issue_id'], 'disposition': 'rebut',
                'rationale': 'Inspect the exact original source before accepting this criticism.',
                'evidence_refs': [self.target['hypothesis_ref']], 'replacement_refs': []}, None)
        job = next(j for j in self.ws.jobs('pending') if j['parent_review_ref'] == review)
        self.ws.call('request_review', {'job_ref': job['ref'], 'reason': 'Bounded original-condition recheck'}, 'recheck')
        inputs = self.backend.prepare_job(job)
        peer = Reviewer(self.f.project/'reviews'/job['ref']/'critic', inputs,
                        {'research_profile': 'paired_critic_v1', 'model_config': self.f.model,
                         'limits': self.ws.settings['limits'], 'release_sources': source_identity()})
        self.peers.append(peer)
        return peer, job, review

    def test_ready_undelegated_claim_is_dispatched_before_forced_hypothesis_exit(self):
        with self.ws.db:
            self.ws.db.execute('DELETE FROM review_delegations WHERE job_ref=?', (self.job['ref'],))
            n = convergence.policy(self.ws)['hypothesis_requests']+convergence.policy(self.ws)['closeout_requests']
            self.ws.db.executemany('INSERT INTO release_hypothesis_turns VALUES (?,?)',
                                  [(i+1, self.target['hypothesis_ref']) for i in range(n)])
        before = self.backend.budget.snapshot()
        with open_graph(self.backend, thread_id='undelegated-review') as graph:
            first = graph.select({}); second = graph.select({})
        self.assertEqual(first['route'], 'critic'); self.assertEqual(second['job_ref'], self.job['ref'])
        self.assertEqual(len(self.ws.delegated_jobs()), 1)
        self.assertEqual(convergence.get(self.ws, self.target['hypothesis_ref'])['status'], 'active')
        self.assertEqual(before, self.backend.budget.snapshot())

    def test_dispatch_preserves_one_owner_decision_then_recovers_missed_delegation(self):
        f = fixtures.AgentRepairs(); f.setUp()
        try:
            h = f.ws.call('save_hypothesis', {'kind': 'data_quality', 'statement': 'Synthetic finite values.',
                'scope': 'Fixture only', 'prediction': 'Minimum is zero.', 'falsification': 'A negative value.',
                'alternatives': ['Censoring'], 'evidence_refs': []}, 'proposal')
            with f.ws.db:
                a = f.ws.add('assessment', {'hypothesis_ref': h['ref'], 'result_refs': [],
                    'status': 'inconclusive', 'rationale': 'Explicitly pending verification.'})
            with open_graph(f.backend, thread_id='before-owner-decision') as graph:
                self.assertEqual(graph.select({})['route'], 'researcher')
                self.assertEqual(graph.select({})['route'], 'researcher')
            def model(config, payload):
                return {'response': {'choices': [{'finish_reason': 'tool_calls', 'message': {
                    'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'inspect-queue', 'type': 'function',
                    'function': {'name': 'get_verification_queue', 'arguments': '{"offset":0,"limit":20}'}}]}}],
                    'usage': {'total_tokens': 17}}}
            with patch('business_mechanism.transport.call_model', side_effect=model):
                f.backend.researcher_step()
            with open_graph(f.backend, thread_id='after-owner-decision') as graph:
                choice = graph.select({})
            self.assertEqual(choice['route'], 'critic')
            self.assertEqual(f.ws.job(choice['job_ref'])['target_ref'], a['ref'])
            self.assertEqual(f.backend.budget.snapshot()['http_attempts'], 1)
            self.assertFalse(f.ws.clearance(a['ref']))
        finally: f.tearDown()

    def test_old_current_assessment_is_found_beyond_recent_sixteen(self):
        body = self.review(self.peer, self.target, target_conclusion='insufficient_evidence', coverage_checks=[])
        self.peer.call('record_review', body, 'incomplete'); self.backend.import_feedback(self.job, self.peer)
        h = self.ws.call('save_hypothesis', {'kind': 'data_quality', 'statement': 'Unrelated synthetic branch.',
            'scope': 'Fixture only', 'prediction': 'Values are finite.', 'falsification': 'A nonfinite value.',
            'alternatives': ['Measurement error'], 'evidence_refs': [], 'activation': 'backlog'}, 'other-h')
        with self.ws.db:
            for i in range(20):
                self.ws.add('assessment', {'hypothesis_ref': h['ref'], 'result_refs': [],
                    'status': 'inconclusive', 'rationale': 'Unrelated archival fixture '+str(i)})
        self.assertIn(self.target['ref'], [t['target_ref'] for t in verification_tasks.repair_tasks(self.ws)])
        page = self.ws.call('get_verification_queue', {'offset': 0, 'limit': 2}, 'queue-page')
        self.assertEqual(len(page['items']), 2); self.assertIsNotNone(page['next_offset'])

    def test_explicit_execution_handoff_is_visible_and_not_auto_reopened(self):
        with self.ws.db:
            self.ws.db.execute('DELETE FROM review_delegations WHERE job_ref=?', (self.job['ref'],))
            self.ws.db.execute('INSERT INTO release_task_state VALUES (?,?,?)',
                              (self.job['ref'], 'blocked_execution', 'Original finite slice ended explicitly.'))
        queue = verification_tasks.verification_queue(self.ws)
        self.assertEqual(queue[0]['state'], 'blocked_execution')
        self.assertIsNone(verification_tasks.dispatch_next(self.ws))
        self.assertFalse(self.ws.clearance(self.target['ref']))

    def test_planned_check_executes_once_during_closeout_and_keeps_real_receipt(self):
        runtime = self.runtime()
        args = {'purpose': 'Recompute the original minimum from actual supplied rows.',
                'source_refs': [self.target['ref']], 'tool': 'query_data',
                'arguments': {'sql': 'SELECT MIN(value) FROM observations', 'purpose': 'Exact minimum fixture'}}
        plan = self.peer.call('plan_review_check', args, 'plan')
        same = self.peer.call('plan_review_check', args, 'duplicate-plan')
        self.assertEqual(plan['ref'], same['ref'])
        runtime.journal.state['attempts'] = self.peer.review_allocation['closeout_start_request']
        payload = runtime.prepare_payload(runtime.payload())
        names = {t['function']['name'] for t in payload['tools']}
        self.assertIn('execute_review_check', names)
        self.assertNotIn('plan_review_check', names); self.assertNotIn('run_python', names)
        before = self.backend.budget.snapshot()
        first = self.peer.call('execute_review_check', {'check_ref': plan['ref']}, 'execute')
        second = self.peer.call('execute_review_check', {'check_ref': plan['ref']}, 'retry-execute')
        self.assertEqual(first['actual_receipt'], second['actual_receipt'])
        self.assertEqual(first['actual_receipt']['preview'][0][0], 0)
        self.assertEqual(self.peer.action(first['actual_receipt']['action_ref'])['tool'], 'query_data')
        count = self.peer.db.execute("SELECT count(*) FROM actions WHERE json_extract(body,'$.tool')='query_data'").fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(before, self.backend.budget.snapshot())
        self.assertFalse(self.ws.clearance(self.target['ref']))

    def test_planned_checks_have_schema_and_count_bounds_and_paged_originals(self):
        for i in range(2):
            item = self.peer.call('plan_review_check', {'purpose': 'Read exact supplied rows '+str(i),
                'source_refs': [self.target['ref']], 'tool': 'query_data',
                'arguments': {'sql': 'SELECT '+str(i), 'purpose': 'Synthetic constant fixture'}}, 'plan-'+str(i))
        page = self.peer.call('read_memory', {'ref': item['ref'], 'offset': 0, 'limit': 18000}, 'read-plan')
        self.assertEqual(json.loads(page['text'])['arguments']['sql'], 'SELECT 1')
        failed = self.peer.call('plan_review_check', {'purpose': 'Third distinct check remains unexecuted.',
            'source_refs': [self.target['ref']], 'tool': 'query_data',
            'arguments': {'sql': 'SELECT 2', 'purpose': 'Bound fixture'}}, 'third')
        self.assertFalse(failed['ok']); self.assertIn('review_check_bound', failed['error'])
        self.assertEqual(self.peer.db.execute("SELECT count(*) FROM actions WHERE json_extract(body,'$.tool')='query_data'").fetchone()[0], 0)

    def test_actual_paid_tool_path_executes_planned_check_then_finishes_review(self):
        from business_mechanism.review_checks import items
        runtime = self.runtime(); requests = []
        def local_model(config, payload):
            requests.append(deepcopy(payload)); n = len(requests)
            offered = {s['function']['name'] for s in payload['tools']}
            if n == 1:
                name = 'plan_review_check'
                args = {'purpose': 'Independent minimum check of the frozen original target.',
                    'source_refs': [self.target['ref']], 'tool': 'query_data',
                    'arguments': {'sql': 'SELECT MIN(value) FROM observations', 'purpose': 'Actual fixture minimum'}}
            elif n <= 8:
                name, args = 'get_review_contract', {}
            elif n == 9:
                self.assertNotIn('query_data', offered); self.assertNotIn('plan_review_check', offered)
                name, args = 'execute_review_check', {'check_ref': items(self.peer)[0]['ref']}
            else:
                actual = items(self.peer)[0]['execution_receipt']['actual_receipt']
                name, args = 'record_review', fixtures.example('review_clean')
                args.update(source_refs=[self.target['ref']],
                    checks_performed=[{'action_ref': actual['action_ref'], 'finding': 'The executed check returns exactly zero.', 'artifact_refs': []}],
                    coverage_checks=[{'component': 'claim_evidence', 'action_ref': actual['action_ref'],
                                      'output_pointer': '/preview/0/0', 'relation': 'eq', 'expected': 0}])
            self.assertIn(name, offered)
            return {'response': {'choices': [{'finish_reason': 'tool_calls', 'message': {
                'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'fixture-'+str(n), 'type': 'function',
                'function': {'name': name, 'arguments': encoded(args)}}]}}], 'usage': {'total_tokens': 17}}}
        with patch('business_mechanism.transport.call_model', side_effect=local_model):
            result = runtime.run(10)
        self.assertEqual(result['status'], 'completed', result)
        self.backend.import_feedback(self.job, self.peer)
        self.assertTrue(self.ws.clearance(self.target['ref']))
        self.assertEqual(self.backend.budget.snapshot()['http_attempts'], 10)
        self.assertEqual(self.backend.budget.snapshot()['reported_tokens'], 170)
        self.assertTrue(all(len(encoded(p).encode()) <= self.peer.settings['limits']['max_request_bytes'] for p in requests))

    def test_planned_python_check_uses_actual_sandbox_and_numeric_receipt(self):
        from business_mechanism.method_coverage import coverage_report
        code = "import os,sqlite3,statistics,json\nc=sqlite3.connect(os.path.join(os.environ['PUBLIC_DIR'],'business.sqlite'))\nv=[r[0] for r in c.execute('SELECT value FROM observations')]\nprint(json.dumps({'median':statistics.median(v)}))"
        plan = self.peer.call('plan_review_check', {'purpose': 'Compute the median needed by the original review.',
            'source_refs': [self.target['ref']], 'tool': 'run_python',
            'arguments': {'code': code, 'purpose': 'Independent actual synthetic median'}}, 'plan-median')
        actual = self.peer.call('execute_review_check', {'check_ref': plan['ref']}, 'execute-median')['actual_receipt']
        self.assertTrue(actual['execution']['ok'], actual)
        self.assertEqual(json.loads(actual['execution']['stdout'])['median'], 4.5)
        check = {'component': 'claim_evidence', 'action_ref': actual['action_ref'],
                 'output_pointer': '/parsed_stdout/median', 'relation': 'eq', 'expected': 4.5}
        self.assertTrue(coverage_report([check], self.peer.action)['clearance_eligible'])

    def test_planned_batch_sql_is_drained_before_any_new_model_request(self):
        from business_mechanism.data_jobs import DataJobs
        runtime = self.runtime(); jobs = DataJobs(self.peer)
        plan = self.peer.call('plan_review_check', {'purpose': 'Count the complete supplied sample in a bounded batch.',
            'source_refs': [self.target['ref']], 'tool': 'start_data_job',
            'arguments': {'snapshot_ref': jobs.snapshot()['snapshot_ref'], 'sql': 'SELECT COUNT(*) FROM observations',
                          'parameters': [], 'resource_profile': 'interactive'}}, 'plan-batch')
        queued = self.peer.call('execute_review_check', {'check_ref': plan['ref']}, 'execute-batch')['actual_receipt']
        before = self.backend.budget.snapshot()
        with patch('business_mechanism.transport.call_model') as provider:
            runtime.run(0)
            provider.assert_not_called()
        result = jobs.get(queued['job_ref'])
        self.assertEqual(result['status'], 'completed', result)
        page = self.peer.call('read_data_result', {'result_ref': result['result_ref'], 'limit': 1}, 'actual-count')
        self.assertEqual(page['rows'][0][0], 1301)
        self.assertEqual(before, self.backend.budget.snapshot())

    def test_final_payload_prunes_whole_old_turns_and_retains_exact_archive(self):
        runtime = self.runtime(); payload = runtime.payload()
        old = [{'role': 'assistant', 'content': 'old computation', 'tool_calls': [
            {'id': 'old-call', 'type': 'function', 'function': {'name': 'query_data', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'old-call', 'content': 'original old result '*4000}]
        latest = [{'role': 'assistant', 'content': 'Latest: retain ALL four conditions, NOT three.'}]
        payload['messages'] += old+latest
        maximum = len(encoded({**payload, 'messages': payload['messages'][:2]+latest}).encode())+2048
        self.peer.settings['limits']['max_request_bytes'] = maximum
        before = deepcopy(payload)
        fitted = fit_final_payload(self.peer, payload)
        self.assertLessEqual(len(encoded(fitted).encode()), maximum)
        validate_pairs(fitted['messages'])
        self.assertIn(latest[0], fitted['messages']); self.assertEqual(fitted['messages'][:2], payload['messages'][:2])
        self.assertEqual(payload, before)
        ref = json.loads(fitted['messages'][-1]['content'])['exact_previous_window']
        offset = max(0, encoded(before['messages']).index('original old result')-50)
        page = self.peer.call('read_memory', {'ref': ref, 'offset': offset, 'limit': 1000}, 'archive-page')
        self.assertIn('original old result', page['text']); self.assertTrue(page['memory_only'])

    def test_unfittable_fixed_context_fails_before_payment_with_diagnostics(self):
        runtime = self.runtime(); before = self.backend.budget.snapshot()
        self.peer.settings['limits']['max_request_bytes'] = 1024
        with self.assertRaisesRegex(Pending, 'final_request_capacity'):
            fit_final_payload(self.peer, runtime.payload())
        diagnostic = json.loads((self.peer.private/'context_archives/capacity_failure.json').read_text())
        self.assertGreater(diagnostic['tool_schema_bytes'], 1024)
        self.assertEqual(before, self.backend.budget.snapshot())

    def test_critic_fixed_context_failure_has_local_handoff_without_science_pass(self):
        before = self.backend.budget.snapshot()
        with patch('business_mechanism.engine.ReviewerRuntime.run', return_value={
                'status': 'pending', 'reason': 'final_request_capacity: fixed original cannot fit'}):
            result = self.backend.critic_step(self.job)
        self.assertEqual(result['execution_state'], 'blocked_execution')
        self.assertFalse(result['scientific_status_changed'])
        self.assertEqual(verification_tasks.verification_queue(self.ws)[0]['state'], 'blocked_execution')
        with open_graph(self.backend, thread_id='local-capacity-handoff') as graph:
            self.assertEqual(graph.select({})['route'], 'researcher')
        self.assertFalse(self.ws.clearance(self.target['ref']))
        self.assertEqual(before, self.backend.budget.snapshot())

    def test_directed_review_requires_original_blocking_issue_disposition(self):
        peer, job, original = self.directed_rebuttal()
        visible = peer.call('get_review_contract', {}, 'parent-format')['submission_format']['parent_feedback_requirements']
        self.assertEqual(visible['original_review_ref'], original)
        self.assertEqual(visible['blocking_issue_ids'], ['original-condition'])
        self.assertEqual(visible, peer.context()['parent_feedback_requirements'])
        body = self.review(peer, self.target)
        errors = coverage_errors(peer, body)
        self.assertEqual(errors[0]['error_code'], 'original_feedback_unresolved')
        self.assertEqual(errors[0]['original_review_ref'], original)
        body['prior_issue_updates'] = {'original-condition': 'still_open'}
        self.assertTrue(coverage_errors(peer, body))
        body['target_conclusion'] = 'insufficient_evidence'
        self.assertFalse(coverage_errors(peer, body))
        body.update(target_conclusion='consistent_in_checked_scope',
                    prior_issue_updates={'original-condition': 'retracted'})
        self.assertFalse(coverage_errors(peer, body))
        peer.call('record_review', body, 'withdraw-false-positive'); self.backend.import_feedback(job, peer)
        self.assertTrue(self.ws.clearance(self.target['ref']))

    def test_original_feedback_pagination_retains_negation_and_rebuttal(self):
        peer, _, original = self.directed_rebuttal()
        pieces = []; offset = 0
        while True:
            page = peer.call('read_memory', {'ref': 'review_feedback:original', 'offset': offset, 'limit': 173}, 'original-'+str(offset))
            pieces.append(page['text']); offset = page['next_offset']
            if offset is None: break
        value = json.loads(''.join(pieces))
        self.assertEqual(value['previous_feedback']['ref'], original)
        self.assertIn('NOT only', value['previous_feedback']['issues'][0]['description'])
        self.assertTrue(value['researcher_responses'])

    def test_prior_computation_streams_inputs_and_still_rejects_changes(self):
        from pathlib import Path
        peer, _, original = self.directed_rebuttal()
        action = self.ws.record(original)['checks_performed'][0]['action_ref']
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Do not load whole input files.')):
            _, provenance = peer.prior_action(action)
        self.assertFalse(provenance['new_computation_in_this_review'])
        self.assertIn('business.sqlite', provenance['public_input_versions'])
        (peer.public/'changed-input.txt').write_text('New input means the prior proof cannot be reused.')
        with self.assertRaisesRegex(ValueError, 'Public inputs changed'):
            peer.prior_action(action)

    def test_migration_retains_only_compatible_proof_logic_and_unchanged_requirements(self):
        from pathlib import Path
        import shutil
        import business_mechanism
        from business_mechanism.migration import _proof_code_compatible, _proof_contract_compatible
        current = Path(business_mechanism.__file__).parent
        prior = self.f.root/'proof-code'; prior.mkdir()
        for name in ('engine.py', 'workflow.py', 'method_coverage.py', 'review_drafts.py'):
            shutil.copyfile(current/name, prior/name)
        engine = prior/'engine.py'
        engine.write_text(engine.read_text()+'\n# Unrelated scheduling note does not change an archived proof.\n')
        self.assertTrue(_proof_code_compatible(prior, current))
        engine.write_text(engine.read_text().replace("getattr(self, '_incoming_coverage', {})", "getattr(self, '_unverified_coverage', {})", 1))
        self.assertFalse(_proof_code_compatible(prior, current))
        original = {'target_version': 'same-target', 'required_components': ['claim_evidence']}
        view = {**original, 'original_hypothesis_contracts': []}
        self.assertTrue(_proof_contract_compatible(original, view))
        self.assertFalse(_proof_contract_compatible(original, {**view, 'required_components': ['claim_evidence', 'numeric_claim']}))

    def test_opted_in_rebuttal_activates_original_exchange_without_fake_messages(self):
        _, job, original = self.directed_rebuttal()
        board = Discussion(self.f.project, self.ws)
        self.backend.discussion = self.ws.discussion = board
        with open_graph(self.backend, thread_id='explicit-rebuttal') as graph:
            choice = graph.select({})
        self.assertEqual(choice['route'], 'researcher')
        with board.connect() as db:
            thread = board.get(db, board.pending()['ref'])
            self.assertEqual(thread['original_source']['ref'], original)
            self.assertEqual(board.messages(db, thread['ref']), [])
        runtime = self.backend.runtime; runtime.cp['messages'] = runtime.initial()
        payload = runtime.prepare_payload(runtime.payload())
        offered = {s['function']['name'] for s in payload['tools']}
        self.assertIn('discuss_review', offered); self.assertNotIn('record_assessment', offered)
        failed = self.ws.call('discuss_review', {'job_ref': job['ref'], 'intent': 'report_result',
            'message': 'I will fix it later.', 'evidence_refs': []}, 'unsupported-result')
        self.assertFalse(failed['ok']); self.assertFalse(self.ws.clearance(self.target['ref']))


if __name__ == '__main__': unittest.main()
