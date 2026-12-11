"""Peer discussion preserves originals and cannot manufacture approval."""
import json
import unittest
from unittest.mock import patch
import test_agent_repairs as fixtures
from business_mechanism.discussion import Discussion
from business_mechanism.graph import open_graph


class DiscussionTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.AgentRepairs();self.f.setUp()
        self.peer,self.job,self.target=self.f.peer()
        self.board=Discussion(self.f.project,self.f.ws)
        self.f.backend.discussion=self.board;self.f.ws.discussion=self.board
        self.peer.discussion=self.board;self.peer.discussion_job_ref=self.job['ref']

    def tearDown(self):self.peer.close();self.f.tearDown()

    def send(self,ws,key,**changes):
        args={'job_ref':self.job['ref'],'thread_ref':None,'source_ref':None,'reply_to':None,
              'intent':'message','message':'Please retain the original failed prediction, NOT only the first three.', 'evidence_refs':[]}
        args.update(changes)
        return ws.call('discuss_review',args,key)

    def test_exact_negation_originals_paging_and_no_clearance_after_agreement(self):
        before=self.f.backend.budget.snapshot()
        opened=self.send(self.peer,'open');ref=opened['thread_ref']
        fragments=[];offset=0
        while True:
            page=self.f.ws.call('read_discussion',{'thread_ref':ref,'offset':offset,'limit':83},'read-'+str(offset))
            fragments.append(page['text']);offset=page['next_offset']
            if offset is None:break
        whole=json.loads(''.join(fragments))
        self.assertEqual(whole['original_target'],self.target)
        self.assertEqual(whole['messages'][0]['message'],opened['message']['message'])
        self.assertIn('NOT only',whole['messages'][0]['message'])
        proposed=self.send(self.f.ws,'propose',thread_ref=ref,intent='propose_next_step',
                           reply_to=opened['message']['ref'],message='Recompute the fourth prediction; keep the whole claim unresolved.')
        accepted=self.send(self.peer,'accept',thread_ref=ref,intent='accept_proposal',reply_to=proposed['message']['ref'])
        self.assertEqual(accepted['state'],'awaiting_result')
        self.assertFalse(self.f.ws.clearance(self.target['ref']))
        self.assertEqual(self.target,self.f.ws.record(self.target['ref']))
        self.assertEqual(before,self.f.backend.budget.snapshot())

    def test_same_operation_replays_after_restart_and_cross_job_is_denied(self):
        first=self.send(self.peer,'open')
        self.peer.discussion=Discussion(self.f.project,self.f.ws)
        self.assertEqual(first,self.send(self.peer,'open'))
        self.peer.discussion_job_ref='Jother'
        result=self.send(self.peer,'unauthorized')
        self.assertFalse(result['ok'])
        self.assertIn('discussion_job_not_received',result['error'])

    def test_blocked_review_cannot_pin_the_graph_to_an_unrunnable_discussion(self):
        self.send(self.peer,'open')
        with self.f.ws.db:
            self.f.ws.db.execute('INSERT INTO release_task_state VALUES (?,?,?)',
                                 (self.job['ref'],'blocked_execution','registered review bound'))
        self.assertIsNone(self.board.pending())
        self.assertFalse(self.f.ws.clearance(self.target['ref']))

    def test_message_literals_are_not_rewritten_by_legacy_reference_normalization(self):
        version=self.peer.view.db.execute('SELECT hash FROM files ORDER BY rowid LIMIT 1').fetchone()[0]
        literal='Do NOT replace this quoted reference spelling: file:'+version
        sent=self.send(self.peer,'literal-reference',message=literal)
        self.assertEqual(sent['message']['message'],literal)

    def test_empty_handle_spelling_is_protocol_only_and_new_sources_are_retained(self):
        sent=self.send(self.peer,'empty-handle',thread_ref='None',source_ref=self.target['ref'],
                       reply_to='null',message='Keep literal words None and null in this message.')
        self.assertTrue(sent['ok'])
        self.assertEqual(sent['message']['source_original'],self.target)
        self.assertEqual(sent['message']['message'],'Keep literal words None and null in this message.')
        bad=self.send(self.f.ws,'unknown-thread',thread_ref='discussion:unreceived')
        self.assertFalse(bad['ok'])

    def test_new_proposal_invalidates_an_existing_agreement(self):
        opened=self.send(self.peer,'open');ref=opened['thread_ref']
        old=self.send(self.f.ws,'old-proposal',thread_ref=ref,intent='propose_next_step')
        self.send(self.peer,'old-confirm',thread_ref=ref,intent='accept_proposal',reply_to=old['message']['ref'])
        new=self.send(self.f.ws,'new-proposal',thread_ref=ref,intent='propose_next_step',message='A different next action requires fresh agreement.')
        with self.board.connect() as db:state=self.board.get(db,ref)
        self.assertEqual(state['state'],'open');self.assertNotIn('agreed_proposal_ref',state)
        stale=self.send(self.peer,'stale-confirm',thread_ref=ref,intent='accept_proposal',reply_to=old['message']['ref'])
        self.assertFalse(stale['ok'])
        fresh=self.send(self.peer,'new-confirm',thread_ref=ref,intent='accept_proposal',reply_to=new['message']['ref'])
        self.assertEqual(fresh['state'],'awaiting_result')

    def test_complete_thread_index_survives_the_active_context_window(self):
        first=self.send(self.peer,'first-thread')
        for i in range(8):
            with self.f.ws.db:
                a=self.f.ws.add('assessment',{'hypothesis_ref':self.target['hypothesis_ref'],'result_refs':[],
                                            'status':'inconclusive','rationale':'Independent navigation fixture '+str(i)})
            j=next(x for x in self.f.ws.jobs('pending') if x['target_ref']==a['ref'])
            self.send(self.f.ws,'open-'+str(i),job_ref=j['ref'])
        page=self.f.ws.call('read_discussion',{'thread_ref':None,'offset':0,'limit':48000},'full-index')
        index=json.loads(page['text'])
        self.assertEqual(index['total_threads'],9)
        self.assertIn(first['thread_ref'],[r['ref'] for r in index['threads']])
        peer_index=self.peer.call('read_discussion',{'thread_ref':None,'offset':0,'limit':48000},'received-index')
        self.assertEqual(json.loads(peer_index['text'])['total_threads'],1)

    def test_fake_or_own_proposal_cannot_be_accepted_and_revision_has_new_identity(self):
        opened=self.send(self.peer,'open');ref=opened['thread_ref']
        proposed=self.send(self.f.ws,'propose',thread_ref=ref,intent='propose_next_step')
        wrong=self.send(self.peer,'bad-ack',thread_ref=ref,intent='accept_proposal',reply_to=opened['message']['ref'])
        self.assertFalse(wrong['ok'])
        revised=self.send(self.peer,'counterproposal',thread_ref=ref,intent='propose_next_step',
                          message='Check all four original conditions, with the unchanged thresholds.')
        old=self.send(self.f.ws,'stale-ack',thread_ref=ref,intent='accept_proposal',reply_to=proposed['message']['ref'])
        self.assertFalse(old['ok'])
        fresh=self.send(self.f.ws,'fresh-ack',thread_ref=ref,intent='accept_proposal',reply_to=revised['message']['ref'])
        self.assertEqual(fresh['state'],'awaiting_result')

    def test_graph_delivers_real_peer_turn_and_message_bound_preserves_unresolved(self):
        current=self.send(self.peer,'open');ref=current['thread_ref']
        with open_graph(self.f.backend,thread_id='direct-discussion') as graph:
            self.assertEqual(graph.select({})['route'],'researcher')
        for n in range(1,8):
            actor=self.f.ws if n%2 else self.peer
            current=self.send(actor,'message-'+str(n),thread_ref=ref,reply_to=current['message']['ref'])
        self.assertEqual(current['state'],'exhausted');self.assertIsNone(self.board.pending())
        self.assertFalse(self.f.ws.clearance(self.target['ref']))
        again=self.send(self.peer,'escape-cap',thread_ref=ref)
        self.assertFalse(again['ok'])

    def test_new_evidence_is_explicitly_published_and_received_without_changing_snapshot(self):
        p=self.f.ws.science/'discussion-proof.py';p.write_text("print('not a fresh observation')\n")
        published=self.f.ws.file_ref(p)
        manifest=(self.peer.view.root/'manifest.json').read_bytes()
        first=self.send(self.f.ws,'publish',evidence_refs=[published['ref']])
        received=self.peer.call('read_discussion',{'thread_ref':first['thread_ref'],'evidence_ref':published['ref'],'offset':0,'limit':1000},'receive')
        self.assertFalse(received['new_observation'])
        local,_=self.peer.file(received['local_file']['ref'])
        self.assertEqual(local.read_bytes(),p.read_bytes())
        self.assertEqual(manifest,(self.peer.view.root/'manifest.json').read_bytes())

    def test_actual_role_runtimes_take_turns_without_model_polling(self):
        first=self.send(self.peer,'initial-critic-message');thread=first['thread_ref'];calls=[]
        def model(config,payload):
            calls.append(payload)
            with self.board.connect() as db:previous=self.board.messages(db,thread)[-1]
            args={'job_ref':self.job['ref'],'thread_ref':thread,'reply_to':previous['ref'],
                  'intent':'propose_next_step' if len(calls)==1 else 'accept_proposal',
                  'message':'Check all original conditions; agreement does not certify the claim.','evidence_refs':[]}
            raw={'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':'','tool_calls':[
                {'id':'call-'+str(len(calls)),'type':'function','function':{'name':'discuss_review','arguments':json.dumps(args)}}]}}],
                 'usage':{'total_tokens':17}}
            return {'response':raw}
        with patch('business_mechanism.transport.call_model',side_effect=model):
            with open_graph(self.f.backend,thread_id='actual-dialogue') as graph:
                one=graph.select({});self.assertEqual(one['route'],'researcher')
                result=graph.step('researcher',one)
                two=graph.select({**one,**result});self.assertEqual(two['route'],'critic')
                graph.step('critic',two)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.f.backend.budget.snapshot()['http_attempts'],2)
        self.assertFalse(self.f.ws.clearance(self.target['ref']))


if __name__=='__main__':unittest.main()
