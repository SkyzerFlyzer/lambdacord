"""Check installed Terraform routing policies."""

import importlib.util

import pytest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
GENERATOR = REPO_ROOT / "scripts/generate-terraform-modules.py"


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_terraform_modules", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_router_wiring(main):
    generator = load_generator()
    assert all(not env for env in generator.generated_env_values([]).values())
    for local, env, _ in generator.ROUTE_KINDS.values():
        assert f"length(local.{local}) == 0 ? {{}}" in main
        assert f"{env} = jsonencode(local.{local})" in main
    targets = main.split("  router_invoke_targets = {", 1)[1].split("\n  router_invoke_arns", 1)[0]
    ingress, command = targets.split('    "discord-application-command-handler" = concat(', 1)
    command, component = command.split('    "discord-message-component-handler" = concat(', 1)
    component, remaining = component.split('    "discord-modal-handler"', 1)
    assert all(f'"{name}"' in ingress for name in (
        "discord-application-command-handler", "discord-message-component-handler",
        "discord-modal-handler", "discord-autocomplete-handler"))
    assert "*" not in ingress and "overrides" not in ingress
    for prefix in ("discord-cmd-*", "discord-usercmd-*", "discord-msgcmd-*"):
        assert prefix in command
    for kind in ("command", "user_command", "message_command"):
        assert f"values(local.discord_{kind}_route_overrides)" in command
    assert "discord-component-*" in component
    assert "values(local.discord_component_route_overrides)" in component
    assert '"discord-modal-*"' in remaining and '"discord-autocomplete-*"' in remaining
    assert "discord-error-mapper-*" not in main
    assert "aws_iam_role.router_lambda[each.key].arn" in main
    assert "resources = local.router_invoke_arns[each.key]" in main
    assert 'for_each = local.async_routers' in main


def test_empty_maps_are_omitted_and_iam_is_scoped_to_router_targets():
    main = (REPO_ROOT / "infra/terraform/main.tf").read_text()
    check_router_wiring(main)
    with pytest.raises(AssertionError):
        check_router_wiring(main.replace("DISCORD_COMMAND_ROUTES =", "BROKEN_COMMAND_ROUTES ="))


def test_installed_modules_generated_environment_is_within_limit():
    generator = load_generator()
    modules = generator.discover_modules(REPO_ROOT)
    values = generator.validate_generated_env_size(modules)
    def check(values):
        assert all(sum(len(value.encode("utf-8")) for value in env.values()) <= 3500
                   for env in values.values())
    check(values)
    with pytest.raises(AssertionError):
        check({"bad": {"route": "é" * 1751}})
