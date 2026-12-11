"""Typed, scoped successor composed with the unchanged activity/budget kernel.

Trusted in-process controller code. Agent-facing callers receive bounded views,
not this object. Graph validity is not a scientific certification.
"""
from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import asdict, dataclass
import json

from .kernel import (
    Actor, Activity, Ref, ResearchKernel, ActivityError, BudgetError, StaleInput,
    canonical, digest, locked, require,
)


@dataclass(frozen=True)
class Scope:
    population: str
    period: str
    unit: str
    level: str

    def __post_init__(self):
        require(all(isinstance(v, str) and v.strip() for v in asdict(self).values()),
                'Explicit population, period, unit and inference level required')


class ResearchGraph(ResearchKernel):
    RELATIONS = {'necessary_premise', 'supports', 'challenges', 'does_not_identify',
                 'inspires', 'derived_from', 'action_implication'}

    def __init__(self, actors, limits, *, communication='targeted', **kwargs):
        require(communication in {'private', 'targeted', 'shared'}, 'Known communication policy')
        super().__init__(actors, limits, exchange='independent', **kwargs)
        self.communication = communication
        self._metadata = {}
        self._edges = []
        self._common = set()
        self._frontiers = {}
        self._seen = defaultdict(set)
        self._invalid = {}
        self._superseded = set()
        self._review = {}

    def _visible(self, actor, ref):
        item = self._get(ref)
        return (item['author'] == actor or ref in self._common
                or actor in self._shared.get((ref.id, ref.version), set()))

    def put(self, *args, **kwargs):
        raise ActivityError('Use scoped put_record; unscoped records are not admitted')

    @locked
    def put_record(self, actor, key, kind, content, scope, *, refs=(), expected_version=0):
        require(isinstance(scope, Scope), 'Typed scope required')
        require(self._actor(actor).role != 'coordinator', 'Coordinator cannot author research conclusions')
        ref = super().put(actor, key, kind, content, refs=refs, expected_version=expected_version)
        self._metadata[ref] = {'scope': asdict(scope), 'states': {
            'reasoning': 'draft', 'testing': 'not_designed', 'evidence': 'unassessed',
            'investment': 'candidate', 'action': 'not_proposed'}}
        self._event('graph.scope', {'ref': ref.json(), 'scope': asdict(scope)})
        if expected_version:
            old = Ref(key, expected_version)
            self._superseded.add(old)
            self._propagate(old, 'Source has a successor; old versions remain available')
        return ref

    @locked
    def seed(self, executor, key, content, scope):
        require(self._actor(executor).role == 'executor', 'Trusted executor seeds observations')
        ref = self.put_record(executor, key, 'evidence', content, scope)
        self._common.add(ref)
        self._event('graph.common_observation', {'ref': ref.json()})
        return ref

    @locked
    def observe(self, executor, requester, key, content, scope, *, refs=()):
        require(self._actor(executor).role == 'executor', 'Trusted observation executor required')
        self._actor(requester)
        require(all(self._visible(requester, r) for r in refs), 'Requester cannot read evidence premises')
        ref = self.put_record(executor, key, 'evidence', content, scope, refs=refs)
        self._shared.setdefault((ref.id, ref.version), set()).add(requester)
        self._event('graph.private_observation', {'ref': ref.json(), 'requester': requester})
        return ref

    @locked
    def get(self, actor, ref):
        item = super().get(actor, ref)
        self._seen[actor].add(ref)
        self._event('graph.read', {'actor': actor, 'ref': ref.json()})
        return {**item, **deepcopy(self._metadata[ref]),
                'review': deepcopy(self._review.get(ref)), 'usable': self.usable(ref)}

    @locked
    def set_frontier(self, actor, refs):
        require(self._actor(actor).role == 'researcher' and len(refs) <= 16, 'Bounded researcher frontier')
        require(len(set(refs)) == len(refs) and all(self._visible(actor, r) for r in refs),
                'Distinct accessible frontier objects required')
        require(all(self._get(r)['kind'] in {'question', 'gap', 'mechanism'} for r in refs),
                'Frontier consists of research opportunities, not agent names or scores')
        self._frontiers[actor] = tuple(refs)
        self._event('graph.frontier', {'actor': actor, 'refs': [r.json() for r in refs]})

    @locked
    def link(self, actor, source, target, kind, *, basis=(), group=None, scope_mapping=None):
        require(kind in self.RELATIONS, 'Execution dependencies belong to activities, not this graph')
        require(source != target and all(self._visible(actor, r) for r in (source, target, *basis)),
                'Distinct accessible relation endpoints and provenance required')
        require(self._get(target)['author'] == actor, 'Only target author may register its argument dependencies')
        if kind == 'necessary_premise':
            require(isinstance(group, str) and group.strip(), 'Explicit alternative argument group required')
            descendants, pending = set(), [target]
            while pending:
                node = pending.pop()
                if node in descendants:
                    continue
                descendants.add(node)
                pending.extend(Ref(**e['target']) for e in self._edges
                               if e['kind'] == 'necessary_premise' and Ref(**e['source']) == node)
            require(source not in descendants, 'Circular necessary-premise arguments are not evidence; use inspiration relations')
            if self._metadata[source]['scope'] != self._metadata[target]['scope']:
                require(isinstance(scope_mapping, Ref) and scope_mapping in basis
                        and self._get(scope_mapping)['kind'] == 'claim', 'Cross-scope premise needs a cited mapping claim')
        item = {'source': source.json(), 'target': target.json(), 'kind': kind,
                'author': actor, 'basis': [r.json() for r in basis], 'group': group,
                'scope_mapping': scope_mapping.json() if scope_mapping else None,
                'scientific_certification': False}
        require(item not in self._edges, 'Duplicate relation')
        self._edges.append(item)
        self._event('graph.relation', item)
        if kind == 'necessary_premise' and not self.usable(source):
            self._propagate(source, 'New dependency already requires review')
        return deepcopy(item)

    @locked
    def share(self, actor, activity, refs, recipients):
        self._active(actor, activity)
        require(refs and len(refs) <= 32 and len(set(refs)) == len(refs), 'Bounded distinct source versions')
        require(all(self._visible(actor, r) and (self._get(r)['author'] == actor
                    or self._actor(self._get(r)['author']).role == 'executor') for r in refs),
                'Reading someone else does not grant onward sharing of their analysis')
        researchers = {a.id for a in self._actors.values() if a.role == 'researcher'}
        audience = set(recipients)
        require(audience and actor not in audience and all(r in self._actors for r in audience), 'Explicit audience')
        require(all(self._actor(r).role != 'critic' for r in audience), 'Validation packets use the sealed review protocol')
        if audience & researchers:
            derived = any(self._get(r)['kind'] != 'evidence' for r in refs)
            require(not derived or self.communication != 'private', 'Private-analysis arm forbids peer analysis transfer')
            require(not derived or (actor in self._initial and audience & researchers <= set(self._initial)),
                    'Both endpoints commit their own initial judgment before derived exchange')
            if self.communication == 'shared':
                require(audience & researchers == researchers - {actor}, 'Shared condition uses the full researcher audience')
        size = len(canonical({'refs': [self._get(r) for r in refs], 'to': sorted(audience)}).encode())
        self._charge(actor, activity, {'messages': 1, 'message_bytes': size})
        for ref in refs:
            self._shared.setdefault((ref.id, ref.version), set()).update(audience)
        self._event('graph.shared', {'actor': actor, 'to': sorted(audience), 'refs': [r.json() for r in refs], 'bytes': size})

    def _basis_groups(self, target):
        groups = defaultdict(list)
        for edge in self._edges:
            if edge['kind'] == 'necessary_premise' and Ref(**edge['target']) == target:
                groups[edge['group']].append(Ref(**edge['source']))
        return groups

    def usable(self, ref, *, historical=False):
        self._get(ref)
        if ref in self._invalid or (ref in self._superseded and not historical):
            return False
        if self._metadata[ref]['states']['evidence'] == 'reviewer_rejected':
            return False
        review = self._review.get(ref)
        return not review or review['has_unaffected_basis']

    def _propagate(self, root, reason):
        queue, seen = deque([root]), set()
        while queue:
            source = queue.popleft()
            if source in seen:
                continue
            seen.add(source)
            targets = {Ref(**e['target']) for e in self._edges
                       if e['kind'] == 'necessary_premise' and Ref(**e['source']) == source}
            for target in targets:
                groups = self._basis_groups(target)
                unaffected = any(all(self.usable(r) for r in refs) for refs in groups.values())
                previous = self._review.get(target, {})
                roots = {canonical(r) for r in previous.get('trigger_refs', [])} | {canonical(root.json())}
                item = {'required': True, 'has_unaffected_basis': unaffected, 'reason': reason,
                        'trigger_refs': [json.loads(r) for r in sorted(roots)]}
                self._review[target] = item
                self._event('graph.review_required', {'ref': target.json(), **item})
                if not unaffected:
                    queue.append(target)

    @locked
    def invalidate(self, actor, ref, reason):
        require(actor == self._get(ref)['author'] or self._actor(actor).role == 'critic',
                'Author withdrawal or validation finding required; resource coordinator cannot declare truth')
        require(isinstance(reason, str) and reason.strip(), 'Explicit invalidation reason')
        self._invalid[ref] = reason
        self._event('graph.invalidated', {'actor': actor, 'ref': ref.json(), 'reason': reason})
        self._propagate(ref, reason)

    @locked
    def finish(self, actor, key, *, outputs=()):
        task = self._task(key)
        invalid = task['spec']['version_policy'] == 'current' and any(not self.usable(r) for r in self._input_refs(task))
        status = super().finish(actor, key, outputs=outputs)
        if invalid:
            status = task['status'] = 'needs_rebase'
            self._event('activity.premise_changed', {'id': key, 'outputs': [r.json() for r in outputs]})
        if status == 'needs_rebase':
            for ref in outputs:
                self._invalid[ref] = 'Activity completed under superseded inputs; rebase required'
                self._propagate(ref, self._invalid[ref])
        return status

    @locked
    def bounded_view(self, actor, *, after=None, limit=12):
        self._actor(actor)
        require(type(limit) is int and 1 <= limit <= 20, 'Bounded page1..20')
        keys = [key for key in sorted(self._objects) if after is None or key > after]
        visible = []
        for key in keys:
            accessible = [Ref(key, v['version']) for v in self._objects[key] if self._visible(actor, Ref(key, v['version']))]
            if accessible:
                visible.append(accessible[-1])
        selected = visible[:limit]
        return {'objects': [self.get(actor, r) for r in selected],
                'relations': [deepcopy(e) for e in self._edges if Ref(**e['source']) in selected and Ref(**e['target']) in selected],
                'frontier': [r.json() for r in self._frontiers.get(actor, ())],
                'next_after': selected[-1].id if len(visible) > limit else None,
                'scientific_certification': False}

    @locked
    def actor_view(self, actor):
        view = super().actor_view(actor)
        refs = {Ref(o['id'], o['version']) for o in view['objects']}
        view['objects'] = [{**o, **deepcopy(self._metadata[Ref(o['id'], o['version'])]),
                           'review': deepcopy(self._review.get(Ref(o['id'], o['version']))),
                           'usable': self.usable(Ref(o['id'], o['version']))} for o in view['objects']]
        self._seen[actor].update(refs)
        view['relations'] = [deepcopy(e) for e in self._edges if Ref(**e['source']) in refs and Ref(**e['target']) in refs]
        view['frontier'] = [r.json() for r in self._frontiers.get(actor, ())]
        view['communication'] = self.communication
        self._event('graph.view_exposed', {'actor': actor, 'refs': [r.json() for r in sorted(refs, key=lambda r: (r.id, r.version))]})
        return view

    @locked
    def snapshot(self):
        value = super().snapshot()
        value.update(graph_metadata=[{'ref': r.json(), **deepcopy(v)} for r, v in self._metadata.items()],
                     relations=deepcopy(self._edges), frontiers={a: [r.json() for r in rs] for a, rs in self._frontiers.items()},
                     invalid=[{'ref': r.json(), 'reason': reason} for r, reason in self._invalid.items()],
                     review_required=[{'ref': r.json(), **deepcopy(v)} for r, v in self._review.items()],
                     communication=self.communication)
        return value
