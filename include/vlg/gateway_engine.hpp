#pragma once
#include <vlg/route_scheduler.hpp>
#include <vlg/position_guard.hpp>
#include <vlg/failover.hpp>
#include <vlg/rate_limiter.hpp>
#include <vlg/transport_iface.hpp>
#include <vlg/wire.hpp>
#include <limits>
#include <map>
#include <optional>
#include <tuple>

namespace vlg {

// The owner serializes accept, step and drain; all times are injectable. An
// accepted identity is finalized exactly once, including eviction and stop.
class GatewayEngine {
    using HealthKey=std::tuple<std::string,std::uint32_t,std::string,std::uint64_t>;
    struct Context {
        Context(const RouteConfig& cfg,std::uint64_t ttl_ns)
            : config(cfg), ttl(ttl_ns), limit(cfg.rate_limit_hz) {
            for(const auto& e:config.sources) {
                gates.try_emplace(e.source_id,ttl);
                if(e.primary) primary=e.source_id; else backup=e.source_id;
            }
            if(cfg.failover.enabled) arbiter.emplace(primary,backup,ttl,cfg.failover);
        }
        RouteConfig config;
        std::uint64_t ttl;
        RateLimiter limit;
        std::uint32_t primary{0},backup{0};
        std::optional<FailoverArbiter> arbiter;
        std::map<std::uint32_t,FreshnessGate> gates;
        std::optional<RoutedFrame> last;
        bool position_suspect{false};
        std::uint64_t sequence{0};
        std::optional<HealthKey> health;
    };
public:
    // Compatibility constructor allows nanosecond-scale deterministic tests.
    GatewayEngine(IEgress& e,IAuditSink& a,std::uint64_t ttl,bool gated=true,
                  std::uint32_t route=1,std::uint32_t source=1,std::uint64_t epoch=1)
        : GatewayEngine(e,a,one_route(route,source,epoch),gated,ttl) {}
    GatewayEngine(IEgress& e,IAuditSink& a,const RouteTable& t,bool gated=true)
        : GatewayEngine(e,a,t,gated,std::nullopt) {}

    void accept(const Frame& f,std::uint64_t arrival,std::uint64_t decision) {
        const auto& ctx=routes_.begin()->second;
        accept(ctx.config.route_id,ctx.primary,f,arrival,decision);
    }
    void accept(std::uint32_t route,std::uint32_t source,const Frame& in,
                std::uint64_t arrival,std::uint64_t decision) {
        if(stopped_) return;
        auto ri=routes_.find(route);
        if(ri==routes_.end()) return;
        auto& ctx=ri->second;
        auto it=ctx.gates.find(source);
        if(it==ctx.gates.end()) return;
        const auto& s=in.sample;
        RoutedFrame f{route,{source,s.epoch,s.sequence},epoch_,0,s.captured_ns,arrival,decision,
                      s.latitude,s.longitude,s.altitude_m,in.stage};
        auto verdict=gated_?it->second.observe(s,decision):Decision::accepted;
        audit_.receive(f,verdict);
        if(ctx.arbiter) {
            auto before=ctx.arbiter->active();
            if(verdict==Decision::accepted) ctx.arbiter->on_source_sample(source,s,decision);
            else if(verdict==Decision::duplicate) ctx.arbiter->on_replay(source,decision);
            else ctx.arbiter->on_tick(decision);
            retire_on_switch(ctx,before,decision);
        }
        if(verdict!=Decision::accepted) return;
        if(ctx.arbiter && ctx.arbiter->active()!=source) {
            audit_.outcome(f,FrameOutcome::standby_discarded,decision); return;
        }
        if(auto old=scheduler_.offer(f)) audit_.outcome(*old,FrameOutcome::superseded,decision);
    }

    void step(std::uint64_t now) {
        if(stopped_) return;
        for(auto& entry:routes_) {
            auto& ctx=entry.second;
            if(ctx.arbiter) {
                auto before=ctx.arbiter->active();
                ctx.arbiter->on_tick(now); // detects silence with no new callbacks
                retire_on_switch(ctx,before,now);
            }
        }
        if(auto f=scheduler_.next()) publish(routes_.at(f->route_id),*f,now);
        // Compute once AFTER this tick's publish. A fresh replacement never
        // causes an intermediate stale notification for its expired predecessor.
        for(auto& entry:routes_) health(entry.second,now);
    }
    bool pending() const noexcept { return scheduler_.pending(); }
    void drain(std::uint64_t now) {
        stopped_=true;
        while(auto f=scheduler_.next()) audit_.outcome(*f,FrameOutcome::shutdown_discarded,now);
    }
private:
    static RouteTable one_route(std::uint32_t r,std::uint32_t s,std::uint64_t e) {
        RouteTable t; t.gateway_epoch=e; t.routes[0].route_id=r; t.routes[0].sources[0].source_id=s; return t;
    }
    GatewayEngine(IEgress& e,IAuditSink& a,const RouteTable& t,bool gated,std::optional<std::uint64_t> ttl)
        : egress_(e),audit_(a),epoch_(t.gateway_epoch),gated_(gated),scheduler_(t) {
        if(t.routes.empty()) throw std::invalid_argument("no routes");
        for(const auto& r:t.routes) {
            if(r.failover.enabled && !gated_) throw std::invalid_argument("failover requires freshness gating");
            routes_.try_emplace(r.route_id,r,ttl.value_or(r.deadline_ms*1000000ULL));
        }
    }
    static bool expired(const Context& ctx,std::uint64_t captured,std::uint64_t now) noexcept {
        return now<captured || now-captured>=ctx.ttl;
    }
    void retire_on_switch(Context& ctx,std::uint32_t old,std::uint64_t now) {
        const auto active=ctx.arbiter->active();
        if(active==old) return;
        audit_.transition(ctx.config.route_id,old,active,ctx.arbiter->reason(),now);
        if(old) scheduler_.remove_source(ctx.config.route_id,old,[&](const RoutedFrame& f) {
            audit_.outcome(f,expired(ctx,f.captured_ns,now)?FrameOutcome::expired_in_queue:
                           FrameOutcome::standby_discarded,now);
        });
    }
    void publish(Context& ctx,RoutedFrame& f,std::uint64_t now) {
        if(gated_ && expired(ctx,f.captured_ns,now)) {
            audit_.outcome(f,FrameOutcome::expired_in_queue,now); return;
        }
        // A newly active source can still trail the last published origin in time.
        // Discard this handover candidate; do not call it a TTL expiry or restamp it.
        if(gated_ && ctx.last && f.captured_ns<ctx.last->captured_ns) {
            audit_.outcome(f,FrameOutcome::standby_discarded,now); return;
        }
        if(ctx.config.failover.position_check_enabled && ctx.last && ctx.last->origin.source_id!=f.origin.source_id &&
           !plausible_handover(*ctx.last,f,ctx.config.failover.max_speed_mps,ctx.config.failover.position_margin_m)) {
            ctx.position_suspect=true;
            audit_.outcome(f,FrameOutcome::position_inconsistent,now);return;
        }
        if(!ctx.limit.ready(now)) { audit_.outcome(f,FrameOutcome::rate_limited_discarded,now); return; }
        if(ctx.sequence==std::numeric_limits<std::uint64_t>::max()) throw std::overflow_error("route sequence exhausted");
        f.output_sequence=++ctx.sequence;
        bool ok=false;
        try { ok=egress_.publish_frame(f); } catch(const std::exception&) { /* audited below */ }
        if(ok) { ctx.last=f; ctx.limit.published(now);ctx.position_suspect=false; }
        audit_.outcome(f,ok?FrameOutcome::forwarded:FrameOutcome::publish_failed,now);
    }
    void health(Context& ctx,std::uint64_t now) {
        HealthSnapshot s;
        s.route_id=ctx.config.route_id;
        s.state=!gated_?"unverified":!ctx.last?"waiting":expired(ctx,ctx.last->captured_ns,now)?"stale":"valid";
        s.active_source_id=s.state=="valid"?ctx.primary:0;
        s.reason=!gated_?"passthrough":!ctx.last?"init":s.state=="stale"?"source_stale":"primary_ok";
        if(ctx.arbiter) {
            const auto& arb=*ctx.arbiter;
            s.active_source_id=arb.active();
            s.reason=arb.state()==ArbiterState::recovering?"primary_recovering":arb.reason();
            if(arb.state()==ArbiterState::waiting) s.state="waiting";
            else if(!arb.active() || !ctx.last || ctx.last->origin.source_id!=arb.active() ||
                    expired(ctx,ctx.last->captured_ns,now)) s.state="stale";
            else s.state=arb.active()==ctx.primary?"valid":"degraded_backup";
        }
        if(ctx.position_suspect && s.active_source_id) {s.state="stale";s.reason="position_inconsistent";}
        s.has_last_frame=ctx.last.has_value();
        if(ctx.last) s.last_frame=*ctx.last;
        HealthKey key{s.state,s.active_source_id,s.reason,ctx.arbiter?ctx.arbiter->active_epoch():gated_&&ctx.last?ctx.last->origin.epoch:0};
        if(!ctx.health || key!=*ctx.health) { egress_.publish_health(s); audit_.health(s); ctx.health=std::move(key); }
    }
    IEgress& egress_; IAuditSink& audit_;
    std::uint64_t epoch_;
    bool gated_,stopped_{false};
    RouteScheduler scheduler_;
    std::map<std::uint32_t,Context> routes_;
};
} // namespace vlg
