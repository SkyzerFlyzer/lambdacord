#pragma once

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <initializer_list>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <map>
#include <mutex>
#include <stdexcept>
#include <string>
#include <utility>
#include <nlohmann/json.hpp>

namespace discord_interactions {

class SecretUnavailable : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

using SecretFetcher = std::function<std::string(const std::string&)>;
inline SecretFetcher& secret_fetcher() {
    static SecretFetcher fetcher{};
    return fetcher;
}

namespace secret_detail {
inline std::map<std::string, std::string>& bundle() {
    static std::map<std::string, std::string> values{};
    return values;
}
inline bool& bundle_loaded() { static bool loaded{false}; return loaded; }
inline std::map<std::string, std::int64_t>& failures() {
    static std::map<std::string, std::int64_t> values{};
    return values;
}

inline std::mutex& mutex() {
    static std::mutex lock{};
    return lock;
}
} // namespace secret_detail

inline void install_secret_fetcher(SecretFetcher fetcher) {
    const std::lock_guard<std::mutex> lock{secret_detail::mutex()};
    secret_fetcher() = std::move(fetcher);
}

inline void secure_zero(std::string& s) {
    volatile char* bytes{s.data()};
    for (std::size_t i{0}; i < s.size(); ++i) bytes[i] = 0;
    s.clear();
}

inline std::string lookup_secret(const char* env_name) {
    const char* value{std::getenv(env_name)};
    if (value && *value) return value;
    // Serialize cache misses so even concurrent first callers fetch only once.
    const std::lock_guard<std::mutex> lock{secret_detail::mutex()};
    const char* bundle_param{std::getenv("SECRET_BUNDLE_PARAM")};
    if (bundle_param && *bundle_param) {
        if (!secret_detail::bundle_loaded()) {
            const std::string failure_key{"__bundle__"};
            const auto failure = secret_detail::failures().find(failure_key);
            const auto now = std::chrono::duration_cast<std::chrono::seconds>(std::chrono::system_clock::now().time_since_epoch()).count();
            if (failure != secret_detail::failures().end() && now >= failure->second && now - failure->second < 30)
                throw SecretUnavailable("Secret bundle could not be loaded");
            std::string raw{};
            std::map<std::string, std::string> parsed{};
            try {
                if (!secret_fetcher()) throw std::runtime_error("missing fetcher");
                raw = secret_fetcher()(bundle_param);
                auto json = nlohmann::json::parse(raw);
                if (!json.is_object()) throw std::runtime_error("invalid bundle");
                for (auto& item : json.items()) {
                    if (!item.value().is_string()) throw std::runtime_error("invalid bundle");
                    parsed.emplace(item.key(), item.value().get<std::string>());
                    secure_zero(item.value().get_ref<std::string&>());
                }
                secure_zero(raw);
            } catch (...) {
                secure_zero(raw);
                for (auto& item : parsed) secure_zero(item.second);
                secret_detail::failures()[failure_key] = std::chrono::duration_cast<std::chrono::seconds>(std::chrono::system_clock::now().time_since_epoch()).count();
                throw SecretUnavailable("Secret bundle could not be loaded");
            }
            secret_detail::bundle() = std::move(parsed);
            secret_detail::bundle_loaded() = true;
            secret_detail::failures().erase(failure_key);
        }
        const auto item = secret_detail::bundle().find(env_name);
        // Uncached lookups still retain the shared bundle to avoid repeated decrypts.
        if (item != secret_detail::bundle().end() && !item->second.empty()) return item->second;
    }
    return {};
}

inline std::string optional_secret(const char* env_name) {
    return lookup_secret(env_name);
}

inline std::string optional_secret_uncached(const char* env_name) {
    return lookup_secret(env_name);
}

inline void preload_secrets(std::initializer_list<const char*> names) noexcept {
    for (const char* name : names) {
        try { (void)optional_secret(name); }
        catch (...) { std::fprintf(stderr, "secret preload failed: %s\n", name); }
    }
}

inline std::string require_secret(const char* env_name) {
    const auto value = optional_secret(env_name);
    if (value.empty()) throw SecretUnavailable("Missing required environment variable: " + std::string{env_name});
    return value;
}

} // namespace discord_interactions
