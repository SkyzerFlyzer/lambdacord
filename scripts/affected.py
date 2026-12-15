#!/usr/bin/env python3
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts/lib'), str(ROOT / 'tests/scenarios')]
from lib.scenario import Catalog
from lib.worker import scenario_functions
from ci_archive import shipped


def git(repo, *args, check=True):
    result = subprocess.run(['git', '-C', str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and result.returncode:
        raise RuntimeError(result.stderr.decode().strip())
    return result


def changes(repo, base, staged, is_root):
    """Return changed paths that remote CI would also see, without rename pairing so both sides compare path sets."""
    commands = [['diff', '--name-only', '--no-renames', '-z', f'{base}...HEAD']] if base else []
    if staged:
        commands.append(['diff', '--cached', '--name-only', '--no-renames', '-z'])
    paths = {item.decode() for command in commands for item in git(repo, *command).stdout.split(b'\0') if item}
    if not staged:
        raw = git(repo, 'status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all').stdout.split(b'\0')
        paths.update(item[3:].decode() for item in raw if item)
    return {path for path in paths if shipped(Path(path), is_root)}


def module_ref(repo, base):
    if git(repo, 'rev-parse', '--verify', f'{base}^{{commit}}', check=False).returncode == 0:
        return base
    for branch in ('main', 'origin/main'):
        result = git(repo, 'merge-base', 'HEAD', branch, check=False)
        if result.returncode == 0:
            return result.stdout.decode().strip()
    raise RuntimeError(f'no {base} or main branch in {repo}')


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--base')
    group.add_argument('--staged', action='store_true')
    group.add_argument('--all', action='store_true')
    parser.add_argument('--module-base', action='append', default=[])
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--root-only', action='store_true')
    parser.add_argument('--module-path', action='append')
    args = parser.parse_args()
    overrides = dict(item.split('=', 1) for item in args.module_base)
    changed = changes(ROOT, args.base, args.staged, True) if not args.all else set()
    repos = [] if args.root_only else sorted(p for p in (ROOT / 'modules').glob('*') if (p / '.git').exists())
    if args.module_path:
        from discord_modules import discover_modules
        selected = {item['dir'] for item in discover_modules(ROOT, args.module_path)}
        repos = [repo for repo in repos if repo.resolve() in selected]
    for repo in repos if not args.all else []:
        name = repo.name
        base = overrides.get(name) or (module_ref(repo, args.base) if args.base else None)
        changed.update(f'modules/{name}/{path}' for path in changes(repo, base, args.staged, False))
    catalog = Catalog(args.module_path, root_only=args.root_only)
    referenced = set().union(*(scenario_functions(catalog, [scenario]) for scenario in catalog.scenarios))
    targets = {name: path.relative_to(ROOT).as_posix() for name, path in catalog.lambdas.items()
               if '/tests/local/discord/fixtures/' not in str(path) or name in referenced}
    selected = {key: {} for key in ('lambdas', 'scenarios', 'analysis', 'fuzz')}
    def add(kind, name, reason):
        selected[kind].setdefault(name, set()).add(reason)
    if args.all:
        for name in targets:
            for kind in ('lambdas', 'analysis', 'fuzz'):
                add(kind, name, 'no base commit available')
        for scenario in catalog.scenarios:
            add('scenarios', scenario.name, 'no base commit available')
    for path in sorted(changed):
        builder = path.startswith(('docker/lambda-builder/', 'scripts/build-lambda', 'scripts/build-all-lambdas.sh', 'scripts/lib/build-key.py', 'scripts/lib/write-lambda-deps.py'))
        analysis_config = path == '.clang-tidy' or path.startswith(('scripts/static/', 'scripts/pre-commit-static-checks.sh')) or path.endswith('/static-baseline.json')
        harness = path.startswith(('tests/scenarios/lib/', 'tests/scenarios/run.py', 'tests/scenarios/harness_test.py', 'scripts/lib/discord_modules.py'))
        scenario_config = Path(path).name in ('env.json', 'tables.json', 'game.json', 'families.json', 'mocks.json') and '/tests/scenarios/' in '/' + path
        config = Path(path).name in ('module.manifest.json', 'discord.commands.json', 'errors.json')
        terraform = path.endswith('.tf') or '/terraform/' in '/' + path
        if terraform or config or builder:
            add('analysis', 'lint', path)
        if config or builder:
            add('analysis', 'tooling', path)
        affected_here = set()
        for name, directory in targets.items():
            dep = ROOT / 'packaged-lambdas/deps' / f'{name}.json'
            deps = set(json.loads(dep.read_text())) if dep.exists() else set()
            source = path == directory or path.startswith(directory + '/')
            shared = path.startswith(('src/', 'modules/')) and Path(path).suffix in ('.h', '.hpp', '.cpp')
            if builder or source or path in deps or (shared and not dep.exists()):
                affected_here.add(name)
                for kind in ('lambdas', 'analysis', 'fuzz'):
                    add(kind, name, path)
            if analysis_config:
                add('analysis', name, path)
        for scenario in catalog.scenarios:
            names = scenario_functions(catalog, [scenario])
            if (builder or harness or (path == 'scripts/new-lambda.py' and scenario.name == 'root/framework/scaffold') or scenario_config or scenario.path.relative_to(ROOT).as_posix() == path
                or any((scenario.path.parent / f).resolve() == ROOT / path for f in re.findall(r'\{\{fixture:([^{}]+)\}\}', scenario.path.read_text()))
                or (config and names & {'discord-interactions', 'discord-application-command-handler', 'discord-message-component-handler', 'discord-modal-handler', 'discord-autocomplete-handler'})
                or names & affected_here):
                add('scenarios', scenario.name, path)
    output = {kind: {name: sorted(reasons) for name, reasons in sorted(entries.items())} for kind, entries in selected.items()}
    if args.json:
        print(json.dumps(output, indent=2))
    else:
        for kind, entries in output.items():
            print(f'{kind}:')
            for name, reasons in entries.items():
                print(f'  {name}: {", ".join(reasons)}')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        print(f'affected: {exc}', file=sys.stderr)
        sys.exit(1)
