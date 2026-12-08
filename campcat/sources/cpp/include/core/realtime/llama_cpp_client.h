#pragma once

#include "core/realtime/perception.h"

#include <string>

namespace campcat::realtime {

enum class action_type {
    noop,
    tap,
    swipe,
    keyevent,
    wait,
};

/**
 * @brief One structured command produced by the on-device LLM and executed by ADB.
 */
struct action_command {
    action_type type = action_type::noop;
    /// Normalized coordinates in [0.0, 1.0] relative to the cropped Android screen.
    double x1 = 0.0;
    double y1 = 0.0;
    double x2 = 0.0;
    double y2 = 0.0;
    int duration_ms = 300;
    int keycode = 0;
    int wait_ms = 0;
    /// Source scene dimensions used to reconcile portrait/landscape orientation.
    int scene_width = 0;
    int scene_height = 0;
    std::string reason;
};

/**
 * @brief Stage-3 interface: decide the next action from structured scene text.
 */
class decision_engine {
public:
    virtual ~decision_engine() = default;

    virtual bool decide(const scene_state &_scene, const std::string &_goal,
                        action_command *_out,
                        std::string *_error_out = nullptr) = 0;
};

struct llama_cpp_config {
    /// Base URL of `llama-server` (from llama.cpp).
    std::string base_url = "http://127.0.0.1:8080";
    /// Endpoint path (llama.cpp server exposes OpenAI-compatible /v1/chat/completions).
    std::string path = "/v1/chat/completions";
    /// Model alias passed in the request payload.
    std::string model = "local-model";
    /// Optional custom system prompt; empty uses the built-in JSON action prompt.
    std::string system_prompt;
    double temperature = 0.1;
    int max_tokens = 160;
    int timeout_ms = 8000;
    /// Ask llama-server to constrain output to valid JSON via response_format.
    bool enforce_json_object = true;
};

/**
 * @brief On-device LLM client driving `llama.cpp` (`llama-server`).
 */
class llama_cpp_client final : public decision_engine {
public:
    explicit llama_cpp_client(llama_cpp_config _cfg = {});

    bool decide(const scene_state &_scene, const std::string &_goal,
                action_command *_out,
                std::string *_error_out = nullptr) override;

    /**
     * @brief Parse raw model text (including optional `<think>` tags or code fences)
     *        into an `action_command`, resolving `tap_element` IDs against `_scene`.
     */
    static bool parse_action_reply(const std::string &_text,
                                   const scene_state &_scene,
                                   action_command *_out,
                                   std::string *_error_out = nullptr);

    static std::string default_system_prompt();

private:
    llama_cpp_config m_cfg;
};

} // namespace campcat::realtime
