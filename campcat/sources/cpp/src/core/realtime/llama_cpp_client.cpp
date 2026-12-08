#include "core/realtime/llama_cpp_client.h"

#include <httplib.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <cctype>

namespace campcat::realtime {

namespace {

std::string strip_thinking_and_fences(std::string _s) {
    // Strip <think>...</think> blocks emitted by reasoning models (e.g. Qwen3/DeepSeek-R1).
    for (;;) {
        const size_t open = _s.find("<think>");
        if (open == std::string::npos) {
            break;
        }
        const size_t close = _s.find("</think>", open + 7);
        if (close == std::string::npos) {
            _s.erase(open);
            break;
        }
        _s.erase(open, (close + 8) - open);
    }

    // Extract outermost JSON object if wrapped in markdown fences or prose.
    const size_t first_brace = _s.find('{');
    const size_t last_brace = _s.rfind('}');
    if (first_brace != std::string::npos && last_brace != std::string::npos &&
        last_brace > first_brace) {
        return _s.substr(first_brace, last_brace - first_brace + 1);
    }
    return _s;
}

double clamp01(double _v) { return std::clamp(_v, 0.0, 1.0); }

} // namespace

std::string llama_cpp_client::default_system_prompt() {
    return "You are a fast on-device Android automation controller. "
           "Given the user's goal and structured UI elements detected on the current "
           "screen, respond with ONLY a single JSON object choosing one action:\n"
           "- {\"action\":\"tap_element\",\"id\":<int>,\"reason\":\"...\"}\n"
           "- {\"action\":\"tap\",\"x\":<0..1>,\"y\":<0..1>,\"reason\":\"...\"}\n"
           "- {\"action\":\"swipe\",\"x1\":<0..1>,\"y1\":<0..1>,\"x2\":<0..1>,\"y2\":<0..1>,\"duration_ms\":300,\"reason\":\"...\"}\n"
           "- {\"action\":\"keyevent\",\"keycode\":<int>,\"reason\":\"...\"}\n"
           "- {\"action\":\"wait\",\"wait_ms\":<int>,\"reason\":\"...\"}\n"
           "- {\"action\":\"noop\",\"reason\":\"...\"}\n"
           "Never output prose outside the JSON object.";
}

llama_cpp_client::llama_cpp_client(llama_cpp_config _cfg)
    : m_cfg(std::move(_cfg)) {}

bool llama_cpp_client::parse_action_reply(const std::string &_text,
                                          const scene_state &_scene,
                                          action_command *_out,
                                          std::string *_error_out) {
    if (_out == nullptr) {
        return false;
    }
    *_out = action_command{};
    _out->scene_width = _scene.width;
    _out->scene_height = _scene.height;

    const std::string cleaned = strip_thinking_and_fences(_text);
    nlohmann::json j;
    try {
        j = nlohmann::json::parse(cleaned);
    } catch (const std::exception &ex) {
        if (_error_out != nullptr) {
            *_error_out =
                std::string("llama_cpp_client: JSON parse failed: ") + ex.what();
        }
        return false;
    }
    if (!j.is_object()) {
        if (_error_out != nullptr) {
            *_error_out = "llama_cpp_client: reply JSON is not an object";
        }
        return false;
    }

    std::string act = j.value("action", std::string("noop"));
    std::transform(act.begin(), act.end(), act.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    _out->reason = j.value("reason", std::string{});

    if (act == "noop" || act == "none") {
        _out->type = action_type::noop;
        return true;
    }
    if (act == "tap_element") {
        const int id = j.value("id", -1);
        for (const auto &el : _scene.elements) {
            if (el.id == id) {
                _out->type = action_type::tap;
                _out->x1 = clamp01(el.norm_cx);
                _out->y1 = clamp01(el.norm_cy);
                return true;
            }
        }
        if (_error_out != nullptr) {
            *_error_out = "llama_cpp_client: tap_element id=" +
                          std::to_string(id) + " not found in scene";
        }
        return false;
    }
    if (act == "tap") {
        if (!j.contains("x") || !j.contains("y")) {
            if (_error_out != nullptr) {
                *_error_out = "llama_cpp_client: tap missing x/y";
            }
            return false;
        }
        _out->type = action_type::tap;
        _out->x1 = clamp01(j["x"].get<double>());
        _out->y1 = clamp01(j["y"].get<double>());
        return true;
    }
    if (act == "swipe") {
        if (!j.contains("x1") || !j.contains("y1") || !j.contains("x2") ||
            !j.contains("y2")) {
            if (_error_out != nullptr) {
                *_error_out = "llama_cpp_client: swipe missing x1/y1/x2/y2";
            }
            return false;
        }
        _out->type = action_type::swipe;
        _out->x1 = clamp01(j["x1"].get<double>());
        _out->y1 = clamp01(j["y1"].get<double>());
        _out->x2 = clamp01(j["x2"].get<double>());
        _out->y2 = clamp01(j["y2"].get<double>());
        _out->duration_ms = std::clamp(j.value("duration_ms", 300), 50, 5000);
        return true;
    }
    if (act == "keyevent") {
        if (!j.contains("keycode")) {
            if (_error_out != nullptr) {
                *_error_out = "llama_cpp_client: keyevent missing keycode";
            }
            return false;
        }
        _out->type = action_type::keyevent;
        _out->keycode = j["keycode"].get<int>();
        return true;
    }
    if (act == "wait") {
        _out->type = action_type::wait;
        _out->wait_ms = std::clamp(j.value("wait_ms", 300), 0, 10000);
        return true;
    }

    if (_error_out != nullptr) {
        *_error_out = "llama_cpp_client: unknown action \"" + act + "\"";
    }
    return false;
}

bool llama_cpp_client::decide(const scene_state &_scene,
                              const std::string &_goal, action_command *_out,
                              std::string *_error_out) {
    if (_out == nullptr) {
        return false;
    }
    const std::string sys_prompt = m_cfg.system_prompt.empty()
                                       ? default_system_prompt()
                                       : m_cfg.system_prompt;
    const std::string user_prompt =
        "Goal: " + _goal + "\n\n" + _scene.to_prompt_text();

    nlohmann::json body = {
        {"model", m_cfg.model},
        {"temperature", m_cfg.temperature},
        {"max_tokens", m_cfg.max_tokens},
        {"stream", false},
        {"messages",
         {
             {{"role", "system"}, {"content", sys_prompt}},
             {{"role", "user"}, {"content", user_prompt}},
         }},
    };
    if (m_cfg.enforce_json_object) {
        body["response_format"] = {{"type", "json_object"}};
    }

    httplib::Client cli(m_cfg.base_url);
    const auto sec = std::max(1, m_cfg.timeout_ms / 1000);
    const auto usec = (m_cfg.timeout_ms % 1000) * 1000;
    cli.set_connection_timeout(sec, usec);
    cli.set_read_timeout(sec, usec);

    auto res = cli.Post(m_cfg.path, body.dump(), "application/json");
    if (!res) {
        if (_error_out != nullptr) {
            *_error_out = "llama_cpp_client: failed to reach llama.cpp server at " +
                          m_cfg.base_url + m_cfg.path;
        }
        return false;
    }
    if (res->status != 200) {
        if (_error_out != nullptr) {
            *_error_out = "llama_cpp_client: HTTP " +
                          std::to_string(res->status) + ": " + res->body;
        }
        return false;
    }

    nlohmann::json resp;
    try {
        resp = nlohmann::json::parse(res->body);
    } catch (const std::exception &ex) {
        if (_error_out != nullptr) {
            *_error_out =
                std::string("llama_cpp_client: invalid HTTP JSON: ") + ex.what();
        }
        return false;
    }

    if (!resp.contains("choices") || !resp["choices"].is_array() ||
        resp["choices"].empty()) {
        if (_error_out != nullptr) {
            *_error_out = "llama_cpp_client: response missing choices[0]";
        }
        return false;
    }
    const auto &msg = resp["choices"][0]["message"];
    if (!msg.is_object() || !msg.contains("content") ||
        !msg["content"].is_string()) {
        if (_error_out != nullptr) {
            *_error_out = "llama_cpp_client: response missing message.content";
        }
        return false;
    }

    return parse_action_reply(msg["content"].get<std::string>(), _scene, _out,
                              _error_out);
}

} // namespace campcat::realtime
