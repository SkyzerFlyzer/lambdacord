#pragma once

// Store oversized state externally because Discord caps custom IDs at 100 bytes.

#include <string>
#include <vector>

#include "discord_interactions/errors.hpp"
#include "discord_interactions/limits.hpp"

namespace discord_interactions {

inline std::string encode_custom_id(const std::string& prefix,
                                    const std::vector<std::string>& args) {
    if (prefix.empty()) {
        throw MODULE_ERROR("custom_id_invalid", ErrorCategory::validation,
                           "custom_id prefix must not be empty");
    }
    if (prefix.find(':') != std::string::npos) {
        throw MODULE_ERROR("custom_id_invalid", ErrorCategory::validation,
                           "custom_id prefix must not contain ':'");
    }

    std::string encoded = prefix;
    for (const std::string& arg : args) {
        if (arg.find(':') != std::string::npos) {
            throw MODULE_ERROR("custom_id_invalid", ErrorCategory::validation,
                               "custom_id arg must not contain ':'");
        }
        encoded += ':';
        encoded += arg;
    }

    if (encoded.size() > limits::custom_id) {
        throw MODULE_ERROR(
            "custom_id_too_long", ErrorCategory::validation,
            "custom_id exceeds Discord's " + std::to_string(limits::custom_id) +
                "-character limit; move larger state into module-owned storage");
    }

    return encoded;
}

// Parsed view of a custom_id: a routing prefix plus its state args.
struct CustomId {
    std::string prefix{};
    std::vector<std::string> args{};
};

inline CustomId parse_custom_id(const std::string& raw) {
    CustomId result{};

    std::string::size_type start = 0;
    std::string::size_type sep = raw.find(':');
    result.prefix = raw.substr(0, sep);
    if (result.prefix.empty()) {
        throw MODULE_ERROR("custom_id_invalid", ErrorCategory::validation,
                           "custom_id prefix must not be empty");
    }

    while (sep != std::string::npos) {
        start = sep + 1;
        sep = raw.find(':', start);
        result.args.push_back(raw.substr(start, sep - start));
    }

    return result;
}

}  // namespace discord_interactions
