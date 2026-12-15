#pragma once

#include <nlohmann/json.hpp>

#include <charconv>
#include <cstdint>
#include <string>
#include <system_error>

namespace discord_interactions {

using json = nlohmann::json;

inline constexpr std::uint64_t ADMINISTRATOR{std::uint64_t{1} << 3};
inline constexpr std::uint64_t MANAGE_CHANNELS{std::uint64_t{1} << 4};
inline constexpr std::uint64_t MANAGE_GUILD{std::uint64_t{1} << 5};

inline std::uint64_t parse_permission_string(std::string_view text) {
    if (text.empty()) return 0;
    std::uint64_t value{};
    const auto result = std::from_chars(text.data(), text.data() + text.size(), value, 10);
    if (result.ec != std::errc{} || result.ptr != text.data() + text.size()) return 0;
    return value;
}

inline std::uint64_t member_permissions(const json& interaction) {
    if (!interaction.is_object()) return 0;
    const auto member = interaction.find("member");
    if (member == interaction.end() || !member->is_object()) return 0;
    const auto permissions = member->find("permissions");
    if (permissions == member->end() || !permissions->is_string()) return 0;
    return parse_permission_string(permissions->get_ref<const std::string&>());
}

inline bool has_any_permission(const json& interaction, std::uint64_t mask) {
    const std::uint64_t permissions{member_permissions(interaction)};
    return (permissions & (ADMINISTRATOR | mask)) != 0;
}

}  // namespace discord_interactions
