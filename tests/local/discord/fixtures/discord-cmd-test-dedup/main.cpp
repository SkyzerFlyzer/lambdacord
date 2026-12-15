// Keep a completion marker after the reply so a simulated crash can retry.

#include <aws/core/Aws.h>
#include <aws/core/client/ClientConfiguration.h>
#include <aws/dynamodb/DynamoDBClient.h>
#include <aws/lambda-runtime/runtime.h>
#include <nlohmann/json.hpp>

#include <cstdlib>
#include <ctime>
#include <exception>
#include <iostream>
#include <memory>
#include <string>

#include "discord_interactions/idempotency_store.hpp"
#include "discord_interactions/interaction.hpp"
#include "discord_interactions/rest.hpp"

using json = nlohmann::json;
using namespace aws::lambda_runtime;

namespace {

Aws::SDKOptions g_sdk_options{};
std::shared_ptr<Aws::DynamoDB::DynamoDBClient> g_dynamodb_client{};

// Point the DynamoDB client at the local endpoint when configured.
void configure_dynamodb_client(Aws::Client::ClientConfiguration& config) {
    const char* region = std::getenv("AWS_REGION");
    config.region = region == nullptr ? "us-east-1" : region;
    config.caFile = "/etc/pki/tls/certs/ca-bundle.crt";
    config.enableTcpKeepAlive = true;
    config.connectTimeoutMs = 3000;
    config.requestTimeoutMs = 10000;

    const char* endpoint = std::getenv("AWS_DYNAMODB_ENDPOINT");
    if (endpoint != nullptr && *endpoint != '\0') {
        config.endpointOverride = endpoint;
        config.scheme = Aws::Http::Scheme::HTTP;
        config.verifySSL = false;
    }
}

invocation_response handler(const invocation_request& request) {
    try {
        const json interaction = json::parse(request.payload);
        const discord_interactions::InteractionMetadata meta =
            discord_interactions::metadata(interaction);
        const std::string interaction_id = interaction.value("id", "");
        if (meta.application_id.empty() || meta.token.empty() ||
            interaction_id.empty()) {
            std::cerr << "test-dedup: interaction is missing id, application_id,"
                         " or token"
                      << std::endl;
            return invocation_response::failure("internal error", "application/json");
        }

        const std::string table =
            discord_interactions::idempotency_table_from_env();

        if (discord_interactions::was_completed(*g_dynamodb_client, table,
                                                interaction_id)) {
            return invocation_response::success(R"({"ok":true,"skipped":true})",
                                                "application/json");
        }

        // Simulate a crash before the reply so the retry can exercise recovery.
        if (interaction.value("test_fail_before_patch", false)) {
            std::cerr << "test-dedup: simulated crash before PATCH"
                         " (test_fail_before_patch set)"
                      << std::endl;
            return invocation_response::failure("simulated crash before PATCH",
                                                "application/json");
        }

        const json patch_payload = {{"content", ""}, {"embeds", json::array({{{"description", "test-dedup original response"}}})}};
        discord_interactions::discord_request("PATCH",
            discord_interactions::webhook_url(meta.application_id, meta.token, "/messages/@original"),
            patch_payload);

        // Record completion after the reply so a failed reply can retry.
        discord_interactions::record_completion(*g_dynamodb_client, table,
                                                interaction_id,
                                                std::time(nullptr));

        return invocation_response::success(R"({"ok":true})", "application/json");
    } catch (const std::exception& ex) {
        // Log internals to stderr only — never surface exception text to
        // Discord-facing payloads (CLAUDE.md error-copy rule).
        std::cerr << "test-dedup fixture failed: " << ex.what() << std::endl;
        return invocation_response::failure("internal error", "application/json");
    }
}

}  // namespace

int main() {
    Aws::InitAPI(g_sdk_options);
    // Warm-global client, constructed once in main() — the same pattern as the
    // routers' LambdaClient (idempotency_store.hpp's contract).
    Aws::Client::ClientConfiguration config{};
    configure_dynamodb_client(config);
    g_dynamodb_client = std::make_shared<Aws::DynamoDB::DynamoDBClient>(config);
    run_handler(handler);
    g_dynamodb_client.reset();
    Aws::ShutdownAPI(g_sdk_options);
    return 0;
}
