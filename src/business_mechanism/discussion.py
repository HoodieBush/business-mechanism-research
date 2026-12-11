"""Original-text peer messages. Transport state never grants scientific clearance."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import shutil
import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from experiments.insight_research.common import digest, encoded


class DiscussReview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    job_ref: str
    thread_ref: str | None = Field(default=None,description='Omit or use JSON null for a new thread. Replies use the exact returned discussion: reference.')
    source_ref: str | None = None
    reply_to: str | None = None
    intent: Literal['message','propose_next_step','accept_proposal','report_result','finish'] = 'message'
    message: str = Field(min_length=1, max_length=48000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=16)

    @field_validator('thread_ref','source_ref','reply_to',mode='before')
    @classmethod
    def explicit_empty_handle(cls,value):
        # These spellings cannot be valid protocol IDs. Do not transform prose,
        # scientific values, nonempty IDs or any other string.
        return None if isinstance(value,str) and value in ('None','null','') else value


class ReadDiscussion(BaseModel):
    model_config = ConfigDict(extra='forbid')
    thread_ref: str | None = Field(default=None,description='Omit to page the complete received thread index; otherwise use an exact returned discussion: reference.')
    evidence_ref: str | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=12000, ge=1, le=48000)

    @field_validator('thread_ref','evidence_ref',mode='before')
    @classmethod
    def explicit_empty_handle(cls,value):
        return None if isinstance(value,str) and value in ('None','null','') else value


TOOLS = {
    'discuss_review': (DiscussReview, 'Send your exact original message to the other role for this review job. Use alone. Propose/accept the same message ID to agree only a next step; report_result returns actual evidence. finish preserves disagreements. No message grants clearance. Completed reviews require an explicit new directed review job.'),
    'read_discussion': (ReadDiscussion, 'Page exact original issues and peer messages; omit thread_ref for the complete received thread index. Explicit next_offset/total; no generated summary or scientific approval.'),
}


class Discussion:
    def __init__(self, root, owner):
        self.root = Path(root); self.owner = owner
        self.path = self.root/'review_discussions.sqlite'
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS threads(ref TEXT PRIMARY KEY,job TEXT UNIQUE,body TEXT);
                CREATE TABLE IF NOT EXISTS messages(ref TEXT PRIMARY KEY,thread TEXT,body TEXT);
                CREATE TABLE IF NOT EXISTS receipts(operation TEXT PRIMARY KEY,signature TEXT,result TEXT);
                CREATE TABLE IF NOT EXISTS attachments(ref TEXT,version TEXT,path TEXT,PRIMARY KEY(ref,version));
            ''')

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path, timeout=10)
        try:
            with db:yield db
        finally:db.close()

    def role(self, ws):
        return 'critic' if hasattr(ws,'view') else 'researcher'

    def authorized(self, ws, job_ref):
        job = self.owner.job(job_ref)
        if hasattr(ws,'view') and getattr(ws,'discussion_job_ref',None) != job_ref:
            raise ValueError('discussion_job_not_received')
        return job

    def get(self, db, ref):
        row=db.execute('SELECT body FROM threads WHERE ref=?',(ref,)).fetchone()
        if not row: raise ValueError('received_discussion_required')
        return json.loads(row[0])

    def messages(self, db, ref):
        return [json.loads(b) for b, in db.execute('SELECT body FROM messages WHERE thread=? ORDER BY rowid',(ref,))]

    def ensure_rebuttal_thread(self, job):
        """Route an explicit rebuttal to its original author, without paraphrasing."""
        parent = job.get('parent_review_ref')
        if not parent or job['status'] not in ('pending', 'running'):
            return
        responses = [r for r in self.owner.records('review_response')
                     if r['review_ref'] == parent and r['disposition'] == 'rebut']
        if not responses:
            return
        transport = self.owner.private/'transport.json'
        attempt = json.loads(transport.read_text()).get('attempts', 0) if transport.exists() else 0
        ref = 'discussion:'+digest(job['ref'])[:24]
        thread = {'ref': ref, 'job_ref': job['ref'], 'target_ref': job['target_ref'],
                  'target_version': job['target_version'], 'original_target': self.owner.record(job['target_ref']),
                  'original_source': self.owner.record(parent, 'review'),
                  'original_hypotheses': [self.owner.record(h) for h in self.owner.target_hypotheses(job['target_ref'])],
                  'created': time.time(), 'state': 'open', 'waiting_on': 'researcher',
                  'proposal_ref': None, 'max_messages': 8, 'scientific_clearance': False,
                  'activation_attempt': attempt, 'activation_reason': 'explicit_researcher_rebuttal'}
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO threads VALUES (?,?,?)', (ref, job['ref'], encoded(thread)))

    def publish_evidence(self, ws, refs):
        """Only explicitly published lawful records/files; never private transcripts."""
        evidence=[]
        for ref in refs:
            if ref.startswith('file:'):
                path,nature=ws.file(ref)
                # The original is retained at its immutable registered location.
                # Read a delivered file through the owning facade, not by granting
                # the peer arbitrary access to the owner's private directory.
                from .data_jobs import file_hash
                version=file_hash(path);published=self.root/'discussion_artifacts'/(version+path.suffix)
                published.parent.mkdir(exist_ok=True)
                if not published.exists():shutil.copyfile(path,published)
                if file_hash(published)!=version:raise ValueError('discussion_evidence_version_changed')
                with self.connect() as db:db.execute('INSERT OR IGNORE INTO attachments VALUES (?,?,?)',(ref,version,str(published)))
                evidence.append({'ref':ref,'kind':'file','sha256':version,
                                 'read_ref':ref,'nature':nature})
            else:
                record=ws.record(ref)
                if record.get('record_type') not in ('hypothesis','plan','result','assessment','review','review_response','knowledge','report_draft','report'):
                    raise ValueError('discussion_scientific_evidence_required')
                evidence.append({'ref':ref,'kind':'record','original':record,'version':digest(record)})
        return evidence

    def send(self, ws, args, operation):
        job=self.authorized(ws,args['job_ref']);role=self.role(ws)
        operation=digest([role,job['ref'],operation])
        signature=digest([role,args])
        with self.connect() as db:
            old=db.execute('SELECT signature,result FROM receipts WHERE operation=?',(operation,)).fetchone()
            if old:
                if old[0]!=signature:raise ValueError('discussion_operation_conflict')
                return json.loads(old[1])
        if job['status'] not in ('pending','running'):
            raise ValueError('discussion_requires_active_review: use a new bounded directed review job after a completed review')
        if args['intent'] == 'report_result' and not args['evidence_refs']:
            raise ValueError('discussion_result_evidence_required: cite actual lawful records or artifacts; a promise is not a result')
        evidence=self.publish_evidence(ws,args['evidence_refs'])
        signature=digest([role,args])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            receipt=db.execute('SELECT signature,result FROM receipts WHERE operation=?',(operation,)).fetchone()
            if receipt:
                if receipt[0]!=signature: raise ValueError('discussion_operation_conflict')
                return json.loads(receipt[1])
            row=db.execute('SELECT ref FROM threads WHERE job=?',(job['ref'],)).fetchone()
            ref=args.get('thread_ref') or (row[0] if row else 'discussion:'+digest(job['ref'])[:24])
            if row and ref!=row[0]: raise ValueError('discussion_thread_job_conflict')
            if row:
                thread=self.get(db,ref)
            else:
                if args.get('thread_ref'): raise ValueError('received_discussion_required')
                target=ws.record(job['target_ref'])
                source=ws.record(args['source_ref']) if args.get('source_ref') else None
                hypotheses=[ws.record(h) for h in self.owner.target_hypotheses(job['target_ref'])]
                thread={'ref':ref,'job_ref':job['ref'],'target_ref':job['target_ref'],'target_version':job['target_version'],
                        'original_target':target,'original_source':source,'original_hypotheses':hypotheses,
                        'created':time.time(),'state':'open','waiting_on':role,'proposal_ref':None,
                        'max_messages':8,'scientific_clearance':False}
                db.execute('INSERT INTO threads VALUES (?,?,?)',(ref,job['ref'],encoded(thread)))
            if thread['job_ref']!=job['ref'] or thread['target_version']!=job['target_version']:
                raise ValueError('discussion_target_version_conflict')
            messages=self.messages(db,ref)
            if thread['state'] in ('finished','exhausted') or len(messages)>=thread['max_messages']:
                raise ValueError('discussion_message_bound: retain disagreement and finish the review honestly')
            if thread['waiting_on']!=role: raise ValueError('discussion_wait_for_peer')
            reply=args.get('reply_to')
            previous=next((m for m in messages if m['ref']==reply),None)
            if reply and not previous: raise ValueError('discussion_reply_not_received')
            if args['intent']=='accept_proposal':
                if not previous or previous['ref']!=thread['proposal_ref'] or previous['role']==role:
                    raise ValueError('discussion_requires_current_peer_proposal')
            msg={'ref':'discussion_message:'+digest([ref,operation,signature])[:24],
                 'role':role,'job_ref':job['ref'],'reply_to':reply,'intent':args['intent'],
                 'source_original':ws.record(args['source_ref']) if args.get('source_ref') else None,
                 'message':args['message'],'evidence':evidence,'scientific_clearance':False}
            db.execute('INSERT INTO messages VALUES (?,?,?)',(msg['ref'],ref,encoded(msg)))
            if args['intent']=='propose_next_step':
                thread.update(proposal_ref=msg['ref'],state='open')
                thread.pop('agreed_proposal_ref',None)
            thread['waiting_on']='researcher' if role=='critic' else 'critic'
            if args['intent']=='accept_proposal':
                thread.update(state='awaiting_result',waiting_on='researcher',agreed_proposal_ref=previous['ref'])
            if args['intent']=='report_result':thread.update(state='open',waiting_on='critic')
            if args['intent']=='finish':thread.update(state='finished',waiting_on=None)
            if len(messages)+1>=thread['max_messages']:thread.update(state='exhausted',waiting_on=None)
            db.execute('UPDATE threads SET body=? WHERE ref=?',(encoded(thread),ref))
            result={'ok':True,'thread_ref':ref,'message':msg,'state':thread['state'],'waiting_on':thread['waiting_on'],
                    'next_action':'Read the exact original issue and peer messages. Agreement concerns next action only; after execution report_result. Finish honestly if no useful next step.',
                    'scientific_status_changed':False}
            db.execute('INSERT INTO receipts VALUES (?,?,?)',(operation,signature,encoded(result)))
            return result

    def read(self, ws, args):
        with self.connect() as db:
            if not args.get('thread_ref'):
                rows=[json.loads(b) for b, in db.execute('SELECT body FROM threads ORDER BY rowid')]
                if hasattr(ws,'view'):rows=[r for r in rows if r['job_ref']==getattr(ws,'discussion_job_ref',None)]
                value={'total_threads':len(rows),'threads':[{k:r[k] for k in ('ref','job_ref','target_ref','state')} for r in rows]}
                text=encoded(value);end=args['offset']+args['limit']
                return {'ref':'discussion_index','text':text[args['offset']:end],'total_characters':len(text),
                        'next_offset':end if end<len(text) else None,'sha256':digest(value),'summary_generated':False}
            thread=self.get(db,args['thread_ref']);self.authorized(ws,thread['job_ref'])
            value={**thread,'messages':self.messages(db,thread['ref'])}
            if args.get('evidence_ref'):
                candidates=[e for m in value['messages'] for e in m['evidence'] if e['ref']==args['evidence_ref']]
                if not candidates:raise ValueError('discussion_evidence_not_published')
                evidence=candidates[-1]
                if evidence['kind']=='file':
                    row=db.execute('SELECT path FROM attachments WHERE ref=? AND version=?',(evidence['ref'],evidence['sha256'])).fetchone()
                    from .data_jobs import file_hash
                    source=Path(row[0])
                    if file_hash(source)!=evidence['sha256']:raise ValueError('discussion_evidence_version_changed')
                    dest=ws.science/'discussion_received'/(evidence['sha256']+source.suffix)
                    dest.parent.mkdir(exist_ok=True)
                    if not dest.exists():shutil.copyfile(source,dest)
                    if file_hash(dest)!=evidence['sha256']:raise ValueError('discussion_evidence_version_changed')
                    local=ws.file_ref(dest,'peer_published_evidence')
                    return {'original_evidence':evidence,'local_file':local,'new_observation':False,
                            'scientific_status_changed':False,'policy':'Exact published peer artifact; use its local ref. It is not independent verification.'}
                value=evidence
        text=encoded(value);offset=args['offset'];end=offset+args['limit']
        return {'ref':thread['ref'],'text':text[offset:end],'total_characters':len(text),
                'next_offset':end if end<len(text) else None,'sha256':digest(value),'summary_generated':False}

    def pending(self):
        with self.connect() as db:
            values=[json.loads(b) for b, in db.execute('SELECT body FROM threads ORDER BY rowid')]
            for t in values:
                if t['state'] not in ('open','awaiting_result'):continue
                job=self.owner.job(t['job_ref'])
                blocked=hasattr(self.owner,'db') and self.owner.db.execute('SELECT 1 FROM release_task_state WHERE job=?',(job['ref'],)).fetchone()
                exhausted_activation = False
                if 'activation_attempt' in t and not self.messages(db, t['ref']):
                    transport = self.owner.private/'transport.json'
                    attempts = json.loads(transport.read_text()).get('attempts', 0) if transport.exists() else 0
                    exhausted_activation = attempts-t['activation_attempt'] >= 2
                if time.time()-t['created']>900 or job['status'] not in ('pending','running') or blocked or exhausted_activation:
                    t.update(state='exhausted',waiting_on=None)
                    db.execute('UPDATE threads SET body=? WHERE ref=?',(encoded(t),t['ref']));continue
                return {k:t[k] for k in ('ref','job_ref','state','waiting_on')}
        return None

    def expire(self, job_ref, reason):
        with self.connect() as db:
            row=db.execute('SELECT ref FROM threads WHERE job=?',(job_ref,)).fetchone()
            if not row:return
            thread=self.get(db,row[0])
            if thread['state'] in ('open','awaiting_result'):
                thread.update(state='exhausted',waiting_on=None,execution_end_reason=reason)
                db.execute('UPDATE threads SET body=? WHERE ref=?',(encoded(thread),thread['ref']))

    def context(self, ws):
        with self.connect() as db:
            if hasattr(ws, 'view'):
                rows = [json.loads(b) for b, in db.execute('SELECT body FROM threads WHERE job=?',
                        (getattr(ws, 'discussion_job_ref', None),))]
            else:
                rows=[json.loads(b) for b, in db.execute('SELECT body FROM threads ORDER BY rowid DESC LIMIT 8')]
                active = [r for r in rows if r['state'] in ('open', 'awaiting_result')]
                rows = active+[r for r in rows if r not in active]
            values=[]
            for t in rows[:1]:
                # No summaries. Pagination is explicit if the exact thread is large.
                def original(value):
                    return value if len(encoded(value).encode()) <= 8000 else {
                        'not_fully_loaded': True, 'version': digest(value),
                        'read_tool': 'read_discussion', 'thread_ref': t['ref']}
                messages = self.messages(db, t['ref'])
                values.append({'thread_ref':t['ref'],'state':t['state'],'waiting_on':t['waiting_on'],
                               'exact_originals_tool':'read_discussion',
                               'activation_required': not messages and bool(t.get('activation_reason')),
                               'original_hypotheses':original(t['original_hypotheses']),
                               'original_source':original(t['original_source']),
                               'latest_exact_messages':[original(m) for m in messages[-2:]]})
            return {'threads':values,'other_recent_thread_refs':[t['ref'] for t in rows[1:]],
                    'complete_thread_index':{'tool':'read_discussion','arguments':{'thread_ref':None,'offset':0,'limit':12000}},
                    'policy':'Exact latest messages, not a summary. Read the complete original thread via read_discussion before judging earlier conditions. Agreement is not science clearance.'}
