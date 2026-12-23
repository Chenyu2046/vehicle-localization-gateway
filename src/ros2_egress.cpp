#include "ros2_egress.hpp"
#include "app_support.hpp"
namespace vlg_app {
Ros2Egress::Ros2Egress(const std::shared_ptr<rclcpp::Node>& node,const vlg::EgressConfig& cfg)
    : fix_(node->create_publisher<std_msgs::msg::String>(cfg.fix_topic, rclcpp::QoS(16).best_effort().durability_volatile())),
      health_(node->create_publisher<std_msgs::msg::String>(cfg.health_topic, rclcpp::QoS(1).reliable().transient_local())) {}
bool Ros2Egress::publish_frame(const vlg::RoutedFrame& f) {
    std_msgs::msg::String msg;
    msg.data = vlg::encode(original_frame(f)); // baseline VLG1 keeps source identity
    fix_->publish(msg);
    return true;
}
void Ros2Egress::publish_health(const vlg::HealthSnapshot& s) {
    std_msgs::msg::String msg;
    msg.data = s.state;
    if (s.has_last_frame) msg.data += " " + vlg::encode(original_frame(s.last_frame));
    health_->publish(msg);
    if (s.state == "stale" && s.has_last_frame)
        log("alert", original_frame(s.last_frame), "stale");
}
std::size_t Ros2Egress::matched_fix_readers(std::uint32_t) const { return fix_->get_subscription_count(); }
std::size_t Ros2Egress::matched_health_readers(std::uint32_t) const { return health_->get_subscription_count(); }
}
