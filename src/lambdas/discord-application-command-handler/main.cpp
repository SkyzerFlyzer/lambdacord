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
#include <discord_interactions/routing.hpp>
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
std::shared_ptr<Aws::Lambda::LambdaClient> g_sync_lambda_client{};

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
    if (sync_response_requested(interaction)) {
        return invocation_response::success(sync_unavailable_response().dump(), "application/json");
    }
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

// Fall back to mechanical routing when the route map is malformed.
std::string route_map_override(const char* env_name, const std::string& key) {
    const char* route_map_env = std::getenv(env_name);
    const std::string route_map_json = route_map_env == nullptr ? "" : route_map_env;
    if (!route_map_json.empty()) {
        const json route_map =
            json::parse(route_map_json, nullptr, /*allow_exceptions=*/false);
        if (!route_map.is_object()) {
            std::cerr << env_name
                      << " is not a JSON object; falling back to mechanical route "
                         "derivation\n";
            return "";
        }
        const auto match = route_map.find(key);
        if (match != route_map.end() && match->is_string()) {
            return match->get<std::string>();
        }
    }
    return "";
}

std::string function_name_for_command(const std::string& command_name) {
    if (command_name.empty()) {
        throw std::runtime_error("application command interaction is missing a selected name");
    }

    const std::string mapped = route_map_override("DISCORD_COMMAND_ROUTES", command_name);
    if (!mapped.empty()) {
        return mapped;
    }

    std::string function_name = "discord-cmd-";
    function_name.reserve(function_name.size() + command_name.size());
    function_name += discord_interactions::route_suffix_from_path(command_name);
    return function_name;
}

// Context menu commands (data.type 2/3): consult the kind's env route map
// (keyed by the raw command name) first, mirroring DISCORD_COMMAND_ROUTES,
// then fall back to mechanical derivation: <prefix><lowercased name, spaces
// -> '-'> (e.g. "Report User" -> discord-usercmd-report-user).
std::string function_name_for_context_menu(
    const char* routes_env, const std::string& name_prefix, const std::string& command_name) {
    if (command_name.empty()) {
        throw std::runtime_error("context menu command interaction is missing a name");
    }

    const std::string mapped = route_map_override(routes_env, command_name);
    if (!mapped.empty()) {
        return mapped;
    }

    return name_prefix + discord_interactions::context_menu_route_suffix(command_name);
}

void invoke_async(const std::string& function_name, const json& payload) {
    Aws::Lambda::Model::InvokeRequest request{};
    request.SetFunctionName(function_name);
    request.SetInvocationType(Aws::Lambda::Model::InvocationType::Event);
    request.SetContentType("application/json");

    auto body = Aws::MakeShared<Aws::StringStream>("ApplicationCommandInvoke");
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
        const auto kind = discord_interactions::application_command_kind(interaction);
        std::string target{};
        if (kind == discord_interactions::ApplicationCommandKind::user ||
            kind == discord_interactions::ApplicationCommandKind::message) {
            const std::string command_name = interaction.value("data", json::object()).value("name", "");
            target = function_name_for_context_menu(
                kind == discord_interactions::ApplicationCommandKind::user
                    ? "DISCORD_USER_COMMAND_ROUTES" : "DISCORD_MESSAGE_COMMAND_ROUTES",
                kind == discord_interactions::ApplicationCommandKind::user
                    ? "discord-usercmd-" : "discord-msgcmd-", command_name);
        } else {
            target = function_name_for_command(discord_interactions::application_command_path(interaction));
        }
        if (discord_interactions::sync_response_requested(interaction)) {
            const auto response = discord_interactions::invoke_sync(*g_sync_lambda_client, target, interaction);
            return invocation_response::success(response.dump(), "application/json");
        }
        invoke_async(target, interaction);
        return invocation_response::success(R"({"ok":true})", "application/json");
    } catch (const unknown_route_error& ex) {
        std::cerr << "application command handler unknown route: " << ex.what() << "\n";
        return handle_failure(interaction, discord_interactions::RouterFailure::unknown_route, request.deadline);
    } catch (const invoke_error& ex) {
        std::cerr << "application command handler invoke failed: " << ex.what() << "\n";
        return handle_failure(interaction, discord_interactions::RouterFailure::invoke_failure, request.deadline);
    } catch (const std::exception& ex) {
        std::cerr << "application command handler invalid interaction: " << ex.what() << "\n";
        return handle_failure(interaction, discord_interactions::RouterFailure::invalid_payload, request.deadline);
    }
}

}  // namespace

int main() {
    Aws::InitAPI(g_sdk_options);
    Aws::Client::ClientConfiguration config{};
    configure_lambda_client(config);
    g_lambda_client = std::make_shared<Aws::Lambda::LambdaClient>(config);
    config.connectTimeoutMs = 300;
    config.requestTimeoutMs = 1700;
    config.retryStrategy = Aws::MakeShared<Aws::Client::DefaultRetryStrategy>("sync-router", 0);
    g_sync_lambda_client = std::make_shared<Aws::Lambda::LambdaClient>(config);
    run_handler(handler);
    g_sync_lambda_client.reset();
    g_lambda_client.reset();
    Aws::ShutdownAPI(g_sdk_options);
    return 0;
}
