#pragma once


#include <cstdint>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <cstdint>
#include <cmath>
#include <optional>
#include <string>

#include "discord_interactions/json_access.hpp"
#include "discord_interactions/limits.hpp"

namespace discord_interactions {

using json = nlohmann::json;

inline bool valid_autocomplete_worker_response(const std::string& function_error,
                                               const json& response) {
    return function_error.empty() && response.is_object() &&
           response.contains("type") && response.at("type").is_number_integer() &&
           response.at("type") == 8;
}

// Discord application command option types used for autocomplete descent.
namespace autocomplete_detail {
inline constexpr int sub_command = 1;
inline constexpr int sub_command_group = 2;

// Byte-wise lowercase preserves multibyte input while handling common ASCII queries.
inline std::string to_lower_ascii(const std::string& s) {
    std::string out{};
    out.reserve(s.size());
    for (const char c : s) {
        const unsigned char uc = static_cast<unsigned char>(c);
        if (uc >= 'A' && uc <= 'Z') {
            out.push_back(static_cast<char>(uc - 'A' + 'a'));
        } else {
            out.push_back(c);
        }
    }
    return out;
}

// Typed access avoids exceptions on malformed interaction data.
inline const json* find_focused(const json& options) {
    if (!options.is_array()) {
        return nullptr;
    }
    for (const auto& option : options) {
        if (!option.is_object()) {
            continue;
        }
        if (get_if<bool>(option, "focused").value_or(false)) {
            return &option;
        }
        const int type = get_if<int>(option, "type").value_or(0);
        if (type == sub_command || type == sub_command_group) {
            if (option.contains("options")) {
                const json* nested = find_focused(option.at("options"));
                if (nested != nullptr) {
                    return nested;
                }
            }
        }
    }
    return nullptr;
}

// Returns a pointer to the focused option object within the interaction, or
// nullptr when there is no data/options or nothing is focused.
inline const json* focused_option(const json& interaction) {
    if (!interaction.is_object() || !interaction.contains("data")) {
        return nullptr;
    }
    const json& data = interaction.at("data");
    if (!data.is_object() || !data.contains("options")) {
        return nullptr;
    }
    return find_focused(data.at("options"));
}

}  // namespace autocomplete_detail

// Keep raw choice names available before response truncation.
inline json choice(const std::string& name, const std::string& value) {
    return json{{"name", name}, {"value", value}};
}

// Clamp machine-facing values without an ellipsis because Discord echoes them verbatim.
inline json autocomplete_response(const json& choices) {
    json out = json::array();
    if (choices.is_array()) {
        for (const auto& c : choices) {
            if (out.size() >= limits::autocomplete_choices) {
                break;
            }
            json entry = c;
            if (entry.is_object() && entry.contains("name") &&
                entry.at("name").is_string()) {
                entry["name"] =
                    safe_truncate(entry.at("name").get<std::string>(), limits::choice_name);
            }
            if (entry.is_object() && entry.contains("value") &&
                entry.at("value").is_string()) {
                entry["value"] = clamp_utf8(entry.at("value").get<std::string>(),
                                            limits::choice_name);
            }
            out.push_back(std::move(entry));
        }
    }
    return json{{"type", 8}, {"data", {{"choices", std::move(out)}}}};
}

inline json empty_autocomplete_response() {
    return autocomplete_response(json::array());
}

inline json sanitize_autocomplete_response(const json& response) {
    json choices = json::array();
    if (!response.is_object() || !response.contains("data") || !response.at("data").is_object())
        return empty_autocomplete_response();
    const auto& data = response.at("data");
    if (!data.contains("choices") || !data.at("choices").is_array())
        return empty_autocomplete_response();
    for (const auto& entry : data.at("choices")) {
        if (!entry.is_object() || !entry.contains("name") || !entry.at("name").is_string() || !entry.contains("value")) continue;
        const auto codepoints = [](const std::string& text) {
            std::size_t count{};
            for (const unsigned char c : text) if ((c & 0xC0) != 0x80) ++count;
            return count;
        };
        const auto name_length = codepoints(entry.at("name").get_ref<const std::string&>());
        if (name_length == 0 || name_length > 100) continue;
        const auto& value = entry.at("value");
        constexpr std::int64_t max_integer = 9007199254740991LL;
        const bool integer_valid = value.is_number_unsigned()
            ? value.get<std::uint64_t>() <= static_cast<std::uint64_t>(max_integer)
            : value.is_number_integer() && value.get<std::int64_t>() >= -max_integer && value.get<std::int64_t>() <= max_integer;
        const bool valid = (value.is_string() && codepoints(value.get_ref<const std::string&>()) <= 100) ||
            integer_valid || (value.is_number_float() && std::isfinite(value.get<double>()) && std::fabs(value.get<double>()) <= 9007199254740991.0);
        if (valid) choices.push_back(json{{"name", entry.at("name")}, {"value", value}});
        if (choices.size() == limits::autocomplete_choices) break;
    }
    return json{{"type", 8}, {"data", {{"choices", std::move(choices)}}}};
}

inline json filter_choices(const json& choices, const std::string& query) {
    if (!choices.is_array()) {
        return json::array();
    }
    if (query.empty()) {
        return choices;
    }

    const std::string needle = autocomplete_detail::to_lower_ascii(query);

    json prefix_matches = json::array();
    json substring_matches = json::array();
    for (const auto& c : choices) {
        if (!c.is_object() || !c.contains("name") || !c.at("name").is_string()) {
            continue;
        }
        const std::string name =
            autocomplete_detail::to_lower_ascii(c.at("name").get<std::string>());
        const std::string::size_type pos = name.find(needle);
        if (pos == 0) {
            prefix_matches.push_back(c);
        } else if (pos != std::string::npos) {
            substring_matches.push_back(c);
        }
    }

    json out = json::array();
    for (auto& c : prefix_matches) {
        out.push_back(std::move(c));
    }
    for (auto& c : substring_matches) {
        out.push_back(std::move(c));
    }
    return out;
}

inline std::optional<std::string> focused_option_value(const json& interaction) {
    const json* option = autocomplete_detail::focused_option(interaction);
    if (option == nullptr || !option->contains("value")) {
        return std::nullopt;
    }
    const json& value = option->at("value");
    if (value.is_string()) {
        return value.get<std::string>();
    }
    if (value.is_number_unsigned()) {
        return std::to_string(value.get<uint64_t>());
    }
    if (value.is_number_integer()) {
        return std::to_string(value.get<int64_t>());
    }
    if (value.is_number_float()) {
        return json(value).dump();
    }
    if (value.is_boolean()) {
        return value.get<bool>() ? std::string("true") : std::string("false");
    }
    return std::nullopt;
}

}  // namespace discord_interactions
