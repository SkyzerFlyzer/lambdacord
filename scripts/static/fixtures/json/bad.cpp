#include <nlohmann/json.hpp>
int read(const nlohmann::json& object) { return object["key"].get<int>(); }
int read_key(const nlohmann::json& object, const std::string& key) { return object[key].get<int>(); }
int read_explicit(const nlohmann::json& object) { return object.operator[]("key").get<int>(); }
