#pragma once

#include <cmath>
#include <cstdint>
#include <stdexcept>

namespace vlg {

// One trusted, simulated GNSS source. Set metadata at *acquisition*; a transport
// retry must not change it. Both endpoints share the same monotonic clock.
struct Sample {
    std::uint64_t epoch;
    std::uint64_t sequence;
    std::uint64_t captured_ns;
    double latitude;
    double longitude;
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

// Serialized by the caller. A gate serves exactly one source for its lifetime.
// An approved newer epoch permits a sequence reset; rejected traffic never
// advances the watermark or extends the validity of the latest approved fix.
class FreshnessGate {
public:
    explicit FreshnessGate(std::uint64_t deadline_ns) : deadline_ns_(deadline_ns) {
        if (deadline_ns == 0) throw std::invalid_argument("zero freshness deadline");
    }

    [[nodiscard]] Decision observe(const Sample& s, std::uint64_t now_ns) noexcept {
        if (!std::isfinite(s.latitude) || !std::isfinite(s.longitude) ||
            s.latitude < -90.0 || s.latitude > 90.0 ||
            s.longitude < -180.0 || s.longitude > 180.0 || s.captured_ns > now_ns) {
            return Decision::invalid;
        }
        if (initialized_) {
            if (s.epoch < epoch_) return Decision::older_epoch;
            if (s.epoch == epoch_) {
                if (s.sequence == sequence_) return Decision::duplicate;
                if (s.sequence < sequence_) return Decision::out_of_order;
            }
            // Equal clock ticks are possible; sequence identifies the sample.
            if (s.captured_ns < captured_ns_) return Decision::out_of_order;
        }
        // Subtract only after future timestamps were excluded. Avoid overflow
        // from comparing now against (capture + deadline).
        if (now_ns - s.captured_ns >= deadline_ns_) return Decision::expired;

        epoch_ = s.epoch;
        sequence_ = s.sequence;
        captured_ns_ = s.captured_ns;
        initialized_ = true;
        return Decision::accepted;
    }

    // Must be polled independently of notifications to cover complete silence.
    // Time in transit consumes the budget too. The valid interval is [0, TTL).
    [[nodiscard]] bool stale(std::uint64_t now_ns) const noexcept {
        return !initialized_ || now_ns < captured_ns_ || now_ns - captured_ns_ >= deadline_ns_;
    }

private:
    const std::uint64_t deadline_ns_;
    std::uint64_t epoch_{0};
    std::uint64_t sequence_{0};
    std::uint64_t captured_ns_{0};
    bool initialized_{false};
};

}  // namespace vlg
