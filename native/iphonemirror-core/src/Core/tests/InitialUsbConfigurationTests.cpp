#include "Transport/InitialUsbConfiguration.h"
#include <iostream>
#include <optional>
#include <stdexcept>
#include <vector>

struct Storage {
    std::optional<std::uint32_t> value;
    std::vector<std::optional<std::uint32_t>> writes;
    std::optional<std::uint32_t> read() { return value; }
    void write(std::optional<std::uint32_t> next) { writes.push_back(next); value = next; }
};

int main() {
    using iPhoneMirror::transport::detail::InitialUsbConfiguration;
    for (const auto previous : {std::optional<std::uint32_t>{}, std::optional<std::uint32_t>{3}}) {
        Storage store{previous};
        unsigned kernel_pipe_configuration{}, live_configuration{};
        {
            InitialUsbConfiguration override(store, 5);
            if (store.value != 5) return 1;
            // The WDM START_DEVICE path selects the requested configuration
            // and builds its pipes before any user-mode capture open.
            live_configuration = kernel_pipe_configuration = *store.value;
            override.restore();
            if (store.value != previous || live_configuration != 5 || kernel_pipe_configuration != 5) return 1;
        }
        if (store.writes.size() != 2 || store.writes[0] != 5 || store.writes[1] != previous) return 1;
        try {
            InitialUsbConfiguration override(store, 5);
            throw std::runtime_error("device disappeared during reenumeration");
        } catch (const std::runtime_error&) {}
        if (store.value != previous) return 1;
    }
    Storage store{3};
    try { InitialUsbConfiguration invalid(store, 0); return 1; }
    catch (const std::invalid_argument&) {}
    if (!store.writes.empty() || store.value != 3) return 1;
    std::cout << "Initial WDM selection precedes device start; future policy is restored on every exit\n";
    return 0;
}
