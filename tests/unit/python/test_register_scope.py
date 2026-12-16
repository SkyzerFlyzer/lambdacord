"""Exercise registration scope through the CLI with an HTTP boundary stub."""
import importlib.util
from pathlib import Path

import pytest


def test_global_overrides_environment_and_conflicts_with_guild(monkeypatch, repo_root, make_module):
    path = Path(__file__).resolve().parents[3] / 'scripts/register-discord-commands.py'
    spec = importlib.util.spec_from_file_location('register_commands_scope', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv('DISCORD_GUILD_ID', 'configured')
    make_module('demo', {'name': 'demo', 'commands': 'discord.commands.json'}, commands=[])
    calls = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'[]'
    def request(req, timeout):
        calls.append((req.full_url, req.data, req.get_method()))
        return Response()
    monkeypatch.setattr(module.urllib.request, 'urlopen', request)
    base = ['--repo-root', str(repo_root), '--application-id', 'app', '--bot-token', 'token']
    assert module.main(base + ['--global']) == 0
    assert calls[-1] == ('https://discord.com/api/v10/applications/app/commands', b'[]', 'PUT')
    assert module.main(base) == 0
    assert calls[-1][0].endswith('/applications/app/guilds/configured/commands')
    with pytest.raises(SystemExit):
        module.main(base + ['--global', '--guild-id', 'other'])
    assert len(calls) == 2
