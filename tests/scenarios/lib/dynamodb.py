import json
import time
import urllib.error
import urllib.request
import uuid

from .runtime import TestFailure, run, scenario_labels


IMAGE = "amazon/dynamodb-local:2.6.1"
REGION = "us-east-1"


def credentials(access_key):
    return (
        f"AWS4-HMAC-SHA256 Credential={access_key}/20260101/{REGION}/dynamodb/aws4_request,"
        " SignedHeaders=host;x-amz-date;x-amz-target, Signature=" + "0" * 64
    )


class DynamoLocal:
    def __init__(self):
        self.name = f"scenario-dynamodb-{uuid.uuid4().hex[:16]}"
        self.url = None

    def __enter__(self):
        try:
            run(["docker", "run", "-d", "--name", self.name, *scenario_labels(), "-p", "127.0.0.1::8000",
                 IMAGE, "-jar", "DynamoDBLocal.jar", "-disableTelemetry"])
            port = run(["docker", "port", self.name, "8000/tcp"]).stdout.decode().strip()
            self.url = f"http://{port}"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    self.call("ScenarioReady", "ListTables", {})
                    return self
                except OSError:
                    time.sleep(0.2)
            raise TestFailure("DynamoDB Local did not become ready")
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        run(["docker", "rm", "-f", self.name], check=False)

    def proxy(self, operation, raw, authorization, access_key):
        if f"Credential={access_key}/" not in authorization:
            raise TestFailure("DynamoDB request used the wrong scenario access key")
        request = urllib.request.Request(
            self.url + "/", data=raw,
            headers={
                "X-Amz-Target": f"DynamoDB_20120810.{operation}",
                "Authorization": authorization,
                "Content-Type": "application/x-amz-json-1.0",
            },
        )
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            headers = {}
            for key in ("Content-Type", "x-amzn-RequestId", "x-amzn-ErrorType"):
                if key in response.headers:
                    headers[key] = response.headers[key]
            return response.status, headers, response.read()

    def call(self, access_key, operation, body):
        status, _, payload = self.proxy(operation, json.dumps(body).encode(),
                                        credentials(access_key), access_key)
        if status != 200:
            error = json.loads(payload).get("__type", "unknown error")
            raise TestFailure(f"DynamoDB Local {operation} returned {status} ({error})")
        return json.loads(payload)

    def scan(self, access_key, table):
        query = {"TableName": table, "ConsistentRead": True}
        while True:
            page = self.call(access_key, "Scan", query)
            yield from page.get("Items", [])
            if "LastEvaluatedKey" not in page:
                return
            query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
