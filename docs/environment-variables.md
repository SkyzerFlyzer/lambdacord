# Environment Variables

## `discord-interactions` (ingress Lambda)

| Variable | Required | Description |
|---|---|---|
| `DISCORD_PUBLIC_KEY` | Yes | Hex-encoded Ed25519 public key from the Discord developer portal |
| `AWS_REGION` | Yes | Region for the AWS SDK Lambda client |
| `AWS_LAMBDA_ENDPOINT` | No | Override Lambda endpoint (used in local tests to point at the mock server) |
| `DISCORD_SKIP_SIGNATURE_VERIFY` | No | Set to `1` to bypass signature verification and the R19 timestamp-freshness check (local testing only) |
| `DISCORD_EPHEMERAL_DEFER_ROUTES` | No | Generated comma-separated allowlist of command paths whose type-2 deferred ACK is ephemeral (`{"type":5,"data":{"flags":64}}`). Emitted into generated Terraform by `scripts/generate-terraform-modules.py` from manifest `ephemeral_defer` flags — never hand-maintained. Entries are whitespace-trimmed and matched exactly against the full command path (`account` never matches `account link`); context menu commands are matched against the raw command name. Unset or empty ⇒ commands on the default async path defer with the plain `{"type":5}`. |
| `DISCORD_EPHEMERAL_DEFER_MODALS` | No | Generated comma-separated allowlist of modal `custom_id` prefixes whose type-5 deferred ACK is ephemeral. Prefixes are matched exactly before the first `:`; unset or empty keeps the ACK public. |
| `DISCORD_SYNC_RESPONSE_ROUTES` | No | Generated comma-separated allowlist from `"respond": "sync"` on `commands` and `components` routes. Entries are `commands:<full command path>` or `components:<custom_id prefix>`, matched exactly after trimming whitespace, so a command and a component may share a key. Unset or empty keeps deferred async routing. Listed routes return an initial response through the router and worker; failure returns an ephemeral Unavailable embed with no async fallback. |

## Handler/router Lambdas

| Variable | Required | Description |
|---|---|---|
| `AWS_REGION` | Yes | Region for the AWS SDK Lambda client |
| `AWS_LAMBDA_ENDPOINT` | No | Override Lambda endpoint (local testing) |
| `DISCORD_IDEMPOTENCY_TABLE` | No | DynamoDB table name for durable cross-container interaction dedup. Unset or empty ⇒ both `idempotency_store.hpp` primitives no-op to "proceed". Opt-in per worker Lambda; provision the table via the root `discord_idempotency_table_enabled` Terraform variable. |
| `AWS_DYNAMODB_ENDPOINT` | No | Override DynamoDB endpoint for the `idempotency_store.hpp` warm-global client (local testing — mirrors `AWS_LAMBDA_ENDPOINT`; the `dedup` suite points it at the mock server) |
| `AWS_SSM_ENDPOINT` | No | Local SSM endpoint override for `ssm_secret.hpp`; uses HTTP and disables TLS verification for local tests. |
| `SECRET_BUNDLE_PARAM` | No | SSM SecureString containing a JSON object of secret environment names and values, cached once per container. |

## Router route-map overrides

Each router derives its worker Lambda name mechanically (see
[Architecture](architecture.md#interaction-routing)). Optionally, an env var
holding a JSON object can override that derivation per key; when unset,
empty, or missing the key, the router falls back to the mechanical name.
These are how the framework wires generated per-module route maps into the
routers. The **modal** and **autocomplete** routers have no such override —
they always derive mechanically.

The generator emits only targets that differ from the mechanical name and omits
empty route-map environment variables. IAM includes the configured command and
component override targets alongside their respective mechanical prefixes.
Generation fails when the combined generated environment values for any router
exceed 3,500 UTF-8 bytes, including both ingress ephemeral-defer and sync-response
lists. This leaves headroom for other environment settings; it does not check their sizes.

| Variable | Router | Key | Description |
|---|---|---|---|
| `DISCORD_COMMAND_ROUTES` | application-command | full command path (`account link`) | JSON object mapping a slash-command path to its worker Lambda; falls back to `discord-cmd-<path>`. |
| `DISCORD_USER_COMMAND_ROUTES` | application-command | raw command name (`Report User`) | JSON object mapping a user context-menu command name to its worker Lambda; falls back to `discord-usercmd-<name>`. |
| `DISCORD_MESSAGE_COMMAND_ROUTES` | application-command | raw command name | JSON object mapping a message context-menu command name to its worker Lambda; falls back to `discord-msgcmd-<name>`. |
| `DISCORD_COMPONENT_ROUTES` | message-component | component `custom_id` prefix (text before the first `:`) | JSON object mapping a component prefix to its worker Lambda; falls back to `discord-component-<prefix>`. |

## Discord REST helpers

| Variable | Required | Description |
|---|---|---|
| `DISCORD_API_VERSION` | No | Discord REST API version. Defaults to `10`, which is currently the latest available version in Discord's official API reference. |
| `DISCORD_API_BASE_URL` | No | Full Discord REST API base URL override, e.g. `http://localhost:19001/api/v10` for local tests. Takes precedence over `DISCORD_API_VERSION`. |

## Secret lookup

`optional_secret("NAME")` and `require_secret("NAME")` check a non-empty plain environment value on every call, then the JSON object in `SECRET_BUNDLE_PARAM`. The bundle is fetched and parsed once per container. Fetch failures and malformed bundles throw `SecretUnavailable` and are cached for 30 seconds; values are never logged. Missing optional secrets return empty. `optional_secret_uncached` also uses the cached bundle. `preload_secrets` swallows failures; initialize the SDK before lookup using `ssm_secret.hpp`.
