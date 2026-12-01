#pragma once

#include <cstddef>
#include <string_view>

struct GLFWwindow; // only ever passed through here, so glfw3.h stays out

/**
 * @brief Point macOS IME candidate windows at the text caret.
 *
 * Installs an NSTextInputClient adapter on the window's content view and
 * answers caret queries from the position ImGui publishes each frame.
 *
 * @param _window Window whose view receives text input. Null, a window without
 * a content view, or a GLFW without that selector is ignored.
 *
 * Apple-only: the definition is compiled only on Apple, so the call site is
 * guarded. The declaration stays unconditional to keep the guard in one place.
 */
void macos_ime_attach(GLFWwindow *_window);

/**
 * @brief The marked text and its selection in UTF-8 bytes.
 *
 * GLFW stores the marked text on its content view and never draws it, so the UI
 * has to paint this itself or the pinyin never appears. Empty when not
 * composing.
 */
struct ime_composition {
    std::string_view text;
    std::size_t selection_start = 0;
    std::size_t selection_end = 0;
};

ime_composition macos_ime_preedit();
