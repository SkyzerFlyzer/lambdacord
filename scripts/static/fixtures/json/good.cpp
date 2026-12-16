#include <nlohmann/json.hpp>
int read(const nlohmann::json& object) { return object.at("key").get<int>(); }
int read_index(const nlohmann::json& array) { return array[0].get<int>(); }
void write(nlohmann::json& object) { object["key"] = 1; }
int read_pointer(const nlohmann::json& object) { return object[nlohmann::json::json_pointer("/key")].get<int>(); }
int read_explicit_pointer(const nlohmann::json& object) { return object.operator[](nlohmann::json::json_pointer("/key")).get<int>(); }
