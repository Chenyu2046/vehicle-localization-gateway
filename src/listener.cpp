#include "app_support.hpp"
#include "routed_audit.hpp"
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <thread>
int main(int argc, char** argv) try {
    using namespace vlg;
    using namespace vlg_app;
    const auto name=env("VLG_LISTENER","fast");
    if (name!="fast" && name!="slow") throw std::invalid_argument("invalid VLG_LISTENER");
    const auto delay=std::chrono::milliseconds(amount("VLG_SLOW_MS",name=="slow"?"25":"0",0,5000));
    const auto guard_mode=env("VLG_USE_GUARD","on");
    if (guard_mode!="on" && guard_mode!="off") throw std::invalid_argument("invalid VLG_USE_GUARD");
    const auto deadline=amount("VLG_DEADLINE_MS","200",1,10000)*1000000ULL;
    const bool guard_enabled=guard_mode=="on";
    const auto use_kind=name+"_use";
    FreshnessGate use_gate(deadline);  // One per consumer; callbacks run on the single-threaded executor.
    RoutedAudit ledger(env("VLG_AUDIT_CSV",""));
    header();
    rclcpp::init(argc,argv,rclcpp::InitOptions{},rclcpp::SignalHandlerOptions::None);
    signals();
    auto node=std::make_shared<rclcpp::Node>("vlg_listener_"+name);
    const auto depth = name=="slow" ? amount("VLG_DDS_DEPTH","16",1,16) : 16;
    auto qos=rclcpp::QoS(depth).best_effort().durability_volatile();
    auto subscription=node->create_subscription<std_msgs::msg::String>(env("VLG_FIX_TOPIC","vlg/fix"),qos,
        [&](const std_msgs::msg::String::ConstSharedPtr msg) {
            const auto received=mono_ns();
            const auto routed=decode_routed(msg->data);
            const auto legacy=routed?std::optional<Frame>(original_frame(*routed)):decode(msg->data);
            if(!legacy) return;
            if(routed) ledger.frame("delivery",*routed,"delivered",received);
            log(name.c_str(),*legacy,"delivered",received);
            if(delay.count()) std::this_thread::sleep_for(delay);
            const auto now=mono_ns();
            // Route epoch/sequence stays monotonic when the backup starts at a lower epoch.
            const auto decision=guard_enabled?use_gate.observe(routed?output_sample(*routed):legacy->sample,now):Decision::accepted;
            if(routed) ledger.frame("use",*routed,to_string(decision),now);
            log(use_kind.c_str(),*legacy,to_string(decision),now);
        });
    std::cerr << "VLG_DDS_DEPTH=" << subscription->get_actual_qos().get_rmw_qos_profile().depth << '\n';
    std::cerr << "VLG_LISTENER_STARTED" << std::endl;
    rclcpp::executors::SingleThreadedExecutor executor;
    executor.add_node(node);
    while (!exit_requested && rclcpp::ok()) executor.spin_once(std::chrono::milliseconds(10));
    executor.remove_node(node);
    ledger.flush();
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "listener: " << e.what() << '\n'; return 1;
}
