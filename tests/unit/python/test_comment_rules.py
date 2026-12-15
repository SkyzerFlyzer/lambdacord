"""LINT and HARNESS checks verify the repository comment policy checker."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("comment_rules", ROOT / "scripts/lib/comment_rules.py")
comment_rules = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(comment_rules)


def test_repository_comments_follow_policy():
    assert comment_rules.find_violations(ROOT) == []


def test_checker_rejects_bad_comments(tmp_path):
    source = tmp_path / "example.cpp"
    source.write_text("// First sentence. Second sentence.\nint value;\n// AD-9\n")
    violations = comment_rules.find_violations(tmp_path)
    assert len(violations) == 2
    assert violations[0][1] == 1
    assert violations[1][1] == 3


def test_code_strings_are_not_comments(tmp_path):
    (tmp_path / "example.cpp").write_text(
        'const char *text = R"tag(\n// AD-9\n)tag";\n'
        'const char *url = "https://example.test/AD-9";\n'
    )
    (tmp_path / "example.py").write_text('value = """\n# AD-9\n"""\n')
    assert comment_rules.find_violations(tmp_path) == []


def test_inline_comments_are_checked(tmp_path):
    (tmp_path / "example.cpp").write_text('int value; // AD-9\n')
    (tmp_path / "example.py").write_text('value = 1  # AD-9\n')
    assert len(comment_rules.find_violations(tmp_path)) == 2


def test_shell_and_terraform_comments_skip_literals(tmp_path):
    (tmp_path / "example.sh").write_text('value="# AD-9"\necho ok # AD-9\n')
    (tmp_path / "example.tf").write_text('value = "# AD-9"\nvalue = 1 # AD-9\n')
    violations = comment_rules.find_violations(tmp_path)
    assert len(violations) == 2
    assert all(line == 2 for _, line, _ in violations)


def test_scan_modules_and_skip_generated_terraform(tmp_path):
    terraform = tmp_path / "modules" / "example" / "terraform"
    terraform.mkdir(parents=True)
    (terraform / "generated_routes.tf").write_text("# AD-9\n")
    (terraform / "main.tf").write_text("# AD-9\n")
    (tmp_path / "generated_example.py").write_text("# AD-9\n")
    paths = {path for path, _, _ in comment_rules.find_violations(tmp_path)}
    assert paths == {"modules/example/terraform/main.tf", "generated_example.py"}


def test_terraform_block_comments(tmp_path):
    (tmp_path / "main.tf").write_text('value = "/* AD-9 */"\n/*\n AD-9\n*/\n')
    violations = comment_rules.find_violations(tmp_path)
    assert len(violations) == 1
    assert violations[0][1] == 2


def test_all_history_reference_forms(tmp_path):
    examples = ["T3.4", "AD-9", "pre-R31", "R31a", "F03", "A1-2", "Fix 1", "Phase 5", "round 3"]
    (tmp_path / "example.cpp").write_text("".join(f"// {item}\nint value;\n" for item in examples))
    assert len(comment_rules.find_violations(tmp_path)) == len(examples)


def test_heredoc_markers_inside_strings_do_not_hide_comments(tmp_path):
    (tmp_path / "example.sh").write_text('value="<<EOF"\n# AD-9\n')
    (tmp_path / "example.tf").write_text('value = "<<EOF"\n# AD-9\n')
    assert len(comment_rules.find_violations(tmp_path)) == 2


def test_heredoc_contents_are_not_source_comments(tmp_path):
    (tmp_path / "example.sh").write_text("cat <<'EOF'\n# AD-9\nEOF\n# R31\n")
    violations = comment_rules.find_violations(tmp_path)
    assert len(violations) == 1
    assert violations[0][1] == 4


def test_dockerfile_comments_are_scanned(tmp_path):
    docker = tmp_path / "docker"
    docker.mkdir()
    (docker / "Dockerfile").write_text('FROM example\n# AD-9\n')
    assert len(comment_rules.find_violations(tmp_path)) == 1


def test_incomplete_python_still_checks_comments(tmp_path):
    (tmp_path / "example.py").write_text("# AD-9\nvalue = (\n")
    assert len(comment_rules.find_violations(tmp_path)) == 1
