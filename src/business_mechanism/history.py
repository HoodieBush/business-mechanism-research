"""Owned, bounded lawful history projections. No private runtime is exported."""
from contextlib import ExitStack
import fcntl
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from experiments.insight_research.common import Pending, now, digest, encoded, write_json
from experiments.insight_research.critic_v01.shared import lifecycle
from experiments.insight_research.paired_v01.evidence import SEARCH_FIELDS, filtered_action
from .data_jobs import file_hash as sha

MAX_ARCHIVES = 8
MAX_RECORDS = 10000
MAX_CATALOG_BYTES = 64 * 1024**2
MAX_FILES = 10000
MAX_BYTES = 4 * 1024**3
STAGE = re.compile(r'[A-Za-z0-9_-]{1,80}')


def export_stage(owner, destination):
    """Adapt the pinned projection protocol using streaming file hashes."""
    destination.mkdir(parents=True, exist_ok=False)
    files = {}; originals = {}
    with sqlite3.connect(destination/'catalog.sqlite') as db:
        db.executescript('''CREATE TABLE docs(ref TEXT PRIMARY KEY,kind TEXT,body TEXT,text TEXT,status TEXT,lifecycle TEXT,seq INTEGER);
            CREATE INDEX docs_kind_status ON docs(kind,status,seq); CREATE INDEX docs_lifecycle ON docs(lifecycle,seq);
            CREATE TABLE lifecycle(ref TEXT PRIMARY KEY,body TEXT); CREATE TABLE files(ref TEXT PRIMARY KEY,path TEXT,hash TEXT,nature TEXT);
            CREATE TABLE links(ref TEXT,hypothesis TEXT,PRIMARY KEY(ref,hypothesis)); CREATE INDEX links_hypothesis ON links(hypothesis,ref);
            CREATE TABLE tags(ref TEXT,tag TEXT,PRIMARY KEY(ref,tag)); CREATE INDEX tags_tag ON tags(tag,ref);
            CREATE VIRTUAL TABLE fts USING fts5(ref UNINDEXED,text,tokenize='trigram');''')
        def add(item, seq, life):
            ref = item['ref']; kind = item['record_type']
            text = encoded({k:item[k] for k in SEARCH_FIELDS if k in item})
            if kind == 'result': text += item['actual_execution'].get('stdout','')[:2048]
            if kind in ('review','review_response','review_note','review_action','action'):
                life = {**life, 'eligible_as_current_premise':False, 'scientific_certification':False}
            db.execute('INSERT INTO docs VALUES (?,?,?,?,?,?,?)',
                       (ref,kind,encoded(item),text,item.get('status',''),life['status'],seq))
            db.execute('INSERT INTO lifecycle VALUES (?,?)',(ref,encoded(life)))
            db.execute('INSERT INTO fts VALUES (?,?)',(ref,text))
            hs = [ref] if kind == 'hypothesis' else [item['hypothesis_ref']] if item.get('hypothesis_ref') else item.get('hypothesis_refs',[])
            db.executemany('INSERT OR IGNORE INTO links VALUES (?,?)',[(ref,h) for h in hs])
            db.executemany('INSERT OR IGNORE INTO tags VALUES (?,?)',[(ref,t.casefold()) for t in item.get('tags',[])])
        for ref,name,version,nature in owner.db.execute('SELECT ref,path,hash,nature FROM files'):
            source = regular(owner.root, name); relative = source.relative_to(owner.root)
            if relative.parts[0] not in ('public','science') or source.is_symlink():
                raise ValueError('Only received public/scientific sources may be exported')
            if sha(source) != version: raise Pending('Registered history source changed')
            target = destination/relative; target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source,target)
            if sha(target) != version: raise Pending('History source changed during export')
            files[str(relative)] = version
            db.execute('INSERT INTO files VALUES (?,?,?,?)',(ref,str(relative),version,nature))
        for name,version in owner.identity['public_inputs'].items():
            if files.get('public/'+name) != version: raise Pending('Missing received public source')
        for seq,ref,body in owner.db.execute('SELECT rowid,ref,body FROM records ORDER BY rowid'):
            item = json.loads(body); add(item,seq,lifecycle(owner.db,ref));originals[ref] = digest(item)
        for seq,body in owner.db.execute('SELECT id,body FROM events ORDER BY id'):
            add(filtered_action(seq,json.loads(body)),seq,{'status':'active','eligible_as_current_premise':False})
    files['catalog.sqlite'] = sha(destination/'catalog.sqlite')
    write_json(destination/'manifest.json',{'format':'lawful_project_stage_archive_v1','created_at':now(),
        'files_sha256':files,'record_original_versions':originals,
        'excluded':['private model messages','private transport','generator/settings','root audits','unregistered files'],
        'scope':'Already-seen scoped research history, never independent new observations or inherited truth.'})


def regular(root, relative):
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError('History paths must stay inside their projection')
    candidate = root / path
    if any(p.is_symlink() for p in [candidate, *candidate.parents] if p != root.parent):
        raise ValueError('History symlinks are not accepted')
    if not candidate.is_file() or not candidate.resolve().is_relative_to(root):
        raise ValueError('Missing history file: ' + relative)
    return candidate


def inspect_history(path):
    raw = Path(path).expanduser().absolute()
    if raw.is_symlink():
        raise ValueError('History projection root cannot be a symlink')
    root = raw.resolve()
    manifest_path = regular(root, 'manifest.json')
    if manifest_path.stat().st_size > 4 * 1024**2:
        raise ValueError('History manifest exceeds 4MiB')
    manifest = json.loads(manifest_path.read_text())
    if not isinstance(manifest, dict) or manifest.get('format') != 'lawful_project_stage_archive_v1':
        raise ValueError('Use history-export to produce a lawful stage archive')
    stage = manifest.get('stage_id', '')
    if not isinstance(stage, str) or not STAGE.fullmatch(stage):
        raise ValueError('History requires an explicit stable stage_id')
    files = manifest.get('files_sha256', {})
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES or 'catalog.sqlite' not in files:
        raise ValueError('History file count is outside the supported bound')
    size = 0
    for name, expected in files.items():
        if not isinstance(name, str) or not Path(name).parts or not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
            raise ValueError('History requires nonempty relative paths and SHA256 values')
        if name != 'catalog.sqlite' and Path(name).parts[0] not in ('science', 'public'):
            raise ValueError('History may contain only received public/scientific files')
        file = regular(root, name)
        size += file.stat().st_size
        if size > MAX_BYTES:
            raise ValueError('History exceeds 4GiB; select a bounded research unit without dropping counterevidence')
        if sha(file) != expected:
            raise ValueError('History source hash mismatch: ' + name)
    catalog = root / 'catalog.sqlite'
    if catalog.stat().st_size > MAX_CATALOG_BYTES:
        raise ValueError('History catalog exceeds 64MiB')
    with sqlite3.connect(catalog.as_uri() + '?mode=ro', uri=True) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('History catalog is corrupt')
        count = db.execute('SELECT count(*) FROM docs').fetchone()[0]
        for ref, name, expected in db.execute('SELECT ref,path,hash FROM files'):
            if files.get(name) != expected:
                raise ValueError('History catalog source is not bound by its manifest: ' + ref)
    if count > MAX_RECORDS:
        raise ValueError('History record count exceeds 10000; preserve a smaller complete research unit')
    return {'stage_id': stage, 'path': str(root), 'manifest_sha256': sha(manifest_path),
            'records': count, 'catalog_bytes': catalog.stat().st_size, 'bytes': size}


def validate_histories(paths, mode):
    if mode not in ('none', 'manual', 'recent', 'episode'):
        raise ValueError('experience_mode must be none, manual, recent or episode')
    if len(paths) > MAX_ARCHIVES:
        raise ValueError('At most eight explicit history archives are supported')
    descriptors = [inspect_history(p) for p in paths]
    if len({d['stage_id'] for d in descriptors}) != len(descriptors):
        raise ValueError('History stage IDs must be unique')
    if sum(d['records'] for d in descriptors) > MAX_RECORDS or sum(d['catalog_bytes'] for d in descriptors) > MAX_CATALOG_BYTES:
        raise ValueError('Combined history exceeds the bounded record/catalog capacity')
    if mode != 'none' and not descriptors:
        raise ValueError('Automatic experience requires explicitly received history')
    if mode == 'none' and descriptors:
        raise ValueError('none is a genuine no-history condition; use manual for explicit archive search')
    return descriptors


def receive_histories(root, descriptors):
    received = []
    for descriptor in descriptors:
        target = root / 'history' / descriptor['stage_id']
        target.mkdir(parents=True, exist_ok=False)
        source = Path(descriptor['path'])
        manifest = json.loads((source / 'manifest.json').read_text())
        # Copy only manifest-listed sources; never adjacent private files.
        for name in [*manifest['files_sha256'], 'manifest.json']:
            dest = target / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(regular(source, name), dest)
        copied = inspect_history(target)
        if copied['manifest_sha256'] != descriptor['manifest_sha256']:
            raise ValueError('History changed during receipt')
        received.append(copied)
    return received


def export_history(project, destination, stage_id):
    from .service import open_project
    if not STAGE.fullmatch(stage_id):
        raise ValueError('stage_id must be 1–80 letters, digits, underscores or hyphens')
    dest = Path(destination).expanduser().absolute()
    source = Path(project).expanduser().resolve()
    if dest.exists() or dest.resolve().is_relative_to(source) or source.is_relative_to(dest.resolve()):
        raise ValueError('History destination must be new and outside its source project')
    with ExitStack() as stack:
        for path in [source/'service.lock', source/'research_run.lock', source/'researcher/private/runtime.lock',
                     *source.glob('reviews/*/critic/private/runtime.lock')]:
            handle = stack.enter_context(path.open('a'))
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Pending('Stop and drain the source before history export') from error
        root, cfg, ws, backend = open_project(source)
        stack.callback(ws.close)
        for private in [ws.private, *source.glob('reviews/*/critic/private')]:
            for name in ('checkpoint.json', 'transport.json'):
                file = private/name
                state = json.loads(file.read_text()) if file.exists() else {}
                if any(state.get(k) for k in ('pending', 'inflight', 'delivery')):
                    raise Pending('Source has undrained paid work; history was not exported')
        if ws.db.execute("SELECT 1 FROM operations WHERE status!='completed' LIMIT 1").fetchone():
            raise Pending('Source has a prepared tool operation')
        count = sum(ws.db.execute('SELECT count(*) FROM '+table).fetchone()[0] for table in ('records','events'))
        if count > MAX_RECORDS:
            raise ValueError('Export exceeds 10000 scientific/action records; select a bounded research unit')
        file_names = [name for (name,) in ws.db.execute('SELECT path FROM files')]
        if len(file_names) > MAX_FILES or sum(regular(ws.root,name).stat().st_size for name in file_names) > MAX_BYTES:
            raise ValueError('History source file count/bytes exceed the declared export bound')
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.history-', dir=dest.parent) as folder:
            staged = Path(folder)/'projection'
            ws.db.execute('BEGIN')
            try:
                export_stage(ws, staged)
            finally:
                ws.db.rollback()
            manifest = json.loads((staged/'manifest.json').read_text())
            manifest.update(stage_id=stage_id, exported_at=now(), source_identity=cfg['source_identity'],
                            source_stage=cfg['active_stage'], historical_exposure='already_seen')
            write_json(staged/'manifest.json', manifest)
            inspect_history(staged)
            if dest.exists():
                raise ValueError('History destination appeared during export')
            staged.rename(dest)
    return inspect_history(dest)
