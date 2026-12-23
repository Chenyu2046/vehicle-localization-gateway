#include "app_support.hpp"
#include "someip_binding.hpp"
#include <vlg/someip.hpp>
#include "offer_journal.hpp"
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
    const auto routes=env("VLG_ROUTES","");
    const auto table=routes.empty()?RouteTable{}:load_routes(routes);
    const auto selected=amount("VLG_ROUTE_ID","1",1,UINT32_MAX);
    const auto source=amount("VLG_SOURCE_ID","1",1,UINT32_MAX);
    SomeIpProviderOptions opts;
    bool found=false;
    for(const auto& r:table.routes) for(const auto& e:r.sources) if(r.route_id==selected && e.source_id==source) {
        opts.binding=binding(r,e); found=true;
    }
    if(!found) throw std::invalid_argument("selected route/source does not exist");
    opts.application_name=env("VLG_APP_NAME","vlg-provider");
    const auto mode=env("VLG_SUBSCRIPTION_MODE","local");
    if(mode=="remote") opts.subscription_mode=SubscriptionMode::remote;
    else if(mode!="local") throw std::invalid_argument("unknown subscription mode");
    opts.expected_echo_client=static_cast<std::uint16_t>(amount("VLG_ECHO_CLIENT","17665",1,65535));
    vlg::SomeIpProvider provider(opts);
    provider.start();
    if (!provider.wait_ready(10s)) throw std::runtime_error("SOME/IP provider not ready");
    // Optional lab-only transport delay. Capture remains the real instant at
    // which the synthetic fix was created; never subtract time to fake age.
    const auto simulated_transit=std::chrono::milliseconds(amount("VLG_SIM_DELIVERY_DELAY_MS","0",0,2000));
    OfferJournal offers(env("VLG_OFFER_JOURNAL",""));
    auto send = [&](const Frame& frame, const char* truth) {
        if(simulated_transit.count()) std::this_thread::sleep_for(simulated_transit);
        const auto body = encode(frame);
        const auto at = mono_ns();
        offers.before_publish(frame,truth,at);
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
            flush_logs(true); // audit queue + fdatasync(regular output) before SIGKILL marker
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
    } else if(phase=="live") {
        // Continue emitting AFTER the marker: the supervisor kills an active sender,
        // not a fixture sleeping after its final packet. 0 means run until stopped.
        const auto count=amount("VLG_COUNT","0",0,10000000);
        const auto epoch=amount("VLG_ORIGIN_EPOCH","1",1,UINT32_MAX);
        const auto announce=amount("VLG_ACTIVE_AFTER","10",1,100000);
        const auto fresh_for=amount("VLG_FRESH_FOR","0",0,1000000);
        const auto freeze_for=amount("VLG_FREEZE_FOR","0",0,1000000);
        const auto warm=amount("VLG_PATTERN_WARM","0",0,1000000);
        const auto plan=env("VLG_PLAN_PATH","");
        if(!plan.empty() && (count<=announce || fresh_for)) throw std::invalid_argument("invalid exact-count workload");
        const auto cycles=amount("VLG_PATTERN_CYCLES","0",0,1000000);
        if(bool(fresh_for)!=bool(freeze_for)) throw std::invalid_argument("supply both cycle widths");
        for(std::uint64_t i=0;!exit_requested && (!count || i<count);++i) {
            const auto offset=i>=warm?i-warm:0;
            const bool cycling=fresh_for && i>=warm && (!cycles || offset<std::uint64_t(cycles)*(fresh_for+freeze_for));
            const bool replay=cycling && (offset%(fresh_for+freeze_for)>=fresh_for);
            if(!replay) current=new_frame(epoch,i,Stage::failover);
            else current.stage=Stage::freeze;
            send(current,replay?"stale":"fresh");
            if(plan.empty()) flush_logs(); // active-kill scenarios need durable send records
            if(i+1==announce) {
                flush_logs(); std::cerr<<"VLG_ACTIVE_SENDING"<<std::endl;
                if(!plan.empty()) {
                    // Both processes start their measured phase at the same *real*
                    // CLOCK_MONOTONIC deadline. Never synthesize acquisition times.
                    const auto limit=std::chrono::steady_clock::now()+12s;
                    std::uint64_t start_ns=0;
                    while(!exit_requested && !start_ns && std::chrono::steady_clock::now()<limit) {
                        std::ifstream in(plan); in>>start_ns;
                        if(!start_ns) std::this_thread::sleep_for(2ms);
                    }
                    if(exit_requested) break;
                    auto now=mono_ns();
                    if(start_ns<=now || start_ns-now>5000000000ULL)
                        throw std::runtime_error("missing, late or invalid common workload start");
                    cadence=std::chrono::steady_clock::time_point(std::chrono::nanoseconds(start_ns))-interval;
                }
            }
            tick();
        }
        if(!plan.empty() && !exit_requested) {
            flush_logs(); std::cerr<<"VLG_PLAN_COMPLETE"<<std::endl;
            const auto limit=std::chrono::steady_clock::now()+10s;
            while(!exit_requested && std::chrono::steady_clock::now()<limit) std::this_thread::sleep_for(5ms);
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
    finish_logs();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "provider: " << e.what() << '\n'; return 1;
}
