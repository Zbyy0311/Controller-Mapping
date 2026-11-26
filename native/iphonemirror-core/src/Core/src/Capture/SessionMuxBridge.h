#pragma once

#include <cstddef>
#include <cstdint>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>

namespace iPhoneMirror::capture {

class SessionMuxConnection {
public:
    virtual ~SessionMuxConnection() = default;
    virtual void mux_open() = 0;
    [[nodiscard]] virtual std::optional<std::size_t> mux_read(
        std::span<std::uint8_t> destination, std::uint32_t timeout_ms) = 0;
    virtual void mux_write(std::span<const std::uint8_t> source,
        std::uint32_t timeout_ms) = 0;
    virtual void mux_close() = 0;
};

// One bridge belongs to one CaptureSession. The connection is shared with the
// capture worker, while this object gates mux calls and drains them before the
// worker asks the USB device to leave its QuickTime configuration.
class SessionMuxBridge final {
public:
    static constexpr std::uint32_t MaxPacketSize = 65536;
    static constexpr std::uint32_t MaxTimeoutMs = 1000;

    static constexpr std::int32_t Ok = 0;
    static constexpr std::int32_t InvalidArgument = -1;
    static constexpr std::int32_t Unavailable = -4;
    static constexpr std::int32_t Timeout = -7;
    static constexpr std::int32_t IoError = -100;

    SessionMuxBridge() = default;
    SessionMuxBridge(const SessionMuxBridge&) = delete;
    SessionMuxBridge& operator=(const SessionMuxBridge&) = delete;

    [[nodiscard]] bool publish(
        std::shared_ptr<SessionMuxConnection> connection) noexcept;
    [[nodiscard]] std::int32_t open(std::string& error) noexcept;
    [[nodiscard]] std::int32_t read(std::span<std::uint8_t> destination,
        std::uint32_t timeout_ms, std::uint32_t& out_size,
        std::string& error) noexcept;
    [[nodiscard]] std::int32_t write(std::span<const std::uint8_t> source,
        std::uint32_t timeout_ms, std::string& error) noexcept;
    [[nodiscard]] std::int32_t close(std::string& error) noexcept;

    // Permanently rejects new calls, waits for all active calls, and makes a
    // best-effort mux close. The returned diagnostic never prevents USB
    // configuration restoration from proceeding.
    void shutdown(std::string& error) noexcept;

private:
    friend class SessionMuxTransferGuard;
    [[nodiscard]] std::int32_t begin_transfer(
        std::shared_ptr<SessionMuxConnection>& connection,
        std::string& error) noexcept;
    void end_transfer() noexcept;
    void finish_transition(bool mux_open) noexcept;

    std::mutex state_mutex_;
    std::condition_variable state_changed_;
    std::shared_ptr<SessionMuxConnection> connection_;
    bool accepting_calls_{};
    bool transitioning_{};
    bool mux_open_{};
    std::uint32_t active_transfers_{};
    std::mutex read_mutex_;
    std::mutex write_mutex_;
};

} // namespace iPhoneMirror::capture
