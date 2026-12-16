// Off-by-default Docker interoperability fixture. Never linked to vlg_provider.
// An ordinary non-selective remote broadcast can present subscriber ID zero.
// This test sender demands that case AND an echo from the fixed gateway on TCP.
#include <vsomeip/vsomeip.hpp>
#include "deployment.hpp"
#include "gnss_workload.hpp"

#include <net/if.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <exception>
#include <fstream>
#include <iostream>
#include <iterator>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

namespace {
using namespace vlg::detail;
using namespace std::chrono_literals;
using Clock = std::chrono::steady_clock;
using Bytes = std::vector<std::uint8_t>;

void configure(bool gateway) {
    const auto index = if_nametoindex("eth0");
    if (!index) throw std::runtime_error("missing isolated eth0");
    std::ifstream file(gateway ? "/gateway.in" : "/provider.in");
    std::string config{std::istreambuf_iterator<char>(file), {}};
    const auto marker = std::string("@INDEX@");
    auto pos = config.find(marker);
    if (pos == std::string::npos) throw std::runtime_error("missing address scope");
    while (pos != std::string::npos) {
        config.replace(pos, marker.size(), std::to_string(index));
        pos = config.find(marker);
    }
    const char* profile = "/tmp/vlg-wire.json";
    std::ofstream output(profile);
    output << config;
    output.close();
    if (!output || setenv("VSOMEIP_CONFIGURATION", profile, 1)) {
        throw std::runtime_error("cannot set test profile");
    }
}

enum class Payload { binary, gnss };

int send_epoch(std::uint8_t epoch, Payload payload_type) {
    const bool gnss = payload_type == Payload::gnss;
    const auto replay_path = gnss ? vlg_app::env("VLG_REPLAY_FILE", "/evidence/replay.vlg") : "";
    const auto rate = gnss ? vlg_app::amount("VLG_RATE", "50", 1, 20000) : 50U;
    if (gnss) vlg_app::signals();
    auto app = vsomeip::runtime::get()->create_application("vlg-provider");
    if (!app || !app->init() || !app->is_routing()) {
        throw std::runtime_error("fixture must host its own router");
    }
    std::mutex mutex;
    std::condition_variable changed;
    bool subscribed = false, confirmed = false;
    Bytes probe{0, 'V', 'L', 'G', 'R', 'D', 'Y', 1};
    const auto token = static_cast<std::uint64_t>(Clock::now().time_since_epoch().count());
    for (int shift = 56; shift >= 0; shift -= 8) {
        probe.push_back(static_cast<std::uint8_t>(token >> shift));
    }

    app->register_state_handler([&](vsomeip::state_type_e state) {
        if (state == vsomeip::state_type_e::ST_REGISTERED) {
            app->offer_service(service, instance, major, minor);
        }
    });
    app->register_subscription_handler(service, instance, group, vsomeip::subscription_handler_sec_t{
        [&](vsomeip::client_t client, const vsomeip_sec_client_t*, const std::string&, bool subscribe) {
            if (client != 0) return false;
            std::lock_guard<std::mutex> lock(mutex);
            subscribed = subscribe;
            if (!subscribe) confirmed = false;
            changed.notify_all();
            return true;
        }});
    app->register_message_handler(service, instance, 0x0001,
        [&](const std::shared_ptr<vsomeip::message>& msg) {
            if (!msg || !msg->is_reliable() || msg->get_client() != 0x4501 ||
                msg->get_message_type() != vsomeip::message_type_e::MT_REQUEST_NO_RETURN ||
                msg->get_interface_version() != major) return;
            const auto payload = msg->get_payload();
            if (!payload || !payload->get_data() || payload->get_length() != probe.size() ||
                !std::equal(probe.begin(), probe.end(), payload->get_data())) return;
            std::lock_guard<std::mutex> lock(mutex);
            if (subscribed) {
                confirmed = true;
                changed.notify_all();
            }
        });
    app->offer_event(service, instance, event, {group}, vsomeip::event_type_e::ET_EVENT, 0ms,
                     false, true, nullptr, vsomeip::reliability_type_e::RT_RELIABLE);
    const auto notify = [&](const Bytes& bytes) {
        app->notify(service, instance, event, vsomeip::runtime::get()->create_payload(bytes), true);
    };
    std::thread worker([&] { app->start(); });
    (gnss ? std::cerr : std::cout) << "started" << std::endl;
    const auto until = Clock::now() + 7s;
    std::unique_lock<std::mutex> lock(mutex);
    while (!confirmed && Clock::now() < until) {
        if (subscribed) {
            lock.unlock();
            notify(probe);
            lock.lock();
            changed.wait_until(lock, std::min(until, Clock::now() + 20ms), [&] { return confirmed; });
        } else {
            changed.wait_until(lock, until);
        }
    }
    const bool ok = confirmed;
    lock.unlock();
    std::string command;
    std::exception_ptr workload_error;
    if (ok) {
        std::cerr << "vSomeIP observed: subscriber=0 request_client=0x4501 reliable=1 echo=match\n";
        try {
            if (gnss) {
                vlg_app::header();
                const auto emit = [&](const vlg::Frame& frame, const char* truth) {
                    const auto body = vlg::encode(frame);
                    const auto at = vlg::mono_ns();
                    notify(Bytes(body.begin(), body.end()));
                    vlg_app::log("send", frame, truth, at);
                };
                vlg::wire_fixture::gnss_workload(epoch, replay_path, std::chrono::microseconds(1000000U / rate), emit);
                std::cout << std::flush;
                std::this_thread::sleep_for(100ms);
            } else {
                for (std::uint8_t seq : Bytes{0, 1, 1}) notify({0, 0x80, 0xff, epoch, seq});
                std::cout << "sent" << std::endl;
                std::getline(std::cin, command);
            }
        } catch (...) {
            workload_error = std::current_exception();
        }
    } else {
        std::cerr << "no remote TCP echo before deadline; no data sent\n";
    }
    app->clear_all_handler();
    app->stop_offer_event(service, instance, event);
    app->stop_offer_service(service, instance, major, minor);
    app->stop();
    worker.join();
    if (workload_error) std::rethrow_exception(workload_error);
    return ok && (gnss || command == "stop") ? 0 : 1;
}
} // namespace

int main(int argc, char** argv) try {
    const std::string role = argc == 2 ? argv[1] : "";
    if (role == "receive") {
        configure(true);
        // Run the unchanged receiver binary from transport/tests/probe.cpp.
        execl("/receiver", "receiver", "receive", static_cast<char*>(nullptr));
        throw std::runtime_error("receiver exec failed");
    }
    if (role == "gnss-gateway") {
        configure(true);
        execl("/opt/vlg/build/vlg_gateway", "vlg_gateway", static_cast<char*>(nullptr));
        throw std::runtime_error("gnss gateway exec failed");
    }
    if (role == "gnss-first" || role == "gnss-second") {
        configure(false);
        return send_epoch(role == "gnss-first" ? 1 : 2, Payload::gnss);
    }
    if (role != "first" && role != "second") return 2;
    configure(false);
    return send_epoch(role == "first" ? 1 : 2, Payload::binary);
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
