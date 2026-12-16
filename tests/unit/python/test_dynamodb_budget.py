import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("directory", [path.parent for path in sorted(ROOT.glob("modules/*/module.manifest.json"))],
                         ids=lambda path: path.name)
def test_installed_module_defaults_match_manifest(directory):
    manifest = json.loads((directory / "module.manifest.json").read_text())
    if "dynamodb" not in manifest:
        pytest.skip("module declares no DynamoDB capacity")
    variables = (directory / "terraform" / "variables.tf").read_text()
    main = (directory / "terraform" / "main.tf").read_text()
    check_defaults(manifest, variables, main)
    with pytest.raises(AssertionError):
        check_defaults({**manifest, "dynamodb": {"read_capacity": -1, "write_capacity": -1}}, variables, main)


def check_defaults(manifest, variables, main):
    blocks = re.findall(r'variable\s+"(\w+_(?:read|write)_capacity)"\s*\{([^}]*)\}', variables, re.S)
    assert blocks
    totals = {"read_capacity": 0, "write_capacity": 0}
    for variable, body in blocks:
        default = re.search(r'\bdefault\s*=\s*(\d+)', body)
        assert default, variable
        kind = "read_capacity" if variable.endswith("_read_capacity") else "write_capacity"
        totals[kind] += int(default.group(1))
        assert len(re.findall(r'\b(?:read|write)_capacity\s*=\s*var\.' + re.escape(variable) + r'\b', main)) == 1, variable
    for kind, capacity in re.findall(r"^\s*(read_capacity|write_capacity)\s*=\s*(\d+)\s*$", main, re.M):
        totals[kind] += int(capacity)
    assert totals == manifest["dynamodb"]
