#pragma once

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <vector>

namespace vlg {
namespace detail {
class SomeIpEndpoint;
}

inline constexpr std::size_t max_someip_payload = 1024;

// One endpoint per process. The owner serializes control calls and calls start()
// once; stop() is idempotent and joins the dispatch thread before returning.
// Set VSOMEIP_CONFIGURATION to the selected JSON file before calling start().
class SomeIpProvider {
public:
    SomeIpProvider();
    ~SomeIpProvider();
    void start();
    bool wait_ready(std::chrono::milliseconds timeout);
    // A notification, not a delivery receipt. Identical payloads are intentional.
    void publish(const std::vector<std::uint8_t>& bytes);
    void stop();

private:
    std::unique_ptr<detail::SomeIpEndpoint> endpoint_;
};

class SomeIpReceiver {
public:
    using Handler = std::function<void(const std::vector<std::uint8_t>&)>;

    SomeIpReceiver();
    ~SomeIpReceiver();
    // Runs on a vSomeIP dispatcher. Do not block, retain references to bytes,
    // or call stop() here. A thrown exception is rethrown by wait_ready/stop.
    void start(Handler handler);
    bool wait_ready(std::chrono::milliseconds timeout);
    void stop();

private:
    std::unique_ptr<detail::SomeIpEndpoint> endpoint_;
};
} // namespace vlg
