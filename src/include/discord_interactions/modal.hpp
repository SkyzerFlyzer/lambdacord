#pragma once

// Discord requires inputs to be wrapped in Label components.

#include <nlohmann/json.hpp>

#include <initializer_list>
#include <optional>
#include <string>
#include <vector>

#include "discord_interactions/errors.hpp"
#include "discord_interactions/limits.hpp"

namespace discord_interactions {

using json = nlohmann::json;

namespace detail {

// Depth-first search for an object whose "custom_id" equals target and which
// carries a string "value"; recurses through Label wrappers ("component") and
// any nested "components"/array structures.
inline std::optional<std::string> find_modal_value(const json& node,
                                                   const std::string& custom_id) {
    if (node.is_object()) {
        const auto id_it = node.find("custom_id");
        const auto value_it = node.find("value");
        if (id_it != node.end() && id_it->is_string() &&
            id_it->get<std::string>() == custom_id && value_it != node.end() &&
            value_it->is_string()) {
            return value_it->get<std::string>();
        }
        for (const auto& child : node.items()) {
            auto found = find_modal_value(child.value(), custom_id);
            if (found.has_value()) {
                return found;
            }
        }
    } else if (node.is_array()) {
        for (const auto& child : node) {
            auto found = find_modal_value(child, custom_id);
            if (found.has_value()) {
                return found;
            }
        }
    }
    return std::nullopt;
}

}  // namespace detail

inline std::optional<std::string> modal_value(const json& interaction,
                                              const std::string& custom_id) {
    if (!interaction.is_object()) {
        return std::nullopt;
    }
    const auto data_it = interaction.find("data");
    if (data_it == interaction.end() || !data_it->is_object()) {
        return std::nullopt;
    }
    const auto components_it = data_it->find("components");
    if (components_it == data_it->end()) {
        return std::nullopt;
    }
    return detail::find_modal_value(*components_it, custom_id);
}

}  // namespace discord_interactions
