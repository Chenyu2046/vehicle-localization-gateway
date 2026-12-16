#include "vlg/freshness.hpp"

#include <algorithm>
#include <cstdint>
#include <iostream>
#include <optional>
#include <random>

// Model-based replay. The oracle knows an absolute source sampling ordinal;
// the gate sees only the translated epoch, resetting sequence, and timestamp.
// Identical poses are normal. Reordered old frames and stopped acquisition are not.
int main() {
    using u64 = std::uint64_t;
    constexpr u64 period = 1'000'000;  // synthetic clock ticks, no wall-clock sleeps
    constexpr u64 horizon = 17;
    constexpr u64 boot_cycle = 97;
    constexpr u64 steps = 100'000;
    constexpr u64 seed = 0x47'4e'53'53;
    std::mt19937_64 random(seed);
    vlg::FreshnessGate gate(horizon * period);
    std::optional<u64> high;
    u64 accepted = 0, stale = 0, notifications = 0;
    for (u64 tick = 0; tick < steps; ++tick) {
        const u64 phase = tick % 500;
        if (phase < 475) {  // 25 ticks of complete silence at the end of each cycle
            ++notifications;
            const u64 delay = random() % 30;
            const u64 ordinal = phase >= 450 ? tick - (phase - 449)
                                              : tick - std::min(tick, delay);
            const bool corrupted = random() % 37 == 0;
            const vlg::Sample s{ordinal / boot_cycle, ordinal % boot_cycle, ordinal * period,
                                corrupted ? 91.0 : 22.5431, 114.0579};
            const bool should_pass = !corrupted && tick - ordinal < horizon &&
                                     (!high || ordinal > *high);
            const auto decision = gate.observe(s, tick * period);
            if ((decision == vlg::Decision::accepted) != should_pass) {
                std::cerr << "acceptance mismatch: tick=" << tick << " source=" << ordinal
                          << " decision=" << vlg::to_string(decision) << '\n';
                return 1;
            }
            if (should_pass) {
                high = ordinal;
                ++accepted;
            }
        }
        const bool timeout = !high || tick - *high >= horizon;
        if (gate.stale(tick * period) != timeout) {
            std::cerr << "expiry mismatch: tick=" << tick << '\n';
            return 2;
        }
        stale += timeout;
    }
    std::cout << "seed=" << seed << " ticks=" << steps << " notifications=" << notifications
              << " accepted=" << accepted << " stale_ticks=" << stale << " mismatches=0\n";
    return (accepted && accepted < notifications && stale && stale < steps) ? 0 : 3;
}
