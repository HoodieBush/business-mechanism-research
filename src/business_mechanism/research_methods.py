"""Versioned, reviewable research procedures. Registration never activates them.

Adapted from leicheng-project fusion_rsi_v01/components and v04/workspace,
commit 54598473cf5e0a8ba19b7139d6e661e5d074a9f2. Public integration only.
"""
import json
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from experiments.insight_research.common import digest, encoded, now, write_json
from experiments.insight_research.robust_contracts import KnowledgeUpdate
from .data_jobs import file_hash


class MethodPolicy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    instructions: str = Field(min_length=1)
    expected_improvement: str = Field(min_length=1)
    applicability: str = Field(min_length=1)
    stop_or_revert_conditions: str = Field(min_length=1)

    @model_validator(mode='after')
    def bounded(self):
        if any(not v.strip() for v in self.model_dump().values()):
            raise ValueError('Policy fields must contain substantive text')
        if len(self.instructions.encode()) > 6000 or len(encoded(self.model_dump()).encode()) > 12000:
            raise ValueError('Policy requires instructions<=6000 and complete JSON<=12000 UTF-8 bytes')
        return self


class Component(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['register', 'list', 'request_review']
    artifact_ref: str | None = None
    candidate_ref: str | None = None
    statement: str = Field(default='', max_length=1800)
    scope: str = Field(default='', max_length=1200)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)
    experience_event_refs: list[str] = Field(default_factory=list, max_length=12)
    parent_ref: str | None = None
    revision_reason: str = Field(default='', max_length=2000)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=6, ge=1, le=12)

    @model_validator(mode='after')
    def form(self):
        if self.action == 'register' and (not self.artifact_ref or not self.statement.strip() or
                                         not self.scope.strip() or not self.experience_event_refs):
            raise ValueError('register needs artifact_ref, statement, scope and actual experience_event_refs')
        if self.action == 'request_review' and not self.candidate_ref:
            raise ValueError('request_review needs the exact registered candidate_ref')
        if self.parent_ref and not self.revision_reason.strip():
            raise ValueError('A revision requires its reason and same-project parent candidate')
        return self


TOOLS = {'research_component': (Component,
    'Register/list/request_review of immutable research_policy candidates. Register a received JSON artifact with exactly instructions,expected_improvement,applicability,stop_or_revert_conditions; cite actual event:N research actions, scope and source evidence. Revisions need parent_ref and reason. request_review uses returned candidate_ref and directly delegates independent critique; read original Q and respond with evidence. Candidates/reviews are never factual premises, automatic activation or proof of learning. List is paged; read the exact descriptor/artifact with read_artifact.')}


def load_policy(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result: raise ValueError('Duplicate policy JSON keys are ambiguous')
            result[key] = value
        return result
    return MethodPolicy.model_validate(json.loads(raw, object_pairs_hook=pairs), strict=True).model_dump()


def initialize(ws):
    ws.db.execute('CREATE TABLE IF NOT EXISTS release_method_candidates(ref TEXT PRIMARY KEY,body TEXT,target TEXT UNIQUE)')
    ws.db.commit()


def candidate(ws, ref):
    row = ws.db.execute('SELECT body,target FROM release_method_candidates WHERE ref=?', (ref,)).fetchone()
    if not row:
        raise ValueError('Received same-project method candidate_ref required')
    body = json.loads(row[0])
    path, _ = ws.file(body['artifact_ref'])
    if file_hash(path) != body['artifact_sha256']:
        raise ValueError('Original method artifact changed')
    return body, row[1]


def is_carrier(ws, ref):
    table = ws.db.execute("SELECT 1 FROM sqlite_master WHERE name='release_method_candidates'").fetchone()
    return bool(table and ws.db.execute('SELECT 1 FROM release_method_candidates WHERE target=?', (ref,)).fetchone())


def dispatch(ws, args, key):
    if args['action'] == 'list':
        total = ws.db.execute('SELECT count(*) FROM release_method_candidates').fetchone()[0]
        rows = ws.db.execute('SELECT ref,body,target FROM release_method_candidates ORDER BY rowid DESC LIMIT ? OFFSET ?',
                             (args['limit'], args['offset'])).fetchall()
        return {'total': total, 'items': [{'candidate_ref': r, 'statement': json.loads(b)['statement'],
                                          'scope': json.loads(b)['scope'], 'method_target_ref': t} for r,b,t in rows],
                'next_offset': args['offset']+args['limit'] if args['offset']+args['limit'] < total else None,
                'policy_activated': False, 'scientific_certification': False}
    if args['action'] == 'register':
        path, nature = ws.file(args['artifact_ref'])
        if path.suffix != '.json' or path.stat().st_size > 12000:
            raise ValueError('A bounded actual JSON policy artifact is required')
        policy = load_policy(path.read_bytes())
        ws.references(args['evidence_refs'])
        if args['parent_ref']:
            candidate(ws, args['parent_ref'])
        experience = []
        for ref in args['experience_event_refs']:
            if not re.fullmatch(r'event:[1-9][0-9]*', ref):
                raise ValueError('Exact event:N actual research action required')
            row = ws.db.execute('SELECT body FROM events WHERE id=?', (int(ref[6:]),)).fetchone()
            event = json.loads(row[0]) if row else None
            if not event or event['tool'] not in ('query_data', 'run_python', 'run_test', 'record_assessment',
                                                 'respond_to_review', 'update_research_state', 'start_data_job'):
                raise ValueError('Experience must cite actual research feedback, not thought, search or a proposal')
            experience.append({'ref': ref, 'tool': event['tool'], 'version': digest(event),
                               'operation_succeeded': event['result'].get('ok')})
        body = {'record_type': 'research_method_candidate', 'statement': args['statement'], 'scope': args['scope'],
                'artifact_ref': args['artifact_ref'], 'artifact_sha256': file_hash(path), 'artifact_nature': nature,
                'policy': policy, 'evidence_refs': args['evidence_refs'], 'experience': experience,
                'parent_ref': args['parent_ref'], 'revision_reason': args['revision_reason'],
                'scientific_certification': False, 'policy_activated': False}
        # Same artifact + lineage reuses its candidate, even across operation IDs.
        for ref, old in ws.db.execute('SELECT ref,body FROM release_method_candidates'):
            old = json.loads(old)
            if old['artifact_sha256'] == body['artifact_sha256'] and old['parent_ref'] == body['parent_ref']:
                if {k:v for k,v in old.items() if k != 'created_at'} != body:
                    raise ValueError('Same method artifact already registered with different intent; revise the actual artifact')
                return {'candidate_ref': ref, 'candidate': old, 'policy_activated': False}
        file = ws.science/'research_methods'/(digest(body)+'.json')
        body['created_at'] = now()
        write_json(file, body)
        ref = ws.file_ref(file, nature='unvalidated_research_method_candidate')['ref']
        ws.db.execute('INSERT INTO release_method_candidates VALUES (?,?,NULL)', (ref, encoded(body)))
        return {'candidate_ref': ref, 'candidate': body, 'policy_activated': False}
    body, target_ref = candidate(ws, args['candidate_ref'])
    if target_ref is None:
        entry = KnowledgeUpdate(kind='method', statement=body['statement'], scope=body['scope'], status='needs_review',
            evidence_refs=list(dict.fromkeys([body['artifact_ref'], args['candidate_ref'], *body['evidence_refs']])),
            tags=['method_candidate_review'], research_use='Unvalidated procedure under review; never a factual premise or active policy. Future independent trial is separate.',
            supersedes_ref=None, revision_reason=body['revision_reason']).model_dump()
        ws.knowledge_rejections = []; ws.knowledge_entry_index = 0
        target = ws.save_knowledge(entry)
        if not target:
            raise ValueError(encoded(ws.knowledge_rejections))
        target_ref = target['ref']
        ws.db.execute('UPDATE release_method_candidates SET target=? WHERE ref=?', (target_ref, args['candidate_ref']))
        ws._flag(target_ref, 'quarantine', 'Method candidate only; review cannot activate it as factual guidance.', target_ref)
    jobs = [j for j in ws.jobs() if j['target_ref'] == target_ref]
    if not jobs:
        job_ref = ws.enqueue(target_ref, None, reason='Independent critique of the exact research method candidate')
    else:
        job_ref = jobs[-1]['ref']
    # A completed episode is returned; never reset its counter or paid work.
    job = ws.job(job_ref)
    if job['status'] != 'completed':
        ws.dispatch('request_review', {'job_ref': job_ref, 'reason': 'Examine exact method source, applicability and actual evidence; no presumed validity.'}, key+':method_review')
    return {'candidate_ref': args['candidate_ref'], 'method_target_ref': target_ref, 'review_job_ref': job_ref,
            'policy_activated': False, 'scientific_certification': False}
