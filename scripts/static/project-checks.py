#!/usr/bin/env python3
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCATION = re.compile(r'^(/workspace/(?:src|modules|tests)/[^:]+):(\d+):(\d+): note: "(aws|json|pointer)" binds here$')
MATCHES = re.compile(r'^(\d+) match(?:es)?\.$', re.MULTILINE)
COMPILER_ERROR = re.compile(r'^.*:\d+:\d+: (?:fatal )?error:', re.MULTILINE)


def query(check, source, arguments):
    command = ['clang-query-20', '-f', str(HERE / f'{check}.query'), str(source), *arguments]
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode or 'Error parsing' in result.stdout or COMPILER_ERROR.search(result.stdout) or not MATCHES.search(result.stdout):
        raise RuntimeError(f'{check}: clang-query failed\n{result.stdout}')
    return result.stdout


def verify_fixtures():
    for check in ('aws', 'json', 'pointer'):
        for name, expected in (('bad', True), ('good', False)):
            source = HERE / 'fixtures' / check / f'{name}.cpp'
            output = query(check, source,
                           ['--', '-std=c++17', '-I/opt/lambda-install/include'])
            count = len(re.findall(rf'^{re.escape(str(source))}:\d+:\d+: note: "hazard" binds here$', output, re.MULTILINE))
            minimum = {'aws': 1, 'json': 3, 'pointer': 2}[check]
            if (expected and count < minimum) or (not expected and count):
                raise RuntimeError(f'{check}: {name} fixture produced unexpected results\n{output}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixtures', action='store_true')
    parser.add_argument('-p', '--build-dir')
    parser.add_argument('sources', nargs='*')
    args = parser.parse_args()
    if args.fixtures:
        verify_fixtures()
        print('Project matcher fixtures passed.')
        return 0
    if not args.build_dir or not args.sources:
        parser.error('a compilation database and sources are required')
    findings = set()
    checks = ('aws', 'json', 'pointer')
    commands = '\n'.join((HERE / f'{check}.query').read_text().replace('"hazard"', f'"{check}"')
                         for check in checks)
    with tempfile.NamedTemporaryFile(mode='w', suffix='.query') as combined:
        combined.write(commands)
        combined.flush()
        for source in args.sources:
            result = subprocess.run(['clang-query-20', '-f', combined.name, source, '-p', args.build_dir],
                                    text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if result.returncode or 'Error parsing' in result.stdout or COMPILER_ERROR.search(result.stdout) or len(MATCHES.findall(result.stdout)) != 5:
                raise RuntimeError(f'clang-query failed\n{result.stdout}')
            for line in result.stdout.splitlines():
                match = LOCATION.match(line)
                if match:
                    path, row, column, check = match.groups()
                    findings.add((str(Path(path).resolve()), int(row), int(column), check))
    for path, row, column, check in sorted(findings):
        print(f'{path}:{row}:{column}: error: project null-safety finding [{check}]')
    return bool(findings)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
