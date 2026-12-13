#include "core/script/routing_graph.h"

#include <iostream>

int main(int argc, char **argv) {
    if (argc != 3) {
        std::cerr << "usage: dump_graph <skill-library> <graph-name>\n";
        return 2;
    }
    const auto result = campcat::ccat_lang::routing_graph(argv[1], argv[2]);
    if (result.at("anchors").empty()) {
        std::cerr << "No graph anchors found\n";
        return 1;
    }
    std::cout << result.dump(2, ' ', false, nlohmann::json::error_handler_t::replace) << '\n';
}
