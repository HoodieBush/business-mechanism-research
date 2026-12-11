"""Add explicit local graph and case operations to the SDK CLI."""

from pathlib import Path

from .kernel import require, strict_json
from .workspace import apply, initialize, view, view_case


def add_parser(commands):
    workbench = commands.add_parser('workbench', help='Manage a local research graph and operating evidence cases.')
    workbench.add_argument('workspace', type=Path)
    operations = workbench.add_subparsers(dest='workbench_action', required=True)
    init = operations.add_parser('init')
    init.add_argument('--config', type=Path, required=True)
    change = operations.add_parser('apply')
    change.add_argument('--operations', type=Path, required=True)
    change.add_argument('--expected-sequence', type=int, required=True)
    show = operations.add_parser('view')
    show.add_argument('--actor', required=True)
    show.add_argument('--after')
    show.add_argument('--limit', type=int, default=12)
    docket = operations.add_parser('case')
    docket.add_argument('id')
    docket.add_argument('--actor', required=True)


def read_input(path):
    with path.open('rb') as file:
        raw = file.read(4 * 1024**2 + 1)
    require(len(raw) <= 4 * 1024**2, 'Input must be at most 4 MiB')
    return strict_json(raw)


def dispatch(args):
    if args.workbench_action == 'init':
        config = read_input(args.config)
        require(isinstance(config, dict) and {'actors','limits'} <= set(config), 'Expected a workspace configuration')
        try:
            return initialize(args.workspace, config)
        except (KeyError, TypeError) as error:
            raise ValueError(f'Invalid configuration: {error}') from error
    if args.workbench_action == 'apply':
        return apply(args.workspace, read_input(args.operations), expected_sequence=args.expected_sequence)
    if args.workbench_action == 'case':
        return view_case(args.workspace, args.actor, args.id)
    return view(args.workspace, args.actor, after=args.after, limit=args.limit)
