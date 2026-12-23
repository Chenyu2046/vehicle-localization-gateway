#pragma once
#include <vlg/transport_iface.hpp>
#include <vlg/route_config.hpp>
#include <vlg/capture_clock.hpp>
#include <sensor_msgs/msg/nav_sat_fix.hpp>
#include <rclcpp/rclcpp.hpp>
#include <map>
#include <vlg/auxiliary_publish.hpp>
#include <std_msgs/msg/string.hpp>

namespace vlg_app {
class Ros2Egress final : public vlg::IEgress {
public:
    explicit Ros2Egress(const std::shared_ptr<rclcpp::Node>& node,const vlg::RouteTable& routes);
    bool publish_frame(const vlg::RoutedFrame&) override;
    void publish_health(const vlg::HealthSnapshot&) override;
    std::size_t matched_fix_readers(std::uint32_t) const override;
    std::size_t matched_health_readers(std::uint32_t) const override;
    std::uint64_t auxiliary_errors() const noexcept { return auxiliary_.errors(); }
private:
    vlg::AuxiliaryPublish auxiliary_;
    using Pub = rclcpp::Publisher<std_msgs::msg::String>::SharedPtr;
    using Nav=sensor_msgs::msg::NavSatFix;
    struct Channels {vlg::FixType type;std::string frame_id;Pub fix,health,audit;rclcpp::Publisher<Nav>::SharedPtr nav;};
    vlg::CaptureClock clock_{vlg::CaptureClock::anchor()};
    std::map<std::uint32_t,Channels> routes_;
};
}
