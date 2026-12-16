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
    const auto expected_readers=amount("VLG_EXPECT_READERS","1",0,16);
    const auto expected_health_readers=amount("VLG_EXPECT_HEALTH_READERS","0",0,16);
    header();
    rclcpp::init(argc,argv,rclcpp::InitOptions{},rclcpp::SignalHandlerOptions::None);
    signals();
    auto node=std::make_shared<rclcpp::Node>("vlg_gateway");
    auto pub=node->create_publisher<std_msgs::msg::String>("vlg/fix",rclcpp::QoS(16).best_effort().durability_volatile());
    // Health is low-frequency state, not a copy of every data notification.
    // Transient-local keeps the current state available to late readers.
    auto health=node->create_publisher<std_msgs::msg::String>("vlg/health",rclcpp::QoS(1).reliable().transient_local());
    const auto set_health = [&](const char* state, const std::optional<Frame>& last) {
        std_msgs::msg::String msg;
        msg.data=state;
        if (last) {
            msg.data += " ";
            msg.data += encode(*last);
        }
        health->publish(msg);
    };
    set_health(gate_enabled?"waiting":"unverified",std::nullopt);
    std::mutex mutex;
    std::condition_variable received;
    std::optional<Frame> slot;
    std::optional<Frame> last_forwarded;
    bool was_valid=false;
    bool matched_logged=false;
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
        received.notify_one();
    });
    std::cerr << "VLG_GATEWAY_STARTED" << std::endl;
    while (!exit_requested && rclcpp::ok()) {
        ingress.check_health();
        if (!matched_logged && pub->get_subscription_count() >= expected_readers &&
            health->get_subscription_count() >= expected_health_readers) {
            std::cerr << "VLG_DDS_MATCHED" << std::endl;
            matched_logged=true;
        }
        std::optional<Frame> frame;
        {
            std::unique_lock<std::mutex> guard(mutex);
            received.wait_for(guard,2ms,[&]{return slot.has_value();});
            frame=slot;
            slot.reset();
        }
        const auto now=mono_ns();
        if (gate_enabled && was_valid && last_forwarded &&
            now-last_forwarded->sample.captured_ns >= deadline) {
            log("alert",*last_forwarded,"stale",now);
            set_health("stale",last_forwarded);
            was_valid=false;
        }
        if (!frame) continue;
        if (gate_enabled && (now<frame->sample.captured_ns ||
            now-frame->sample.captured_ns>=deadline)) {
            log("drop",*frame,"expired_in_queue",now);
            continue;
        }
        std_msgs::msg::String msg;
        msg.data=encode(*frame);
        pub->publish(msg);
        log("forward",*frame,"accepted");
        if (gate_enabled) {
            const bool epoch_changed=last_forwarded && last_forwarded->sample.epoch!=frame->sample.epoch;
            last_forwarded=*frame;
            if (!was_valid || epoch_changed) set_health("valid",last_forwarded);
            was_valid=true;
        }
    }
    ingress.stop();
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "gateway: " << e.what() << '\n'; return 1;
}
