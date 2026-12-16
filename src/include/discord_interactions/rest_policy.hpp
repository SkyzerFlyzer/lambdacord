#pragma once

// Synchronous interaction paths must not sleep-retry.

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <string>

#include "discord_interactions/errors.hpp"

namespace discord_interactions {

using json = nlohmann::json;

inline constexpr int curl_code_ok = 0;  // value of CURLE_OK (ABI-stable)
// Keep the reusable handle only after a clean transfer with an HTTP status.
inline bool keep_curl_handle_after_attempt(int curl_code, long http_status) {
    return curl_code == curl_code_ok && http_status >= 100 && http_status <= 599;
}

// Deterministic client and authorization failures do not benefit from retry.
inline ErrorCategory error_category_for_http_status(long status) {
    switch (status) {
    case 400:
    case 404:
        return ErrorCategory::validation;
    case 401:
    case 403:
        return ErrorCategory::auth;
    case 429:
        return ErrorCategory::rate_limited;
    default:
        return ErrorCategory::upstream;
    }
}

// Charge retry sleeps and transport time against the same budget.
struct RestRetryPolicy {
    int max_attempts = 3;
    long max_total_wait_ms = 8000;
    long max_attempt_ms = 10000;
};

// Synchronous interaction paths cannot spend their deadline sleeping.
inline constexpr RestRetryPolicy no_retry{1, 0};

// Reserve a minimum transport window so sleep cannot consume the entire retry budget.
inline constexpr long min_retry_attempt_ms = 250;

// Clamp the retry budget to the invocation deadline to avoid timing out mid-flight.
inline RestRetryPolicy retry_policy_for_deadline(
    std::chrono::time_point<std::chrono::system_clock> deadline,
    long safety_margin_ms = 2000, int max_attempts = 3) {
    RestRetryPolicy policy{};
    policy.max_attempts = max_attempts;

    const auto now = std::chrono::system_clock::now();
    const long remaining_ms = static_cast<long>(
        std::chrono::duration_cast<std::chrono::milliseconds>(deadline - now).count());

    long budget_ms = remaining_ms - safety_margin_ms;
    if (budget_ms < 0) {
        budget_ms = 0;
    }
    const RestRetryPolicy defaults{};
    if (budget_ms > defaults.max_total_wait_ms) {
        budget_ms = defaults.max_total_wait_ms;
    }

    policy.max_total_wait_ms = budget_ms;
    if (budget_ms == 0) {
        policy.max_attempts = 1;
    }

    constexpr long attempt_floor_ms = 1000;
    long attempt_ms = remaining_ms - safety_margin_ms;
    if (attempt_ms < attempt_floor_ms) {
        attempt_ms = attempt_floor_ms;
    }
    if (attempt_ms > defaults.max_attempt_ms) {
        attempt_ms = defaults.max_attempt_ms;
    }
    policy.max_attempt_ms = attempt_ms;
    return policy;
}

// Only rate limits and server failures may benefit from retry.
inline bool is_retryable_status(long status) {
    return status == 429 || status >= 500;
}

// Redact interaction tokens because they are live credentials.
inline std::string redact_webhook_token(const std::string& url) {
    constexpr const char* marker = "/webhooks/";
    const std::string::size_type marker_pos = url.find(marker);
    if (marker_pos == std::string::npos) {
        return url;
    }
    const std::string::size_type app_begin = marker_pos + std::string(marker).size();
    const std::string::size_type app_end = url.find('/', app_begin);
    if (app_end == std::string::npos || app_end == app_begin) {
        return url;  // no token segment after the application id
    }
    const std::string::size_type token_begin = app_end + 1;
    const std::string::size_type token_end = url.find('/', token_begin);
    const std::string::size_type token_len =
        (token_end == std::string::npos ? url.size() : token_end) - token_begin;
    if (token_len == 0) {
        return url;  // empty token segment — nothing to redact
    }
    std::string redacted = url;
    redacted.replace(token_begin, token_len, "***");
    return redacted;
}

// Cap hostile or broken retry values before converting to milliseconds.
inline constexpr long max_retry_after_seconds = 3600;

inline long parse_retry_after(long status, const json& headers, const std::string& body) {
    static_cast<void>(status);  // Part of the documented signature; the parse
                                // itself does not branch on the status code.
    constexpr long default_retry_after_ms = 1000;

    const json parsed_body = json::parse(body, nullptr, /*allow_exceptions=*/false);
    if (parsed_body.is_object() && parsed_body.contains("retry_after") &&
        parsed_body.at("retry_after").is_number()) {
        double seconds = parsed_body.at("retry_after").get<double>();
        if (std::isfinite(seconds) && seconds >= 0.0) {
            seconds = std::min(seconds, static_cast<double>(max_retry_after_seconds));
            return std::lround(seconds * 1000.0);
        }
    }

    for (auto it = headers.begin(); it != headers.end(); ++it) {
        std::string key = it.key();
        for (char& c : key) {
            c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        }
        if (key != "retry-after" || !it.value().is_string()) {
            continue;
        }
        const std::string value = it.value().get<std::string>();
        char* end = nullptr;
        long seconds = std::strtol(value.c_str(), &end, 10);
        if (end != value.c_str() && seconds >= 0) {
            seconds = std::min(seconds, max_retry_after_seconds);
            return seconds * 1000;
        }
    }

    return default_retry_after_ms;
}

inline long backoff_ms(int attempt) {
    return 250L << attempt;
}

inline std::string join_url(const std::string& base, const std::string& path) {
    if (path.empty()) {
        return base;
    }
    std::string joined = base;
    while (!joined.empty() && joined.back() == '/') {
        joined.pop_back();
    }
    std::string::size_type first = 0;
    while (first < path.size() && path[first] == '/') {
        ++first;
    }
    joined += '/';
    joined.append(path, first, std::string::npos);
    return joined;
}


// "/webhooks/APP/TOKEN" — the interaction-webhook base path.
inline std::string webhook_base_path(const std::string& application_id,
                                     const std::string& token) {
    return "/webhooks/" + application_id + "/" + token;
}

}  // namespace discord_interactions
