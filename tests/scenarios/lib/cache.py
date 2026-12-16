import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from .dynamodb import IMAGE
from .runtime import REPO_ROOT
from .worker import scenario_functions


def key(catalog, scenario):
    digest = hashlib.sha256()
    def add(name, content):
        digest.update(str(name).encode() + b'\0' + hashlib.sha256(content).digest())
    add('dynamodb', IMAGE.encode())
    add('scenario-name', scenario.name.encode())
    add('scenario', scenario.path.read_bytes())
    add('game', json.dumps(scenario.game, sort_keys=True).encode())
    for variable in ('LAMBDA_ARCH', 'DISCORD_TEST_PLATFORM', 'DISCORD_TEST_RUNTIME_IMAGE', 'DISCORD_TEST_CONTAINER_CMD'):
        add(variable, os.environ.get(variable, '').encode())
    for path in sorted((REPO_ROOT / 'tests/scenarios').rglob('*.py')):
        add(path.relative_to(REPO_ROOT), path.read_bytes())
    module_helper = REPO_ROOT / 'scripts/lib/discord_modules.py'
    add(module_helper.relative_to(REPO_ROOT), module_helper.read_bytes())
    config_paths = list(REPO_ROOT.glob('modules/*/tests/scenarios/*.json')) + list((REPO_ROOT / 'tests/scenarios').glob('*.json'))
    for path in sorted(config_paths):
        if path.name in ('env.json', 'tables.json', 'game.json', 'mocks.json'):
            add(path.relative_to(REPO_ROOT), path.read_bytes())
    text = scenario.path.read_text()
    for match in re.findall(r'\{\{fixture:([^{}]+)\}\}', text):
        path = (scenario.path.parent / match).resolve()
        add(path.relative_to(REPO_ROOT), path.read_bytes())
    for name in sorted(scenario_functions(catalog, [scenario])):
        zip_path = REPO_ROOT / 'packaged-lambdas' / f'{name}.zip'
        key_path = Path(str(zip_path) + '.key')
        if not zip_path.exists() or not key_path.exists():
            return None
        arch = os.environ.get('LAMBDA_ARCH', 'arm64')
        try:
            current = subprocess.check_output(['python3', str(REPO_ROOT / 'scripts/lib/build-key.py'), name, arch, 'build'], stderr=subprocess.DEVNULL).decode().strip()
        except subprocess.CalledProcessError:
            return None
        if current != key_path.read_text().strip():
            return None
        add(name, current.encode())
    return digest.hexdigest()
