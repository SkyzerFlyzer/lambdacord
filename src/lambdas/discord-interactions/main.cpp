#include <aws/core/Aws.h>
#include <aws/core/client/ClientConfiguration.h>
#include <aws/core/client/DefaultRetryStrategy.h>
#include <aws/lambda/LambdaClient.h>
#include <aws/lambda/model/InvocationType.h>
#include <aws/lambda/model/InvokeRequest.h>
#include <aws/lambda-runtime/runtime.h>
#include <discord_interactions/autocomplete.hpp>
#include <discord_interactions/interaction.hpp>
#include <discord_interactions/json_access.hpp>
#include <discord_interactions/routing.hpp>
#include <discord_interactions/signature.hpp>
#include <discord_interactions/lambda_client.hpp>
#include <nlohmann/json.hpp>
#include <sodium.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <cstdlib>
#include <ctime>
#include <iostream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>

using json = nlohmann::json;
using namespace aws::lambda_runtime;

namespace {

Aws::SDKOptions g_sdk_options{};
std::shared_ptr<Aws::Lambda::LambdaClient> g_lambda_client{};
std::shared_ptr<Aws::Lambda::LambdaClient> g_sync_lambda_client{};

std::string header_value(const json& headers, const std::string& key) {
    if (!headers.is_object()) {
        return "";
    }

    const auto exact = headers.find(key);
    if (exact != headers.end() && exact->is_string()) {
        return exact->get<std::string>();
    }

    std::string lowered_key = key;
    std::transform(lowered_key.begin(), lowered_key.end(), lowered_key.begin(),
                   [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });

    for (auto it = headers.begin(); it != headers.end(); ++it) {
        if (!it.value().is_string()) {
            continue;
        }

        std::string candidate = it.key();
        std::transform(candidate.begin(), candidate.end(), candidate.begin(),
                       [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
        if (candidate == lowered_key) {
            return it.value().get<std::string>();
        }
    }

    return "";
}

bool verify_signature(const std::string& public_key_hex,
                      const std::string& signature_hex,
                      const std::string& timestamp,
                      const std::string& body) {
    if (public_key_hex.size() != 64 || signature_hex.size() != 128) {
        return false;
    }

    std::array<unsigned char, crypto_sign_PUBLICKEYBYTES> public_key{};
    std::array<unsigned char, crypto_sign_BYTES> signature{};

    if (sodium_hex2bin(public_key.data(), public_key.size(), public_key_hex.c_str(),
                       public_key_hex.size(), nullptr, nullptr, nullptr) != 0) {
        return false;
    }

    if (sodium_hex2bin(signature.data(), signature.size(), signature_hex.c_str(),
                       signature_hex.size(), nullptr, nullptr, nullptr) != 0) {
        return false;
    }

    const std::string signed_message = timestamp + body;
    return crypto_sign_verify_detached(
               signature.data(),
               reinterpret_cast<const unsigned char*>(signed_message.c_str()),
               signed_message.size(),
               public_key.data()) == 0;
}

std::string require_env(const char* key) {
    const char* value = std::getenv(key);
    if (value == nullptr || *value == '\0') {
        throw std::runtime_error(std::string("Missing required environment variable: ") + key);
    }
    return value;
}

bool should_skip_signature_verification() {
    const char* value = std::getenv("DISCORD_SKIP_SIGNATURE_VERIFY");
    return value != nullptr && value[0] == '1' && value[1] == '\0';
}

void configure_lambda_client(Aws::Client::ClientConfiguration& config) {
    config.region = require_env("AWS_REGION");
    config.caFile = "/etc/pki/tls/certs/ca-bundle.crt";
    config.enableTcpKeepAlive = true;
    config.connectTimeoutMs = 500;
    config.requestTimeoutMs = 2500;
    config.retryStrategy = Aws::MakeShared<Aws::Client::DefaultRetryStrategy>("ingress", 0);

    const char* endpoint = std::getenv("AWS_LAMBDA_ENDPOINT");
    if (endpoint != nullptr && *endpoint != '\0') {
        config.endpointOverride = endpoint;
        config.scheme = Aws::Http::Scheme::HTTP;
        config.verifySSL = false;
    }
}

// Match full slash-command paths and raw context-menu names as ingress receives them.
bool ephemeral_defer_requested(const json& interaction) {
    const char* csv = std::getenv("DISCORD_EPHEMERAL_DEFER_ROUTES");
    if (csv == nullptr || *csv == '\0') {
        return false;
    }

    // A malformed interaction without an object `data` never opts in;
    // application_command_path requires the `data` key to exist.
    const auto data = interaction.find("data");
    if (data == interaction.end() || !data->is_object()) {
        return false;
    }

    std::string command_path{};
    const auto kind = discord_interactions::application_command_kind(interaction);
    if (kind == discord_interactions::ApplicationCommandKind::chat_input) {
        command_path = discord_interactions::application_command_path(interaction);
    } else {
        // Throw-free read (json_access.hpp): a wrong-typed "name" must fall
        // back to no-opt-in, not throw into the generic 500 path.
        command_path =
            discord_interactions::get_if<std::string>(*data, "name").value_or("");
    }

    return discord_interactions::route_in_csv_allowlist(command_path, csv);
}

invocation_response make_proxy_response(int status_code, const json& body) {
    const json response = {
        {"statusCode", status_code},
        {"headers", {{"Content-Type", "application/json"}}},
        {"body", body.dump()},
        {"isBase64Encoded", false},
    };
    return invocation_response::success(response.dump(), "application/json");
}

void invoke_async(const std::string& function_name, const json& payload) {
    Aws::Lambda::Model::InvokeRequest request{};
    request.SetFunctionName(function_name);
    request.SetInvocationType(Aws::Lambda::Model::InvocationType::Event);
    request.SetContentType("application/json");

    auto body = Aws::MakeShared<Aws::StringStream>("DiscordGatewayInvoke");
    *body << payload.dump();
    request.SetBody(body);

    const auto outcome = g_lambda_client->Invoke(request);
    if (!outcome.IsSuccess()) {
        throw std::runtime_error(
            "Failed to invoke " + function_name + ": " +
            outcome.GetError().GetMessage());
    }
}

json invoke_sync(const std::string& function_name, const json& payload) {
    Aws::Lambda::Model::InvokeRequest request{};
    request.SetFunctionName(function_name);
    request.SetInvocationType(Aws::Lambda::Model::InvocationType::RequestResponse);
    request.SetContentType("application/json");

    auto body = Aws::MakeShared<Aws::StringStream>("DiscordGatewaySyncInvoke");
    *body << payload.dump();
    request.SetBody(body);

    const auto outcome = g_lambda_client->Invoke(request);
    if (!outcome.IsSuccess()) {
        throw std::runtime_error(
            "Failed to invoke " + function_name + ": " +
            outcome.GetError().GetMessage());
    }
    const std::string function_error = outcome.GetResult().GetFunctionError();
    if (!function_error.empty()) {
        throw std::runtime_error(
            "Function " + function_name + " failed: " + function_error);
    }

    std::ostringstream response_payload{};
    response_payload << outcome.GetResult().GetPayload().rdbuf();
    return json::parse(response_payload.str());
}

invocation_response handler(const invocation_request& request) {
    try {
        const json event = json::parse(request.payload);
        const json headers = event.value("headers", json::object());
        const std::string body = event.value("body", "");
        const std::string signature = header_value(headers, "x-signature-ed25519");
        const std::string timestamp = header_value(headers, "x-signature-timestamp");
        const std::string public_key = require_env("DISCORD_PUBLIC_KEY");

        if (!should_skip_signature_verification() &&
            !verify_signature(public_key, signature, timestamp, body)) {
            return make_proxy_response(401, json{{"error", "invalid request signature"}});
        }

        if (!should_skip_signature_verification() &&
            !discord_interactions::timestamp_is_fresh(timestamp, std::time(nullptr))) {
            return make_proxy_response(401, json{{"error", "invalid request signature"}});
        }

        json interaction = json::parse(body);
        const int type = interaction.value("type", 0);

        // Never trust a caller-supplied internal dispatch marker.
        if (interaction.is_object()) interaction.erase("__lambdacord_sync");
        const char* sync_csv = std::getenv("DISCORD_SYNC_RESPONSE_ROUTES");
        if (discord_interactions::sync_route_listed(sync_csv == nullptr ? "" : sync_csv, interaction)) {
            interaction["__lambdacord_sync"] = true;
            try {
                const auto response = discord_interactions::invoke_sync(*g_sync_lambda_client,
                    type == 2 ? "discord-application-command-handler" : "discord-message-component-handler",
                    interaction);
                if (!discord_interactions::valid_sync_response(type, response)) {
                    throw std::runtime_error("invalid synchronous interaction response");
                }
                return make_proxy_response(200, response);
            } catch (const std::exception& ex) {
                std::cerr << "sync ingress failed: " << ex.what() << "\n";
            } catch (...) {
                std::cerr << "sync ingress failed: unknown error\n";
            }
            return make_proxy_response(200, discord_interactions::sync_unavailable_response());
        }

        switch (type) {
        case 1:
            return make_proxy_response(200, json{{"type", 1}});
        case 2: {
            invoke_async("discord-application-command-handler", interaction);
            json ack = json{{"type", 5}};
            if (ephemeral_defer_requested(interaction)) {
                ack["data"] = json{{"flags", 64}};
            }
            return make_proxy_response(200, ack);
        }
        case 3:
            invoke_async("discord-message-component-handler", interaction);
            return make_proxy_response(200, json{{"type", 6}});
        case 4:
            try {
                const auto response = invoke_sync("discord-autocomplete-handler", interaction);
                if (!discord_interactions::valid_autocomplete_worker_response("", response))
                    throw std::runtime_error("invalid autocomplete response");
                return make_proxy_response(200, discord_interactions::sanitize_autocomplete_response(response));
            } catch (const std::exception& ex) {
                std::cerr << "autocomplete ingress failed: " << ex.what() << "\n";
                return make_proxy_response(200, discord_interactions::empty_autocomplete_response());
            } catch (...) {
                std::cerr << "autocomplete ingress failed: unknown error\n";
                return make_proxy_response(200, discord_interactions::empty_autocomplete_response());
            }
        case 5: {
            invoke_async("discord-modal-handler", interaction);
            json ack{{"type", 5}};
            const char* csv = std::getenv("DISCORD_EPHEMERAL_DEFER_MODALS");
            if (csv && discord_interactions::modal_ephemeral_requested(csv, interaction))
                ack["data"] = json{{"flags", 64}};
            return make_proxy_response(200, ack);
        }
        default:
            return make_proxy_response(400, json{{"error", "unsupported interaction type"}});
        }
    } catch (const std::exception& ex) {
        std::cerr << "discord interaction ingress failed: " << ex.what() << "\n";
        return make_proxy_response(500, json{{"error", "internal error"}});
    }
}

}  // namespace

int main() {
    if (sodium_init() < 0) {
        throw std::runtime_error("libsodium initialization failed");
    }

    Aws::InitAPI(g_sdk_options);
    Aws::Client::ClientConfiguration config{};
    configure_lambda_client(config);
    g_lambda_client = std::make_shared<Aws::Lambda::LambdaClient>(config);

    config.connectTimeoutMs = 300;
    config.requestTimeoutMs = 2000;
    config.retryStrategy = Aws::MakeShared<Aws::Client::DefaultRetryStrategy>("sync-ingress", 0);
    g_sync_lambda_client = std::make_shared<Aws::Lambda::LambdaClient>(config);

    run_handler(handler);
    g_sync_lambda_client.reset();
    g_lambda_client.reset();
    Aws::ShutdownAPI(g_sdk_options);
    return 0;
}
