#include <vlg/gateway_engine.hpp>
#include <vector>
#include <stdexcept>
#include <string>
using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
struct Sink : IEgress, IAuditSink {
    std::vector<Decision> received;
    std::vector<FrameOutcome> outcomes;
    std::vector<RoutedFrame> frames;
    std::vector<std::string> health;
    bool ok = true;
    bool publish_frame(const RoutedFrame& f) override { frames.push_back(f); return ok; }
    void publish_health(const HealthSnapshot& h) override { health.push_back(h.state); }
    std::size_t matched_fix_readers(std::uint32_t) const override { return 0; }
    std::size_t matched_health_readers(std::uint32_t) const override { return 0; }
    void receive(const RoutedFrame&, Decision d) override { received.push_back(d); }
    void outcome(const RoutedFrame&, FrameOutcome o, std::uint64_t) override { outcomes.push_back(o); }
};
Frame fix(unsigned seq, unsigned captured) { return {{3,seq,captured,10,20}, Stage::stationary}; }
int main() {
    Sink s;
    GatewayEngine engine(s, s, 10);
    engine.step(1);
    engine.accept(fix(1,1), 2, 3);
    engine.accept(fix(2,2), 3, 4);
    engine.step(5);
    CHECK(s.frames.size() == 1 && s.frames[0].origin.sequence == 2);
    CHECK(s.frames[0].arrival_ns == 3 && s.frames[0].decision_ns == 4);
    CHECK(s.frames[0].output_sequence == 1 && s.frames[0].captured_ns == 2);
    engine.accept(fix(3,12), 12, 12);
    engine.step(12); // previous output expired on this same tick
    CHECK((s.health == std::vector<std::string>{"waiting","valid"}));
    engine.accept(fix(4,13), 13, 13);
    engine.step(23); // exactly TTL in queue: reject, not another publish
    CHECK(s.health.back() == "stale");
    s.ok = false;
    engine.accept(fix(5,24), 24, 24);
    engine.step(24);
    CHECK(s.health.back() == "stale");
    engine.accept(fix(6,25), 25, 25);
    engine.drain(26);
    engine.drain(27);
    engine.accept(fix(7,28), 28, 28);
    CHECK(!engine.pending());
    CHECK((s.outcomes == std::vector<FrameOutcome>{FrameOutcome::superseded,
        FrameOutcome::forwarded,FrameOutcome::forwarded,FrameOutcome::expired_in_queue,
        FrameOutcome::publish_failed,FrameOutcome::shutdown_discarded}));
    CHECK(s.received.size() == s.outcomes.size());
}
