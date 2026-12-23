#pragma once
#include <vlg/metrics.hpp>
#include <atomic>
#include <chrono>
#include <functional>
#include <thread>
namespace vlg_app {
class MetricsServer {
public:
    using Clock=std::chrono::steady_clock;
    explicit MetricsServer(const vlg::MetricsRegistry& metrics,std::function<std::uint64_t()> dropped)
        :metrics_(metrics),dropped_(std::move(dropped)){}
    ~MetricsServer(){stop();}
    MetricsServer(const MetricsServer&)=delete;
    void start(std::uint16_t port); // 0 requests a test-only ephemeral port
    void stop() noexcept;
    std::uint16_t port() const noexcept{return port_;}
private:
    int wait_io(int fd,short events,Clock::time_point until) const noexcept;
    void serve() noexcept;
    void request(int fd);
    const vlg::MetricsRegistry& metrics_;std::function<std::uint64_t()> dropped_;
    int listener_{-1},wakeup_{-1};std::uint16_t port_{0};
    std::atomic<bool> stopping_{false};std::thread thread_;
};
} // namespace vlg_app
