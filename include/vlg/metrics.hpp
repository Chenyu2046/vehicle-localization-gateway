#pragma once
#include <vlg/route_config.hpp>
#include <vlg/transport_iface.hpp>
#include <algorithm>
#include <array>
#include <atomic>
#include <charconv>
#include <vector>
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
    enum class Field { plain, active, first_bucket, bucket, seconds_sum, count };
    struct Series {std::string prefix;const Count* value;Field field;};
    inline static constexpr std::string_view metadata_=
        "# TYPE vlg_received_total counter\n# TYPE vlg_forwarded_total counter\n"
        "# TYPE vlg_rejected_total counter\n# TYPE vlg_outcome_total counter\n"
        "# TYPE vlg_failover_total counter\n# TYPE vlg_audit_dropped_total counter\n"
        "# TYPE vlg_active_source gauge\n# TYPE vlg_sample_age_seconds histogram\n"
        "vlg_audit_dropped_total ";
    static void integer(std::string& out,std::uint64_t n) {
        char b[24];auto r=std::to_chars(b,b+sizeof(b),n);out.append(b,r.ptr);
    }
    void build_series() {
        reserve_=metadata_.size()+24;
        auto add=[&](std::string prefix,const Count* value,Field kind=Field::plain){
            reserve_+=prefix.size()+24;series_.push_back({std::move(prefix),value,kind});
        };
        for(const auto& p:routes_) {
            const auto& r=*p.second;const auto route="route=\""+std::to_string(p.first)+"\"";
            for(const auto& kv:r.sources){
                const auto src=route+",source=\""+std::to_string(kv.first)+"\"";const auto& s=kv.second;
                add("vlg_received_total{"+src+"} ",&s.received);
                add("vlg_forwarded_total{"+src+"} ",&s.forwarded);
                for(unsigned i=0;i<s.rejected.size();++i)
                    add("vlg_rejected_total{"+src+",reason=\""+to_string(static_cast<Decision>(i+1))+"\"} ",&s.rejected[i]);
            }
            for(unsigned i=0;i<r.outcomes.size();++i)
                add("vlg_outcome_total{"+route+",outcome=\""+to_string(static_cast<FrameOutcome>(i+1))+"\"} ",&r.outcomes[i]);
            for(unsigned i=0;i<r.failovers.size();++i)
                add("vlg_failover_total{"+route+",reason=\""+handovers_[i]+"\"} ",&r.failovers[i]);
            add("vlg_active_source{"+route+"} ",&r.health,Field::active);
            for(unsigned i=0;i<r.histogram.size();++i)
                add("vlg_sample_age_seconds_bucket{"+route+",le=\""+labels_[i]+"\"} ",&r.histogram[i],i?Field::bucket:Field::first_bucket);
            add("vlg_sample_age_seconds_sum{"+route+"} ",&r.sum_ns,Field::seconds_sum);
            add("vlg_sample_age_seconds_count{"+route+"} ",nullptr,Field::count);
        }
    }
public:
    explicit MetricsRegistry(const RouteTable& t){
        for(const auto& cfg:t.routes){
            auto r=std::make_unique<Route>();for(const auto& s:cfg.sources)r->sources.try_emplace(s.source_id);
            routes_.emplace(cfg.route_id,std::move(r));
        }
        build_series();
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
        // Prefixes and atomic addresses are immutable after construction.
        // Snapshot the disjoint buckets once; use the same cumulative value
        // for +Inf and _count even while updates continue during this scrape.
        std::string out;out.reserve(reserve_);out.append(metadata_);
        integer(out,dropped);out.push_back('\n');std::uint64_t cumulative=0;
        for(const auto& s:series_) {
            out.append(s.prefix);const auto value=s.value?val(*s.value):0;
            switch(s.field) {
            case Field::plain:integer(out,value);break;
            case Field::active:integer(out,value>>16);break;
            case Field::first_bucket:cumulative=value;integer(out,cumulative);break;
            case Field::bucket:cumulative+=value;integer(out,cumulative);break;
            case Field::seconds_sum:{
                integer(out,value/1000000000);out.push_back('.');
                char buf[10];auto r=std::to_chars(buf,buf+sizeof(buf),value%1000000000);
                out.append(9-static_cast<std::size_t>(r.ptr-buf),'0');out.append(buf,r.ptr);break;
            }
            case Field::count:integer(out,cumulative);break;
            }
            out.push_back('\n');
        }
        return out;
    }
private:
    std::map<std::uint32_t,std::unique_ptr<Route>> routes_;
    std::vector<Series> series_;
    std::size_t reserve_{0};
};
} // namespace vlg
