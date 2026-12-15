#pragma once

#include <aws/core/client/DefaultRetryStrategy.h>
#include <aws/ssm/SSMClient.h>
#include <memory>
#include <aws/ssm/model/GetParameterRequest.h>

#include "secrets.hpp"

namespace discord_interactions {

inline void configure_ssm_client(Aws::Client::ClientConfiguration& config) {
    const char* const region = std::getenv("AWS_REGION");
    config.region = region == nullptr || *region == '\0' ? "us-east-1" : region;
    config.caFile = "/etc/pki/tls/certs/ca-bundle.crt";
    config.enableTcpKeepAlive = true;
    config.connectTimeoutMs = 500;
    config.requestTimeoutMs = 1500;
    config.retryStrategy = std::make_shared<Aws::Client::DefaultRetryStrategy>(1);
    const char* const endpoint = std::getenv("AWS_SSM_ENDPOINT");
    if (endpoint != nullptr && *endpoint != '\0') {
        config.endpointOverride = endpoint;
        config.scheme = Aws::Http::Scheme::HTTP;
        config.verifySSL = false;
    }
}

inline std::string fetch_ssm_secure_string(const std::string& name) {
    // Keep the warm client alive because SDK shutdown can precede static destruction.
    static Aws::SSM::SSMClient* const client = [] {
        Aws::Client::ClientConfiguration config{};
        configure_ssm_client(config);
        return new Aws::SSM::SSMClient(config);
    }();
    Aws::SSM::Model::GetParameterRequest request{};
    request.SetName(name.c_str());
    request.SetWithDecryption(true);
    const auto outcome = client->GetParameter(request);
    if (!outcome.IsSuccess()) {
        throw std::runtime_error("SSM GetParameter failed: " + std::string{outcome.GetError().GetExceptionName().c_str()});
    }
    return outcome.GetResult().GetParameter().GetValue().c_str();
}

namespace ssm_secret_detail {
inline const bool installed = (install_secret_fetcher(&fetch_ssm_secure_string), true);
} // namespace ssm_secret_detail

} // namespace discord_interactions
