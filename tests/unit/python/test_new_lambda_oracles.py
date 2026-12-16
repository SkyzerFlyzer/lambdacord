"""HARNESS checks verify validator oracles against generated modules."""
from discord_modules import check_route_consistency, discover_modules, validate_module_manifests
from test_new_lambda import base_manifest, read_manifest, run_cli


class TestGeneratedModuleValidation:
    def test_generated_module_passes_full_validation(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        run_cli(repo_root, "--module", "demo", "--kind", "command",
                "--path", "group sub")
        validate_module_manifests(repo_root)  # must not raise
        result = check_route_consistency(discover_modules(repo_root))
        assert result["errors"] == []

    def test_one_word_path_top_command(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        run_cli(repo_root, "--module", "demo", "--kind", "command", "--path", "ping")
        manifest = read_manifest(repo_root)
        assert manifest["routes"]["commands"]["ping"] == "discord-cmd-ping"
        validate_module_manifests(repo_root)
        assert check_route_consistency(discover_modules(repo_root))["errors"] == []

    def test_three_word_path_group_subcommand(self, repo_root, make_module):
        make_module("demo", base_manifest(), commands=[])
        run_cli(repo_root, "--module", "demo", "--kind", "command",
                "--path", "cfg user add")
        manifest = read_manifest(repo_root)
        assert manifest["routes"]["commands"]["cfg user add"] == "discord-cmd-cfg-user-add"
        validate_module_manifests(repo_root)
        assert check_route_consistency(discover_modules(repo_root))["errors"] == []

