#pragma once

#include <aws/lambda-runtime/runtime.h>
#include <nlohmann/json.hpp>

#include <string>

#include "discord_interactions/components.hpp"
#include "discord_interactions/rest.hpp"

namespace discord_interactions {

using json = nlohmann::json;

// Avoid retry sleeps because synchronous interaction paths have a short deadline.
inline void patch_original_response(const std::string& application_id,
                                    const std::string& interaction_token,
                                    const json& message_payload) {
    discord_request("PATCH",
                    webhook_url(application_id, interaction_token, "/messages/@original"),
                    message_payload, no_retry);
}

}  // namespace discord_interactions
