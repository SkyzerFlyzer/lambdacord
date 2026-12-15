#include <cstdlib>
#include <string>
#include <ostream>
std::string read() { return std::string(std::getenv("KEY")); }
void print(std::ostream& out) { out << std::getenv("KEY"); }
