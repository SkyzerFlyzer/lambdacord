"""Check the static-analysis runner against a stub Docker."""
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_analysis_results_stay_writable_when_the_container_runs_as_another_user(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts/lib").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/pre-commit-static-checks.sh", root / "scripts")
    (root / "scripts/affected.py").write_text("")
    (root / "scripts/lib/build-key.py").write_text('print("key")\n')
    (root / ".clang-tidy").write_text("")
    target = root / "tests/fixtures/sample"
    target.mkdir(parents=True)
    docker = tmp_path / "bin/docker"
    docker.parent.mkdir()
    # A folder the container creates belongs to root, which the stub imitates with a read-only one.
    docker.write_text('#!/bin/sh\nresults="$STUB_ROOT/packaged-lambdas/analysis"\n'
                      '[ -d "$results" ] || { mkdir -p "$results" && chmod 555 "$results"; }\n')
    docker.chmod(0o755)
    env = os.environ | {"PATH": f"{docker.parent}{os.pathsep}{os.environ['PATH']}", "STUB_ROOT": str(root),
                        "LAMBDA_SKIP_IMAGE_BUILD": "1", "STATIC_CHECK_JOBS": "1"}
    env.pop("STATIC_CHECKS_DIFF_RANGE", None)
    result = subprocess.run([str(root / "scripts/pre-commit-static-checks.sh"), str(target)], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (root / "packaged-lambdas/analysis/sample.key").read_text().strip()
