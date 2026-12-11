"""Finite, explicit computations that remain executable during review closeout."""
import json
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from experiments.insight_research.common import digest, encoded


class PlanCheck(BaseModel):
    model_config = ConfigDict(extra='forbid')
    purpose: str = Field(min_length=10)
    source_refs: list[str] = Field(min_length=1, max_length=16)
    tool: Literal['query_data', 'run_python', 'start_data_job']
    arguments: dict[str, Any]


class ExecuteCheck(BaseModel):
    model_config = ConfigDict(extra='forbid')
    check_ref: str


TOOLS = {
    'plan_review_check': (PlanCheck, 'Before closeout, register an exact query_data/run_python/start_data_job call against received original sources. At most two distinct checks per review snapshot. Arguments must match that tool schema. Does not execute or grant coverage.'),
    'execute_review_check': (ExecuteCheck, 'Execute one previously registered immutable check, including during closeout. Use alone. Returns the actual underlying action receipt; reuse the same check_ref after interruption. Planning, execution and scientific verification are separate.'),
}


def initialize(ws):
    ws.db.execute('CREATE TABLE IF NOT EXISTS release_planned_checks(ref TEXT PRIMARY KEY,signature TEXT UNIQUE,body TEXT)')


def items(ws):
    initialize(ws)
    return [json.loads(b) for b, in ws.db.execute('SELECT body FROM release_planned_checks ORDER BY rowid')]


def index(ws):
    return [{k: item[k] for k in ('ref', 'purpose', 'source_refs', 'tool', 'state', 'target_ref', 'target_version')}
            for item in items(ws)]


def plan(ws, args):
    initialize(ws)
    ws.references(args['source_refs'])
    arguments = ws.tools[args['tool']][0].model_validate(args['arguments']).model_dump()
    request = {**args, 'arguments': arguments}
    identity = {k: ws.packet[k] for k in ('target_ref', 'target_version')}
    identity['packet_digest'] = ws.identity['packet_digest']
    signature = digest([identity, request])
    old = ws.db.execute('SELECT body FROM release_planned_checks WHERE signature=?', (signature,)).fetchone()
    if old:
        return json.loads(old[0])
    if len(items(ws)) >= 2:
        raise ValueError('review_check_bound: two checks already registered; retain remaining unchecked scope')
    allocation = getattr(ws, 'review_allocation', {})
    transport = ws.private/'transport.json'
    attempts = json.loads(transport.read_text()).get('attempts', 0) if transport.exists() else 0
    if allocation and attempts > allocation['closeout_start_request']:
        raise ValueError('review_check_planning_closed: execute existing checks or submit honest unchecked scope')
    item = {'ref': 'review_check:'+signature, **identity, **request, 'state': 'planned',
            'scientific_clearance': False, 'new_observation': False}
    ws.db.execute('INSERT INTO release_planned_checks VALUES (?,?,?)', (item['ref'], signature, encoded(item)))
    return item


def get(ws, ref):
    initialize(ws)
    row = ws.db.execute('SELECT body FROM release_planned_checks WHERE ref=?', (ref,)).fetchone()
    if not row:
        raise ValueError('received review check reference required')
    item = json.loads(row[0])
    if (any(item[k] != ws.packet[k] for k in ('target_ref', 'target_version'))
            or item['packet_digest'] != ws.identity['packet_digest']):
        raise ValueError('review_check_target_version_conflict')
    return item


def execute(ws, ref):
    item = get(ws, ref)
    if item['state'] == 'executed':
        return item['execution_receipt']
    # The nested native operation is stable even if the outer receipt crashes.
    # All permissions, sandbox limits, query limits and typed failures still apply.
    result = json.loads(encoded(ws.call(item['tool'], item['arguments'], 'planned-check:'+ref)))
    receipt = {'check_ref': ref, 'target_ref': item['target_ref'], 'target_version': item['target_version'],
               'tool': item['tool'], 'actual_receipt': result, 'scientific_status_changed': False,
               'meaning': 'Actual operation only. Inspect its result and failure/coverage before recording a scientific judgment.'}
    item.update(state='executed', execution_receipt=receipt)
    ws.db.execute('UPDATE release_planned_checks SET body=? WHERE ref=?', (encoded(item), ref))
    return receipt


def read(ws, ref, offset, limit):
    value = get(ws, ref)
    text = encoded(value); end = offset+limit
    return {'ref': ref, 'text': text[offset:end], 'total_characters': len(text),
            'next_offset': end if end < len(text) else None, 'version': digest(value),
            'summary_generated': False}
