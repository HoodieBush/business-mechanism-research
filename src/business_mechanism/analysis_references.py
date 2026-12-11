"""Versioned analysis metadata is citable provenance, never a factual premise."""
import json
from experiments.insight_research.common import digest, encoded


def resolve(ws, ref):
    candidates = []
    if hasattr(ws, 'view'):
        for item in ws.packet.get('release_review_contract', {}).get('analysis_specs', []):
            if item['analysis_spec_ref'] == ref:
                target = ws.view.record(item['target_ref'])
                candidates.append((target, item['spec']))
    else:
        for target_ref, version, body in ws.db.execute(
                'SELECT target,version,body FROM release_analysis_specs WHERE spec_ref=?', (ref,)):
            target = ws.record(target_ref)
            if digest(target) == version:
                candidates.append((target, json.loads(body)))
    for target, spec in candidates:
        if ref == 'analysis:'+digest([target, spec])[:24]:
            return {'ref': ref, 'record_type': 'analysis_spec_metadata',
                    'target_ref': target['ref'], 'target_version': digest(target), 'spec': spec,
                    'scientific_certification': False,
                    'reference_policy': 'Citable in source_refs/artifact evidence as frozen method provenance; not an affected scientific object, computation, or factual premise.'}
    raise ValueError(encoded({'error': 'received scientific record or action reference required',
        'invalid_ref': ref, 'expected_reference_kind': 'received_frozen_analysis_spec',
        'repair': 'Use the exact analysis_spec_ref from this target\'s frozen get_review_contract. Foreign, fabricated or changed specifications are not received evidence.'}))


def index(ws):
    return [{'ref': item['analysis_spec_ref'], 'kind': 'analysis_spec_metadata',
             'target_ref': item['target_ref'], 'allowed_fields': ['source_refs', 'artifact_refs'],
             'read_tool': 'read_memory', 'scientific_certification': False}
            for item in ws.packet.get('release_review_contract', {}).get('analysis_specs', [])]
