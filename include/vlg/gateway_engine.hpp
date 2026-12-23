#pragma once
#include <vlg/mailbox.hpp>
#include <vlg/transport_iface.hpp>
#include <vlg/wire.hpp>
#include <limits>
#include <optional>
#include <tuple>

namespace vlg {

// The owner serializes accept(), step() and drain(). No background clock is
// hidden here: tests and the application provide the monotonic decision time.
class GatewayEngine {
public:
    GatewayEngine(IEgress& egress, IAuditSink& audit, std::uint64_t deadline_ns,
                  bool gate_enabled = true, std::uint32_t route_id = 1,
                  std::uint32_t source_id = 1, std::uint64_t gateway_epoch = 1)
        : egress_(egress), audit_(audit), gate_(deadline_ns), ttl_(deadline_ns),
          gated_(gate_enabled), route_(route_id), source_(source_id), epoch_(gateway_epoch) {}

    void accept(const Frame& input, std::uint64_t arrival_ns, std::uint64_t decision_ns) {
        if (stopped_) return;
        const auto& s = input.sample;
        RoutedFrame f{route_, {source_, s.epoch, s.sequence}, epoch_, 0,
                      s.captured_ns, arrival_ns, decision_ns,
                      s.latitude, s.longitude, s.altitude_m, input.stage};
        auto decision = gated_ ? gate_.observe(s, decision_ns) : Decision::accepted;
        audit_.receive(f, decision);
        if (decision != Decision::accepted) return;
        if (auto old = pending_.replace(f))
            audit_.outcome(*old, FrameOutcome::superseded, decision_ns);
    }

    void step(std::uint64_t now) {
        if (stopped_) return;
        if (auto f = pending_.take()) {
            if (gated_ && (expired(f->captured_ns, now) ||
                           (last_ && f->captured_ns < last_->captured_ns))) {
                audit_.outcome(*f, FrameOutcome::expired_in_queue, now);
            } else {
                if (sequence_ == std::numeric_limits<std::uint64_t>::max())
                    throw std::overflow_error("route output sequence exhausted");
                f->output_sequence = ++sequence_;
                bool ok = false;
                try { ok = egress_.publish_frame(*f); }
                catch (const std::exception&) { /* account for a failed publish */ }
                if (ok) last_ = *f;
                audit_.outcome(*f, ok ? FrameOutcome::forwarded : FrameOutcome::publish_failed, now);
            }
        }

        // Commit one state after the publish decision: no stale->valid flicker
        // when the old sample expires on the tick that forwards a fresh one.
        HealthSnapshot s;
        s.route_id = route_;
        s.state = !gated_ ? "unverified" : !last_ ? "waiting"
                : expired(last_->captured_ns, now) ? "stale" : "valid";
        s.active_source_id = s.state == "valid" ? source_ : 0;
        s.reason = !gated_ ? "passthrough" : !last_ ? "init"
                 : s.state == "stale" ? "source_stale" : "primary_ok";
        s.has_last_frame = last_.has_value();
        if (last_) s.last_frame = *last_;
        auto key = std::make_tuple(s.state, s.active_source_id, s.reason,
                                   gated_ && last_ ? last_->origin.epoch : 0);
        if (!health_key_ || key != *health_key_) {
            egress_.publish_health(s);
            health_key_ = std::move(key);
        }
    }

    bool pending() const noexcept { return !pending_.empty(); }
    void drain(std::uint64_t now) {
        stopped_ = true;
        if (auto f = pending_.take()) audit_.outcome(*f, FrameOutcome::shutdown_discarded, now);
    }
private:
    bool expired(std::uint64_t captured, std::uint64_t now) const noexcept {
        return now < captured || now - captured >= ttl_;
    }
    IEgress& egress_;
    IAuditSink& audit_;
    FreshnessGate gate_;
    std::uint64_t ttl_;
    bool gated_;
    std::uint32_t route_, source_;
    std::uint64_t epoch_, sequence_{0};
    bool stopped_{false};
    LatestMailbox<RoutedFrame> pending_;
    std::optional<RoutedFrame> last_;
    std::optional<std::tuple<std::string, std::uint32_t, std::string, std::uint64_t>> health_key_;
};
} // namespace vlg
