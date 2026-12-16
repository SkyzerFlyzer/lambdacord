#!/usr/bin/env python3

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "lib"))

from discord_modules import ModuleError, discover_modules
from job_count import job_count
from lib.dynamodb import DynamoLocal
from lib.runtime import TestFailure, docker_preflight, ensure_fixture_zip, setup_container_cleanup, STOP_EVENT
from lib.scenario import Catalog
from lib.worker import Worker, needs_database, scenario_functions
from lib.cache import key as scenario_key
from lib.runtime import REPO_ROOT, FIXTURES_DIR, host_id, process_start


def run_worker(number, run_id, catalog, database, fixtures, scenarios, keys):
    with Worker(number, run_id, catalog, database, fixtures) as worker:
        failures = 0
        for index, scenario in enumerate(scenarios, 1):
            if STOP_EVENT.is_set():
                break
            try:
                worker.run_scenario(scenario, index)
            except (TestFailure, ModuleError, OSError, KeyError, TypeError, ValueError, re.error) as exc:
                print(f"FAIL {scenario.name}: {exc}", file=sys.stderr, flush=True)
                failures += 1
            else:
                print(f"PASS {scenario.name}", flush=True)
                if keys.get(scenario.name):
                    cache_dir = REPO_ROOT / "packaged-lambdas" / "scenario-cache"
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    (cache_dir / keys[scenario.name]).touch()
        return failures


def positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run Lambda scenarios against local mock services.")
    parser.add_argument("--root-only", action="store_true", help="exclude module scenarios")
    parser.add_argument("--module-path", action="append", help="select a module directory or manifest")
    parser.add_argument("--scenario", action="append", help="run scenarios matching this glob")
    parser.add_argument("-j", type=positive_int, metavar="N", help="parallel workers")
    parser.add_argument("--rerun", action="store_true", help="rerun cached scenarios")
    parser.add_argument("--rebuild", action="store_true", help="rebuild packages")
    parser.add_argument("--coverage", action="store_true", help="measure scenario coverage")
    args = parser.parse_args(argv)
    try:
        args.j = args.j or positive_int(os.environ.get("CI_SCENARIO_JOBS") or str(job_count("scenario")))
        setup_container_cleanup()
        os.environ["LAMBDACORD_SCENARIO_PID"] = str(os.getpid())
        os.environ["LAMBDACORD_SCENARIO_HOST"] = host_id()
        os.environ["LAMBDACORD_SCENARIO_START"] = process_start(os.getpid())
        catalog = Catalog(args.module_path, root_only=args.root_only)
        selected_names = {scenario.name for pattern in (args.scenario or []) for scenario in catalog.selected(pattern)}
        scenarios = ([scenario for scenario in catalog.scenarios if scenario.name in selected_names]
                     if args.scenario else catalog.selected(None))
        if not scenarios:
            raise TestFailure(f"no scenarios match {args.scenario!r}")
        if args.coverage:
            modules = [] if args.root_only else [item["dir"].name for item in discover_modules(REPO_ROOT, args.module_path)]
            os.environ["LAMBDACORD_COVERAGE_MODULES"] = json.dumps(modules)
            installed = [item["dir"].name for item in discover_modules(REPO_ROOT)]
            full = not args.scenario and sorted(modules) == sorted(installed)
            os.environ["LAMBDACORD_COVERAGE_FULL"] = "1" if full else "0"
            os.environ["LAMBDACORD_COVERAGE"] = "1"
            os.environ["LAMBDA_BUILD_MODE"] = "coverage"
            from lib import runtime
            runtime.PACKAGED_DIR = REPO_ROOT / "packaged-lambdas" / "coverage"
            runtime.RUNTIME_IMAGE = os.environ.get("LAMBDA_BUILDER_IMAGE", "lambdacord-lambda-builder:" + os.environ.get("LAMBDA_ARCH", "arm64"))
            runtime.RUNTIME_COMMAND = ["/usr/local/bin/aws-lambda-rie", "/var/runtime/bootstrap"]
            shutil.rmtree(runtime.PACKAGED_DIR / "started", ignore_errors=True)
            shutil.rmtree(runtime.PACKAGED_DIR / "report", ignore_errors=True)
            for profile in runtime.PACKAGED_DIR.glob("*.profraw"):
                profile.unlink()
        docker_preflight()
        if os.environ.get("LAMBDA_SKIP_IMAGE_BUILD") != "1":
            arch = os.environ.get("LAMBDA_ARCH", "arm64")
            platform = {"arm64": "linux/arm64", "x86_64": "linux/amd64"}[arch]
            image = os.environ.get("LAMBDA_BUILDER_IMAGE", f"lambdacord-lambda-builder:{arch}")
            subprocess.run(["docker", "buildx", "build", "--load", "--platform", platform,
                            "--tag", image, "--file", str(REPO_ROOT / "docker/lambda-builder/Dockerfile"),
                            str(REPO_ROOT)], check=True)
            os.environ["LAMBDA_SKIP_IMAGE_BUILD"] = "1"
        names = sorted(scenario_functions(catalog, scenarios))
        def build(name):
            path = catalog.lambdas[name]
            if path.parent == FIXTURES_DIR:
                return name, ensure_fixture_zip(path, no_cache=args.rebuild)
            env = os.environ.copy()
            if env.get("LAMBDACORD_CI_DEPS_READY") == "1":
                env["LAMBDA_DEPS_READY"] = "1"
            env.pop("LAMBDA_NO_CACHE", None)
            if args.rebuild:
                env["LAMBDA_NO_CACHE"] = "1"
            subprocess.run([str(REPO_ROOT / "scripts/build-lambda.sh"), str(path)], env=env, check=True)
            return name, None
        build_jobs = int(os.environ.get("LAMBDA_BUILD_JOBS") or job_count("build"))
        with ThreadPoolExecutor(max_workers=build_jobs) as executor:
            fixtures = {name: value for name, value in executor.map(build, names) if value is not None}
        keys = {scenario.name: None if args.coverage or scenario.data.get("scaffold") else scenario_key(catalog, scenario)
                for scenario in scenarios}
        if not args.rerun and not args.coverage:
            pending = []
            for scenario in scenarios:
                cache_key = keys[scenario.name]
                if cache_key and (REPO_ROOT / 'packaged-lambdas/scenario-cache' / cache_key).is_file():
                    print(f'CACHED {scenario.name}', flush=True)
                else:
                    pending.append(scenario)
            scenarios = pending
        if not scenarios:
            print('All scenarios cached')
            return 0
        for scenario in scenarios:
            cache_key = keys[scenario.name]
            if cache_key:
                (REPO_ROOT / 'packaged-lambdas/scenario-cache' / cache_key).unlink(missing_ok=True)
        run_id = uuid.uuid4().hex[:12]
        jobs = min(args.j, len(scenarios))
        with ExitStack() as resources:
            database = resources.enter_context(DynamoLocal()) if any(map(needs_database, scenarios)) else None
            executor = ThreadPoolExecutor(max_workers=jobs)
            resources.callback(lambda: executor.shutdown(wait=not STOP_EVENT.is_set(), cancel_futures=STOP_EVENT.is_set()))
            failures = 0
            batches = ([scenario for scenario in scenarios if scenario.data.get("scaffold")],
                       [scenario for scenario in scenarios if not scenario.data.get("scaffold")])
            for batch in batches:
                count = min(jobs, len(batch))
                workers = [executor.submit(run_worker, index, run_id, catalog, database, fixtures,
                                           batch[index::count], keys)
                           for index in range(count)]
                failures += sum(future.result() for future in as_completed(workers))
    except (TestFailure, ModuleError, OSError, KeyError, TypeError, ValueError, argparse.ArgumentTypeError, re.error,
            subprocess.CalledProcessError) as exc:
        print(f"Scenario runner: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr.decode(errors="replace").strip(), file=sys.stderr)
        return 1
    report_status = 0
    if args.coverage:
        report_status = subprocess.run([sys.executable, str(REPO_ROOT / "scripts/coverage-report.py")]).returncode
    print(f"{len(scenarios) - failures} passed, {failures} failed")
    return int(failures != 0 or report_status != 0)


if __name__ == "__main__":
    sys.exit(main())
