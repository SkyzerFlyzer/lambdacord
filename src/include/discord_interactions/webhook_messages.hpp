#pragma once

// Clamp worker retry budgets to the invocation deadline.

#include <nlohmann/json.hpp>

#include <string>

#include "discord_interactions/rest.hpp"
#include "discord_interactions/rest_policy.hpp"

namespace discord_interactions {

using json = nlohmann::json;

inline json create_followup(const std::string& application_id, const std::string& token,
                            const json& message, const RestRetryPolicy& policy = {}) {
    const RestResponse response = discord_request(
        "POST", join_url(discord_api_base_url(), webhook_base_path(application_id, token)),
        message, policy);
    return json::parse(response.body, nullptr, /*allow_exceptions=*/false);
}

}  // namespace discord_interactions
