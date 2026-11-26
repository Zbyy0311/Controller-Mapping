#include "Capture/SessionMuxBridge.h"

#include <exception>
#include <utility>

namespace iPhoneMirror::capture {

class SessionMuxTransferGuard final {
public:
    explicit SessionMuxTransferGuard(SessionMuxBridge* bridge) noexcept : bridge_(bridge) {}
    ~SessionMuxTransferGuard() { if (bridge_) bridge_->end_transfer(); }
    SessionMuxTransferGuard(const SessionMuxTransferGuard&) = delete;
    SessionMuxTransferGuard& operator=(const SessionMuxTransferGuard&) = delete;
private:
    SessionMuxBridge* bridge_;
};

namespace {
std::string exception_message(const char* fallback) noexcept {
    try {
        throw;
    } catch (const std::exception& error) {
        return error.what();
    } catch (...) {
        return fallback;
    }
}
} // namespace

bool SessionMuxBridge::publish(
    std::shared_ptr<SessionMuxConnection> connection) noexcept {
    if (!connection) return false;
    try {
        std::scoped_lock lock(state_mutex_);
        if (connection_ || transitioning_ || active_transfers_ != 0) return false;
        connection_ = std::move(connection);
        accepting_calls_ = true;
        mux_open_ = false;
        state_changed_.notify_all();
        return true;
    } catch (...) {
        return false;
    }
}

std::int32_t SessionMuxBridge::open(std::string& error) noexcept {
    error.clear();
    std::shared_ptr<SessionMuxConnection> connection;
    {
        std::unique_lock lock(state_mutex_);
        state_changed_.wait(lock, [this] {
            return !transitioning_ || !accepting_calls_;
        });
        if (!accepting_calls_ || !connection_) {
            error = "Native USB mux access is unavailable for this capture session";
            return Unavailable;
        }
        if (mux_open_) return Ok;
        transitioning_ = true;
        state_changed_.wait(lock, [this] { return active_transfers_ == 0; });
        connection = connection_;
    }

    try {
        connection->mux_open();
        finish_transition(true);
        return Ok;
    } catch (...) {
        error = exception_message("Native USB mux open failed");
        finish_transition(false);
        return Unavailable;
    }
}

std::int32_t SessionMuxBridge::begin_transfer(
    std::shared_ptr<SessionMuxConnection>& connection,
    std::string& error) noexcept {
    try {
        std::unique_lock lock(state_mutex_);
        state_changed_.wait(lock, [this] {
            return !transitioning_ || !accepting_calls_;
        });
        if (!accepting_calls_ || !connection_) {
            error = "Native USB mux access is unavailable for this capture session";
            return Unavailable;
        }
        if (!mux_open_) {
            error = "Native USB mux interface is not open";
            return Unavailable;
        }
        ++active_transfers_;
        connection = connection_;
        return Ok;
    } catch (...) {
        error = "Could not acquire native USB mux access";
        return IoError;
    }
}

void SessionMuxBridge::end_transfer() noexcept {
    try {
        std::scoped_lock lock(state_mutex_);
        if (active_transfers_ != 0) --active_transfers_;
        state_changed_.notify_all();
    } catch (...) {
    }
}

void SessionMuxBridge::finish_transition(bool mux_open) noexcept {
    try {
        std::scoped_lock lock(state_mutex_);
        mux_open_ = mux_open;
        transitioning_ = false;
        state_changed_.notify_all();
    } catch (...) {
    }
}

std::int32_t SessionMuxBridge::read(std::span<std::uint8_t> destination,
    std::uint32_t timeout_ms, std::uint32_t& out_size,
    std::string& error) noexcept {
    out_size = 0;
    error.clear();
    if (destination.empty() || destination.size() > MaxPacketSize ||
        timeout_ms > MaxTimeoutMs) {
        error = "Native USB mux read requires capacity 1..65536 and timeout 0..1000 ms";
        return InvalidArgument;
    }

    std::shared_ptr<SessionMuxConnection> connection;
    const auto begin_result = begin_transfer(connection, error);
    if (begin_result != Ok) return begin_result;
    SessionMuxTransferGuard transfer_guard(this);
    try {
        std::scoped_lock direction_lock(read_mutex_);
        const auto result = connection->mux_read(destination, timeout_ms);
        if (!result) return Timeout;
        if (*result > destination.size()) {
            error = "Native USB mux read returned more bytes than its buffer capacity";
            return IoError;
        }
        out_size = static_cast<std::uint32_t>(*result);
        return Ok;
    } catch (...) {
        error = exception_message("Native USB mux read failed");
        return IoError;
    }
}

std::int32_t SessionMuxBridge::write(std::span<const std::uint8_t> source,
    std::uint32_t timeout_ms, std::string& error) noexcept {
    error.clear();
    if (source.size() > MaxPacketSize || timeout_ms > MaxTimeoutMs) {
        error = "Native USB mux write requires size 0..65536 and timeout 0..1000 ms";
        return InvalidArgument;
    }

    std::shared_ptr<SessionMuxConnection> connection;
    const auto begin_result = begin_transfer(connection, error);
    if (begin_result != Ok) return begin_result;
    SessionMuxTransferGuard transfer_guard(this);
    try {
        std::scoped_lock direction_lock(write_mutex_);
        connection->mux_write(source, timeout_ms);
        return Ok;
    } catch (...) {
        error = exception_message("Native USB mux write failed");
        return IoError;
    }
}

std::int32_t SessionMuxBridge::close(std::string& error) noexcept {
    error.clear();
    std::shared_ptr<SessionMuxConnection> connection;
    {
        std::unique_lock lock(state_mutex_);
        state_changed_.wait(lock, [this] {
            return !transitioning_ || !accepting_calls_;
        });
        if (!accepting_calls_ || !connection_) {
            error = "Native USB mux access is unavailable for this capture session";
            return Unavailable;
        }
        if (!mux_open_) return Ok;
        transitioning_ = true;
        state_changed_.wait(lock, [this] { return active_transfers_ == 0; });
        connection = connection_;
    }

    try {
        connection->mux_close();
        finish_transition(false);
        return Ok;
    } catch (...) {
        error = exception_message("Native USB mux close failed");
        finish_transition(true);
        return IoError;
    }
}

void SessionMuxBridge::shutdown(std::string& error) noexcept {
    error.clear();
    std::shared_ptr<SessionMuxConnection> connection;
    bool close_mux{};
    try {
        {
            std::unique_lock lock(state_mutex_);
            accepting_calls_ = false;
            state_changed_.notify_all();
            state_changed_.wait(lock, [this] {
                return !transitioning_ && active_transfers_ == 0;
            });
            transitioning_ = true;
            connection = connection_;
            close_mux = mux_open_;
        }

        if (connection && close_mux) {
            try {
                connection->mux_close();
            } catch (...) {
                error = exception_message("Native USB mux close failed during capture teardown");
            }
        }

        {
            std::scoped_lock lock(state_mutex_);
            mux_open_ = false;
            connection_.reset();
            transitioning_ = false;
            state_changed_.notify_all();
        }
    } catch (...) {
        error = exception_message("Could not drain native USB mux calls during capture teardown");
        try {
            std::scoped_lock lock(state_mutex_);
            accepting_calls_ = false;
            mux_open_ = false;
            connection_.reset();
            transitioning_ = false;
            state_changed_.notify_all();
        } catch (...) {
        }
    }
}

} // namespace iPhoneMirror::capture
