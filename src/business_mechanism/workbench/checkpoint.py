"""Controller-private append-only checkpoints with exact graph reconstruction.

The journal is the commit authority; HEAD is a derived convenience pointer.
This component never retries a model request or certifies scientific content.
"""
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict
import fcntl
import gzip
import json
import os
from pathlib import Path
import tempfile
import time

from .graph import Actor, Ref, ResearchGraph, canonical, digest, require
from .kernel import strict_json


def checkpoint_file(root, sequence):
    plain = Path(root)/f'checkpoint-{sequence:06d}.json'
    compressed = plain.with_suffix('.json.gz')
    choices = [p for p in (plain, compressed) if p.exists() or p.is_symlink()]
    require(len(choices) == 1 and choices[0].is_file() and not choices[0].is_symlink(),
            'One original checkpoint file required')
    return choices[0]


def read_checkpoint_file(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), 'Original checkpoint file required')
    if path.suffix == '.gz':
        with gzip.open(path, 'rb') as stream:
            return strict_json(stream.read())
    return strict_json(path.read_bytes())


def graph_state(graph, *, epoch):
    snap=graph.snapshot()
    # Execution state belongs to the durable controller; it does not imply the
    # previous Python process is still alive after reconstruction.
    for task in snap['activities'].values():
        task['deadline_epoch']=None if task['deadline'] is None else epoch+(task['deadline']-graph._clock())
    snap.update(actors=[asdict(a) for a in graph._actors.values()],
        common=[r.json() for r in graph._common],
        shared=[{'ref':Ref(key,version).json(),'actors':sorted(actors)} for (key,version),actors in graph._shared.items()],
        seen={actor:[r.json() for r in refs] for actor,refs in graph._seen.items()},
        superseded=[r.json() for r in graph._superseded])
    return snap


def restore_graph(state, *, epoch, clock=time.monotonic):
    g=ResearchGraph([Actor(**a) for a in state['actors']],state['budget']['limits'],
                    communication=state['communication'],clock=clock)
    events=deepcopy(state['events']);previous=None
    for n,event in enumerate(events,1):
        raw={k:v for k,v in event.items() if k!='hash'}
        require(raw['sequence']==n and raw['previous']==previous and digest(raw)==event['hash'],
                'Research event chain changed')
        previous=event['hash']
    g._events=events;g._objects=deepcopy(state['objects']);g._tasks=deepcopy(state['activities'])
    g._spent=deepcopy(state['budget']['spent']);g._initial=deepcopy(state['initial_commitments'])
    g._metadata={Ref(**m['ref']):{k:deepcopy(v) for k,v in m.items() if k!='ref'} for m in state['graph_metadata']}
    g._edges=deepcopy(state['relations']);g._common={Ref(**r) for r in state['common']}
    g._shared={(item['ref']['id'],item['ref']['version']):set(item['actors']) for item in state['shared']}
    g._seen=defaultdict(set,{a:{Ref(**r) for r in refs} for a,refs in state['seen'].items()})
    g._frontiers={a:tuple(Ref(**r) for r in refs) for a,refs in state['frontiers'].items()}
    g._invalid={Ref(**item['ref']):item['reason'] for item in state['invalid']}
    g._superseded={Ref(**r) for r in state['superseded']}
    g._review={Ref(**item['ref']):{k:deepcopy(v) for k,v in item.items() if k!='ref'} for item in state['review_required']}
    for task in g._tasks.values():
        deadline=task.pop('deadline_epoch')
        task['deadline']=None if deadline is None else clock()+(deadline-epoch)
    refs={Ref(key,item['version']) for key,versions in g._objects.items() for item in versions}
    require(refs==set(g._metadata),'Every restored record needs its actual scope/states')
    require(all(0<=g._spent[k]<=g._limits[k] for k in g._limits),'Invalid restored spend')
    require(g.snapshot()['budget']['reserved']==state['budget']['reserved'],'Restored reservations changed')
    return g


class Checkpoints:
    def __init__(self,root,definition,*,resume=False,epoch=time.time):
        self.root=Path(root).resolve();self.epoch=epoch;self.definition=deepcopy(definition)
        self.definition_hash = digest(definition)
        cohort = definition.get('config', {}).get('evaluation_cohort') or {}
        encoding = cohort.get('checkpoint_encoding', 'json')
        require(encoding in {'json', 'gzip'}, 'Choose a supported original checkpoint encoding')
        self.extension = '.json.gz' if encoding == 'gzip' else '.json'
        if resume:require(self.root.is_dir(),'Cannot restore a missing controller')
        else:self.root.mkdir(parents=True,exist_ok=False,mode=0o700)
        self._owner=(self.root/'owner.lock').open('a+b')
        try:
            fcntl.flock(self._owner.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            self._owner.close();raise ValueError('Another controller owns this journal') from None
        self.sequence=0;self.head=None;self.latest=None
        try:
            path=self.root/'definition.json'
            if resume:
                require(strict_json(path.read_bytes())==definition,'Resume cannot change source, protocol or resources')
            else:self._publish(path,canonical(definition).encode())
            for n,path in enumerate(sorted(self.root.glob('checkpoint-*.json*')),1):
                require(path.name==f'checkpoint-{n:06d}{self.extension}' and not path.is_symlink(),
                        'Journal gap, different encoding or substituted checkpoint')
                item=read_checkpoint_file(path);body={k:v for k,v in item.items() if k!='hash'}
                require(item['sequence']==n and item['previous']==self.head and item['definition']==self.definition_hash
                        and item['hash']==digest(body),'Checkpoint chain/content changed')
                self.sequence=n;self.head=item['hash'];self.latest=item
            if self.latest:
                require(epoch()>=self.latest['epoch'],'Clock moved backwards; retain state instead of extending a deadline')
                # A durable complete journal entry survives a crash before the
                # derived HEAD was refreshed. Never roll it back to an old HEAD.
                self._head_view()
        except Exception:
            self.close();raise

    def _publish(self,path,raw):
        with tempfile.NamedTemporaryFile(dir=self.root,prefix='.pending-',delete=False) as stream:
            temporary=Path(stream.name)
            try:
                if path.suffix == '.gz':
                    with gzip.GzipFile(fileobj=stream, mode='wb', compresslevel=1, mtime=0, filename='') as encoded:
                        encoded.write(raw)
                else:
                    stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        try:
            os.link(temporary,path)  # Atomic, exclusive commit; never replace history.
            directory=os.open(self.root,os.O_RDONLY)
            try:os.fsync(directory)
            finally:os.close(directory)
        finally:temporary.unlink(missing_ok=True)

    def _head_view(self):
        raw=canonical({'sequence':self.sequence,'hash':self.head}).encode()
        with tempfile.NamedTemporaryFile(dir=self.root,prefix='.head-',delete=False) as stream:
            temporary=Path(stream.name);stream.write(raw);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,self.root/'HEAD.json')

    def save(self,graph,**controller_state):
        require(not self._owner.closed,'Controller journal is closed')
        now=self.epoch()
        require(not self.latest or now>=self.latest['epoch'],'Clock moved backwards')
        body={'sequence':self.sequence+1,'previous':self.head,'definition':self.definition_hash,'epoch':now,
              'graph':graph_state(graph,epoch=now),'controller':deepcopy(controller_state),
              'scientific_certification':False}
        item={**body,'hash':digest(body)}
        self._publish(self.root/f'checkpoint-{body["sequence"]:06d}{self.extension}',canonical(item).encode())
        self.sequence=item['sequence'];self.head=item['hash'];self.latest=item;self._head_view()
        return item['hash']

    def restore(self,*,clock=time.monotonic):
        require(self.latest is not None,'No durable research state')
        now=self.epoch();require(now>=self.latest['epoch'],'Clock moved backwards')
        return restore_graph(self.latest['graph'],epoch=now,clock=clock),deepcopy(self.latest['controller'])

    def close(self):
        if not self._owner.closed:
            fcntl.flock(self._owner.fileno(),fcntl.LOCK_UN);self._owner.close()

    def __enter__(self):return self
    def __exit__(self,*args):self.close()
