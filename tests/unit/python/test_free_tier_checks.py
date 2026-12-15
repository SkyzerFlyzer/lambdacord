import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("free_tier_checks", Path(__file__).parents[3] / "scripts/lib/free_tier_checks.py")
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


def test_warning_output_is_not_marked_failure(tmp_path, monkeypatch, capsys):
    import json
    import pytest
    path = tmp_path / "warnings.json"
    path.write_text(json.dumps({"logGroups": [{}]}))
    monkeypatch.setattr("sys.argv", ["checks", "warnings", str(path)])
    assert checks.main() == 0
    assert capsys.readouterr().out.startswith("WARN:")


def test_static_checker_runs_plan_after_guard_failure(tmp_path):
    import os
    import subprocess
    root = Path(__file__).parents[3]
    fake = tmp_path / "python3"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$CHECK_LOG"\ncase "$1" in -m) exit 1;; *) exit 0;; esac\n')
    fake.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", CHECK_LOG=str(tmp_path / 'calls'))
    result = subprocess.run([str(root / 'scripts/check-free-tier.sh'), '--static', '--plan-json', 'plan.json'], env=env)
    assert result.returncode == 1
    assert 'plan plan.json' in (tmp_path / 'calls').read_text()


def test_live_checker_continues_after_failed_fetch(tmp_path):
    import os
    import subprocess

    root = Path(__file__).parents[3]
    aws = tmp_path / "aws"
    aws.write_text('''#!/bin/sh
if [ "$1 $2" = "configure get" ]; then echo us-east-1; exit 0; fi
if [ "$1 $2" = "freetier get-free-tier-usage" ]; then exit 7; fi
if [ "$1 $2" = "s3api list-buckets" ]; then echo '{"Buckets":[{}]}'; exit 0; fi
echo '{}'
''')
    aws.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")
    result = subprocess.run([str(root / "scripts/check-free-tier.sh")], env=env, text=True, capture_output=True)
    assert result.returncode == 1
    assert "FAIL: usage fetch failed" in result.stderr
    assert "FAIL: unexpected resources found: 1" in result.stdout
    assert "Region: us-east-1" in result.stdout


def test_live_checker_handles_missing_aws_cli(tmp_path):
    import os
    import subprocess
    import sys

    import pytest

    if Path("/usr/bin/aws").exists() or Path("/bin/aws").exists():
        pytest.skip("test requires aws to be absent from the system PATH")

    root = Path(__file__).parents[3]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").symlink_to(sys.executable)
    home = tmp_path / "home"
    home.mkdir()
    env = dict(
        os.environ,
        PATH=f"{bin_dir}:/usr/bin:/bin",
        AWS_REGION="us-east-1",
        HOME=str(home),
    )
    result = subprocess.run(
        ["bash", str(root / "scripts/check-free-tier.sh")],
        env=env,
        text=True,
        capture_output=True,
    )

    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "Traceback" not in output
    assert "Region: us-east-1" in output
