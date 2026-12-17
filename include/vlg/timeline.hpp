#pragma once

#include <cstdint>
#include <stdexcept>

namespace vlg {

struct SampleIdentity {
    std::uint64_t epoch;
    std::uint64_t sequence;
    std::uint64_t captured_ns;
};

enum class Decision { accepted, duplicate, older_epoch, out_of_order, expired, invalid };

constexpr const char* to_string(Decision d) noexcept {
    switch (d) {
    case Decision::accepted:     return "accepted";
    case Decision::duplicate:    return "duplicate";
    case Decision::older_epoch:  return "older_epoch";
    case Decision::out_of_order: return "out_of_order";
    case Decision::expired:      return "expired";
    case Decision::invalid:      return "invalid";
    }
    return "unknown";
}

// Caller serializes access and assigns one gate per trusted stream. Both
// endpoints must use the same monotonic clock; this is not a clock estimator.
class TimelineGate {
public:
    explicit TimelineGate(std::uint64_t deadline_ns) : deadline_ns_(deadline_ns) {
        if (deadline_ns == 0) throw std::invalid_argument("zero freshness deadline");
    }

    [[nodiscard]] Decision observe(const SampleIdentity& s, std::uint64_t now_ns) noexcept {
        if (s.captured_ns > now_ns) return Decision::invalid;
        if (initialized_) {
            if (s.epoch < last_.epoch) return Decision::older_epoch;
            if (s.epoch == last_.epoch) {
                if (s.sequence == last_.sequence) return Decision::duplicate;
                if (s.sequence < last_.sequence) return Decision::out_of_order;
            }
            if (s.captured_ns < last_.captured_ns) return Decision::out_of_order;
        }
        if (now_ns - s.captured_ns >= deadline_ns_) return Decision::expired;
        last_ = s;
        initialized_ = true;
        return Decision::accepted;
    }

    // Poll independently of transport events to detect complete silence.
    [[nodiscard]] bool stale(std::uint64_t now_ns) const noexcept {
        return !initialized_ || now_ns < last_.captured_ns || now_ns - last_.captured_ns >= deadline_ns_;
    }

private:
    const std::uint64_t deadline_ns_;
    SampleIdentity last_{};
    bool initialized_{false};
};

}  // namespace vlg
