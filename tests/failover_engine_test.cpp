#include <vlg/gateway_engine.hpp>
#include <algorithm>
#include <stdexcept>
#include <tuple>
using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
using Key=std::tuple<std::uint32_t,std::uint64_t,std::uint64_t>;
constexpr std::uint64_t ms=1000000;
struct Sink : IEgress, IAuditSink {
    std::multiset<Key> accepted,finished;
    std::vector<RoutedFrame> out;
    std::vector<HealthSnapshot> health;
    std::vector<FrameOutcome> outcomes;
    bool publish_frame(const RoutedFrame& f) override {out.push_back(f);return true;}
    void publish_health(const HealthSnapshot& s) override {health.push_back(s);}
    std::size_t matched_fix_readers(std::uint32_t) const override {return 0;}
    std::size_t matched_health_readers(std::uint32_t) const override {return 0;}
    static Key key(const RoutedFrame& f){return {f.origin.source_id,f.origin.epoch,f.origin.sequence};}
    void receive(const RoutedFrame& f,Decision d) override {if(d==Decision::accepted)accepted.insert(key(f));}
    void outcome(const RoutedFrame& f,FrameOutcome o,std::uint64_t) override {
        finished.insert(key(f));outcomes.push_back(o);
    }
};
int main() {
    for(auto mode:{ScheduleMode::shared_fifo,ScheduleMode::per_route_isolated}) {
        Sink s;
        RouteTable t; t.mode=mode; auto& r=t.routes.front(); r.failover.enabled=true;
        auto backup=r.sources.front(); backup.primary=false; backup.source_id=2; r.sources.push_back(backup);
        GatewayEngine engine(s,s,t);
        auto admit=[&](unsigned src,unsigned epoch,unsigned seq,unsigned cap,unsigned at) {
            engine.accept(1,src,{{epoch,seq,cap*ms,30.,104.},Stage::failover},at*ms,at*ms);
        };
        engine.step(0); admit(1,8,100,0,0); engine.step(0);
        admit(2,1,0,100,100); // healthy standby; not an output
        CHECK(s.outcomes.back()==FrameOutcome::standby_discarded);
        admit(1,8,101,110,110); // old primary left pending
        admit(2,1,1,270,270); engine.step(310*ms); // silence, queued primary at TTL
        CHECK(s.out.size()==1 && s.health.back().active_source_id==2);
        CHECK(std::count(s.outcomes.begin(),s.outcomes.end(),FrameOutcome::expired_in_queue)==1);
        admit(2,1,2,311,311); engine.step(311*ms);
        CHECK(s.out.back().origin.epoch==1 && s.health.back().state=="degraded_backup");
        FreshnessGate use(200*ms);
        for(const auto& f:s.out) CHECK(use.observe(output_sample(f),f.decision_ns)==Decision::accepted);
        admit(1,8,102,480,480); engine.step(480*ms); // primary recovery, hold backup
        engine.step(511*ms); // backup now stale before hold; emergency failback
        CHECK(s.health.back().active_source_id==1 && s.health.back().reason=="backup_failed");
        admit(1,8,103,514,514);engine.step(514*ms); CHECK(s.out.back().origin.source_id==1);
        engine.step(714*ms); CHECK(s.health.back().state=="stale"&&s.health.back().active_source_id==0);
        engine.drain(800*ms); CHECK(s.accepted==s.finished);
    }
    // Normal switchback with a lower source-capture timestamp: suppress the
    // first candidate and preserve the timestamps of the next usable fix.
    Sink s; RouteTable t; auto& r=t.routes[0]; r.failover.enabled=true;
    r.failover.backup_min_hold_ms=0; r.failover.recover_window_ms=0; r.failover.recover_min_frames=1;
    auto e=r.sources[0]; e.source_id=2; e.primary=false; r.sources.push_back(e);
    GatewayEngine g(s,s,t);
    g.accept(1,2,{{8,7,100*ms,0.,0.},Stage::failover},100*ms,100*ms);
    g.step(100*ms);
    g.accept(1,1,{{8,7,95*ms,0.,0.},Stage::failover},101*ms,101*ms);
    g.step(101*ms);
    CHECK(s.out.size()==1 && s.outcomes.back()==FrameOutcome::standby_discarded);
    g.accept(1,1,{{8,8,110*ms,0.,0.},Stage::failover},111*ms,111*ms);
    g.step(111*ms);
    CHECK(s.out.size()==2 && s.out[1].captured_ns==110*ms && s.out[1].output_sequence==2);
    CHECK(s.accepted==s.finished);
}
