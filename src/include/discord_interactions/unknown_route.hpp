#pragma once

// Fixed, user-safe copy and embed payloads for async router replies.
#include <nlohmann/json.hpp>

namespace discord_interactions {

inline constexpr const char* unknown_route_user_copy =
    "That command isn't available right now.";

inline nlohmann::json router_reply_embed(const char* copy) {
    return {{"content", ""},
            {"embeds", nlohmann::json::array({{{"title", "Unavailable"},
                                                {"description", copy}, {"color", 15548997}}})},
            {"allowed_mentions", {{"parse", nlohmann::json::array()}}}};
}

inline nlohmann::json router_reply_followup(const char* copy) {
    auto reply = router_reply_embed(copy);
    reply["flags"] = 64;
    return reply;
}

}  // namespace discord_interactions
