# Lambda scenarios

Build the Lambda zip files with `scripts/build-all-lambdas.sh`, then run the
scenarios with Docker and Python 3.9 or newer.

```sh
python3 tests/scenarios/run.py
python3 tests/scenarios/run.py --module-path modules/first-module --scenario '*ping*' -j 4
python3 -m pytest tests/scenarios/harness_test.py
```

Repeat `--module-path` to select module directories or their manifests. Root
scenarios are always discovered. `--scenario` filters by the scenario name
such as `root/framework/ping`, file name, or repository-relative path. A failed
scenario or an empty selection exits with status 1.

The framework scaffold scenario generates a temporary module, builds all four handler kinds in the active mode, and checks their responses through the emulator.

Each worker has a mock listener and pools containers by Lambda name and
environment within a scenario. Each scenario starts with fresh containers,
mock rules and DynamoDB state. The runner checks the packages it needs and caches passing scenarios by their inputs. `--rebuild` forces package builds and `--rerun` reruns scenarios. The runner honors `DISCORD_TEST_PLATFORM`,
`DISCORD_TEST_RUNTIME_IMAGE`, and `DISCORD_TEST_CONTAINER_CMD` for the Lambda
Runtime Interface Emulator.

The runner labels its containers, removes them on exit or interruption, and sweeps labelled containers whose owning process has exited.

HTTP and RCON mocks use Docker's IPv4 host gateway from Lambda containers and, like the TLS mocks, listen with a 128-connection backlog, so connection bursts under parallel load queue instead of being dropped.

## Discovery and coverage

The runner discovers JSON files under the root and selected modules'
`tests/scenarios/` directories. It reserves `env.json`, `tables.json`,
`game.json`, `families.json`, `mocks.json`, and `coverage-allowlist.json`, plus the
`lib/` and `regressions/fixtures/` subtrees.
Failures include recent worker logs with seeded secrets redacted.

The primary Lambda and any step Lambda must exist in `src/lambdas`, the
selected module manifests, or the framework fixtures in
`tests/local/discord/fixtures/`. Every root Lambda needs a scenario. A module
opts into the same check by creating `families.json`. This file maps the name
of a representative Lambda to an array of sibling Lambda names. A scenario on
the representative covers its siblings. A Lambda named by an invoked step is
also covered. Use `{}` to require individual
coverage throughout a module. Coverage is checked across the discovered files
before the glob filters what runs.

Modules can share scenarios. A module's `game.json` lists folders under `modules/` in
`shared_scenarios`, and the runner expands each of their scenarios once per module that lists them.
The object's other keys supply bindings such as `{{game.lambdas.poller}}` and
`{{game.command_group}}`. The expanded name includes both, for example
`shared-module/first-module/pollers/dispatcher`.

A module that calls an external API declares it in `mocks.json`: `services` names the mock
services, and `env` points the module's base URL variables at them, for example
`{"services": ["example"], "env": {"EXAMPLE_API_BASE_URL": "{{mock}}/example"}}`. Every installed
module's services and variables are available to all scenarios.

## Scenario fields

| Key | Format |
|---|---|
| `lambda` | Primary Lambda name. |
| `env` | Scenario environment overrides shared by its steps and forwarded Lambdas. Use strings for values and `null` to unset a variable. |
| `env_by_game` | Per-game environment overrides keyed by the game binding’s `game_key`; applied after `env`. Steps can also provide this field. |
| `lambda_timeout_s` | Runtime timeout in seconds for the Lambda emulator. Steps can override this value. |
| `timeout_s` | Timeout in seconds for an invoke or for reaching a crash gate. Defaults to 60. |
| `seed` | Initial `dynamodb` items by table name, `ssm` values by parameter name, a `secrets` array of additional sensitive strings, and a `discord_v2` array of existing V2 message paths. |
| `mocks` | Ordered rules for outbound requests. Every unmatched request reaching the mock fails the scenario. |
| `steps` | A nonempty array of Lambda invokes. Each step supplies an `event` and may override `lambda` and `env`. A `delay_s` of up to 60 seconds waits before that step using the real clock. |
| `expect` | Assertions on responses, outbound requests, forwarded invokes, DynamoDB state, or container logs. |

A module's `env.json` can provide a `common` environment map and a `lambdas`
map of per-Lambda overrides. The runner layers the local service endpoints,
module environment, scenario environment, and step overrides in that order.
Before sending an invocation, it waits for an HTTP response from the emulator.
Use synthetic values and seed secrets per scenario. The runner serializes SSM
object values as JSON and checks all SSM string values and `seed.secrets`
against Discord request bodies. The Discord OAuth token endpoint may receive the seeded Discord OAuth client secret in its `client_secret` field.

The `tables.json` files map Terraform resource labels to DynamoDB
`CreateTable` request objects. Seed items use DynamoDB attribute values
such as `{"pk":{"S":"GUILD#123"},"timestamp":{"N":"{{text:now-301}}"}}`.
The mock sends DynamoDB operations to a pinned DynamoDB Local container,
using a distinct access key per worker and scenario. Installed dependency
tables are available when a module selection excludes its dependency's
scenarios. The runner deletes each scenario's tables after its containers stop,
including when the scenario fails.

## Templates

- `{{now}}`, `{{now-301}}`, and `{{now+60}}` evaluate to Unix seconds
  relative to the start of the scenario. A template that fills the entire
  JSON value yields a number. Use `{{text:now-301}}` for a numeric string.
- `{{fresh:now-300}}` resolves immediately before signing a step, for timestamp-window boundary cases.
- `{{iso:now+1800}}` renders the same relative time as an EventBridge UTC timestamp.
- `{{ed25519_sign}}` in the `x-signature-ed25519` event header signs the
  Function URL timestamp and body with the worker's Ed25519 key. Set
  `x-signature-timestamp` and provide the event `body` as a string. The
  worker passes the corresponding public key to ingress.
- `{{fixture:relative/path.json}}` inserts parsed JSON. Other extensions
  insert UTF-8 text. Paths are relative to the scenario file and stay within
  its scenario tree. Use a reserved subtree such as `regressions/fixtures/`
  for JSON payloads so discovery does not try to run them.
- `{{game.*}}` resolves a dotted path in the selected game's bindings.
- `{{mock}}` gives the worker's HTTP origin. `{{rcon_host}}` and
  `{{rcon_port}}` give the TCP listener address. `{{tls:service}}` gives
  an HTTPS origin presenting an untrusted certificate.
- A step event can use `{"$request": {"match": {...}, "path": [...]}}` to copy
  a value from exactly one request recorded during earlier steps. Use the request
  expectation syntax for `match`, then list object keys and array indices in `path`.

## Mock rules

A rule matches `service`, `method`, and a Python `path` regex. The first
applicable rule wins. Supply one response inline, or put responses in
`responses` to return them in order, repeating the last response. A rule
with `nth` applies only on that matching request. Place it before the
general rule for the same operation.

A response can supply `status`, `headers`, and `body`. Status defaults to
200. Objects and arrays are serialized as JSON, strings are returned as raw
text (write an invalid byte `0xNN` as `\udcNN`), and 204 responses have an empty body. Add `delay_ms` to delay the
response, or set `fault` to `hang`, `reset`, `reset_mid_response`, `tls_untrusted`, or
`hold:<gate>`. For a real TLS handshake failure, point the service's base
URL at `{{tls:service}}` and match method `TLS` on path `/`. A TLS client
rejects the certificate before sending an HTTP method or path. An HTTP
`tls_untrusted` rule redirects to this listener for clients that follow
redirects.

| Service | Paths and responses |
|---|---|
| `discord` | Paths begin at `/api/v10` by default. The mock records GET, POST, PATCH, PUT, and DELETE requests and parses JSON and form bodies. Message writes must use embeds or a Components V2 container, respect size limits, and contain valid UTF-8. Seed the path of an existing V2 message when an edit omits its flag. |
| Services from a module's `mocks.json` | Paths include the provider's own route and query string. Form bodies are parsed into field maps. |
| `ssm` | POST `/GetParameter`. A seeded name supplies a SecureString response unless an explicit rule applies first; every read of a seeded SecureString must set `WithDecryption` to `true`. |
| `scheduler` | POST and DELETE under `/schedules/`. Use 409 for an existing schedule and 404 for a missing one. |
| `lambda` | POST `/2015-03-31/functions/<name>/invocations`. `"forward": true` invokes the actual target through the emulator. Optional `target`, `env`, `env_by_game`, and `lambda_timeout_s` override the target name, environment and emulator timeout. RequestResponse returns the result immediately. Event returns 202 and delivers the payload after the caller returns. |
| `dynamodb` | POST `/<Operation>`, for example `/UpdateItem`. Use `"proxy": true` to forward the request. A preceding rule can return a 400 with an AWS error type on a chosen attempt. |
| `rcon` | The TCP listener matches `AUTH` on `/` and `EXEC` on `/<command text>`. An AUTH status other than 200 rejects the login. An EXEC body supplies Source-RCON response text. |

A DynamoDB response can include `proxy_before: {"operation": "UpdateItem", "body": {...}}`
to apply a competing write to DynamoDB Local immediately before the mocked
response. This allows a conditional failure to expose the updated item on retry.

For a crash, match the call with `"fault": "hold:before-reply"` and give
the step `"kill_at": "before-reply", "restart": "cold"`. The runner kills
the container while the call is held and replays the exact event in a new
container. The held request ends without a response. Use a unique gate for
each crash and a sequence or an `nth` rule so the replay can proceed. Set
`"restart": "stop"` to record `{"function_error":"Killed"}` and advance to the
next scenario step without replaying the event. Use
another plain step with the same event for a warm retry after a returned
failure.

## Expectations

- `responses` is an ordered array of step responses. Match fields such as
  `status`, `headers`, `body` (decoded JSON or text), `raw` (response text),
  `function_error`, or `elapsed_ms` (the invocation time as a decimal string).
- `requests` is either an ordered array of requests or an object with a
  total `count`, an `ordered` array matching a subsequence of requests, and/or
  a `matching` array of `{"match": {...}, "count": n}` entries. A request has `service`, `method`, `path`, `headers` (lowercase
  names), `body`, and `status` when the mock responds.
  A `same` array of `{"match": {...}, "path": "body.nonce", "count": n}`
  entries checks that a field has the same value in each matching request.
- `forwarded` is an ordered array of objects with `lambda`, `event`, and
  `response`. A forwarded Event function error fails the scenario unless its corresponding expectation explicitly matches `response.function_error`.
- `dynamodb` maps table names to item expectations. An array asserts the
  item count and matches items without imposing scan order.
- `logs` matches the combined container logs.

Object patterns match their listed fields and arrays match in order.
`{"$exact": value}` matches an entire value. `{"$contains": value}` matches a
substring or an array member. `{"$regex": "pattern"}` matches a string. `{"$integer_between": [min, max]}` matches a decimal string within inclusive integer bounds.
`{"$regex_integer_between": {"pattern": "pattern", "bounds": [min, max]}}`
matches a string whose single captured integer falls within inclusive bounds.
`{"$datetime_between": {"format": "format", "bounds": [min, max]}}`
parses a UTC date using a Python `strptime` format and compares Unix seconds.
`{"$json": value}` decodes a string before matching, and
`{"$not": value}` inverts a match. Use `"$absent": ["key"]` in an object pattern to check for missing keys. See [framework/ping.json](framework/ping.json) for a
signed ingress example.

Synchronous ingress responses and worker responses to events marked `__lambdacord_sync: true` obey the Discord message and seeded-secret invariants; modal responses require a title, custom ID and one to five rows and are checked for size limits and seeded secrets.
