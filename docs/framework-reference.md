# Discord Interactions Framework Reference

This is the API reference for the header-only C++ framework under
`src/include/discord_interactions/`. Every Lambda in this repo (and in installed
modules) `#include`s these headers directly — there is no shared library and no
linked framework object. The headers are compiled into each Lambda's single
`main.cpp`, so the "framework" is entirely source-level: pure functions and small
builder types in the `discord_interactions` namespace, plus a handful of
executing helpers that wrap curl or the AWS SDK.

## Architecture contract

Read this before using any header — the contracts below are load-bearing across
the whole surface.

- **Headers are compiled into each Lambda.** The current headers are `autocomplete`,
  `components`, `components_v2`, `custom_id`, `errors`, `idempotency_requests`,
  `idempotency_store`, `interaction`, `json_access`, `lambda_client`, `limits`,
  `modal`, `permissions`, `premium`, `response`, `rest`, `rest_policy`,
  `router_outcome`, `routing`, `secrets`, `signature`, `ssm_secret`,
  `unknown_route`, and `webhook_messages` (all `.hpp`). Some require curl,
  libsodium, or the AWS SDK.
- **custom_id is the only free state channel.** In this serverless model there is
  no in-memory session between interactions: each Discord interaction lands on a
  fresh (or unrelated warm) Lambda. A component's `custom_id` is the sole piece of
  state Discord round-trips back to us, and it is capped at 100 bytes
  (`limits::custom_id`) — a hard architectural boundary enforced at encode time by
  `custom_id.hpp`. State that does not fit belongs in module-owned durable storage,
  keyed by a compact id that does fit.
- **AD-8 — all in-Lambda waiting is bounded by the invocation deadline.** Sleeping
  in a Lambda is billed wall-clock time; a sleep past the function timeout kills
  the invocation mid-flight and turns one rate-limit into a duplicate execution via
  AWS's async retry. Retry policies (`rest_policy.hpp`) are therefore expressed as
  an explicit wait budget that callers clamp to the deadline via
  `retry_policy_for_deadline`. **Sync interaction paths (ingress, autocomplete)
  must never sleep-retry** — they pass `no_retry`.
- **AD-9 — idempotency defaults to completion markers, not claims.** AWS async
  invoke is at-least-once *and* retries failures. The framework default is *record
  completion after the PATCH succeeds; skip only work already completed* — so
  duplicates of a success skip while a retry of a crash re-runs and the user always
  gets a response. Claim-at-start (`claim_interaction`) is an explicit opt-in for
  non-idempotent side effects only.

Everything below documents what actually shipped; the source is authoritative.

All functions and types are in `namespace discord_interactions`. `json` is an alias
for `nlohmann::json`.

---

## Interaction ingress & routing

### `interaction.hpp`

Parses inbound interaction JSON: metadata extraction, command-path derivation,
context-menu classification, component-prefix extraction, and the mechanical
name-derivation rules the routers rely on. Depends only on `nlohmann/json` and the
standard library.

```cpp
struct InteractionMetadata {
    std::string application_id, token, guild_id, channel_id, user_id;
};
std::string interaction_user_id(const json& interaction);                // member.user.id or user.id
InteractionMetadata metadata(const json& interaction);
std::string application_command_path(const json& interaction);           // "group sub subsub"

enum class ApplicationCommandKind { chat_input = 1, user = 2, message = 3 };
ApplicationCommandKind application_command_kind(const json& interaction); // by data.type; default chat_input
std::string context_menu_route_suffix(const std::string& name);          // "Report User" -> "report-user"
std::string route_suffix_from_path(const std::string& path);             // spaces -> '-'
std::string component_prefix(const std::string& custom_id);              // text before first ':', throws if empty

// Exact-match membership in the generated DISCORD_EPHEMERAL_DEFER_ROUTES CSV.
// Entries are edge-trimmed; "account" never matches an "account link" entry.
bool route_in_csv_allowlist(const std::string& command_path, const std::string& csv);
```

```cpp
const auto meta = discord_interactions::metadata(interaction);
discord_interactions::patch_original_response(meta.application_id, meta.token,
                                              json{{"content", ""}, {"embeds", json::array({json{{"description", "done"}}})}});
```

### `signature.hpp`

Checks that a Discord signature timestamp is a complete decimal integer within
the allowed distance of the current epoch time. The ingress uses the default
300-second window after verifying the Ed25519 signature.

```cpp
bool timestamp_is_fresh(std::string_view x_signature_timestamp,
                        std::int64_t now_epoch_s,
                        std::int64_t window_s = 300);
```

```cpp
if (!discord_interactions::timestamp_is_fresh(timestamp, std::time(nullptr))) {
    // Reject the request as unauthorized.
}
```

### `permissions.hpp`

Reads the decimal permission bitset from `interaction.member.permissions`.
Missing or malformed values, including overflow, yield zero. Direct-message
interactions without a member therefore have no permissions.

```cpp
constexpr std::uint64_t ADMINISTRATOR, MANAGE_GUILD, MANAGE_CHANNELS;
std::uint64_t member_permissions(const json& interaction);
bool has_any_permission(const json& interaction, std::uint64_t mask);
```

```cpp
// Administrators pass regardless of the requested mask.
if (discord_interactions::has_any_permission(interaction, discord_interactions::MANAGE_GUILD)) {
    // Allow the guild management operation.
}
```

### `routing.hpp`

Helpers match synchronous and ephemeral routes and validate synchronous responses.

```cpp
bool modal_ephemeral_requested(const std::string& csv, const json& interaction);
bool sync_route_listed(const std::string& csv, const json& interaction);
bool valid_sync_response(int interaction_type, const json& response);
bool sync_response_requested(const json& interaction);
json sync_unavailable_response();
```

### `router_outcome.hpp`

Classifies async router failures without AWS or curl dependencies:

```cpp
auto action = discord_interactions::classify_router_failure(
    discord_interactions::RouterFailure::unknown_route);
// action == RouterAction::reply_unknown_route
```

Unknown routes and invalid payloads receive fixed replies; other invoke
failures are retried without a reply. `router_reply_failure_is_permanent(category)`
identifies validation and auth reply failures; transient reply failures retry.
The error type constants are `router_error_type_worker_invoke`,
`router_error_type_reply`, `autocomplete_error_type_validation`, and
`autocomplete_error_type_internal`.

### `unknown_route.hpp`

Fixed user-safe unknown-route copy and SDK-free embed payload builders:

```cpp
inline constexpr const char* unknown_route_user_copy = "That command isn't available right now.";
json router_reply_embed(const char* copy);     // content cleared, mentions disabled
json router_reply_followup(const char* copy);  // same embed, ephemeral flag
```

Commands and modals PATCH `@original` with the embed; component routers POST an
ephemeral followup to avoid modifying the clicked message. Both use `no_retry`.

### `lambda_client.hpp`

AWS SDK Lambda-client helpers classify missing functions and invoke synchronous workers.

```cpp
bool is_function_not_found(const Aws::Client::AWSError<Aws::Lambda::LambdaErrors>& error);
json invoke_sync(Aws::Lambda::LambdaClient& client, const std::string& function_name,
                 const json& payload, const char* allocation_tag = "DiscordInteractionsSyncInvoke");
```

---

## Responses & REST

### `response.hpp`

The scaffold uses `patch_original_response` for a single-attempt Discord response edit.

```cpp
void patch_original_response(const std::string& application_id,
                             const std::string& interaction_token, const json& message_payload);
```

### `rest_policy.hpp`

Pure retry/rate-limit policy logic and webhook-path builders for the REST core.

The retry budget charges both transport time and sleeps; the first attempt always
runs, while a retry must leave at least 250 ms for its transport. Each attempt is
also capped by `max_attempt_ms`, so total time is bounded approximately by that
first-attempt cap plus `max_total_wait_ms`. Deadline-derived policies clamp both
budgets to the remaining time, with a 1,000 ms minimum for the first attempt.

```cpp
struct RestRetryPolicy { int max_attempts = 3; long max_total_wait_ms = 8000; long max_attempt_ms = 10000; };
inline constexpr RestRetryPolicy no_retry{1, 0};                     // AD-8: sync paths
bool keep_curl_handle_after_attempt(int curl_code, long http_status);

// Clamp the wait budget to the invocation deadline minus a safety margin. Ample
// time -> default 8000ms budget; tight -> remaining-minus-margin; at/past deadline
// -> budget 0 and attempts collapse to 1.
RestRetryPolicy retry_policy_for_deadline(std::chrono::time_point<std::chrono::system_clock> deadline,
                                          long safety_margin_ms = 2000, int max_attempts = 3);

long parse_retry_after(long status, const json& headers, const std::string& body); // body retry_after > header > 1000ms; clamped to 0..3600 s
long backoff_ms(int attempt);                                        // 250 << attempt
std::string join_url(const std::string& base, const std::string& path); // exactly one '/' at the seam
std::string webhook_base_path(const std::string& application_id, const std::string& token);
```

```cpp
const auto policy = discord_interactions::retry_policy_for_deadline(request.get_deadline());
discord_interactions::discord_request("PATCH", url, body, policy);
```

### `rest.hpp`

The rate-limit-aware Discord REST core: executes HTTP via curl with 429/5xx retry
under the `RestRetryPolicy` budget. Owns the base-URL resolution where the
`DISCORD_API_BASE_URL` / `DISCORD_API_VERSION` env overrides enter. Response bodies
and curl details go into internal error context only — never surface them to users.

One process-wide reusable curl handle is reset before every attempt, retaining
connections, DNS and TLS sessions across attempts and warm invocations. It is
recreated after a transport error or missing/invalid HTTP status. It is not
thread-safe: a Lambda container handles one invocation at a time. AD-8 timeouts
are unchanged.

```cpp
struct RestResponse { long status = 0; std::string body; };
size_t write_callback(char* ptr, size_t size, size_t nmemb, void* userdata);
std::string discord_api_base_url();  // DISCORD_API_BASE_URL, else https://discord.com/api/v<DISCORD_API_VERSION|10>
std::string webhook_url(const std::string& application_id, const std::string& token,
                        const std::string& suffix);

// 2xx -> RestResponse. 429 -> sleep min(retry_after, remaining budget) and retry.
// 5xx -> backoff_ms retry. Non-429 4xx -> throw immediately. On exhaustion throws
// ModuleError(code="discord_api_error", category=upstream). Takes a full URL.
RestResponse discord_request(const std::string& method, const std::string& url,
                             const json& body = json(), const RestRetryPolicy& policy = {});
```

```cpp
discord_interactions::discord_request(
    "PATCH", discord_interactions::webhook_url(app_id, token, "/messages/@original"),
    json{{"content", ""},
         {"embeds", json::array({json{{"description", "updated"}}})}},
    discord_interactions::no_retry);
```

### `webhook_messages.hpp`

`create_followup` posts an interaction webhook message using a retry policy.

```cpp
json create_followup(const std::string& application_id, const std::string& token,
                     const json& message, const RestRetryPolicy& policy = {});
```

## Errors

### `errors.hpp`

The structured error type the whole framework raises instead of matching on
exception text. `ModuleError` carries a stable `code`, a generic `category`, and
separate `safe_context` vs `debug_context` so internal detail never leaks to users.
Use the `MODULE_ERROR(code, category, message)` macro to capture file/line/function.

```cpp
enum class ErrorCategory { validation, auth, upstream, storage, configuration, rate_limited, internal };
const char* error_category_name(ErrorCategory category);

struct ModuleError : std::exception {
    std::string code; ErrorCategory category = ErrorCategory::internal;
    std::string internal_message, file; int line = 0; std::string function;
    json safe_context = json::object(), debug_context = json::object();
    const char* what() const noexcept override;                 // internal_message
    static ModuleError make(std::string code, ErrorCategory category, std::string message,
                            std::string file, int line, std::string function,
                            json safe = json::object(), json debug = json::object());
};

#define MODULE_ERROR(code, category, message) /* ...make(...) with __FILE__, __LINE__, __func__ */
```

```cpp
if (id.empty())
    throw MODULE_ERROR("missing_account_id", discord_interactions::ErrorCategory::validation,
                       "account id option was empty");
```

---

## Limits & builders

### `limits.hpp`

The authoritative Discord limit constants (`namespace limits`) — the single source
of truth every builder clamps against — plus UTF-8-safe truncation.

```cpp
namespace limits {
inline constexpr std::size_t content = 2000, embed_title = 256, embed_description = 4096,
    embed_fields = 25, embed_field_name = 256, embed_field_value = 1024, embed_footer = 2048,
    embed_author = 256, embed_total = 6000, embeds_per_message = 10, action_rows = 5,
    buttons_per_row = 5, select_options = 25, autocomplete_choices = 25, choice_name = 100,
    custom_id = 100, modal_title = 45, text_input_label = 45, text_input_value = 4000,
    text_input_placeholder = 100, modal_components = 5, label_description = 100,
    radio_options_min = 2, radio_options_max = 10, checkbox_group_max_values = 10,
    button_label = 80, select_option_field = 100,
    components_per_message = 40, text_display_content = 4000;
}
// modal_components (5) is Discord's modal top-level cap (1..5); it is DISTINCT
// from components_per_message (40), the message-component cap.
// Never splits a multibyte UTF-8 sequence; appends "…" within the byte budget.
std::string safe_truncate(const std::string& text, std::size_t max_bytes);
// Preserves UTF-8 boundaries without adding an ellipsis to machine-facing identifiers.
std::string clamp_utf8(const std::string& text, std::size_t max_bytes);
```

```cpp
const std::string body = discord_interactions::safe_truncate(json_dump, 1500);
```

### `components.hpp`

Message component helpers build buttons and validate action rows.

```cpp
enum class ButtonStyle { primary = 1, secondary = 2, success = 3, danger = 4, link = 5 };
json button(ButtonStyle style, const std::string& custom_id_or_url, const std::string& label,
            bool disabled = false, const json& emoji = json());
json action_row(const json& components);
```

### `components_v2.hpp`

Components V2 layout builders (message flag `1 << 15`): container / section /
text-display and the surrounding primitives (types 9–14, 17). A CV2 message
**cannot** carry `content` or `embeds`, so `components_v2_message` owns the whole
payload shape and validates the recursive component count against
`limits::components_per_message`.

```cpp
inline constexpr int message_flag_components_v2 = 1 << 15;
json text_display(const std::string& content);
json section(const json& text_displays, const json& accessory);  // 1..3 text displays, else invalid_section
json separator(bool divider = true, int spacing = 1);            // spacing 1 or 2
json container(const json& components, std::optional<uint32_t> accent_color = std::nullopt, bool spoiler = false);
json fit_components_v2_text(json components, std::size_t budget = 4000); // trims trailing displays and removes emptied parents
json components_v2_message(const json& components);              // {flags, components}; throws too_many_components_v2
```

Budget trimming preserves an ellipsis in shortened displays: it first shortens
displays, then removes whole Sections and Containers whose text fits within the
remaining excess (front to back), then removes trailing text displays.

```cpp
const json message = discord_interactions::components_v2_message(json::array({
    discord_interactions::container(json::array({
        discord_interactions::text_display("**Welcome**")}))}));
```

### Opening modals

A modal response (type 9) must be the initial response. Declare the worker's
route using `"respond": "sync"` on a `commands` or `components` route:

```json
{"routes":{"components":{"feedback":{"lambda":"discord-component-feedback","respond":"sync"}}}}
```

The option is rejected on other route kinds and cannot be combined with
`ephemeral_defer` (including false). Rerun
`scripts/generate-terraform-modules.py` to update `DISCORD_SYNC_RESPONSE_ROUTES`.
The ingress matches full slash-command paths or component prefixes before the
first `:`; the router retains its usual target selection, including overrides.

The sync worker returns the modal response JSON as its Lambda response, for example
`invocation_response::success(response.dump(), "application/json")`. It does
not PATCH `@original`: no deferred ACK exists. `__lambdacord_sync: true` marks
this path in the worker payload. Modal submissions use the normal async modal
router and PATCH contract. A `modals` route may set `ephemeral_defer: true`
to make its deferred ACK ephemeral; the generated `DISCORD_EPHEMERAL_DEFER_MODALS`
allowlist matches its `custom_id` prefix before the first colon.

`valid_sync_response` requires an object with an integer `type` and object
`data`, permitting types 4/9 for commands and 4/7/9 for components. Message
responses must obey the embeds-only contract. Invalid responses, unknown
routes, function errors and timeouts produce an initial ephemeral Unavailable
embed; they never trigger an async fallback. The two no-retry warm clients
use 2000 ms (ingress) and 1700 ms (router) request timeouts with 300 ms connect
timeouts. Build forms promptly without external calls or side effects; a
worker can continue after its caller times out.

Sync routes hold 3 of the account's 10 concurrent executions for up to 2 s; use them only to open forms.

### `modal.hpp`

`modal_value` reads a string value from a modal submission, including nested Label wrappers.

```cpp
std::optional<std::string> modal_value(const json& interaction, const std::string& custom_id);
```

### `autocomplete.hpp`

Autocomplete response helpers (type 4 → `{type:8}`): build `{name,value}` choices,
assemble a capped/truncated response, filter choices against the user's partial
input (prefix matches before substring, stable), and read the focused option out of
nested subcommand/group option lists.

```cpp
json choice(const std::string& name, const std::string& value);
json autocomplete_response(const json& choices);   // keeps first 25, truncates names to 100 -> {type:8,...}
json empty_autocomplete_response();
json sanitize_autocomplete_response(const json& worker_response); // filters invalid choices, including numbers outside ±(2^53 - 1), keeps first 25
bool valid_autocomplete_worker_response(const std::string& function_error, const json& response);
json filter_choices(const json& choices, const std::string& query);  // case-insensitive; empty query -> unchanged
std::optional<std::string> focused_option_value(const json& interaction);  // numeric values stringified
```

The sanitiser accepts names of 1–100 UTF-8 code points, string values of at
most 100 code points, finite floats and integers within ±(2^53 − 1). It drops
invalid choices without changing valid names or values.

```cpp
const auto q = discord_interactions::focused_option_value(interaction).value_or("");
return discord_interactions::autocomplete_response(
    discord_interactions::filter_choices(all_choices, q));
```

### `custom_id.hpp`

The structured `custom_id` state codec (T1.7) — the framework's only free state
channel (see the architecture contract). Encodes/parses a `prefix[:arg]*` wire
format and enforces the 100-byte budget at encode time.

```cpp
// Throws ModuleError(validation) on empty/':'-containing prefix, ':'-containing arg,
// or encoded length > limits::custom_id (100).
std::string encode_custom_id(const std::string& prefix, const std::vector<std::string>& args);
struct CustomId { std::string prefix; std::vector<std::string> args; };
CustomId parse_custom_id(const std::string& raw);   // throws when the prefix is empty
```

```cpp
const std::string id = discord_interactions::encode_custom_id("vote", {"proposal-42"});
const auto parsed = discord_interactions::parse_custom_id(id);  // {prefix:"vote", args:["proposal-42"]}
```

## Premium / entitlements

### `premium.hpp`

Entitlement helpers inspect the entitlements delivered with an interaction.

```cpp
json entitlements(const json& interaction);
bool has_entitlement_for_sku(const json& interaction, const std::string& sku_id,
                             const std::string& now_iso8601 = "");
```

## Interaction idempotency

AWS async invocation is at-least-once *and* retries failed runs, so a worker can
receive the same interaction twice. Per **AD-9** the framework default is a
completion marker (record after the PATCH), never a claim — duplicates of a success
skip while retries of a crash re-run and the user always gets a response. Two
headers implement this with pure request shaping and DynamoDB-executing primitives.

### `idempotency_requests.hpp`

Pure request-shaping for the durable primitives. The stored item is identical for both
primitives (`{interaction_id:{S}, expires_at:{N}}`); only the condition differs.

```cpp
struct ClaimRequestParts { std::string table; json item; std::string condition; };
// Claim (opt-in): condition = "attribute_not_exists(interaction_id)".
ClaimRequestParts build_claim_request(const std::string& table, const std::string& interaction_id,
                                      int64_t now_epoch_s, int64_t ttl_s = 3600);
// Completion marker (default): empty condition -> unconditional put.
ClaimRequestParts build_completion_record(const std::string& table, const std::string& interaction_id,
                                          int64_t now_epoch_s, int64_t ttl_s = 3600);
std::string idempotency_table_from_env();   // DISCORD_IDEMPOTENCY_TABLE, or "" (feature off)
```

```cpp
const std::string table = discord_interactions::idempotency_table_from_env();
const auto parts = discord_interactions::build_completion_record(table, id, now_s);
```

### `idempotency_store.hpp`

The DynamoDB-executing primitives (AD-9 / Phase 5). **Opt-out:** an empty `table`
makes every function a no-op returning the "proceed" answer. **Fail-open:** any
DynamoDB/infra error is logged and swallowed to "proceed" — the only non-proceed
result is a genuine `ConditionalCheckFailedException` on the claim path. Construct
the `DynamoDBClient` **once as a warm global** in `main()`; point it at
`AWS_DYNAMODB_ENDPOINT` for local testing.

```cpp
// Completion marker (DEFAULT): was_completed (GetItem, before) -> act -> PATCH -> record_completion (after).
bool was_completed(Aws::DynamoDB::DynamoDBClient& client, const std::string& table,
                   const std::string& interaction_id);
void record_completion(Aws::DynamoDB::DynamoDBClient& client, const std::string& table,
                       const std::string& interaction_id, int64_t now_epoch_s, int64_t ttl_s = 3600);
// Claim (OPT-IN): conditional put BEFORE acting; false only on ConditionalCheckFailedException.
bool claim_interaction(Aws::DynamoDB::DynamoDBClient& client, const std::string& table,
                       const std::string& interaction_id, int64_t now_epoch_s, int64_t ttl_s = 3600);
```

```cpp
Aws::Client::ClientConfiguration config{};
if (const char* endpoint = std::getenv("AWS_DYNAMODB_ENDPOINT"); endpoint && *endpoint) {
    config.endpointOverride = endpoint;
    config.scheme = Aws::Http::Scheme::HTTP;
    config.verifySSL = false;
}
static Aws::DynamoDB::DynamoDBClient ddb{config};
const std::string table = discord_interactions::idempotency_table_from_env();
if (discord_interactions::was_completed(ddb, table, id)) return;   // duplicate of a success
/* act and PATCH @original */
discord_interactions::record_completion(ddb, table, id, now_epoch_s);
```

## JSON access

### `json_access.hpp`

Typed reads of untrusted JSON return an empty optional or null pointer when a
key is missing or has the wrong type.

```cpp
template <typename T> std::optional<T> get_if(const json& node, const char* key);
const json* get_array_if(const json& node, const char* key);
auto name = discord_interactions::get_if<std::string>(interaction, "name");
```

## Secrets

### `secrets.hpp`

Secret fetching and process-wide caching, with environment overrides and an installed fetcher.

```cpp
class SecretUnavailable : public std::runtime_error;
using SecretFetcher = std::function<std::string(const std::string&)>;
SecretFetcher& secret_fetcher();
void install_secret_fetcher(SecretFetcher fetcher);
void preload_secrets(std::initializer_list<const char*> names) noexcept;
std::string optional_secret(const char* env_name);
std::string optional_secret_uncached(const char* env_name); // same lookup, no value cache
void secure_zero(std::string& s); // volatile overwrite, then clear
std::string require_secret(const char* env_name);
```

Plain non-empty env values win, bypass the cache and are re-read each call.
Otherwise `SECRET_BUNDLE_PARAM` is fetched and parsed once per container. Malformed bundles throw `SecretUnavailable`.
`optional_secret_uncached` uses the same cached bundle and failure cooldown.
`secure_zero` overwrites the string’s live bytes before clearing it; callers
remain responsible for other copies.

`optional_secret` returns empty only when missing; fetch failures throw and are
cached for 30 seconds before retry. Preload swallows failures and logs names only.
Values and fetcher exception details are never logged.

### `ssm_secret.hpp`

AWS SDK adapter; including this header installs the SSM fetcher automatically.
The lazy warm client is created after `Aws::InitAPI` on first fetch and
intentionally retained until process exit to avoid destruction after shutdown.

```cpp
void configure_ssm_client(Aws::Client::ClientConfiguration& config);
std::string fetch_ssm_secure_string(const std::string& name);
```

Uses `AWS_REGION` (default `us-east-1`), the AL2023 CA bundle, TCP keepalive,
a 500 ms connect timeout, a 1500 ms request timeout, and 1 retry. `AWS_SSM_ENDPOINT`
overrides the endpoint with HTTP for local tests. Requests use decryption.

```cpp
#include "discord_interactions/ssm_secret.hpp"
// In main(), initialize the SDK before handlers can resolve secrets.
Aws::SDKOptions options{};
Aws::InitAPI(options);
const auto credential = discord_interactions::require_secret("SERVICE_CREDENTIAL");
// Use credential without logging it.
Aws::ShutdownAPI(options);
```
