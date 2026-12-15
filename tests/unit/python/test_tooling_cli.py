import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).parent / "fixtures" / "tooling"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def tree(tmp_path):
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    return tmp_path


def test_manifest_rules(tree, capsys):
    cli = load("register-discord-commands")
    path = tree / "modules/demo/module.manifest.json"
    base = json.loads(path.read_text())
    for changes, expected in [
        ({}, None),
        ({"dynamodb": {}}, "dynamodb must"),
        ({"dynamodb": {"read_capacity": 1}}, "dynamodb must"),
        ({"dynamodb": {"read_capacity": True, "write_capacity": 1}}, "dynamodb must"),
        ({"dynamodb": {"read_capacity": 1.5, "write_capacity": 1}}, "dynamodb must"),
        ({"dynamodb": {"read_capacity": -1, "write_capacity": 1}}, "dynamodb must"),
        ({"lambdas": ["missing"]}, "lambda missing main.cpp"),
        ({"routes": {"components": {"x": {"lambda": "worker", "ephemeral_defer": True}}}}, "ephemeral_defer on routes.components"),
        ({"routes": {"modals": {"x": {"lambda": "worker", "respond": "sync"}}}}, "respond must"),
    ]:
        path.write_text(json.dumps(base | changes))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == (1 if expected else 0)
        output = capsys.readouterr()
        assert expected in output.err if expected else "validation passed" in output.out


def test_route_map_and_selection(tree, capsys):
    route = load("print-module-route-map")
    register = load("register-discord-commands")
    manifest = tree / "modules/demo/module.manifest.json"
    data = json.loads(manifest.read_text())
    data["routes"] = {"components": {"one": "discord-component-one"}}
    manifest.write_text(json.dumps(data))
    assert route.main(["--repo-root", str(tree), "components"]) == 0
    assert json.loads(capsys.readouterr().out) == {"one": "discord-component-one"}
    data["routes"] = {}
    manifest.write_text(json.dumps(data))
    for selection, expected in [("modules/demo", 0), ("modules/demo/module.manifest.json", 0), ("missing", 1), ("../outside", 1)]:
        assert register.main(["--repo-root", str(tree), "--module-path", selection, "--validate-only"]) == expected
        capsys.readouterr()


def test_listing_and_generation(tree, capsys):
    result = subprocess.run([str(ROOT / "scripts/build-all-lambdas.sh"), "--repo-root", str(tree), "--list", "--module-path", "modules/demo"], capture_output=True, text=True)
    assert result.returncode == 0
    assert len(result.stdout.splitlines()) == 5
    assert result.stdout.splitlines()[0] == "src/lambdas/discord-interactions"
    module = tree / "modules/demo/module.manifest.json"
    module.write_text(json.dumps({"name": "demo", "lambdas": ["lambdas/worker"], "routes": {}}))
    selected = subprocess.run([str(ROOT / "scripts/build-all-lambdas.sh"), "--repo-root", str(tree), "--list", "--module-path", "modules/demo"], capture_output=True, text=True)
    assert selected.returncode == 0
    assert selected.stdout.splitlines()[-1] == "modules/demo/lambdas/worker"
    bad = subprocess.run([str(ROOT / "scripts/build-all-lambdas.sh"), "--repo-root", str(tree), "--list", "--module-path", "missing"], capture_output=True, text=True)
    assert bad.returncode != 0 and "manifest not found" in bad.stderr
    module.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "lambdas": [], "routes": {}}))
    generator = load("generate-terraform-modules")
    args = ["--repo-root", str(tree)]
    assert generator.main(args) == 0
    assert 'modules/demo/module.manifest.json' in (tree / "infra/terraform/generated_modules.tf").read_text()
    assert generator.main(args + ["--check"]) == 0
    (tree / "infra/terraform/generated_modules.tf").write_text("stale")
    assert generator.main(args + ["--check"]) == 1
    assert "out of date" in capsys.readouterr().err


def test_schema_rule_table(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    cases = json.loads((FIXTURE.parent / "schema-cases.json").read_text())
    for case in cases:
        commands = case["commands"]
        routes = {}
        autocomplete = {}
        folders = []

        def walk(items, prefix=()):
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"]:
                    continue
                path = (*prefix, item["name"])
                options = item.get("options") if isinstance(item.get("options"), list) else []
                subcommands = [x for x in options if isinstance(x, dict) and x.get("type") in (1, 2)]
                if item.get("type", 1) == 1 and (prefix or not subcommands):
                    key = " ".join(path)
                    routes[key] = "fixture-worker"
                    for option in options:
                        if isinstance(option, dict) and option.get("autocomplete") is True and isinstance(option.get("name"), str):
                            target = "discord-autocomplete-" + "-".join(path) + "-" + option["name"]
                            autocomplete[key + " " + option["name"]] = target
                            folder = directory / "lambdas" / target
                            folder.mkdir(parents=True, exist_ok=True)
                            (folder / "main.cpp").write_text("int main() {}\n")
                            folders.append("lambdas/" + target)
                walk(subcommands, path)

        walk(commands)
        manifest = {"name": "demo", "commands": "discord.commands.json", "lambdas": folders,
                    "routes": {"commands": routes, "autocomplete": autocomplete}}
        (directory / "module.manifest.json").write_text(json.dumps(manifest))
        (directory / "discord.commands.json").write_text(json.dumps(commands))
        result = cli.main(["--repo-root", str(tree), "--validate-only"])
        output = capsys.readouterr()
        if case["errors"]:
            assert result == 1, commands
            for error in case["errors"]:
                assert error in output.err, (commands, error, output.err)
        else:
            assert result == 0, (commands, output.err)
            assert "validation passed" in output.out


def test_free_tier_rule_table(tmp_path, capsys):
    checker = load("lib/free_tier_checks")
    throughput = {"ReadCapacityUnits": 26, "WriteCapacityUnits": 26}
    cases = [
        ("usage", {"freeTierUsages": []}, None),
        ("usage", {"freeTierUsages": [{"service": "x", "usageType": "y", "forecastedUsageAmount": 10, "limit": 10}]}, "x"),
        ("dynamodb", {"Table": {"BillingModeSummary": {"BillingMode": "PAY_PER_REQUEST"}}}, "PAY_PER_REQUEST"),
        ("dynamodb", {"Tables": [{"ProvisionedThroughput": throughput}], "BackupSummaries": [{}]}, "26"),
        ("dynamodb", {"Table": {"PointInTimeRecoveryDescription": {"PointInTimeRecoveryStatus": "ENABLED"}}}, "PITR"),
        ("dynamodb", {"Table": {"SSEDescription": {"SSEType": "KMS"}}}, "KMS"),
        ("lambda", {"Functions": [{"FunctionName": "worker", "ReservedConcurrentExecutions": 2}]}, "worker"),
        ("exists", {"Buckets": [{}]}, "Buckets"),
        ("plan", {"resource_changes": [{"type": "aws_s3_bucket", "name": "bad", "change": {"actions": ["create"], "after": {}}}]}, "prohibited"),
        ("plan", {"resource_changes": [
            {"type": "aws_dynamodb_table", "name": "bad", "change": {"actions": ["create"], "after": {"billing_mode": "PAY_PER_REQUEST", "read_capacity": 26, "write_capacity": 26}}},
            {"type": "aws_lambda_function", "name": "bad", "change": {"actions": ["create"], "after": {"function_name": "worker", "reserved_concurrent_executions": 1}}},
        ]}, "PAY_PER_REQUEST"),
        ("warnings", {"logGroups": [{}]}, "WARN:"),
        ("billing", {"variables": {"billing_alert_email": {"value": ""}}}, "WARN:"),
    ]
    zero = tmp_path / "zero.json"
    zero.write_text(json.dumps({"freeTierUsages": [{"limit": 0, "forecastedUsageAmount": 100}]}))
    assert checker.main(["usage", str(zero)]) == 0
    assert "limit=0" in capsys.readouterr().out
    for kind, data in (("dynamodb", {"Table": {"ProvisionedThroughput": {"ReadCapacityUnits": 1, "WriteCapacityUnits": 1}}}),
                       ("lambda", {"Functions": [{"FunctionName": "discord-interactions"}]}),
                       ("exists", {"Buckets": []}), ("warnings", {"logGroups": [{"retentionInDays": 30}]}),
                       ("plan", {"resource_changes": []}),
                       ("billing", {"variables": {"billing_alert_email": {"value": "ops@example.com"}}})):

        cases.append((kind, data, None))
    for kind, data, expected in cases:
        path = tmp_path / "input.json"
        path.write_text(json.dumps(data))
        result = checker.main([kind, str(path)])
        out = capsys.readouterr().out
        assert result == (0 if expected is None or kind in ("warnings", "billing") else 1)
        assert expected in out if expected else out == ""
        if kind == "dynamodb" and "Tables" in data:
            assert "RCU total 26" in out and "WCU total 26" in out and "backups exist" in out
        if kind == "plan" and len(data.get("resource_changes", [])) == 2:
            assert "RCU total 26" in out and "WCU total 26" in out and "reserves concurrency" in out


def test_sync_route_rules(tree, capsys):
    cli = load("register-discord-commands")
    path = tree / "modules/demo/module.manifest.json"
    schema = tree / "modules/demo/discord.commands.json"
    schema.write_text(json.dumps([{"name": "form", "description": "d"}]))
    cases = []
    for kind in ("user_commands", "message_commands", "modals", "autocomplete"):
        cases.append((kind, "form", {"lambda": "worker", "respond": "sync"}, "respond"))
    for option in ({"respond": "async"}, {"respond": True}, {"respond": None},
                   {"respond": "sync", "ephemeral_defer": False}, {"respond": "sync", "ephemeral_defer": True}):
        cases.append(("commands", "form", {"lambda": "worker", **option}, "respond"))
    for key in ("a,b", " form", "form ", " "):
        cases.append(("commands", key, {"lambda": "worker", "respond": "sync"}, "respond key"))
    for kind, key, route, expected in cases:
        path.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {kind: {key: route}}}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 1
        assert expected in capsys.readouterr().err


def test_sync_routes_keep_their_kind_when_keys_match():
    generator = load("generate-terraform-modules")
    sync = {"lambda": "worker", "respond": "sync"}
    routes = {"commands": {"settings": "worker", "form open": sync}, "components": {"settings": sync}}
    assert generator.sync_response_csv([{"manifest": {"routes": routes}}]) == "commands:form open,components:settings"


def test_generator_budget_rules(tree, capsys):
    cli = load("generate-terraform-modules")
    path = tree / "modules/demo/module.manifest.json"
    base = {"name": "demo", "commands": "discord.commands.json", "lambdas": [], "routes": {}}
    for budget, result, fragment in [
        ({"read_capacity": 2, "write_capacity": 3}, 0, "Total: 3 / 4"),
        ({"read_capacity": 25, "write_capacity": 3}, 1, "budget exceeded"),
    ]:
        path.write_text(json.dumps(base | {"dynamodb": budget}))
        assert cli.main(["--repo-root", str(tree)]) == result
        assert fragment in capsys.readouterr().err
    directory = tree / "modules/demo/terraform"
    directory.mkdir()
    (directory / "main.tf").write_text('resource "aws_dynamodb_table" "ok" { global_secondary_index {} }')
    path.write_text(json.dumps(base | {"terraform": "terraform"}))
    assert cli.main(["--repo-root", str(tree)]) == 0
    output = capsys.readouterr().err
    assert "warning: demo" in output and "Total: 3 / 3" in output
    (directory / "main.tf").write_text('resource "aws_dynamodb_table" "bad" { billing_mode = "PAY_PER_REQUEST" }')
    path.write_text(json.dumps(base | {"terraform": "terraform"}))
    assert cli.main(["--repo-root", str(tree)]) == 1
    assert "PAY_PER_REQUEST" in capsys.readouterr().err


def test_route_map_rule_table(tree, capsys):
    cli = load("print-module-route-map")
    first = tree / "modules/demo/module.manifest.json"
    second = tree / "modules/second"
    second.mkdir()
    for kind in ("commands", "components", "modals", "autocomplete", "user_commands", "message_commands"):
        first.write_text(json.dumps({"name": "demo", "routes": {kind: {"first": "target-one"}}}))
        (second / "module.manifest.json").write_text(json.dumps({"name": "second", "routes": {kind: {"second": {"lambda": "target-two"}}}}))
        assert cli.main(["--repo-root", str(tree), kind]) == 0
        assert json.loads(capsys.readouterr().out) == {"first": "target-one", "second": "target-two"}
        (second / "module.manifest.json").write_text(json.dumps({"name": "second", "routes": {kind: {"first": "target-two"}}}))
        assert cli.main(["--repo-root", str(tree), kind]) == 1
        assert "duplicate" in capsys.readouterr().err.lower()


def test_route_consistency_rules(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    (directory / "discord.commands.json").write_text(json.dumps([{"name": "ping", "description": "d"}]))
    cases = [
        ({"commands": {"ping": "different-worker"}}, 0, "non-mechanical"),
        ({"commands": {"ping": "discord-cmd-ping"}}, 1, "does not exist"),
        ({"commands": {"pong": "worker"}}, 1, "no commands route"),
        ({"commands": {"ping": "worker"}, "modals": {"form": "other"}}, 1, "no route-map override"),
    ]
    for routes, expected, fragment in cases:
        (directory / "module.manifest.json").write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": routes}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == expected
        assert fragment in capsys.readouterr().err


def test_generated_route_values(tree, capsys):
    cli = load("generate-terraform-modules")
    directory = tree / "modules/demo"
    (directory / "discord.commands.json").write_text(json.dumps([{"name": "form", "description": "d"}]))
    routes = {"commands": {"form": {"lambda": "worker", "respond": "sync"}},
              "modals": {"private": {"lambda": "discord-modal-private", "ephemeral_defer": True}}}
    folder = directory / "lambdas/discord-modal-private"
    folder.mkdir(parents=True)
    (folder / "main.cpp").write_text("int main() {}\n")
    manifest = {"name": "demo", "commands": "discord.commands.json", "routes": routes, "lambdas": ["lambdas/discord-modal-private"]}
    (directory / "module.manifest.json").write_text(json.dumps(manifest))
    assert cli.main(["--repo-root", str(tree)]) == 0
    contents = (tree / "infra/terraform/generated_modules.tf").read_text()
    assert 'discord_sync_response_routes = "commands:form"' in contents
    assert 'discord_ephemeral_defer_modal_routes = "private"' in contents
    assert '"form" = "worker"' in contents
    capsys.readouterr()
    routes["commands"] = {"é" * 1800: {"lambda": "worker", "respond": "sync"}}
    manifest.pop("commands")
    (directory / "module.manifest.json").write_text(json.dumps(manifest))
    assert cli.main(["--repo-root", str(tree)]) == 1
    assert "3500" in capsys.readouterr().err
    routes["commands"] = {"é" * 1000: {"lambda": "worker", "respond": "sync"},
                          "a" * 1501: {"lambda": "worker", "ephemeral_defer": True}}
    (directory / "module.manifest.json").write_text(json.dumps(manifest))
    assert cli.main(["--repo-root", str(tree)]) == 1
    assert "3500" in capsys.readouterr().err


def test_generated_module_wiring(tree, capsys):
    cli = load("generate-terraform-modules")
    for name in ("first-module", "second-module"):
        directory = tree / "modules" / name
        (directory / "terraform").mkdir(parents=True)
        (directory / "module.manifest.json").write_text(json.dumps({"name": name, "terraform": "terraform", "routes": {}}))
        (directory / "terraform/main.tf").write_text("")
        (directory / "terraform/variables.tf").write_text('variable "project_name" {\n type = string\n}\nvariable "poll_minutes" {\n type = number\n}\nvariable "zip_root" {\n type = string\n}\nvariable "tags" {\n type = map(string)\n}\nvariable "discord_idempotency_table_name" {\n type = string\n}\n')
        (directory / "terraform/outputs.tf").write_text('output "lambda_names" {\n value = []\n}\noutput "table_name" {\n value = ""\n}\n')
    assert cli.main(["--repo-root", str(tree)]) == 0
    output_dir = tree / "infra/terraform"
    modules = (output_dir / "generated_modules.tf").read_text()
    variables = (output_dir / "generated_module_variables.tf").read_text()
    outputs = (output_dir / "generated_module_outputs.tf").read_text()
    assert 'module "first_module"' in modules and 'module "second_module"' in modules
    assert 'source = "../../modules/first-module/terraform"' in modules
    assert "var.project_name" in modules and "var.poll_minutes" in modules
    assert "local.zip_root" in modules and "local.common_tags" in modules
    assert "var.discord_idempotency_table_name" in modules and "aws_dynamodb_table" not in modules
    assert 'variable "poll_minutes"' in variables
    assert "module.first_module.lambda_names" in outputs and "module.second_module.lambda_names" in outputs
    assert 'output "module_first_module_table_name"' in outputs
    assert 'output "module_second_module_table_name"' in outputs
    assert all("Do not edit by hand" in text for text in (modules, variables, outputs))
    assert cli.main(["--repo-root", str(tree), "--module-path", "modules/first-module"]) == 0
    modules = (output_dir / "generated_modules.tf").read_text()
    assert 'module "first_module"' in modules and 'module "second_module"' not in modules
    assert 'modules/demo/module.manifest.json' not in modules
    assert cli.main(["--repo-root", str(tree), "--module-path", "modules/first-module", "--check"]) == 0
    capsys.readouterr()


def test_context_menu_rules(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    schema = directory / "discord.commands.json"
    path = directory / "module.manifest.json"
    for kind, name, target, command_type in (("user_commands", "Report User", "discord-usercmd-report-user", 2), ("message_commands", "Pin Message", "discord-msgcmd-pin-message", 3)):
        folder = directory / "lambdas" / target
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "main.cpp").write_text("int main() {}\n")
        schema.write_text(json.dumps([{"name": name, "type": command_type}]))
        path.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {kind: {name: target}}, "lambdas": ["lambdas/" + target]}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 0
        assert not capsys.readouterr().err
    cases = [
        ([{"name": "Report User", "type": 2}], {"user_commands": {"Report User": "custom-worker"}}, 0, "non-mechanical"),
        ([{"name": "Pin Message", "type": 3}], {"message_commands": {"Pin Message": "custom-worker"}}, 0, "non-mechanical"),
        ([], {"user_commands": ["Report User"]}, 1, "must be an object"),
        ([], {"message_commands": {"Pin Message": 7}}, 1, "invalid function name"),
        ([{"name": "Über User", "type": 2}], {"user_commands": {"Über User": "discord-usercmd-Über-user"}}, 1, "not a valid Lambda function name"),
        ([{"name": "Report User", "type": 2, "description": "invalid"}], {}, 1, "must not have a description"),
    ]
    for commands, routes, expected, fragment in cases:
        schema.write_text(json.dumps(commands))
        path.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": routes}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == expected
        assert fragment in capsys.readouterr().err


def test_manifest_file_rules(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    path = directory / "module.manifest.json"
    base = {"name": "demo", "commands": "discord.commands.json", "lambdas": [], "routes": {}}
    (directory / "bad-errors.json").write_text('{}')
    cases = [
        ({"name": ""}, "non-empty string name"),
        ({"commands": "missing.json"}, "module file not found"),
        ({"error_mapper": {"path": "missing"}}, "error mapper"),
        ({"errors": "bad-errors.json"}, "must contain an errors object"),
        ({"terraform": "missing"}, "terraform missing main.tf"),
        ({"routes": {"components": {"": "worker"}}}, "invalid components route"),
        ({"routes": {"components": {"x": {"ephemeral_defer": True}}}}, "non-empty string"),
        ({"routes": {"commands": {"x": {"lambda": "worker", "ephemeral_defer": "yes"}}}}, "must be a boolean"),
        ({"routes": {"commands": {"a,b": {"lambda": "worker", "ephemeral_defer": True}}}}, "comma"),
        ({"routes": {"modals": {"a:b": {"lambda": "worker", "ephemeral_defer": True}}}}, "invalid modal prefix"),
        ({"routes": {"commands": {"x": 42}}}, "invalid function name"),
    ]
    for changes, expected in cases:
        path.write_text(json.dumps(base | changes))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 1
        assert expected in capsys.readouterr().err
    path.write_text(json.dumps(base | {"terraform": "missing", "lambdas": ["missing"]}))
    assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 1
    errors = capsys.readouterr().err
    assert "lambda missing main.cpp" in errors and "terraform missing main.tf" in errors
    path.write_text('{invalid')
    assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 1
    assert "invalid JSON" in capsys.readouterr().err


def test_module_selection_rules(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    broken = tree / "modules/broken"
    broken.mkdir()
    (broken / "module.manifest.json").write_text('{invalid')
    base = ["--repo-root", str(tree), "--validate-only"]
    for selection in ("modules/demo", "modules/demo/module.manifest.json", str(directory)):
        assert cli.main(base + ["--module-path", selection, "--module-path", selection]) == 0
        assert "validation passed" in capsys.readouterr().out
    for selection, expected in (("modules/broken", "invalid JSON"), ("missing", "manifest not found"), ("../outside", "inside the repository")):
        assert cli.main(base + ["--module-path", selection]) == 1
        assert expected in capsys.readouterr().err
    assert cli.main(base) == 1
    assert "invalid JSON" in capsys.readouterr().err


def test_generated_ingress_route_rules(tree, capsys):
    cli = load("generate-terraform-modules")
    first = tree / "modules/demo/module.manifest.json"
    other = tree / "modules/other"
    other.mkdir()
    first.write_text(json.dumps({"name": "demo", "routes": {"commands": {
        "zebra": {"lambda": "worker", "ephemeral_defer": True},
        "alpha": {"lambda": "worker", "ephemeral_defer": True},
        "plain": "worker", "form": {"lambda": "worker", "respond": "sync"}},
        "user_commands": {"Report User": {"lambda": "worker", "ephemeral_defer": True}}}}))
    (other / "module.manifest.json").write_text(json.dumps({"name": "other", "routes": {
        "components": {"button": {"lambda": "worker", "respond": "sync"}},
        "message_commands": {"Pin Message": {"lambda": "worker", "ephemeral_defer": True}}}}))
    args = ["--repo-root", str(tree)]
    assert cli.main(args) == 0
    contents = (tree / "infra/terraform/generated_modules.tf").read_text()
    assert 'discord_ephemeral_defer_routes = "Pin Message,Report User,alpha,zebra"' in contents
    assert 'discord_sync_response_routes = "commands:form,components:button"' in contents
    assert cli.main(args + ["--module-path", "modules/demo"]) == 0
    contents = (tree / "infra/terraform/generated_modules.tf").read_text()
    assert 'discord_ephemeral_defer_routes = "Report User,alpha,zebra"' in contents
    assert 'discord_sync_response_routes = "commands:form"' in contents
    capsys.readouterr()
    for bad in ('bad"', "bad\\", "bad\n", "${bad}", "%{bad}"):
        first.write_text(json.dumps({"name": "demo", "routes": {"commands": {bad: {"lambda": "worker", "respond": "sync"}}}}))
        assert cli.main(args + ["--module-path", "modules/demo"]) == 1
        output = capsys.readouterr().err
        assert any(message in output for message in ("cannot be emitted", "respond key"))


def test_component_modal_autocomplete_routes(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    path = directory / "module.manifest.json"
    schema = directory / "discord.commands.json"
    for kind, key, target in (("components", "button", "discord-component-button"),
                              ("modals", "form", "discord-modal-form")):
        schema.write_text('[]')
        folder = directory / "lambdas" / target
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "main.cpp").write_text("int main() {}\n")
        for route_target, folders, expected, message in (
            (target, ["lambdas/" + target], 0, "validation passed"),
            (target, [], 1, "does not exist"),
            ("other", [], 1 if kind == "modals" else 0, "no route-map override" if kind == "modals" else "non-mechanical"),
        ):
            path.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {kind: {key: route_target}}, "lambdas": folders}))
            assert cli.main(["--repo-root", str(tree), "--validate-only"]) == expected
            output = capsys.readouterr()
            assert message in (output.out if message == "validation passed" else output.err)
    schema.write_text(json.dumps([{"name": "ping", "description": "d", "options": [{"name": "query", "description": "d", "type": 3, "autocomplete": True}]}]))
    target = "discord-autocomplete-ping-query"
    folder = directory / "lambdas" / target
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "main.cpp").write_text("int main() {}\n")
    for mapping, folders, expected, message in (
        ({"ping query": target}, ["lambdas/" + target], 0, "validation passed"),
        ({}, [], 1, "no route entry"),
        ({"ping query": target}, [], 1, "does not exist"),
        ({"ping query": "other"}, [], 1, "no route-map override"),
    ):
        path.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {"commands": {"ping": "worker"}, "autocomplete": mapping}, "lambdas": folders}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == expected
        output = capsys.readouterr()
        assert message in (output.out if message == "validation passed" else output.err)


def test_command_route_edge_cases(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    schema = directory / "discord.commands.json"
    path = directory / "module.manifest.json"
    schema.write_text(json.dumps([{"name": "group", "description": "d", "options": [{"name": "sub", "description": "d", "type": 1}]}]))
    folder = directory / "lambdas/discord-cmd-group-sub"
    folder.mkdir(parents=True)
    (folder / "main.cpp").write_text("int main() {}\n")
    cases = [
        ({"group sub": "discord-cmd-group-sub"}, ["lambdas/discord-cmd-group-sub"], 0, "validation passed"),
        ({"group sub": "different"}, [], 0, "discord-cmd-group-sub"),
        ({"group other": "different"}, [], 1, "no commands route"),
        ({"group sub": "invalid!"}, [], 1, "not a valid Lambda function name"),
        ({"group sub": "a" * 65}, [], 1, "not a valid Lambda function name"),
        ({"group sub": "a" * 64}, [], 0, "non-mechanical"),
        ({"group sub": "different"}, ["lambdas/discord-cmd-group-sub"], 0, "not referenced by any route"),
    ]
    for routes, folders, result, message in cases:
        path.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {"commands": routes}, "lambdas": folders}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == result
        captured = capsys.readouterr()
        assert message in (captured.out if message == "validation passed" else captured.err)
        if result:
            assert "demo:" in captured.err


def test_discovery_and_file_errors(tree, capsys):
    cli = load("register-discord-commands")
    directory = tree / "modules/demo"
    manifest = directory / "module.manifest.json"
    schema = directory / "discord.commands.json"
    args = ["--repo-root", str(tree), "--validate-only"]
    for value, message in [({"name": 7}, "non-empty string name"), ({"name": "demo"}, "commands file"),
                           ({"name": "demo", "commands": "absent.json"}, "module file not found")]:
        manifest.write_text(json.dumps(value))
        assert cli.main(args) == 1
        assert message in capsys.readouterr().err
    manifest.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json"}))
    schema.write_text('{}')
    assert cli.main(args) == 1
    assert "JSON array" in capsys.readouterr().err
    schema.write_text('[]')
    (tree / "modules/ignored").mkdir()
    assert cli.main(args) == 0
    assert "validation passed" in capsys.readouterr().out
    manifest.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "lambdas": [""]}))
    result = subprocess.run([str(ROOT / "scripts/build-all-lambdas.sh"), "--repo-root", str(tree), "--list"], capture_output=True, text=True)
    assert result.returncode != 0 and "invalid lambda path" in result.stderr


def test_duplicate_route_validation(tree, capsys):
    cli = load("register-discord-commands")
    first = tree / "modules/demo/module.manifest.json"
    other = tree / "modules/other"
    other.mkdir()
    (other / "discord.commands.json").write_text('[]')
    for kind in ("components", "user_commands", "message_commands"):
        first.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {kind: {"same": "worker"}}}))
        (other / "module.manifest.json").write_text(json.dumps({"name": "other", "commands": "discord.commands.json", "routes": {kind: {"same": {"lambda": "worker"}}}}))
        assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 1
        assert "duplicate " + kind in capsys.readouterr().err
    first.write_text(json.dumps({"name": "demo", "commands": "discord.commands.json", "routes": {"components": {"same": "worker"}}}))
    (other / "module.manifest.json").write_text(json.dumps({"name": "other", "commands": "discord.commands.json", "routes": {"modals": {"same": "discord-modal-same"}}, "lambdas": ["lambda/discord-modal-same"]}))
    folder = other / "lambda/discord-modal-same"
    folder.mkdir(parents=True)
    (folder / "main.cpp").write_text("int main() {}\n")
    assert cli.main(["--repo-root", str(tree), "--validate-only"]) == 0
    capsys.readouterr()


def test_registration_merges_selected_schemas(tree, capsys, monkeypatch):
    cli = load("register-discord-commands")
    for name in ("alpha", "zeta"):
        directory = tree / "modules" / name
        directory.mkdir()
        (directory / "module.manifest.json").write_text(json.dumps({"name": name, "commands": "discord.commands.json", "routes": {"commands": {name: "worker"}}}))
        (directory / "discord.commands.json").write_text(json.dumps([{"name": name, "description": "d"}]))
    requests = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'[]'
    def send(request, timeout):
        requests.append(json.loads(request.data))
        return Response()
    monkeypatch.setattr(cli.urllib.request, "urlopen", send)
    args = ["--repo-root", str(tree), "--application-id", "123", "--bot-token", "test"]
    assert cli.main(args) == 0
    assert [c["name"] for c in requests[-1]] == ["alpha", "zeta"]
    assert cli.main(args + ["--module-path", "modules/zeta"]) == 0
    assert [c["name"] for c in requests[-1]] == ["zeta"]
    assert "Updated" in capsys.readouterr().out


def test_generated_override_rules(tree, capsys):
    cli = load("generate-terraform-modules")
    path = tree / "modules/demo/module.manifest.json"
    routes = {"commands": {"a b": "discord-cmd-a-b", "c d": "custom-command", "${foo}%{bar}": "worker"},
              "user_commands": {"Report User": "discord-usercmd-report-user", "Block User": "custom-user"},
              "message_commands": {"Pin Message": "discord-msgcmd-pin-message", "Flag Message": "custom-message"},
              "components": {"pager": "discord-component-pager", "other": "custom-component"}}
    folder = tree / "modules/demo/lambdas/discord-component-pager"
    folder.mkdir(parents=True)
    (folder / "main.cpp").write_text("int main() {}\n")
    path.write_text(json.dumps({"name": "demo", "routes": routes, "lambdas": ["lambdas/discord-component-pager"]}))
    args = ["--repo-root", str(tree)]
    assert cli.main(args) == 0
    contents = (tree / "infra/terraform/generated_modules.tf").read_text()
    for key in ("c d", "Block User", "Flag Message", "other"):
        assert f'"{key}" =' in contents
    for key in ("a b", "Report User", "Pin Message", "pager"):
        assert f'"{key}" =' not in contents
    assert '"$${foo}%%{bar}"' in contents
    capsys.readouterr()
    path.write_text(json.dumps({"name": "demo", "routes": {"components": {"x" * 3500: "worker"}}}))
    assert cli.main(args) == 1
    assert "discord-message-component-handler" in capsys.readouterr().err


def test_empty_generated_wiring(tree, capsys):
    cli = load("generate-terraform-modules")
    shutil.rmtree(tree / "modules")
    assert cli.main(["--repo-root", str(tree)]) == 0
    directory = tree / "infra/terraform"
    assert 'module "' not in (directory / "generated_modules.tf").read_text()
    assert "value       = []" in (directory / "generated_module_outputs.tf").read_text()
    module = tree / "modules/demo/terraform"
    module.mkdir(parents=True)
    (module.parent / "module.manifest.json").write_text(json.dumps({"name": "demo", "terraform": "terraform"}))
    (module / "main.tf").write_text("")
    (module / "outputs.tf").write_text('output "name" {\n value = "demo"\n}\n')
    assert cli.main(["--repo-root", str(tree)]) == 0
    outputs = (directory / "generated_module_outputs.tf").read_text()
    assert "value       = []" in outputs and "module.demo.lambda_names" not in outputs
    capsys.readouterr()


@pytest.mark.parametrize("script, arguments", [
    ("ci-pipeline.py", ["--stage", "fuzz", "--night"]),
    ("affected.py", ["--all", "--json", "--root-onl"]),
])
def test_ci_entry_points_reject_abbreviated_options(script, arguments):
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / script), *arguments], capture_output=True, text=True)
    assert result.returncode == 2
    assert f"unrecognized arguments: {arguments[-1]}" in result.stderr
