#include "app_support.hpp"
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>
#include <thread>
int main(int argc, char** argv) try {
    using namespace vlg;
    using namespace vlg_app;
    const auto name=env("VLG_LISTENER","fast");
    if (name!="fast" && name!="slow") throw std::invalid_argument("invalid VLG_LISTENER");
    const auto delay=std::chrono::milliseconds(amount("VLG_SLOW_MS",name=="slow"?"25":"0",0,5000));
    header();
    rclcpp::init(argc,argv,rclcpp::InitOptions{},rclcpp::SignalHandlerOptions::None);
    signals();
    auto node=std::make_shared<rclcpp::Node>("vlg_listener_"+name);
    auto qos=rclcpp::QoS(16).best_effort().durability_volatile();
    auto subscription=node->create_subscription<std_msgs::msg::String>("vlg/fix",qos,
        [&](const std_msgs::msg::String::ConstSharedPtr msg) {
            if (auto result=decode(msg->data)) log(name.c_str(),*result,"delivered");
            if (delay.count()) std::this_thread::sleep_for(delay);
        });
    std::cerr << "VLG_LISTENER_STARTED" << std::endl;
    rclcpp::executors::SingleThreadedExecutor executor;
    executor.add_node(node);
    while (!exit_requested && rclcpp::ok()) executor.spin_once(std::chrono::milliseconds(10));
    executor.remove_node(node);
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    std::cerr << "listener: " << e.what() << '\n'; return 1;
}
