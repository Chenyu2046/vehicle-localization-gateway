#include <vlg/gateway_engine.hpp>
#include <array>
#include <iostream>
#include <set>
#include <stdexcept>
#include <tuple>

namespace {
using namespace vlg;
using Key=std::tuple<unsigned,std::uint64_t,std::uint64_t>;
constexpr std::uint64_t ms=1000000,ttl=3*ms;
struct Ledger : IEgress, IAuditSink {
    std::set<Key> admitted,done;
    std::uint64_t now=0,watermark=0,capture=0;
    unsigned active=0,calls=0;
    static Key key(const RoutedFrame& f){return {f.origin.source_id,f.origin.epoch,f.origin.sequence};}
    static void require(bool value,const char* msg){if(!value)throw std::runtime_error(msg);}
    void transition(unsigned,unsigned from,unsigned to,const char*,std::uint64_t) override {
        require(active==from,"non-contiguous state transition");active=to;
    }
    void receive(const RoutedFrame& f,Decision d) override {
        if(d==Decision::accepted)require(admitted.insert(key(f)).second,"duplicate admission");
    }
    bool publish_frame(const RoutedFrame& f) override {
        require(f.origin.source_id==active,"retired source published");
        require(f.captured_ns<=now && now-f.captured_ns<ttl,"stale frame published");
        require(admitted.count(key(f)) && !done.count(key(f)),"unadmitted or settled publication");
        require(f.output_sequence>watermark && f.captured_ns>=capture,"delivery identity/time reversal");
        ++calls;
        if(calls%3==0)return false; // Ordinary egress rejection; must still settle exactly once.
        watermark=f.output_sequence;capture=f.captured_ns;return true;
    }
    void outcome(const RoutedFrame& f,FrameOutcome outcome,std::uint64_t) override {
        require(admitted.count(key(f)) && done.insert(key(f)).second,"extra/missing terminal origin");
        if(outcome==FrameOutcome::forwarded)require(watermark==f.output_sequence,"invented egress success");
    }
    void publish_health(const HealthSnapshot& h) override {
        if(h.state=="valid" || h.state=="degraded_backup")
            require(h.has_last_frame && h.active_source_id==active && h.last_frame.origin.source_id==active && now>=h.last_frame.captured_ns && now-h.last_frame.captured_ns<ttl,"unfounded health claim");
    }
    std::size_t matched_fix_readers(unsigned)const override{return 1;}
    std::size_t matched_health_readers(unsigned)const override{return 1;}
};
void run(const RouteTable& config,unsigned script) {
    Ledger l; GatewayEngine e(l,l,config);
    std::array<Sample,3> last{};
    std::array<unsigned,3> epochs{0,8,1},next{0,1,1};
    auto deliver=[&](unsigned source,Sample sample){
        e.accept(1,source,{sample,Stage::failover},l.now,l.now);
    };
    auto fresh=[&](unsigned source){
        last[source]={epochs[source],next[source]++,l.now,30.,104.};deliver(source,last[source]);
    };
    e.step(0);
    for(unsigned i=0;i<5;++i){
        unsigned op=script%7;script/=7;l.now+=ms;
        switch(op){
            case 0:fresh(1);break;                  // pending, not published immediately
            case 1:fresh(2);break;
            case 2:if(last[1].sequence)deliver(1,last[1]);break;
            case 3:++epochs[1];next[1]=1;fresh(1);break;
            case 4:e.step(l.now);break;
            case 5:l.now+=ttl;e.step(l.now);break;   // silence exceeding TTL
            case 6:fresh(2);fresh(1);e.step(l.now);break;
        }
    }
    e.drain(l.now);Ledger::require(l.admitted==l.done,"outstanding identity at shutdown");
}
}
int main(){
    constexpr unsigned schedules=7*7*7*7*7;
    for(auto mode:{ScheduleMode::shared_fifo,ScheduleMode::per_route_isolated}){
        RouteTable t;t.mode=mode;auto& r=t.routes[0];r.deadline_ms=3;
        r.failover.enabled=true;r.failover.recover_min_frames=2;r.failover.recover_window_ms=1;
        r.failover.recover_max_gap_ms=2;r.failover.backup_min_hold_ms=2;
        auto backup=r.sources[0];backup.source_id=2;backup.primary=false;r.sources.push_back(backup);
        for(unsigned code=0;code<schedules;++code){
            try{run(t,code);}catch(const std::exception& ex){
                std::cerr<<"schedule="<<code<<" policy="<<static_cast<int>(mode)<<" "<<ex.what()<<"\n";return 1;
            }
        }
    }
    std::cout<<"verified "<<2*schedules<<" bounded event schedules, not real-time performance samples\n";
}
