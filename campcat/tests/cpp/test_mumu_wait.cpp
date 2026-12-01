// The launch's last step: a device that is already up can sit behind an adb
// transport adb itself calls `offline`, and `adb connect` alone does not revive
// it. These cases drive the poll with no emulator.

#include <core/mumu_launch.h>

#include <gtest/gtest.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace {

class DeadTransportAdb final : public campcat::adb_api {
public:
    std::vector<std::string> list_devices(int) override { return {}; }
    void set_serial(const std::string &) override {}
    bool run(const std::vector<std::string> &_args, std::string *_out,
             std::string *, int) override {
        if (_args.size() >= 2 && _args.front() == "disconnect") {
            disconnects.push_back(_args.at(1));
            online = false;
            return true;
        }
        if (_args.size() >= 3 && _args.at(0) == "shell" &&
            _args.at(1) == "getprop") {
            if (!online) {
                return false;
            }
            // `bootanim` is absent on this image, which is "done", not "error".
            *_out = _args.at(2) == "sys.boot_completed" ? "1\n" : "";
            return true;
        }
        return false;
    }
    bool connect_remote(std::string_view _address, int, std::string *,
                        std::string *) override {
        connects.emplace_back(_address);
        online = true;
        return true;
    }
    bool tap(int, int) override { return false; }
    bool swipe(int, int, int, int, int) override { return false; }
    bool keyevent(int) override { return false; }
    bool home_and_kill_all(int) override { return false; }
    bool screencap_bgr(cv::Mat *, int, std::string *) override { return false; }
    bool delay_after_action(std::chrono::milliseconds) const override {
        return true;
    }

    bool online = false;
    std::vector<std::string> disconnects;
    std::vector<std::string> connects;
};

} // namespace

TEST(MumuWait, ADeadTransportIsDroppedAndReadded) {
    DeadTransportAdb adb;
    // The transport is listed but dead, exactly as adb leaves it.
    adb.online = false;

    std::string why;
    const bool ready = campcat::wait_device_ready(
        adb, 6000, [] { return false; }, "127.0.0.1:16384", &why);

    EXPECT_TRUE(ready) << why;
    ASSERT_EQ(adb.disconnects.size(), 1u);
    EXPECT_EQ(adb.disconnects.at(0), "127.0.0.1:16384");
    ASSERT_EQ(adb.connects.size(), 1u);
    EXPECT_EQ(adb.connects.at(0), "127.0.0.1:16384");
}

TEST(MumuWait, NoAddressMeansNoReconnect) {
    // A serial with no port named by mumutool has no transport to re-add, and
    // guessing one would point adb at another device.
    DeadTransportAdb adb;

    std::string why;
    const bool ready =
        campcat::wait_device_ready(adb, 1000, [] { return false; }, "", &why);

    EXPECT_FALSE(ready);
    EXPECT_TRUE(adb.disconnects.empty());
    EXPECT_TRUE(adb.connects.empty());
    EXPECT_NE(why.find("device not ready"), std::string::npos) << why;
}

#ifndef _WIN32
TEST(MumuWait, OnlyKnownInstanceStatesAreReportedAsReady) {
    const auto path = std::filesystem::temp_directory_path() /
                      ("campcat-mumu-" + std::to_string(
                          std::chrono::steady_clock::now().time_since_epoch().count()));
    std::ofstream(path) << R"(#!/bin/sh
[ "$1" != port ] || exit 1
case "$2" in
  0) printf '%s\n' '{"errcode":0,"return":{"state":"running","adb_port":12345}}' ;;
  1) printf '%s\n' '{"errcode":0,"return":{"state":"new-state","adb_port":-4}}' ;;
  2) printf '%s\n' 'service has no port' >&2; exit 1 ;;
  3) printf '%s\n' 'Error: invalidPort' >&2; exit 2 ;;
esac
)";
    std::filesystem::permissions(path, std::filesystem::perms::owner_exec,
                                 std::filesystem::perm_options::add);
    using campcat::mumu_query_state;
    using campcat::mumu_state;
    const auto running = mumu_query_state(path.string(), 0);
    EXPECT_EQ(running.state, mumu_state::running);
    EXPECT_EQ(running.adb_port, 12345);
    const auto unknown = mumu_query_state(path.string(), 1);
    EXPECT_EQ(unknown.state, mumu_state::unknown);
    EXPECT_EQ(unknown.message, "new-state");
    EXPECT_EQ(unknown.adb_port, 0);
    EXPECT_EQ(mumu_query_state(path.string(), 2).state, mumu_state::service_down);
    EXPECT_EQ(mumu_query_state(path.string(), 3).state, mumu_state::failed);
    std::filesystem::remove(path);
}
#endif
