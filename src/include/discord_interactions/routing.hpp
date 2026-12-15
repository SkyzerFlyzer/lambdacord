#pragma once

#include <discord_interactions/interaction.hpp>
#include <nlohmann/json.hpp>

#include <stdexcept>
#include <string>

namespace discord_interactions {

using json = nlohmann::json;

inline bool modal_ephemeral_requested(const std::string& csv, const json& interaction) {
    try {
        if (!interaction.is_object() || interaction.value("type", 0) != 5) return false;
        return route_in_csv_allowlist(component_prefix(interaction.at("data").at("custom_id").get<std::string>()), csv);
    } catch (const json::exception&) {
        return false;
    } catch (const std::runtime_error&) {
        return false;
    }
}

inline bool sync_route_listed(const std::string& csv, const json& interaction) {
    try {
        if (!interaction.is_object() || !interaction.contains("type") ||
            !interaction.at("type").is_number_integer() ||
            !interaction.contains("data") || !interaction.at("data").is_object()) {
            return false;
        }
        std::string key{};
        if (interaction.at("type") == 2) {
            const auto& data = interaction.at("data");
            if (data.contains("type") && data.at("type") != 1) return false;
            key = "commands:" + application_command_path(interaction);
        } else if (interaction.at("type") == 3) {
            key = "components:" + component_prefix(interaction.at("data").at("custom_id").get<std::string>());
        } else {
            return false;
        }
        return route_in_csv_allowlist(key, csv);
    } catch (const json::exception&) {
        return false;
    } catch (const std::runtime_error&) {
        return false;
    }
}

inline bool valid_sync_response(int interaction_type, const json& response) {
    if (!response.is_object() || !response.contains("type") ||
        !response.at("type").is_number_integer() || !response.contains("data") ||
        !response.at("data").is_object()) return false;
    const auto& type = response.at("type");
    return (interaction_type == 2 && (type == 4 || type == 9)) ||
           (interaction_type == 3 && (type == 4 || type == 7 || type == 9));
}

inline bool sync_response_requested(const json& interaction) {
    return interaction.is_object() && interaction.contains("__lambdacord_sync") &&
           interaction.at("__lambdacord_sync") == true;
}

inline json sync_unavailable_response() {
    return {{"type", 4}, {"data", {{"flags", 64}, {"embeds", json::array({
        {{"title", "Unavailable"}, {"description", "That couldn't open right now. Try again."},
         {"color", 15548997}}
    })}}}};
}

}  // namespace discord_interactions
