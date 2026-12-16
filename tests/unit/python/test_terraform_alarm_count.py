from pathlib import Path
import re

ROOT = Path(__file__).parents[3]


def alarm_count(contents):
    return sum(len(re.findall(r'(?m)^\s*resource\s+"aws_cloudwatch_metric_alarm"\s+"', text)) for text in contents)


def test_cloudwatch_alarm_budget():
    paths = list((ROOT / "infra/terraform").glob("*.tf"))
    for module in (ROOT / "modules").glob("*/terraform"):
        paths.extend(module.glob("*.tf"))
    assert alarm_count(p.read_text() for p in paths) <= 10
    assert alarm_count(['resource "aws_cloudwatch_metric_alarm" "bad" {}\n' * 11]) > 10
