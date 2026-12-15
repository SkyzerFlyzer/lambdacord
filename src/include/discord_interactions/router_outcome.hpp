#pragma once

#include "discord_interactions/errors.hpp"

namespace discord_interactions {

inline constexpr const char* router_error_type_worker_invoke = "RouterWorkerInvokeFailed";
inline constexpr const char* router_error_type_reply = "RouterReplyFailed";
inline constexpr const char* autocomplete_error_type_validation = "AutocompleteRouterValidationError";
inline constexpr const char* autocomplete_error_type_internal = "AutocompleteRouterError";

enum class RouterFailure { unknown_route, invalid_payload, invoke_failure };
enum class RouterAction { reply_unknown_route, reply_invalid_payload, retry };

// Retry transient invoke failures without sending a premature Discord reply.
constexpr RouterAction classify_router_failure(RouterFailure failure) {
    switch (failure) {
        case RouterFailure::unknown_route: return RouterAction::reply_unknown_route;
        case RouterFailure::invalid_payload: return RouterAction::reply_invalid_payload;
        case RouterFailure::invoke_failure: return RouterAction::retry;
    }
    return RouterAction::retry;
}

constexpr bool router_reply_failure_is_permanent(ErrorCategory category) {
    return category == ErrorCategory::validation || category == ErrorCategory::auth;
}

inline constexpr const char* invalid_router_payload_user_copy =
    "Sorry, something went wrong with that interaction. Please try again.";

}  // namespace discord_interactions
