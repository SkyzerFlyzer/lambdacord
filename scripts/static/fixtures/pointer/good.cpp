#include <cstdlib>
#include <string>
#include <ostream>
int sodium_init();
std::string read() { const char* value = std::getenv("KEY"); return value ? std::string(value) : std::string(); }
void print(std::ostream& out) { const char* value = std::getenv("KEY"); if (value) out << value; }
void print_status(std::ostream& out) { out << sodium_init(); }
