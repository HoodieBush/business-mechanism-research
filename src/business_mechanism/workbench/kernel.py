"""Versioned research activities with shared budgets and explicit exchange.

Controller-side development component only. No model, business simulator,
file/shell tool, semantic adjudicator, or crash-recovery transport is included.
The lock protects in-process metadata transactions, not distributed execution.
"""
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
from hashlib import sha256
import json
import math
from threading import RLock
import time


class ActivityError(ValueError):
    pass


class BudgetError(ActivityError):
    pass


class StaleInput(ActivityError):
    pass


def require(ok, message, error=ActivityError):
    if not ok:
        raise error(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return call


@dataclass(frozen=True)
class Actor:
    id: str
    role: str
    context: str


@dataclass(frozen=True)
class Ref:
    id: str
    version: int

    def json(self):
        return {'id': self.id, 'version': self.version}


@dataclass(frozen=True)
class Activity:
    id: str
    kind: str
    objective: str
    inputs: tuple[Ref, ...]
    actors: tuple[str, ...]
    budget: dict[str, int]
    duration: float
    depends_on: tuple[str, ...] = ()
    version_policy: str = 'current'
    independent_context: bool = False


@dataclass(frozen=True)
class Organization:
    name: str
    researchers: int
    exchange: str
    history_memory: bool = False


ORGANIZATIONS = (
    Organization('single_researcher_critic', 1, 'independent'),
    Organization('three_independent_researchers_critic', 3, 'independent'),
    Organization('three_peer_challenge_critic', 3, 'peer'),
    Organization('three_shared_analysis_critic', 3, 'board'),
)


class ResearchKernel:
    """One controller owns this object; actors receive only actor_view results.

    Evidence is controller/executor-authored; other objects remain scientifically
    unadjudicated. Activity completion never changes that epistemic status.
    All resources use finite nonnegative integers, including communication bytes.
    Waiting can release reservations but never refunds actual charges or resets
    an activity's cumulative cap or original deadline.
    """
    KINDS = {'question', 'mechanism', 'claim', 'study', 'evidence', 'measurement_revision',
             'model_revision', 'decision', 'review', 'knowledge', 'gap'}
    ROLES = {'researcher', 'critic', 'specialist', 'coordinator', 'executor', 'knowledge'}

    def __init__(self, actors, limits, *, exchange='independent', clock=time.monotonic):
        self._lock = RLock()
        self._actors = {a.id: a for a in actors}
        require(len(self._actors) == len(actors) and actors, 'Unique nonempty actor identities required')
        require(all(a.id and a.context and a.role in self.ROLES for a in actors), 'Invalid actor definition')
        require(exchange in {'independent', 'peer', 'board'}, 'Unknown exchange condition')
        require(limits and all(isinstance(k, str) and type(v) is int and v >= 0 for k, v in limits.items()),
                'Finite nonnegative integer resource limits required')
        if exchange != 'independent':
            require({'messages', 'message_bytes'} <= set(limits), 'Exchange requires bounded message resources')
        self.exchange = exchange; self._clock = clock
        self._limits = deepcopy(limits); self._spent = dict.fromkeys(limits, 0)
        self._objects = {}; self._tasks = {}; self._events = []
        self._initial = {}; self._exchange_open = False; self._shared = {}
        self._event('kernel.created', {'exchange': exchange, 'limits': limits,
                                     'actors': [a.__dict__ for a in actors]})

    def _actor(self, actor):
        require(actor in self._actors, 'Unknown actor')
        return self._actors[actor]

    def _event(self, kind, payload):
        value = {'sequence': len(self._events)+1, 'kind': kind,
                 'at': self._clock(), 'payload': deepcopy(payload),
                 'previous': self._events[-1]['hash'] if self._events else None}
        value['hash'] = digest(value); self._events.append(value)

    def _get(self, ref):
        require(isinstance(ref, Ref) and ref.id in self._objects and type(ref.version) is int
                and 1 <= ref.version <= len(self._objects[ref.id]), 'Unknown object version')
        return self._objects[ref.id][ref.version-1]

    def _visible(self, actor, ref):
        item = self._get(ref)
        return (item['kind'] == 'evidence' or item['author'] == actor
                or actor in self._shared.get((ref.id, ref.version), set()))

    @locked
    def put(self, actor, key, kind, content, *, refs=(), expected_version=0):
        principal = self._actor(actor)
        require(key and isinstance(key, str) and kind in self.KINDS, 'Object identity/kind required')
        require(isinstance(content, dict) and content, 'Nonempty JSON content required')
        canonical(content)
        require(kind != 'evidence' or principal.role == 'executor', 'Only executor may register observations')
        current = self._objects.get(key, [])
        require(type(expected_version) is int and len(current) == expected_version,
                'Object head changed; preserve the old version and rebase', StaleInput)
        if current:
            require(current[-1]['author'] == actor and current[-1]['kind'] == kind,
                    'Another author/kind cannot be overwritten; create a linked object')
        for ref in refs:
            require(self._visible(actor, ref), 'Cannot cite an inaccessible object version')
        record = {'id': key, 'version': len(current)+1, 'kind': kind, 'author': actor,
                  'content': deepcopy(content), 'refs': [r.json() for r in refs],
                  'epistemic_state': 'observed_by_executor' if kind == 'evidence' else 'unadjudicated',
                  'scientific_certification': False}
        self._objects.setdefault(key, []).append(record)
        self._event('object.version', record)
        return Ref(key, record['version'])

    @locked
    def get(self, actor, ref):
        self._actor(actor); require(self._visible(actor, ref), 'Object not visible in this actor context')
        return deepcopy(self._get(ref))

    @locked
    def commit_initial(self, actor, refs):
        principal = self._actor(actor)
        require(principal.role == 'researcher' and actor not in self._initial and refs,
                'Researcher needs one nonempty initial commitment')
        for ref in refs:
            require(self._get(ref)['author'] == actor, 'Commit only own independently formed objects')
        self._initial[actor] = [{'ref': r.json(), 'hash': digest(self._get(r))} for r in refs]
        self._event('researcher.initial_committed', {'actor': actor, 'objects': self._initial[actor]})

    @locked
    def open_exchange(self, actor):
        require(self._actor(actor).role == 'coordinator', 'Coordinator opens the registered exchange condition')
        require(self.exchange != 'independent' and not self._exchange_open, 'Exchange unavailable/already opened')
        expected = {a.id for a in self._actors.values() if a.role == 'researcher'}
        require(expected and expected == set(self._initial), 'All researchers must commit before exchange')
        self._exchange_open = True
        self._event('exchange.opened', {'actor': actor, 'condition': self.exchange})

    @locked
    def grant_review(self, actor, reviewer, refs):
        author = self._actor(actor); critic = self._actor(reviewer)
        require(critic.role == 'critic' and critic.context != author.context and actor != reviewer,
                'Explicit different critic context required')
        for ref in refs:
            require(self._get(ref)['author'] == actor or self._get(ref)['kind'] == 'evidence',
                    'Grant only own objects or already shared raw evidence')
        for ref in refs:
            self._shared.setdefault((ref.id, ref.version), set()).add(reviewer)
        self._event('review.packet_granted', {'from': actor, 'to': reviewer, 'refs': [r.json() for r in refs]})

    def _resources(self, values):
        require(isinstance(values, dict) and set(values) <= set(self._limits), 'Unknown resource dimension')
        require(all(type(v) is int and v >= 0 for v in values.values()), 'Nonnegative integer charges required')
        return {k: values.get(k, 0) for k in self._limits}

    def _reserved(self):
        return {k: sum(t['cap'][k]-t['spent'][k] for t in self._tasks.values() if t['status']=='running')
                for k in self._limits}

    def _task(self, key, status=None):
        require(key in self._tasks, 'Unknown activity')
        task = self._tasks[key]
        require(status is None or task['status'] == status, 'Activity is not in the required state')
        return task

    @locked
    def propose(self, actor, activity):
        self._actor(actor)
        require(isinstance(activity, Activity) and activity.id and activity.id not in self._tasks,
                'New stable activity identity required')
        require(activity.objective and activity.kind and activity.actors
                and len(activity.actors) == len(set(activity.actors)), 'Activity objective/kind/actors required')
        require(type(activity.duration) in (int, float) and math.isfinite(activity.duration)
                and activity.duration > 0, 'Finite positive nonrenewable duration required')
        require(activity.version_policy in {'current', 'frozen'}, 'Explicit version policy required')
        require(type(activity.independent_context) is bool, 'Explicit independent-context flag required')
        for ref in activity.inputs:
            require(self._visible(actor, ref), 'Cannot propose against an inaccessible object')
        for principal in activity.actors:
            self._actor(principal)
        require(len(set(activity.depends_on)) == len(activity.depends_on)
                and all(d in self._tasks and d != activity.id for d in activity.depends_on),
                'Dependencies must already exist; cycles/unknown dependencies are not admitted')
        cap = self._resources(activity.budget)
        spec = {'id': activity.id, 'kind': activity.kind, 'objective': activity.objective,
                'inputs': [r.json() for r in activity.inputs], 'actors': list(activity.actors),
                'depends_on': list(activity.depends_on), 'version_policy': activity.version_policy,
                'independent_context': activity.independent_context, 'duration': activity.duration}
        self._tasks[activity.id] = {'spec': spec, 'proposer': actor, 'cap': cap,
                                   'spent': dict.fromkeys(cap, 0), 'status': 'proposed',
                                   'actor': None, 'deadline': None, 'wait_for': None, 'outputs': []}
        self._event('activity.proposed', {**spec, 'budget_cap': cap, 'proposer': actor})

    def _input_refs(self, task):
        return [Ref(**r) for r in task['spec']['inputs']]

    @locked
    def start(self, actor, key):
        principal = self._actor(actor); task = self._task(key)
        require(task['status'] in {'proposed', 'ready'}, 'Activity cannot be restarted in this state')
        require(actor in task['spec']['actors'], 'Actor is not assigned to this activity')
        require(all(self._tasks[d]['status'] == 'completed' for d in task['spec']['depends_on']),
                'Dependencies are not completed')
        require(not any(t['status']=='running' and t['actor']==actor for t in self._tasks.values()),
                'One actor context cannot execute two activities concurrently')
        for ref in self._input_refs(task):
            require(self._visible(actor, ref), 'Assigned actor cannot read the activity input')
            if task['spec']['version_policy'] == 'current':
                require(ref.version == len(self._objects[ref.id]), 'Activity input is stale', StaleInput)
            if task['spec']['independent_context']:
                author = self._actor(self._get(ref)['author'])
                if self._get(ref)['kind'] != 'evidence':
                    require(actor != author.id and principal.context != author.context,
                            'Independent review cannot reuse the author context')
        now = self._clock()
        require(task['deadline'] is None or now < task['deadline'], 'Original activity deadline has expired')
        reserved = self._reserved()
        require(all(self._spent[k]+reserved[k]+task['cap'][k]-task['spent'][k] <= self._limits[k]
                    for k in self._limits), 'Shared resource reservation would exceed total budget', BudgetError)
        task['actor'] = actor; task['status'] = 'running'
        if task['deadline'] is None:
            task['deadline'] = now+task['spec']['duration']
        self._event('activity.started', {'id': key, 'actor': actor, 'deadline': task['deadline']})

    def _active(self, actor, key):
        task = self._task(key, 'running')
        require(task['actor'] == actor, 'Activity belongs to another actor')
        require(self._clock() < task['deadline'], 'Original activity deadline has expired')
        return task

    def _charge(self, actor, key, values):
        task = self._active(actor, key); values = self._resources(values)
        require(all(task['spent'][k]+values[k] <= task['cap'][k] for k in self._limits),
                'Activity cumulative cap exceeded', BudgetError)
        for k in self._limits:
            task['spent'][k] += values[k]; self._spent[k] += values[k]
        self._event('activity.charged', {'id': key, 'actor': actor, 'cost': values})

    @locked
    def charge(self, actor, key, values):
        self._charge(actor, key, values)

    @locked
    def publish(self, actor, key, refs, *, recipients=None):
        self._actor(actor); self._active(actor, key)
        require(self._exchange_open, 'Derived conclusions are not open for exchange')
        require(refs and all(self._get(r)['author']==actor for r in refs), 'Publish own versioned objects')
        researchers = {a.id for a in self._actors.values() if a.role == 'researcher'}
        if self.exchange == 'board':
            require(recipients is None, 'Shared board has one common audience')
            recipients = sorted(researchers-{actor})
        else:
            require(self.exchange == 'peer' and isinstance(recipients, (list, tuple)) and recipients,
                    'Peer exchange needs explicit recipients')
            require(len(recipients) == len(set(recipients)) and set(recipients) <= researchers-{actor},
                    'Invalid peer audience')
        packet = {'from': actor, 'to': list(recipients), 'objects': [self._get(r) for r in refs]}
        byte_count = len(canonical(packet).encode())
        self._charge(actor, key, {'messages': 1, 'message_bytes': byte_count})
        for ref in refs:
            self._shared.setdefault((ref.id, ref.version), set()).update(recipients)
        self._event('analysis.published', {'activity':key, 'from':actor, 'to':list(recipients),
                                         'refs':[r.json() for r in refs], 'message_bytes':byte_count})

    @locked
    def wait(self, actor, key, *, event, reason):
        task = self._active(actor, key)
        require(event and reason and isinstance(event, str) and isinstance(reason, str),
                'Wait requires an explicit event and reason')
        task['status'] = 'waiting'; task['wait_for'] = event
        self._event('activity.waiting', {'id':key, 'event':event, 'reason':reason,
                                         'spent_retained':task['spent']})

    @locked
    def signal(self, actor, event, payload):
        require(self._actor(actor).role in {'executor', 'coordinator'}, 'Only controller-side roles signal events')
        require(isinstance(event, str) and event, 'Named event required'); canonical(payload)
        ready = []
        for key, task in self._tasks.items():
            if task['status']=='waiting' and task['wait_for']==event:
                task['status'] = 'ready'; task['wait_for'] = None; ready.append(key)
        self._event('external.event', {'actor':actor, 'event':event, 'payload':payload, 'ready':ready})
        return ready

    @locked
    def finish(self, actor, key, *, outputs=()):
        task = self._active(actor, key)
        for ref in outputs:
            require(self._visible(actor, ref), 'Cannot submit an inaccessible output')
        stale = task['spec']['version_policy']=='current' and any(
            ref.version != len(self._objects[ref.id]) for ref in self._input_refs(task))
        task['outputs'] = [r.json() for r in outputs]
        task['status'] = 'needs_rebase' if stale else 'completed'
        self._event('activity.finished', {'id':key, 'status':task['status'], 'outputs':task['outputs'],
                                         'scientific_certification':False})
        return task['status']

    @locked
    def cancel(self, actor, key, *, reason):
        principal = self._actor(actor); task = self._task(key)
        require(principal.role=='coordinator' or actor==task['actor'] or actor==task['proposer'],
                'No activity cancellation authority')
        require(task['status'] not in {'completed','cancelled','expired','needs_rebase'} and reason,
                'Terminal activity or missing cancellation reason')
        task['status'] = 'cancelled'
        self._event('activity.cancelled', {'id':key, 'actor':actor, 'reason':reason,
                                          'spent_retained':task['spent']})

    @locked
    def expire(self):
        expired = []
        for key, task in self._tasks.items():
            if (task['deadline'] is not None and self._clock() >= task['deadline']
                    and task['status'] in {'running','waiting','ready'}):
                task['status'] = 'expired'; expired.append(key)
        if expired:
            self._event('activities.expired', {'ids':expired, 'scientific_certification':False})
        return expired

    @locked
    def actor_view(self, actor):
        self._actor(actor)
        objects = [deepcopy(item) for key, versions in self._objects.items() for item in versions
                   if self._visible(actor, Ref(key,item['version']))]
        tasks = {key:deepcopy(task) for key,task in self._tasks.items()
                 if (actor==task['proposer'] or actor in task['spec']['actors'])
                 and all(self._visible(actor, ref) for ref in self._input_refs(task))}
        return {'actor':actor, 'objects':objects, 'activities':tasks, 'exchange':self.exchange,
                'exchange_open':self._exchange_open, 'scientific_certification':False}

    @locked
    def snapshot(self):
        """Controller-only snapshot; never send this complete state to a model."""
        return deepcopy({'objects':self._objects, 'activities':self._tasks,
                         'budget':{'limits':self._limits, 'spent':self._spent, 'reserved':self._reserved()},
                         'initial_commitments':self._initial, 'events':self._events,
                         'scientific_certification':False, 'provider_calls_executed_by_kernel':0,
                         'scope':'In-process development metadata kernel; no model executor or crash recovery.'})
def strict_json(raw):
    def unique(pairs):
        value={}
        for key,item in pairs:
            require(key not in value,'Duplicate JSON field')
            value[key]=item
        return value
    def finite(raw_number):
        value=float(raw_number)
        require(math.isfinite(value),'Non-finite JSON number')
        return value
    return json.loads(raw,object_pairs_hook=unique,parse_float=finite,
        parse_constant=lambda _:(_ for _ in ()).throw(ValueError('Non-finite JSON constant')))
