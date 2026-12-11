"""Local research register: immutable identities, frozen inputs, append-only events.

This register links records. It does not authorize spending, execute a study,
or infer scientific success from a process or report status.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from experiments.insight_research.common import digest, encoded, now
from .data_jobs import file_hash


class Protocol(BaseModel):
    model_config = ConfigDict(extra='forbid')
    category: Literal['engineering', 'scientific']
    question: str = Field(min_length=1)
    comparison: str = Field(min_length=1)
    independent_unit: str = Field(min_length=1)
    success_criteria: str = Field(min_length=1)
    stop_conditions: str = Field(min_length=1)
    exposure: Literal['development', 'historical_replay', 'held_out']
    authorization_ref: str | None = None


class Entry(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_.-]{0,99}$')
    kind: Literal['project', 'study', 'run', 'change']
    title: str = Field(min_length=1, max_length=500)
    parent_id: str | None = None
    supersedes_id: str | None = None
    requirement_ids: list[str] = Field(default_factory=list, max_length=50)
    protocol: Protocol | None = None
    workspace: str | None = None
    report: str | None = None
    source_identity: dict[str, str] = Field(default_factory=dict)
    legacy_reference: str | None = None

    @model_validator(mode='after')
    def structure(self):
        if self.kind == 'study' and self.protocol is None:
            raise ValueError('A study requires its explicit protocol, comparison and stopping criteria')
        if self.kind != 'project' and not self.parent_id:
            raise ValueError('Non-project entries require an existing parent')
        if self.kind == 'run' and not self.workspace:
            raise ValueError('A run must reference its actual workspace')
        return self


def artifacts(paths):
    result = []
    for raw in paths:
        path = Path(raw).expanduser().absolute()
        if path.is_symlink() or not path.is_file():
            raise ValueError('Evidence must reference an existing regular file')
        result.append({'path': str(path.resolve()), 'sha256': file_hash(path), 'bytes': path.stat().st_size})
    return result


class Registry:
    def __init__(self, path):
        self.root = Path(path).expanduser().resolve()
        self.path = self.root/'registry.sqlite'
        if not self.path.is_file():
            raise ValueError('Registry is missing; initialize a new private directory explicitly')

    @classmethod
    def create(cls, path):
        root = Path(path).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=False, mode=0o700)
        with sqlite3.connect(root/'registry.sqlite') as db:
            db.executescript('''
                CREATE TABLE entries(id TEXT PRIMARY KEY,kind TEXT,body TEXT,hash TEXT);
                CREATE TABLE events(seq INTEGER PRIMARY KEY,id TEXT UNIQUE,entry TEXT REFERENCES entries(id),body TEXT,previous TEXT,hash TEXT);
                CREATE TRIGGER immutable_entries_update BEFORE UPDATE ON entries BEGIN SELECT RAISE(ABORT,'immutable entry'); END;
                CREATE TRIGGER immutable_entries_delete BEFORE DELETE ON entries BEGIN SELECT RAISE(ABORT,'immutable entry'); END;
                CREATE TRIGGER immutable_events_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append-only events'); END;
                CREATE TRIGGER immutable_events_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append-only events'); END;
            ''')
        return cls(root)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path.as_uri()+'?mode=rw', uri=True, timeout=30)
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    def register(self, spec):
        entry = Entry.model_validate(spec, strict=True).model_dump()
        with self.connection() as db:
            if entry['parent_id']:
                parent = db.execute('SELECT kind FROM entries WHERE id=?', (entry['parent_id'],)).fetchone()
                allowed = {'study': {'project'}, 'run': {'study'}, 'change': {'project', 'study'}}
                if not parent or parent[0] not in allowed.get(entry['kind'], set()):
                    raise ValueError('Parent kind does not match project → study → run / change structure')
            if entry['supersedes_id']:
                predecessor = db.execute('SELECT kind FROM entries WHERE id=?', (entry['supersedes_id'],)).fetchone()
                if not predecessor or predecessor[0] != entry['kind']:
                    raise ValueError('A successor must reference an existing same-kind predecessor')
            if entry['workspace']:
                root = Path(entry['workspace']).expanduser().resolve()
                cfg = json.loads((root/'project.json').read_text())
                if entry['source_identity'] and entry['source_identity'] != cfg['source_identity']:
                    raise ValueError('Run source identity differs from actual workspace')
                entry['source_identity'] = cfg['source_identity']
                entry['workspace'] = str(root)
            previous = db.execute('SELECT body FROM entries WHERE id=?', (entry['id'],)).fetchone()
            if previous:
                if json.loads(previous[0]) != entry:
                    raise ValueError('Stable ID already exists with a different spec; register a successor')
                return entry
            db.execute('INSERT INTO entries VALUES (?,?,?,?)', (entry['id'], entry['kind'], encoded(entry), digest(entry)))
        return entry

    @staticmethod
    def state(db, entry):
        result = {'status': 'draft', 'outcomes': {}}
        for (raw,) in db.execute('SELECT body FROM events WHERE entry=? ORDER BY seq', (entry,)):
            body = json.loads(raw)
            if body['kind'] == 'freeze': result['status'] = 'frozen'
            elif body['kind'] == 'status': result['status'] = body['value']
            elif body['kind'] == 'outcome': result['outcomes'][body['dimension']] = body['value']
        return result

    def freeze_artifacts(self, paths):
        frozen = []
        objects = self.root/'frozen';objects.mkdir(exist_ok=True)
        for item in artifacts(paths):
            target = objects/item['sha256']
            if not target.exists():
                with tempfile.NamedTemporaryFile(dir=objects) as temp:
                    shutil.copyfile(item['path'],temp.name)
                    if file_hash(temp.name) != item['sha256']:
                        raise ValueError('Input changed while freezing; no event was committed')
                    try: os.link(temp.name,target)
                    except FileExistsError: pass
            if target.is_symlink() or file_hash(target) != item['sha256']:
                raise ValueError('Frozen object changed; preserve evidence and investigate')
            frozen.append({**item,'source_path':item['path'],'path':str(target)})
        return frozen

    def record(self, entry, event_id, *, kind, reason, value=None, dimension=None, paths=(), expected_head=None):
        if not event_id or len(event_id) > 150 or not reason.strip():
            raise ValueError('Stable event_id and substantive reason required')
        if kind not in ('freeze', 'status', 'outcome', 'note', 'correction'):
            raise ValueError('Unsupported registry event kind')
        evidence = self.freeze_artifacts(paths) if kind == 'freeze' else artifacts(paths)
        if kind in ('freeze', 'outcome', 'correction') and not evidence:
            raise ValueError('Freeze/outcome/correction requires explicit evidence files')
        if kind == 'status' and value not in ('running', 'paused', 'closed'):
            raise ValueError('Status must be running, paused or closed; freeze uses a separate event')
        dimensions = {'engineering': {'passed', 'failed', 'blocked', 'not_assessed'},
                      'scientific': {'supported', 'refuted', 'inconclusive', 'not_assessed'},
                      'availability': {'observed', 'interrupted', 'not_observed'}}
        if kind == 'outcome' and value not in dimensions.get(dimension, set()):
            raise ValueError('Record engineering, scientific and availability outcomes separately')
        intent = dict(entry=entry, kind=kind, reason=reason, value=value, dimension=dimension, evidence=evidence)
        with self.connection() as db:
            row = db.execute('SELECT body FROM entries WHERE id=?', (entry,)).fetchone()
            if not row: raise ValueError('Register the stable entry first')
            old = db.execute('SELECT body FROM events WHERE id=?', (event_id,)).fetchone()
            if old:
                old = json.loads(old[0])
                if {k:v for k,v in old.items() if k != 'at'} != intent:
                    raise ValueError('Event ID already binds different content')
                return old
            head = db.execute('SELECT hash FROM events ORDER BY seq DESC LIMIT 1').fetchone()
            head = head[0] if head else None
            if expected_head is not None and expected_head != head:
                raise ValueError('Registry head changed; reread before appending')
            state = self.state(db, entry)
            frozen = db.execute("SELECT 1 FROM events WHERE entry=? AND json_extract(body,'$.kind')='freeze'", (entry,)).fetchone()
            if kind == 'freeze' and state['status'] != 'draft':
                raise ValueError('A frozen protocol is immutable; register a successor for changes')
            if kind == 'status' and value == 'running' and (not frozen or state['status'] not in ('frozen', 'paused')):
                raise ValueError('Freeze inputs before declaring a run; closed entries need a successor')
            if kind == 'status' and value == 'running':
                spec = json.loads(row[0])
                if spec['kind'] == 'run' and self.state(db, spec['parent_id'])['status'] not in ('frozen', 'running', 'paused'):
                    raise ValueError('The parent study must also be frozen')
            if state['status'] == 'closed' and kind not in ('note', 'correction', 'outcome'):
                raise ValueError('Closed identities cannot be restarted; create a successor')
            body = {**intent, 'at': now()}
            db.execute('INSERT INTO events(id,entry,body,previous,hash) VALUES (?,?,?,?,?)',
                       (event_id, entry, encoded(body), head, digest([event_id, body, head])))
        return body

    def board(self):
        with self.connection() as db:
            rows = [{'spec': json.loads(body), **self.state(db, ref)} for ref,body in db.execute('SELECT id,body FROM entries ORDER BY rowid')]
            head = db.execute('SELECT hash FROM events ORDER BY seq DESC LIMIT 1').fetchone()
        return {'entries': rows, 'head': head[0] if head else None, 'scientific_certification': False,
                'status_semantics': 'Recorded operator status, not live-process observation or spending authorization.'}

    def verify(self):
        failures = []; head = None; count = 0
        with self.connection() as db:
            for ref,raw,expected in db.execute('SELECT id,body,hash FROM entries'):
                if digest(json.loads(raw)) != expected: failures.append('entry:' + ref)
            for event_id,raw,previous,expected in db.execute('SELECT id,body,previous,hash FROM events ORDER BY seq'):
                body = json.loads(raw);count += 1
                if previous != head or digest([event_id, body, previous]) != expected:
                    failures.append('chain:' + event_id)
                for item in body['evidence']:
                    file = Path(item['path'])
                    if file.is_symlink() or not file.is_file() or file_hash(file) != item['sha256']:
                        failures.append('artifact:' + event_id + ':' + item['path'])
                head = expected
        return {'passed': not failures, 'events': count, 'head': head, 'failures': failures,
                'provider_calls': 0, 'scientific_certification': False}
