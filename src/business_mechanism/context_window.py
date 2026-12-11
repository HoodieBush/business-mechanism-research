"""Bound active navigation; exact role-owned transcripts remain paged on disk."""
from experiments.insight_research.common import Pending, digest, encoded, write_json
from token_budget import reservation_bound
from copy import deepcopy
import json


def refresh_live_fields(payload, fields):
    """Update one authoritative live view instead of appending duplicate packets."""
    result = deepcopy(payload)
    for message in result['messages']:
        if message['role'] != 'user': continue
        try: body = json.loads(message.get('content', ''))
        except (ValueError, TypeError): continue
        if isinstance(body, dict) and 'current_research_context_v1' in body:
            view = body['current_research_context_v1']
            view['context'].update(fields); view['version'] = digest(view['context'])
            message['content'] = encoded(body)
            return result
    message = result['messages'][1]
    context = json.loads(message['content'])
    context.update(fields); message['content'] = encoded(context)
    return result


def fit_final_payload(ws, payload):
    """Fit the actual wire request, retaining fixed context and complete tool turns.

    Only historical complete turns may leave this wire view. The exact supplied
    messages are archived first and stay readable through the owned archive tool.
    """
    maximum = ws.settings['limits']['max_request_bytes']
    if len(encoded(payload).encode()) <= maximum:
        return payload
    result = deepcopy(payload)
    messages = result['messages']
    archive = digest(messages)
    path = ws.private/'context_archives'/(archive+'.json')
    if path.exists() and json.loads(path.read_text()) != messages:
        raise Pending('owned context archive changed; original wire view retained')
    if not path.exists(): write_json(path, messages)
    from experiments.insight_research.cost_context_v01.wire import validate_pairs
    validate_pairs(messages)
    # The researcher uses a versioned live-view message at the end; the critic
    # uses its initial user context. Both are fixed and must survive pruning.
    fixed = {0, 1}
    for i, message in enumerate(messages):
        try: body = json.loads(message.get('content', ''))
        except (ValueError, TypeError): continue
        if isinstance(body, dict) and 'current_research_context_v1' in body:
            fixed.add(i)
    starts = [i for i, m in enumerate(messages) if m['role'] == 'assistant']
    removed = set()
    notice = {'role': 'user', 'content': encoded({'exact_previous_window': 'own_context:'+archive,
        'history_not_fully_loaded': True, 'summary_generated': False,
        'policy': 'Only complete historical turns left this wire view. Current context and latest complete turn remain. Read the exact owned archive before relying on omitted conditions or results.'})}
    for start, end in zip(starts[:-1], starts[1:]):
        removed.update(i for i in range(start, end) if i not in fixed)
        result['messages'] = [m for i, m in enumerate(messages) if i not in removed]+[notice]
        if len(encoded(result).encode()) <= maximum:
            validate_pairs(result['messages'])
            return result
    sizes = {'maximum_bytes': maximum, 'actual_bytes': len(encoded(result).encode()),
             'tool_schema_bytes': len(encoded(result.get('tools', [])).encode()),
             'fixed_message_bytes': sum(len(encoded(messages[i]).encode()) for i in fixed),
             'exact_archive': 'own_context:'+archive}
    write_json(ws.private/'context_archives'/'capacity_failure.json', sizes)
    raise Pending('final_request_capacity: fixed context/latest turn cannot fit; '+encoded(sizes))


def compact(runtime):
    ws = runtime.ws; cp = runtime.cp; journal = runtime.journal
    if cp.get('pending') or journal.state.get('inflight') or journal.state.get('delivery'):
        raise Pending('drain paid work before context rebuild')
    messages = cp['messages']; archive = digest(messages); folder = ws.private/'context_archives'
    write_json(folder/(archive+'.json'), messages)
    write_json(folder/'latest.json', {'archive_id': archive, 'read_ref': 'own_context:'+archive,
        'last_model_response': cp['responses'], 'no_scientific_summary_generated': True,
        'no_results_marked_incorporated': True})
    starts = [i for i,m in enumerate(messages) if i >= 2 and m['role'] == 'assistant']
    smallest = None
    for count in range(min(len(starts), ws.settings['limits']['recent_turns']), -1, -1):
        rebuilt = runtime.initial()+(messages[starts[-count]:] if count else [])
        if not count:
            rebuilt.append({'role': 'user', 'content': encoded({'exact_previous_window': 'own_context:'+archive,
                'latest_paid_response': 'own_process:'+str(cp['responses']),
                'policy': 'All paid tools have drained. Read the exact owned window/process and artifacts by pages. No finding or counterevidence was discarded or automatically incorporated.'})})
        payload = runtime.payload(rebuilt)
        smallest = {'request_bytes': len(encoded(payload).encode()),
                    'compact_byte_limit': int(ws.settings['limits']['max_request_bytes']*.80),
                    'reservation_tokens': reservation_bound(payload),
                    'remaining_admission_tokens': journal.snapshot()['remaining_admission_tokens']}
        if len(encoded(payload).encode()) < ws.settings['limits']['max_request_bytes']*.80 and reservation_bound(payload) <= journal.snapshot()['remaining_admission_tokens']:
            cp['messages'] = rebuilt; cp['context_windows'] = cp.get('context_windows',0)+1
            cp['journal_recovery'] = {'archive_id': archive, 'retained_complete_recent_turns': count, 'summary_generated': False}
            runtime.save(); return
    cause = 'budget_reservation_exhausted' if smallest['request_bytes'] < smallest['compact_byte_limit'] else 'fixed_request_byte_capacity'
    write_json(folder/'capacity_failure.json', {**smallest, 'cause': cause, 'exact_archive': 'own_context:'+archive})
    # Preserve the compatibility marker used by the scheduler, with the actual
    # independently measured cause for operators and bounded task handling.
    raise Pending('bounded fixed context cannot fit; '+cause+'; exact archive retained; '+encoded(smallest))
