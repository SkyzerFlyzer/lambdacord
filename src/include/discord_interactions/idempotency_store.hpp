#pragma once

// Completion markers preserve retry after a crash before the response.

#include <iostream>
#include <string>

#include <aws/dynamodb/DynamoDBClient.h>
#include <aws/dynamodb/DynamoDBErrors.h>
#include <aws/dynamodb/model/AttributeValue.h>
#include <aws/dynamodb/model/GetItemRequest.h>
#include <aws/dynamodb/model/PutItemRequest.h>

#include "discord_interactions/idempotency_requests.hpp"

namespace discord_interactions {

namespace detail {

// Translate a pure ClaimRequestParts item (nlohmann JSON with S/N descriptors)
// into a DynamoDB PutItemRequest, applying the condition expression only when
// non-empty (empty => unconditional overwrite).
inline Aws::DynamoDB::Model::PutItemRequest to_put_item_request(const ClaimRequestParts& parts) {
    Aws::DynamoDB::Model::PutItemRequest request{};
    request.SetTableName(parts.table);

    for (auto it = parts.item.begin(); it != parts.item.end(); ++it) {
        const json& descriptor = it.value();
        Aws::DynamoDB::Model::AttributeValue value{};
        if (descriptor.contains("S")) {
            value.SetS(descriptor.at("S").get<std::string>());
        } else if (descriptor.contains("N")) {
            value.SetN(descriptor.at("N").get<std::string>());
        }
        request.AddItem(it.key(), value);
    }

    if (!parts.condition.empty()) {
        request.SetConditionExpression(parts.condition);
    }
    return request;
}

}  // namespace detail

// Fail open on storage errors so the user can still receive a response.
inline bool was_completed(Aws::DynamoDB::DynamoDBClient& client, const std::string& table,
                          const std::string& interaction_id) {
    if (table.empty()) {
        return false;
    }

    Aws::DynamoDB::Model::GetItemRequest request{};
    request.SetTableName(table);
    Aws::DynamoDB::Model::AttributeValue key{};
    key.SetS(interaction_id);
    request.AddKey("interaction_id", key);
    request.SetConsistentRead(true);

    const auto outcome = client.GetItem(request);
    if (!outcome.IsSuccess()) {
        std::cerr << "idempotency: was_completed GetItem failed (fail-open, proceeding): "
                  << outcome.GetError().GetMessage() << std::endl;
        return false;
    }
    return !outcome.GetResult().GetItem().empty();
}

// Record completion only after the user-visible response succeeds.
inline void record_completion(Aws::DynamoDB::DynamoDBClient& client, const std::string& table,
                              const std::string& interaction_id, int64_t now_epoch_s,
                              int64_t ttl_s = 3600) {
    if (table.empty()) {
        return;
    }

    const ClaimRequestParts parts = build_completion_record(table, interaction_id, now_epoch_s, ttl_s);
    const auto outcome = client.PutItem(detail::to_put_item_request(parts));
    if (!outcome.IsSuccess()) {
        std::cerr << "idempotency: record_completion PutItem failed (swallowed): "
                  << outcome.GetError().GetMessage() << std::endl;
    }
}

// Claims suppress retries after the first successful write.
inline bool claim_interaction(Aws::DynamoDB::DynamoDBClient& client, const std::string& table,
                              const std::string& interaction_id, int64_t now_epoch_s,
                              int64_t ttl_s = 3600) {
    if (table.empty()) {
        return true;
    }

    const ClaimRequestParts parts = build_claim_request(table, interaction_id, now_epoch_s, ttl_s);
    const auto outcome = client.PutItem(detail::to_put_item_request(parts));
    if (outcome.IsSuccess()) {
        return true;
    }

    if (outcome.GetError().GetErrorType() ==
        Aws::DynamoDB::DynamoDBErrors::CONDITIONAL_CHECK_FAILED) {
        // A prior run already claimed this interaction: suppress the duplicate.
        return false;
    }

    std::cerr << "idempotency: claim_interaction PutItem failed (fail-open, proceeding): "
              << outcome.GetError().GetMessage() << std::endl;
    return true;
}

}  // namespace discord_interactions
