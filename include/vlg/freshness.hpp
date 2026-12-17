#pragma once

#include <vlg/timeline.hpp>
#include <cmath>
#include <cstdint>

namespace vlg {

// Capture metadata belongs to the acquisition, not the middleware retry.
struct Sample {
    std::uint64_t epoch;
    std::uint64_t sequence;
    std::uint64_t captured_ns;
    double latitude;
    double longitude;
};

// Existing GNSS interface; coordinate validation remains GNSS-specific.
class FreshnessGate {
public:
    explicit FreshnessGate(std::uint64_t deadline_ns) : timeline_(deadline_ns) {}

    [[nodiscard]] Decision observe(const Sample& s, std::uint64_t now_ns) noexcept {
        if (!std::isfinite(s.latitude) || !std::isfinite(s.longitude) ||
            s.latitude < -90.0 || s.latitude > 90.0 ||
            s.longitude < -180.0 || s.longitude > 180.0) return Decision::invalid;
        return timeline_.observe({s.epoch, s.sequence, s.captured_ns}, now_ns);
    }

    [[nodiscard]] bool stale(std::uint64_t now_ns) const noexcept {
        return timeline_.stale(now_ns);
    }

private:
    TimelineGate timeline_;
};

}  // namespace vlg
