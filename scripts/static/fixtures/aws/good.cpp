#include <aws/core/utils/Outcome.h>
int read(const Aws::Utils::Outcome<int, long>& outcome) { return outcome.IsSuccess() ? outcome.GetResult() : 0; }
struct Other { int GetResult() const; };
int other(const Other& value) { return value.GetResult(); }
