#pragma once
#include <vlg/config_json.hpp>
#include <cctype>
#include <fstream>
#include <set>
#include <tuple>

namespace vlg {
enum class ScheduleMode { shared_fifo, per_route_isolated };
enum class FixType { vlg1_string, vlg2_string, navsatfix };
struct EndpointConfig {
    std::uint32_t source_id{1};
    bool primary{true};
    std::uint16_t service{100}, instance{50}, event{40000}, eventgroup{10};
    std::uint8_t major{1};
    std::uint32_t minor{0};
};
struct FailoverConfig {
    bool enabled{false};
    std::uint32_t recover_min_frames{5}, recover_window_ms{300}, recover_max_gap_ms{60}, backup_min_hold_ms{1000};
    bool position_check_enabled{false};
    double max_speed_mps{60}, position_margin_m{25};
};
struct EgressConfig {
    std::string fix_topic{"/vlg/fix"}, health_topic{"/vlg/health"}, audit_topic{}, frame_id{"gnss_antenna"};
    FixType fix_type{FixType::vlg1_string};
};
struct RouteConfig {
    std::uint32_t route_id{1};
    std::string name{"gnss"};
    bool critical{true};
    std::uint32_t deadline_ms{200}, rate_limit_hz{0};
    std::vector<EndpointConfig> sources{EndpointConfig{}};
    FailoverConfig failover;
    EgressConfig egress;
};
struct RouteTable {
    std::uint64_t gateway_epoch{1};
    ScheduleMode mode{ScheduleMode::per_route_isolated};
    std::uint32_t tick_ms{2}, critical_burst_budget{4};
    std::vector<RouteConfig> routes{RouteConfig{}};
};
namespace route_detail {
using J=config_json::Value;
inline void keys(const J& x, std::initializer_list<const char*> allowed) {
    if (x.kind != J::object) throw std::invalid_argument("expected configuration object");
    for (const auto& kv:x.fields) {
        bool known=false; for (auto k:allowed) known|=(kv.first==k);
        if (!known) throw std::invalid_argument("unknown configuration field: "+kv.first);
    }
}
inline unsigned u(const J& j, const char* k, std::uint32_t lo, std::uint32_t hi) {
    return static_cast<unsigned>(j.field(k).uint(lo,hi));
}
inline unsigned opt(const J& j,const char* k,unsigned fallback,unsigned lo,unsigned hi) {
    return j.fields.count(k)?u(j,k,lo,hi):fallback;
}
inline bool identifier(const std::string& s, bool path) {
    if(s.empty() || s.size()>160 || (path && (s.front()!='/' || s.size()==1))) return false;
    bool first=true;
    for (std::size_t n=path?1:0;n<s.size();++n) {
        unsigned char c=s[n];
        if (path && c=='/') { if(first) return false; first=true; continue; }
        const bool alpha=(c>='a'&&c<='z')||(c>='A'&&c<='Z')||c=='_';
        if (!alpha && (first||c<'0'||c>'9')) return false;
        first=false;
    }
    return !first;
}
inline EndpointConfig endpoint(const J& s) {
    keys(s,{"source_id","role","someip"});
    EndpointConfig e;
    e.source_id=u(s,"source_id",1,UINT32_MAX);
    auto role=s.field("role").str();
    if(role!="primary" && role!="backup") throw std::invalid_argument("unknown source role");
    e.primary=role=="primary";
    const auto& j=s.field("someip");
    keys(j,{"service","instance","event","eventgroup","major","minor"});
    e.service=u(j,"service",1,0xfffe); e.instance=u(j,"instance",1,0xfffe);
    e.event=u(j,"event",0x8000,0xfffe); e.eventgroup=u(j,"eventgroup",1,0xfffe);
    e.major=u(j,"major",0,0xfe); e.minor=u(j,"minor",0,UINT32_MAX-1);
    return e;
}
}
inline RouteTable parse_routes(std::string_view text) {
    using namespace route_detail;
    const auto root=config_json::Parser(text).parse();
    keys(root,{"schema_version","gateway_epoch","scheduler","routes"});
    (void)u(root,"schema_version",1,1);
    RouteTable t; t.routes.clear();
    t.gateway_epoch=root.field("gateway_epoch").uint(1,UINT64_MAX);
    const auto& sh=root.field("scheduler");
    keys(sh,{"mode","tick_ms","critical_burst_budget"});
    auto mode=sh.field("mode").str();
    if(mode!="shared_fifo" && mode!="per_route_isolated") throw std::invalid_argument("unknown scheduler mode");
    t.mode=mode=="shared_fifo"?ScheduleMode::shared_fifo:ScheduleMode::per_route_isolated;
    t.tick_ms=u(sh,"tick_ms",1,1000); t.critical_burst_budget=u(sh,"critical_burst_budget",1,10000);
    std::set<std::uint32_t> ids;
    std::set<std::string> names,topics;
    std::set<std::tuple<unsigned,unsigned,unsigned>> bindings;
    auto add_topic=[&](const std::string& v) {
        if(!identifier(v,true) || !topics.insert(v).second) throw std::invalid_argument("invalid or reused topic: "+v);
    };
    const auto& routes=root.field("routes").elements();
    if(routes.empty()||routes.size()>128) throw std::invalid_argument("expected 1..128 routes");
    for(const auto& j:routes) {
        keys(j,{"route_id","name","priority","deadline_ms","rate_limit_hz","sources","failover","egress"});
        RouteConfig r; r.sources.clear();
        r.route_id=u(j,"route_id",1,UINT32_MAX); r.name=j.field("name").str();
        if(!identifier(r.name,false) || !ids.insert(r.route_id).second || !names.insert(r.name).second)
            throw std::invalid_argument("invalid or duplicate route: "+r.name);
        auto pr=j.field("priority").str();
        if(pr!="critical" && pr!="normal") throw std::invalid_argument("unknown route priority");
        r.critical=pr=="critical"; r.deadline_ms=u(j,"deadline_ms",1,10000);
        r.rate_limit_hz=u(j,"rate_limit_hz",0,1000000000);
        const auto& cfg=j.field("failover"); auto& f=r.failover;
        keys(cfg,{"enabled","recover_min_frames","recover_window_ms","recover_max_gap_ms","backup_min_hold_ms",
                  "position_check_enabled","max_speed_mps","position_margin_m"});
        f.enabled=cfg.field("enabled").flag();
        f.recover_min_frames=opt(cfg,"recover_min_frames",5,1,1000000);
        f.recover_window_ms=opt(cfg,"recover_window_ms",300,0,3600000);
        f.recover_max_gap_ms=opt(cfg,"recover_max_gap_ms",60,1,3600000);
        f.backup_min_hold_ms=opt(cfg,"backup_min_hold_ms",1000,0,3600000);
        if(cfg.fields.count("position_check_enabled")) f.position_check_enabled=cfg.field("position_check_enabled").flag();
        if(cfg.fields.count("max_speed_mps")) f.max_speed_mps=cfg.field("max_speed_mps").real(0,1e6);
        if(cfg.fields.count("position_margin_m")) f.position_margin_m=cfg.field("position_margin_m").real(0,1e9);
        unsigned primaries=0; std::set<unsigned> sources;
        for(const auto& x:j.field("sources").elements()) {
            auto e=endpoint(x);
            if(!sources.insert(e.source_id).second || !bindings.emplace(e.service,e.instance,e.event).second)
                throw std::invalid_argument("duplicate source or SOME/IP endpoint: "+r.name);
            primaries+=e.primary; r.sources.push_back(e);
        }
        if(primaries!=1 || r.sources.size()!=(f.enabled?2u:1u))
            throw std::invalid_argument("require one primary and exactly one backup iff failover enabled");
        const auto& out=j.field("egress"); auto& e=r.egress;
        keys(out,{"fix_topic","fix_type","frame_id","health_topic","audit_topic"});
        e.fix_topic=out.field("fix_topic").str(); e.health_topic=out.field("health_topic").str();
        e.audit_topic=out.fields.count("audit_topic")?out.field("audit_topic").str():"";
        if(out.fields.count("frame_id")) e.frame_id=out.field("frame_id").str();
        if(!identifier(e.frame_id,false)) throw std::invalid_argument("invalid frame ID");
        add_topic(e.fix_topic); add_topic(e.health_topic); if(!e.audit_topic.empty()) add_topic(e.audit_topic);
        auto kind=out.field("fix_type").str();
        if(kind=="navsatfix") e.fix_type=FixType::navsatfix;
        else if(kind=="vlg2_string") e.fix_type=FixType::vlg2_string;
        else if(kind=="vlg1_string" && !f.enabled) e.fix_type=FixType::vlg1_string;
        else throw std::invalid_argument("unknown or incompatible fix type");
        t.routes.push_back(std::move(r));
    }
    return t;
}
inline RouteTable load_routes(const std::string& path) {
    std::ifstream f(path,std::ios::binary);
    if(!f) throw std::invalid_argument("cannot open routes: "+path);
    std::string text(512*1024+1,'\0');
    f.read(text.data(),static_cast<std::streamsize>(text.size()));
    if(f.bad() || f.gcount()==static_cast<std::streamsize>(text.size())) throw std::invalid_argument("unreadable or excessive route configuration");
    text.resize(static_cast<std::size_t>(f.gcount()));
    return parse_routes(text);
}
} // namespace vlg
