#include <vlg/failover.hpp>
#include <string>
using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
constexpr std::uint64_t ms=1000000;
struct Harness {
    FailoverConfig cfg;
    FailoverArbiter a;
    Harness():a(11,22,200*ms,cfg) {}
    void p(unsigned t,unsigned epoch=8) { a.on_source_sample(11,{epoch,t,t*ms,1.,2.},t*ms); }
    void b(unsigned t,unsigned epoch=1) { a.on_source_sample(22,{epoch,t,t*ms,1.,2.},t*ms); }
    void tick(unsigned t) { a.on_tick(t*ms); }
};
int main() {
    Harness h; h.tick(0); CHECK(h.a.state()==ArbiterState::waiting);
    h.p(0); h.b(10); h.tick(199); CHECK(h.a.active()==11);
    h.a.on_replay(11,200*ms); CHECK(h.a.active()==22);
    CHECK(std::string(h.a.reason())=="primary_stale" && h.a.active_epoch()==1);
    h.tick(210); CHECK(h.a.state()==ArbiterState::no_valid_source);
    h.b(211); CHECK(h.a.active()==22); h.p(220); CHECK(h.a.state()==ArbiterState::recovering);
    h.p(240); h.p(260); h.a.on_replay(11,261*ms);
    CHECK(h.a.state()==ArbiterState::backup_active && h.a.recovery_samples()==0);
    h.p(280); h.tick(341); CHECK(h.a.recovery_samples()==0); // missing cadence
    for(unsigned t=360;t<=1200;t+=20) { h.b(t); h.p(t); CHECK(h.a.active()==22); }
    h.b(1220); h.p(1220); CHECK(h.a.active()==11); // four constraints satisfied
    Harness e; e.b(0); CHECK(e.a.active()==22); e.p(100); e.tick(200);
    CHECK(e.a.active()==11 && std::string(e.a.reason())=="backup_failed");
    Harness x; x.p(0); x.b(0,8); x.tick(200); CHECK(x.a.active()==0);
    x.p(300); CHECK(x.a.active()==11);
    Harness y; y.p(0); y.b(90); y.tick(200); CHECK(y.a.active()==22); // no more primary callbacks
    y.p(205); y.p(225); y.p(245,9); CHECK(y.a.recovery_samples()==1);
}
