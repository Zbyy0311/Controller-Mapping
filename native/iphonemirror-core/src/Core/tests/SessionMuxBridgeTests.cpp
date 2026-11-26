#include "Capture/SessionMuxBridge.h"

#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <iostream>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <thread>

namespace {

using namespace std::chrono_literals;
using iPhoneMirror::capture::SessionMuxBridge;
using iPhoneMirror::capture::SessionMuxConnection;

int failures{};

void expect(bool condition, const char* name) {
    if (!condition) {
        std::cerr << "FAIL: " << name << '\n';
        ++failures;
    }
}

class FakeMuxConnection final : public SessionMuxConnection {
public:
    void mux_open() override { opened = true; }
    std::optional<std::size_t> mux_read(
        std::span<std::uint8_t> destination, std::uint32_t) override {
        if (timeout_read) return std::nullopt;
        if (!destination.empty()) destination[0] = 0x5a;
        return destination.empty() ? 0 : 1;
    }
    void mux_write(std::span<const std::uint8_t>, std::uint32_t) override {
        write_called = true;
    }
    void mux_close() override { closed = true; }

    bool opened{};
    bool closed{};
    bool timeout_read{};
    bool write_called{};
};

class BlockingMuxConnection final : public SessionMuxConnection {
public:
    BlockingMuxConnection(std::mutex& mutex, std::condition_variable& condition,
        bool& entered, bool& release)
        : mutex_(mutex), condition_(condition), entered_(entered), release_(release) {}

    void mux_open() override {}
    std::optional<std::size_t> mux_read(
        std::span<std::uint8_t>, std::uint32_t) override {
        std::unique_lock lock(mutex_);
        entered_ = true;
        condition_.notify_all();
        condition_.wait(lock, [&] { return release_; });
        return 0;
    }
    void mux_write(std::span<const std::uint8_t>, std::uint32_t) override {
        write_called = true;
    }
    void mux_close() override { close_called = true; }

    std::atomic_bool close_called{};
    std::atomic_bool write_called{};

private:
    std::mutex& mutex_;
    std::condition_variable& condition_;
    bool& entered_;
    bool& release_;
};

} // namespace

int main() {
    SessionMuxBridge bridge;
    auto connection = std::make_shared<FakeMuxConnection>();
    expect(bridge.publish(connection), "publish shared connection");

    std::string error;
    expect(bridge.open(error) == SessionMuxBridge::Ok && connection->opened,
        "open delegates to shared connection");

    std::array<std::uint8_t, 8> bytes{};
    std::uint32_t out_size = 99;
    connection->timeout_read = true;
    expect(bridge.read(bytes, 1000, out_size, error) == SessionMuxBridge::Timeout &&
        out_size == 0, "read timeout returns -7 and clears output size");
    connection->timeout_read = false;
    expect(bridge.read(bytes, 1000, out_size, error) == SessionMuxBridge::Ok &&
        out_size == 1 && bytes[0] == 0x5a, "read transfers bytes");

    expect(bridge.read(bytes, 1001, out_size, error) ==
        SessionMuxBridge::InvalidArgument && out_size == 0,
        "read rejects timeout above 1000 ms");
    std::array<std::uint8_t, SessionMuxBridge::MaxPacketSize + 1> oversized{};
    expect(bridge.write(oversized, 1000, error) ==
        SessionMuxBridge::InvalidArgument, "write rejects payload above 65536 bytes");

    std::mutex mutex;
    std::condition_variable condition;
    bool transfer_entered{};
    bool release_transfer{};
    SessionMuxBridge draining_bridge;
    auto blocking = std::make_shared<BlockingMuxConnection>(mutex, condition,
        transfer_entered, release_transfer);
    expect(draining_bridge.publish(blocking), "publish blocking connection");
    expect(draining_bridge.open(error) == SessionMuxBridge::Ok,
        "open blocking connection");
    std::thread reader([&] {
        std::array<std::uint8_t, 1> byte{};
        std::uint32_t count{};
        std::string read_error;
        (void)draining_bridge.read(byte, 1000, count, read_error);
    });
    {
        std::unique_lock lock(mutex);
        const bool entered = condition.wait_for(lock, 1s,
            [&] { return transfer_entered; });
        expect(entered, "reader entered blocking USB transfer");
    }
    std::atomic_bool write_finished{};
    std::thread writer([&] {
        std::string write_error;
        write_finished = draining_bridge.write(
            std::span<const std::uint8_t>{}, 1000, write_error) == SessionMuxBridge::Ok;
    });
    std::this_thread::sleep_for(20ms);
    expect(write_finished.load() && blocking->write_called.load(),
        "write proceeds while an independent read is blocked");
    writer.join();
    std::atomic_bool shutdown_finished{};
    std::atomic_bool shutdown_started{};
    std::thread closer([&] {
        std::string shutdown_error;
        shutdown_started = true;
        draining_bridge.shutdown(shutdown_error);
        shutdown_finished = true;
    });
    const auto shutdown_deadline = std::chrono::steady_clock::now() + 1s;
    while (!shutdown_started.load() &&
        std::chrono::steady_clock::now() < shutdown_deadline)
        std::this_thread::yield();
    std::this_thread::sleep_for(20ms);
    expect(!shutdown_finished.load(), "shutdown waits for an active transfer");
    {
        std::scoped_lock lock(mutex);
        release_transfer = true;
    }
    condition.notify_all();
    reader.join();
    closer.join();
    expect(shutdown_finished.load() && blocking->close_called.load(),
        "shutdown closes mux after active transfer exits");

    if (failures != 0) return 1;
    std::cout << "Session mux bridge contract checks passed\n";
    return 0;
}
