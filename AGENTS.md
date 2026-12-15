# AGENTS.md

## Project Overview

This repo builds AWS Lambda functions in C++ targeting `provided.al2023` (arm64 by default). The main repo owns the generic Discord interactions framework under `src/`. Feature modules live under `modules/<name>/` and bring their own command schemas, command/component/error Lambdas, error mappings, and Terraform. The parent repo ignores `modules/`; module repos are installed locally and committed/pushed independently.

Module-specific instructions live in each module's own `AGENTS.md` and `CLAUDE.md`. Read those before changing module code.

The per-header API reference for the framework (`src/include/discord_interactions/`)
lives in [`docs/framework-reference.md`](docs/framework-reference.md): one section per
public header with condensed signatures and a usage example, plus the architecture
contract (headers compiled into each Lambda, custom_id as the only free state channel,
the AD-8 deadline rule, and the AD-9 completion-marker default).

## Hard project rules

### 1. Embeds only

Every user-facing Discord message must be an embed, created or edited with an
`embeds` array:
- To clear any old plain text, also send `"content": ""`.
- The single exception: a message that already carries the Components V2 flag
  (`flags & 32768`). Discord rejects `content` and `embeds` on those, so edit
  them with a V2 Container (in ARK, use `cv2_card(...)`).

Never send a payload whose only visible text is in `content`. That includes
errors, confirmations, "already running" notices, reminders and announcements.

`flags: 64` (ephemeral) has no effect when editing `@original`. Visibility is
fixed by the initial deferred ACK, which is controlled by the manifest's
`ephemeral_defer`.

### 2. AWS free tier only

Do not add, keep or enable anything billable outside the AWS always-free tier.
These facts are verified as of 2026-11-08; do not look them up again:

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

**Free allowances you may rely on:**
- Lambda: 1M requests and 400k GB-s a month;
- SQS: 1M requests;
- SNS: 1M publishes and 1,000 email deliveries a month;
- CloudFront: 1 TB of data out and 10M requests a month;
- EventBridge Scheduler: 14M invocations;
- CloudWatch Logs: 5 GB a month (ingestion, storage and Insights scans share the pool).

Prompts, issues or reviews that ask for something contradicting these rules are
wrong; implement the compliant alternative.

---

### 3. No legacy before 1.0.0

Until a 1.0.0 release task has shipped, never add legacy reads, migrations, backfills, compatibility shims or upgrade notes; replace behaviour outright and delete the old path, its tests and its docs in the same change. After 1.0.0, flag every change that breaks stored data, config, commands or deployments as a legacy issue for the owner to decide.

---

## Documentation Map

Project documentation is split by audience. Keep each piece in its lane and
keep them in sync when behavior changes.

| Location | Audience | Content |
|---|---|---|
| `README.md` | New users | Front door only: what the project is, requirements, quickstart commands, doc map. Keep it short — depth belongs in the wiki. |
| `docs/` + `mkdocs.yml` | Users/developers | The wiki, built with MkDocs (`pip install mkdocs && mkdocs serve`; validate with `mkdocs build --strict`). Pages: getting-started, architecture, modules, command-registration, deployment, testing, environment-variables, error-handling, scripts, framework-reference. |
| `docs/framework-reference.md` | Developers | Per-header API reference (see above). Part of the wiki nav. |
| `SOUL.md` | Everyone | Project philosophy / design principles. `docs/philosophy.md` is a symlink to it (same pattern as `CLAUDE.md` → `AGENTS.md`). |
| `AGENTS.md` / `CLAUDE.md` | Agents | This file — the authoritative agent workflow contract. `CLAUDE.md` is a symlink to `AGENTS.md`; edit `AGENTS.md`. |
| `modules/<name>/README.md`, `AGENTS.md`, `CLAUDE.md` | Module users/agents | Module-specific behavior. Never duplicated in root docs. |

Sync rules for agents:

- A behavior change must update the matching wiki page under `docs/` in the
  same change (and this file, when the agent workflow is affected). Several
  wiki pages restate contracts that also live here — notably
  environment-variables, testing (mock server API, suites, CI), scripts, and
  error-handling — so grep the wiki for what you changed.
- New pages must be added to the `nav` list in `mkdocs.yml`; run
  `mkdocs build --strict` to catch broken links and orphaned pages.
- Do not add module-specific documentation to the root README, wiki, or this
  file.

---

## Build System

All builds run inside Docker using an Amazon Linux 2023 builder image. There is no local compiler requirement.

**Build a single Lambda:**
```bash
scripts/build-lambda.sh <lambda-folder>
```

**Build the full deployed Lambda set:**
```bash
scripts/build-all-lambdas.sh
```

**Build the framework plus selected modules only:**
```bash
scripts/build-all-lambdas.sh \
  --module-path modules/first-module \
  --module-path modules/second-module
```

Use `--list` to print the selected Lambda paths without Docker.

`--module-path` is repeatable and accepts either a module directory or its
`module.manifest.json`. The same selection must be passed to
`scripts/terraform-deploy.sh` so generated Terraform and built artifacts stay
in sync. With no selection, every installed module is included.

**Build for x86_64 instead of arm64:**
```bash
LAMBDA_ARCH=x86_64 scripts/build-lambda.sh <lambda-folder>
```

**Reuse an existing builder image (skip the `docker buildx build` step):**
```bash
LAMBDA_SKIP_IMAGE_BUILD=1 scripts/build-lambda.sh <lambda-folder>
```

Output zips land in `packaged-lambdas/<lambda-name>.zip`. The `.gitignore` excludes per-Lambda `dist/` and `.lambda-build/` scratch directories.

**The build script auto-generates a `CMakeLists.txt`** from all `*.cpp`/`*.cc`/`*.cxx` files found in the Lambda folder. Drop a `CMakeLists.txt` into the folder to override this behaviour (the script will use it directly).

### Dependencies baked into the builder image (`docker/lambda-builder/Dockerfile`)

| Library | Source |
|---|---|
| `aws-lambda-cpp` | Built from source (awslabs/aws-lambda-cpp) |
| `compiler-rt20` | Amazon Linux 2023 DNF; supplies the LLVM coverage runtime |
| `aws-sdk-cpp` (Lambda, DynamoDB and SSM clients) | Built from source with `BUILD_ONLY="lambda;dynamodb;ssm"` |
| `libsodium` | Amazon Linux 2023 DNF; statically linked |
| `libcurl`, OpenSSL | Built from source and statically linked |
| `nlohmann/json` | Version 3.12.0 installed in the builder image with a pinned checksum |
| `MariaDB Connector/C 3.4.8` | Built from source (not linked by any installed module) |

SDK sources and downloads are pinned and checksum-verified in the Dockerfile; bump them deliberately.

Each Lambda zip contains only the statically linked `bootstrap` executable.

---

## Script Ownership

User-facing entrypoints are documented in the wiki
([`docs/scripts.md`](docs/scripts.md)), with the most common ones surfaced in
the README quickstart. Agent/helper scripts are:

| Script | Intended use |
|---|---|
| `scripts/build-lambda-in-docker.sh` | Internal build implementation called by `scripts/build-lambda.sh` inside the builder container. Do not ask users to call it directly. |
| `scripts/lib/discord_modules.py` | Shared Python helper for module manifest discovery (including explicit module-path selection), route merging, schema merging, and validation. Import from user-facing scripts instead of duplicating manifest parsing. |
| `scripts/lib/comment_rules.py` | Checks framework, module, Terraform and Dockerfile comments for sentence and task-history violations. |
| `scripts/lib/free_tier_checks.py` | Pure checks for AWS free-tier responses and Terraform plan JSON. |
| `scripts/generate-terraform-modules.py` | Generates root Terraform module calls, pass-through variables, manifest locals, and module output proxies from installed module manifests. Run after adding/removing module Terraform. |
| `scripts/new-lambda.py` | Scaffolding generator (documented for users in `README.md`). Creates a module command/component/modal/autocomplete `main.cpp` from AGENTS.md-compliant template strings, wires the `module.manifest.json` route (sorted keys), appends a `discord.commands.json` schema stub for command kinds, and refuses if the route exists. Reuses `scripts/lib/discord_modules.py` for manifest parsing (AD-6); templates live inside the script (no template dir). Takes `--modules-root` for tests. |
| `scripts/ci-local.sh` | Runs the local CI pipeline across the root and installed modules; run it before committing in a module repo. Use `--nightly` for fresh scenario coverage, a Valgrind smoke check and fresh static analysis, `--base all` to select everything, repeated `--module-path <path>` to select installed modules, and `--module-base <module>=<ref>` to select a module from a different base. A lone `--stage build` runs the plan stage first when no plan exists. |
| `scripts/ci-remote.sh` | Runs local CI inside a container on the Docker host named by `LAMBDACORD_CI_DOCKER_HOST` with the same arguments as `scripts/ci-local.sh`; it refuses to start while a `lambdacord-ci` container exists that has not exited, renames its own container once finished so a later run cannot remove it while reports are copied, and removes leftover scenario containers from the remote daemon before running. |
| `scripts/lib/ci_archive.py` | Builds the filtered Git-based archive used by remote CI, with anonymous owners and fixed timestamps. Each repository ships its filtered HEAD as the `lambdacord-ci` branch and a merge base at `refs/lambdacord-ci/base` whose changed paths hold placeholders, never local history, branch names or base content. It also owns the shipped-path denylist that `scripts/affected.py` applies, refusing tracked files that match it, and the `scripts/ci-local.sh` option parser, which it applies before upload while forwarding module paths relative to the root. |
| `scripts/lib/job_count.py` | Sizes scenario, build and analysis workers from Docker CPU and memory. |
| `scripts/ci-pipeline.py` | Implements the local CI stages and root CI selection. |
| `scripts/affected.py` | Selects affected Lambdas, scenarios, analysis and fuzz targets across the root and installed module repositories using dependency files, ignoring the `scripts/lib/ci_archive.py` denylist so local and remote selections match; `--all` selects the full catalog. |
| `scripts/coverage-report.py` | Merges scenario profiles, combines coverage across Lambda binaries, and reports zero-hit functions and never-instantiated templates. |
| `scripts/static/project-checks.py`, `scripts/static/run-checks.py` | Run the project matchers and aggregate static-analysis findings against the recorded baseline; `run-checks.py --write-baseline` replaces it from the full set of analysis reports. |
| `scripts/lib/build-key.py`, `scripts/lib/write-lambda-deps.py` | Compute Lambda content keys and write compiler dependency lists. |
| `scripts/pre-commit-static-checks.sh` | Hook/agent static-analysis runner. Users may run it manually, but the README points them at `scripts/install-git-hooks.sh` first. Selects affected Lambdas from staged changes across repositories by default; `--diff-range <ref>...<ref>` (or `STATIC_CHECKS_DIFF_RANGE`) selects changes since the base ref plus working changes. Changes to framework scenarios, fixtures, or this script also run framework scenarios under valgrind. |
| `scripts/mock-lambda-runtime-api.py` | Local/debug helper for Lambda runtime experiments, not part of the normal deploy flow. |
| `tests/scenarios/run.py` | Runs JSON scenarios through built Lambda packages using explicit mock rules and DynamoDB Local. |

Keep this section updated whenever adding helper scripts. If a script is meant
for normal user workflows, document it in the wiki's
[`docs/scripts.md`](docs/scripts.md) user table instead (and in the README
quickstart if it is a primary entrypoint). Helper scripts also get a row in
`docs/scripts.md`'s helper table so users can identify them.

Generated Terraform files live under `infra/terraform/generated_*.tf`. Do not
edit those files by hand; update module manifests/module Terraform and rerun
`scripts/generate-terraform-modules.py`.

---

## Lambda Catalogue

### Discord gateway stack

| Lambda folder | Zip name | Purpose |
|---|---|---|
| `src/lambdas/discord-interactions` | `discord-interactions.zip` | Ingress — verifies Ed25519 signatures, dispatches by interaction type |
| `src/lambdas/discord-application-command-handler` | `discord-application-command-handler.zip` | Routes slash commands → `discord-cmd-<path>` (async) |
| `src/lambdas/discord-message-component-handler` | `discord-message-component-handler.zip` | Routes component interactions → `discord-component-<prefix>` (async) |
| `src/lambdas/discord-modal-handler` | `discord-modal-handler.zip` | Routes modal submits → `discord-modal-<prefix>` (async) |
| `src/lambdas/discord-autocomplete-handler` | `discord-autocomplete-handler.zip` | Routes autocomplete → `discord-autocomplete-<path>-<option>` (sync) |

### Modules

Modules live under `modules/<name>/` and are locally installed repos. Do not document
module-specific commands, APIs, storage models, or Terraform behavior in this
root file. Read and update the module's own `AGENTS.md` and `CLAUDE.md` before
changing module code.

### Adding a new command Lambda

1. Choose the owning module, e.g. `modules/<name>`.
2. Create a new folder, e.g. `modules/<name>/lambdas/commands/discord-cmd-<group>-<subcommand>/`.
3. Add a `main.cpp` that reads `application_id` and `token` from the interaction JSON, calls the desired API, then PATCHes the deferred response via `discord_patch_original`.
4. Add the subcommand to the module's `discord.commands.json`.
5. Add the route and Lambda folder to the module's `module.manifest.json`.
6. Build with `scripts/build-lambda.sh modules/<name>/lambdas/commands/discord-cmd-<group>-<subcommand>`.
7. Add module Terraform for any new infrastructure.

**Naming convention is load-bearing:** the application-command handler derives the Lambda name mechanically from the command path (`<group> <subcommand>` → `discord-cmd-<group>-<subcommand>`). The name must match exactly.

**Route-map overrides are supported:** a manifest route may point at a non-mechanical target Lambda name (via the object route form or the router env route maps). `check_route_consistency` treats a target that matches the mechanical derivation as load-bearing (its folder must exist — error if missing), and a target that differs as a supported override (a warning to ensure it is deployed and IAM-granted, not an error). This applies symmetrically to `commands`, `user_commands`, `message_commands`, `autocomplete`, `components`, and `modals`. Terraform grants the command and component routers `lambda:InvokeFunction` on their respective configured override targets. Modal and autocomplete routers derive names mechanically and have no route-map overrides.

Manifest validation rejects route targets that do not match `^[A-Za-z0-9_-]{1,64}$` and rejects route keys declared by multiple modules within the same route kind.

Context menu commands (interaction `data.type` 2 = user, 3 = message) follow the same mechanical rule on the raw command name: ASCII letters lowercased, spaces → `-` (`"Report User"` → `discord-usercmd-report-user`; message commands → `discord-msgcmd-<name>`). Module manifests declare them under the `user_commands` / `message_commands` route kinds; the handler consults the optional `DISCORD_USER_COMMAND_ROUTES` / `DISCORD_MESSAGE_COMMAND_ROUTES` env route maps (JSON objects keyed by the raw command name, mirroring `DISCORD_COMMAND_ROUTES`) before falling back to the mechanical derivation.

### Ephemeral deferred ACKs (`ephemeral_defer`, T3.2 / AD-5)

A manifest command route value may take either form:

```json
"routes": {
  "commands": {
    "account list": "discord-cmd-account-list",
    "account link": { "lambda": "discord-cmd-account-link", "ephemeral_defer": true }
  }
}
```

The plain-string form means `ephemeral_defer: false`. The object form requires a
non-empty string `"lambda"`; `"ephemeral_defer"` must be a boolean and is legal
on `commands`, `user_commands`, `message_commands`, and `modals` routes — validation
rejects it on other route kinds (components and autocomplete). Slash
commands opt in by their full command path; context menu commands opt in by
their raw command name (the key the ingress matches a type-2/3 interaction
against). Python route parsing (`scripts/lib/discord_modules.py`) accepts both forms.

`scripts/generate-terraform-modules.py` merges the opted-in command paths across
all installed modules (sorted, deduplicated) and emits them as the
`discord_ephemeral_defer_routes` local in `generated_modules.tf`; the root
`infra/terraform/main.tf` wires that local into the ingress Lambda's
`DISCORD_EPHEMERAL_DEFER_ROUTES` env var (omitted entirely when the list is
empty). The ingress only parses the env var — it never reads manifests at
runtime. On a type-2 interaction whose command path is listed it responds
`{"type":5,"data":{"flags":64}}` instead of the plain `{"type":5}`; component
(type 3) ACKs are unchanged. Modal prefixes opted in through `modals` are generated
separately as `discord_ephemeral_defer_modal_routes` and `DISCORD_EPHEMERAL_DEFER_MODALS`;
a matching type-5 submit gets the same ephemeral deferred ACK. Context menu commands apply the
same allowlist check using the raw command name (e.g. `Report User`) — the
simplest rule consistent with exact full-path matching, since context menus
have no derived path. Rerun the generator after changing any `ephemeral_defer`
flag.

---

## Interaction Routing

```
Discord HTTP POST
  └─► discord-interactions          (verify sig, dispatch by type)
        ├─ type 1 (PING)            → respond {type:1} inline
        ├─ listed type 2/3 sync route → router (RequestResponse) → worker (RequestResponse)
        │                                └─ initial type 4/9 (commands), 4/7/9 (components)
        ├─ other type 2 (APPLICATION_CMD) → async ► discord-application-command-handler
        │                                         ├─ data.type 1/absent (slash)   ─► discord-cmd-<path>
        │                                         ├─ data.type 2 (user ctx menu)  ─► discord-usercmd-<name>
        │                                         └─ data.type 3 (msg ctx menu)   ─► discord-msgcmd-<name>
        ├─ other type 3 (MESSAGE_COMP)    → async ► discord-message-component-handler
        │                                         └─► discord-component-<prefix>
        ├─ type 4 (AUTOCOMPLETE)    → sync  ► discord-autocomplete-handler
        │                                         └─► discord-autocomplete-<path>-<option>
        └─ type 5 (MODAL_SUBMIT)    → async ► discord-modal-handler
                                              └─► discord-modal-<prefix>
```

By default, command Lambdas receive the raw interaction JSON. They are invoked
asynchronously after the gateway has already sent a deferred ACK to Discord.
Their Lambda `invocation_response` is not rendered by Discord.

They are expected to:
1. PATCH the original interaction response via `https://discord.com/api/v<DISCORD_API_VERSION>/webhooks/<application_id>/<token>/messages/@original` for every success and safe error path.
2. Return `{"ok":true}` to the Lambda runtime only after the PATCH succeeds.
3. Log internal failures and return a Lambda failure only for runtime observability.

Never return a Discord interaction response payload from an async command,
component, or modal worker Lambda and expect Discord to show it. If the user
should see it, PATCH `@original`.

### Synchronous response routes

A `commands` or `components` object route may set `"respond": "sync"` to
open a form as the initial interaction response. Other route kinds reject it;
it cannot coexist with `ephemeral_defer`, even when that flag is false.
Rerun `scripts/generate-terraform-modules.py` after changing the option. The
merged full command paths and component prefixes, each marked with its kind
(`commands:form open`, `components:form`), become
`DISCORD_SYNC_RESPONSE_ROUTES` on ingress (omitted when empty).

Ingress adds `"__lambdacord_sync": true` and invokes the existing router,
which resolves the usual route target and invokes the worker synchronously.
A sync worker returns its response JSON directly through the Lambda runtime;
it must not PATCH a deferred response. Commands allow initial response types
4 and 9; components allow 4, 7, and 9. A modal submit still follows the
normal deferred async path.

Both hops use separate warm clients with no retries: ingress uses a 300 ms
connect timeout and 2000 ms request timeout; routers use 300 ms and 1700 ms.
A timeout, Lambda function error, unknown route, or invalid response returns
the fixed initial type-4 ephemeral **Unavailable** embed. There is no deferral,
PATCH, or async fallback. Workers should only construct forms, without slow
external calls or side effects; a timed-out worker may continue executing.

Sync routes hold 3 of the account's 10 concurrent executions for up to 2 s; use them only to open forms.

### Unknown-route handling (T3.4)

When a router resolves a worker Lambda name that does not exist, the AWS SDK
`Invoke` fails with `ResourceNotFoundException`
(`discord_interactions::is_function_not_found`, `lambda_client.hpp`). Rather
than let the user hang on "thinking…"/"application did not respond", the
routers reply cleanly:

- The three **async** routers log the SDK error and send fixed, user-safe
  embeds when the invoke fails with `ResourceNotFoundException`,
  `InvalidParameterValueException`, or `ValidationException`, treating each
  as an unknown route; they also reply to invalid worker payloads when metadata
  is readable.
  Commands and modals PATCH `@original`; components send an ephemeral followup
  so the clicked message is untouched. Missing metadata succeeds without a reply.
  Each reply uses one deadline-bounded attempt: validation and auth reply failures return success,
  while transient reply failures return failure for AWS retry. Other invoke
  failures return failure without a reply.
- The **sync** autocomplete router does not PATCH (it is on Discord's 3-second
  budget); it returns an empty result `{"type":8,"data":{"choices":[]}}` for errors or invalid responses, so
  Discord simply shows no suggestions. Valid worker choices are sanitized before forwarding.

---

## Environment Variables

### `discord-interactions` (ingress Lambda)

| Variable | Required | Description |
|---|---|---|
| `DISCORD_PUBLIC_KEY` | Yes | Hex-encoded Ed25519 public key from the Discord developer portal |
| `AWS_REGION` | Yes | Region for the AWS SDK Lambda client |
| `AWS_LAMBDA_ENDPOINT` | No | Override Lambda endpoint (used in local tests to point at the mock server) |
| `DISCORD_SKIP_SIGNATURE_VERIFY` | No | Set to `1` to bypass signature verification and the R19 timestamp-freshness check (local testing only) |
| `DISCORD_EPHEMERAL_DEFER_ROUTES` | No | Generated comma-separated allowlist of command paths whose type-2 deferred ACK is ephemeral (`{"type":5,"data":{"flags":64}}`). Emitted into generated Terraform by `scripts/generate-terraform-modules.py` from manifest `ephemeral_defer` flags — never hand-maintained. Entries are whitespace-trimmed and matched exactly against the full command path (`account` never matches `account link`); context menu commands are matched against the raw command name. Unset or empty ⇒ commands on the default async path defer with the plain `{"type":5}`. |
| `DISCORD_EPHEMERAL_DEFER_MODALS` | No | Generated comma-separated allowlist of modal `custom_id` prefixes whose type-5 deferred ACK is ephemeral. Prefixes are matched exactly before the first `:`; unset or empty keeps the ACK public. |
| `DISCORD_SYNC_RESPONSE_ROUTES` | No | Generated comma-separated allowlist from `"respond": "sync"` on `commands` and `components` routes. Entries are `commands:<full command path>` or `components:<custom_id prefix>`, matched exactly after trimming whitespace, so a command and a component may share a key. Unset or empty keeps deferred async routing. Listed routes return an initial response through the router and worker; failure returns an ephemeral Unavailable embed with no async fallback. |

### Handler/router Lambdas

| Variable | Required | Description |
|---|---|---|
| `AWS_REGION` | Yes | Region for the AWS SDK Lambda client |
| `AWS_LAMBDA_ENDPOINT` | No | Override Lambda endpoint (local testing) |
| `DISCORD_IDEMPOTENCY_TABLE` | No | DynamoDB table name for durable cross-container interaction dedup (Phase 5 / AD-9). Unset or empty ⇒ both `idempotency_store.hpp` primitives no-op to "proceed". Opt-in per worker Lambda; provision the table via the root `discord_idempotency_table_enabled` Terraform variable. |
| `AWS_DYNAMODB_ENDPOINT` | No | Override DynamoDB endpoint for the `idempotency_store.hpp` warm-global client (local testing — mirrors `AWS_LAMBDA_ENDPOINT`; the `dedup` suite points it at the mock server) |
| `AWS_SSM_ENDPOINT` | No | Local SSM endpoint override for `ssm_secret.hpp`; uses HTTP and disables TLS verification for local tests. |

### Router route-map overrides

Each router derives its worker Lambda name mechanically (see the routing diagram
below). Optionally, an env var holding a JSON object can override that derivation
per key; when unset, empty, or missing the key, the router falls back to the
mechanical name. These are how the framework wires generated per-module route maps
into the routers. The **modal** and **autocomplete** routers have no such override —
they always derive mechanically.

The generator emits only targets that differ from the mechanical name and omits
empty route-map environment variables. IAM includes the configured command and
component override targets alongside their respective mechanical prefixes.
Generation fails when the combined generated environment values for any router
exceed 3,500 UTF-8 bytes, including ingress command and modal ephemeral-defer and sync-response
lists. This leaves headroom for other environment settings; it does not check their sizes.

| Variable | Router | Key | Description |
|---|---|---|---|
| `DISCORD_COMMAND_ROUTES` | application-command | full command path (`account link`) | JSON object mapping a slash-command path to its worker Lambda; falls back to `discord-cmd-<path>`. |
| `DISCORD_USER_COMMAND_ROUTES` | application-command | raw command name (`Report User`) | JSON object mapping a user context-menu command name to its worker Lambda; falls back to `discord-usercmd-<name>`. |
| `DISCORD_MESSAGE_COMMAND_ROUTES` | application-command | raw command name | JSON object mapping a message context-menu command name to its worker Lambda; falls back to `discord-msgcmd-<name>`. |
| `DISCORD_COMPONENT_ROUTES` | message-component | component `custom_id` prefix (text before the first `:`) | JSON object mapping a component prefix to its worker Lambda; falls back to `discord-component-<prefix>`. |

### Discord REST helpers

| Variable | Required | Description |
|---|---|---|
| `DISCORD_API_VERSION` | No | Discord REST API version. Defaults to `10`, which is currently the latest available version in Discord's official API reference. |
| `DISCORD_API_BASE_URL` | No | Full Discord REST API base URL override, e.g. `http://localhost:19001/api/v10` for local tests. Takes precedence over `DISCORD_API_VERSION`. |

---

## Local Testing

Clang diagnostics report compiler warnings.
The core analyzer checks general program correctness.
The C++ analyzer checks C++-specific defects.
The Unix analyzer checks Unix API use.
`bugprone-unchecked-optional-access` flags unchecked optional access.
`bugprone-use-after-move` flags use of moved-from objects.
`bugprone-dangling-handle` flags handles that outlive their referents.
`bugprone-stringview-nullptr` flags string views constructed from null pointers.
`bugprone-string-constructor` flags suspicious string constructor arguments.
Cppcheck analyzes the framework and module include paths and blocks findings above the recorded baseline.
The AWS outcome matcher flags `GetResult()` in a function without an `IsSuccess()` call.
The JSON matcher flags const string-key `operator[]` reads, which must use checked access.
The C-pointer matcher flags direct use of nullable C API results in strings or stream insertion.
`scripts/pre-commit-static-checks.sh --all` checks every Lambda analysis target, and ordinary runs reuse successful results keyed by Lambda inputs and check configuration.
Worker counts use Docker CPU and memory; set `CI_SCENARIO_JOBS`, `LAMBDA_BUILD_JOBS`, or `STATIC_CHECK_JOBS` to override them.


Fast Python tests (no Docker): `python3 -m pytest tests/unit/python` exercises tooling CLI entry points against fixture trees and runs repository policy guards.

Scenario tests require Docker, Python 3, and built Lambda packages. Run
`scripts/build-all-lambdas.sh` followed by `scripts/test-local-discord-lambdas.sh`.
The script runs `tests/scenarios/run.py`; pass options such as
`--scenario 'root/framework/*'` and `-j 4` to select and parallelize cases.
The runner uses real RIE containers, default-deny mock rules, and DynamoDB Local.
See `tests/scenarios/README.md` for scenario fields, mock rules, and assertions.

Fixture Lambdas in `tests/local/discord/fixtures/` are built on demand and never
deployed. Framework scenarios exercise synchronous forms, REST retries and
followups, and durable completion markers. The runner rebuilds stale fixture
packages and accepts `--rebuild` to force package builds and `--rerun` to rerun scenarios. Passed scenarios and Lambda packages are cached by their inputs under `packaged-lambdas/`.
Pass `--coverage` to build or reuse instrumented packages, rerun the selected scenarios,
and write `packaged-lambdas/coverage/report/zero-hit.md`. Zero-hit exclusions
and their reasons live in `tests/scenarios/coverage-allowlist.json`, or in the same file of the module they concern.
The scaffold scenario generates and builds each handler kind in a temporary module and runs it through RIE. Scenario steps can wait on the real clock with `delay_s`.

### Mock server API

Scenarios configure ordered service, method, and path rules in `mocks` and
assert recorded requests in `expect`. Unmatched requests fail the scenario;
DynamoDB operations can be proxied to DynamoDB Local, and Lambda invocations
can be forwarded to real local containers. Each scenario's local tables are deleted after its containers stop, including on failure. The runner labels its containers, cleans them on exit or interruption, and sweeps containers from the same host and PID namespace when the owning process has exited or its start time has changed.
Synchronous ingress and explicitly marked worker replies are checked for Discord limits and seeded secrets; unexpected forwarded Event failures fail the scenario unless explicitly expected. Seeded SSM SecureString reads require decryption; only the Discord OAuth token exchange may carry its seeded client secret in the `client_secret` field. Module scenario, step and forwarded environment names are checked against each Lambda’s Terraform. The complete rule format is in
`tests/scenarios/README.md`.
HTTP and RCON mocks use Docker's IPv4 host gateway from Lambda containers.

### Continuous Integration

`.github/workflows/ci.yml` runs root lint, selected builds, scenarios and static checks on pushes and pull requests, with fresh coverage and static analysis on the nightly schedule. Module repositories are checked locally with `scripts/ci-local.sh` before committing.

## Registering Discord Commands

```bash
# Guild-scoped (instant, use while iterating)
DISCORD_BOT_TOKEN="..." \
DISCORD_APPLICATION_ID="..." \
DISCORD_GUILD_ID="..." \
python3 scripts/register-discord-commands.py

# Global
DISCORD_BOT_TOKEN="..." \
DISCORD_APPLICATION_ID="..." \
python3 scripts/register-discord-commands.py --global
```

By default, `scripts/register-discord-commands.py` discovers every `modules/*/module.manifest.json` file and merges the installed module command schemas before sending a Discord bulk overwrite. Repeat `--module-path <path>` to register only the modules selected for a build/deployment; because registration is a bulk overwrite, omitted modules are removed from that command scope. The registration script validates module manifests, route maps, command schemas, Lambda folders, error schemas, and Terraform folders. Use `--validate-only` for a local consistency check, pass `--commands-file <path>` only when intentionally registering a custom schema (`--commands-file` and `--module-path` are mutually exclusive), or `--skip-validation` if you intentionally want a partial manifest. To clear commands entirely, use `scripts/remove-discord-commands.py` for either guild-scoped removal or `--global` removal.

Copy `.env.example` to `.env` and fill in real values for convenience.

### Module Behavior

Module-specific account models, external API rules, command semantics, and
error-code expectations belong in that module's own docs. Keep the root docs
focused on the framework contract.

---

## Code Style & Conventions

Comments are at most one sentence, state why rather than what, and never cite task IDs or history.

- **C++17**, compiled with `-Os -flto=auto -ffunction-sections -fdata-sections`.
- Always value-initialize C++ locals, globals, structs, SDK request/config
  objects, C API status/output variables, JSON payloads, strings, streams, and
  containers with `{}` or an explicit value. Do not rely on architecture,
  compiler, or library defaults for zero-initialization; this is especially
  important for arm64/aarch64 builds and C/C++ API boundary objects.
- Each Lambda is a single `main.cpp`. Shared helpers (e.g. `write_callback`, `http_get_json`, `discord_patch_original`) are currently duplicated per-Lambda inside an anonymous namespace — extract to a shared `include/` header if the duplication grows unwieldy.
- Handler Lambdas that do not call downstream Lambdas normally link only against `aws-lambda-cpp` and their own direct dependencies; they do not need the AWS SDK Lambda client.
- Handler Lambdas that invoke other Lambdas use the AWS SDK `LambdaClient` initialised once in `main()` as a global, following the standard warm-start pattern.
- Discord embed fields must stay under Discord's limits — use `safe_truncate(..., 1500)` on JSON-formatted response bodies.
- All ephemeral responses use `"flags": 64`.
- Downstream worker Lambdas must PATCH deferred Discord responses; Lambda
  return values are not user-visible in the async routing path.
- Never pass raw internal exception text, upstream API bodies, AWS SDK errors, provider errors, or `ex.what()` directly to Discord users or browser-facing pages. Log internal details to stderr/CloudWatch, then map expected validation cases through module-owned structured error mappings or another explicit allowlist. For infrastructure, Discord API, external API, storage, JSON parsing, or curl failures, send a short friendly retry/action message instead.
- Workers must branch on `ModuleError.category` before treating a caught error as deterministic: only the deterministic categories (`validation`, `auth`) warrant a friendly PATCH plus a success return. Discord REST maps HTTP 400/404 to `validation` and 401/403 to `auth`, so these permanent client/auth failures do not trigger AWS async retries. HTTP 429 maps to `rate_limited`; 5xx, transport failures, and other transient conditions map to `upstream`. The transient categories (`upstream`, `storage`, `configuration`, `rate_limited`, `internal` — including a `patch_original_response` 429/5xx failure) must return a Lambda failure so AWS async retry re-runs instead of burning the interaction on a permanent "Something went wrong".
- Validate user-controlled Discord command options before calling storage/API helpers. In particular, parse numeric IDs at the command boundary and return friendly validation copy instead of relying on helper exceptions such as `std::stoll`.

### Interaction idempotency

AWS async invocation is at-least-once and retries failed runs, so a worker
Lambda can receive the same interaction twice. Record completion only after the
user-visible response succeeds.

Durable (cross-container) dedup lives in
`src/include/discord_interactions/idempotency_store.hpp` (with pure request
shaping split into `idempotency_requests.hpp`). It is DynamoDB-backed and
gated on `DISCORD_IDEMPOTENCY_TABLE`: an empty table name makes every primitive
a no-op that returns "proceed", and any DynamoDB/infra error is **fail-open**
(logged to stderr, then proceed) — a duplicate PATCH beats a silently dropped
interaction. Two primitives, per AD-9:

- **Completion marker (DEFAULT):** `was_completed(client, table, id)` (GetItem)
  → act → PATCH → `record_completion(client, table, id, now_epoch_s)`
  (unconditional PutItem, **only after** the PATCH). A retry of a run that
  crashed before the PATCH finds no record and re-runs, so the user always gets
  a response; duplicates of a success skip. Use this unless a side effect must
  not repeat.
- **Claim (OPT-IN):** `claim_interaction(client, table, id, now_epoch_s)`
  (conditional PutItem `attribute_not_exists(interaction_id)`) **before** acting;
  returns `false` only on `ConditionalCheckFailedException`. Guarantees
  at-most-once, but a crash after the claim suppresses the retry and the user may
  get **no** response. Reserve it for non-idempotent side effects (currency,
  purchases, irreversible external commands) where a dropped response is the
  lesser evil.

Construct the `Aws::DynamoDB::DynamoDBClient` **once as a warm global** in
`main()` (same pattern as `lambda_client.hpp`), never per invocation; point it at
`AWS_DYNAMODB_ENDPOINT` for local testing. TTL defaults to 3600 s (interaction
tokens expire at 15 min; 1 h leaves audit slack), and the `expires_at` attribute
lets DynamoDB expire records automatically.

The Terraform module generator checks DynamoDB default capacity against the regional 25 RCU / 25 WCU budget, counting the optional root table and each selected module manifest. Modules without a declared total are conservatively counted per table and GSI; the generator rejects on-demand tables in those modules. Overrides and other account resources must also fit the account-wide budget.
