#!/usr/bin/env python3
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / 'scripts/static'
DIAGNOSTIC = re.compile(r'^(/workspace/[^:]+):(\d+):(\d+): (?:error|warning|style|performance|portability|information): .* \[([^\]]+)\]', re.MULTILINE)


def baseline_files():
    """Return the root baseline and one for each installed module, with the path prefix of their entries."""
    return [(STATIC / 'baseline.json', '')] + [
        (path / 'static-baseline.json', f'modules/{path.name}/') for path in sorted((ROOT / 'modules').glob('*')) if path.is_dir()]


def read_baseline():
    return [entry | {'file': prefix + entry['file']} for path, prefix in baseline_files() if path.exists()
            for entry in json.loads(path.read_text())]


def write_baseline(entries):
    for path, prefix in reversed(baseline_files()):
        own = [entry | {'file': entry['file'][len(prefix):]} for entry in entries if entry['file'].startswith(prefix)]
        entries = [entry for entry in entries if not entry['file'].startswith(prefix)]
        if own or path.exists():
            path.write_text(json.dumps(own, indent=2) + '\n')


def run(command):
    print('Running ' + command[0], flush=True)
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(result.stdout, end='', flush=True)
    return result.returncode, result.stdout


def main():
    if sys.argv[1:] in (['--write-baseline'], ['--check-baseline'], ['--check-baseline', '--root-only'], ['--check-baseline', '--partial']):
        reports = sorted((ROOT / 'packaged-lambdas/analysis').glob('*.json'))
        if not reports:
            print('No analysis reports found; run all static checks first.', file=sys.stderr)
            return 1
        findings = {tuple(finding) for report in reports for finding in json.loads(report.read_text())}
        counts = collections.Counter((path, check) for path, check, _, _ in findings)
        entries = [{'file': path, 'check': check, 'count': count}
                   for (path, check), count in sorted(counts.items())]
        if sys.argv[1] == '--write-baseline':
            write_baseline(entries)
            return 0
        baseline = read_baseline()
        if '--root-only' in sys.argv[1:] or '--partial' in sys.argv[1:]:
            print('Skipping baseline tightening: not all installed modules were analysed.')
            return 0
        stale = [(entry, counts.get((entry['file'], entry['check']), 0)) for entry in baseline
                 if counts.get((entry['file'], entry['check']), 0) < entry['count']]
        for entry, count in stale:
            print(f"{entry['file']}: {entry['check']}: {count} findings, baseline {entry['count']}", file=sys.stderr)
        return int(bool(stale))
    build, package, source_dir, *sources = sys.argv[1:]
    include = ['-I', source_dir, '-I', '/workspace/src/include']
    include += [argument for path in sorted((ROOT / 'modules').glob('*/include')) if path.is_dir()
                for argument in ('-I', str(path))]
    if (Path(source_dir) / 'include').is_dir():
        include += ['-I', str(Path(source_dir) / 'include')]
    commands = [
        ['python3', str(STATIC / 'project-checks.py'), '-p', build, *sources],
        ['clang-tidy-20', '-p', build, *sources],
        ['clang-check-20', '-p', build, *sources],
        ['cppcheck', '--std=c++17', '--language=c++', '--inline-suppr',
         '--enable=warning,style,performance,portability,information', '--inconclusive',
         '--error-exitcode=1', '--suppress=missingIncludeSystem',
         '--template={file}:{line}:{column}: {severity}: {message} [{id}]', *include, *sources],
    ]
    findings = set()
    failed = False
    for index, command in enumerate(commands):
        status, output = run(command)
        matches = list(DIAGNOSTIC.finditer(output))
        if index in (0, 2):
            failed |= status != 0
            continue
        if status not in (0, 1) or (status and not matches) or 'Error while processing' in output:
            failed = True
        for match in matches:
            path, row, column, name = match.groups()
            path = str(Path(path).resolve().relative_to(ROOT))
            name = name.split(',')[0]
            findings.add((path, name, int(row), int(column)))
            if (index == 1 and name.startswith('clang-analyzer-')) or (index == 3 and (name.startswith('internal') or name == 'syntaxError')):
                failed = True
    report = ROOT / 'packaged-lambdas/analysis' / f'{package}.json'
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(sorted(findings), indent=2) + '\n')
    allowed = {(entry['file'], entry['check']): entry['count'] for entry in read_baseline()}
    counts = collections.Counter((path, check) for path, check, _, _ in findings)
    for (path, check), count in sorted(counts.items()):
        if count > allowed.get((path, check), 0):
            print(f'{path}: {check}: {count} findings, baseline {allowed.get((path, check), 0)}', file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
