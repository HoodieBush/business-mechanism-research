"""Exact-scope operating checks derived from the joint-ledger replay."""

from dataclasses import asdict, dataclass
from fractions import Fraction


@dataclass(frozen=True)
class Scope:
    site: str
    owner: str
    window: str
    reference: str
    action: str


@dataclass(frozen=True)
class Receipt:
    ref: str
    scope: Scope
    ledger: str
    measurements: dict[str, Fraction]
    active: bool = True


def classify(states):
    if 'not_met' in states:
        return 'not_met'
    if 'conflicted' in states:
        return 'conflicted'
    return 'met' if all(state == 'met' for state in states) else 'missing'


def inspect_evidence(scope, ledgers, requirements, receipts):
    if not requirements or not ledgers or len(set(ledgers)) != len(ledgers):
        raise ValueError('Provide distinct comparison accounts and outcome criteria.')
    selected = {ledger: [] for ledger in ledgers}
    excluded = {}
    if len({row.ref for row in receipts}) != len(receipts):
        raise ValueError('A source occurrence can only enter one account.')
    for receipt in receipts:
        issues = [name for name in Scope.__dataclass_fields__
                  if getattr(receipt.scope, name) != getattr(scope, name)]
        if receipt.ledger not in selected:
            issues.append('ledger')
        if not receipt.active:
            issues.append('withdrawn')
        if issues:
            excluded[receipt.ref] = issues
        else:
            selected[receipt.ledger].append(receipt)

    findings = {}
    for ledger, accepted in selected.items():
        details = {}
        for criterion, (limit, strict) in requirements.items():
            observations = {receipt.ref: receipt.measurements[criterion]
                            for receipt in accepted if criterion in receipt.measurements}
            values = set(observations.values())
            if not values:
                status = 'missing'
            elif len(values) > 1:
                status = 'conflicted'
            else:
                value, = values
                meets_threshold = value > limit if strict else value >= limit
                status = 'met' if meets_threshold else 'not_met'
            details[criterion] = {'status': status, 'originals': {key:str(v) for key,v in observations.items()}}
        findings[ledger] = {'criteria': details,
                            'status': classify([metric['status'] for metric in details.values()]),
                            'single_original_covers_all': any(set(requirements) <= set(r.measurements) for r in accepted)}

    states = {row['status'] for row in findings.values()}
    status = next(iter(states)) if len(states) == 1 else 'accounts_disagree'
    if states <= {'met', 'missing'} and 'missing' in states:
        status = 'missing'
    return {'scope': asdict(scope), 'ledgers': findings, 'across_ledgers_status': status,
            'excluded': excluded, 'field_execution_authority': False}
