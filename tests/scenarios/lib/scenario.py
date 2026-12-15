import base64
import fnmatch
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from discord_modules import discover_modules, read_json

from .mock_server import SERVICES
from .runtime import FIXTURES_DIR, REPO_ROOT, TestFailure, sign_message


RESERVED = {"env.json", "tables.json", "game.json", "families.json", "coverage-allowlist.json", "mocks.json"}
KEYS = {"lambda", "env", "env_by_game", "timeout_s", "lambda_timeout_s", "seed", "mocks", "steps", "expect", "scaffold"}
TEMPLATE = re.compile(r"{{([^{}]+)}}")
RELATIVE_TIME = re.compile(r"now(?:[+-][0-9]+)?")


@dataclass(frozen=True)
class Scenario:
    name: str
    path: Path
    data: dict
    game: dict


def scenario_files(root):
    for path in sorted(root.rglob("*.json")):
        parts = path.relative_to(root).parts
        if path.name not in RESERVED and parts[0] != "lib" and parts[:2] != ("regressions", "fixtures"):
            yield path


def expand(value, lookup):
    if isinstance(value, dict):
        return {expand(key, lookup): expand(item, lookup) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item, lookup) for item in value]
    if isinstance(value, str):
        exact = TEMPLATE.fullmatch(value)
        if exact:
            return lookup(exact[1])
        return TEMPLATE.sub(lambda match: str(lookup(match[1])), value)
    return value


def find_key(data, key):
    for part in key.split("."):
        data = data[part]
    return data


def game_lookup(game, key):
    try:
        return find_key(game, key.removeprefix("game."))
    except (KeyError, TypeError) as exc:
        raise TestFailure(f"missing binding for {{{{{key}}}}}") from exc


def resolve_event(event, key_path):
    if not isinstance(event, dict):
        return event
    headers = event.get("headers", {})
    signature_key = next((key for key in headers if key.lower() == "x-signature-ed25519"), None)
    if signature_key is None or headers[signature_key] != "{{ed25519_sign}}":
        return event
    timestamp_key = next((key for key in headers if key.lower() == "x-signature-timestamp"), None)
    timestamp = "" if timestamp_key is None else str(headers[timestamp_key])
    fresh = re.fullmatch(r"\{\{fresh:now([+-][0-9]+)?\}\}", timestamp)
    if fresh:
        now = time.time()
        if now % 1 > 0.05:
            time.sleep(1 - now % 1)
        timestamp = str(int(time.time()) + int(fresh.group(1) or 0))
    if timestamp_key is not None:
        headers[timestamp_key] = timestamp
    body = event["body"]
    if not isinstance(body, str):
        raise TestFailure("Ed25519 signing requires a string Function URL body")
    if event.get("isBase64Encoded"):
        signed_body = base64.b64decode(body, validate=True)
    else:
        signed_body = body.encode()
    headers[signature_key] = sign_message(key_path, timestamp.encode() + signed_body)
    return event


class Templates:
    def __init__(self, scenario, now, endpoints):
        self.scenario = scenario
        self.now = now
        self.endpoints = endpoints

    def lookup(self, key):
        if RELATIVE_TIME.fullmatch(key):
            return self.now + int(key[3:] or 0)
        if key.startswith("iso:") and RELATIVE_TIME.fullmatch(key.removeprefix("iso:")):
            return datetime.fromtimestamp(self.lookup(key.removeprefix("iso:")), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if key.startswith("text:"):
            return str(self.lookup(key.removeprefix("text:")))
        if key.startswith("fresh:") and RELATIVE_TIME.fullmatch(key.removeprefix("fresh:")):
            return "{{" + key + "}}"
        if key == "ed25519_sign":
            return "{{ed25519_sign}}"
        if key.startswith("game."):
            return game_lookup(self.scenario.game, key)
        if key.startswith("fixture:"):
            parent = self.scenario.path.parent.resolve()
            path = (parent / key.removeprefix("fixture:")).resolve()
            if not path.is_relative_to(self.fixture_root):
                raise TestFailure(f"fixture outside the scenario tree: {path}")
            if path.suffix == ".json":
                return read_json(path)
            return path.read_text(encoding="utf-8")
        return self.endpoints(key)

    @property
    def fixture_root(self):
        return next(parent for parent in self.scenario.path.parents
                    if parent.name == "scenarios" and parent.parent.name == "tests")

    def __call__(self, value):
        return expand(value, self.lookup)


class Catalog:
    def __init__(self, module_paths=None, root_only=False):
        self.root = REPO_ROOT / "tests" / "scenarios"
        root_lambdas = {path.name: path for path in (REPO_ROOT / "src" / "lambdas").iterdir()
                        if (path / "main.cpp").is_file()}
        self.lambdas = dict(root_lambdas)
        self.lambdas.update({path.name: path for path in FIXTURES_DIR.iterdir()
                             if (path / "main.cpp").is_file()})
        required = {name: self.root for name in root_lambdas}
        self.env = {}
        self.tables = {}
        self.services = set(SERVICES)
        self.mock_env = {}
        self.load_data(self.root, root_lambdas)

        module_roots = {}
        for module in ([] if root_only else discover_modules(REPO_ROOT, module_paths)):
            base = module["dir"] / "tests" / "scenarios"
            paths = (module["dir"] / path for path in module["manifest"].get("lambdas", []))
            lambdas = {path.name: path for path in paths}
            overlap = self.lambdas.keys() & lambdas.keys()
            if overlap:
                raise TestFailure(f"duplicate Lambda names: {', '.join(sorted(overlap))}")
            self.lambdas.update(lambdas)
            name = module["manifest"]["name"]
            module_roots[name] = base
            self.load_data(base, lambdas)
            if (base / "families.json").exists():
                required.update({function: base for function in lambdas})

        # Game modules can use tables owned by an installed dependency without selecting its scenarios.
        for module in discover_modules(REPO_ROOT):
            if module["manifest"]["name"] not in module_roots:
                self.load_data(module["dir"] / "tests" / "scenarios", {})
            self.load_mocks(module["dir"] / "tests" / "scenarios" / "mocks.json")

        self.scenarios = []
        self.add_scenarios(self.root, "root")
        for name, base in module_roots.items():
            self.add_scenarios(base, name)
            if (base / "game.json").is_file():
                game = read_json(base / "game.json")
                for shared in game.pop("shared_scenarios", []):
                    self.add_scenarios(REPO_ROOT / "modules" / shared / "tests" / "scenarios", f"{shared}/{name}", game)

        covered = {self.function(name, scenario) for scenario in self.scenarios
                   for name in [scenario.data["lambda"],
                                *(step["lambda"] for step in scenario.data["steps"] if "lambda" in step)]}
        missing = sorted(name for name, base in required.items()
                         if name not in covered
                         and not self.family_covered(name, base, covered))
        if missing:
            raise TestFailure(f"missing scenarios for: {', '.join(missing)}")

    def load_data(self, base, lambdas):
        env_path = base / "env.json"
        env = read_json(env_path) if lambdas and env_path.is_file() else {}
        for name in lambdas:
            self.env[name] = env.get("common", {}) | env.get("lambdas", {}).get(name, {})
        tables_path = base / "tables.json"
        if tables_path.is_file():
            for schema in read_json(tables_path).values():
                name = schema["TableName"]
                if name in self.tables and self.tables[name] != schema:
                    raise TestFailure(f"conflicting table definitions for {name}")
                self.tables[name] = schema

    def load_mocks(self, path):
        """Add the mock services and endpoint variables a module declares."""
        if not path.is_file():
            return
        mocks = read_json(path)
        if not isinstance(mocks, dict) or mocks.keys() - {"services", "env"}:
            raise TestFailure(f"{path}: mocks may only contain services and env")
        self.services.update(mocks.get("services", []))
        for name, value in mocks.get("env", {}).items():
            if self.mock_env.setdefault(name, value) != value:
                raise TestFailure(f"conflicting mock endpoints for {name}")

    def family_covered(self, name, base, covered):
        path = base / "families.json"
        if not path.is_file():
            return False
        return any(representative in covered and name in siblings
                   for representative, siblings in read_json(path).items())

    def function(self, template, scenario):
        name = expand(template, lambda key: game_lookup(scenario.game, key))
        if not isinstance(name, str) or name not in self.lambdas:
            raise TestFailure(f"{scenario.path}: unknown Lambda {name!r}")
        return name

    def add_scenarios(self, base, namespace, game=None):
        for path in scenario_files(base):
            data = read_json(path)
            name = f"{namespace}/{path.relative_to(base).with_suffix('').as_posix()}"
            if not isinstance(data, dict) or data.keys() - KEYS or not {"lambda", "steps", "expect"} <= data.keys():
                raise TestFailure(f"{path}: invalid scenario keys")
            if not isinstance(data["steps"], list) or not data["steps"]:
                raise TestFailure(f"{path}: scenario requires at least one step")
            scenario = Scenario(name, path, data, game or {})
            self.function(data["lambda"], scenario)
            for step in data["steps"]:
                if "lambda" in step:
                    self.function(step["lambda"], scenario)
            self.scenarios.append(scenario)

    def selected(self, pattern):
        if pattern is None:
            return self.scenarios
        return [scenario for scenario in self.scenarios if any(
            fnmatch.fnmatchcase(candidate, pattern) for candidate in
            (scenario.name, scenario.path.name, scenario.path.relative_to(REPO_ROOT).as_posix())
        )]
