"""Test the scaffolding generator through its CLI."""

import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "new-lambda.py"


def run_cli(repo_root, *args):
    """Invoke the generator against a tmp-dir modules root."""
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--modules-root",
            str(repo_root / "modules"),
            *args,
        ],
        capture_output=True,
        text=True,
    )


def snapshot(root):
    """Map of relative-path -> bytes for every file under ``root``."""
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def base_manifest(name="demo", **extra):
    manifest = {"name": name, "commands": "discord.commands.json"}
    manifest.update(extra)
    return manifest


def read_manifest(repo_root, module="demo"):
    path = repo_root / "modules" / module / "module.manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Command kind
# ---------------------------------------------------------------------------


class TestCommandKind:
    def test_creates_main_cpp_at_derived_path(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "group sub")
        assert result.returncode == 0, result.stderr
        main_cpp = (repo_root / "modules" / "demo" / "lambdas" / "commands"
                    / "discord-cmd-group-sub" / "main.cpp")
        assert main_cpp.exists()

    def test_adds_command_route(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        run_cli(repo_root, "--module", "demo", "--kind", "command",
                "--path", "group sub")
        manifest = read_manifest(repo_root)
        assert manifest["routes"]["commands"]["group sub"] == "discord-cmd-group-sub"

    def test_adds_lambda_folder_to_manifest(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        run_cli(repo_root, "--module", "demo", "--kind", "command",
                "--path", "group sub")
        manifest = read_manifest(repo_root)
        assert "lambdas/commands/discord-cmd-group-sub" in manifest["lambdas"]

    def test_schema_stub_appended(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        run_cli(repo_root, "--module", "demo", "--kind", "command",
                "--path", "group sub")
        commands = json.loads(
            (repo_root / "modules" / "demo" / "discord.commands.json").read_text()
        )
        names = [c.get("name") for c in commands]
        assert "group" in names


# ---------------------------------------------------------------------------
# Component / modal kinds
# ---------------------------------------------------------------------------


class TestComponentKind:
    def test_component_files_and_route(self, repo_root, make_module):
        make_module("demo", base_manifest())
        result = run_cli(repo_root, "--module", "demo", "--kind", "component",
                         "--path", "vote")
        assert result.returncode == 0, result.stderr
        main_cpp = (repo_root / "modules" / "demo" / "lambdas" / "components"
                    / "discord-component-vote" / "main.cpp")
        assert main_cpp.exists()
        manifest = read_manifest(repo_root)
        assert manifest["routes"]["components"]["vote"] == "discord-component-vote"


class TestModalKind:
    def test_modal_files_and_route(self, repo_root, make_module):
        make_module("demo", base_manifest())
        result = run_cli(repo_root, "--module", "demo", "--kind", "modal",
                         "--path", "feedback")
        assert result.returncode == 0, result.stderr
        main_cpp = (repo_root / "modules" / "demo" / "lambdas" / "modals"
                    / "discord-modal-feedback" / "main.cpp")
        assert main_cpp.exists()
        manifest = read_manifest(repo_root)
        assert manifest["routes"]["modals"]["feedback"] == "discord-modal-feedback"


# ---------------------------------------------------------------------------
# Autocomplete kind
# ---------------------------------------------------------------------------


class TestAutocompleteKind:
    def test_requires_option(self, repo_root, make_module):
        make_module("demo", base_manifest())
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "autocomplete",
                         "--path", "weather")
        assert result.returncode != 0
        assert "option" in (result.stderr + result.stdout).lower()
        assert snapshot(repo_root / "modules") == before

    def test_naming_with_option(self, repo_root, make_module):
        make_module("demo", base_manifest())
        result = run_cli(repo_root, "--module", "demo", "--kind", "autocomplete",
                         "--path", "weather", "--option", "city")
        assert result.returncode == 0, result.stderr
        main_cpp = (repo_root / "modules" / "demo" / "lambdas" / "autocomplete"
                    / "discord-autocomplete-weather-city" / "main.cpp")
        assert main_cpp.exists()
        manifest = read_manifest(repo_root)
        assert (manifest["routes"]["autocomplete"]["weather city"]
                == "discord-autocomplete-weather-city")


# ---------------------------------------------------------------------------
# Refusal on existing route
# ---------------------------------------------------------------------------


class TestRefusal:
    def test_refuses_existing_route(self, repo_root, make_module):
        make_module(
            "demo",
            base_manifest(
                lambdas=["lambdas/commands/discord-cmd-group-sub"],
                routes={"commands": {"group sub": "discord-cmd-group-sub"}},
            ),
            commands=[],
            lambda_mains=["lambdas/commands/discord-cmd-group-sub"],
        )
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "group sub")
        assert result.returncode != 0
        assert "exist" in (result.stderr + result.stdout).lower()
        assert snapshot(repo_root / "modules") == before


# ---------------------------------------------------------------------------
# Dry-run writes nothing
# ---------------------------------------------------------------------------


class TestDryRun:
    def test_dry_run_writes_nothing(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "group sub", "--dry-run")
        assert result.returncode == 0, result.stderr
        assert snapshot(repo_root / "modules") == before

    def test_dry_run_prints_plan(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "group sub", "--dry-run")
        assert "discord-cmd-group-sub" in result.stdout


# ---------------------------------------------------------------------------
# Manifest formatting
# ---------------------------------------------------------------------------


class TestManifestFormatting:
    def test_route_keys_sorted_and_indent_two(self, repo_root, make_module):
        make_module(
            "demo",
            base_manifest(routes={"commands": {"zebra cmd": "discord-cmd-zebra-cmd"}}),
            commands=[],
        )
        run_cli(repo_root, "--module", "demo", "--kind", "command",
                "--path", "alpha beta")
        text = (repo_root / "modules" / "demo" / "module.manifest.json").read_text()
        manifest = json.loads(text)
        assert list(manifest["routes"]["commands"].keys()) == ["alpha beta", "zebra cmd"]
        # 2-space indent: top-level keys are prefixed by exactly two spaces.
        assert '\n  "routes"' in text or '\n  "name"' in text


# ---------------------------------------------------------------------------
# Next-step checklist
# ---------------------------------------------------------------------------


class TestChecklist:
    def test_prints_build_and_register_commands(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "group sub")
        assert "build-lambda.sh" in result.stdout
        assert "register-discord-commands.py" in result.stdout


# ---------------------------------------------------------------------------
# Template content — command kind (AGENTS.md rule compliance)
# ---------------------------------------------------------------------------


class TestClobberGuard:
    def test_refuses_existing_main_cpp_without_route(self, repo_root, make_module):
        # A hand-written main.cpp with no manifest route must NOT be silently
        # overwritten just because no route entry exists yet.
        make_module(
            "demo",
            base_manifest(),
            commands=[],
            lambda_mains=["lambdas/commands/discord-cmd-group-sub"],
        )
        main_cpp = (repo_root / "modules" / "demo" / "lambdas" / "commands"
                    / "discord-cmd-group-sub" / "main.cpp")
        main_cpp.write_text("// hand written, do not clobber\n", encoding="utf-8")
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "group sub")
        assert result.returncode != 0
        assert "exist" in (result.stderr + result.stdout).lower()
        assert snapshot(repo_root / "modules") == before


class TestInputHygiene:
    def test_rejects_component_path_with_colon(self, repo_root, make_module):
        make_module("demo", base_manifest())
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "component",
                         "--path", "vote:extra")
        assert result.returncode != 0
        assert ":" in (result.stderr + result.stdout)
        assert snapshot(repo_root / "modules") == before

    def test_rejects_modal_path_with_colon(self, repo_root, make_module):
        make_module("demo", base_manifest())
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "modal",
                         "--path", "feed:back")
        assert result.returncode != 0
        assert snapshot(repo_root / "modules") == before

    def test_rejects_command_path_with_uppercase(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        before = snapshot(repo_root / "modules")
        result = run_cli(repo_root, "--module", "demo", "--kind", "command",
                         "--path", "Group sub")
        assert result.returncode != 0
        assert "lowercase" in (result.stderr + result.stdout).lower()
        assert snapshot(repo_root / "modules") == before


# ---------------------------------------------------------------------------
# Template content — autocomplete kind (sync {type:8} choices)
# ---------------------------------------------------------------------------


class TestTypeAwareSchemaReuse:
    def test_context_menu_entry_is_not_mutated(self, repo_root, make_module):
        make_module("menus", base_manifest(name="menus"),
                    commands=[{"name": "report", "type": 2}])

        result = run_cli(repo_root, "--module", "menus", "--kind", "command",
                         "--path", "report")
        assert result.returncode == 0, result.stderr

        commands_path = repo_root / "modules" / "menus" / "discord.commands.json"
        entries = json.loads(commands_path.read_text(encoding="utf-8"))
        context_menu = [e for e in entries if e.get("type") == 2]
        chat_input = [e for e in entries if e.get("type") in (None, 1)]
        assert context_menu == [{"name": "report", "type": 2}]
        assert len(chat_input) == 1
        assert chat_input[0]["name"] == "report"
        assert "description" in chat_input[0]
