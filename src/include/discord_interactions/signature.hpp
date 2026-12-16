#pragma once

#include <charconv>
#include <cstdint>
#include <string_view>

namespace discord_interactions {

inline bool timestamp_is_fresh(std::string_view x_signature_timestamp,
                               std::int64_t now_epoch_s,
                               std::int64_t window_s = 300) {
    if (x_signature_timestamp.empty() || window_s < 0) {
        return false;
    }

    std::int64_t timestamp{};
    const auto parsed = std::from_chars(x_signature_timestamp.data(),
                                        x_signature_timestamp.data() + x_signature_timestamp.size(),
                                        timestamp);
    if (parsed.ec != std::errc{} || parsed.ptr != x_signature_timestamp.data() + x_signature_timestamp.size()) {
        return false;
    }

    const std::uint64_t distance = timestamp >= now_epoch_s
        ? static_cast<std::uint64_t>(timestamp) - static_cast<std::uint64_t>(now_epoch_s)
        : static_cast<std::uint64_t>(now_epoch_s) - static_cast<std::uint64_t>(timestamp);
    return distance <= static_cast<std::uint64_t>(window_s);
}

}  // namespace discord_interactions
