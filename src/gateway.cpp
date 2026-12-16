#include "app_support.hpp"
#include <vlg/someip.hpp>
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <chrono>
#include <condition_variable>
#include <optional>
#include <thread>

int main(int argc, char** argv) try {
    using namespace vlg;
    using namespace vlg_app;
    using namespace std::chrono_literals;
    const auto mode=env("VLG_MODE","gate");
    if (mode!="gate" && mode!="passthrough") throw std::invalid_argument("invalid VLG_MODE");
    const bool gate_enabled=mode=="gate";
    const auto deadline=amount("VLG_DEADLINE_MS","200",1,10000)*1000000ULL;
    header();
    rclcpp::init(argc,argv,rclcpp::InitOptions{},rclcpp::SignalHandlerOptions::None);
    signals();
    auto node=std::make_shared<rclcpp::Node>("vlg_gateway");
    auto pub=node->create_publisher<std_msgs::msg::String>("vlg/fix",rclcpp::QoS(16).best_effort().durability_volatile());
    std::mutex mutex;
    std::condition_variable received;
    std::optional<Frame> slot, last_accepted;
    bool was_valid=false;
    FreshnessGate gate(deadline);
    SomeIpReceiver ingress;
    ingress.start([&](const std::vector<std::uint8_t>& bytes) {
        const auto now=mono_ns();
        if (bytes.empty() || bytes.size()>192) return;
        const auto frame=decode(std::string_view(reinterpret_cast<const char*>(bytes.data()),bytes.size()));
        if (!frame) return;  // Malformed bytes aren't valid samples in either arm.
        std::lock_guard<std::mutex> guard(mutex);
        const auto verdict=gate_enabled ? gate.observe(frame->sample,now) : Decision::accepted;
        log("receive",*frame,to_string(verdict),now);
        if (verdict!=Decision::accepted) return;
        if (slot) log("replace",*slot,"superseded",now);
        slot=*frame;
        last_accepted=*frame;
        was_valid=true;
        received.notify_one();
    });
    std::cerr << "VLG_GATEWAY_STARTED" << std::endl;
    while (!exit_requested && rclcpp::ok()) {
        std::optional<Frame> frame;
        {
            std::unique_lock<std::mutex> guard(mutex);
            received.wait_for(guard,2ms,[&]{return slot.has_value();});
            frame=slot;
            slot.reset();
            const auto now=mono_ns();
            if (gate_enabled && was_valid && last_accepted && gate.stale(now)) {
                log("alert",*last_accepted,"stale",now);
                was_valid=false;
            }
        }
        if (!frame) continue;
        const auto now=mono_ns();
        if (gate_enabled && (now<frame->sample.captured_ns ||
            now-frame->sample.captured_ns>=deadline)) {
            log("drop",*frame,"expired_in_queue",now);
            continue;
        }
        std_msgs::msg::String msg;
        msg.data=encode(*frame);
        pub->publish(msg);
        log("forward",*frame,"accepted");
    }
    ingress.stop();
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "gateway: " << e.what() << '\n'; return 1;
}
