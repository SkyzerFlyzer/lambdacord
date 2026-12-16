import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile


def test_coverage_report_aggregates_each_binary(tmp_path):
    root = tmp_path / 'repo'
    scripts = root / 'scripts'
    scripts.mkdir(parents=True)
    source = Path(__file__).resolve().parents[3] / 'scripts' / 'coverage-report.py'
    shutil.copy(source, scripts / 'coverage-report.py')
    coverage = root / 'packaged-lambdas' / 'coverage'
    (coverage / 'started').mkdir(parents=True)
    (coverage / 'sample.profraw').touch()
    for name in ('first', 'second'):
        with zipfile.ZipFile(coverage / f'{name}.zip', 'w') as package:
            package.writestr('bootstrap', name)
        (coverage / 'started' / f'{name}.zip').touch()
    allowlist = root / 'tests' / 'scenarios' / 'coverage-allowlist.json'
    allowlist.parent.mkdir(parents=True)
    allowlist.write_text('{}')
    include = root / 'src' / 'include'
    include.mkdir(parents=True)
    (include / 'example.hpp').write_text('template <typename T> void used(T value) {}\n')
    bin_dir = root / 'bin'
    bin_dir.mkdir()
    cov = bin_dir / 'llvm-cov-20'
    cov.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys
binary = pathlib.Path(sys.argv[2]).read_text()
path = os.path.join(os.environ['TEST_COVERAGE_ROOT'], 'src/include/example.hpp')
def item(name, line, count):
    return {'name': name, 'count': count, 'filenames': [path], 'regions': [[line, 1, line, 2, count, 0]]}
print(json.dumps({'data': [{'functions': [item('shared', 1, 0 if binary == 'first' else 5), item('dead', 2, 0), item('main.cpp:_Z4usedIiEvT_', 3, 1)]}]}))
''')
    profdata = bin_dir / 'llvm-profdata-20'
    profdata.write_text('#!/bin/sh\nexit 0\n')
    filt = bin_dir / 'llvm-cxxfilt-20'
    filt.write_text('#!/usr/bin/env python3\nimport sys\nprint("\\n".join("used<int>(int)" if name == "_Z4usedIiEvT_" else name for name in sys.argv[1:]))\n')
    for tool in (cov, profdata, filt):
        tool.chmod(0o755)
    env = os.environ | {'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
                        'LAMBDACORD_COVERAGE_INSIDE': '1', 'TEST_COVERAGE_ROOT': str(root)}
    result = subprocess.run([sys.executable, str(scripts / 'coverage-report.py')], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 1, result.stderr
    report = (coverage / 'report' / 'zero-hit.md').read_text()
    assert '`dead`' in report
    assert '`shared`' not in report
    assert '## Never instantiated\n\nNone.' in report


def run_report(tmp_path, allowlist, full):
    root = tmp_path / 'repo'
    (root / 'scripts').mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[3] / 'scripts' / 'coverage-report.py', root / 'scripts')
    coverage = root / 'packaged-lambdas' / 'coverage'
    (coverage / 'started').mkdir(parents=True)
    (coverage / 'sample.profraw').touch()
    with zipfile.ZipFile(coverage / 'first.zip', 'w') as package:
        package.writestr('bootstrap', 'first')
    (coverage / 'started' / 'first.zip').touch()
    (root / 'tests' / 'scenarios').mkdir(parents=True)
    (root / 'tests' / 'scenarios' / 'coverage-allowlist.json').write_text(json.dumps(allowlist))
    module = root / 'modules' / 'demo' / 'tests' / 'scenarios'
    module.mkdir(parents=True)
    (module / 'coverage-allowlist.json').write_text(json.dumps({'include/absent.hpp:gone()': 'Reason.'}))
    (root / 'src' / 'include').mkdir(parents=True)
    bin_dir = root / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'llvm-cov-20').write_text('''#!/usr/bin/env python3
import json, os
root = os.path.join(os.environ['TEST_COVERAGE_ROOT'], 'src/include')
def item(name, file, count):
    return {'name': name, 'count': count, 'filenames': [os.path.join(root, file)], 'regions': [[1, 1, 1, 2, count, 0]]}
print(json.dumps({'data': [{'functions': [item('_Z4deadv', 'example.hpp', 0), item('_Z4deadv', 'other.hpp', 0),
                                          item('_Z4usedv', 'example.hpp', 3)]}]}))
''')
    (bin_dir / 'llvm-profdata-20').write_text('#!/bin/sh\nexit 0\n')
    (bin_dir / 'llvm-cxxfilt-20').write_text('#!/usr/bin/env python3\nimport sys\n'
                                            'print("\\n".join(name[3:-1] + "()" for name in sys.argv[1:]))\n')
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    env = os.environ | {'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'], 'LAMBDACORD_COVERAGE_INSIDE': '1',
                        'TEST_COVERAGE_ROOT': str(root), 'LAMBDACORD_COVERAGE_FULL': '1' if full else '0'}
    env.pop('LAMBDACORD_COVERAGE_MODULES', None)
    result = subprocess.run([sys.executable, str(root / 'scripts' / 'coverage-report.py')], env=env,
                            capture_output=True, text=True)
    return result, (coverage / 'report' / 'zero-hit.md').read_text()


def test_allowlist_keys_by_path_and_demangled_name_and_judges_only_measured_functions(tmp_path):
    allowlist = {'src/include/example.hpp:dead()': 'Reason.', 'src/include/example.hpp:used()': 'Reason.',
                 'src/include/absent.hpp:gone()': 'Reason.'}
    result, report = run_report(tmp_path / 'subset', allowlist, full=False)
    assert result.returncode == 1
    assert '`src/include/other.hpp:1` — `dead()`' in report
    assert 'example.hpp:1' not in report
    stale = [line for line in result.stderr.splitlines() if line.startswith('Stale')]
    assert stale == ['Stale coverage allowlist entry: src/include/example.hpp:used()']
    result, _ = run_report(tmp_path / 'full', allowlist, full=True)
    stale = [line for line in result.stderr.splitlines() if line.startswith('Stale')]
    assert stale == ['Stale coverage allowlist entry: modules/demo/include/absent.hpp:gone()',
                     'Stale coverage allowlist entry: src/include/absent.hpp:gone()',
                     'Stale coverage allowlist entry: src/include/example.hpp:used()']


def test_report_container_receives_the_full_run_signal(tmp_path):
    log = tmp_path / 'argv.json'
    docker = tmp_path / 'docker'
    docker.write_text(f'#!{sys.executable}\nimport json, sys\nopen({str(log)!r}, "w").write(json.dumps(sys.argv[1:]))\n')
    docker.chmod(0o755)
    env = os.environ | {'PATH': str(tmp_path) + os.pathsep + os.environ['PATH'], 'LAMBDACORD_COVERAGE_FULL': '1'}
    env.pop('LAMBDACORD_COVERAGE_INSIDE', None)
    env.pop('LAMBDACORD_SCENARIO_PID', None)
    script = Path(__file__).resolve().parents[3] / 'scripts' / 'coverage-report.py'
    assert subprocess.run([sys.executable, str(script)], env=env).returncode == 0
    argv = json.loads(log.read_text())
    assert argv[argv.index('LAMBDACORD_COVERAGE_FULL=1') - 1] == '-e'
