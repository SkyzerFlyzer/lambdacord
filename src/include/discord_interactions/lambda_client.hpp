#pragma once

#include <aws/core/client/AWSError.h>
#include <aws/core/client/ClientConfiguration.h>
#include <aws/lambda/LambdaClient.h>
#include <aws/lambda/LambdaErrors.h>
#include <aws/lambda/model/InvocationType.h>
#include <aws/lambda/model/InvokeRequest.h>
#include <nlohmann/json.hpp>

#include <cstdlib>
#include <sstream>
#include <stdexcept>
#include <string>

namespace discord_interactions {

using json = nlohmann::json;

// Distinguish unknown workers from transient invoke failures.
inline bool is_function_not_found(
    const Aws::Client::AWSError<Aws::Lambda::LambdaErrors>& error) {
    return error.GetErrorType() == Aws::Lambda::LambdaErrors::RESOURCE_NOT_FOUND ||
           error.GetExceptionName() == "ResourceNotFoundException";
}

inline json invoke_sync(Aws::Lambda::LambdaClient& client,
                        const std::string& function_name,
                        const json& payload,
                        const char* allocation_tag = "DiscordInteractionsSyncInvoke") {
    Aws::Lambda::Model::InvokeRequest request{};
    request.SetFunctionName(function_name);
    request.SetInvocationType(Aws::Lambda::Model::InvocationType::RequestResponse);
    request.SetContentType("application/json");

    auto body = Aws::MakeShared<Aws::StringStream>(allocation_tag);
    *body << payload.dump();
    request.SetBody(body);

    const auto outcome = client.Invoke(request);
    if (!outcome.IsSuccess()) {
        throw std::runtime_error("failed to invoke " + function_name + ": " +
                                 outcome.GetError().GetMessage());
    }

    if (!outcome.GetResult().GetFunctionError().empty()) {
        throw std::runtime_error("invoked Lambda function failed");
    }

    std::ostringstream response_payload{};
    response_payload << outcome.GetResult().GetPayload().rdbuf();
    return json::parse(response_payload.str());
}

}  // namespace discord_interactions
