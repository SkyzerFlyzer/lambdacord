"""Guard against bash 3.2's empty-array + nounset failure."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
ARRAY_EXPANSION = re.compile(r'"\$\{([A-Za-z_][A-Za-z0-9_]*)\[@\]\}"')


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _is_guarded(line: str, name: str) -> bool:
    return (
        f'${{{name}[@]+"${{{name}[@]}}"}}' in line
        or f'"${{{name}[@]-}}"' in line
    )


def _has_prior_length_guard(lines: list[str], index: int, name: str) -> bool:
    current_indent = _indent(lines[index])
    for previous in range(index - 1, -1, -1):
        line = lines[previous]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if _indent(line) < current_indent:
            return bool(
                re.match(r"\s*(?:if|elif)\b", line)
                and f"${{#{name}[@]}}" in line
            )
    return False


def _has_same_level_empty_exit(lines: list[str], index: int, name: str) -> bool:
    current_indent = _indent(lines[index])
    length_test = re.compile(
        rf"\[\[\s*\$\{{#{re.escape(name)}\[@\]\}}\s*-eq\s*0\s*\]\]"
    )
    exit_action = re.compile(r"(?:&&\s*(?:return|exit)\b|\|\|\s*return\b)")
    for previous in range(index - 1, -1, -1):
        line = lines[previous]
        if _indent(line) == current_indent and length_test.search(line) and exit_action.search(line):
            return True
    return False


def test_nounset_array_expansions_are_bash32_safe() -> None:
    failures: list[str] = []
    for script in sorted((REPO_ROOT / "scripts").glob("*.sh")):
        content = script.read_text(encoding="utf-8")
        if not re.search(r"set\s+-[A-Za-z]*u|set\s+-o\s+nounset", content):
            continue
        lines = content.splitlines()
        for index, line in enumerate(lines):
            for match in ARRAY_EXPANSION.finditer(line):
                name = match.group(1)
                if (
                    _is_guarded(line, name)
                    or _has_prior_length_guard(lines, index, name)
                    or _has_same_level_empty_exit(lines, index, name)
                ):
                    continue
                failures.append(f"{script.relative_to(REPO_ROOT)}:{index + 1}: {name}")

    assert not failures, "Unsafe set -u array expansions:\n" + "\n".join(failures)
    bad = 'echo "${BAD[@]}"'
    match = ARRAY_EXPANSION.search(bad)
    assert match and not _is_guarded(bad, match.group(1))


def test_empty_array_expansion_under_bash32() -> None:
    version = subprocess.run(
        ["/bin/bash", "--version"], check=True, capture_output=True, text=True
    ).stdout
    if not re.search(r"version 3(?:\.|\s)", version):
        return

    result = subprocess.run(
        [
            "/bin/bash",
            "-u",
            "-c",
            'a=(); for x in ${a[@]+"${a[@]}"}; do :; done; echo ok',
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "ok"
