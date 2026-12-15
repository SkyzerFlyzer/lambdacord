#!/usr/bin/env python3
"""Check repository comments for sentence and history references."""
import ast
import io
import os
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {
    ".git", ".lambda-build", "dist", "packaged-lambdas", "__pycache__",
    ".terraform", "site", "node_modules", "prompts", "reports", "modules",
}
HISTORY = re.compile(
    r"\b(T[0-9]+\.[0-9]+|AD-[0-9]+|pre-R[0-9]+|R[0-9]{2}[a-e]?|"
    r"[A-Z][0-9]{2}|A[0-9]-[0-9]+|Fix [0-9]+|Phase [0-9]+|round [0-9]+)\b"
)

EXTENSIONS = {".cpp", ".cxx", ".hpp", ".h", ".cc", ".py", ".sh", ".tf"}
ABBREV = re.compile(r"\b(e\.g|i\.e|etc|vs|approx|cf|incl|no|v\d+)\.", re.I)
SENT_END = re.compile(r"[.!?](?=\s+[A-Z`\"'(\[]|\s*$)")


def sentences(text):
    t = re.sub(r"https?://\S+", "URL", text)
    t = ABBREV.sub(lambda m: m.group(0)[:-1], t)
    t = re.sub(r"\b\w+\.(hpp|cpp|cxx|py|sh|tf|json|md|h)\b", "FILE", t)
    t = re.sub(r"\d+\.\d+", "N", t)
    t = t.strip()
    if not t:
        return 0
    n = len(SENT_END.findall(t))
    if not re.search(r"[.!?]\s*$", t):
        n += 1
    return max(n, 1)


def python_tokens(source):
    """Read available tokens even when a Python file is incomplete."""
    try:
        yield from tokenize.generate_tokens(io.StringIO(source).readline)
    except (IndentationError, tokenize.TokenError):
        return


def python_blocks(path):
    """Extract Python comments and actual docstrings without scanning string contents."""
    source = path.read_text(encoding="utf-8", errors="replace")
    lines = source.splitlines()
    found = []
    current = []
    start = 0
    previous = 0
    for token in python_tokens(source):
        if token.type != tokenize.COMMENT:
            continue
        line, col = token.start
        if line <= 2 and token.string.startswith("#!"):
            continue
        standalone = not lines[line - 1][:col].strip()
        if current and (line != previous + 1 or not standalone):
            found.append((start, " ".join(current)))
            current = []
        text = token.string[1:].strip()
        if not standalone:
            found.append((line, text))
        else:
            if not current:
                start = line
            current.append(text)
            previous = line
    if current:
        found.append((start, " ".join(current)))
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return found
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            doc = ast.get_docstring(node, clean=False)
            if doc is not None:
                found.append((node.body[0].lineno, " ".join(doc.split())))
    return found


RAW_STRING = re.compile(r'R"([^ ()\\\t\r\n]{0,16})\(')


def cpp_blocks(path):
    """Extract C++ comments while skipping character and string literals."""
    source = path.read_text(encoding="utf-8", errors="replace")
    comments = []
    index = 0
    line = 1
    line_start = 0
    while index < len(source):
        char = source[index]
        if char == "\n":
            line += 1
            line_start = index + 1
            index += 1
            continue
        raw = RAW_STRING.match(source, index)
        if raw:
            end_marker = ")" + raw.group(1) + '"'
            end = source.find(end_marker, raw.end())
            end = len(source) if end < 0 else end + len(end_marker)
        elif (char == "'" and index > 0 and index + 1 < len(source)
              and source[index - 1].isdigit() and source[index + 1].isdigit()):
            index += 1
            continue
        elif char in ('"', "'"):
            end = index + 1
            while end < len(source):
                if source[end] == "\\":
                    end += 2
                elif source[end] == char:
                    end += 1
                    break
                else:
                    end += 1
        elif source.startswith("//", index):
            end = source.find("\n", index)
            if end < 0:
                end = len(source)
            text = source[index + 2:end].lstrip("/!").strip()
            standalone = not source[line_start:index].strip()
            if comments and standalone and comments[-1][2] == line - 1:
                comments[-1] = (comments[-1][0], comments[-1][1] + " " + text, line)
            else:
                comments.append((line, text, line if standalone else -1))
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            end = len(source) if end < 0 else end + 2
            content = source[index + 2:end - 2]
            text = " ".join(part.lstrip("* ").strip() for part in content.splitlines())
            comments.append((line, text, -1))
        else:
            index += 1
            continue
        segment = source[index:end]
        if "\n" in segment:
            line += segment.count("\n")
            line_start = index + segment.rfind("\n") + 1
        index = end
    return [(start, text) for start, text, _ in comments]


def hash_blocks(path, ext):
    """Extract shell and Terraform comments while skipping quoted strings and heredocs."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    found = []
    current = []
    start = 0
    previous = 0
    quote = None
    heredoc = None
    block_start = None
    block_parts = []
    for number, line in enumerate(lines, 1):
        if heredoc:
            if line.strip() == heredoc:
                heredoc = None
            continue
        index = 0
        comment = None
        heredoc_candidate = None
        if block_start is not None:
            end = line.find("*/")
            block_parts.append(line if end < 0 else line[:end])
            if end < 0:
                continue
            found.append((block_start, " ".join(part.strip(" *") for part in block_parts)))
            block_start = None
            block_parts = []
            index = end + 2
        while index < len(line):
            char = line[index]
            if quote:
                if char == "\\" and quote == '"':
                    index += 2
                    continue
                if char == quote:
                    quote = None
            elif char in ("'", '"'):
                quote = char
            elif (char == "#" and (ext == ".tf" or index == 0
                                  or line[index - 1].isspace() or line[index - 1] in ";|&()")):
                comment = index
                break
            elif ext == ".tf" and line.startswith("//", index):
                comment = index
                break
            elif line.startswith("<<", index):
                match = re.match(r"<<-?\s*['\"]?([A-Za-z_][A-Za-z_0-9]*)['\"]?", line[index:])
                if match:
                    heredoc_candidate = match.group(1)
                    index += len(match.group(0))
                    continue
            elif ext == ".tf" and line.startswith("/*", index):
                if current:
                    found.append((start, " ".join(current)))
                    current = []
                end = line.find("*/", index + 2)
                if end < 0:
                    block_start = number
                    block_parts = [line[index + 2:]]
                    break
                found.append((number, line[index + 2:end].strip(" *")))
                index = end + 2
                continue
            index += 1
        if heredoc_candidate and not quote:
            heredoc = heredoc_candidate
        if comment is None or (number == 1 and line.startswith("#!")):
            if current:
                found.append((start, " ".join(current)))
                current = []
            continue
        standalone = not line[:comment].strip()
        lead = 2 if line.startswith("//", comment) else 1
        text = line[comment + lead:].strip()
        if current and (number != previous + 1 or not standalone):
            found.append((start, " ".join(current)))
            current = []
        if standalone:
            if not current:
                start = number
            current.append(text)
            previous = number
        else:
            found.append((number, text))
    if current:
        found.append((start, " ".join(current)))
    return found


def blocks(path, ext):
    if ext == ".py":
        return python_blocks(path)
    if ext in (".cpp", ".cxx", ".hpp", ".h", ".cc"):
        return cpp_blocks(path)
    return hash_blocks(path, ext)


def find_violations(root):
    """Find comment blocks that violate the repository comment policy."""
    root = Path(root)
    repos = [root, *sorted((root / "modules").glob("*"))]
    violations = []
    for base in repos:
        if not base.is_dir():
            continue
        for directory, dirnames, filenames in os.walk(base):
            dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
            for name in filenames:
                path = Path(directory) / name
                ext = ".sh" if name == "Dockerfile" else path.suffix
                if ext not in EXTENSIONS or (ext == ".tf" and name.startswith("generated_")):
                    continue
                for line, comment in blocks(path, ext):
                    if not comment or re.fullmatch(r"[-=*#/ ]+", comment):
                        continue
                    reasons = []
                    if sentences(comment) > 1:
                        reasons.append("more than one sentence")
                    if HISTORY.search(comment):
                        reasons.append("task ID or history reference")
                    if reasons:
                        violations.append((str(path.relative_to(root)), line, "; ".join(reasons)))
    return sorted(violations)


def main():
    violations = find_violations(ROOT)
    for path, line, reason in violations:
        print(f"{path}:{line}: {reason}")
    return int(bool(violations))


if __name__ == "__main__":
    raise SystemExit(main())
