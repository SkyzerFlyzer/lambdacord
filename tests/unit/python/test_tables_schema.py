import json
import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
MODULES = ("nitrado-core", "ark-survival-ascended", "ark-survival-evolved")
CASES = [("root", ROOT / "infra" / "terraform", ROOT / "tests" / "scenarios" / "tables.json")]
for module in MODULES:
    directory = ROOT / "modules" / module
    if (directory / "module.manifest.json").is_file():
        CASES.append((module, directory / "terraform", directory / "tests" / "scenarios" / "tables.json"))


def assignment(block, key):
    match = re.search(rf'^\s*{key}\s*=\s*"([^"]+)"', block, flags=re.MULTILINE)
    return match[1] if match else None


def key_schema(block):
    return [{"AttributeName": name, "KeyType": kind}
            for key, kind in (("hash_key", "HASH"), ("range_key", "RANGE"))
            if (name := assignment(block, key)) is not None]


def schemas_from_terraform(terraform_dir):
    result = {}
    for path in sorted(terraform_dir.glob("*.tf")):
        for resource, block in re.findall(
            r'^resource "aws_dynamodb_table" "([^"]+)" \{\n(.*?)^\}',
            path.read_text(), flags=re.MULTILINE | re.DOTALL,
        ):
            name = assignment(block, "name")
            assert name.startswith("${var.project_name}-"), f"{path}: unsupported table name {name!r}"
            attributes = re.findall(r"^  attribute \{\n(.*?)^  \}", block, flags=re.MULTILINE | re.DOTALL)
            indexes = re.findall(r"^  global_secondary_index \{\n(.*?)^  \}", block,
                                 flags=re.MULTILINE | re.DOTALL)
            result[resource] = {
                "TableName": name.replace("${var.project_name}", "scenario", 1),
                "KeySchema": key_schema(block.split("\n  global_secondary_index", 1)[0]),
                "AttributeDefinitions": {assignment(attr, "name"): assignment(attr, "type")
                                         for attr in attributes},
                "GlobalSecondaryIndexes": {
                    assignment(index, "name"): {
                        "KeySchema": key_schema(index),
                        "Projection": {
                            "ProjectionType": assignment(index, "projection_type"),
                            **({"NonKeyAttributes": json.loads(match[1])}
                               if (match := re.search(r"non_key_attributes\s*=\s*(\[[^\]]*\])", index))
                               else {}),
                        },
                    } for index in indexes
                },
            }
    return result


def schema_from_fixture(table):
    return {
        "TableName": table["TableName"],
        "KeySchema": table["KeySchema"],
        "AttributeDefinitions": {attr["AttributeName"]: attr["AttributeType"]
                                 for attr in table["AttributeDefinitions"]},
        "GlobalSecondaryIndexes": {
            index["IndexName"]: {"KeySchema": index["KeySchema"], "Projection": index["Projection"]}
            for index in table.get("GlobalSecondaryIndexes", [])
        },
    }


@pytest.mark.parametrize("name,terraform_dir,fixture", CASES, ids=[case[0] for case in CASES])
def test_tables_match_terraform(name, terraform_dir, fixture):
    check_schemas(name, terraform_dir, json.loads(fixture.read_text()))


def check_schemas(name, terraform_dir, tables):
    actual = {resource: schema_from_fixture(table) for resource, table in tables.items()}
    expected = schemas_from_terraform(terraform_dir)
    assert actual == expected, f"{name} scenario table schemas drifted from Terraform"


def test_tables_lint_rejects_wrong_partition_key():
    name, terraform_dir, fixture = CASES[0]
    tables = json.loads(fixture.read_text())
    tables["discord_idempotency"]["KeySchema"][0]["AttributeName"] = "wrong_key"
    with pytest.raises(AssertionError, match="schemas drifted"):
        check_schemas(name, terraform_dir, tables)
