#!/usr/bin/env python3
"""Generate a coverage inventory from scenario container profiles."""
import json
import os
import re
import subprocess
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COVERAGE = ROOT / 'packaged-lambdas' / 'coverage'


def run(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def sources():
    roots = [ROOT / 'src/include']
    for module in sorted((ROOT / 'modules').glob('*')):
        roots.extend([module / 'include', module / 'lambdas'])
    for root in roots:
        if root.is_dir():
            yield from (p for p in root.rglob('*') if p.suffix in {'.h', '.hpp', '.cc', '.cpp', '.cxx'} and '.lambda-build' not in p.parts)


def templates(path):
    text = path.read_text(encoding='utf-8')
    pattern = r'\btemplate\s*<[^;{}]*?>\s*(?!class\b|struct\b|using\b)([^;{}]*?)\{'
    for match in re.finditer(pattern, text, re.S):
        signature = match.group(1)
        name = re.search(r'([A-Za-z_]\w*)\s*\(', signature)
        if name:
            yield name.group(1), text.count('\n', 0, match.start()) + 1


def main():
    if os.environ.get('LAMBDACORD_COVERAGE_INSIDE') != '1':
        image = os.environ.get('LAMBDA_BUILDER_IMAGE', 'lambdacord-lambda-builder:' + os.environ.get('LAMBDA_ARCH', 'arm64'))
        command = ['docker', 'run', '--rm']
        if os.environ.get('LAMBDACORD_SCENARIO_PID'):
            for label in ('PID', 'HOST', 'START'):
                command += ['--label', 'lambdacord.scenario.' + label.lower() + '=' + os.environ['LAMBDACORD_SCENARIO_' + label]]
        command += ['--platform', os.environ.get('DISCORD_TEST_PLATFORM', 'linux/arm64'),
                    '-e', 'LAMBDACORD_COVERAGE_INSIDE=1',
                    '-e', 'LAMBDACORD_COVERAGE_MODULES=' + os.environ.get('LAMBDACORD_COVERAGE_MODULES', 'null'),
                    '-e', 'LAMBDACORD_COVERAGE_FULL=' + os.environ.get('LAMBDACORD_COVERAGE_FULL', ''), '-v', f'{ROOT}:/workspace', image,
                    'python3', '/workspace/scripts/coverage-report.py']
        return subprocess.run(command).returncode
    profiles = sorted(COVERAGE.glob('*.profraw'))
    started = sorted((COVERAGE / 'started').glob('*.zip'))
    if not profiles or not started:
        raise RuntimeError('No scenario profiles or started binaries were recorded')
    report = COVERAGE / 'report'
    report.mkdir(parents=True, exist_ok=True)
    binaries = []
    for marker in started:
        target = report / marker.stem
        target.mkdir(exist_ok=True)
        with zipfile.ZipFile(COVERAGE / marker.name) as package:
            package.extract('bootstrap', target)
        binaries.append(target / 'bootstrap')
    profdata = report / 'coverage.profdata'
    run(['llvm-profdata-20', 'merge', '-sparse', *map(str, profiles), '-o', str(profdata)])
    functions = defaultdict(int)
    for binary in binaries:
        exported = json.loads(run(['llvm-cov-20', 'export', str(binary), '-instr-profile', str(profdata)],
                                  capture_output=True, text=True).stdout)
        for unit in exported['data']:
            for function in unit.get('functions', []):
                filenames = function['filenames']
                regions = function.get('regions', [])
                if not regions:
                    continue
                region = regions[0]
                file = Path(filenames[region[5]])
                try:
                    relative = file.relative_to(ROOT)
                except ValueError:
                    continue
                parts = relative.parts
                if not (parts[:2] == ('src', 'include') or len(parts) >= 3 and parts[0] == 'modules' and parts[2] in {'include', 'lambdas'}):
                    continue
                functions[(str(relative), region[0], function['name'])] += function['count']
    names = sorted({name for _, _, name in functions})
    symbols = [name.rsplit(':', 1)[-1] for name in names]
    demangled = run(['llvm-cxxfilt-20', *symbols], capture_output=True, text=True).stdout.splitlines() if names else []
    displays = dict(zip(names, demangled))
    allowlist = json.loads((ROOT / 'tests/scenarios/coverage-allowlist.json').read_text())
    for path in sorted((ROOT / 'modules').glob('*/tests/scenarios/coverage-allowlist.json')):
        allowlist |= {f'modules/{path.parents[2].name}/{key}': reason for key, reason in json.loads(path.read_text()).items()}
    if not isinstance(allowlist, dict) or any(not isinstance(key, str) or not isinstance(reason, str)
                                               or not re.fullmatch(r'[^.!?]+[.!?]', reason.strip())
                                               for key, reason in allowlist.items()):
        raise ValueError('coverage allowlist must map function keys to one-sentence reasons')
    combined = defaultdict(int)
    locations = {}
    for (path, line, name), count in functions.items():
        key = (path, displays[name])
        combined[key] += count
        locations[key] = min(line, locations.get(key, line))
    zero_all = [(path, locations[(path, name)], name) for (path, name), count in combined.items() if count == 0]
    modules = json.loads(os.environ.get('LAMBDACORD_COVERAGE_MODULES', 'null'))
    if modules is not None:
        allowlist = {key: reason for key, reason in allowlist.items()
                     if not key.startswith('modules/') or key.split('/')[1] in modules}
    matched = {f'{path}:{name}' for path, _, name in zero_all}
    measured = {f'{path}:{name}' for path, name in combined}
    # A subset run judges only functions its started binaries contain; a full run also catches removed functions.
    full = os.environ.get('LAMBDACORD_COVERAGE_FULL') == '1'
    stale = {key for key in allowlist if key not in matched and (full or key in measured)}
    for key in sorted(stale):
        print(f'Stale coverage allowlist entry: {key}', file=sys.stderr)
    zero = [(path, line, name) for path, line, name in zero_all if f'{path}:{name}' not in allowlist]
    template_names = '\n'.join(demangled)
    never = [(str(path.relative_to(ROOT)), line, name) for path in sources() for name, line in templates(path)
             if not re.search(r'\b' + re.escape(name) + r'\s*(?:<|\()', template_names)]
    counts = defaultdict(lambda: [0, 0, 0])
    for (path, _, _), count in functions.items():
        repo = path.split('/')[1] if path.startswith('modules/') else 'root'
        counts[repo][0] += 1
        counts[repo][1] += count == 0
    for path, _, _ in never:
        repo = path.split('/')[1] if path.startswith('modules/') else 'root'
        counts[repo][2] += 1
    lines = ['# Coverage inventory', '', '| Repository | Functions | Zero-hit | Never instantiated |', '|---|---:|---:|---:|']
    for repo, values in sorted(counts.items()):
        lines.append(f'| {repo} | {values[0]} | {values[1]} | {values[2]} |')
    for heading, entries in [('Zero-hit functions', zero), ('Never instantiated', never)]:
        lines += ['', f'## {heading}', '']
        lines += [f'- `{path}:{line}` — `{name}`' for path, line, name in sorted(entries)] or ['None.']
    (report / 'zero-hit.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines[:5 + len(counts)]))
    return int(bool(zero or stale))


if __name__ == '__main__':
    sys.exit(main())
