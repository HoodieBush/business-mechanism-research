"""Operator-owned research graph, evidence requests and historical action checks."""

from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
import sqlite3

from .checkpoint import Checkpoints
from .evaluation import Receipt, Scope as Comparison, inspect_evidence
from .graph import Activity, Actor, Ref, ResearchGraph, Scope, digest, require
from .kernel import strict_json

FORMAT = 'business_research_workbench_v1'


def text(value):
    require(isinstance(value, str) and value.strip(), 'A nonempty text field is required')
    return value


def number(value):
    require(type(value) in (str, int), 'Use an integer or an exact decimal/fraction string')
    return Fraction(value)


def refs(values):
    return tuple(Ref(**value) for value in values)


def initialize(root, config):
    require(set(config) <= {'actors', 'communication', 'limits'}, 'Unknown workspace configuration fields')
    definition = {'format': FORMAT, 'config': config}
    graph = ResearchGraph([Actor(**item) for item in config['actors']], config['limits'],
                          communication=config.get('communication', 'targeted'))
    with Checkpoints(root, definition) as journal:
        journal.save(graph, cases={})
        return {'sequence': journal.sequence}


def add_record(graph, actor, command):
    scope = Scope(**command['scope'])
    if command['kind'] == 'evidence':
        require(command.get('previous', 0) == 0 and not command.get('refs'),
                'Add revised observations with a new ID and explicitly withdraw superseded evidence')
        text(command['content']['source'])
        return graph.seed(actor, command['id'], command['content'], scope).json()
    return graph.put_record(actor, command['id'], command['kind'], command['content'], scope,
                            refs=refs(command.get('refs', ())),
                            expected_version=command.get('previous', 0)).json()


def add_case(graph, cases, actor, command):
    key = text(command['id'])
    require(key not in cases and graph._actor(actor).role == 'researcher', 'New case requires a researcher author')
    comparison = Comparison(**command['comparison'])
    for field in asdict(comparison).values():
        text(field)
    ledgers = [text(value) for value in command['ledgers']]
    require(ledgers and len(set(ledgers)) == len(ledgers), 'Provide distinct comparison ledgers')
    criteria = command['criteria']
    require(criteria and all(isinstance(k, str) and k for k in criteria), 'Declare operating criteria')
    for criterion in criteria.values():
        number(criterion['limit'])
        require(type(criterion['strict']) is bool, 'Threshold strictness must be a boolean')
    basis = refs(command.get('basis', ()))
    case_scope = Scope(**command['research_scope'])
    docket = graph.put_record(actor, key, 'decision',
                              {'comparison': asdict(comparison), 'proposal': text(command['proposal'])},
                              case_scope, refs=basis)
    for ref in basis:
        graph.link(actor, ref, docket, 'action_implication')
    cases[key] = {'author': actor, 'docket': docket.json(), 'comparison': asdict(comparison),
                  'ledgers': ledgers, 'criteria': criteria, 'requests': {}, 'observations': [], 'reviews': []}
    return docket.json()


def screening(graph, case):
    rows = []
    for observation in case['observations']:
        pointer = Ref(**observation)
        content = graph._get(pointer)['content']
        rows.append(Receipt(f'{pointer.id}@{pointer.version}', Comparison(**content['comparison']),
                            content['ledger'], {k: number(v) for k,v in content['measurements'].items()},
                            active=graph.usable(pointer)))
    criteria = {name:(number(rule['limit']), rule['strict']) for name, rule in case['criteria'].items()}
    result = inspect_evidence(Comparison(**case['comparison']), case['ledgers'], criteria, rows)
    result['research_basis_usable'] = graph.usable(Ref(**case['docket']))
    revision = digest(result)
    last = case['reviews'][-1] if case['reviews'] else None
    status = result['across_ledgers_status'] if result['research_basis_usable'] else 'premise_review_required'
    return {**result, 'status':status, 'revision': revision, 'last_review': last,
            'needs_author_review': last is None or last['status'] != status,
            'review_is_current': bool(last and last['revision'] == revision)}


def case_action(graph, cases, actor, command):
    case = cases[command['case']]
    if command['op'] == 'request_evidence':
        require(actor == case['author'], 'Only the proposal author may file a request on this case')
        key = text(command['id'])
        require(key not in case['requests'], 'Evidence request ID already used')
        request = {name:text(command[name]) for name in ('criterion','comparison','if_supported','if_unsupported')}
        case['requests'][key] = {**request, 'replies': []}
        graph._event('operating.evidence_requested', {'case':command['case'], 'id':key, 'actor':actor, **request})
        return key
    if command['op'] == 'file_gap':
        require(graph._actor(actor).role == 'executor', 'Only a trusted executor can report a source gap')
        request = case['requests'][command['request']]
        gap = {'status':'unavailable', 'reason':text(command['reason']), 'source':text(command['source'])}
        request['replies'].append(gap)
        graph._event('operating.source_unavailable', {'case':command['case'], 'request':command['request'], **gap})
        return gap
    if command['op'] == 'file_receipt':
        require(graph._actor(actor).role == 'executor', 'Only a trusted data executor may return receipts')
        request = case['requests'][command['request']]
        pointer = Ref(**command['ref'])
        observation = graph.get(actor, pointer)
        content = observation['content']
        require(observation['kind'] == 'evidence' and isinstance(content.get('measurements'), dict)
                and content['measurements'], 'An observed comparison is required')
        require(pointer.json() not in case['observations'], 'An original version can enter a case only once')
        Comparison(**content['comparison'])
        for value in content['measurements'].values():
            number(value)
        text(content['ledger'])
        case['observations'].append(pointer.json())
        request['replies'].append(pointer.json())
        graph._event('operating.receipt_filed', {'case':command['case'], 'request':command['request'],
                                                 'ref':pointer.json(), 'actor':actor})
        return pointer.json()
    require(actor == case['author'], 'Only the proposal author may sign a review')
    state = screening(graph, case)
    require(command['revision'] == state['revision'], 'Decision evidence changed before review')
    require(not state['review_is_current'], 'This evidence version has already been reviewed')
    review = {'revision':state['revision'], 'status':state['status'],
              'reason':text(command['reason']), 'author':actor}
    case['reviews'].append(review)
    graph._event('operating.review_recorded', {'case':command['case'], **review})
    return review


def attach_history(graph, actor, command):
    from experiments.insight_research.common import digest as archive_digest
    from business_mechanism.history import inspect_history

    descriptor = inspect_history(command['archive'])
    archive = Path(descriptor['path'])
    manifest = strict_json((archive/'manifest.json').read_bytes())
    reference = text(command['source_ref'])
    require(reference in manifest['record_original_versions'], 'Select an exact registered original record')
    with sqlite3.connect((archive/'catalog.sqlite').as_uri() + '?mode=ro', uri=True) as connection:
        row = connection.execute('SELECT body FROM docs WHERE ref=?', (reference,)).fetchone()
    require(row is not None, 'Original archive record is missing')
    original = strict_json(row[0])
    require(archive_digest(original) == manifest['record_original_versions'][reference],
            'Archived body differs from the original record hash')
    content = {'stage':descriptor['stage_id'], 'archive_sha256':descriptor['manifest_sha256'],
               'source_ref':reference, 'source_sha256':archive_digest(original), 'original':original}
    return graph.put_record(actor, command['id'], 'knowledge', content, Scope(**command['scope'])).json()


def perform(graph, cases, command):
    actor, op = command['actor'], command['op']
    if op == 'put':
        return add_record(graph, actor, command)
    if op == 'attach_history':
        return attach_history(graph, actor, command)
    if op == 'read':
        return graph.get(actor, Ref(**command['ref']))
    if op == 'frontier':
        graph.set_frontier(actor, refs(command['refs']))
    elif op == 'link':
        graph.link(actor, Ref(**command['source']), Ref(**command['target']), command['kind'],
                   group=command.get('group'), basis=refs(command.get('basis', ())),
                   scope_mapping=Ref(**command['mapping']) if command.get('mapping') else None)
    elif op == 'grant_review':
        graph.grant_review(actor, command['critic'], refs(command['refs']))
    elif op == 'withdraw':
        pointer = Ref(**command['ref'])
        graph.get(actor, pointer)
        graph.invalidate(actor, pointer, command['reason'])
    elif op == 'commit':
        graph.commit_initial(actor, refs(command['refs']))
    elif op == 'share':
        versions = refs(command['refs'])
        activity = Activity(command['id'], 'share', 'Share selected research originals', versions, (actor,),
                            {'messages':1, 'message_bytes':command['byte_limit']}, 60)
        graph.propose(actor, activity)
        graph.start(actor, activity.id)
        graph.share(actor, activity.id, versions, command['recipients'])
        graph.finish(actor, activity.id, outputs=versions)
    elif op == 'open_case':
        return add_case(graph, cases, actor, command)
    elif op in ('request_evidence','file_receipt','file_gap','review_case'):
        return case_action(graph, cases, actor, command)
    else:
        raise ValueError('Unknown operation: '+op)
    return None


def open_journal(root):
    definition = strict_json((Path(root)/'definition.json').read_bytes())
    require(definition.get('format') == FORMAT, 'Unrecognized workbench workspace format')
    return Checkpoints(root, definition, resume=True)


def apply(root, operations, *, expected_sequence):
    require(type(expected_sequence) is int and expected_sequence > 0, 'An exact workspace sequence is required')
    require(isinstance(operations,list) and 0 < len(operations) <= 100, 'Apply 1–100 operations')
    with open_journal(root) as journal:
        require(journal.sequence == expected_sequence, 'Workspace changed; refresh before applying edits')
        graph, state = journal.restore()
        cases = state['cases']
        try:
            results = [perform(graph, cases, entry) for entry in operations]
        except (KeyError, TypeError, ZeroDivisionError) as error:
            raise ValueError(f'Invalid operation fields: {error}') from error
        journal.save(graph, cases=cases)
        return {'sequence':journal.sequence, 'results':results, 'field_execution_authority':False}


def view(root, actor, *, after=None, limit=12):
    with open_journal(root) as journal:
        graph, state = journal.restore()
        data = graph.bounded_view(actor, after=after, limit=limit)
        for node in data['objects']:
            content = node.pop('content')
            titles = (content.get(name) for name in ('summary', 'title', 'question', 'finding', 'proposal', 'source'))
            node['summary'] = next((value[:280] for value in titles if isinstance(value, str)), '')
        visible_ids = {node['id'] for node in data['objects']}
        data['cases'] = {}
        for name, case in state['cases'].items():
            if actor != case['author'] or name not in visible_ids:
                continue
            check = screening(graph, case)
            data['cases'][name] = {key:check[key] for key in
                                  ('status', 'revision', 'needs_author_review', 'review_is_current')}
        return {'sequence':journal.sequence, **data, 'field_execution_authority':False}



def view_case(root, actor, name):
    with open_journal(root) as journal:
        graph, state = journal.restore()
        case = state['cases'].get(name)
        require(case is not None and actor == case['author'], 'Case is not available to this actor')
        return {'sequence':journal.sequence, 'docket':graph.get(actor, Ref(**case['docket'])),
                'requests':case['requests'], 'screening':screening(graph,case),
                'review_history':case['reviews'], 'field_execution_authority':False}
