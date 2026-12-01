#include "app/ui/prompt_input.h"
#include "app/ui/macos_ime.h"

#include <imgui.h>
#include <imgui_internal.h>
#include <misc/cpp/imgui_stdlib.h>

#include <string>

namespace {

ime_composition ime_preedit() {
#if defined(__APPLE__)
    return macos_ime_preedit();
#else
    return {};
#endif
}

float text_width(std::string_view _text) {
    return ImGui::CalcTextSize(_text.data(), _text.data() + _text.size()).x;
}

void draw_ime_preedit(const ImGuiInputTextState &_state, std::string_view _text,
                      const ime_composition &_preedit) {
    const int length = static_cast<int>(_text.size());
    int start = _state.GetCursorPos();
    int end = start;
    if (_state.HasSelection()) {
        start = ImMin(_state.GetSelectionStart(), _state.GetSelectionEnd());
        end = ImMax(_state.GetSelectionStart(), _state.GetSelectionEnd());
    }
    const auto prefix = _text.substr(0, ImClamp(start, 0, length));
    const auto suffix = _text.substr(ImClamp(end, 0, length));
    const auto selection_start = _preedit.text.substr(0, _preedit.selection_start);
    const auto selection_end = _preedit.text.substr(0, _preedit.selection_end);
    const ImVec2 box_min = ImGui::GetItemRectMin();
    const ImVec2 box_max = ImGui::GetItemRectMax();
    const ImVec2 pad = ImGui::GetStyle().FramePadding;
    const float line_h = ImGui::GetFontSize();
    const float y = box_min.y + pad.y;
    const float left = box_min.x + pad.x;
    const float right = ImMax(left, box_max.x - pad.x);
    const float prefix_w = text_width(prefix);
    const float composition_w = text_width(_preedit.text);
    const float caret_offset = text_width(selection_end);
    const float scroll = ImClamp(_state.Scroll.x, prefix_w + caret_offset - (right - left),
                                 prefix_w + caret_offset);
    const float x = left - ImMax(0.0F, scroll);
    const float marked_x = x + prefix_w;
    const float caret_x = marked_x + caret_offset;
    const ImU32 text_color = ImGui::GetColorU32(ImGuiCol_Text);
    ImDrawList *draw = ImGui::GetWindowDrawList();
    draw->PushClipRect(ImVec2(left, box_min.y), ImVec2(right + 1, box_max.y), true);
    if (_preedit.selection_start != _preedit.selection_end) {
        draw->AddRectFilled(ImVec2(marked_x + text_width(selection_start), y),
                            ImVec2(caret_x, y + line_h),
                            ImGui::GetColorU32(ImGuiCol_TextSelectedBg));
    }
    const auto draw_text = [&](float _x, std::string_view _part) {
        if (!_part.empty()) {
            draw->AddText(ImVec2(_x, y), text_color, _part.data(),
                          _part.data() + _part.size());
        }
    };
    draw_text(x, prefix);
    draw_text(marked_x, _preedit.text);
    draw_text(marked_x + composition_w, suffix);
    draw->AddLine(ImVec2(marked_x, y + line_h),
                  ImVec2(marked_x + composition_w, y + line_h), text_color);
    draw->AddLine(ImVec2(caret_x, y), ImVec2(caret_x, y + line_h), text_color);
    draw->PopClipRect();

    ImGui::GetCurrentContext()->PlatformImeData.InputPos.x = caret_x;
}

} // namespace

bool prompt_input_text(const char *_id, const char *_hint, std::string *_buf) {
    const ime_composition preedit = ime_preedit();
    const bool composing = !preedit.text.empty() &&
                           ImGui::GetActiveID() == ImGui::GetID(_id);
    if (composing) {
        ImGui::PushStyleColor(ImGuiCol_Text, IM_COL32(0, 0, 0, 0));
        ImGui::PushStyleColor(ImGuiCol_TextSelectedBg, IM_COL32(0, 0, 0, 0));
    }
    const bool submitted =
        ImGui::InputTextWithHint(_id, composing ? "" : _hint, _buf,
                                 ImGuiInputTextFlags_EnterReturnsTrue);
    if (composing) {
        ImGui::PopStyleColor(2);
        if (const auto *state = ImGui::GetInputTextState(ImGui::GetItemID())) {
            draw_ime_preedit(*state, *_buf, preedit);
        }
    }
    return submitted;
}
