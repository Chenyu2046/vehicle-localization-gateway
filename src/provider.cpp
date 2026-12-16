#include "app_support.hpp"
#include <vlg/someip.hpp>
#include <fstream>
#include <thread>

int main() try {
    using namespace vlg;
    using namespace vlg_app;
    using namespace std::chrono_literals;
    header();
    signals();
    const auto phase = env("VLG_PHASE", "phase1");
    const auto replay_path = env("VLG_REPLAY_FILE", "replay.vlg");
    const auto interval = std::chrono::microseconds(1000000U / amount("VLG_RATE","50",1,20000));
    vlg::SomeIpProvider provider;
    provider.start();
    if (!provider.wait_ready(10s)) throw std::runtime_error("SOME/IP provider not ready");
    auto send = [&](const Frame& frame, const char* truth) {
        const auto body = encode(frame);
        const auto at = mono_ns();
        provider.publish(std::vector<std::uint8_t>(body.begin(), body.end()));
        log("send", frame, truth, at);
    };
    Frame current{};
    const auto new_frame = [](std::uint64_t epoch, std::uint64_t seq, Stage stage) {
        // Exactly unchanged coordinates across genuinely new samples.
        return Frame{{epoch,seq,mono_ns(),30.573095,104.066443},stage};
    };
    auto cadence = std::chrono::steady_clock::now();
    const auto tick = [&] { cadence += interval; std::this_thread::sleep_until(cadence); };
    if (phase == "phase1") {
        for (unsigned i=0; i<30 && !exit_requested; ++i) {
            current = new_frame(1,i,Stage::stationary);
            send(current,"fresh");
            tick();
        }
        if (!exit_requested) {
            std::ofstream saved(replay_path, std::ios::trunc);
            if (!(saved << encode(current) << '\n')) throw std::runtime_error("cannot write replay fixture");
        }
        current.stage = Stage::freeze;
        for (unsigned i=0; i<25 && !exit_requested; ++i) { send(current,"stale"); tick(); }
        if (env("VLG_HOLD_FOR_KILL","0")=="1" && !exit_requested) {
            // Only used by the local failure harness. Keep the original
            // process alive without publishing so it can be killed as-is.
            std::cout << std::flush;
            std::cerr << "VLG_PHASE1_READY_TO_KILL" << std::endl;
            const auto end=std::chrono::steady_clock::now()+15s;
            while (!exit_requested && std::chrono::steady_clock::now()<end) {
                std::this_thread::sleep_for(10ms);
            }
            if (!exit_requested) throw std::runtime_error("kill harness did not stop phase1");
        }
    } else if (phase == "phase2") {
        std::ifstream saved(replay_path);
        std::string body;
        std::getline(saved,body);
        auto old = decode(body);
        if (!old) throw std::runtime_error("phase2 requires phase1 replay fixture");
        old->stage = Stage::late_old;
        for (unsigned i=0; i<30 && !exit_requested; ++i) {
            send(new_frame(2,i,Stage::restart),"fresh");
            if (i==8 || i==16) {
                // Preserve the old capture timestamp, but space out emission
                // so the A/B observes policy rather than mailbox coalescing.
                std::this_thread::sleep_until(cadence + interval/2);
                send(*old,"stale");
            }
            tick();
        }
    } else if (phase == "pressure") {
        const auto count = amount("VLG_COUNT","1000",1,1000000);
        for (unsigned i=0; i<count && !exit_requested; ++i) {
            send(new_frame(3,i,Stage::pressure),"fresh");
            tick();
        }
    } else { throw std::invalid_argument("invalid VLG_PHASE"); }
    std::this_thread::sleep_for(100ms);
    provider.stop();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "provider: " << e.what() << '\n'; return 1;
}
