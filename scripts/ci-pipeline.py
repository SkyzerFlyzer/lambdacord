#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path[:0] = [str(ROOT / 'scripts/lib'), str(ROOT / 'tests/scenarios')]
from lib.scenario import Catalog
from job_count import job_count
from discord_modules import discover_modules
from ci_archive import ci_parser


def run(args, **kwargs):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), check=True, **kwargs)


def main():
    args = ci_parser().parse_args()
    stages = [args.stage] if args.stage else ['plan', 'lint', 'build', 'scenarios', 'fuzz']
    if not args.stage:
        stages.insert(-1, 'static')
    installed = {item['dir'] for item in discover_modules(ROOT)}
    modules = [item['dir'] for item in discover_modules(ROOT, args.module_path)] if not args.root_only else []
    partial = set(modules) != installed
    module_args = [item for path in modules for item in ('--module-path', str(path))]
    catalog = Catalog(args.module_path, root_only=args.root_only)
    plan_path = ROOT / 'packaged-lambdas/ci-plan.json'
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    if 'build' in stages and 'plan' not in stages and not plan_path.is_file():
        # Remote caches drop the plan, so a lone build stage plans first.
        stages.insert(0, 'plan')
    root_arg = ['--root-only'] if args.root_only else []
    selection_args = [item for path in (args.module_path or []) for item in ('--module-path', path)]
    arch = os.environ.get('LAMBDA_ARCH', 'arm64')
    platform = {'arm64': 'linux/arm64', 'x86_64': 'linux/amd64'}[arch]
    image = os.environ.get('LAMBDA_BUILDER_IMAGE', f'lambdacord-lambda-builder:{arch}')
    paths = subprocess.check_output(['scripts/build-all-lambdas.sh', '--list', *module_args], text=True).splitlines() if modules else [str(p.relative_to(ROOT)) for p in catalog.lambdas.values() if p.parent == ROOT / 'src/lambdas']
    if any(stage in stages for stage in ('plan', 'build')) and os.environ.get('LAMBDA_SKIP_IMAGE_BUILD') != '1':
        run(['docker', 'buildx', 'build', '--load', '--platform', platform, '--tag', image, '--file', 'docker/lambda-builder/Dockerfile', '.'])
        os.environ['LAMBDA_SKIP_IMAGE_BUILD'] = '1'
    if 'plan' in stages:
        run(['docker', 'run', '--rm', '--platform', platform, '-e', 'PACKAGED_LAMBDAS_DIR=/workspace/packaged-lambdas', '-v', f'{ROOT}:/workspace', '-v', f'{ROOT}/scripts/build-lambda-in-docker.sh:/opt/lambda-builder/build-lambda-in-docker.sh:ro', image, '/opt/lambda-builder/build-lambda-in-docker.sh', '--mode', 'deps', *[f'/workspace/{path}' for path in paths]])
        command = [sys.executable, 'scripts/affected.py', *(['--all'] if args.base == 'all' else ['--base', args.base]), *[item for base in args.module_base for item in ('--module-base', base)], '--json', *root_arg, *selection_args]
        print('+', ' '.join(command), flush=True)
        plan = json.loads(subprocess.check_output(command))
        stale = []
        arch = os.environ.get('LAMBDA_ARCH', 'arm64')
        for name, path in catalog.lambdas.items():
            if '/tests/local/discord/fixtures/' in str(path):
                continue
            package = ROOT / 'packaged-lambdas' / f'{name}.zip'
            key_file = package.with_suffix('.zip.key')
            deps = ROOT / 'packaged-lambdas/deps' / f'{name}.json'
            if not package.is_file() or not key_file.is_file() or not deps.is_file():
                stale.append(name)
                continue
            result = subprocess.run([sys.executable, 'scripts/lib/build-key.py', name, arch, 'build'], capture_output=True, text=True)
            if result.returncode or key_file.read_text().strip() != result.stdout.strip():
                stale.append(name)
        plan['stale_zips'] = sorted(stale)
        plan_path.write_text(json.dumps(plan, indent=2) + '\n')
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                for key in ('stale_zips', 'scenarios', 'analysis', 'fuzz'):
                    print(f'{key}={json.dumps(list(plan[key]), separators=(",", ":"))}', file=output)
        print(json.dumps(plan, indent=2), flush=True)
        os.environ['LAMBDACORD_CI_DEPS_READY'] = '1'
    if 'lint' in stages:
        run([sys.executable, '-m', 'pytest', 'tests/unit/python', '-q'])
        if not args.root_only:
            test_paths = sorted(str(p) for p in (ROOT / 'modules').glob('*/tests') if any(p.glob('test_*.py')))
            if test_paths:
                run([sys.executable, '-m', 'pytest', *test_paths, '-q'])
    if 'build' in stages:
        build_jobs = int(os.environ.get('LAMBDA_BUILD_JOBS') or job_count('build'))
        plan = json.loads(plan_path.read_text())
        stale = set(plan['stale_zips'])
        for name, path in catalog.lambdas.items():
            if str(path.relative_to(ROOT)) not in paths:
                continue
            package = ROOT / 'packaged-lambdas' / f'{name}.zip'
            key_file = package.with_suffix('.zip.key')
            deps = ROOT / 'packaged-lambdas/deps' / f'{name}.json'
            if not package.is_file() or not key_file.is_file() or not deps.is_file():
                stale.add(name)
                continue
            result = subprocess.run([sys.executable, 'scripts/lib/build-key.py', name, arch, 'build'], capture_output=True, text=True)
            if result.returncode or key_file.read_text().strip() != result.stdout.strip():
                stale.add(name)
        paths = [path for path in paths if args.nightly or next((name for name, value in catalog.lambdas.items() if value == ROOT / path), '') in stale]
        env = os.environ.copy()
        env.pop('LAMBDA_NO_CACHE', None)
        if all((ROOT / 'packaged-lambdas/deps' / f'{name}.json').is_file() for name, path in catalog.lambdas.items() if str(path.relative_to(ROOT)) in paths):
            env['LAMBDA_DEPS_READY'] = '1'
        with ThreadPoolExecutor(max_workers=build_jobs) as executor:
            list(executor.map(lambda path: run(['scripts/build-lambda.sh', path], env=env), paths))
    if 'scenarios' in stages:
        scenario_jobs = os.environ.get('CI_SCENARIO_JOBS') or str(job_count('scenario'))
        run([sys.executable, '-m', 'pytest', 'tests/scenarios/harness_test.py', '-q'])
        if args.nightly:
            env = os.environ.copy()
            env['DISCORD_TEST_PLATFORM'] = platform
            env['DISCORD_TEST_RUNTIME_IMAGE'] = image
            env['DISCORD_TEST_CONTAINER_CMD'] = '/usr/local/bin/aws-lambda-rie valgrind --quiet --leak-check=full --show-leak-kinds=all --error-exitcode=1 /var/runtime/bootstrap'
            run([sys.executable, 'tests/scenarios/run.py', *root_arg, *module_args, '--rerun', '--scenario', 'root/framework/ping'], env=env)
            run([sys.executable, 'tests/scenarios/run.py', *root_arg, *module_args, '-j', scenario_jobs, '--rerun', '--coverage'])
        else:
            run([sys.executable, 'tests/scenarios/run.py', *root_arg, *module_args, '-j', scenario_jobs])
    if 'static' in stages:
        if args.nightly:
            shutil.rmtree(ROOT / 'packaged-lambdas/analysis', ignore_errors=True)
        paths = [str(path) for path in catalog.lambdas.values()]
        if paths:
            run(['scripts/pre-commit-static-checks.sh', *paths])
        if args.nightly:
            run([sys.executable, 'scripts/static/run-checks.py', '--check-baseline', *(['--partial'] if partial and not args.root_only else root_arg)])
    if 'fuzz' in stages and (ROOT / 'scripts/fuzz-seeds.py').exists():
        raise RuntimeError('Fuzzing is installed but its CI interface has not been configured')


if __name__ == '__main__':
    try:
        main()
    except (subprocess.CalledProcessError, OSError, ValueError, RuntimeError) as exc:
        print(f'CI: {exc}', file=sys.stderr)
        sys.exit(1)
