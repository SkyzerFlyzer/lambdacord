#pragma once

// Components V2 messages cannot carry content or embeds.

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cstdint>
#include <optional>
#include <string>

#include "discord_interactions/errors.hpp"
#include "discord_interactions/limits.hpp"

namespace discord_interactions {

using json = nlohmann::json;

// The message flag that marks a payload as Components V2 (IS_COMPONENTS_V2).
inline constexpr int message_flag_components_v2 = 1 << 15;

inline json text_display(const std::string& content) {
    json result = json::object();
    result["type"] = 10;
    result["content"] = safe_truncate(content, limits::text_display_content);
    return result;
}

inline json section(const json& text_displays, const json& accessory) {
    const std::size_t count = text_displays.is_array() ? text_displays.size() : 0;
    if (count < 1 || count > 3) {
        throw MODULE_ERROR("invalid_section", ErrorCategory::validation,
                           "section requires 1 to 3 text displays, got " +
                               std::to_string(count));
    }
    for (const auto& child : text_displays) {
        if (!child.is_object() || child.value("type", 0) != 10) {
            throw MODULE_ERROR("invalid_section", ErrorCategory::validation,
                               "section children must be text displays (type 10)");
        }
    }
    const int accessory_type = accessory.is_object() ? accessory.value("type", 0) : 0;
    if (accessory_type != 2 && accessory_type != 11) {
        throw MODULE_ERROR("invalid_section", ErrorCategory::validation,
                           "section accessory must be a button (2) or thumbnail (11)");
    }
    json result = json::object();
    result["type"] = 9;
    result["components"] = text_displays;
    result["accessory"] = accessory;
    return result;
}

inline json separator(bool divider = true, int spacing = 1) {
    if (spacing != 1 && spacing != 2) {
        throw MODULE_ERROR("invalid_separator", ErrorCategory::validation,
                           "separator spacing must be 1 or 2, got " +
                               std::to_string(spacing));
    }
    json result = json::object();
    result["type"] = 14;
    result["divider"] = divider;
    result["spacing"] = spacing;
    return result;
}

inline json container(const json& components,
                      std::optional<uint32_t> accent_color = std::nullopt,
                      bool spoiler = false) {
    json result = json::object();
    result["type"] = 17;
    result["components"] = components;
    if (accent_color.has_value()) {
        result["accent_color"] = accent_color.value();
    }
    if (spoiler) {
        result["spoiler"] = true;
    }
    return result;
}

namespace detail {

// Count every descendant because Discord applies the limit recursively.
inline std::size_t count_components_v2(const json& node) {
    std::size_t total = 1;
    if (node.is_object()) {
        const auto components = node.find("components");
        if (components != node.end() && components->is_array()) {
            for (const auto& child : *components) {
                total += count_components_v2(child);
            }
        }
        const auto accessory = node.find("accessory");
        if (accessory != node.end() && accessory->is_object()) {
            total += count_components_v2(*accessory);
        }
    }
    return total;
}

// Count UTF-8 code points without splitting continuation bytes.
inline std::size_t text_display_chars(const json& node) {
    if (node.is_array()) {
        std::size_t count{};
        for (const auto& child : node) count += text_display_chars(child);
        return count;
    }
    if (!node.is_object()) return 0;
    std::size_t count{};
    if (node.value("type", 0) == 10 && node.contains("content") && node.at("content").is_string()) {
        const auto text = node.at("content").get<std::string>();
        for (const unsigned char c : text) if ((c & 0xC0) != 0x80) ++count;
    }
    for (auto it = node.begin(); it != node.end(); ++it) {
        if (it.value().is_array() || it.value().is_object()) count += text_display_chars(it.value());
    }
    return count;
}

inline void trim_text_displays(json& node, std::size_t& excess, bool remove_nodes = false) {
    if (excess == 0) return;
    if (node.is_array()) {
        if (remove_nodes) {
            for (std::size_t i = 0; i < node.size() && excess > 0;) {
                auto& child = node[i];
                const std::size_t chars = text_display_chars(child);
                const int type = child.is_object() ? child.value("type", 0) : 0;
                if ((type == 9 || type == 17) && chars > 0 && chars <= excess) {
                    excess -= chars;
                    node.erase(i);
                } else {
                    ++i;
                }
            }
        }
        for (std::size_t i = node.size(); i > 0 && excess > 0; --i) {
            auto& child = node[i - 1];
            if (remove_nodes && child.is_object() && child.value("type", 0) == 10 &&
                child.contains("content") && child["content"].is_string() &&
                text_display_chars(child) == 1) {
                node.erase(i - 1);
                --excess;
            } else {
                trim_text_displays(child, excess, remove_nodes);
                if (remove_nodes && child.is_object() &&
                    (child.value("type", 0) == 9 || child.value("type", 0) == 17) &&
                    child.contains("components") && child["components"].is_array() && child["components"].empty())
                    node.erase(i - 1);
            }
        }
    } else if (node.is_object()) {
        for (auto it = node.rbegin(); it != node.rend(); ++it) {
            if (it.value().is_array() || it.value().is_object()) trim_text_displays(it.value(), excess, remove_nodes);
        }
        if (excess == 0 || node.value("type", 0) != 10 || !node.contains("content") || !node["content"].is_string()) return;
        const std::string original = node["content"].get<std::string>();
        std::size_t count{};
        for (const unsigned char c : original) if ((c & 0xC0) != 0x80) ++count;
        if (count == 0) return;
        const std::size_t remove = std::min(excess, count - 1);
        const std::size_t target = count - remove;
        if (remove > 0) {
            std::size_t pos{};
            std::size_t kept{};
            while (pos < original.size() && kept < target - 1) {
                ++pos;
                while (pos < original.size() && (static_cast<unsigned char>(original[pos]) & 0xC0) == 0x80) ++pos;
                ++kept;
            }
            node["content"] = original.substr(0, pos) + "\xE2\x80\xA6";
        }
        excess -= remove;
    }
}

}  // namespace detail

inline json fit_components_v2_text(json components, std::size_t budget = 4000) {
    const std::size_t total = detail::text_display_chars(components);
    if (total > budget) {
        std::size_t excess = total - budget;
        detail::trim_text_displays(components, excess);
        if (excess > 0) detail::trim_text_displays(components, excess, true);
    }
    return components;
}

// Components V2 messages cannot carry content or embeds.
inline json components_v2_message(const json& components) {
    if (!components.is_array() || components.empty()) {
        throw MODULE_ERROR("invalid_components_v2", ErrorCategory::validation,
                           "components v2 message requires a non-empty component array");
    }
    std::size_t total = 0;
    for (const auto& node : components) {
        total += detail::count_components_v2(node);
    }
    if (total > limits::components_per_message) {
        throw MODULE_ERROR("too_many_components_v2", ErrorCategory::validation,
                           "components v2 message holds more than " +
                               std::to_string(limits::components_per_message) +
                               " components (" + std::to_string(total) + ")");
    }
    json result = json::object();
    result["flags"] = message_flag_components_v2;
    result["components"] = fit_components_v2_text(components);
    return result;
}

}  // namespace discord_interactions
