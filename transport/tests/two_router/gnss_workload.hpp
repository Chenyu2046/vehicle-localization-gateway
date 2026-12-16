#pragma once

// Test-only workload. Uses V5's wire format, monotonic clock and CSV schema.
#include "app_support.hpp"

#include <chrono>
#include <fstream>
#include <stdexcept>
#include <string>
#include <thread>

namespace vlg::wire_fixture {
template<class Emit>
void gnss_workload(unsigned epoch, const std::string& replay_path,
                   std::chrono::microseconds interval, Emit&& emit) {
    using Clock = std::chrono::steady_clock;
    if ((epoch != 1 && epoch != 2) || interval.count() <= 0) {
        throw std::invalid_argument("invalid demo epoch or cadence");
    }

    // A fixed position is expected: fresh captures must stay distinguishable
    // from a replay without inventing motion or changing old timestamps.
    const auto incoming = [epoch](unsigned seq, Stage stage) {
        return Frame{{epoch,seq,mono_ns(),30.573095,104.066443},stage};
    };
    const auto check_active = [] {
        if (vlg_app::exit_requested.load(std::memory_order_relaxed)) {
            throw std::runtime_error("GNSS workload interrupted");
        }
    };
    auto cadence = Clock::now();
    const auto tick = [&] {
        cadence += interval;
        std::this_thread::sleep_until(cadence);
    };

    if (epoch == 1) {
        Frame last{};
        for (unsigned seq = 0; seq < 30; ++seq) {
            check_active();
            last = incoming(seq, Stage::stationary);
            emit(last, "fresh");
            tick();
        }
        {
            std::ofstream saved(replay_path, std::ios::trunc);
            saved << encode(last) << '\n';
            saved.close();
            if (!saved) {
                throw std::runtime_error("cannot persist GNSS replay fixture");
            }
        }
        last.stage = Stage::freeze;
        for (unsigned i = 0; i < 25; ++i) {
            check_active();
            emit(last, "stale");
            tick();
        }
        return;
    }

    std::ifstream saved(replay_path);
    std::string line;
    std::getline(saved, line);
    auto old = decode(line);
    if (!old || old->stage != Stage::stationary || old->sample.epoch != 1 ||
        old->sample.sequence != 29 || old->sample.captured_ns == 0 ||
        old->sample.captured_ns > mono_ns()) {
        throw std::runtime_error("restart requires intact epoch 1 sequence 29 replay fixture");
    }
    old->stage = Stage::late_old;
    for (unsigned seq = 0; seq < 30; ++seq) {
        check_active();
        emit(incoming(seq, Stage::restart), "fresh");
        if (seq == 8 || seq == 16) {
            std::this_thread::sleep_until(cadence + interval / 2);
            check_active();
            emit(*old, "stale");
        }
        tick();
    }
}
} // namespace vlg::wire_fixture
