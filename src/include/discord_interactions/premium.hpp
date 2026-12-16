#pragma once

// Use premium buttons because Discord deprecated the premium-required callback.

#include <nlohmann/json.hpp>

#include <string>
#include <utility>

namespace discord_interactions {

using json = nlohmann::json;

// The interaction's entitlements array, or an empty array when absent or malformed.
inline json entitlements(const json& interaction) {
    if (interaction.is_object()) {
        const auto it = interaction.find("entitlements");
        if (it != interaction.end() && it->is_array()) {
            return *it;
        }
    }
    return json::array();
}

// Zero-padded UTC timestamps can be compared lexicographically.
inline bool has_entitlement_for_sku(const json& interaction, const std::string& sku_id,
                                    const std::string& now_iso8601 = "") {
    const json ents = entitlements(interaction);
    for (const auto& entitlement : ents) {
        if (!entitlement.is_object()) {
            continue;
        }

        const auto sku_it = entitlement.find("sku_id");
        if (sku_it == entitlement.end() || !sku_it->is_string() ||
            sku_it->get<std::string>() != sku_id) {
            continue;
        }

        const auto deleted_it = entitlement.find("deleted");
        if (deleted_it != entitlement.end() && deleted_it->is_boolean() &&
            deleted_it->get<bool>()) {
            continue;
        }

        if (!now_iso8601.empty()) {
            const auto starts_it = entitlement.find("starts_at");
            if (starts_it != entitlement.end() && starts_it->is_string()) {
                const std::string starts_at = starts_it->get<std::string>();
                if (starts_at > now_iso8601) {
                    continue;  // not started yet
                }
            }
            const auto ends_it = entitlement.find("ends_at");
            if (ends_it != entitlement.end() && ends_it->is_string()) {
                const std::string ends_at = ends_it->get<std::string>();
                if (ends_at <= now_iso8601) {
                    continue;  // expired
                }
            }
        }

        return true;
    }
    return false;
}

// Discord supplies the label and purchase flow for premium buttons.
}  // namespace discord_interactions
