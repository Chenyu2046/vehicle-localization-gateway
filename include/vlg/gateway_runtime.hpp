#pragma once
#include <vlg/gateway_engine.hpp>
#include <atomic>
#include <condition_variable>
#include <exception>
#include <mutex>
#include <thread>

namespace vlg {
class GatewayRuntime {
public:
    GatewayRuntime(IIngress& ingress, IEgress& e, IAuditSink& a, std::uint64_t ttl, bool gated)
        : engine_(e, a, ttl, gated), ingress_(ingress) {}
    GatewayRuntime(IIngress& in, IEgress& e, IAuditSink& a, const RouteTable& t, bool gated=true)
        : engine_(e,a,t,gated), ingress_(in), tick_(t.tick_ms) {}
    ~GatewayRuntime() {
        try { stop(); } catch (...) { /* explicit stop reports errors */ }
    }
    void start() {
        if (started_ || stopped_) throw std::logic_error("gateway runtime is single-use");
        started_ = true;
        engine_.step(mono_ns()); // publish retained waiting state before enabling callbacks
        ingress_.start([this](const IngressPacket& packet) {
            const auto& bytes = packet.payload;
            if (stopping_.load() || bytes.empty() || bytes.size() > 192) return;
            auto f = decode({reinterpret_cast<const char*>(bytes.data()), bytes.size()});
            if (!f) return;
            std::lock_guard<std::mutex> g(mu_);
            if (!stopping_.load()) {
                engine_.accept(packet.route_id, packet.source_id, *f, packet.arrival_ns, mono_ns());
                cv_.notify_one();
            }
        });
        scheduler_ = std::thread([this] {
            try {
                std::unique_lock<std::mutex> lock(mu_);
                while (!stopping_.load()) {
                    cv_.wait_for(lock, tick_, [this] { return stopping_.load() || engine_.pending(); });
                    if (!stopping_.load()) engine_.step(mono_ns());
                }
            } catch (...) {
                std::lock_guard<std::mutex> g(mu_);
                error_ = std::current_exception();
            }
        });
    }
    void check() {
        ingress_.check_health();
        std::lock_guard<std::mutex> g(mu_);
        if (error_) std::rethrow_exception(error_);
    }
    void stop() {
        if (!started_ || stopped_) return;
        stopping_.store(true);
        std::exception_ptr first;
        try { ingress_.stop(); } catch (...) { first = std::current_exception(); }
        try {
            std::lock_guard<std::mutex> g(mu_);
            engine_.drain(mono_ns());
        } catch (...) { if (!first) first = std::current_exception(); }
        cv_.notify_all();
        if (scheduler_.joinable()) scheduler_.join();
        stopped_ = true;
        if (first) std::rethrow_exception(first);
        if (error_) std::rethrow_exception(error_);
    }
private:
    GatewayEngine engine_;
    IIngress& ingress_;
    const std::chrono::milliseconds tick_{2};
    std::mutex mu_;
    std::condition_variable cv_;
    std::atomic<bool> stopping_{false};
    bool started_{false}, stopped_{false};
    std::thread scheduler_;
    std::exception_ptr error_;
};
} // namespace vlg
