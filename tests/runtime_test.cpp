#include <vlg/gateway_runtime.hpp>
#include <condition_variable>
#include <thread>
#include <vector>
#include <stdexcept>

using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)

class Source final : public IIngress {
public:
    void start(PacketHandler handler) override { cb = std::move(handler); }
    void check_health() const override {}
    void send(unsigned sequence) {
        const auto at = mono_ns();
        auto body = encode({{1,sequence,at,1.,2.},Stage::stationary});
        cb({1,1,at,{body.begin(),body.end()}});
    }
    void stop() override {
        ++stops;
        // Real transports can deliver a callback that had already been queued
        // when stop began. The owner must close admission before joining.
        send(9999);
    }
    unsigned stops{0};
    PacketHandler cb;
};

class Ledger final : public IEgress, public IAuditSink {
public:
    std::vector<unsigned> admitted, finalized;
    std::size_t published{0};
    std::mutex mutex;
    std::condition_variable cv;
    void receive(const RoutedFrame& f, Decision d) override {
        if (d == Decision::accepted) admitted.push_back(f.origin.sequence);
    }
    void outcome(const RoutedFrame& f, FrameOutcome, std::uint64_t) override {
        finalized.push_back(f.origin.sequence);
    }
    bool publish_frame(const RoutedFrame&) override {
        std::lock_guard<std::mutex> lock(mutex);
        ++published;
        cv.notify_one();
        return true;
    }
    void publish_health(const HealthSnapshot&) override {}
    std::size_t matched_fix_readers(std::uint32_t) const override { return 1; }
    std::size_t matched_health_readers(std::uint32_t) const override { return 1; }
};
int main() {
    Source in;
    Ledger s;
    GatewayRuntime runtime(in, s, s, 10'000'000'000ULL, true);
    runtime.start();
    std::thread producer([&] { for (unsigned i=0;i<128;++i) in.send(i); });
    producer.join();
    {
        std::unique_lock<std::mutex> lock(s.mutex);
        CHECK(s.cv.wait_for(lock, std::chrono::seconds(2), [&] { return s.published > 0; }));
    }
    runtime.check();
    runtime.stop(); runtime.stop();
    CHECK(in.stops == 1);
    CHECK(s.admitted.size() == 128 && s.admitted == s.finalized);
    bool refused = false;
    try { runtime.start(); } catch (const std::logic_error&) { refused = true; }
    CHECK(refused);
}
