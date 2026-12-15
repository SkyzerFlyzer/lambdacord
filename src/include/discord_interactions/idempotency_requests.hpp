#pragma once

// Use a completion marker by default so a crash before the reply can retry.

#include <cstdlib>
#include <string>

#include <nlohmann/json.hpp>

namespace discord_interactions {

using json = nlohmann::json;

// An empty condition makes the completion write unconditional.
struct ClaimRequestParts {
    std::string table{};
    json item{};
    std::string condition{};
};

namespace detail {

// Shared item shape for both primitives:
//   {"interaction_id": {"S": id}, "expires_at": {"N": to_string(now + ttl)}}
// DynamoDB carries numbers as strings under the "N" descriptor, hence to_string.
inline json idempotency_item(const std::string& interaction_id, int64_t now_epoch_s,
                             int64_t ttl_s) {
    json item{};
    item["interaction_id"] = json{{"S", interaction_id}};
    item["expires_at"] = json{{"N", std::to_string(now_epoch_s + ttl_s)}};
    return item;
}

}  // namespace detail

inline ClaimRequestParts build_claim_request(const std::string& table,
                                             const std::string& interaction_id,
                                             int64_t now_epoch_s, int64_t ttl_s = 3600) {
    ClaimRequestParts parts{};
    parts.table = table;
    parts.item = detail::idempotency_item(interaction_id, now_epoch_s, ttl_s);
    parts.condition = "attribute_not_exists(interaction_id)";
    return parts;
}

// Record completion only after the response succeeds.
inline ClaimRequestParts build_completion_record(const std::string& table,
                                                 const std::string& interaction_id,
                                                 int64_t now_epoch_s, int64_t ttl_s = 3600) {
    ClaimRequestParts parts{};
    parts.table = table;
    parts.item = detail::idempotency_item(interaction_id, now_epoch_s, ttl_s);
    parts.condition = "";
    return parts;
}

inline std::string idempotency_table_from_env() {
    const char* table = std::getenv("DISCORD_IDEMPOTENCY_TABLE");
    if (table == nullptr || *table == '\0') {
        return "";
    }
    return std::string{table};
}

}  // namespace discord_interactions
