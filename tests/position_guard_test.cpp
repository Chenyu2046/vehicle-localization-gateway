#include <vlg/gateway_engine.hpp>
#include <stdexcept>
using namespace vlg;
#define CHECK(x) do{if(!(x))throw std::runtime_error(#x);}while(false)
struct Out:IEgress,IAuditSink{
    std::vector<RoutedFrame> outputs;std::vector<FrameOutcome> outcomes;HealthSnapshot health{};
    bool publish_frame(const RoutedFrame& f)override{outputs.push_back(f);return true;}
    void publish_health(const HealthSnapshot& h)override{health=h;}
    std::size_t matched_fix_readers(std::uint32_t) const override{return 0;}
    std::size_t matched_health_readers(std::uint32_t) const override{return 0;}
    void receive(const RoutedFrame&,Decision)override{}
    void outcome(const RoutedFrame&,FrameOutcome o,std::uint64_t)override{outcomes.push_back(o);}
};
int main(){
    CHECK(separation_m(0.,179.9999,0.,-179.9999)<23.); // dateline is not a 360-degree jump
    CHECK(separation_m(0.,0.,0.,0.)==0.);
    for(bool enabled:{false,true}){
        RouteTable t;auto& r=t.routes.front();r.failover.enabled=true;r.failover.position_check_enabled=enabled;
        auto backup=r.sources.front();backup.source_id=2;backup.primary=false;r.sources.push_back(backup);
        Out o;GatewayEngine e(o,o,t);
        auto sample=[&](unsigned src,unsigned seq,unsigned ms,double lat){
            std::uint64_t at=std::uint64_t(ms)*1000000;
            e.accept(1,src,{{1,seq,at,lat,0.},Stage::failover},at,at);e.step(at);
        };
        sample(1,0,10,0.);sample(2,0,180,.0045);sample(2,1,211,.0045); // ~500 m, only ~0.2 s has elapsed
        if(enabled){
            CHECK(o.outputs.size()==1 && o.outcomes.back()==FrameOutcome::position_inconsistent);
            CHECK(o.health.state=="stale" && o.health.reason=="position_inconsistent");
            sample(2,2,220,.00002); // plausible next acquisition; retain original timestamp/coordinates
            CHECK(o.outputs.size()==2&&o.outputs.back().output_sequence==2&&o.outputs.back().captured_ns==220000000);
            CHECK(o.health.state=="degraded_backup");
        }else{CHECK(o.outputs.size()==2 && o.outcomes.back()==FrameOutcome::forwarded);}
    }
}
