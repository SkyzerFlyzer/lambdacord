#pragma once


#include <nlohmann/json.hpp>

#include <initializer_list>
#include <string>

#include "discord_interactions/errors.hpp"
#include "discord_interactions/json_access.hpp"
#include "discord_interactions/limits.hpp"

namespace discord_interactions {

using json = nlohmann::json;

enum class ButtonStyle {
    primary = 1,
    secondary = 2,
    success = 3,
    danger = 4,
    link = 5,
};

// Link buttons use a URL instead of a custom ID.
inline json button(ButtonStyle style, const std::string& custom_id_or_url,
                   const std::string& label, bool disabled = false,
                   const json& emoji = json()) {
    json result = json::object();
    result["type"] = 2;
    result["style"] = static_cast<int>(style);
    result["label"] = safe_truncate(label, limits::button_label);
    if (style == ButtonStyle::link) {
        result["url"] = custom_id_or_url;
    } else {
        result["custom_id"] = clamp_utf8(custom_id_or_url, limits::custom_id);
    }
    if (disabled) {
        result["disabled"] = true;
    }
    if (!emoji.is_null()) {
        result["emoji"] = emoji;
    }
    return result;
}

// Discord action rows cannot mix selects and buttons.
inline json action_row(const json& components) {
    std::size_t buttons = 0;
    std::size_t selects = 0;
    for (const auto& component : components) {
        // Throw-free read (json_access.hpp): foreign component JSON with a
        // wrong-typed "type" counts as neither a button nor a select.
        const int type = get_if<int>(component, "type").value_or(0);
        if (type == 2) {
            ++buttons;
        } else if (type == 3 || type == 5 || type == 6 || type == 7 || type == 8) {
            ++selects;
        }
    }
    if (buttons > limits::buttons_per_row) {
        throw MODULE_ERROR("too_many_components", ErrorCategory::validation,
                           "action row holds more than " +
                               std::to_string(limits::buttons_per_row) + " buttons");
    }
    if (selects > 1) {
        throw MODULE_ERROR("too_many_components", ErrorCategory::validation,
                           "action row holds more than one select menu");
    }
    if (selects >= 1 && buttons >= 1) {
        throw MODULE_ERROR("mixed_row_components", ErrorCategory::validation,
                           "action row mixes a select menu with buttons");
    }
    if (!components.is_array() || components.empty()) {
        throw MODULE_ERROR("empty_action_row", ErrorCategory::validation,
                           "action row holds no components");
    }
    json result = json::object();
    result["type"] = 1;
    result["components"] = components;
    return result;
}

}  // namespace discord_interactions
