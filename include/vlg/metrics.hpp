#pragma once
#include <vlg/route_config.hpp>
#include <vlg/transport_iface.hpp>
#include <algorithm>
#include <array>
#include <atomic>
#include <iomanip>
#include <locale>
#include <map>
#include <memory>
#include <sstream>
#include <string_view>

namespace vlg {
// All dimensions are fixed at configuration time. Producers update existing
// atomics only; neither HTTP rendering nor the data path takes the other's lock.
class MetricsRegistry {
    using Count=std::atomic<std::uint64_t>;
    static constexpr std::array<std::uint64_t,8> bounds_{1000000,5000000,10000000,25000000,50000000,100000000,200000000,500000000};
    static constexpr std::array<const char*,9> labels_{"0.001","0.005","0.01","0.025","0.05","0.1","0.2","0.5","+Inf"};
    static constexpr std::array<const char*,5> states_{"waiting","valid","degraded_backup","stale","unverified"};
    static constexpr std::array<const char*,11> reasons_{"init","primary_ok","primary_stale","primary_recovered","backup_failed","primary_unavailable","both_stale","source_stale","primary_recovering","position_inconsistent","passthrough"};
    static constexpr std::array<const char*,5> handovers_{"primary_stale","primary_recovered","backup_failed","primary_unavailable","other"};
    template<std::size_t N> static unsigned index(const std::array<const char*,N>& a,std::string_view s,unsigned fallback){
        auto i=std::find(a.begin(),a.end(),s);return i==a.end()?fallback:static_cast<unsigned>(i-a.begin());
    }
    struct Source {Count received{0},forwarded{0};std::array<Count,5> rejected{};};
    struct Route {
        std::map<std::uint32_t,Source> sources;
        std::array<Count,7> outcomes{};
        std::array<Count,5> failovers{};
        std::array<Count,9> histogram{};Count sum_ns{0},health{0};
    };
    const Route* get(std::uint32_t id) const noexcept{
        auto i=routes_.find(id);return i==routes_.end()?nullptr:i->second.get();
    }
    Route* get(std::uint32_t id) noexcept{return const_cast<Route*>(static_cast<const MetricsRegistry&>(*this).get(id));}
    static std::uint64_t val(const Count& c)noexcept{return c.load(std::memory_order_relaxed);}
    static void incr(Count& c,std::uint64_t n=1)noexcept{c.fetch_add(n,std::memory_order_relaxed);}
public:
    explicit MetricsRegistry(const RouteTable& t){
        for(const auto& cfg:t.routes){
            auto r=std::make_unique<Route>();for(const auto& s:cfg.sources)r->sources.try_emplace(s.source_id);
            routes_.emplace(cfg.route_id,std::move(r));
        }
    }
    void receive(const RoutedFrame& f,Decision d) noexcept{
        auto* r=get(f.route_id);if(!r)return;
        auto it=r->sources.find(f.origin.source_id);if(it==r->sources.end())return;
        auto& s=it->second;incr(s.received);
        unsigned n=static_cast<unsigned>(d);if(n>=1&&n<=s.rejected.size())incr(s.rejected[n-1]);
    }
    void outcome(const RoutedFrame& f,FrameOutcome o,std::uint64_t now)noexcept{
        auto* r=get(f.route_id);if(!r)return;
        auto it=r->sources.find(f.origin.source_id);if(it==r->sources.end())return;
        if(o!=FrameOutcome::forwarded){unsigned i=static_cast<unsigned>(o);if(i>=1&&i<=r->outcomes.size())incr(r->outcomes[i-1]);return;}
        incr(it->second.forwarded);
        auto ns=now>=f.captured_ns?now-f.captured_ns:0;
        const auto bin=std::lower_bound(bounds_.begin(),bounds_.end(),ns)-bounds_.begin();
        incr(r->histogram[static_cast<std::size_t>(bin)]);incr(r->sum_ns,ns);
    }
    void transition(std::uint32_t id,std::uint32_t from,std::uint32_t to,std::string_view reason)noexcept{
        // Startup and loss of all sources are health transitions, not a handover between sources.
        if(!from || !to || from==to)return;
        if(auto* r=get(id))incr(r->failovers[index(handovers_,reason,4)]);
    }
    void health(const HealthSnapshot& h)noexcept{
        auto* r=get(h.route_id);if(!r)return;
        auto state=index(states_,h.state,4),why=index(reasons_,h.reason,reasons_.size());
        // One atomic word prevents mixed state/source/reason on a single /healthz record.
        r->health.store(std::uint64_t(h.active_source_id)<<16 | std::uint64_t(why)<<8 | state,std::memory_order_relaxed);
    }
    std::string health_json() const {
        std::ostringstream out;out.imbue(std::locale::classic());out<<"{\"routes\":[";bool first=true;
        for(const auto& pair:routes_){
            auto h=val(pair.second->health);auto why=(h>>8)&255;
            if(!first)out<<',';
            first=false;
            out<<"{\"route\":"<<pair.first<<",\"state\":\""<<states_[h&255]<<"\",\"active_source\":"<<(h>>16)
               <<",\"reason\":\""<<(why<reasons_.size()?reasons_[why]:"other")<<"\"}";
        }
        out<<"]}\n";return out.str();
    }
    std::string prometheus(std::uint64_t dropped=0)const{
        std::ostringstream out;out.imbue(std::locale::classic());
        for(const char* name:{"received_total","forwarded_total","rejected_total","outcome_total","failover_total","audit_dropped_total"})
            out<<"# TYPE vlg_"<<name<<" counter\n";
        out<<"# TYPE vlg_active_source gauge\n# TYPE vlg_sample_age_seconds histogram\n";
        out<<"vlg_audit_dropped_total "<<dropped<<'\n';
        for(const auto& p:routes_){
            const auto& r=*p.second;const auto route="route=\""+std::to_string(p.first)+"\"";
            for(const auto& kv:r.sources){
                const auto src=route+",source=\""+std::to_string(kv.first)+"\"";const auto& s=kv.second;
                out<<"vlg_received_total{"<<src<<"} "<<val(s.received)<<'\n';
                out<<"vlg_forwarded_total{"<<src<<"} "<<val(s.forwarded)<<'\n';
                for(unsigned i=0;i<s.rejected.size();++i)
                    out<<"vlg_rejected_total{"<<src<<",reason=\""<<to_string(static_cast<Decision>(i+1))<<"\"} "<<val(s.rejected[i])<<'\n';
            }
            for(unsigned i=0;i<r.outcomes.size();++i)
                out<<"vlg_outcome_total{"<<route<<",outcome=\""<<to_string(static_cast<FrameOutcome>(i+1))<<"\"} "<<val(r.outcomes[i])<<'\n';
            for(unsigned i=0;i<r.failovers.size();++i)
                out<<"vlg_failover_total{"<<route<<",reason=\""<<handovers_[i]<<"\"} "<<val(r.failovers[i])<<'\n';
            out<<"vlg_active_source{"<<route<<"} "<<(val(r.health)>>16)<<'\n';
            std::uint64_t cumulative=0;
            for(unsigned i=0;i<r.histogram.size();++i){
                cumulative+=val(r.histogram[i]);
                out<<"vlg_sample_age_seconds_bucket{"<<route<<",le=\""<<labels_[i]<<"\"} "<<cumulative<<'\n';
            }
            const auto sum=val(r.sum_ns);
            out<<"vlg_sample_age_seconds_sum{"<<route<<"} "<<sum/1000000000<<'.'<<std::setw(9)<<std::setfill('0')<<sum%1000000000<<'\n';
            out<<"vlg_sample_age_seconds_count{"<<route<<"} "<<cumulative<<'\n';
        }
        return out.str();
    }
private:std::map<std::uint32_t,std::unique_ptr<Route>> routes_;
};
} // namespace vlg
