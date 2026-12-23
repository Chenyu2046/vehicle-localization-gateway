#pragma once
#include <vlg/transport_iface.hpp>
#include <vlg/route_config.hpp>
#include <rclcpp/rclcpp.hpp>
#include <map>
#include <std_msgs/msg/string.hpp>

namespace vlg_app {
class Ros2Egress final : public vlg::IEgress {
public:
    explicit Ros2Egress(const std::shared_ptr<rclcpp::Node>& node,const vlg::RouteTable& routes);
    bool publish_frame(const vlg::RoutedFrame&) override;
    void publish_health(const vlg::HealthSnapshot&) override;
    std::size_t matched_fix_readers(std::uint32_t) const override;
    std::size_t matched_health_readers(std::uint32_t) const override;
private:
    using Pub = rclcpp::Publisher<std_msgs::msg::String>::SharedPtr;
    struct Channels {vlg::FixType type; Pub fix, health, audit;};
    std::map<std::uint32_t,Channels> routes_;
};
}
