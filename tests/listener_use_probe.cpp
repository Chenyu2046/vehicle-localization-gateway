#include <vlg/wire.hpp>

#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/string.hpp>

#include <chrono>
#include <cstdint>
#include <iostream>
#include <memory>
#include <thread>

int main(int argc, char** argv) {
    using namespace std::chrono_literals;
    rclcpp::init(argc, argv);
    auto node = std::make_shared<rclcpp::Node>("vlg_listener_use_probe");
    auto qos = rclcpp::QoS(16).best_effort().durability_volatile();
    auto publisher = node->create_publisher<std_msgs::msg::String>("vlg/fix", qos);
    const auto wait_until = std::chrono::steady_clock::now() + 8s;
    while (publisher->get_subscription_count() < 2 && std::chrono::steady_clock::now() < wait_until) {
        std::this_thread::sleep_for(10ms);
    }
    if (publisher->get_subscription_count() != 2) {
        std::cerr << "probe requires exactly two matched subscriptions in an isolated ROS domain\n";
        rclcpp::shutdown();
        return 1;
    }
    const auto sample = [](std::uint64_t epoch, std::uint64_t sequence, vlg::Stage stage) {
        return vlg::Frame{{epoch, sequence, vlg::mono_ns(), 30.573095, 104.066443}, stage};
    };
    const auto send = [&](const vlg::Frame& fix) {
        std_msgs::msg::String msg;
        msg.data = vlg::encode(fix);
        publisher->publish(msg);
        // Longer than the 600 ms of work in the slow listener; isolate use expiry
        // from DDS backlog and ensure deterministic receipt of all seven messages.
        std::this_thread::sleep_for(700ms);
    };
    // Discovery can precede the first usable SHM route on a best-effort QoS.
    // Let the data path warm up without changing the guarded watermark.
    auto warm = sample(0, 0, vlg::Stage::pressure);
    warm.sample.captured_ns = 0;
    send(warm);
    const auto first = sample(1, 0, vlg::Stage::stationary);
    send(first);
    auto duplicate = first;
    duplicate.stage = vlg::Stage::freeze;
    send(duplicate);
    send(sample(1, 2, vlg::Stage::stationary));
    send(sample(1, 1, vlg::Stage::stationary));  // Sequence regresses without the pose changing.
    send(sample(2, 0, vlg::Stage::restart));
    send(sample(1, 3, vlg::Stage::late_old));
    auto future = sample(2, 1, vlg::Stage::pressure);
    future.sample.captured_ns += 10'000'000'000ULL;
    send(future);
    rclcpp::shutdown();
}
