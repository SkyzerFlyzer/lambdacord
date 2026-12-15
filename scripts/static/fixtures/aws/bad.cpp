#include <aws/core/utils/Outcome.h>
int read(const Aws::Utils::Outcome<int, long>& outcome) { return outcome.GetResult(); }
