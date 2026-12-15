#pragma once


#include <cstddef>
#include <string>

namespace discord_interactions {

namespace limits {

// Message content.
inline constexpr std::size_t content = 2000;

// Embeds (per-embed field limits and the combined 6000-character cap).
inline constexpr std::size_t embed_title = 256;
inline constexpr std::size_t embed_description = 4096;
inline constexpr std::size_t embed_fields = 25;
inline constexpr std::size_t embed_field_name = 256;
inline constexpr std::size_t embed_field_value = 1024;
inline constexpr std::size_t embed_footer = 2048;
inline constexpr std::size_t embed_author = 256;
inline constexpr std::size_t embed_total = 6000;
inline constexpr std::size_t embeds_per_message = 10;

// Message components v1 (action rows, buttons, selects).
inline constexpr std::size_t action_rows = 5;
inline constexpr std::size_t buttons_per_row = 5;
inline constexpr std::size_t select_options = 25;

// Autocomplete choices.
inline constexpr std::size_t autocomplete_choices = 25;
inline constexpr std::size_t choice_name = 100;

// Custom ids (the framework's only free state channel).
inline constexpr std::size_t custom_id = 100;

// Modals and text inputs.
inline constexpr std::size_t modal_title = 45;
inline constexpr std::size_t text_input_label = 45;
inline constexpr std::size_t text_input_value = 4000;
inline constexpr std::size_t text_input_placeholder = 100;
// Modal top-level component limits differ from message action-row limits.
inline constexpr std::size_t modal_components = 5;
inline constexpr std::size_t label_description = 100;

// Radio Group / Checkbox Group option and value bounds.
inline constexpr std::size_t radio_options_min = 2;
inline constexpr std::size_t radio_options_max = 10;
inline constexpr std::size_t checkbox_group_options_min = 1;
inline constexpr std::size_t checkbox_group_options_max = 10;
inline constexpr std::size_t checkbox_group_max_values = 10;

// String select min_values/max_values bound (each 0..25).
inline constexpr std::size_t select_values_max = 25;

// Button label and select-option field caps.
inline constexpr std::size_t button_label = 80;
inline constexpr std::size_t select_option_field = 100;

// Components v2 message layout.
inline constexpr std::size_t components_per_message = 40;
inline constexpr std::size_t text_display_content = 4000;

}  // namespace limits

// Never split a UTF-8 codepoint while truncating.
inline std::string safe_truncate(const std::string& text, std::size_t max_bytes) {
    if (text.size() <= max_bytes) {
        return text;
    }

    // Reserve space for the ellipsis when truncating.
    static const std::string ellipsis = "\xE2\x80\xA6";
    if (max_bytes < ellipsis.size()) {
        return std::string{};
    }

    // Bytes of original content we may keep before appending the ellipsis.
    std::size_t keep = max_bytes - ellipsis.size();

    // Retreat to the start of a UTF-8 codepoint.
    while (keep > 0 &&
           (static_cast<unsigned char>(text[keep]) & 0xC0) == 0x80) {
        --keep;
    }

    std::string result{};
    result.reserve(keep + ellipsis.size());
    result.append(text, 0, keep);
    result.append(ellipsis);
    return result;
}

// Machine-facing identifiers cannot contain an added ellipsis.
inline std::string clamp_utf8(const std::string& text, std::size_t max_bytes) {
    if (text.size() <= max_bytes) {
        return text;
    }
    std::size_t keep = max_bytes;
    // Continuation bytes match 10xxxxxx (0x80..0xBF); retreat off any partial
    // multibyte sequence so the cut lands on a codepoint boundary.
    while (keep > 0 &&
           (static_cast<unsigned char>(text[keep]) & 0xC0) == 0x80) {
        --keep;
    }
    return text.substr(0, keep);
}

}  // namespace discord_interactions
