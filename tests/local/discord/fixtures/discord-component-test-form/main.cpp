// Test-only sync worker; never deployed.
#include <aws/lambda-runtime/runtime.h>

int main() {
    aws::lambda_runtime::run_handler([](const aws::lambda_runtime::invocation_request&) {
        return aws::lambda_runtime::invocation_response::success(
            R"({"type":9,"data":{"custom_id":"test-form:x","title":"T","components":[{"type":1,"components":[{"type":4,"custom_id":"m","label":"M","style":1}]}]}})",
            "application/json");
    });
    return 0;
}
