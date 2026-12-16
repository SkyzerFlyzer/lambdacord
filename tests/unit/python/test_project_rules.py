"""Regression guards for the project's hard deployment and UX rules."""

from __future__ import annotations

import re

import pytest
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Violation:
    path: str
    line_number: int
    line: str
    key_substring: str


# Remove an entry when its owning task fixes the corresponding violation.
KNOWN_VIOLATIONS: dict[tuple[str, str], str] = {
    ("src/include/discord_interactions/components_v2.hpp", 'result["content"] = safe_truncate'): "R00",
    ("src/include/discord_interactions/components_v2.hpp", 'node["content"] = original.substr'): "R00",
}


FORBIDDEN_RESOURCE_TYPES = {
    "aws_apigatewayv2_api",
    "aws_api_gateway_rest_api",
    "aws_kms_key",
    "aws_secretsmanager_secret",
    "aws_lambda_provisioned_concurrency_config",
    "aws_nat_gateway",
    "aws_eip",
    "aws_s3_bucket",
    "aws_lambda_event_source_mapping",
    "aws_budgets_budget_action",
    "aws_backup_plan",
    "aws_backup_vault",
    "aws_backup_selection",
}
MESSAGE_PATTERNS = (
    re.compile(r'\{\s*"content"\s*,(?!\s*"")'),
    re.compile(r'\(\s*"content"\s*,(?!\s*"")'),
    re.compile(r'"content"\s*:\s*"[^"]'),
    re.compile(r'\["content"\]\s*=(?!=)(?!\s*""\s*;)'),
)


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _block_end(lines: list[str], start: int) -> int:
    """Return the first line after a brace-balanced block."""
    depth = 0
    for index in range(start, len(lines)):
        depth += lines[index].count("{") - lines[index].count("}")
        if index == start and depth == 0:
            return index + 1
        if index > start and depth == 0:
            return index + 1
    return len(lines)


def _blocks(lines: list[str], expression: re.Pattern[str]):
    for index, line in enumerate(lines):
        match = expression.search(line)
        if match:
            end = _block_end(lines, index)
            yield index, end, match


def _terraform_roots(root: Path) -> tuple[str, ...]:
    return ("infra/terraform", *sorted(_relative(path, root) for path in root.glob("modules/*/terraform")))


def _message_roots(root: Path) -> tuple[str, ...]:
    return ("src", *sorted(_relative(path, root) for kind in ("include", "lambdas")
                           for path in root.glob(f"modules/*/{kind}")))


def _tf_files(root: Path) -> list[Path]:
    return sorted(path for directory in _terraform_roots(root) for path in (root / directory).glob("*.tf"))


def scan_terraform(root: Path) -> tuple[list[Violation], set[str]]:
    violations: list[Violation] = []
    files = _tf_files(root)
    resource_re = re.compile(r'resource\s+"([^"]+)"\s+"([^"]+)"\s*\{')
    subblock_re = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\{")
    for path in files:
        rel = _relative(path, root)
        lines = path.read_text(encoding="utf-8").splitlines()
        resources = list(_blocks(lines, resource_re))
        for line_number, line in enumerate(lines, 1):
            for pattern in (
                r'billing_mode\s*=\s*"PAY_PER_REQUEST"',
                r'tier\s*=\s*"(?:Advanced|Intelligent-Tiering)"',
                r'dynamic\s+"ephemeral_storage"',
                r'default\s*=\s*"(?:PAY_PER_REQUEST|Advanced)"',
            ):
                match = re.search(pattern, line)
                if match:
                    violations.append(Violation(rel, line_number, line, match.group(0)))

            match = re.search(r"reserved_concurrent_executions\s*=", line)
            if match:
                is_exception = (
                    rel == "infra/terraform/main.tf"
                    and "var.ingress_reserved_concurrency" in line
                )
                if is_exception:
                    variable_file = root / "infra/terraform/variables.tf"
                    variable_lines = variable_file.read_text(encoding="utf-8").splitlines()
                    variables = list(_blocks(
                        variable_lines,
                        re.compile(r'variable\s+"ingress_reserved_concurrency"\s*\{'),
                    ))
                    has_null_default = bool(variables) and any(
                        re.search(r"^\s*default\s*=\s*null\s*$", candidate)
                        for start, end, _ in variables
                        for candidate in variable_lines[start:end]
                    )
                    if has_null_default:
                        continue
                violations.append(Violation(rel, line_number, line, match.group(0)))

        for start, end, match in resources:
            resource_type = match.group(1)
            header_key = f'resource "{resource_type}" "{match.group(2)}"'
            if resource_type in FORBIDDEN_RESOURCE_TYPES:
                violations.append(Violation(rel, start + 1, lines[start], header_key))

            body = lines[start:end]
            for block_start, block_end, block_match in _blocks(body, subblock_re):
                name = block_match.group(1)
                if resource_type == "aws_dynamodb_table":
                    if name in {"point_in_time_recovery", "server_side_encryption"}:
                        for offset in range(block_start, block_end):
                            enabled = re.search(r"enabled\s*=\s*true", body[offset])
                            if enabled:
                                violations.append(Violation(
                                    rel, start + offset + 1, body[offset], enabled.group(0)
                                ))
                if name == "ephemeral_storage":
                    sizes = [
                        re.search(r"size\s*=\s*(\d+)", body[offset])
                        for offset in range(block_start, block_end)
                    ]
                    size = next((item for item in sizes if item), None)
                    if size and size.group(1) != "512":
                        offset = next(
                            block_start + i for i, candidate in enumerate(sizes) if candidate
                        )
                        violations.append(Violation(
                            rel, start + offset + 1, body[offset], size.group(0)
                        ))
            if resource_type == "aws_budgets_budget":
                for block_start, _, block_match in _blocks(body, subblock_re):
                    if block_match.group(1) == "auto_adjust_data":
                        violations.append(Violation(
                            rel, start + block_start + 1, body[block_start], "auto_adjust_data"
                        ))
    return violations, {_relative(path, root) for path in files}


def _message_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    for directory in _message_roots(root):
        base = root / directory
        if base.is_dir():
            paths.extend(base.rglob("*.hpp"))
            paths.extend(base.rglob("*.cpp"))
    return sorted({
        path for path in paths
        if "/tests/" not in path.as_posix() and "/fixtures/" not in path.as_posix()
    })


def scan_user_messages(root: Path) -> tuple[list[Violation], set[str]]:
    violations: list[Violation] = []
    files = _message_files(root)
    for path in files:
        rel = _relative(path, root)
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for pattern in MESSAGE_PATTERNS:
                match = pattern.search(line)
                if match:
                    violations.append(Violation(rel, line_number, line, match.group(0)))
    return violations, {_relative(path, root) for path in files}


def _assert_allowlisted(violations: list[Violation], scanned_files: set[str], scope_roots: tuple[str, ...]):
    active_allowlist = {
        key: task for key, task in KNOWN_VIOLATIONS.items()
        if any(key[0] == directory or key[0].startswith(directory + "/") for directory in scope_roots)
        and key[0] in scanned_files
    }
    actual_keys: set[tuple[str, str]] = set()
    failures = []
    for violation in violations:
        key = next((candidate for candidate in active_allowlist if
                    candidate[0] == violation.path and candidate[1] in violation.line.strip()), None)
        if key is None:
            failures.append(violation)
        else:
            actual_keys.add(key)
    stale = set(active_allowlist) - actual_keys
    details = [
        f"{item.path}:{item.line_number}: {item.line.strip()} (see AGENTS.md Hard project rules)"
        for item in failures
    ]
    details.extend(
        f"stale allowlist entry {path}: {substring!r} -> {task} (see AGENTS.md Hard project rules)"
        for (path, substring), task in sorted((key, active_allowlist[key]) for key in stale)
    )
    assert not details, "\n".join(details)


def test_terraform_free_tier():
    root = Path(__file__).resolve().parents[3]
    violations, files = scan_terraform(root)
    _assert_allowlisted(violations, files, _terraform_roots(root))


def test_user_messages_are_embeds():
    root = Path(__file__).resolve().parents[3]
    violations, files = scan_user_messages(root)
    _assert_allowlisted(violations, files, _message_roots(root))


def test_installed_modules_are_scanned_and_content_reads_are_allowed(tmp_path: Path):
    for folder in ("include/demo", "lambdas/worker"):
        target = tmp_path / "modules/demo" / folder / "sample.hpp"
        target.parent.mkdir(parents=True)
        target.write_text('const auto text = data.at("content").get<std::string>();\n')
    violations, files = scan_user_messages(tmp_path)
    assert files == {"modules/demo/include/demo/sample.hpp", "modules/demo/lambdas/worker/sample.hpp"}
    assert not violations
    target.write_text('payload["content"] = text;\n')
    (tmp_path / "modules/demo/terraform").mkdir()
    (tmp_path / "modules/demo/terraform/main.tf").write_text('billing_mode = "PAY_PER_REQUEST"\n')
    assert [item.path for item in scan_user_messages(tmp_path)[0]] == ["modules/demo/lambdas/worker/sample.hpp"]
    assert [item.path for item in scan_terraform(tmp_path)[0]] == ["modules/demo/terraform/main.tf"]


def test_message_patterns_distinguish_comparison_and_emplace():
    assert not any(pattern.search('x["content"] == y') for pattern in MESSAGE_PATTERNS)
    assert any(pattern.search('payload.emplace("content", text)') for pattern in MESSAGE_PATTERNS)


def test_allowlist_values_are_task_ids():
    assert all(re.fullmatch(r"R\d\d", task) for task in KNOWN_VIOLATIONS.values())


def test_scanners_report_one_violation_each(tmp_path: Path):
    (tmp_path / "infra/terraform").mkdir(parents=True)
    (tmp_path / "infra/terraform/main.tf").write_text(
        'resource "aws_dynamodb_table" "sample" {\n'
        '  billing_mode = "PAY_PER_REQUEST"\n'
        '}\n', encoding="utf-8"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src/sample.hpp").write_text(
        'auto message = json{{"content", "hi"}};\n', encoding="utf-8"
    )
    terraform_violations, _ = scan_terraform(tmp_path)
    message_violations, _ = scan_user_messages(tmp_path)
    assert len(terraform_violations) == 1
    assert len(message_violations) == 1


def test_empty_content_clear_is_allowed_with_embed_payloads(tmp_path: Path):
    (tmp_path / "src").mkdir()
    payload = tmp_path / "src/sample.hpp"
    for spacing in ["", " ", "    ", "\t"]:
        payload.write_text(
            'auto message = json{{"content",' + spacing + '""}, {"embeds", json::array({\n'
            '    {{"description", copy}}\n'
            '})}};\n', encoding="utf-8"
        )
        assert scan_user_messages(tmp_path)[0] == []
        payload.write_text(
            'auto message = json{{"content",' + spacing + 'copy}};\n', encoding="utf-8"
        )
        assert len(scan_user_messages(tmp_path)[0]) == 1


def test_new_guard_patterns(tmp_path):
    directory = tmp_path / 'infra/terraform'
    directory.mkdir(parents=True)
    (directory / 'main.tf').write_text('dynamic "ephemeral_storage" {}\ndefault = "PAY_PER_REQUEST"\ndefault = "Advanced"\n')
    assert len(scan_terraform(tmp_path)[0]) == 3
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src/test.hpp').write_text('payload["content"] = text;\npayload["content"] = "";\n')
    assert len(scan_user_messages(tmp_path)[0]) == 1


def test_tracked_files_pass_the_remote_ci_denylist():
    """Remote CI refuses to start while a tracked file matches its secrets denylist."""
    import os
    import subprocess

    from ci_archive import allowed

    root = Path(__file__).resolve().parents[3]
    if not (root / ".git").exists():
        pytest.skip("not a Git checkout")
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached"], check=True,
                            capture_output=True).stdout.split(b"\0")
    assert [entry for entry in listed if entry and not allowed(Path(os.fsdecode(entry)))] == []
