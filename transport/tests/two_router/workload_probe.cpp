// Offline negative/control test of the exact production-format workload.
#include "gnss_workload.hpp"

#include <cstring>
#include <iostream>
#include <string>
#include <vector>

using namespace std::chrono_literals;
using namespace vlg;

static void require(bool ok, const char* why) {
    if (!ok) throw std::runtime_error(why);
}

int main(int argc, char** argv) try {
    require(argc == 2, "pass a scratch file path");
    const auto name = std::string(argv[1]);
    std::vector<Frame> seen;
    const auto capture = [&](const Frame& frame, const char* label) {
        const auto parsed = decode(encode(frame));
        require(parsed && parsed->sample.latitude == 30.573095 &&
                parsed->sample.longitude == 104.066443, "format or fixed coordinates");
        require(encode(*parsed) == encode(frame), "codec round trip");
        const auto fresh = frame.stage == Stage::stationary || frame.stage == Stage::restart;
        require(std::strcmp(label, fresh ? "fresh" : "stale") == 0, "wrong ground truth");
        seen.push_back(*parsed);
    };
    bool failed = false;
    try {
        wire_fixture::gnss_workload(2, name, 100us, capture);
    } catch (const std::runtime_error&) {
        failed = true;
    }
    require(failed && seen.empty(), "restart with no fixture published");
    wire_fixture::gnss_workload(1, name, 100us, capture);
    wire_fixture::gnss_workload(2, name, 100us, capture);
    require(seen.size() == 87, "unexpected workload count");
    for (unsigned seq = 0; seq < 30; ++seq) {
        const auto& frame = seen[seq];
        require(frame.stage == Stage::stationary && frame.sample.epoch == 1 &&
                frame.sample.sequence == seq && frame.sample.captured_ns > 0, "fresh phase 1");
        if (seq) require(frame.sample.captured_ns > seen[seq - 1].sample.captured_ns, "capture order");
    }
    const auto old = seen[29].sample;
    const auto retained = [&](const Frame& frame) {
        return frame.sample.epoch == old.epoch && frame.sample.sequence == old.sequence &&
               frame.sample.captured_ns == old.captured_ns;
    };
    for (unsigned i = 30; i < 55; ++i) {
        require(seen[i].stage == Stage::freeze && retained(seen[i]), "freeze changed original capture");
    }
    unsigned seq = 0, late = 0;
    for (unsigned i = 55; i < seen.size(); ++i) {
        const auto& frame = seen[i];
        if (frame.stage == Stage::late_old) {
            require(retained(frame) && (seq == 9 || seq == 17), "late-old changed identity or position");
            ++late;
        } else {
            require(frame.stage == Stage::restart && frame.sample.epoch == 2 &&
                    frame.sample.sequence == seq++ && frame.sample.captured_ns > old.captured_ns,
                    "fresh restart sequence");
        }
    }
    require(seq == 30 && late == 2, "restart counts");
    std::cout << "87 production-format frames, unchanged coordinates, exact freeze and replay, missing-file control\n";
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
