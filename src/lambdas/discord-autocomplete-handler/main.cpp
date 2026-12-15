#include <aws/core/Aws.h>
#include <aws/core/client/ClientConfiguration.h>
#include <aws/core/client/DefaultRetryStrategy.h>
#include <aws/lambda/LambdaClient.h>
#include <aws/lambda/model/InvocationType.h>
#include <aws/lambda/model/InvokeRequest.h>
#include <aws/lambda-runtime/runtime.h>
#include <discord_interactions/autocomplete.hpp>
#include <discord_interactions/json_access.hpp>
#include <discord_interactions/lambda_client.hpp>
#include <discord_interactions/router_outcome.hpp>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <cstdlib>
#include <iostream>
#include <iterator>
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

// Return empty choices because autocomplete has no deferred response.
class unknown_route_error : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

void configure_lambda_client(Aws::Client::ClientConfiguration& config) {
    const char* region = std::getenv("AWS_REGION");
    config.region = region == nullptr ? "us-east-1" : region;
    config.caFile = "/etc/pki/tls/certs/ca-bundle.crt";
    config.enableTcpKeepAlive = true;
    config.connectTimeoutMs = 500;
    config.requestTimeoutMs = 2200;
    config.retryStrategy = std::make_shared<Aws::Client::DefaultRetryStrategy>(0);

    const char* endpoint = std::getenv("AWS_LAMBDA_ENDPOINT");
    if (endpoint != nullptr && *endpoint != '\0') {
        config.endpointOverride = endpoint;
        config.scheme = Aws::Http::Scheme::HTTP;
        config.verifySSL = false;
    }
}

// All interaction-JSON field reads below go through the throw-free accessors
// in discord_interactions/json_access.hpp: nlohmann's value(key, default)
// throws on a present-but-wrong-typed key, and this router must degrade a
// malformed payload to a validation error, never crash on a type_error.
void append_selected_path(const json& options, std::ostringstream& full_name) {
    if (!options.is_array()) {
        return;
    }

    for (const auto& option : options) {
        const int type = discord_interactions::get_if<int>(option, "type").value_or(0);
        if (type != 1 && type != 2) {
            continue;
        }

        const std::string name =
            discord_interactions::get_if<std::string>(option, "name").value_or("");
        if (name.empty()) {
            return;
        }

        full_name << ' ' << name;
        const json* inner = discord_interactions::get_array_if(option, "options");
        if (inner != nullptr) {
            append_selected_path(*inner, full_name);
        }
        return;
    }
}

bool append_focused_option(const json& options, std::ostringstream& output) {
    if (!options.is_array()) {
        return false;
    }

    for (const auto& option : options) {
        const int type = discord_interactions::get_if<int>(option, "type").value_or(0);
        const std::string name =
            discord_interactions::get_if<std::string>(option, "name").value_or("");
        if (type == 1 || type == 2) {
            const json* inner = discord_interactions::get_array_if(option, "options");
            if (inner != nullptr && append_focused_option(*inner, output)) {
                return true;
            }
            continue;
        }

        if (discord_interactions::get_if<bool>(option, "focused").value_or(false)) {
            output << name;
            return true;
        }
    }

    return false;
}

std::string autocomplete_function_name(const json& interaction) {
    const json& data = interaction.at("data");
    std::ostringstream base_name{};
    base_name << discord_interactions::get_if<std::string>(data, "name").value_or("");
    const json* top_options = discord_interactions::get_array_if(data, "options");
    if (top_options != nullptr) {
        append_selected_path(*top_options, base_name);
    }

    if (base_name.str().empty()) {
        throw validation_error("autocomplete interaction is missing an application command name");
    }

    const std::string command_name = base_name.str();
    std::string key = "discord-autocomplete-";
    key.reserve(key.size() + command_name.size());
    std::transform(command_name.begin(), command_name.end(), std::back_inserter(key),
                   [](char ch) { return ch == ' ' ? '-' : ch; });

    std::ostringstream focused{};
    if (top_options == nullptr || !append_focused_option(*top_options, focused)) {
        throw validation_error("autocomplete interaction has no focused option");
    }

    key.push_back('-');
    key += focused.str();

    return key;
}


json invoke_sync(const std::string& function_name, const json& payload) {
    Aws::Lambda::Model::InvokeRequest request{};
    request.SetFunctionName(function_name);
    request.SetInvocationType(Aws::Lambda::Model::InvocationType::RequestResponse);
    request.SetContentType("application/json");
    auto body = Aws::MakeShared<Aws::StringStream>("AutocompleteInvoke");
    *body << payload.dump();
    request.SetBody(body);

    auto outcome = g_lambda_client->Invoke(request);

    if (!outcome.IsSuccess()) {
        const auto& error = outcome.GetError();
        if (discord_interactions::is_function_not_found(error)) {
            throw unknown_route_error("no worker Lambda for route " + function_name +
                                      ": " + error.GetMessage());
        }
        throw std::runtime_error(
            "failed to invoke " + function_name + ": " + error.GetMessage());
    }

    std::ostringstream response_payload{};
    response_payload << outcome.GetResult().GetPayload().rdbuf();
    const std::string function_error = outcome.GetResult().GetFunctionError();
    if (!function_error.empty()) {
        std::cerr << "autocomplete worker failed: " << function_error << "\n";
        return discord_interactions::empty_autocomplete_response();
    }
    const json response = json::parse(response_payload.str(), nullptr, false);
    if (!discord_interactions::valid_autocomplete_worker_response(function_error, response)) {
        std::cerr << "autocomplete worker returned an invalid response\n";
        return discord_interactions::empty_autocomplete_response();
    }
    return discord_interactions::sanitize_autocomplete_response(response);
}

invocation_response handler(const invocation_request& request) {
    try {
        const json interaction = json::parse(request.payload);
        const json response =
            invoke_sync(autocomplete_function_name(interaction), interaction);
        return invocation_response::success(response.dump(), "application/json");
    } catch (const unknown_route_error& ex) {
        std::cerr << "autocomplete handler unknown route: " << ex.what() << "\n";
        return invocation_response::success(discord_interactions::empty_autocomplete_response().dump(),
                                            "application/json");
    } catch (const validation_error& ex) {
        std::cerr << "autocomplete handler validation failed: " << ex.what() << "\n";
        return invocation_response::success(discord_interactions::empty_autocomplete_response().dump(), "application/json");
    } catch (const std::exception& ex) {
        std::cerr << "autocomplete handler failed: " << ex.what() << "\n";
        return invocation_response::success(discord_interactions::empty_autocomplete_response().dump(), "application/json");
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
