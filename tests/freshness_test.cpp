#include "vlg/freshness.hpp"

#include <array>
#include <cstdint>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>

namespace {
using vlg::Decision;
using vlg::FreshnessGate;
using vlg::Sample;
using u64 = std::uint64_t;
constexpr u64 ms = 1'000'000;
constexpr u64 max_u64 = std::numeric_limits<u64>::max();

// Keep checks enabled in optimized builds where assert() is compiled out.
#define CHECK(expr) do { if (!(expr)) throw std::runtime_error( \
    std::string("line ") + std::to_string(__LINE__) + ": " #expr); } while (false)

Sample fix(u64 epoch, u64 sequence, u64 timestamp) {
    return {epoch, sequence, timestamp, 22.5431, 114.0579};
}

void frozen_source() {
    struct Event {
        u64 at_ms, epoch, sequence, captured_ms;
        bool new_at_source;
        Decision expected;
    };
    // Ground truth is assigned by the producer, not inferred by the gate.
    const std::array<Event, 7> trace{{
        { 0, 7, 0,  0, true,  Decision::accepted},
        {20, 7, 1, 20, true,  Decision::accepted},   // same location, fresh reading
        {40, 7, 1, 20, false, Decision::duplicate},
        {60, 7, 1, 20, false, Decision::duplicate},
        {80, 7, 1, 20, false, Decision::duplicate},  // still receiving at expiry
        {85, 8, 0, 85, true,  Decision::accepted},   // restarted provider
        {90, 7, 2, 30, false, Decision::older_epoch}
    }};
    FreshnessGate gate(60 * ms);
    unsigned old_forwarded_by_relay = 0, old_forwarded_by_gate = 0, new_lost_by_gate = 0;
    for (const auto& e : trace) {
        old_forwarded_by_relay += !e.new_at_source;
        const auto result = gate.observe(fix(e.epoch, e.sequence, e.captured_ms * ms), e.at_ms * ms);
        CHECK(result == e.expected);
        const bool pass = result == Decision::accepted;
        old_forwarded_by_gate += pass && !e.new_at_source;
        new_lost_by_gate += !pass && e.new_at_source;
        CHECK(gate.stale(e.at_ms * ms) == (e.at_ms == 80));
    }
    CHECK(old_forwarded_by_relay == 4);
    CHECK(old_forwarded_by_gate == 0);
    CHECK(new_lost_by_gate == 0);
}

void deadline_edges() {
    bool threw = false;
    try { FreshnessGate invalid(0); } catch (const std::invalid_argument&) { threw = true; }
    CHECK(threw);
    FreshnessGate gate(10);
    CHECK(gate.stale(0));
    CHECK(gate.observe(fix(0, 0, 90), 100) == Decision::expired);
    CHECK(gate.stale(100));
    CHECK(gate.observe(fix(0, 0, 91), 100) == Decision::accepted);
    CHECK(!gate.stale(100));
    CHECK(gate.stale(101));  // 9 ticks in transit, not 10 more ticks of validity
    CHECK(gate.stale(90));   // inconsistent clock domain fails closed
    CHECK(gate.observe(fix(0, 0, 91), 150) == Decision::duplicate);
    CHECK(gate.stale(150));
    CHECK(gate.observe(fix(0, 1, 151), 150) == Decision::invalid);
    CHECK(gate.stale(150));
    CHECK(gate.observe(fix(0, 1, 150), 150) == Decision::accepted);
    CHECK(!gate.stale(159));
    CHECK(gate.stale(160));  // no notifications at all
}

void ordering() {
    FreshnessGate gate(100);
    CHECK(gate.observe(fix(4, 9, 10), 10) == Decision::accepted);
    auto rewritten = fix(4, 9, 11);
    rewritten.longitude += 1;
    CHECK(gate.observe(rewritten, 11) == Decision::duplicate);
    CHECK(gate.observe(fix(4, 8, 11), 11) == Decision::out_of_order);
    CHECK(gate.observe(fix(4, 99, 9), 11) == Decision::out_of_order);
    CHECK(gate.observe(fix(4, 10, 10), 11) == Decision::accepted);  // same clock tick
    CHECK(gate.observe(fix(9, 0, 9), 11) == Decision::out_of_order);
    CHECK(gate.observe(fix(4, 12, 12), 12) == Decision::accepted);  // gap is not reordering
    CHECK(gate.observe(fix(5, 0, 20), 20) == Decision::accepted);
    CHECK(gate.observe(fix(4, max_u64, 19), 21) == Decision::older_epoch);
    CHECK(gate.observe(fix(5, 1, 21), 21) == Decision::accepted);
    CHECK(gate.stale(121));
    CHECK(gate.observe(fix(4, 99, 120), 121) == Decision::older_epoch);
    CHECK(gate.stale(121));  // expiry does not reset epoch protection
    CHECK(gate.observe(fix(5, 2, 121), 121) == Decision::accepted);
    CHECK(!gate.stale(121));
}

void malformed_and_poisoning() {
    FreshnessGate gate(10);
    CHECK(gate.observe({1, 0, 10, -90., 180.}, 10) == Decision::accepted);
    const double nan = std::numeric_limits<double>::quiet_NaN();
    const double inf = std::numeric_limits<double>::infinity();
    for (double bad : {nan, inf, -inf, 90.001, -90.001}) {
        CHECK(gate.observe({max_u64, 0, 13, bad, 0.}, 13) == Decision::invalid);
    }
    for (double bad : {nan, inf, -inf, 180.001, -180.001}) {
        CHECK(gate.observe({max_u64, 0, 13, 0., bad}, 13) == Decision::invalid);
    }
    CHECK(gate.observe(fix(max_u64, 0, max_u64), 19) == Decision::invalid);
    CHECK(gate.observe(fix(max_u64, 0, 10), 20) == Decision::expired);
    CHECK(gate.stale(20)); // malformed/old data must not extend prior fix
    CHECK(gate.observe({1, 1, 20, 90., -180.}, 20) == Decision::accepted);
}

void counter_edges() {
    FreshnessGate gate(100);
    CHECK(gate.observe(fix(0, max_u64, max_u64 - 5), max_u64 - 1) == Decision::accepted);
    CHECK(!gate.stale(max_u64));
    CHECK(gate.observe(fix(0, 0, max_u64), max_u64) == Decision::out_of_order);
    CHECK(gate.observe(fix(max_u64, 0, max_u64), max_u64) == Decision::accepted);
    CHECK(gate.observe(fix(0, 1, max_u64), max_u64) == Decision::older_epoch);
    FreshnessGate long_lived(max_u64);
    CHECK(long_lived.observe(fix(0, 0, 0), max_u64 - 1) == Decision::accepted);
    CHECK(long_lived.stale(max_u64));
}

void diagnostic_names() {
    const std::array<const char*, 6> names{
        "accepted", "duplicate", "older_epoch", "out_of_order", "expired", "invalid"};
    for (std::size_t i = 0; i < names.size(); ++i) {
        CHECK(std::string(vlg::to_string(static_cast<Decision>(i))) == names[i]);
    }
}
}  // namespace

int main() {
    try {
        frozen_source();
        deadline_edges();
        ordering();
        malformed_and_poisoning();
        counter_edges();
        diagnostic_names();
        std::cout << "freshness: 6 groups passed; fixture only: old forwarded 4 -> 0, fresh lost 0\n";
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
