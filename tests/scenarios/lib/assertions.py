import json
import re
from datetime import datetime, timezone

from .runtime import TestFailure


def matches(actual, expected):
    if isinstance(expected, dict):
        if set(expected) == {"$exact"}:
            return actual == expected["$exact"]
        if set(expected) == {"$json"}:
            if not isinstance(actual, str):
                return False
            try:
                return matches(json.loads(actual), expected["$json"])
            except json.JSONDecodeError:
                return False
        if set(expected) == {"$not"}:
            return not matches(actual, expected["$not"])
        if set(expected) == {"$integer_between"}:
            bounds = expected["$integer_between"]
            return (isinstance(actual, str) and re.fullmatch(r"-?[0-9]+", actual) is not None
                    and isinstance(bounds, list) and len(bounds) == 2
                    and bounds[0] <= int(actual) <= bounds[1])
        if set(expected) == {"$regex_integer_between"}:
            rule = expected["$regex_integer_between"]
            if not isinstance(actual, str) or not isinstance(rule, dict):
                return False
            pattern, bounds = rule.get("pattern"), rule.get("bounds")
            if (not isinstance(pattern, str) or not isinstance(bounds, list) or len(bounds) != 2
                    or any(type(bound) is not int for bound in bounds)):
                return False
            match = re.fullmatch(pattern, actual)
            return (match is not None and match.lastindex == 1
                    and isinstance(match.group(1), str)
                    and re.fullmatch(r"-?[0-9]+", match.group(1)) is not None
                    and bounds[0] <= int(match.group(1)) <= bounds[1])
        if set(expected) == {"$datetime_between"}:
            rule = expected["$datetime_between"]
            if not isinstance(actual, str) or not isinstance(rule, dict):
                return False
            fmt, bounds = rule.get("format"), rule.get("bounds")
            if (not isinstance(fmt, str) or not isinstance(bounds, list) or len(bounds) != 2
                    or any(type(bound) is not int for bound in bounds)):
                return False
            try:
                value = datetime.strptime(actual, fmt).replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                return False
            return bounds[0] <= value <= bounds[1]
        if set(expected) == {"$regex"}:
            return isinstance(actual, str) and re.search(expected["$regex"], actual) is not None
        if set(expected) == {"$contains"}:
            fragment = expected["$contains"]
            if isinstance(actual, list):
                return any(matches(item, fragment) for item in actual)
            return isinstance(actual, str) and fragment in actual
        return (isinstance(actual, dict)
                and all(key not in actual for key in expected.get("$absent", []))
                and all(key in actual and matches(actual[key], value)
                        for key, value in expected.items() if key != "$absent"))
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            matches(item, pattern) for item, pattern in zip(actual, expected)
        )
    return type(actual) is type(expected) and actual == expected


def check(actual, expected, label):
    if not matches(actual, expected):
        raise TestFailure(f"{label}: expected {expected!r}, got {actual!r}")


def check_requests(actual, expected):
    if isinstance(expected, list):
        check(actual, expected, "ordered requests")
        return
    if "count" in expected:
        check(len(actual), expected["count"], "request count")
    position = 0
    for pattern in expected.get("ordered", []):
        while position < len(actual) and not matches(actual[position], pattern):
            position += 1
        if position == len(actual):
            raise TestFailure(f"ordered request not found: {pattern!r}")
        position += 1
    for rule in expected.get("matching", []):
        pattern = rule["match"]
        count = sum(matches(request, pattern) for request in actual)
        check(count, rule["count"], f"request count matching {pattern!r}; observed {actual!r}")
    for rule in expected.get("same", []):
        selected = [request for request in actual if matches(request, rule["match"])]
        check(len(selected), rule["count"], "same-value request count")
        values = []
        for request in selected:
            value = request
            for part in rule["path"].split("."):
                if not isinstance(value, dict) or part not in value:
                    raise TestFailure(f"same-value request field missing: {rule['path']}")
                value = value[part]
            values.append(value)
        if not values or any(value != values[0] for value in values[1:]):
            raise TestFailure(f"request values differ for {rule['path']}")
