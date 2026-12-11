"""Installed release integration for the scoped research-to-decision path."""

from pathlib import Path
import tempfile
import unittest

from business_mechanism.workbench.workspace import apply, initialize, view, view_case


SCOPE = {'population': 'aisle-1', 'period': 'April', 'unit': 'cabinet week', 'level': 'observed comparison'}
COMPARISON = {'site': 'aisle-1', 'owner': 'operator', 'window': 'April', 'reference': 'keep', 'action': 'rotate'}
ACTORS = [
    {'id': 'r1', 'role': 'researcher', 'context': 'operations'},
    {'id': 'r2', 'role': 'researcher', 'context': 'demand'},
    {'id': 'checker', 'role': 'critic', 'context': 'audit'},
    {'id': 'archive', 'role': 'executor', 'context': 'accounting'},
]
LIMITS = {'messages': 8, 'message_bytes': 25000}


def ref(key):
    return {'id': key, 'version': 1}


def command(op, actor='r1', **fields):
    return {'op': op, 'actor': actor, **fields}


def put(key, kind='question', actor='r1', **content):
    return command('put', actor, id=key, kind=kind, scope=SCOPE, content=content)


class TestWorkbench(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'workspace'
        self.sequence = initialize(self.root, {'actors':ACTORS, 'limits':LIMITS})['sequence']

    def submit(self, *ops):
        result = apply(self.root, list(ops), expected_sequence=self.sequence)
        self.sequence = result['sequence']
        return result['results']

    def case(self):
        return view_case(self.root, 'r1', 'rotate')

    def start_case(self):
        self.submit(put('claim', 'claim', finding='Candidate loses no more than two percent units.'),
                    command('open_case', id='rotate', proposal='Rotate two goods', comparison=COMPARISON,
                            research_scope=SCOPE, ledgers=['bound-archive'], basis=[ref('claim')], criteria={
                                'unit_ratio':{'limit':'0.98','strict':False},
                                'margin':{'limit':0,'strict':True}}),
                    command('request_evidence', case='rotate', id='q1', comparison='same cabinet, April',
                            criterion='unit ratio and margin', if_supported='review possible pilot',
                            if_unsupported='keep or get new evidence'))

    def receipt(self, key, measurements, comparison=COMPARISON):
        return (put(key, 'evidence', 'archive', source='ledger-row-'+key, comparison=comparison,
                    ledger='bound-archive', measurements=measurements),
                command('file_receipt', 'archive', case='rotate', request='q1', ref=ref(key)))

    def test_frontier_and_authored_exchange(self):
        self.submit(put('q1', question='Why did demand shift?'),
                    put('q2', actor='r2', question='Has availability changed?'),
                    command('commit', refs=[ref('q1')]),
                    command('commit', 'r2', refs=[ref('q2')]),
                    command('share', id='share-1', refs=[ref('q1')], recipients=['r2'], byte_limit=2048),
                    put('q3', actor='r2', question='Could low availability explain the change?'),
                    command('link', 'r2', source=ref('q1'), target=ref('q3'), kind='derived_from'),
                    command('frontier', 'r2', refs=[ref('q3')]))
        screen = view(self.root, 'r2')
        self.assertEqual(screen['frontier'], [ref('q3')])
        self.assertEqual(len(screen['relations']), 1)
        self.assertNotIn('content', screen['objects'][0])
        self.assertEqual(screen['objects'][0]['summary'], 'Why did demand shift?')
        seen, = self.submit(command('read', 'r2', ref=ref('q1')))
        self.assertEqual(seen['content']['question'], 'Why did demand shift?')
        with self.assertRaises(ValueError):
            self.submit(command('read', 'checker', ref=ref('q1')))

    def test_receipt_scope_withdrawal_and_author_review(self):
        self.start_case()
        self.submit(*self.receipt('wrong', {'unit_ratio':'1.10'}, {**COMPARISON, 'window':'May'}),
                    *self.receipt('units', {'unit_ratio':'0.99'}),
                    command('file_gap', 'archive', case='rotate', request='q1',
                            source='operator inventory log', reason='No April fee entries'))
        first = self.case()
        self.assertEqual(first['screening']['status'], 'missing')
        self.assertEqual(first['screening']['excluded']['wrong@1'], ['window'])
        self.submit(command('review_case', case='rotate', revision=first['screening']['revision'], reason='Wait'))
        old = self.case()['screening']['revision']
        self.submit(*self.receipt('margin', {'margin':'2.50'}))
        actual = self.case()
        self.assertEqual(actual['screening']['status'], 'met')
        self.assertTrue(actual['screening']['needs_author_review'])
        self.assertFalse(actual['field_execution_authority'])
        with self.assertRaisesRegex(ValueError,'changed before review'):
            self.submit(command('review_case', case='rotate', revision=old, reason='Outdated'))
        self.submit(command('review_case', case='rotate', revision=actual['screening']['revision'], reason='Consider a pilot'),
                    command('withdraw', 'checker', ref=ref('margin'), reason='Original accounting basis withdrawn.'))
        self.assertEqual(self.case()['screening']['status'], 'missing')
        self.assertTrue(self.case()['screening']['needs_author_review'])
        self.assertEqual(len(self.case()['review_history']), 2)
        self.assertEqual(view(self.root,'checker')['cases'], {})

    def test_contradiction_and_graph_premise(self):
        self.start_case()
        self.submit(command('link', source=ref('claim'), target=ref('rotate'), kind='necessary_premise', group='one'),
                    *self.receipt('units', {'unit_ratio':'0.99'}), *self.receipt('margin', {'margin':'2'}),
                    *self.receipt('conflict', {'margin':'-2'}))
        self.assertEqual(self.case()['screening']['status'], 'conflicted')
        self.submit(command('withdraw', 'checker', ref=ref('conflict'), reason='Duplicate account scope'))
        self.assertEqual(self.case()['screening']['status'], 'met')
        with self.assertRaisesRegex(ValueError, 'not visible'):
            self.submit(command('withdraw', 'checker', ref=ref('claim'), reason='No original was provided'))
        self.submit(command('grant_review', critic='checker', refs=[ref('claim')]),
                    command('withdraw', 'checker', ref=ref('claim'), reason='Research basis is insufficient'))
        self.assertEqual(self.case()['screening']['status'], 'premise_review_required')

    def test_failed_batch_does_not_commit_and_stale_writer_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Unknown operation'):
            self.submit(put('partial', note='Ignored'), command('undefined'))
        self.assertEqual(view(self.root,'r1')['objects'], [])
        self.submit(put('persisted', note='Saved'))
        with self.assertRaisesRegex(ValueError,'Workspace changed'):
            apply(self.root, [put('stale', note='Ignored')], expected_sequence=1)
        self.assertEqual([node['id'] for node in view(self.root,'r1')['objects']], ['persisted'])


if __name__ == '__main__':
    unittest.main()
