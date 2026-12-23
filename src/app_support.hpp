#pragma once
#include <vlg/wire.hpp>
#include <atomic>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <string>
namespace vlg_app {
static_assert(std::atomic<bool>::is_always_lock_free);
inline std::atomic<bool> exit_requested{false};
inline void request_exit(int) { exit_requested.store(true, std::memory_order_relaxed); }
inline void signals() {
    std::signal(SIGINT, request_exit);
    std::signal(SIGTERM, request_exit);
}
inline std::string env(const char* name, const char* fallback) {
    if (auto* value = std::getenv(name)) return value;
    return fallback;
}
inline unsigned amount(const char* name, const char* fallback, unsigned low, unsigned high) {
    auto s = env(name, fallback);
    if (s.empty() || s.find_first_not_of("0123456789") != std::string::npos) throw std::invalid_argument(name);
    std::size_t pos = 0;
    auto val = std::stoul(s, &pos);
    if (pos != s.size() || val < low || val > high) throw std::invalid_argument(name);
    return static_cast<unsigned>(val);
}
inline vlg::Frame original_frame(const vlg::RoutedFrame& f) {
    return {{f.origin.epoch, f.origin.sequence, f.captured_ns, f.latitude, f.longitude, f.altitude_m}, f.stage};
}
inline std::mutex output;
inline void header() { std::cout << "kind,at_ns,epoch,sequence,captured_ns,decision,scenario\n"; }
inline void log(const char* kind, const vlg::Frame& f, const char* decision, std::uint64_t at = vlg::mono_ns()) {
    std::lock_guard<std::mutex> l(output);
    std::cout << kind << ',' << at << ',' << f.sample.epoch << ',' << f.sample.sequence << ','
              << f.sample.captured_ns << ',' << decision << ',' << vlg::scenario(f.stage) << '\n';
}
}
