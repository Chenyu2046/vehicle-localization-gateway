#include "app_support.hpp"
#include "routed_audit.hpp"
#include <vlg/typed_fix_gate.hpp>
#include <sensor_msgs/msg/nav_sat_fix.hpp>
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
    const auto input=env("VLG_INPUT_TYPE","string");
    if(input!="string" && input!="navsatfix")throw std::invalid_argument("VLG_INPUT_TYPE: string or navsatfix");
    bool typed=input=="navsatfix";
    if(typed && !env("VLG_AUDIT_CSV","").empty())throw std::invalid_argument("NavSatFix has no routed identity; subscribe to VLG2 on a separate listener");
    RoutedAudit ledger(env("VLG_AUDIT_CSV",""));
    if(typed){AuditRecord h;h.type=CsvRecord::typed_header;audit_stream().record(h);}else header();
    rclcpp::init(argc,argv,rclcpp::InitOptions{},rclcpp::SignalHandlerOptions::None);
    signals();
    auto node=std::make_shared<rclcpp::Node>("vlg_listener_"+name);
    const auto depth = name=="slow" ? amount("VLG_DDS_DEPTH","16",1,16) : 16;
    auto qos=rclcpp::QoS(depth).best_effort().durability_volatile();
    std::shared_ptr<rclcpp::SubscriptionBase> subscription;
    CaptureClock clock=CaptureClock::anchor();TypedFixGate typed_gate(deadline);
    if(typed){
        using Nav=sensor_msgs::msg::NavSatFix;
        subscription=node->create_subscription<Nav>(env("VLG_FIX_TOPIC","/vehicle/gnss/fix"),qos,[&](const Nav::ConstSharedPtr fix){
            const auto stamp=CaptureStamp{fix->header.stamp.sec,fix->header.stamp.nanosec};
            auto capture=clock.to_steady(stamp);
            auto record=[&](const char* kind,const char* result,std::uint64_t now){
                AuditRecord e;e.type=CsvRecord::typed;e.at=now;e.stamp_sec=stamp.sec;e.stamp_nsec=stamp.nanosec;
                e.frame.captured_ns=capture.value_or(0);AuditRecord::set(e.kind,kind);AuditRecord::set(e.reason,result);audit_stream().record(e);
            };
            record("delivery","delivered",mono_ns());
            if(delay.count())std::this_thread::sleep_for(delay);
            auto now=mono_ns();
            auto d=guard_enabled?typed_gate.observe(capture,now,fix->status.status>=0,fix->latitude,fix->longitude):Decision::accepted;
            record("use",to_string(d),now);
        });
    }else subscription=node->create_subscription<std_msgs::msg::String>(env("VLG_FIX_TOPIC","vlg/fix"),qos,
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
    finish_logs();
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "listener: " << e.what() << '\n'; return 1;
}
