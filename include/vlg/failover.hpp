#pragma once
#include <vlg/route_config.hpp>
#include <vlg/types.hpp>
#include <limits>
#include <optional>

namespace vlg {
enum class ArbiterState { waiting, primary_active, backup_active, recovering, no_valid_source };

// Source gates own epoch/sequence admission. Only independently ACCEPTED
// acquisitions are submitted here. Replayed packets must never renew a lease.
class FailoverArbiter {
public:
    FailoverArbiter(std::uint32_t primary,std::uint32_t backup,std::uint64_t ttl,FailoverConfig cfg)
        : p_(primary),b_(backup),ttl_(ttl),cfg_(cfg) {
        if(!p_||!b_||p_==b_||!ttl_||!cfg_.recover_min_frames||!cfg_.recover_max_gap_ms)
            throw std::invalid_argument("invalid arbiter topology or timers");
    }
    void on_source_sample(std::uint32_t source,const Sample& s,std::uint64_t now) {
        if(!fresh(s.captured_ns,now)) return;
        if(source!=p_ && source!=b_) throw std::invalid_argument("unknown arbiter source");
        if(source==p_) {
            bool new_epoch=primary_ && s.epoch!=primary_->epoch;
            primary_=s;
            if(active_==b_) {
                if(new_epoch || !count_ || gap_elapsed(now)) {
                    count_=0; started_=now;
                }
                if(count_!=UINT32_MAX) ++count_;
                previous_=now;
            }
        } else backup_=s;
        evaluate(now);
    }
    void on_replay(std::uint32_t source,std::uint64_t now) {
        // A repeated primary acquisition cannot be a continuous recovery run.
        if(source==p_ && active_==b_) reset_recovery();
        evaluate(now);
    }
    void on_tick(std::uint64_t now) { evaluate(now); }
    ArbiterState state() const noexcept { return state_; }
    std::uint32_t active() const noexcept { return active_; }
    const char* reason() const noexcept { return reason_; }
    std::uint32_t recovery_samples() const noexcept { return count_; }
    std::uint64_t active_epoch() const noexcept {
        const auto* sample=active_==p_?&primary_:active_==b_?&backup_:nullptr;
        return sample && *sample ? (**sample).epoch : 0;
    }
private:
    static std::uint64_t ns(std::uint32_t ms) { return ms*1000000ULL; }
    bool fresh(std::uint64_t cap,std::uint64_t now) const { return now>=cap && now-cap<ttl_; }
    bool gap_elapsed(std::uint64_t now) const {
        return now<previous_ || now-previous_>ns(cfg_.recover_max_gap_ms);
    }
    void reset_recovery() { count_=0; started_=previous_=0; }
    void primary(const char* reason) {
        state_=ArbiterState::primary_active; active_=p_; reason_=reason; reset_recovery();
    }
    void backup(std::uint64_t now,const char* reason) {
        state_=ArbiterState::backup_active; active_=b_; reason_=reason; held_since_=now; reset_recovery();
    }
    void evaluate(std::uint64_t now) {
        bool p=primary_ && fresh(primary_->captured_ns,now);
        bool b=backup_ && fresh(backup_->captured_ns,now);
        if(!p && !b) {
            active_=0; state_=(primary_||backup_)?ArbiterState::no_valid_source:ArbiterState::waiting;
            reason_=(primary_||backup_)?"both_stale":"init"; reset_recovery(); return;
        }
        if(active_==0) {
            if(p) primary("primary_ok"); else backup(now,"primary_unavailable"); return;
        }
        if(active_==p_) {
            if(!p) backup(now,"primary_stale");
            return;
        }
        if(!b && p) { primary("backup_failed"); return; }
        if(!p || (count_ && gap_elapsed(now))) reset_recovery();
        if(!count_) { state_=ArbiterState::backup_active; return; }
        state_=ArbiterState::recovering;
        if(count_>=cfg_.recover_min_frames && now>=started_ && now-started_>=ns(cfg_.recover_window_ms)
           && now>=held_since_ && now-held_since_>=ns(cfg_.backup_min_hold_ms))
            primary("primary_recovered");
    }
    std::uint32_t p_,b_,active_{0}; std::uint64_t ttl_;
    FailoverConfig cfg_;
    std::optional<Sample> primary_,backup_;
    ArbiterState state_{ArbiterState::waiting};
    const char* reason_{"init"};
    std::uint32_t count_{0};
    std::uint64_t held_since_{0},started_{0},previous_{0};
};
} // namespace vlg
