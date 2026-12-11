"""Explicit additional inference windows without erasing historical charges."""
import json
from pathlib import Path
from experiments.insight_research.common import Pending, digest, encoded, now
from experiments.insight_research.paired_v01.budget import StudyBudget
from token_budget import reservation_bound


class CapacityBudget(StudyBudget):
    def ceilings(self, db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='release_capacity_grants'").fetchone():
            row = db.execute('SELECT body FROM release_capacity_grants ORDER BY rowid DESC LIMIT 1').fetchone()
            if row:
                grant = json.loads(row[0])
                return grant['token_ceiling'], grant['request_ceiling']
        return self.identity['token_allowance'], self.identity['max_http_attempts']

    def snapshot(self):
        value = super().snapshot()
        with self.connect() as db:
            tokens, requests = self.ceilings(db)
        value['remaining_tokens'] = max(0, tokens-value['accounted_tokens'])
        value['remaining_http_attempts'] = max(0, requests-value['http_attempts'])
        return value

    def reserve(self, key, role, payload):
        amount = reservation_bound(payload)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM attempts WHERE key=?', (key,)).fetchone():
                raise Pending('study attempt already exists without its role delivery; inspect original, never resend')
            used, count = db.execute('SELECT coalesce(sum(coalesce(actual,bound)),0),count(*) FROM attempts').fetchone()
            tokens, requests = self.ceilings(db)
            if db.execute("SELECT 1 FROM flags WHERE key='halted'").fetchone():
                raise Pending('shared study budget halted')
            if used+amount > tokens or count >= requests:
                raise Pending('shared all-role study allocation cannot admit this request')
            db.execute('INSERT INTO attempts VALUES (?,?,?,NULL,?,?)', (key,role,amount,digest(payload),'in_flight'))
        return amount

    def role_request_ceiling(self):
        with self.connect() as db:
            return self.ceilings(db)[1]


def authorize_capacity(path, *, tokens, requests, event_id, reason):
    """Operator-only finite grant. Adds no agent tool and sends no HTTP call."""
    import fcntl
    from .service import open_project
    from experiments.insight_research.common import write_json
    if any(type(x) is not int or x<=0 for x in (tokens,requests)) or not event_id or not reason.strip():
        raise ValueError('Explicit finite positive tokens, requests, event_id and reason required')
    root=Path(path).resolve()
    with (root/'service.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        _,_,ws,backend=open_project(root)
        try:
            for private in [root/'researcher/private',*root.glob('reviews/*/critic/private')]:
                cp=private/'checkpoint.json';transport=private/'transport.json'
                if cp.exists() and json.loads(cp.read_text()).get('pending'):
                    raise ValueError('capacity_grant_requires_drained_paid_tools')
                state=json.loads(transport.read_text()) if transport.exists() else {}
                if state.get('inflight') or state.get('delivery'):
                    raise ValueError('capacity_grant_requires_drained_paid_delivery')
            with backend.budget.connect() as db:
                db.executescript('''
                  CREATE TABLE IF NOT EXISTS release_capacity_grants(event TEXT PRIMARY KEY,body TEXT NOT NULL);
                  CREATE TRIGGER IF NOT EXISTS immutable_capacity_update BEFORE UPDATE ON release_capacity_grants BEGIN SELECT RAISE(ABORT,'immutable grant'); END;
                  CREATE TRIGGER IF NOT EXISTS immutable_capacity_delete BEFORE DELETE ON release_capacity_grants BEGIN SELECT RAISE(ABORT,'immutable grant'); END;
                ''')
                db.execute('BEGIN IMMEDIATE')
                prior=db.execute('SELECT body FROM release_capacity_grants WHERE event=?',(event_id,)).fetchone()
                if prior:
                    receipt=json.loads(prior[0])
                    if (receipt['tokens'],receipt['requests'],receipt['reason'])!=(tokens,requests,reason):
                        raise ValueError('capacity_grant_event_conflict')
                    return receipt
                if db.execute("SELECT 1 FROM flags WHERE key='halted'").fetchone():
                    raise ValueError('capacity_grant_cannot_clear_accounting_halt')
                old_tokens,old_requests=backend.budget.ceilings(db)
                used,count=db.execute('SELECT coalesce(sum(coalesce(actual,bound)),0),count(*) FROM attempts').fetchone()
                receipt={'event_id':event_id,'tokens':tokens,'requests':requests,'reason':reason,'at':now(),
                         'inherited_accounted_tokens':used,'inherited_http_attempts':count,
                         'previous_token_ceiling':old_tokens,'previous_request_ceiling':old_requests,
                         'token_ceiling':used+tokens,'request_ceiling':count+requests,
                         'previous_unused_capacity_not_added':True,'historical_rows_reset':False}
                db.execute('INSERT INTO release_capacity_grants VALUES (?,?)',(event_id,encoded(receipt)))
            write_json(root/'capacity_authorization.json',receipt)
            return receipt
        finally:
            ws.close()
