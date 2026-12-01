#include <core/automation_log.h>

#include <gtest/gtest.h>

#include <string>
#include <vector>

namespace {

using campcat::automation_log;
using campcat::script_log_text;

// The registry is process-wide, so a case that leaks a sink changes what every
// later case observes.
class AutomationLog : public testing::Test {
protected:
    void SetUp() override { automation_log::clear_sink(); }
    void TearDown() override { automation_log::clear_sink(); }
};

TEST_F(AutomationLog, HandleLifetime) {
    std::vector<std::string> got;
    {
        auto live = automation_log::add_sink(
            [&](const std::string &line) { got.push_back(line); });
        automation_log::emit("while alive");
    }
    automation_log::emit("after death");

    ASSERT_EQ(got.size(), 1u);
    EXPECT_EQ(got[0], "while alive");
}

TEST_F(AutomationLog, ScriptLogTag) {
    EXPECT_EQ(script_log_text("[script] hello"),
              std::optional<std::string>("hello"));
    // The interpreter's own diagnostics are untagged, and so is anything else.
    EXPECT_EQ(script_log_text("[ccat] hello"), std::nullopt);
    EXPECT_EQ(script_log_text("plain"), std::nullopt);
    EXPECT_EQ(script_log_text(""), std::nullopt);
}

TEST_F(AutomationLog, ExcerptKeepsBothEndsWithinTheBudget) {
    campcat::script_log_excerpt excerpt;
    excerpt.add(std::string(199, 'a') + "猫 ends past the limit");
    for (int i = 1; i <= 48; ++i) {
        excerpt.add("line " + std::to_string(i));
    }
    excerpt.add("last");

    const auto text = excerpt.suffix();
    EXPECT_TRUE(text.starts_with("\n" + std::string(199, 'a') + "...\nline 1\n"));
    EXPECT_NE(text.find("\nline 19\n... 10 log lines omitted ...\nline 30\n"),
              std::string::npos);
    EXPECT_TRUE(text.ends_with("\nline 48\nlast"));
}

} // namespace
