import hashlib
import json
import re
import subprocess
import threading
import time
import urllib.error
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from .assertions import check, check_requests, matches
from .discord import check_message, check_modal, contains_secret
from .dynamodb import REGION
from .mock_server import MockServer, MockState
from .runtime import FIXTURES_DIR, REPO_ROOT, LambdaContainer, TestFailure, generate_ed25519_keypair, rcon_host_address
from .scenario import Scenario, Templates, game_lookup, resolve_event


def decode(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text



def check_sync_response(body, secrets):
    if isinstance(body, dict) and isinstance(body.get("body"), str):
        body = decode(body["body"])
    if isinstance(body, dict) and body.get("type") in (4, 7, 9):
        payload = body["data"]
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if contains_secret(payload, secrets):
            raise TestFailure("seeded secret in Discord response body")
        if body["type"] == 9:
            check_modal(payload)
        else:
            check_message(payload)

def resolve_request_values(value, requests):
    if isinstance(value, list):
        return [resolve_request_values(item, requests) for item in value]
    if not isinstance(value, dict):
        return value
    if set(value) != {"$request"}:
        return {key: resolve_request_values(item, requests) for key, item in value.items()}
    reference = value["$request"]
    selected = [request for request in requests if matches(request, reference["match"])]
    if len(selected) != 1:
        raise TestFailure(f"request reference expected one match for {reference['match']!r}, found {len(selected)}")
    result = selected[0]
    try:
        for part in reference["path"]:
            result = result[part]
    except (KeyError, IndexError, TypeError) as exc:
        raise TestFailure(f"request reference field missing: {reference['path']!r}") from exc
    return result


def game_environment(data, game_key):
    by_game = data.get("env_by_game", {})
    if not isinstance(by_game, dict) or any(not isinstance(value, dict) for value in by_game.values()):
        raise TestFailure("env_by_game must map game keys to environment objects")
    return data.get("env", {}) | by_game.get(game_key, {})


def runtime_timeout(data):
    if "lambda_timeout_s" not in data:
        return {}
    value = data["lambda_timeout_s"]
    if type(value) is not int or value < 1:
        raise TestFailure("lambda_timeout_s must be a positive integer")
    return {"AWS_LAMBDA_FUNCTION_TIMEOUT": str(value)}


def environment(values):
    result = {}
    for name, value in values.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise TestFailure(f"invalid environment variable name: {name}")
        if value is None:
            continue
        if not isinstance(value, str) or any(char in value for char in ("\n", "\r", "\0")):
            raise TestFailure(f"{name} requires a single-line environment string")
        result[name] = value
    return result


class Worker:
    def __init__(self, number, run_id, catalog, database, fixtures):
        self.prefix = f"Scenario{run_id}W{number}"
        self.catalog = catalog
        self.database = database
        self.fixtures = fixtures

    def __enter__(self):
        self.resources = ExitStack()
        try:
            directory = self.resources.enter_context(TemporaryDirectory(prefix="discord-scenarios-"))
            self.mock = self.resources.enter_context(MockServer(Path(directory)))
            self.key, self.public_key = generate_ed25519_keypair(Path(directory))
            return self
        except BaseException:
            self.resources.close()
            raise

    def __exit__(self, *exc):
        self.resources.__exit__(*exc)

    def endpoints(self, name):
        base = f"http://{rcon_host_address()}:{self.mock.http_port}"
        if name == "mock":
            return base
        if name == "rcon_host":
            return rcon_host_address()
        if name == "rcon_port":
            return self.mock.rcon_port
        if name.startswith("tls:"):
            return self.mock.tls_url(name.removeprefix("tls:"))
        raise TestFailure(f"unknown template {{{{{name}}}}}")

    def base_env(self):
        endpoint = self.endpoints("mock")
        no_proxy = f"{self.mock.host},{rcon_host_address()},localhost,127.0.0.1"
        return {
            "AWS_REGION": REGION,
            "AWS_DEFAULT_REGION": REGION,
            "AWS_ACCESS_KEY_ID": self.access_key,
            "AWS_SECRET_ACCESS_KEY": "scenario-local-credentials",
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_LAMBDA_ENDPOINT": endpoint,
            "AWS_DYNAMODB_ENDPOINT": endpoint,
            "AWS_SSM_ENDPOINT": endpoint,
            "AWS_SCHEDULER_ENDPOINT": endpoint,
            "DISCORD_PUBLIC_KEY": self.public_key,
            "DISCORD_API_BASE_URL": endpoint + "/discord/api/v10",
            "NITRADO_API_BASE_URL": endpoint + "/nitrado",
            "NITRADO_OAUTH_TOKEN_URL": endpoint + "/nitrado_oauth/oauth/v2/token",
            "NITRADO_OAUTH_IDENTITY_URL": endpoint + "/nitrado_oauth/token",
            "NITRADO_OAUTH_AUTHORIZE_URL": endpoint + "/nitrado_oauth/oauth/v2/auth",
            "CURSEFORGE_API_BASE_URL": endpoint + "/curseforge/v1",
            "STEAM_WORKSHOP_DETAILS_URL": endpoint + "/steam/ISteamRemoteStorage/GetPublishedFileDetails/v1/",
            "STEAM_WORKSHOP_QUERY_URL": endpoint + "/steam/IPublishedFileService/QueryFiles/v1/",
            "http_proxy": endpoint,
            "https_proxy": endpoint,
            "HTTP_PROXY": endpoint,
            "HTTPS_PROXY": endpoint,
            "NO_PROXY": no_proxy,
            "no_proxy": no_proxy,
        }

    def start_database(self):
        with self.db_lock:
            if self.tables_ready:
                return
            if self.database is None:
                raise TestFailure("DynamoDB requires a proxy rule, seed or state expectation")
            for table in self.catalog.tables.values():
                self.database.call(self.access_key, "CreateTable", table)
                self.created_tables.append(table["TableName"])
            self.tables_ready = True

    def proxy(self, operation, raw, authorization):
        self.start_database()
        return self.database.proxy(operation, raw, authorization, self.access_key)

    def container(self, name, overrides):
        if name not in self.catalog.lambdas:
            raise TestFailure(f"unknown forwarded Lambda {name!r}")
        env = environment(self.base_env() | {"AWS_LAMBDA_FUNCTION_NAME": name} | self.templates(self.catalog.env.get(name, {}))
                          | self.scenario_env | overrides)
        if env.get("AWS_ACCESS_KEY_ID") != self.access_key:
            raise TestFailure("AWS_ACCESS_KEY_ID is managed by the scenario runner")
        key = name, hashlib.sha256(json.dumps(env, sort_keys=True).encode()).digest()
        with self.pool_lock:
            if key not in self.pool:
                path = self.catalog.lambdas[name]
                package = self.fixtures.get(name, f"{name}.zip")
                if path.parent == FIXTURES_DIR and name not in self.fixtures:
                    raise TestFailure(f"fixture {name!r} must be named by a step or forward.target")
                self.pool[key] = LambdaContainer(package, env).__enter__()
            return key, self.pool[key]

    def invoke(self, container, event):
        started = time.monotonic()
        status, headers, raw = container.invoke_response(event, self.timeout)
        elapsed_ms = str(int((time.monotonic() - started) * 1000))
        body = decode(raw)
        function_error = headers.get("lambda-runtime-function-error-type") or headers.get("x-amz-function-error")
        if not function_error and isinstance(body, dict) and {"errorMessage", "errorType"} <= body.keys():
            function_error = "Unhandled"
        return {"status": status, "headers": headers, "body": body, "raw": raw, "elapsed_ms": elapsed_ms,
                "function_error": function_error}

    def forward(self, name, event, headers, spec):
        name = spec.get("target", name)
        overrides = game_environment(spec, self.game_key) | runtime_timeout(spec)
        invocation = headers.get("x-amz-invocation-type", "RequestResponse")
        if invocation == "Event":
            with self.queue_lock:
                self.queue.append((name, event, overrides))
            return 202, {}, None
        if invocation == "DryRun":
            return 204, {}, None
        _, container = self.container(name, overrides)
        response = self.invoke(container, event)
        result_headers = {"Content-Type": "application/json"}
        if response["function_error"]:
            result_headers["X-Amz-Function-Error"] = response["function_error"]
        self.forwarded.append({"lambda": name, "event": event, "response": response})
        return response["status"], result_headers, response["raw"]

    def drain_events(self):
        while self.queue:
            if self.deliveries == 100:
                raise TestFailure("too many forwarded Event deliveries")
            self.deliveries += 1
            name, event, overrides = self.queue.popleft()
            _, container = self.container(name, overrides)
            self.event_forwarded.add(len(self.forwarded))
            self.forwarded.append({"lambda": name, "event": event,
                                   "response": self.invoke(container, event)})

    def step(self, step, primary, state):
        delay = step.get("delay_s", 0)
        if type(delay) not in (int, float) or delay < 0 or delay > 60:
            raise TestFailure("step delay_s must be between 0 and 60 seconds")
        if delay:
            time.sleep(delay)
        name = step.get("lambda", primary)
        overrides = game_environment(step, self.game_key) | runtime_timeout(step)
        key, container = self.container(name, overrides)
        event = resolve_event(resolve_request_values(step["event"], state.requests), self.key)
        gate = step.get("kill_at")
        if gate:
            restart = step.get("restart")
            if restart not in {"cold", "stop"}:
                raise TestFailure("kill_at requires restart: cold or stop")
            arrived, release = state.gate(gate)
            with ThreadPoolExecutor(max_workers=1) as invoke:
                result = invoke.submit(self.invoke, container, event)
                try:
                    deadline = time.monotonic() + self.timeout
                    while not arrived.wait(0.02):
                        if result.done():
                            raise TestFailure(f"invoke ended before crash gate {gate!r}: "
                                              f"{result.result()['body']!r}\n{container.logs()}")
                        if time.monotonic() >= deadline:
                            raise TestFailure(f"invoke timed out before crash gate {gate!r}")
                    container.kill()
                    try:
                        result.result(timeout=self.timeout)
                    except (OSError, urllib.error.URLError):
                        pass
                finally:
                    release.set()
            self.prior_logs.append(container.logs())
            container.__exit__(None, None, None)
            del self.pool[key]
            if restart == "stop":
                return {"function_error": "Killed"}
            _, container = self.container(name, overrides)
        elif step.get("restart") == "cold":
            self.prior_logs.append(container.logs())
            container.__exit__(None, None, None)
            del self.pool[key]
            _, container = self.container(name, overrides)
        return self.invoke(container, event)

    def run_scenario(self, scenario, index):
        if scenario.data.get("scaffold"):
            return self.run_scaffold(scenario, index)
        self.access_key = f"{self.prefix}S{index}"
        self.pool = {}
        self.pool_lock = threading.Lock()
        self.db_lock = threading.Lock()
        self.tables_ready = False
        self.created_tables = []
        self.queue = deque()
        self.queue_lock = threading.Lock()
        self.deliveries = 0
        self.forwarded = []
        self.event_forwarded = set()
        self.prior_logs = []
        self.templates = Templates(scenario, int(time.time()), self.endpoints)
        data = self.templates(scenario.data)
        self.game_key = scenario.game.get("game_key", "")
        self.scenario_env = game_environment(data, self.game_key) | runtime_timeout(data)
        self.timeout = data.get("timeout_s", 60)
        if type(self.timeout) not in (float, int) or self.timeout <= 0:
            raise TestFailure("timeout_s must be a positive number")

        seed = data.get("seed", {})
        ssm = {name: value if isinstance(value, str) else json.dumps(value)
               for name, value in seed.get("ssm", {}).items()}
        secrets = set(seed.get("secrets", []))
        for value in seed.get("ssm", {}).values():
            secrets.update(secret_strings(decode(value) if isinstance(value, str) else value))
        secrets.discard("")
        oauth_client_secrets = set()
        for value in seed.get("ssm", {}).values():
            bundle = decode(value) if isinstance(value, str) else value
            if isinstance(bundle, dict) and isinstance(bundle.get("DISCORD_OAUTH_CLIENT_SECRET"), str):
                oauth_client_secrets.add(bundle["DISCORD_OAUTH_CLIENT_SECRET"])
        oauth_client_secrets.discard("")
        state = MockState(data.get("mocks", []), secrets=secrets,
                          discord_v2=seed.get("discord_v2", []), ssm=ssm,
                          proxy=self.proxy, forward=self.forward, oauth_client_secrets=oauth_client_secrets)
        self.mock.state = state
        try:
            if seed.get("dynamodb"):
                self.start_database()
                for table, items in seed["dynamodb"].items():
                    for item in items:
                        self.database.call(self.access_key, "PutItem", {"TableName": table, "Item": item})
            responses = []
            for step in data["steps"]:
                response = self.step(step, data["lambda"], state)
                responses.append(response)
                if (step.get("lambda", data["lambda"]) == "discord-interactions"
                        or (isinstance(step.get("event"), dict)
                            and step["event"].get("__lambdacord_sync") is True)):
                    check_sync_response(response.get("body"), secrets)
                self.drain_events()
            state.close()
            if state.errors:
                raise TestFailure("\n".join(state.errors))
            self.assert_results(data["expect"], responses, state)
        except Exception as exc:
            message = str(exc)
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                message += "\n" + exc.stderr.decode(errors="replace").strip()
            message += "".join(f"\n{error}" for error in state.errors if error not in message)
            for container in self.pool.values():
                logs = container.logs().strip()
                if logs:
                    message += "\nLambda logs:\n" + logs[-4000:]
            for secret in sorted(secrets, key=len, reverse=True):
                message = message.replace(secret, "<seeded secret>")
            raise TestFailure(message) from exc
        finally:
            self.mock.state = None
            try:
                state.close()
                for container in reversed(list(self.pool.values())):
                    container.__exit__(None, None, None)
            finally:
                for table in reversed(self.created_tables):
                    self.database.call(self.access_key, "DeleteTable", {"TableName": table})

    def run_scaffold(self, scenario, index):
        root = REPO_ROOT / "packaged-lambdas"
        root.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="scaffold-", dir=root) as temporary:
            modules = Path(temporary)
            module = modules / "demo"
            module.mkdir()
            (module / "module.manifest.json").write_text('{"name":"demo","commands":"discord.commands.json"}')
            (module / "discord.commands.json").write_text("[]")
            for number, kind in enumerate(("command", "component", "modal", "autocomplete")):
                name = {"command": "discord-cmd-scaffoldcheck", "component": "discord-component-scaffoldcheck",
                        "modal": "discord-modal-scaffoldcheck", "autocomplete": "discord-autocomplete-scaffoldcheck-query"}[kind]
                command = ["python3", str(REPO_ROOT / "scripts/new-lambda.py"), "--modules-root", str(modules),
                           "--module", "demo", "--kind", kind, "--path", "scaffoldcheck"]
                if kind == "autocomplete":
                    command += ["--option", "query"]
                subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
                folder = module / "lambdas" / {"command": "commands", "component": "components",
                                               "modal": "modals", "autocomplete": "autocomplete"}[kind] / name
                source = folder / "main.cpp"
                if kind != "autocomplete":
                    text = source.read_text()
                    needle = '        json message = '
                    injected = ('        if (interaction.value("test_validation", false)) {\n'
                                '            throw MODULE_ERROR("validation", discord_interactions::ErrorCategory::validation, "internal");\n'
                                '        }\n')
                    if needle not in text:
                        raise TestFailure("generated worker has no implementation point")
                    source.write_text(text.replace(needle, injected + needle, 1))
                subprocess.run([str(REPO_ROOT / "scripts/build-lambda.sh"), str(folder)], check=True)
                self.catalog.lambdas[name] = folder
                event = {"application_id": "app", "token": "token", "data": {"options": [
                    {"name": "query", "type": 3, "focused": True, "value": "example"}]}}
                if kind == "autocomplete":
                    data = {"lambda": name, "steps": [{"event": event}], "expect": {
                        "responses": [{"body": {"type": 8, "data": {"choices": [{"name": "example", "value": "example"}]}}}],
                        "requests": []}}
                else:
                    failure = dict(event, test_validation=True)
                    data = {"lambda": name, "mocks": [{"service": "discord", "method": "PATCH",
                        "path": "^/api/v10/webhooks/app/token/messages/@original$", "responses": [
                            {"status": 200}, {"status": 200}, {"status": 400}]}],
                        "steps": [{"event": event}, {"event": failure}, {"event": event}],
                        "expect": {"responses": [{"body": {"ok": True}}, {"body": {"ok": True}},
                                                   {"function_error": "Unhandled"}],
                            "requests": [{"service": "discord", "body": {"content": "", "embeds": [{"description": {"$contains": "TODO"}}]}},
                                         {"service": "discord", "body": {"content": "", "embeds": [{"description": {"$contains": "Something went wrong"}}]}},
                                         {"service": "discord", "status": 400}, {"service": "discord", "status": 400}]}}
                try:
                    self.run_scenario(Scenario(scenario.name + "/" + kind, scenario.path, data, {}), index * 10 + number)
                finally:
                    del self.catalog.lambdas[name]

    def assert_results(self, expected, responses, state):
        if "responses" in expected:
            check(responses, expected["responses"], "Lambda responses")
        if "requests" in expected:
            check_requests(state.requests, expected["requests"])
        if "forwarded" in expected and not isinstance(expected["forwarded"], list):
            raise TestFailure("expect.forwarded must be a list")
        if "forwarded" in expected:
            check(self.forwarded, expected["forwarded"], "forwarded Lambda invocations")
        declared = expected.get("forwarded", [])
        for index in self.event_forwarded:
            invocation = self.forwarded[index]
            error = invocation["response"]["function_error"]
            if error and (index >= len(declared) or not isinstance(declared[index], dict)
                          or not isinstance(declared[index].get("response"), dict)
                          or "function_error" not in declared[index]["response"]
                          or not matches(error, declared[index]["response"]["function_error"])):
                raise TestFailure(f"unexpected forwarded Event function error in {invocation['lambda']}: {error}")
        if "logs" in expected:
            logs = "\n".join([*self.prior_logs, *(c.logs() for c in self.pool.values())])
            check(logs, expected["logs"], "Lambda logs")
        if expected.get("dynamodb"):
            self.start_database()
            for table, pattern in expected["dynamodb"].items():
                items = list(self.database.scan(self.access_key, table))
                if isinstance(pattern, list):
                    check(len(items), len(pattern), f"{table} item count")
                    for item in pattern:
                        check(items, {"$contains": item}, f"{table} items")
                else:
                    check(items, pattern, f"{table} items")


def secret_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from secret_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from secret_strings(item)


def needs_database(scenario):
    data = scenario.data
    return (data.get("seed", {}).get("dynamodb") or data["expect"].get("dynamodb")
            or any(rule.get("service") == "dynamodb" for rule in data.get("mocks", [])))


def scenario_functions(catalog, scenarios):
    names = set()
    for scenario in scenarios:
        def resolve_game(value):
            return re.sub(r"\{\{(game\.[^{}]+)\}\}",
                          lambda match: str(game_lookup(scenario.game, match[1])), value)
        names.add(catalog.function(scenario.data["lambda"], scenario))
        for step in scenario.data["steps"]:
            if "lambda" in step:
                names.add(catalog.function(step["lambda"], scenario))
        for rule in scenario.data.get("mocks", []):
            for response in rule.get("responses", [rule]):
                target = resolve_game(response.get("target", ""))
                if "{{" in target:
                    names.update(catalog.lambdas)
                elif target in catalog.lambdas:
                    names.add(target)
                if rule.get("service") == "lambda" and response.get("forward"):
                    # A regex may forward to multiple fixture targets.
                    pattern = resolve_game(rule["path"])
                    if "{{" in pattern:
                        names.update(catalog.lambdas)
                        continue
                    path = re.compile(pattern)
                    names.update(name for name in catalog.lambdas if path.search(
                        f"/2015-03-31/functions/{name}/invocations"
                    ))
    return names
