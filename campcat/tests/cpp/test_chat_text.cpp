#include "app/ui/chat_text.h"

#include <gtest/gtest.h>
#include <imgui.h>
#include <imgui_markdown.h>

using campcat::app::chat_block;
using campcat::app::chat_blocks;
using campcat::app::first_line;
using campcat::app::split_tool_note;
using campcat::app::tool_call_settled;

TEST(chat_blocks, blank_lines_only_separate) {
    const std::vector<chat_block> want{{false, "one\ntwo"}, {false, "three"}};
    EXPECT_EQ(chat_blocks("\n\none\ntwo\n\n\n  \nthree\n\n"), want);
    EXPECT_TRUE(chat_blocks("").empty());
    EXPECT_TRUE(chat_blocks("\n \n").empty());
}

TEST(chat_blocks, crlf_is_a_newline) {
    const std::vector<chat_block> want{{false, "a"}, {false, "b"}};
    EXPECT_EQ(chat_blocks("a\r\n\r\nb\r\n"), want);
}

TEST(chat_blocks, fence_keeps_its_lines_verbatim) {
    const std::vector<chat_block> want{
        {false, "before"}, {true, "x = `a`\n\n  y"}, {false, "after"}};
    EXPECT_EQ(chat_blocks("before\n```ccat\nx = `a`\n\n  y\n```\nafter"), want);
}

TEST(chat_blocks, open_fence_closes_at_the_end) {
    const std::vector<chat_block> want{{false, "text"}, {true, "partial"}};
    EXPECT_EQ(chat_blocks("text\n```\npartial\n"), want);
}

TEST(chat_blocks, leaves_inline_markdown_for_the_renderer) {
    const std::string line = "## **标题** `a]b` and ``with ` inside``";
    EXPECT_EQ(chat_blocks(line), (std::vector<chat_block>{{false, line}}));
}

TEST(chat_blocks, renderer_keeps_inline_code_distinct_from_links_and_emphasis) {
    struct formats {
        std::vector<std::string> code;
        std::vector<std::string> emphasis;
        int bold = 0;
        int links = 0;
    } seen;
    ImGuiContext *context = ImGui::CreateContext();
    ImGuiIO &io = ImGui::GetIO();
    io.IniFilename = nullptr;
    io.DisplaySize = ImVec2(640, 480);
    unsigned char *pixels = nullptr;
    int width = 0, height = 0;
    io.Fonts->GetTexDataAsRGBA32(&pixels, &width, &height);
    ImGui::NewFrame();
    ImGui::SetNextWindowSize(ImVec2(620, 440));
    ImGui::Begin("markdown");
    ImGui::MarkdownConfig config;
    config.userData = &seen;
    config.formatCallback = [](const ImGui::MarkdownFormatInfo &_info, bool _start) {
        if (!_start) {
            return;
        }
        auto &out = *static_cast<formats *>(_info.config->userData);
        switch (_info.type) {
        case ImGui::MarkdownFormatType::CODE:
            out.code.emplace_back(_info.text, _info.textLength);
            break;
        case ImGui::MarkdownFormatType::HEADING:
            out.emphasis.emplace_back(_info.text, _info.textLength);
            break;
        case ImGui::MarkdownFormatType::EMPHASIS:
            out.bold += _info.level == 2;
            break;
        case ImGui::MarkdownFormatType::LINK:
            ++out.links;
            break;
        default:
            break;
        }
    };
    const std::string text =
        "## **标题** `x**`\n"
        "用：**`a]b [q](r)`** then [real](url) and ``a`b``";
    ImGui::Markdown(text.data(), text.size(), config);
    ImGui::End();
    ImGui::Render();
    ImGui::DestroyContext(context);
    EXPECT_EQ(seen.code, (std::vector<std::string>{"x**", "a]b [q](r)", "a`b"}));
    EXPECT_EQ(seen.emphasis, (std::vector<std::string>{"标题 `x**`"}));
    EXPECT_EQ(seen.bold, 1);
    EXPECT_EQ(seen.links, 1);
}

TEST(split_tool_note, host_note_with_body) {
    const auto parts = split_tool_note("**screenshot** error\n\nscreencap failed\nmore\n");
    ASSERT_TRUE(parts.has_value());
    EXPECT_EQ(parts->name, "screenshot");
    EXPECT_EQ(parts->status, "error");
    EXPECT_EQ(parts->body, "screencap failed\nmore");
}

TEST(split_tool_note, note_without_body) {
    const auto parts = split_tool_note("**tap** ok");
    ASSERT_TRUE(parts.has_value());
    EXPECT_EQ(parts->name, "tap");
    EXPECT_EQ(parts->status, "ok");
    EXPECT_TRUE(parts->body.empty());
}

TEST(split_tool_note, subagent_event_status_is_its_args) {
    const auto parts = split_tool_note(R"(**read_file** {"path": "a.ccat"})");
    ASSERT_TRUE(parts.has_value());
    EXPECT_EQ(parts->name, "read_file");
    EXPECT_EQ(parts->status, R"({"path": "a.ccat"})");
}

TEST(split_tool_note, other_text_is_not_a_note) {
    EXPECT_FALSE(split_tool_note("plain reply").has_value());
    EXPECT_FALSE(split_tool_note("****").has_value());
    EXPECT_FALSE(split_tool_note("**open\nclose** x").has_value());
}

TEST(tool_call_settled, joins_outcome_result_and_args) {
    EXPECT_EQ(tool_call_settled(R"(**tap** {"x": 1})", "tapped", true),
              "**tap** ok\n\ntapped\n\n{\"x\": 1}");
    EXPECT_EQ(tool_call_settled("**tap** {}", "", false), "**tap** error\n\n{}");
}

TEST(tool_call_settled, only_a_waiting_call_settles) {
    EXPECT_FALSE(tool_call_settled("**tap** ok\n\ntapped", "again", true).has_value());
    EXPECT_FALSE(tool_call_settled("**tap** error", "again", true).has_value());
    EXPECT_FALSE(tool_call_settled("plain words", "x", true).has_value());
}

TEST(first_line, skips_blank_lines_and_trims) {
    EXPECT_EQ(first_line("\n\n  first  \nsecond"), "first");
    EXPECT_EQ(first_line(""), "");
}
