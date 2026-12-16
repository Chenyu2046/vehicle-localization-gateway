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
    // Sends a bounded series of reserved notifications and waits for the
    // receiver to echo one. Call before publishing the first sample.
    bool wait_ready(std::chrono::milliseconds timeout);
    void check_health() const;
    // A notification, not a delivery receipt. Identical payloads are intentional.
    // Reserved: 16 bytes beginning 00 56 4c 47 52 44 59 01 (readiness probe).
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
    // or call stop() here. Poll check_health() to surface dispatch failures
    // during long-running use; provider disconnects are not failures.
    void start(Handler handler);
    bool wait_ready(std::chrono::milliseconds timeout);
    void check_health() const;
    void stop();

private:
    std::unique_ptr<detail::SomeIpEndpoint> endpoint_;
};
} // namespace vlg
