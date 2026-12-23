#pragma once
#include <cstdint>
#include <optional>
#include <stdexcept>
namespace vlg {
// Arrival bursts do not accumulate credits. A failed publish does not consume
// the next window. Subtraction avoids overflow near UINT64_MAX.
class RateLimiter {
public:
    explicit RateLimiter(std::uint32_t hz=0) : interval_(hz ? (1000000000ULL+hz-1)/hz : 0) {
        if(hz>1000000000U) throw std::invalid_argument("rate above clock resolution");
    }
    bool ready(std::uint64_t now) const noexcept {
        return !interval_ || !last_ || (now>=*last_ && now-*last_>=interval_);
    }
    void published(std::uint64_t at) noexcept { last_=at; }
private:
    std::uint64_t interval_;
    std::optional<std::uint64_t> last_;
};
} // namespace vlg
