#include "app_support.hpp"
#include "ros2_egress.hpp"
#include <vlg/gateway_engine.hpp>
#include "someip_ingress.hpp"
#include <condition_variable>
#include <exception>
#include <thread>

namespace {
using namespace vlg;
using namespace vlg_app;
using namespace std::chrono_literals;

class CsvAudit final : public IAuditSink {
    void receive(const RoutedFrame& f, Decision d) override {
        log("receive", original_frame(f), to_string(d), f.decision_ns);
    }
    void outcome(const RoutedFrame& f, FrameOutcome o, std::uint64_t at) override {
        const bool sent = o == FrameOutcome::forwarded;
        log(sent ? "forward" : o == FrameOutcome::superseded ? "replace" : "drop",
            original_frame(f), sent ? "accepted" : to_string(o), at);
    }
};

class GatewayRuntime {
public:
    GatewayRuntime(IIngress& ingress, IEgress& e, IAuditSink& a, std::uint64_t ttl, bool gated)
        : engine_(e, a, ttl, gated), ingress_(ingress) {}
    ~GatewayRuntime() {
        try { stop(); } catch (...) { /* explicit stop reports errors */ }
    }
    void start() {
        engine_.step(mono_ns()); // publish retained waiting state before enabling callbacks
        ingress_.start([this](const IngressPacket& packet) {
            const auto& bytes = packet.payload;
            if (stopping_.load() || bytes.empty() || bytes.size() > 192) return;
            auto f = decode({reinterpret_cast<const char*>(bytes.data()), bytes.size()});
            if (!f) return;
            std::lock_guard<std::mutex> g(mu_);
            if (!stopping_.load()) {
                engine_.accept(*f, packet.arrival_ns, mono_ns());
                cv_.notify_one();
            }
        });
        scheduler_ = std::thread([this] {
            try {
                std::unique_lock<std::mutex> lock(mu_);
                while (!stopping_.load()) {
                    cv_.wait_for(lock, 2ms, [this] { return stopping_.load() || engine_.pending(); });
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
        if (stopped_) return;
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
    std::mutex mu_;
    std::condition_variable cv_;
    std::atomic<bool> stopping_{false};
    bool stopped_{false};
    std::thread scheduler_;
    std::exception_ptr error_;
};
}

int main(int argc, char** argv) try {
    const auto mode = env("VLG_MODE", "gate");
    if (mode != "gate" && mode != "passthrough") throw std::invalid_argument("invalid VLG_MODE");
    const auto ttl = amount("VLG_DEADLINE_MS","200",1,10000) * 1000000ULL;
    const auto readers = amount("VLG_EXPECT_READERS","1",0,16);
    const auto health_readers = amount("VLG_EXPECT_HEALTH_READERS","0",0,16);
    header();
    rclcpp::init(argc, argv, rclcpp::InitOptions{}, rclcpp::SignalHandlerOptions::None);
    signals();
    {
        auto node = std::make_shared<rclcpp::Node>("vlg_gateway");
        Ros2Egress egress(node);
        CsvAudit audit;
        SomeIpIngress ingress;
        GatewayRuntime runtime(ingress, egress, audit, ttl, mode == "gate");
        runtime.start();
        std::cerr << "VLG_GATEWAY_STARTED" << std::endl;
        bool matched = false;
        while (!exit_requested && rclcpp::ok()) {
            runtime.check();
            if (!matched && egress.matched_fix_readers(1) >= readers &&
                egress.matched_health_readers(1) >= health_readers) {
                matched = true;
                std::cerr << "VLG_DDS_MATCHED" << std::endl;
            }
            std::this_thread::sleep_for(2ms);
        }
        runtime.stop();
    }
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    if (rclcpp::ok()) rclcpp::shutdown();
    std::cerr << "gateway: " << e.what() << '\n';
    return 1;
}
