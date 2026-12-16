"""HARNESS checks verify the scenario runner and its boundary mocks."""
import json
import socket
import socketserver
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/lib"))

from .lib.dynamodb import DynamoLocal, credentials
from .lib.mock_server import MOCK_BACKLOG, SERVICES, HttpServer, MockServer, MockState, TcpServer
from .lib import cache, discord, runtime, scenario, worker
from .lib.assertions import check_requests, matches


def stub_catalog(**values):
    return SimpleNamespace(**({'tables': {}, 'services': SERVICES, 'mock_env': {}} | values))


@pytest.mark.parametrize("server_class", [HttpServer, TcpServer])
def test_mock_listeners_queue_connection_bursts(server_class):
    with server_class(("127.0.0.1", 0), socketserver.BaseRequestHandler) as listener:
        clients = []
        try:
            for _ in range(64):
                clients.append(socket.create_connection(listener.server_address, timeout=1))
        finally:
            for client in clients:
                client.close()


def test_every_mock_listener_uses_the_large_backlog(tmp_path):
    with MockServer(tmp_path) as mock:
        mock.tls_url("discord")
        assert len(mock.listeners) == 3
        assert all(listener.request_queue_size == MOCK_BACKLOG for listener in mock.listeners)


def test_invocation_records_elapsed_milliseconds(monkeypatch):
    times = iter((10.0, 10.125))
    monkeypatch.setattr(worker.time, "monotonic", lambda: next(times))
    instance = worker.Worker.__new__(worker.Worker)
    instance.timeout = 5
    container = SimpleNamespace(invoke_response=lambda event, timeout: (200, {}, '{"ok":true}'))
    assert instance.invoke(container, {})["elapsed_ms"] == "125"


def test_captured_integer_bounds():
    pattern = {"$regex_integer_between": {"pattern": r"form:(\d+)", "bounds": [100, 110]}}
    assert matches("form:105", pattern)
    assert not matches("form:111", pattern)
    assert not matches("form:bad", pattern)


def test_utc_datetime_bounds():
    pattern = {"$datetime_between": {"format": "at(%Y-%m-%dT%H:%M:%S)", "bounds": [0, 60]}}
    assert matches("at(1970-01-01T00:00:30)", pattern)
    assert not matches("at(1970-01-01T00:01:01)", pattern)
    assert not matches("not a time", pattern)


def test_proxy_before_applies_a_competing_write(tmp_path):
    access = "ScenarioConflict"
    with DynamoLocal() as database, MockServer(tmp_path) as server:
        database.call(access, "CreateTable", {
            "TableName": "conflict-test",
            "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
            "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
        })
        item = {"pk": {"S": "one"}, "value": {"S": "concurrent"}}
        server.state = MockState([{
            "service": "dynamodb", "method": "POST", "path": "^/PutItem$",
            "proxy_before": {"operation": "PutItem", "body": {"TableName": "conflict-test", "Item": item}},
            "status": 400, "body": {"__type": "ConditionalCheckFailedException"},
        }], proxy=lambda *args: database.proxy(*args, access))
        headers = {"X-Amz-Target": "DynamoDB_20120810.PutItem",
                   "Content-Type": "application/x-amz-json-1.0", "Authorization": credentials(access)}
        status, _ = request(server, "/", {"TableName": "conflict-test", "Item": item}, headers)
        assert status == 400
        assert database.call(access, "GetItem", {"TableName": "conflict-test", "Key": {"pk": {"S": "one"}}})["Item"] == item


def test_ordered_requests_match_a_subsequence():
    requests = [{"path": "/first"}, {"path": "/other"}, {"path": "/last"}]
    check_requests(requests, {"ordered": [{"path": "/first"}, {"path": "/last"}]})
    with pytest.raises(runtime.TestFailure, match="ordered request not found"):
        check_requests(requests, {"ordered": [{"path": "/last"}, {"path": "/first"}]})


def test_request_fields_can_be_compared_across_retries():
    requests = [{"body": {"nonce": "one"}}, {"body": {"nonce": "one"}}]
    rule = {"same": [{"match": {}, "path": "body.nonce", "count": 2}]}
    check_requests(requests, rule)
    requests[1]["body"]["nonce"] = "two"
    with pytest.raises(runtime.TestFailure, match="request values differ"):
        check_requests(requests, rule)


def test_rcon_host_uses_docker_ipv4_gateway(monkeypatch):
    monkeypatch.setattr(runtime, "run", lambda args: SimpleNamespace(
        stdout=b"::1 localhost\n192.0.2.1 host.docker.internal\n2001:db8::1 host.docker.internal\n"))
    runtime.rcon_host_address.cache_clear()
    try:
        assert runtime.rcon_host_address() == "192.0.2.1"
    finally:
        runtime.rcon_host_address.cache_clear()


def test_invoked_steps_and_families_cover_lambdas_and_gaps_fail(tmp_path, monkeypatch):
    root = tmp_path
    (root / "src/lambdas").mkdir(parents=True)
    (root / "tests/scenarios").mkdir(parents=True)
    fixtures = root / "fixtures"
    fixtures.mkdir()
    module = root / "module"
    base = module / "tests/scenarios"
    base.mkdir(parents=True)
    (base / "families.json").write_text("{}")
    (base / "covered.json").write_text(json.dumps({"lambda": "poller-test", "steps": [{}], "expect": {}}))
    modules = [{"dir": module, "manifest": {"name": "test", "lambdas": [
        "lambdas/poller-test", "lambdas/discord-cmd-pending"]}}]
    monkeypatch.setattr(scenario, "REPO_ROOT", root)
    monkeypatch.setattr(scenario, "FIXTURES_DIR", fixtures)
    monkeypatch.setattr(scenario, "discover_modules", lambda *args: modules)
    with pytest.raises(runtime.TestFailure, match="discord-cmd-pending"):
        scenario.Catalog()
    (base / "covered.json").write_text(json.dumps({
        "lambda": "poller-test", "steps": [{"lambda": "discord-cmd-pending"}], "expect": {}}))
    scenario.Catalog()
    (base / "covered.json").write_text(json.dumps({"lambda": "poller-test", "steps": [{}], "expect": {}}))
    (base / "families.json").write_text(json.dumps({"poller-test": ["discord-cmd-pending"]}))
    scenario.Catalog()
    root_lambda = root / "src/lambdas/root-missing"
    root_lambda.mkdir()
    (root_lambda / "main.cpp").write_text("")
    with pytest.raises(runtime.TestFailure, match="root-missing"):
        scenario.Catalog()


def request(server, path, payload=None, headers=None):
    url = f"http://127.0.0.1:{server.http_port}{path}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode() if payload is not None else None,
                                 headers=headers or {})
    try:
        response = urllib.request.urlopen(req, timeout=5)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.read()


def test_unmatched_requests_fail_the_scenario(tmp_path):
    with MockServer(tmp_path, services={*SERVICES, "demo"}) as server:
        server.state = MockState([])
        status, _ = request(server, "/demo/ping")
        assert status == 500
        assert server.state.errors == ["unmatched outbound call: demo GET /ping"]


def test_response_sequence_injects_a_connection_reset(tmp_path):
    rules = [{"service": "demo", "method": "GET", "path": "^/ping$",
              "responses": [{"fault": "reset"}, {"body": {"status": "success"}}]}]
    with MockServer(tmp_path, services={*SERVICES, "demo"}) as server:
        server.state = MockState(rules, services={*SERVICES, "demo"})
        with pytest.raises((OSError, urllib.error.URLError)):
            request(server, "/demo/ping")
        assert request(server, "/demo/ping") == (200, b'{"status": "success"}')
        assert server.state.errors == []


def test_dynamodb_proxy_throttles_only_the_second_matching_operation(tmp_path):
    first, second = "ScenarioTestFirst", "ScenarioTestSecond"
    rules = [
        {"service": "dynamodb", "method": "POST", "path": "^/ListTables$", "nth": 2,
         "status": 400, "body": {"__type": "ProvisionedThroughputExceededException"}},
        {"service": "dynamodb", "method": "POST", "path": "^/ListTables$", "nth": 3,
         "status": 500, "body": {"__type": "InternalServerError"}},
        {"service": "dynamodb", "method": "POST", "path": "^/ListTables$", "proxy": True},
    ]
    with DynamoLocal() as database, MockServer(tmp_path) as server:
        database.call(first, "CreateTable", {
            "TableName": "proxy-test",
            "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
            "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
            "ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
        })
        assert database.call(second, "ListTables", {})["TableNames"] == []
        server.state = MockState(rules, proxy=lambda *args: database.proxy(*args, first))
        headers = {"X-Amz-Target": "DynamoDB_20120810.ListTables",
                   "Content-Type": "application/x-amz-json-1.0", "Authorization": credentials(first)}
        status, body = request(server, "/", {}, headers)
        assert status == 200 and json.loads(body)["TableNames"] == ["proxy-test"]
        status, body = request(server, "/", {}, headers)
        assert status == 400 and json.loads(body)["__type"] == "ProvisionedThroughputExceededException"
        status, body = request(server, "/", {}, headers)
        assert status == 500 and json.loads(body)["__type"] == "InternalServerError"
        status, body = request(server, "/", {}, headers)
        assert status == 200 and json.loads(body)["TableNames"] == ["proxy-test"]
        assert server.state.errors == []


@pytest.mark.parametrize('fail', [False, True])
def test_scenario_cleans_its_dynamodb_tables(tmp_path, fail):
    table = {
        'TableName': 'cleanup-test',
        'KeySchema': [{'AttributeName': 'pk', 'KeyType': 'HASH'}],
        'AttributeDefinitions': [{'AttributeName': 'pk', 'AttributeType': 'S'}],
        'ProvisionedThroughput': {'ReadCapacityUnits': 1, 'WriteCapacityUnits': 1},
    }
    data = {
        'lambda': 'fixture',
        'seed': {'dynamodb': {'cleanup-test': [{'pk': {'S': 'one'}}]}},
        'steps': [{'event': {}}],
        'expect': {'responses': [{'body': {'ok': True}}]},
    }
    with DynamoLocal() as database:
        instance = worker.Worker(0, 'cleanup', stub_catalog(tables={'cleanup-test': table}), database, {})
        instance.mock = SimpleNamespace(state=None)
        if fail:
            def step(*_):
                raise runtime.TestFailure('intentional scenario failure')
        else:
            def step(*_):
                return {'body': {'ok': True}}
        instance.step = step
        case = scenario.Scenario('cleanup', tmp_path / 'cleanup.json', data, {})
        if fail:
            with pytest.raises(runtime.TestFailure, match='intentional scenario failure'):
                instance.run_scenario(case, 0)
        else:
            instance.run_scenario(case, 0)
        assert database.call(instance.access_key, 'ListTables', {})['TableNames'] == []



def test_http_mocks_use_ipv4_gateway(monkeypatch):
    monkeypatch.setattr(worker, 'rcon_host_address', lambda: '192.0.2.1')
    instance = worker.Worker.__new__(worker.Worker)
    instance.catalog = stub_catalog(mock_env={'DEMO_API_BASE_URL': '{{mock}}/demo'})
    instance.mock = SimpleNamespace(host='host.docker.internal', http_port=1234, rcon_port=4321)
    instance.access_key = 'ScenarioTest'
    instance.public_key = 'public-key'
    assert instance.endpoints('mock') == 'http://192.0.2.1:1234'
    assert '192.0.2.1' in instance.base_env()['NO_PROXY'].split(',')
    assert instance.base_env()['DEMO_API_BASE_URL'] == 'http://192.0.2.1:1234/demo'


@pytest.mark.parametrize('field, value', [('custom_id', 'x' * 101), ('value', 'x' * 4001), ('max_length', 5000)])
@pytest.mark.parametrize('wrap', [lambda item: {'type': 1, 'components': [item]},
                                  lambda item: {'type': 18, 'label': 'Name', 'component': item}], ids=['row', 'label'])
def test_modal_limits_apply_to_wrapped_inputs(wrap, field, value):
    item = {'type': 4, 'custom_id': 'name', 'style': 1}
    discord.check_modal({'title': 'Form', 'custom_id': 'form', 'components': [wrap(item)]})
    with pytest.raises(runtime.TestFailure):
        discord.check_modal({'title': 'Form', 'custom_id': 'form', 'components': [wrap(item | {field: value})]})


def test_module_mocks_are_declared_by_the_module(tmp_path):
    catalog = scenario.Catalog.__new__(scenario.Catalog)
    catalog.services, catalog.mock_env = set(SERVICES), {}
    path = tmp_path / 'mocks.json'
    catalog.load_mocks(path)
    assert catalog.services == SERVICES
    with pytest.raises(runtime.TestFailure, match='unknown mock service'):
        MockState([{'service': 'demo', 'method': 'GET', 'path': '/'}], services=catalog.services)
    path.write_text(json.dumps({'services': ['demo'], 'env': {'DEMO_URL': '{{mock}}/demo'}}))
    catalog.load_mocks(path)
    MockState([{'service': 'demo', 'method': 'GET', 'path': '/'}], services=catalog.services)
    assert catalog.mock_env == {'DEMO_URL': '{{mock}}/demo'}
    path.write_text(json.dumps({'env': {'DEMO_URL': '{{mock}}/other'}}))
    with pytest.raises(runtime.TestFailure, match='conflicting mock endpoints'):
        catalog.load_mocks(path)
    path.write_text(json.dumps({'service': ['demo']}))
    with pytest.raises(runtime.TestFailure, match='may only contain'):
        catalog.load_mocks(path)


def run_stub_scenario(tmp_path, data, response, forwarded=False):
    instance = worker.Worker(0, 'wiring', stub_catalog(), None, {})
    instance.mock = SimpleNamespace(state=None)
    def step(*_):
        if forwarded:
            instance.queue.append(('broken', {}, {}))
        return {'body': response}
    instance.step = step
    instance.container = lambda *args: (None, object())
    instance.invoke = lambda *args: {'function_error': 'Unhandled'}
    instance.run_scenario(scenario.Scenario('wiring', tmp_path / 'case.json', data, {}), 0)


@pytest.mark.parametrize('payload, message', [
    ({'type': 7, 'data': {'content': 'bad'}}, 'requires one to ten embeds'),
    ({'type': 4, 'data': {'embeds': [{'title': 'secret'}]}}, 'seeded secret'),
    ({'type': 9, 'data': {'title': 'x' * 46, 'custom_id': 'id', 'components': [{}]}}, 'modal title'),
    ({'type': 9, 'data': {'title': '', 'custom_id': 'id', 'components': [{}]}}, 'modal title'),
    ({'type': 9, 'data': {'title': 'Title', 'custom_id': '', 'components': [{}]}}, 'modal custom_id'),
    ({'type': 9, 'data': {'title': 'Title', 'custom_id': 'id', 'components': []}}, 'one to five rows'),
])
def test_sync_response_invariants(tmp_path, payload, message):
    data = {'lambda': 'fixture', 'seed': {'secrets': ['secret']},
            'steps': [{'event': {'__lambdacord_sync': True}}], 'expect': {}}
    with pytest.raises(runtime.TestFailure, match=message):
        run_stub_scenario(tmp_path, data, payload)


def test_string_event_is_not_treated_as_sync(tmp_path):
    data = {"lambda": "fixture", "steps": [{"event": "invalid JSON"}], "expect": {}}
    run_stub_scenario(tmp_path, data, {})


def test_forwarded_event_error_requires_explicit_expectation(tmp_path):
    data = {'lambda': 'fixture', 'steps': [{'event': {}}], 'expect': {}}
    with pytest.raises(runtime.TestFailure, match='unexpected forwarded Event'):
        run_stub_scenario(tmp_path, data, {}, forwarded=True)
    data['expect'] = {'forwarded': [{'response': {'function_error': 'Unhandled'}}]}
    run_stub_scenario(tmp_path, data, {}, forwarded=True)
    data['expect'] = {'forwarded': {}}
    with pytest.raises(runtime.TestFailure, match='expect.forwarded must be a list'):
        run_stub_scenario(tmp_path, data, {}, forwarded=True)


def test_request_resolver():
    requests = [{'path': '/one', 'body': {'value': 'found'}}]
    ref = {'$request': {'match': {'path': '/one'}, 'path': ['body', 'value']}}
    assert worker.resolve_request_values(ref, requests) == 'found'
    ref['$request']['match']['path'] = '/missing'
    with pytest.raises(runtime.TestFailure, match='found 0'):
        worker.resolve_request_values(ref, requests)
    ref['$request']['match']['path'] = '/one'
    ref['$request']['path'] = ['body', 'missing']
    with pytest.raises(runtime.TestFailure, match='field missing'):
        worker.resolve_request_values(ref, requests)


def test_seeded_ssm_requires_decryption(tmp_path):
    with MockServer(tmp_path) as server:
        server.state = MockState([], ssm={"/secret": "value"})
        headers = {"X-Amz-Target": "AmazonSSM.GetParameter", "Content-Type": "application/x-amz-json-1.0"}
        assert request(server, "/", {"Name": "/secret"}, headers)[0] == 400
        assert "WithDecryption=true" in server.state.errors[0]
        assert request(server, "/", {"Name": "/secret", "WithDecryption": True}, headers)[0] == 200


def test_runner_sweeps_orphaned_containers():
    import os
    import subprocess
    label = 'lambdacord.scenario.pid'
    containers = []
    try:
        for pid, start, host in (('2147483647', 'old', runtime.host_id()),
                                 (str(os.getpid()), runtime.process_start(os.getpid()), runtime.host_id()),
                                 (str(os.getpid()), 'old', runtime.host_id()),
                                 ('2147483647', 'old', 'another-host')):
            container = subprocess.check_output([
                'docker', 'create', '--label', f'{label}={pid}', '--label', f'lambdacord.scenario.host={host}',
                '--label', f'lambdacord.scenario.start={start}', 'amazon/dynamodb-local:2.6.1'
            ], text=True).strip()
            containers.append(container)
        runner = Path(__file__).with_name('run.py')
        subprocess.run([sys.executable, str(runner), '--root-only', '--scenario', 'not-a-scenario'],
                       capture_output=True, check=False)
        assert subprocess.run(['docker', 'inspect', containers[0]], capture_output=True).returncode != 0
        assert subprocess.run(['docker', 'inspect', containers[1]], capture_output=True).returncode == 0
        assert subprocess.run(['docker', 'inspect', containers[2]], capture_output=True).returncode != 0
        assert subprocess.run(['docker', 'inspect', containers[3]], capture_output=True).returncode == 0
    finally:
        subprocess.run(['docker', 'rm', '-f', *containers], capture_output=True, check=False)


def test_sweep_keeps_a_live_run_labelled_under_another_locale_and_zone(monkeypatch):
    import os
    import subprocess
    if Path('/proc/self/stat').exists():
        pytest.skip('labels come from /proc on Linux')

    def started(locale):
        return subprocess.run(['ps', '-o', 'lstart=', '-p', str(os.getpid())], capture_output=True, text=True,
                              env=os.environ | {'LC_ALL': locale, 'TZ': 'UTC0'}).stdout
    # The en_US locale prints ps dates exactly as C does on macOS, so only another language proves the pin.
    if started('de_DE.UTF-8') == started('C'):
        pytest.skip('the de_DE.UTF-8 locale is unavailable')
    code = ('import sys; sys.path.insert(0, sys.argv[1]); from lib.runtime import process_start; '
            'print(process_start(int(sys.argv[2])))')
    label = subprocess.run([sys.executable, '-c', code, str(Path(__file__).parent), str(os.getpid())],
                           env=os.environ | {'TZ': 'Asia/Tokyo', 'LC_ALL': 'C'},
                           capture_output=True, text=True, check=True).stdout.strip()
    assert label
    monkeypatch.setenv('TZ', 'America/Adak')
    monkeypatch.setenv('LC_ALL', 'de_DE.UTF-8')
    labels = {runtime.SCENARIO_LABEL: str(os.getpid()), 'lambdacord.scenario.host': runtime.host_id(),
              'lambdacord.scenario.start': label}
    removed = []

    def docker(cmd, check=True, **_):
        if cmd[:2] == ['docker', 'ps']:
            return SimpleNamespace(stdout=b'live\n', returncode=0)
        if cmd[:2] == ['docker', 'inspect']:
            return SimpleNamespace(stdout=('live ' + json.dumps(labels)).encode(), returncode=0)
        removed.append(cmd)
        return SimpleNamespace(stdout=b'', returncode=0)
    monkeypatch.setattr(runtime, 'run', docker)
    runtime.remove_scenario_containers()
    assert removed == []


@pytest.mark.parametrize('sig', [2, 15])
def test_runner_signal_removes_containers(sig, tmp_path):
    import signal
    import subprocess
    code = '''
import subprocess
import time
import sys
import threading
from types import SimpleNamespace
sys.path.insert(0, 'tests/scenarios')
from lib.runtime import scenario_labels, setup_container_cleanup
from tests.scenarios import run as runner
class FakeWorker:
    def __init__(self, *args): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def run_scenario(self, case, index):
        with open(sys.argv[1], 'a') as output:
            output.write(case.name + '\\n')
        time.sleep(2)
runner.Worker = FakeWorker
setup_container_cleanup()
container = subprocess.check_output(["docker", "run", "-d", *scenario_labels(),
                                     "amazon/dynamodb-local:2.6.1"], text=True).strip()
thread = threading.Thread(target=runner.run_worker, args=(0, 'run', None, None, None,
    [SimpleNamespace(name='first'), SimpleNamespace(name='second')], {}))
thread.start()
while not __import__('os').path.exists(sys.argv[1]): time.sleep(0.01)
print(container, flush=True)
while True:
    time.sleep(1)
'''
    trace = tmp_path / 'started'
    child = subprocess.Popen([sys.executable, '-c', code, str(trace)], stdout=subprocess.PIPE, text=True)
    container = ''
    try:
        container = child.stdout.readline().strip()
        assert container
        child.send_signal(signal.Signals(sig))
        assert child.wait(timeout=30) == 128 + sig
        assert trace.read_text().splitlines() == ['first']
        assert subprocess.run(['docker', 'inspect', container], capture_output=True).returncode != 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        if container:
            subprocess.run(['docker', 'rm', '-f', container], capture_output=True, check=False)


def fake_ci_root(tmp_path):
    import os
    import shutil

    root = tmp_path / 'repo'
    for directory in ('scripts/lib', 'tests/scenarios/lib', 'tests/unit/python', 'src/lambdas/dummy', 'bin', 'scripts/static'):
        (root / directory).mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[2]
    shutil.copy(source / 'scripts/ci-pipeline.py', root / 'scripts/ci-pipeline.py')
    shutil.copy(source / 'scripts/lib/job_count.py', root / 'scripts/lib/job_count.py')
    shutil.copy(source / 'scripts/lib/discord_modules.py', root / 'scripts/lib/discord_modules.py')
    shutil.copy(source / 'scripts/lib/ci_archive.py', root / 'scripts/lib/ci_archive.py')
    (root / 'tests/scenarios/lib/__init__.py').write_text('')
    (root / 'tests/scenarios/lib/scenario.py').write_text(
        'from pathlib import Path\n'
        'class Catalog:\n'
        '    def __init__(self, *args, **kwargs):\n'
        '        self.lambdas = {"dummy": Path(__file__).resolve().parents[3] / "src/lambdas/dummy"}\n')
    (root / 'tests/unit/python/test_dummy.py').write_text('def test_dummy():\n    pass\n')
    (root / 'tests/scenarios/harness_test.py').write_text('def test_dummy():\n    pass\n')
    (root / 'scripts/static/run-checks.py').write_text('import os\nwith open(os.environ["TRACE_FILE"], "a") as f: print("baseline", *(__import__("sys").argv[1:]), file=f)\n')
    (root / 'scripts/affected.py').write_text('print(\'{"scenarios": {}, "analysis": {}, "fuzz": {}}\')\n')
    (root / 'tests/scenarios/run.py').write_text(
        'import os, sys\n'
        'with open(os.environ["TRACE_FILE"], "a") as output:\n'
        '    print("scenario", *sys.argv[1:], "valgrind=" + str("valgrind" in os.environ.get("DISCORD_TEST_CONTAINER_CMD", "")), file=output)\n')
    for name, body in {
        'scripts/build-lambda.sh': 'exit 0',
        'scripts/pre-commit-static-checks.sh': 'echo static >> "$TRACE_FILE"',
        'bin/docker': 'exit 0',
    }.items():
        path = root / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
    trace = root / 'trace'
    env = os.environ | {'TRACE_FILE': str(trace), 'PATH': str(root / 'bin') + os.pathsep + os.environ['PATH'],
                        'LAMBDA_SKIP_IMAGE_BUILD': '1', 'CI_SCENARIO_JOBS': '1', 'LAMBDA_BUILD_JOBS': '1',
                        'DISCORD_TEST_CONTAINER_CMD': ''}
    env.pop('GITHUB_OUTPUT', None)
    return root, env, trace


def test_ci_nightly_runs_fresh_static_and_valgrind(tmp_path):
    import subprocess
    root, env, trace = fake_ci_root(tmp_path)
    command = [sys.executable, str(root / 'scripts/ci-pipeline.py'), '--root-only', '--base', 'all']
    subprocess.run([*command, '--nightly'], cwd=root, env=env, capture_output=True, check=True)
    nightly = trace.read_text().splitlines()
    assert len(nightly) == 4 and '--scenario root/framework/ping' in nightly[0] and 'valgrind=True' in nightly[0]
    assert '--coverage' in nightly[1] and '--rerun' in nightly[1] and 'valgrind=False' in nightly[1]
    assert nightly[2:] == ['static', 'baseline --check-baseline --root-only']
    trace.unlink()
    subprocess.run(command, cwd=root, env=env, capture_output=True, check=True)
    assert trace.read_text().splitlines()[-1] == 'static'


def test_build_stage_plans_when_no_plan_exists(tmp_path):
    import subprocess
    root, env, _ = fake_ci_root(tmp_path)
    result = subprocess.run([sys.executable, str(root / 'scripts/ci-pipeline.py'), '--root-only', '--stage', 'build'],
                            cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads((root / 'packaged-lambdas/ci-plan.json').read_text())['stale_zips'] == ['dummy']


def test_static_baseline_tightening_checks_union(tmp_path):
    import shutil
    import subprocess
    root = tmp_path / 'repo'
    static = root / 'scripts/static'
    reports = root / 'packaged-lambdas/analysis'
    static.mkdir(parents=True)
    reports.mkdir(parents=True)
    shutil.copy(Path(__file__).resolve().parents[2] / 'scripts/static/run-checks.py', static)
    (static / 'baseline.json').write_text(json.dumps([{'file': 'a.cpp', 'check': 'warning', 'count': 2}]))
    (reports / 'one.json').write_text(json.dumps([['a.cpp', 'warning', 1, 1]]))
    (reports / 'two.json').write_text(json.dumps([['a.cpp', 'warning', 1, 1], ['a.cpp', 'warning', 2, 1]]))
    command = [sys.executable, str(static / 'run-checks.py'), '--check-baseline']
    assert subprocess.run(command, capture_output=True).returncode == 0
    (reports / 'two.json').write_text('[]')
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1 and '1 findings, baseline 2' in result.stderr
    (static / 'baseline.json').write_text(json.dumps([{'file': 'src/include/shared.hpp', 'check': 'warning', 'count': 1}]))
    module = root / 'modules/demo'
    module.mkdir(parents=True)
    (module / 'static-baseline.json').write_text(json.dumps([{'file': 'a.cpp', 'check': 'warning', 'count': 1}]))
    assert subprocess.run([*command, '--root-only'], capture_output=True).returncode == 0
    assert subprocess.run([*command, '--partial'], capture_output=True).returncode == 0
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1 and 'modules/demo/a.cpp: warning: 0 findings, baseline 1' in result.stderr
    (reports / 'one.json').write_text(json.dumps([['modules/demo/a.cpp', 'warning', 1, 1], ['src/b.cpp', 'warning', 1, 1]]))
    assert subprocess.run([*command[:2], '--write-baseline'], capture_output=True).returncode == 0
    assert json.loads((module / 'static-baseline.json').read_text()) == [{'file': 'a.cpp', 'check': 'warning', 'count': 1}]
    assert json.loads((static / 'baseline.json').read_text()) == [{'file': 'src/b.cpp', 'check': 'warning', 'count': 1}]
    assert subprocess.run(command, capture_output=True).returncode == 0


def test_scenario_cache_distinguishes_names(tmp_path, monkeypatch):
    path = tmp_path / "case.json"
    path.write_text("{}")
    monkeypatch.setattr(cache, "scenario_functions", lambda *args: set())
    first = scenario.Scenario("first", path, {}, {})
    second = scenario.Scenario("second", path, {}, {})
    assert cache.key(None, first) != cache.key(None, second)


@pytest.mark.parametrize('game, expected', [('first', 'enabled'), ('second', 'default')])
def test_game_environment_and_runtime_timeout_reach_container(tmp_path, game, expected):
    data = {'lambda': 'fixture', 'env': {'MODE': 'default'},
            'env_by_game': {'first': {'MODE': 'enabled'}}, 'lambda_timeout_s': 9,
            'steps': [{'event': {}, 'lambda_timeout_s': 5,
                       'env_by_game': {'first': {'STEP_MODE': 'step-first'}}}], 'expect': {}}
    instance = worker.Worker(0, 'game-env', stub_catalog(), None, {})
    instance.mock = SimpleNamespace(state=None)
    instance.key = None
    observed = []
    def container(name, overrides):
        observed.append((name, instance.scenario_env | overrides))
        return None, object()
    instance.container = container
    instance.invoke = lambda *_: {'body': {'ok': True}}
    instance.run_scenario(scenario.Scenario('game-env', tmp_path / 'case.json', data, {'game_key': game}), 0)
    expected_env = {'MODE': expected, 'AWS_LAMBDA_FUNCTION_TIMEOUT': '5'}
    if game == 'first':
        expected_env['STEP_MODE'] = 'step-first'
    assert observed == [('fixture', expected_env)]


@pytest.mark.parametrize('path, fields, status', [
    ('/api/oauth2/token', {'client_secret': 'oauth-secret', 'code': 'ok'}, 200),
    ('/api/oauth2/token', {'client_secret': 'oauth-secret', 'code': 'other-secret'}, 400),
    ('/api/oauth2/token', {'client_secret': 'oauth-secret', 'code': 'oauth-secret'}, 400),
    ('/api/oauth2/token', {'client_secret': 'other-secret', 'code': 'ok'}, 400),
    ('/api/oauth2/token', [('client_secret', 'other-secret'), ('client_secret', 'oauth-secret')], 400),
    ('/api/v10/channels/1/messages', {'client_secret': 'oauth-secret'}, 400),
])
def test_discord_oauth_client_secret_is_confined_to_token_exchange(tmp_path, path, fields, status):
    from urllib.parse import urlencode
    rules = [{'service': 'discord', 'method': 'POST', 'path': '.*', 'status': 200}]
    with MockServer(tmp_path) as server:
        server.state = MockState(rules, secrets={'oauth-secret', 'other-secret'},
                                 oauth_client_secrets={'oauth-secret'})
        req = urllib.request.Request(f'http://127.0.0.1:{server.http_port}/discord{path}',
                                     data=urlencode(fields).encode(),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
        try:
            result = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as error:
            result = error
        with result:
            assert result.status == status
        assert server.state.errors == ([] if status == 200 else ['seeded secret in Discord request body'])


def test_forwarded_game_environment_and_timeout():
    import threading
    from collections import deque
    instance = worker.Worker.__new__(worker.Worker)
    instance.game_key = 'ase'
    instance.queue = deque()
    instance.queue_lock = threading.Lock()
    status, _, _ = instance.forward('fixture', {}, {'x-amz-invocation-type': 'Event'}, {
        'env': {'BASE': 'yes'}, 'env_by_game': {'ase': {'GAME': 'ase'}}, 'lambda_timeout_s': 7})
    assert status == 202
    assert instance.queue.popleft() == ('fixture', {}, {'BASE': 'yes', 'GAME': 'ase',
                                                         'AWS_LAMBDA_FUNCTION_TIMEOUT': '7'})


def test_oauth_secret_exception_requires_a_form_body(tmp_path):
    rules = [{'service': 'discord', 'method': 'POST', 'path': '.*', 'status': 200}]
    with MockServer(tmp_path) as server:
        server.state = MockState(rules, secrets={'oauth-secret', 'other-secret'},
                                 oauth_client_secrets={'oauth-secret'})
        raw = b'{"client_secret":"oauth-secret","code":"other-secret","code":"ok"}'
        req = urllib.request.Request(f'http://127.0.0.1:{server.http_port}/discord/api/oauth2/token',
                                     data=raw, headers={'Content-Type': 'application/json'})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(req, timeout=5)
        assert error.value.code == 400
        assert server.state.errors == ['seeded secret in Discord request body']


def test_discord_oauth_accepts_encoded_client_secret(tmp_path):
    from urllib.parse import urlencode
    secret = 'oauth+secret/=?'
    rules = [{'service': 'discord', 'method': 'POST', 'path': '.*', 'status': 200}]
    with MockServer(tmp_path) as server:
        server.state = MockState(rules, secrets={secret}, oauth_client_secrets={secret})
        req = urllib.request.Request(f'http://127.0.0.1:{server.http_port}/discord/api/oauth2/token',
                                     data=urlencode({'client_secret': secret, 'code': 'ok'}).encode(),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(req, timeout=5) as response:
            assert response.status == 200
        assert server.state.errors == []


def isolated_git_env():
    import os
    return os.environ | {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'Test',
                         'GIT_AUTHOR_EMAIL': 'test@example.com', 'GIT_COMMITTER_NAME': 'Test',
                         'GIT_COMMITTER_EMAIL': 'test@example.com'}


def archive_git(repo, *args, env=None):
    import subprocess
    return subprocess.run(['git', '-C', str(repo), *args], env=env or isolated_git_env(), check=True,
                          capture_output=True, text=True).stdout.strip()


def run_archiver(root, archive, *args):
    import subprocess
    script = Path(__file__).resolve().parents[2] / 'scripts/lib/ci_archive.py'
    return subprocess.run([sys.executable, str(script), str(root), str(archive), *args], env=isolated_git_env(),
                          capture_output=True)


def shipped_objects(repo):
    """Return every object in the shipped store and the set reachable from its refs and index."""
    import subprocess
    env = isolated_git_env()
    stored = archive_git(repo, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname)').split()
    reachable = {line.split()[0] for line in archive_git(repo, 'rev-list', '--objects', '--all', '--indexed-objects').splitlines()}
    contents = subprocess.run(['git', '-C', str(repo), 'cat-file', '--batch-all-objects', '--batch'], env=env,
                              check=True, capture_output=True).stdout
    return set(stored), reachable, contents


def name_status(repo, base):
    return archive_git(repo, 'diff', '--name-status', f'{base}...HEAD').splitlines()


def test_remote_archive_ships_listed_files_and_filtered_history_only(tmp_path):
    import tarfile
    git = archive_git
    root = tmp_path / 'checkout'
    module = root / 'modules' / 'demo'
    module.mkdir(parents=True)
    git(root, 'init', '-q', '-b', 'main')
    files = {
        '.gitignore': '.env\nterraform.tfstate\npackaged-lambdas/\nmodules/\n', '.env': 'secret', '.env.local': 'secret',
        '.ENV.PROD': 'secret', '.env.example': 'sample', 'terraform.tfstate': 'secret', 'secret.tfvars': 'secret',
        'Secret.TFVARS': 'secret', 'terraform.tfvars.json': 'secret', 'prod.auto.tfvars.json': 'secret',
        '.terraform/provider': 'secret', 'packaged-lambdas/x.zip': 'secret', 'prompts/notes.md': 'secret',
        'reports/review.md': 'secret', 'safe.txt': 'safe', 'docs/prompts/kept.md': 'safe',
        'old.txt': 'old-history-secret', 'Prompts/upper.md': 'secret', 'REPORTS/upper.md': 'secret',
        'prod.env': 'secret', 'server.pem': 'secret', 'tls.KEY': 'secret', 'id_rsa': 'secret', 'id_rsa.pub': 'secret',
        'id_ed25519': 'secret', 'aws/credentials': 'secret',
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    (root / '.env').write_text('env-history-secret')
    git(root, 'add', '.gitignore', '.env.example', 'safe.txt', 'docs/prompts/kept.md', 'old.txt')
    git(root, 'add', '-f', '.env')
    git(root, 'commit', '-q', '-m', 'base')
    git(root, 'rm', '-q', '--cached', '.env')
    git(root, 'rm', '-q', 'old.txt')
    git(root, 'commit', '-q', '-m', 'drop secrets')
    (root / '.env').write_text('secret')
    (root / 'prompts/x.md').write_text('prompt-secret')
    (root / 'committed.tfvars').write_text('tfvars-secret')
    git(root, 'add', 'prompts/x.md', 'committed.tfvars')
    git(root, 'commit', '-q', '-m', 'main tip')
    git(root, 'switch', '-q', '-c', 'other')
    (root / 'other.txt').write_text('unshipped-branch-secret')
    git(root, 'add', 'other.txt')
    git(root, 'commit', '-q', '-m', 'other')
    git(root, 'switch', '-q', '-c', 'feature', 'main')
    (root / 'feature.txt').write_text('feature')
    git(root, 'add', 'feature.txt')
    git(root, 'commit', '-q', '-m', 'feature')
    (root / 'stash.txt').write_text('stash-only-secret')
    git(root, 'add', 'stash.txt')
    git(root, 'stash', '-q')
    git(root, 'branch', '-q', '-D', 'other')
    (root / 'safe.txt').write_text('changed')
    git(root, 'rm', '-q', '--cached', 'committed.tfvars')
    git(root, 'config', 'http.extraheader', 'Authorization: secret-token')
    git(root, 'remote', 'add', 'origin', 'https://user:secret-token@example.com/repo.git')
    (root / '.git' / 'hooks').mkdir(exist_ok=True)
    (root / '.git' / 'hooks' / 'pre-commit').write_text('secret-token')
    git(module, 'init', '-q', '-b', 'main')
    (module / '.gitignore').write_text('private.key\n')
    (module / 'private.key').write_text('secret')
    (module / 'tracked.txt').write_text('tracked')
    git(module, 'add', '.gitignore', 'tracked.txt')
    git(module, 'commit', '-q', '-m', 'module')
    for branch in ('pinned', 'junk', 'work'):
        git(module, 'switch', '-q', '-c', branch, 'main')
        (module / f'{branch}.txt').write_text(f'{branch}-module-secret' if branch == 'junk' else branch)
        git(module, 'add', f'{branch}.txt')
        git(module, 'commit', '-q', '-m', branch)
    (module / 'new.txt').write_text('untracked')

    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive, '--nightly', '--base', 'main~1', '--module-base=demo=pinned')
    assert result.returncode == 0, result.stderr
    assert result.stdout.split(b'\0') == [b'--nightly', b'--base', b'refs/lambdacord-ci/base', b'']
    with tarfile.open(archive) as contents:
        names = set(contents.getnames())
        config = contents.extractfile('checkout/.git/config').read().decode()
        contents.extractall(tmp_path / 'out', filter='data')
    expected = {'checkout/safe.txt', 'checkout/.env.example', 'checkout/feature.txt', 'checkout/docs/prompts/kept.md',
                'checkout/modules/demo/tracked.txt', 'checkout/modules/demo/new.txt'}
    assert expected <= names
    assert not {name for name in names if '/.git/' not in name and name.split('/')[-1] in (
        '.env', '.env.local', '.ENV.PROD', 'terraform.tfstate', 'secret.tfvars', 'Secret.TFVARS', 'terraform.tfvars.json',
        'prod.auto.tfvars.json', 'provider', 'x.zip', 'notes.md', 'review.md', 'private.key', 'stash.txt', 'x.md',
        'committed.tfvars', 'upper.md', 'prod.env', 'server.pem', 'tls.KEY', 'id_rsa', 'id_rsa.pub', 'id_ed25519',
        'credentials')}
    assert not [name for name in names if '/.git/' in name and any(
        part in name.split('/') for part in ('logs', 'hooks', 'stash', 'FETCH_HEAD', 'ORIG_HEAD', 'alternates'))]
    assert 'secret' not in config and 'origin' not in config
    remote = tmp_path / 'out' / 'checkout'
    demo = remote / 'modules' / 'demo'
    for repo in (remote, demo):
        stored, reachable, contents = shipped_objects(repo)
        assert stored == reachable
        for secret in (b'secret', b'test@example.com'):
            assert secret not in contents
    assert git(remote, 'symbolic-ref', 'HEAD') == 'refs/heads/lambdacord-ci'
    assert git(remote, 'status', '--porcelain', '--untracked-files=all') == 'M safe.txt'
    assert name_status(remote, 'refs/lambdacord-ci/base') == ['A\tfeature.txt']
    local = name_status(root, 'main~1')
    assert local == ['A\tcommitted.tfvars', 'A\tfeature.txt', 'A\tprompts/x.md']
    assert git(remote, 'ls-tree', '-r', '--name-only', 'HEAD').splitlines() == [
        '.env.example', '.gitignore', 'docs/prompts/kept.md', 'feature.txt', 'safe.txt']
    assert git(demo, 'symbolic-ref', 'HEAD') == 'refs/heads/lambdacord-ci'
    assert git(demo, 'status', '--porcelain', '--untracked-files=all') == '?? new.txt'
    assert name_status(demo, 'refs/lambdacord-ci/base') == name_status(module, 'pinned') == ['A\twork.txt']
    for repo in (remote, demo):
        assert git(repo, 'for-each-ref', '--format=%(refname)').splitlines() == [
            'refs/heads/lambdacord-ci', 'refs/lambdacord-ci/base']


@pytest.mark.parametrize('base', ['@{u}', 'feature@{upstream}', 'HEAD@{1}'])
def test_remote_archive_resolves_local_only_bases(tmp_path, base):
    import tarfile
    git = archive_git
    root = tmp_path / 'checkout'
    module = root / 'modules' / 'demo'
    module.mkdir(parents=True)
    for repo in (root, module):
        git(repo, 'init', '-q', '-b', 'main')
        (repo / '.gitignore').write_text('modules/\n')
        (repo / 'one.txt').write_text('one')
        git(repo, 'add', '.')
        git(repo, 'commit', '-q', '-m', 'one')
        (repo / 'two.txt').write_text('two')
        git(repo, 'add', 'two.txt')
        git(repo, 'commit', '-q', '-m', 'two')
    git(root, 'switch', '-q', '-c', 'feature')
    git(root, 'branch', '-q', '--set-upstream-to=main')
    (root / 'feature.txt').write_text('feature')
    git(root, 'add', 'feature.txt')
    git(root, 'commit', '-q', '-m', 'feature')
    git(module, 'switch', '-q', '-c', 'work')
    (module / 'work.txt').write_text('work')
    git(module, 'add', 'work.txt')
    git(module, 'commit', '-q', '-m', 'work')
    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive, '--stage', 'plan', f'--base={base}', '--module-base', 'demo=main@{1}')
    assert result.returncode == 0, result.stderr
    arguments = result.stdout.split(b'\0')[:-1]
    assert arguments == [b'--stage', b'plan', b'--base', b'refs/lambdacord-ci/base']
    with tarfile.open(archive) as contents:
        contents.extractall(tmp_path / 'out', filter='data')
    remote = tmp_path / 'out' / 'checkout'
    assert name_status(remote, 'refs/lambdacord-ci/base') == name_status(root, base) == ['A\tfeature.txt']
    demo = remote / 'modules' / 'demo'
    assert name_status(demo, 'refs/lambdacord-ci/base') == name_status(module, 'main@{1}') == [
        'A\ttwo.txt', 'A\twork.txt']


def test_remote_archive_keeps_an_amended_head_apart_from_its_base(tmp_path):
    import tarfile
    git = archive_git
    root = tmp_path / 'checkout'
    root.mkdir()
    git(root, 'init', '-q', '-b', 'main')
    for name in ('one', 'two'):
        (root / f'{name}.txt').write_text(name)
        git(root, 'add', '.')
        git(root, 'commit', '-q', '-m', name)
    git(root, 'commit', '-q', '--amend', '-m', 'two, reworded')
    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive, '--base', 'HEAD@{1}')
    assert result.returncode == 0, result.stderr
    with tarfile.open(archive) as contents:
        contents.extractall(tmp_path / 'out', filter='data')
    remote = tmp_path / 'out' / 'checkout'
    assert name_status(remote, 'refs/lambdacord-ci/base') == name_status(root, 'HEAD@{1}') == ['A\ttwo.txt']


def test_remote_archive_handles_shallow_clones(tmp_path):
    git = archive_git
    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '-q', '-b', 'main')
    for name in ('one', 'two'):
        (origin / f'{name}.txt').write_text(name)
        git(origin, 'add', '.')
        git(origin, 'commit', '-q', '-m', name)
    git(origin, 'switch', '-q', '-c', 'other', 'main~1')
    (origin / 'other.txt').write_text('other')
    git(origin, 'add', '.')
    git(origin, 'commit', '-q', '-m', 'other')
    git(origin, 'switch', '-q', 'main')
    root = tmp_path / 'checkout'
    git(tmp_path, 'clone', '-q', '--depth', '1', '--no-single-branch', origin.as_uri(), str(root))
    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive)
    assert result.returncode == 0, result.stderr
    import tarfile
    with tarfile.open(archive) as contents:
        contents.extractall(tmp_path / 'out', filter='data')
    remote = tmp_path / 'out' / 'checkout'
    assert git(remote, 'status', '--porcelain') == ''
    assert git(remote, 'ls-tree', '-r', '--name-only', 'HEAD').splitlines() == ['one.txt', 'two.txt']
    for base, message in (('HEAD~1', 'ci_archive: --base HEAD~1 does not name a commit in '),
                          ('origin/other', 'ci_archive: HEAD and ')):
        result = run_archiver(root, archive, '--base', base)
        assert result.returncode == 1
        lines = result.stderr.decode().strip().splitlines()
        assert len(lines) == 1 and lines[0].startswith(message), lines



def affected_changes(repo, base, is_root=True):
    import importlib.util
    spec = importlib.util.spec_from_file_location('affected_under_test', Path(__file__).resolve().parents[2] / 'scripts/affected.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.changes(repo, base, False, is_root)


def status_paths(repo):
    raw = archive_git(repo, 'status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all')
    return {item[3:] for item in raw.split('\0') if item}


def extract(archive, destination):
    import tarfile
    with tarfile.open(archive) as contents:
        contents.extractall(destination, filter='data')
    return destination / 'checkout'


def test_remote_archive_ships_placeholders_for_base_content(tmp_path):
    import os
    git = archive_git
    root = tmp_path / 'checkout'
    root.mkdir()
    git(root, 'init', '-q', '-b', 'main')
    files = {'config.txt': 'old-password=hunter2', 'gone.txt': 'deleted-secret', 'same.txt': 'same',
             'tool.sh': 'echo tool', 'typed': 'typed-secret', 'moved.txt': 'moved-secret ' * 20,
             'staged.txt': 'staged', 'kept.txt': 'kept', 'skipped.txt': 'skipped', 'assumed.txt': 'assumed',
             'dangling': 'replaced below', 'racy.txt': 'abcd'}
    for name, text in files.items():
        (root / name).write_text(text)
    (root / 'dangling').unlink()
    (root / 'dangling').symlink_to('missing-target')
    git(root, 'add', '.')
    git(root, 'commit', '-q', '-m', 'base')
    git(root, 'switch', '-q', '-c', 'feature')
    (root / 'config.txt').write_text('rewritten')
    (root / 'gone.txt').unlink()
    (root / 'added.txt').write_text('added')
    (root / 'tool.sh').chmod(0o755)
    (root / 'typed').unlink()
    (root / 'typed').symlink_to('same.txt')
    git(root, 'mv', 'moved.txt', 'renamed.txt')
    git(root, 'add', '-A')
    git(root, 'commit', '-q', '-m', 'feature')
    git(root, 'switch', '-q', 'main')
    (root / 'later.txt').write_text('main-only-secret')
    (root / 'same.txt').write_text('main-later-secret')
    git(root, 'add', '.')
    git(root, 'commit', '-q', '-m', 'main later')
    git(root, 'switch', '-q', 'feature')
    (root / 'staged.txt').write_text('staged-secret')
    git(root, 'add', 'staged.txt')
    (root / 'staged.txt').write_text('staged')
    git(root, 'rm', '-q', '--cached', 'kept.txt')
    git(root, 'update-index', '--skip-worktree', 'skipped.txt')
    (root / 'skipped.txt').write_text('skipped, edited')
    git(root, 'update-index', '--assume-unchanged', 'assumed.txt')
    (root / 'assumed.txt').write_text('assumed, edited')
    (root / 'racy.txt').write_text('wxyz')
    git(root, 'config', 'diff.renames', 'copies')
    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive, '--base', 'main')
    assert result.returncode == 0, result.stderr
    remote = extract(archive, tmp_path / 'out')
    stored, reachable, contents = shipped_objects(remote)
    assert stored == reachable
    for secret in (b'hunter2', b'deleted-secret', b'typed-secret', b'main-only-secret',
                   b'main-later-secret', b'staged-secret'):
        assert secret not in contents
    base = 'refs/lambdacord-ci/base'
    assert archive_git(remote, 'diff', '--name-status', '--no-renames', f'{base}...HEAD') == archive_git(
        root, 'diff', '--name-status', '--no-renames', 'main...HEAD')
    expected = {'added.txt', 'config.txt', 'gone.txt', 'moved.txt', 'renamed.txt', 'tool.sh', 'typed', 'staged.txt',
                'kept.txt', 'racy.txt'}
    assert affected_changes(root, 'main') == affected_changes(remote, base) == expected
    assert status_paths(remote) == status_paths(root)
    assert os.path.islink(remote / 'dangling')


def test_remote_archive_hides_local_identity(tmp_path):
    import tarfile
    git = archive_git
    root = tmp_path / 'checkout'
    module = root / 'modules' / 'demo'
    module.mkdir(parents=True)
    for repo in (root, module):
        git(repo, 'init', '-q', '-b', 'main')
        (repo / '.gitignore').write_text('modules/\n')
        (repo / 'one.txt').write_text('one')
        git(repo, 'add', '.')
        git(repo, 'commit', '-q', '-m', 'one')
        git(repo, 'switch', '-q', '-c', 'jdoe/private-task-name')
        git(repo, 'config', 'core.filemode', 'false')
        (repo / 'one.txt').chmod(0o755)
    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive)
    assert result.returncode == 0, result.stderr
    with tarfile.open(archive) as contents:
        members = contents.getmembers()
    assert members and all((member.uid, member.gid, member.uname, member.gname, member.mtime) ==
                           (0, 0, '', '', 946684800) for member in members)
    assert b'private-task-name' not in archive.read_bytes()
    remote = extract(archive, tmp_path / 'out')
    for repo in (remote, remote / 'modules' / 'demo'):
        assert git(repo, 'symbolic-ref', 'HEAD') == 'refs/heads/lambdacord-ci'
        assert git(repo, 'for-each-ref', '--format=%(refname)').splitlines() == [
            'refs/heads/lambdacord-ci', 'refs/lambdacord-ci/base']
        assert git(repo, 'config', '--type=bool', 'core.filemode') == 'false'
        assert git(repo, 'status', '--porcelain') == ''


def test_affected_ignores_paths_remote_ci_never_receives(tmp_path):
    git = archive_git
    for is_root in (True, False):
        repo = tmp_path / str(is_root)
        repo.mkdir()
        git(repo, 'init', '-q', '-b', 'main')
        names = ['Prompts/a.md', 'REPORTS/b.md', 'terraform/prod.tfvars', 'deploy/prod.env', 'kept.txt']
        for name in names:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(name)
        expected = {'kept.txt'} if is_root else {'Prompts/a.md', 'REPORTS/b.md', 'kept.txt'}
        assert affected_changes(repo, None, is_root) == expected
    from ci_archive import shipped
    assert not shipped(Path('Prompts/a.md'), True) and shipped(Path('Prompts/a.md'), False)


def module_checkout(tmp_path):
    git = archive_git
    root = tmp_path / 'checkout'
    module = root / 'modules' / 'demo'
    module.mkdir(parents=True)
    for repo in (root, module):
        git(repo, 'init', '-q', '-b', 'trunk')
        (repo / '.gitignore').write_text('modules/\n')
        git(repo, 'add', '.')
        git(repo, 'commit', '-q', '-m', 'one')
    (module / 'module.manifest.json').write_text('{"name": "demo"}')
    (root / 'modules' / 'other').mkdir()
    (root / 'modules' / 'other' / 'module.manifest.json').write_text('{"name": "other"}')
    git(root, 'tag', 'root-only')
    return root


@pytest.mark.parametrize('arguments, message', [
    (['--base'], '--base needs a value'),
    (['--base', '--nightly'], '--base needs a value'),
    (['--stage'], '--stage needs a value'),
    (['--module-base', 'demo'], '--module-base demo must have the form <module>=<ref>'),
    (['--module-base=demo'], '--module-base demo must have the form <module>=<ref>'),
    (['--root-only', '--module-path', 'modules/demo'], '--root-only and --module-path cannot be combined'),
    (['--base', 'root-only'], ' has no root-only commit and no main or origin/main branch to compare against; '
                              'pass --module-base demo=<ref>'),
    (['--base', 'root-only', '--module-base', 'demo='], ' has no root-only commit and no main or origin/main branch'),
    (['--module-base', 'demo=missing'], '--module-base demo=missing does not name a commit in '),
    (['--stage', 'build', '--base', 'root-only'], ' has no root-only commit and no main or origin/main branch'),
    (['--base', 'all', '--module-path', 'modules/does-not-exist'],
     'module manifest not found for path: modules/does-not-exist'),
    (['--module-path', '/'], 'module path must be inside the repository: /'),
    (['--stage', 'bogus'], "argument --stage: invalid choice: 'bogus'"),
    (['--stage=bogus'], "argument --stage: invalid choice: 'bogus'"),
    (['--bogus'], 'unrecognized arguments: --bogus'),
    (['--nightly', 'extra'], 'unrecognized arguments: extra'),
    (['-h'], 'unrecognized arguments: -h'),
])
def test_remote_archive_rejects_arguments_before_upload(tmp_path, arguments, message):
    root = module_checkout(tmp_path)
    archive = tmp_path / 'tree.tar'
    result = run_archiver(root, archive, *arguments)
    assert result.returncode == 1 and result.stdout == b''
    lines = result.stderr.decode().strip().splitlines()
    assert len(lines) == 1 and message in lines[0] and lines[0].startswith('ci_archive: '), lines
    assert not archive.exists()


def test_remote_archive_forwards_module_paths_relative_to_the_root(tmp_path):
    root = module_checkout(tmp_path)
    result = run_archiver(root, tmp_path / 'tree.tar', '--stage', 'lint', '--module-path', str(root / 'modules/demo'),
                          f'--module-path={root.resolve()}/modules/other/module.manifest.json',
                          '--module-path', 'modules/demo/../other')
    assert result.returncode == 0, result.stderr
    assert result.stdout.split(b'\0')[:-1] == [
        b'--stage', b'lint', b'--module-path', b'modules/demo', b'--module-path', b'modules/other/module.manifest.json',
        b'--module-path', b'modules/other', b'--base', b'refs/lambdacord-ci/base']
    for local in (root, root.resolve()):
        assert str(local).encode() not in result.stdout


def test_remote_archive_spells_module_paths_as_on_disk(tmp_path):
    root = module_checkout(tmp_path)
    if not (root / 'Modules' / 'Demo').exists():
        pytest.skip('case-sensitive filesystem rejects the path before upload')
    result = run_archiver(root, tmp_path / 'tree.tar', '--module-path', 'Modules/Demo')
    assert result.returncode == 0, result.stderr
    assert result.stdout.split(b'\0')[:2] == [b'--module-path', b'modules/demo']


@pytest.mark.parametrize('owner', ['.', 'modules/demo'])
def test_remote_archive_refuses_tracked_denied_files(tmp_path, owner):
    root = module_checkout(tmp_path)
    repo = root / owner
    (repo / 'config').mkdir()
    (repo / 'config' / 'server.key').write_text('fixture')
    (repo / 'untracked.pem').write_text('fixture')
    archive = tmp_path / 'tree.tar'
    git = archive_git
    git(repo, 'add', 'config/server.key')
    result = run_archiver(root, archive)
    assert result.returncode == 1
    lines = result.stderr.decode().strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith('ci_archive: ') and lines[0].endswith(
        'config/server.key is tracked but matches the remote CI secrets denylist; untrack or rename it'), lines
    assert not archive.exists()
    git(repo, 'rm', '-q', '--cached', 'config/server.key')
    result = run_archiver(root, archive)
    assert result.returncode == 0, result.stderr
    import tarfile
    with tarfile.open(archive) as contents:
        assert not [name for name in contents.getnames() if name.endswith(('server.key', 'untracked.pem'))]


@pytest.mark.parametrize('arguments', [
    ['--base', 'root-only', '--root-only', '--module-base', 'demo=missing'],
    ['--base', 'root-only', '--module-path', 'modules/other', '--module-base', 'demo=missing'],
    ['--base', 'root-only', '--module-base', 'demo=HEAD'],
    ['--base', 'all', '--module-base', 'demo=missing'],
    ['--module-base', 'demo='],
    ['--stage', 'lint', '--base', 'root-only'],
    ['--stage=static', '--module-base', 'demo=missing'],
])
def test_remote_archive_mirrors_affected_module_selection(tmp_path, arguments):
    root = module_checkout(tmp_path)
    result = run_archiver(root, tmp_path / 'tree.tar', *arguments)
    assert result.returncode == 0, result.stderr
    remote = result.stdout.split(b'\0')[:-1]
    assert b'--module-base' not in remote and remote[-2:] in (
        [b'--base', b'refs/lambdacord-ci/base'], [b'--base', b'all'])

FAKE_DOCKER = r"""import json, os, shutil, subprocess, sys
state, args = os.environ['FAKE_DOCKER'], sys.argv[1:]
with open(os.path.join(state, 'log'), 'a') as log:
    print(' '.join(args), file=log)
path = os.path.join(state, 'containers.json')
containers = json.load(open(path)) if os.path.exists(path) else {}
def save():
    json.dump(containers, open(path, 'w'))
def find(key):
    if key not in containers:
        sys.exit(1)
    return containers[key]
if args[0] == 'ps':
    print('\n'.join(key for key, item in containers.items() if item['name'] == 'lambdacord-ci'))
elif args[0] == 'inspect':
    print(find(args[-1])['status'])
elif args[0] == 'rm':
    find(args[-1])
    del containers[args[-1]]
    save()
elif args[0] == 'create':
    name = args[args.index('--name') + 1]
    if any(item['name'] == name for item in containers.values()):
        sys.exit(1)
    key = f'cid{len(open(os.path.join(state, "log")).read().split("create ")) - 1}'
    containers[key] = {'name': name, 'status': 'created'}
    save()
    print(key)
elif args[0] in ('start', 'wait', 'rename'):
    item = find(args[1])
    if args[0] == 'rename':
        item['name'] = args[2]
    else:
        item['status'] = 'running' if args[0] == 'start' else 'exited'
    save()
    if args[0] == 'wait':
        print(os.environ.get('FAKE_EXIT', '0'))
elif args[0] == 'cp' and args[1] == '-':
    with open(os.path.join(state, 'tree.tar'), 'wb') as tree:
        tree.write(sys.stdin.buffer.read())
elif args[0] == 'cp' and ':' not in args[1]:
    shutil.copy(args[1], os.path.join(state, 'entrypoint.sh'))
elif args[0] == 'cp':
    if os.environ.get('FAKE_NESTED'):
        env = {key: value for key, value in os.environ.items() if key != 'FAKE_NESTED'}
        nested = subprocess.run(['bash', os.environ['FAKE_NESTED'], '--stage', 'lint'], env=env,
                                capture_output=True, text=True)
        with open(os.path.join(state, 'nested'), 'w') as out:
            out.write(f'{nested.returncode}\n{nested.stderr}')
        containers = json.load(open(path))
    find(args[1].split(':')[0])
    if '/analysis/' in args[1] and os.environ.get('FAKE_ANALYSIS'):
        shutil.copytree(os.environ['FAKE_ANALYSIS'], args[2], dirs_exist_ok=True)
    elif args[1].endswith('/ci-plan.json') and os.environ.get('FAKE_PLAN'):
        shutil.copy(os.environ['FAKE_PLAN'], args[2])
    else:
        sys.exit(1)
"""


def fake_remote(tmp_path, containers=None):
    import os
    import shutil
    import subprocess
    env = isolated_git_env()
    source = Path(__file__).resolve().parents[2]
    root = tmp_path / 'real' / 'checkout'
    (root / 'scripts/lib').mkdir(parents=True)
    shutil.copy(source / 'scripts/ci-remote.sh', root / 'scripts')
    shutil.copy(source / 'scripts/lib/ci_archive.py', root / 'scripts/lib')
    (root / '.gitignore').write_text('packaged-lambdas/\n')
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(root)], env=env, check=True)
    subprocess.run(['git', '-C', str(root), 'add', '.'], env=env, check=True)
    subprocess.run(['git', '-C', str(root), 'commit', '-q', '-m', 'base'], env=env, check=True)
    subprocess.run(['git', '-C', str(root), 'switch', '-q', '-c', 'feature'], env=env, check=True)
    (root / 'packaged-lambdas/analysis').mkdir(parents=True)
    (root / 'packaged-lambdas/analysis/old.json').write_text('[]')
    alias = tmp_path / 'alias'
    alias.symlink_to(root)
    state = tmp_path / 'docker'
    (state / 'bin').mkdir(parents=True)
    (state / 'containers.json').write_text(json.dumps(containers or {}))
    docker = state / 'bin' / 'docker'
    docker.write_text(f'#!{sys.executable}\n' + FAKE_DOCKER)
    docker.chmod(0o755)
    env = env | {'PATH': str(state / 'bin') + os.pathsep + os.environ['PATH'], 'FAKE_DOCKER': str(state),
                 'LAMBDACORD_CI_DOCKER_HOST': 'tcp://ci.invalid:2375'}

    def run(*args, **extra):
        return subprocess.run(['bash', str(alias / 'scripts/ci-remote.sh'), *args], env=env | extra,
                              capture_output=True, text=True)
    return root, state, run


def fake_analysis(tmp_path):
    fresh = tmp_path / 'fresh'
    fresh.mkdir()
    (fresh / 'new.json').write_text('[]')
    return str(fresh)


@pytest.mark.parametrize('status', ['created', 'running'])
def test_remote_run_keeps_a_container_that_has_not_exited(tmp_path, status):
    _, state, run = fake_remote(tmp_path, {'first': {'name': 'lambdacord-ci', 'status': status}})
    result = run('--stage', 'lint')
    assert result.returncode == 1
    assert result.stderr.strip().splitlines() == [
        f'Container lambdacord-ci is {status}; wait for its run or remove it with docker rm -f lambdacord-ci.']
    log = (state / 'log').read_text().splitlines()
    assert not [line for line in log if line.startswith(('rm', 'create'))]


def test_failed_remote_nightly_keeps_local_reports_and_sweeps_leftovers(tmp_path):
    import tarfile
    root, state, run = fake_remote(tmp_path, {'stopped': {'name': 'lambdacord-ci', 'status': 'exited'}})
    fresh = fake_analysis(tmp_path)
    result = run('--nightly', '--stage', 'static', '--base', 'main', FAKE_EXIT='1', FAKE_ANALYSIS=fresh)
    assert result.returncode == 1, result.stderr
    log = (state / 'log').read_text().splitlines()
    assert 'rm stopped' in log
    create = next(line for line in log if line.startswith('create '))
    assert create.startswith('create --name lambdacord-ci -e TREE_NAME=checkout ')
    assert create.endswith('/opt/entrypoint.sh --nightly --stage static --base refs/lambdacord-ci/base')
    with tarfile.open(state / 'tree.tar') as tree:
        assert {name.split('/')[0] for name in tree.getnames()} == {'checkout'}
        tree.extractall(tmp_path / 'shipped', filter='data')
    shipped = tmp_path / 'shipped' / 'checkout'
    base = archive_git(shipped, 'rev-parse', 'refs/lambdacord-ci/base')
    assert archive_git(shipped, 'merge-base', base, 'HEAD') == base
    assert archive_git(shipped, 'rev-parse', f'{base}^{{tree}}') == archive_git(root, 'rev-parse', 'main^{tree}')
    assert sorted(path.name for path in (root / 'packaged-lambdas/analysis').iterdir()) == ['new.json', 'old.json']
    entrypoint = (state / 'entrypoint.sh').read_text()
    sweep = entrypoint.index('docker ps -aq --filter label=lambdacord.scenario.pid')
    assert entrypoint.index("until docker info") < sweep < entrypoint.index('scripts/ci-local.sh "$@"')
    result = run('--nightly', '--stage', 'static', FAKE_EXIT='0', FAKE_ANALYSIS=fresh)
    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in (root / 'packaged-lambdas/analysis').iterdir()) == ['new.json']
    assert [path.name for path in (root / 'packaged-lambdas').iterdir()] == ['analysis']


def test_second_remote_run_leaves_a_finished_run_copying_reports(tmp_path):
    root, state, run = fake_remote(tmp_path)
    result = run('--stage', 'static', FAKE_ANALYSIS=fake_analysis(tmp_path),
                 FAKE_NESTED=str(tmp_path / 'alias' / 'scripts/ci-remote.sh'))
    assert result.returncode == 0, result.stderr
    assert (state / 'nested').read_text().startswith('0\n')
    log = (state / 'log').read_text().splitlines()
    assert 'rm cid1' not in log and 'rm -f cid1' in log and 'rm -f cid2' in log
    assert sorted(path.name for path in (root / 'packaged-lambdas/analysis').iterdir()) == ['new.json', 'old.json']
    assert json.loads((state / 'containers.json').read_text()) == {}


def test_failed_report_swap_keeps_local_reports(tmp_path):
    import os
    root, state, run = fake_remote(tmp_path)
    mv = state / 'bin' / 'mv'
    mv.write_text('#!/bin/sh\ncase "$1" in */analysis) case "$2" in */packaged-lambdas/analysis) exit 1 ;; esac ;; esac\n'
                  'exec /bin/mv "$@"\n')
    mv.chmod(0o755)
    result = run('--nightly', '--stage', 'static', FAKE_EXIT='0', FAKE_ANALYSIS=fake_analysis(tmp_path))
    assert result.returncode == 1
    assert 'Warning: could not replace local analysis reports.' in result.stderr
    assert sorted(os.listdir(root / 'packaged-lambdas/analysis')) == ['old.json']



def test_failed_report_restore_keeps_the_old_copy_outside_the_stage(tmp_path):
    import os
    root, state, run = fake_remote(tmp_path)
    mv = state / 'bin' / 'mv'
    mv.write_text('#!/bin/sh\ncase "$2" in */packaged-lambdas/analysis) exit 1 ;; esac\nexec /bin/mv "$@"\n')
    mv.chmod(0o755)
    result = run('--nightly', '--stage', 'static', FAKE_EXIT='0', FAKE_ANALYSIS=fake_analysis(tmp_path))
    assert result.returncode == 1
    assert 'Warning: could not replace local analysis reports.' in result.stderr
    warning = next(line for line in result.stderr.splitlines() if 'could not restore' in line)
    kept = Path(warning.rsplit(' ', 1)[1].rstrip('.'))
    assert kept.parent.parent == root / 'packaged-lambdas' and kept.parent.name.startswith('.ci-remote-previous.')
    assert sorted(os.listdir(kept)) == ['old.json']
    assert not (root / 'packaged-lambdas/analysis').exists()
    assert sorted(path.name for path in (root / 'packaged-lambdas').iterdir()) == [kept.parent.name]


def test_report_swap_ignores_a_terminate_signal(tmp_path):
    import os
    root, state, run = fake_remote(tmp_path)
    mv = state / 'bin' / 'mv'
    mv.write_text('#!/bin/sh\n/bin/mv "$@" || exit 1\ncase "$2" in */previous) kill -TERM "$PPID" ;; esac\n')
    mv.chmod(0o755)
    result = run('--nightly', '--stage', 'static', FAKE_EXIT='0', FAKE_ANALYSIS=fake_analysis(tmp_path))
    assert result.returncode == 0, result.stderr
    assert sorted(os.listdir(root / 'packaged-lambdas/analysis')) == ['new.json']
    assert [path.name for path in (root / 'packaged-lambdas').iterdir()] == ['analysis']


def test_remote_plan_stage_creates_the_local_package_folder(tmp_path):
    import shutil
    root, _, run = fake_remote(tmp_path)
    shutil.rmtree(root / 'packaged-lambdas')
    plan = tmp_path / 'plan.json'
    plan.write_text('{"stale_zips": []}\n')
    result = run('--stage=plan', FAKE_PLAN=str(plan))
    assert result.returncode == 0, result.stderr
    assert (root / 'packaged-lambdas/ci-plan.json').read_text() == plan.read_text()


def test_ingress_response_is_checked_without_sync_flag(tmp_path):
    data = {'lambda': 'discord-interactions', 'steps': [{'event': {}}], 'expect': {}}
    with pytest.raises(runtime.TestFailure, match='requires one to ten embeds'):
        run_stub_scenario(tmp_path, data, {'type': 4, 'data': {'content': 'bad'}})


def test_job_count_reports_missing_docker_fields(tmp_path):
    import os
    import subprocess
    docker = tmp_path / 'docker'
    docker.write_text('#!/bin/sh\necho "{}"\n')
    docker.chmod(0o755)
    script = Path(__file__).resolve().parents[2] / 'scripts/lib/job_count.py'
    result = subprocess.run([sys.executable, str(script), 'scenario'], capture_output=True, text=True,
                            env=os.environ | {'PATH': str(tmp_path) + os.pathsep + os.environ['PATH']})
    assert result.returncode != 0
    assert result.stderr.strip() == 'job count: docker info must include NCPU and MemTotal'
