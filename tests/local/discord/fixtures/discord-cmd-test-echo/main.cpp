#include <aws/core/Aws.h>
#include <aws/lambda-runtime/runtime.h>
#include <nlohmann/json.hpp>

#include <exception>
#include <iostream>
#include <string>

#include "discord_interactions/interaction.hpp"
#include "discord_interactions/rest.hpp"
#include "discord_interactions/rest_policy.hpp"
#include "discord_interactions/ssm_secret.hpp"

using json = nlohmann::json;
using namespace aws::lambda_runtime;

namespace {

invocation_response handler(const invocation_request& request) {
    try {
        const json interaction = json::parse(request.payload);
        const discord_interactions::InteractionMetadata meta =
            discord_interactions::metadata(interaction);
        if (meta.application_id.empty() || meta.token.empty()) {
            std::cerr << "test-echo: interaction is missing application_id or token"
                      << std::endl;
            return invocation_response::failure("internal error", "application/json");
        }

        std::string description{"test-echo original response"};
        bool configuration_error{false};
        if (interaction.value("test_secret", false)) {
            try {
                (void)discord_interactions::require_secret("TEST_SECRET");
            } catch (const discord_interactions::SecretUnavailable&) {
                description = "Configuration unavailable";
                configuration_error = true;
            }
        }
        const json patch_payload = {{"content", ""}, {"embeds", json::array({{{"description", description}}})}};
        discord_interactions::discord_request(
            "PATCH",
            discord_interactions::webhook_url(meta.application_id, meta.token,
                                              "/messages/@original"),
            patch_payload, discord_interactions::RestRetryPolicy{});

        if (configuration_error) {
            return invocation_response::failure("configuration unavailable", "application/json");
        }
        return invocation_response::success(R"({"ok":true})", "application/json");
    } catch (const discord_interactions::ModuleError& ex) {
        std::cerr << "test-echo fixture failed: " << ex.what() << std::endl;
        return invocation_response::failure(
            ex.category == discord_interactions::ErrorCategory::upstream ? "upstream" : "internal error",
            "application/json");
    } catch (const std::exception& ex) {
        // Log internals to stderr only — never surface exception text to
        // Discord-facing payloads (CLAUDE.md error-copy rule).
        std::cerr << "test-echo fixture failed: " << ex.what() << std::endl;
        return invocation_response::failure("internal error", "application/json");
    }
}

}  // namespace

int main() {
    Aws::SDKOptions options{};
    Aws::InitAPI(options);
    run_handler(handler);
    Aws::ShutdownAPI(options);
    return 0;
}
