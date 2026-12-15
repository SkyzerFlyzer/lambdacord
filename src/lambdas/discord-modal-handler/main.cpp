#include <aws/core/Aws.h>
#include <aws/core/client/ClientConfiguration.h>
#include <aws/core/client/DefaultRetryStrategy.h>
#include <aws/lambda/LambdaClient.h>
#include <aws/lambda/model/InvocationType.h>
#include <aws/lambda/model/InvokeRequest.h>
#include <aws/lambda-runtime/runtime.h>
#include <discord_interactions/interaction.hpp>
#include <discord_interactions/lambda_client.hpp>
#include <discord_interactions/rest.hpp>
#include <discord_interactions/router_outcome.hpp>
#include <discord_interactions/unknown_route.hpp>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <chrono>
#include <cstdlib>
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

class validation_error : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

class unknown_route_error : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

class invoke_error : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

// Read only reply metadata so unrelated malformed fields cannot prevent an error reply.
invocation_response handle_failure(const json& interaction,
                                   discord_interactions::RouterFailure failure,
                                   std::chrono::system_clock::time_point deadline) {
    using namespace discord_interactions;
    const auto action = classify_router_failure(failure);
    if (action == RouterAction::retry) {
        return invocation_response::failure("worker invocation failed", router_error_type_worker_invoke);
    }
    if (!interaction.is_object()) {
        return invocation_response::success(R"({"ok":true})", "application/json");
    }
    const auto app = interaction.find("application_id");
    const auto token = interaction.find("token");
    if (app == interaction.end() || token == interaction.end() ||
        !app->is_string() || !token->is_string() ||
        app->get_ref<const std::string&>().empty() || token->get_ref<const std::string&>().empty()) {
        return invocation_response::success(R"({"ok":true})", "application/json");
    }
    try {
        auto policy = retry_policy_for_deadline(deadline, 1000, 1);
        const long remaining = static_cast<long>(std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - std::chrono::system_clock::now()).count());
        policy.max_attempt_ms = std::max(1L, std::min(policy.max_attempt_ms, remaining));
        const char* copy = action == RouterAction::reply_unknown_route
            ? unknown_route_user_copy : invalid_router_payload_user_copy;
        discord_request("PATCH", webhook_url(app->get<std::string>(), token->get<std::string>(),
                                             "/messages/@original"),
                        router_reply_embed(copy), policy);
    } catch (const ModuleError& ex) {
        std::cerr << "failed to send router reply: " << ex.what() << "\n";
        if (router_reply_failure_is_permanent(ex.category)) {
            return invocation_response::success(R"({"ok":true})", "application/json");
        }
        return invocation_response::failure("router reply failed", router_error_type_reply);
    } catch (const std::exception& ex) {
        std::cerr << "failed to send router reply: " << ex.what() << "\n";
        return invocation_response::failure("router reply failed", router_error_type_reply);
    }
    return invocation_response::success(R"({"ok":true})", "application/json");
}

void configure_lambda_client(Aws::Client::ClientConfiguration& config) {
    const char* region = std::getenv("AWS_REGION");
    config.region = region == nullptr ? "us-east-1" : region;
    config.caFile = "/etc/pki/tls/certs/ca-bundle.crt";
    config.enableTcpKeepAlive = true;
    config.connectTimeoutMs = 500;
    config.requestTimeoutMs = 2000;
    config.retryStrategy = std::make_shared<Aws::Client::DefaultRetryStrategy>(1);

    const char* endpoint = std::getenv("AWS_LAMBDA_ENDPOINT");
    if (endpoint != nullptr && *endpoint != '\0') {
        config.endpointOverride = endpoint;
        config.scheme = Aws::Http::Scheme::HTTP;
        config.verifySSL = false;
    }
}

std::string modal_function_name(const std::string& custom_id) {
    if (custom_id.empty()) {
        throw validation_error("modal submit interaction is missing custom_id");
    }

    const auto delimiter = custom_id.find(':');
    const std::string prefix = delimiter == std::string::npos
        ? custom_id
        : custom_id.substr(0, delimiter);

    if (prefix.empty()) {
        throw validation_error("modal submit interaction custom_id prefix is empty");
    }

    return "discord-modal-" + prefix;
}

void invoke_async(const std::string& function_name, const json& payload) {
    Aws::Lambda::Model::InvokeRequest request{};
    request.SetFunctionName(function_name);
    request.SetInvocationType(Aws::Lambda::Model::InvocationType::Event);
    request.SetContentType("application/json");
    auto body = Aws::MakeShared<Aws::StringStream>("ModalInvoke");
    *body << payload.dump();
    request.SetBody(body);

    auto outcome = g_lambda_client->Invoke(request);
    if (!outcome.IsSuccess()) {
        const auto& error = outcome.GetError();
        if (discord_interactions::is_function_not_found(error) ||
            error.GetErrorType() == Aws::Lambda::LambdaErrors::INVALID_PARAMETER_VALUE ||
            error.GetErrorType() == Aws::Lambda::LambdaErrors::VALIDATION) {
            throw unknown_route_error("no worker Lambda for route " + function_name +
                                      ": " + error.GetMessage());
        }
        throw invoke_error(
            "failed to invoke " + function_name + ": " + error.GetMessage());
    }
}

invocation_response handler(const invocation_request& request) {
    json interaction{};
    try {
        interaction = json::parse(request.payload);
        const std::string custom_id = interaction.at("data").value("custom_id", "");
        invoke_async(modal_function_name(custom_id), interaction);
        return invocation_response::success(R"({"ok":true})", "application/json");
    } catch (const unknown_route_error& ex) {
        std::cerr << "modal handler unknown route: " << ex.what() << "\n";
        return handle_failure(interaction, discord_interactions::RouterFailure::unknown_route, request.deadline);
    } catch (const invoke_error& ex) {
        std::cerr << "modal handler invoke failed: " << ex.what() << "\n";
        return handle_failure(interaction, discord_interactions::RouterFailure::invoke_failure, request.deadline);
    } catch (const std::exception& ex) {
        std::cerr << "modal handler invalid interaction: " << ex.what() << "\n";
        return handle_failure(interaction, discord_interactions::RouterFailure::invalid_payload, request.deadline);
    }
}

}  // namespace

int main() {
    Aws::InitAPI(g_sdk_options);
    Aws::Client::ClientConfiguration config{};
    configure_lambda_client(config);
    g_lambda_client = std::make_shared<Aws::Lambda::LambdaClient>(config);
    run_handler(handler);
    g_lambda_client.reset();
    Aws::ShutdownAPI(g_sdk_options);
    return 0;
}
