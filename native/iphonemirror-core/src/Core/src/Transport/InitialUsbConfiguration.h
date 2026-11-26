#pragma once
#include <cstdint>
#include <optional>
#include <stdexcept>

namespace iPhoneMirror::transport::detail {

// Storage has read() -> optional<uint32_t> and write(optional<uint32_t>).
// Keep the override through device removal/arrival; restore only the future
// startup policy, without selecting a second configuration on the live device.
template<class Storage> class InitialUsbConfiguration final {
public:
    InitialUsbConfiguration(Storage& storage, std::uint32_t desired)
        : storage_(storage), previous_(storage.read()) {
        if (desired == 0 || desired > 255) throw std::invalid_argument("invalid initial USB configuration");
        try { storage_.write(desired); active_ = true; }
        catch (...) { try { storage_.write(previous_); } catch (...) {} throw; }
    }
    ~InitialUsbConfiguration() { try { restore(); } catch (...) {} }
    InitialUsbConfiguration(const InitialUsbConfiguration&) = delete;
    InitialUsbConfiguration& operator=(const InitialUsbConfiguration&) = delete;
    void restore() {
        if (active_) { storage_.write(previous_); active_ = false; }
    }
private:
    Storage& storage_;
    std::optional<std::uint32_t> previous_;
    bool active_{};
};
} // namespace iPhoneMirror::transport::detail
