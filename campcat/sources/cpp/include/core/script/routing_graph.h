#pragma once

#include "core/script/ccat_bundle.h"
#include "core/script/ccat_graph.h"

#include <nlohmann/json.hpp>

namespace campcat::ccat_lang {

inline nlohmann::json routing_graph(const std::filesystem::path &library, const std::string &graph) {
    const auto scanned = scan_graph(library, graph);
    auto anchors = nlohmann::json::array();
    auto descriptions = nlohmann::json::object();
    auto links = nlohmann::json::array();
    auto scripts = nlohmann::json::array();
    const auto prefix = graph + ".";
    for (const auto &anchor : scanned.graph.anchors) {
        const auto id = prefix + anchor.id;
        anchors.push_back(id);
        if (!anchor.description.empty())
            descriptions[id] = anchor.description;
    }
    for (const auto &edge : scanned.graph.edges)
        links.push_back({{"name", edge.script}, {"from", prefix + edge.from}, {"to", prefix + edge.to}});
    for (const auto &action : scanned.graph.actions)
        links.push_back({{"name", action.script}, {"from", prefix + action.anchor}, {"to", prefix + action.anchor}});
    for (const auto &name : bundle_names(library))
        if (name.starts_with(prefix))
            scripts.push_back(name);
    return {{"graph", graph}, {"scripts", scripts}, {"anchors", anchors}, {"links", links},
            {"descriptions", descriptions}};
}

} // namespace campcat::ccat_lang
