#pragma once

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cctype>
#include <sstream>
#include <stdexcept>
#include <string>

namespace discord_interactions {

using json = nlohmann::json;

struct InteractionMetadata {
    std::string application_id{};
    std::string token{};
    std::string guild_id{};
    std::string channel_id{};
    std::string user_id{};
};

inline std::string interaction_user_id(const json& interaction) {
    const std::string member_user_id = interaction.value("member", json::object())
                                           .value("user", json::object())
                                           .value("id", "");
    if (!member_user_id.empty()) {
        return member_user_id;
    }

    return interaction.value("user", json::object()).value("id", "");
}

inline InteractionMetadata metadata(const json& interaction) {
    return {
        interaction.value("application_id", ""),
        interaction.value("token", ""),
        interaction.value("guild_id", ""),
        interaction.value("channel_id", ""),
        interaction_user_id(interaction),
    };
}

inline void append_selected_command_path(const json& options, std::ostringstream& full_name) {
    if (!options.is_array()) {
        return;
    }

    for (const auto& option : options) {
        const int type = option.value("type", 0);
        if (type != 1 && type != 2) {
            continue;
        }

        const std::string name = option.value("name", "");
        if (name.empty()) {
            return;
        }

        full_name << ' ' << name;
        append_selected_command_path(option.value("options", json::array()), full_name);
        return;
    }
}

inline std::string application_command_path(const json& interaction) {
    const json& data = interaction.at("data");
    std::ostringstream name{};
    name << data.value("name", "");
    append_selected_command_path(data.value("options", json::array()), name);
    return name.str();
}

// Discord application command types (interaction `data.type`).
enum class ApplicationCommandKind { chat_input = 1, user = 2, message = 3 };

// Default to slash commands when command type metadata is absent or unrecognised.
inline ApplicationCommandKind application_command_kind(const json& interaction) {
    const json data = interaction.value("data", json::object());
    if (!data.is_object()) {
        return ApplicationCommandKind::chat_input;
    }

    const auto type = data.find("type");
    if (type == data.end() || !type->is_number_integer()) {
        return ApplicationCommandKind::chat_input;
    }

    switch (type->get<long long>()) {
        case 2:
            return ApplicationCommandKind::user;
        case 3:
            return ApplicationCommandKind::message;
        default:
            return ApplicationCommandKind::chat_input;
    }
}

// Lowercase only ASCII bytes so multibyte names remain unchanged.
inline std::string context_menu_route_suffix(const std::string& name) {
    std::string suffix{};
    suffix.reserve(name.size());
    for (const char ch : name) {
        if (ch == ' ') {
            suffix += '-';
        } else if (ch >= 'A' && ch <= 'Z') {
            suffix += static_cast<char>(ch - 'A' + 'a');
        } else {
            suffix += ch;
        }
    }
    return suffix;
}

inline std::string component_prefix(const std::string& custom_id) {
    if (custom_id.empty()) {
        throw std::runtime_error("message component interaction is missing custom_id");
    }

    const auto delimiter = custom_id.find(':');
    const std::string prefix =
        delimiter == std::string::npos ? custom_id : custom_id.substr(0, delimiter);
    if (prefix.empty()) {
        throw std::runtime_error("message component interaction custom_id prefix is empty");
    }
    return prefix;
}

// Match complete CSV entries to avoid matching command path prefixes.
inline bool route_in_csv_allowlist(const std::string& command_path, const std::string& csv) {
    if (command_path.empty() || csv.empty()) {
        return false;
    }

    std::size_t start{0};
    while (start <= csv.size()) {
        std::size_t end = csv.find(',', start);
        if (end == std::string::npos) {
            end = csv.size();
        }

        std::size_t first = start;
        std::size_t last = end;
        while (first < last && std::isspace(static_cast<unsigned char>(csv[first]))) {
            ++first;
        }
        while (last > first && std::isspace(static_cast<unsigned char>(csv[last - 1]))) {
            --last;
        }

        if (last > first && csv.compare(first, last - first, command_path) == 0) {
            return true;
        }

        if (end == csv.size()) {
            break;
        }
        start = end + 1;
    }

    return false;
}

inline std::string route_suffix_from_path(const std::string& path) {
    std::string suffix{};
    suffix.reserve(path.size());
    std::transform(path.begin(), path.end(), std::back_inserter(suffix),
                   [](char ch) { return ch == ' ' ? '-' : ch; });
    return suffix;
}

}  // namespace discord_interactions
