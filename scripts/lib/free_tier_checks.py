#!/usr/bin/env python3
"""Pure checks for AWS free-tier JSON responses and Terraform plan JSON."""
import json
import sys


def usage(data):
    rows = data.get("freeTierUsages", [])
    failures = []
    for row in rows:
        actual = float(row.get("actualUsageAmount", 0))
        forecast = float(row.get("forecastedUsageAmount", 0))
        limit = float(row.get("limit", 0))
        print(f"{row.get('service')} {row.get('usageType')}: actual={actual:g} forecast={forecast:g} limit={limit:g} {row.get('unit', '')}")
        if limit and forecast > 0.8 * limit:
            failures.append(f"{row.get('service')} {row.get('usageType')} forecast {forecast:g} exceeds 80% of {limit:g}")
    return failures


def dynamodb(data):
    if "Tables" in data:
        failures = []
        rcu = wcu = 0
        for table in data["Tables"]:
            table_name = table.get("TableName", "table")
            billing = table.get("BillingModeSummary", {}).get("BillingMode", "PROVISIONED")
            if billing == "PAY_PER_REQUEST": failures.append(f"{table_name}: PAY_PER_REQUEST billing")
            if table.get("SSEDescription", {}).get("SSEType") == "KMS": failures.append(f"{table_name}: KMS encryption")
            if table.get("PointInTimeRecoveryDescription", {}).get("PointInTimeRecoveryStatus") == "ENABLED": failures.append(f"{table_name}: PITR enabled")
            items = [table] + table.get("GlobalSecondaryIndexes", [])
            for item in items:
                capacity = item.get("ProvisionedThroughput", {})
                rcu += int(capacity.get("ReadCapacityUnits", 0)); wcu += int(capacity.get("WriteCapacityUnits", 0))
        if data.get("BackupSummaries"): failures.append("DynamoDB backups exist")
        if rcu > 25: failures.append(f"DynamoDB RCU total {rcu} exceeds 25")
        if wcu > 25: failures.append(f"DynamoDB WCU total {wcu} exceeds 25")
        return failures
    failures = []
    rcu = wcu = 0
    table = data.get("Table", data)
    name = table.get("TableName", "table")
    billing = table.get("BillingModeSummary", {}).get("BillingMode", "PROVISIONED")
    if billing == "PAY_PER_REQUEST": failures.append(f"{name}: PAY_PER_REQUEST billing")
    if table.get("SSEDescription", {}).get("SSEType") == "KMS": failures.append(f"{name}: KMS encryption")
    if table.get("PointInTimeRecoveryDescription", {}).get("PointInTimeRecoveryStatus") == "ENABLED": failures.append(f"{name}: PITR enabled")
    def add(item):
        nonlocal rcu, wcu
        throughput = item.get("ProvisionedThroughput", {})
        rcu += int(throughput.get("ReadCapacityUnits", 0))
        wcu += int(throughput.get("WriteCapacityUnits", 0))
    add(table)
    for index in table.get("GlobalSecondaryIndexes", []): add(index)
    if data.get("BackupSummaries"): failures.append(f"{name}: backups exist")
    if rcu > 25: failures.append(f"DynamoDB RCU total {rcu} exceeds 25")
    if wcu > 25: failures.append(f"DynamoDB WCU total {wcu} exceeds 25")
    return failures


def lambda_functions(data):
    failures = []
    limit = data.get("AccountLimit", {}).get("ConcurrentExecutions")
    if limit is not None:
        print(f"Lambda ConcurrentExecutions: {limit}")
        if int(limit) < 100: print("WARN: request the free quota increase with: aws service-quotas request-service-quota-increase --service-code lambda --quota-code L-B99A9384 --desired-value 1000")
    for fn in data.get("Functions", []):
        reserved = fn.get("ReservedConcurrentExecutions")
        if reserved is not None and fn.get("FunctionName") != "discord-interactions":
            failures.append(f"{fn.get('FunctionName')}: reserved concurrency is set ({reserved})")
    return failures


def exists(data):
    if isinstance(data, list): return [f"unexpected resources found: {len(data)}"] if data else []
    for key in ("Buckets", "Items", "RestApis", "Secrets", "NatGateways", "Addresses", "AdvancedParameters", "CustomerKeys"):
        if data.get(key): return [f"unexpected {key}: {len(data[key])}"]
    return []


def warnings(data):
    out = []
    groups = data.get("logGroups", [])
    for group in groups:
        if "retentionInDays" not in group: out.append(f"WARN: log group {group.get('logGroupName')} has no retention")
    alarms = data.get("MetricAlarms", [])
    if len(alarms) > 10: out.append(f"WARN: {len(alarms)} CloudWatch alarms exceeds 10")
    return out


def billing_warning(plan_json):
    email = plan_json.get("variables", {}).get("billing_alert_email", {}).get("value")
    if not email:
        return "WARN: billing_alert_email is empty; billing alerts are disabled."
    return None


def plan(data):
    failures = []
    forbidden = {"aws_s3_bucket", "aws_apigatewayv2_api", "aws_api_gateway_rest_api", "aws_kms_key", "aws_lambda_event_source_mapping", "aws_budgets_budget_action"}
    rcu = wcu = 0
    for item in data.get("resource_changes", []):
        change = item.get("change", {})
        after = change.get("after") or {}
        if item.get("type") == "aws_dynamodb_table" and change.get("after") is not None:
            for entry in [after] + (after.get("global_secondary_index") or []):
                rcu += entry.get("read_capacity") or 0
                wcu += entry.get("write_capacity") or 0
        if not set(change.get("actions", [])) & {"create", "update"}: continue
        typ, name, after = item.get("type"), item.get("name"), change.get("after") or {}
        if typ in forbidden: failures.append(f"{typ}.{name} is prohibited")
        if typ == "aws_dynamodb_table" and after.get("billing_mode") == "PAY_PER_REQUEST": failures.append(f"{typ}.{name} uses PAY_PER_REQUEST")
        if typ == "aws_lambda_function" and (after.get("reserved_concurrent_executions") or 0) > 0 and after.get("function_name") != "discord-interactions": failures.append(f"{typ}.{name} reserves concurrency")
    if rcu > 25: failures.append(f"DynamoDB RCU total {rcu} exceeds 25")
    if wcu > 25: failures.append(f"DynamoDB WCU total {wcu} exceeds 25")
    return failures


def billing(data):
    warning = billing_warning(data)
    return [warning] if warning else []


CHECKS = {"usage": usage, "dynamodb": dynamodb, "lambda": lambda_functions, "exists": exists,
          "warnings": warnings, "plan": plan, "billing": billing}

def main(argv=None):
    check, path = (sys.argv[1:] if argv is None else argv)[:2]
    with open(path, encoding="utf-8") as source: data = json.load(source)
    failures = CHECKS[check](data)
    for failure in failures: print(failure if failure.startswith("WARN:") else f"FAIL: {failure}")
    return 1 if any(not x.startswith("WARN:") for x in failures) else 0

if __name__ == "__main__": sys.exit(main())
