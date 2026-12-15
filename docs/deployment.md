# Deployment

Root Terraform lives in `infra/terraform`. It deploys the generic framework
infrastructure and calls each installed module's Terraform explicitly.

## Free-tier constraints

Keep deployed resources within the AWS always-free tier. In particular:

| Never use | Use instead |
|---|---|
| DynamoDB `PAY_PER_REQUEST` (on-demand has no free requests) | `PROVISIONED` with explicit small `read_capacity` / `write_capacity`. The always-free allowance is 25 RCU + 25 WCU per Region, summed over every table **and** GSI. No autoscaling. |
| `reserved_concurrent_executions` on any function | delete the attribute. The account Lambda concurrency limit is **10**, and AWS keeps ≥ 100 unreserved, so any reservation fails at apply. Sole exception: the root ingress line `reserved_concurrent_executions = each.key == "discord-interactions" ? var.ingress_reserved_concurrency : null`, whose variable defaults to `null`. |
| `aws_lambda_provisioned_concurrency_config` | nothing |
| API Gateway (REST or HTTP; its free tier lasts 12 months only) | Lambda Function URL (no extra charge) |
| Customer-managed KMS keys (`aws_kms_key`, $1/month each) | the AWS-managed `aws/ssm` key. KMS requests are free up to 20,000 a month, so keep decrypts low. |
| Secrets Manager | SSM SecureString parameters, Standard tier (free) |
| SSM Advanced tier or the higher-throughput setting | Standard tier, standard throughput |
| NAT gateways, EIPs, X-Ray | nothing |
| More than 10 CloudWatch alarms or 10 custom metrics account-wide | stay within 10 |
| SQS event-source mappings (idle long-polling is billed) | direct async Lambda invoke |
| DynamoDB `point_in_time_recovery { enabled = true }`, AWS Backup plans | nothing (never free) |
| DynamoDB `server_side_encryption { enabled = true }` (selects the billed AWS-managed `aws/dynamodb` key) | omit the block (the default AWS-owned key is free) |
| S3 buckets of any kind (no always-free S3) | DynamoDB items, or nothing |
| `ephemeral_storage` above 512 MB | the 512 MB default |
| Cost Explorer API (`aws ce`, $0.01 per request), Budgets **actions** (`aws_budgets_budget_action`), Budgets **reports** ($0.01 each) | `aws freetier get-free-tier-usage` (free); alert-only `aws_budgets_budget` (free) |

The optional root idempotency table uses 1 RCU and 1 WCU by default. Module
capacity budgets are documented in each module's README; see the
[module manifest contract](modules.md#dynamodb-capacity-budget) for the
generator's account and Region budget check.

| Table or index | RCU | WCU |
|---|---:|---:|
| Root idempotency | 1 | 1 |
| **Total** | **1** | **1** |

Free allowances you may rely on: Lambda (1M requests and 400k GB-s/month),
SQS (1M requests), SNS (1M publishes and 1,000 email deliveries), CloudFront
(1 TB out and 10M requests), EventBridge Scheduler (14M invocations), and
CloudWatch Logs (5 GB/month shared by ingestion, storage and Insights scans).

An apply warns when the effective `billing_alert_email` is empty. Set `billing_alert_email` to enable the optional $1 monthly alert-only AWS
Budget, email topic, and ingress throttle alarm. Confirm the SNS subscription
from the email AWS sends. Also opt in to **Free Tier usage alerts** in the
Billing console under Billing preferences; this free setting is console-only.
The free-tier checker reports all checks even if one fails. Its plan check sums provisioned table and index capacity across changed and unchanged tables.

Run `scripts/check-free-tier.sh` before and after every apply to inspect live
usage and resources. Apply plans are checked for known chargeable resources;
`--i-accept-charges` explicitly overrides that static check.

The unauthenticated ingress Function URL shares the account's 10 Lambda
concurrency slots, so a request flood can throttle every function. Request the
free quota increase with `aws service-quotas request-service-quota-increase
--service-code lambda --quota-code L-B99A9384 --desired-value 1000`. After the
limit is at least 110, set `ingress_reserved_concurrency` (for example, 5) to
protect capacity for ingress.

## Generated wiring

Terraform cannot dynamically instantiate arbitrary module sources by scanning
the filesystem, so this repo generates the root wiring from installed module
manifests into `infra/terraform/generated_*.tf`:

```bash
python3 scripts/generate-terraform-modules.py
```

This emits root module calls, pass-through variables, manifest locals
(including the merged `ephemeral_defer` allowlist), and module output
proxies. Run it after adding or removing module Terraform, or after changing
any manifest `ephemeral_defer` flag.

To generate wiring for only a selected module set, repeat `--module-path`:

```bash
python3 scripts/generate-terraform-modules.py \
  --module-path modules/nitrado-core \
  --module-path modules/ark-survival-ascended
```

**Never edit `infra/terraform/generated_*.tf` by hand** — update module
manifests/module Terraform and rerun the generator.

## Deploying

Build all zip artifacts first:

```bash
scripts/build-all-lambdas.sh
```

Then configure and deploy from the root stack:

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# fill in the root variables
terraform init
terraform validate
terraform plan
terraform apply
```

Or use the wrapper script from the repo root:

```bash
scripts/terraform-deploy.sh plan
scripts/terraform-deploy.sh apply
```

The wrapper regenerates the `generated_*.tf` files from installed module
manifests before running Terraform, and builds Lambda zips unless you pass
`--skip-build`. Supported actions: `init`, `validate`, `plan`, `apply`,
and `output`.

For a selective build and deployment, pass the same repeatable module paths to
the wrapper; it forwards them to both Terraform generation and the build:

```bash
scripts/terraform-deploy.sh plan \
  --module-path modules/nitrado-core \
  --module-path modules/ark-survival-ascended
scripts/terraform-deploy.sh apply \
  --module-path modules/nitrado-core \
  --module-path modules/ark-survival-ascended
```

The selected paths are the complete desired module set for that Terraform run,
not merely update targets. If the same Terraform state already manages an
omitted module, Terraform may plan to destroy it. Always review the selective
plan before applying. The root framework infrastructure and five router
Lambdas remain included.

## After the first apply

The root stack outputs the Discord interactions Function URL. Use that URL as
the **Interactions Endpoint URL** in the Discord Developer Portal.

The AWS CLI must support `aws lambda add-permission --invoked-via-function-url`. Check with `aws lambda add-permission help`. Verified on aws-cli 1.44.65; current v2 also supports it.

The framework creates CloudWatch log groups for all five router Lambdas with
`log_retention_days` (30 days by default). Set `ingress_reserved_concurrency`
to cap concurrent Discord ingress executions; its default `null` leaves
concurrency unreserved. The application-command, message-component, and modal
routers use asynchronous invocation settings with a 15-minute maximum event
age and two retries. Events that still fail are sent to the
`<project_name>-router-failures` SQS queue, retained for 4 days. The ingress
Function URL has no CORS policy because Discord calls it server-to-server.

The ingress Lambda has a 3-second timeout and 512 MB of memory by default
(`ingress_lambda_timeout` and `ingress_lambda_memory_size`). This keeps its
synchronous invocation path within Discord's 3-second response budget while
giving the C++ runtime more memory for cold starts. The remaining routing
Lambdas use `router_lambda_timeout` (10 seconds) and
`router_lambda_memory_size` (256 MB) by default.

Each framework Lambda has its own execution role. Ingress can invoke only the
four framework handlers. The command and component handlers can invoke their
respective `discord-*` worker prefixes and their configured route overrides;
the modal and autocomplete handlers can invoke only their respective worker
prefixes. Function names use these fixed prefixes without `project_name`, so
wildcards cover matching functions in the same AWS account and region. Only the
three asynchronous handlers can send failed events to the failure queue. Worker
roles own any DynamoDB permissions needed for durable deduplication.

## Module Terraform

For module-specific Terraform variables, resources, and outputs, read that
module's `README.md`. Modules may provide their own
`terraform.tfvars.example` with values to copy into the root stack's
`terraform.tfvars` or pass as an additional Terraform var-file.

## Optional: durable interaction dedup table

Cross-container interaction dedup (see
[Errors & Idempotency](error-handling.md#durable-cross-container-dedup)) is
opt-in: provision the DynamoDB table via the root
`discord_idempotency_table_enabled` Terraform variable and set
`DISCORD_IDEMPOTENCY_TABLE` on the worker Lambdas that should use it.

Router failure queue records contain interaction tokens (valid for 15 minutes) and user data. Records are retained for four days; an alarm is enabled when a billing alert email is configured.
