#pragma once

// Typed reads avoid exceptions when untrusted JSON contains unexpected types.

#include <nlohmann/json.hpp>

#include <optional>
#include <string>
#include <type_traits>

namespace discord_interactions {

using json = nlohmann::json;

template <typename T>
inline std::optional<T> get_if(const json& node, const char* key) {
    if (!node.is_object()) {
        return std::nullopt;
    }
    const auto it = node.find(key);
    if (it == node.end()) {
        return std::nullopt;
    }
    if constexpr (std::is_same_v<T, bool>) {
        if (!it->is_boolean()) {
            return std::nullopt;
        }
    } else if constexpr (std::is_same_v<T, std::string>) {
        if (!it->is_string()) {
            return std::nullopt;
        }
    } else if constexpr (std::is_floating_point_v<T>) {
        // Any JSON number (integer or float) converts losslessly enough for a
        // floating-point read; a boolean or string is a mismatch.
        if (!it->is_number()) {
            return std::nullopt;
        }
    } else if constexpr (std::is_integral_v<T>) {
        // Reject floats to avoid silently truncating their values.
        if (!it->is_number_integer()) {
            return std::nullopt;
        }
    } else {
        static_assert(std::is_same_v<T, bool> || std::is_same_v<T, std::string> ||
                          std::is_arithmetic_v<T>,
                      "get_if supports bool, std::string, and arithmetic types");
    }
    return it->get<T>();
}

inline const json* get_array_if(const json& node, const char* key) {
    if (!node.is_object()) {
        return nullptr;
    }
    const auto it = node.find(key);
    if (it == node.end() || !it->is_array()) {
        return nullptr;
    }
    return &*it;
}

}  // namespace discord_interactions
