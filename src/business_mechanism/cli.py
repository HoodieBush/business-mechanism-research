"""business-research: create, run/resume, inspect and cooperatively pause."""
import argparse
import json
from pathlib import Path
from .service import create_project, run_project, project_status, request_pause
from .workbench.cli import add_parser as add_workbench, dispatch as dispatch_workbench


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    create = sub.add_parser('create')
    create.add_argument('project', type=Path); create.add_argument('--question', required=True)
    create.add_argument('--model-config', type=Path, required=True)
    group = create.add_mutually_exclusive_group(required=True)
    group.add_argument('--data', type=Path); group.add_argument('--demo', action='store_true')
    create.add_argument('--tokens', type=int, default=2000000); create.add_argument('--requests', type=int, default=80)
    create.add_argument('--wall-seconds', type=int, default=7200); create.add_argument('--max-stages', type=int, default=2)
    create.add_argument('--discussion',action='store_true',help='Experimental original-text peer dialogue; next-step agreement is not approval.')
    create.add_argument('--history', type=Path, action='append', default=[], help='Explicit lawful history projection; repeated arguments preserve chronological order.')
    create.add_argument('--experience-mode', choices=['none', 'manual', 'recent', 'episode'], default='none', help='none receives no history; manual enables explicit archive search; automatic selectors remain experimental.')
    history = sub.add_parser('history-export', help='Export stopped, drained lawful scientific history; no model calls.')
    history.add_argument('project', type=Path); history.add_argument('output', type=Path)
    history.add_argument('--stage-id', required=True)
    manage = sub.add_parser('manage', help='Link projects, studies, runs and changes in a private append-only registry.')
    manage.add_argument('registry', type=Path)
    operations = manage.add_subparsers(dest='operation', required=True)
    operations.add_parser('init'); operations.add_parser('board'); operations.add_parser('verify')
    register = operations.add_parser('register'); register.add_argument('--spec', type=Path, required=True)
    for operation in ('freeze', 'record'):
        p = operations.add_parser(operation); p.add_argument('entry_id'); p.add_argument('--event-id', required=True)
        p.add_argument('--reason', required=True); p.add_argument('--file', type=Path, action='append', default=[])
        if operation == 'record':
            p.add_argument('--kind', choices=['status','outcome','note','correction'], required=True)
            p.add_argument('--value'); p.add_argument('--dimension')
    run = sub.add_parser('run'); run.add_argument('project', type=Path)
    run.add_argument('--stages', type=int, default=1); run.add_argument('--resume', action='store_true')
    for name in ('status', 'pause', 'report'):
        sub.add_parser(name).add_argument('project', type=Path)
    add_workbench(sub)
    args = parser.parse_args()
    if args.command == 'workbench':
        result = dispatch_workbench(args)
    elif args.command == 'manage':
        from .management import Registry
        registry = Registry.create(args.registry) if args.operation == 'init' else Registry(args.registry)
        if args.operation in ('init', 'board'): result = registry.board()
        elif args.operation == 'register': result = registry.register(json.loads(args.spec.read_text()))
        elif args.operation == 'verify': result = registry.verify()
        else:
            result = registry.record(args.entry_id, args.event_id,
                kind='freeze' if args.operation == 'freeze' else args.kind, reason=args.reason,
                paths=args.file, value=getattr(args, 'value', None), dimension=getattr(args, 'dimension', None))
    elif args.command == 'history-export':
        from .history import export_history
        result = export_history(args.project, args.output, args.stage_id)
    elif args.command == 'create':
        result = create_project(args.project, args.question, json.loads(args.model_config.read_text()),
            data=args.data, demo={'seed': 7349, 'entry_rate': 20, 'completion_probability': .55, 'recording_probability': .97} if args.demo else None,
            limits={'token_allowance': args.tokens, 'max_http_attempts': args.requests}, wall_seconds=args.wall_seconds, max_stages=args.max_stages, discussion=args.discussion,
            histories=args.history, experience_mode=args.experience_mode)
    elif args.command == 'run':
        result = run_project(args.project, stages=args.stages, resume=args.resume)
    elif args.command == 'pause':
        request_pause(args.project); result = {'status': 'pause_requested', 'when': 'after current paid tool batch drains'}
    elif args.command == 'report':
        from .delivery import export_saved_progress
        result = {'status': 'exported', 'path': export_saved_progress(args.project),
                  'scientific_certification': False}
    else:
        result = project_status(args.project)
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 2 if result.get('passed') is False else (3 if result.get('status') == 'pending' else 0)


def entry():
    try:
        return main()
    except (ValueError, RuntimeError, OSError) as error:
        print(json.dumps({'status': 'error', 'error_type': type(error).__name__, 'reason': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(entry())
