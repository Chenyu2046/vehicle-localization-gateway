#include "ros2_egress.hpp"
#include "app_support.hpp"
namespace vlg_app {
Ros2Egress::Ros2Egress(const std::shared_ptr<rclcpp::Node>& node,const vlg::RouteTable& routes) {
    for(const auto& r:routes.routes) {
        const auto& cfg=r.egress;
        if(cfg.fix_type==vlg::FixType::navsatfix) throw std::invalid_argument("NavSatFix adapter not configured in this build");
        const auto qos=rclcpp::QoS(16).best_effort().durability_volatile();
        auto fix=node->create_publisher<std_msgs::msg::String>(cfg.fix_topic,qos);
        auto health=node->create_publisher<std_msgs::msg::String>(cfg.health_topic,rclcpp::QoS(1).reliable().transient_local());
        Pub audit; if(!cfg.audit_topic.empty()) audit=node->create_publisher<std_msgs::msg::String>(cfg.audit_topic,qos);
        routes_.emplace(r.route_id,Channels{cfg.fix_type,std::move(fix),std::move(health),std::move(audit)});
    }
}
bool Ros2Egress::publish_frame(const vlg::RoutedFrame& f) {
    const auto& c=routes_.at(f.route_id);
    std_msgs::msg::String msg;
    msg.data=c.type==vlg::FixType::vlg1_string?vlg::encode(original_frame(f)):vlg::encode_routed(f);
    c.fix->publish(msg);
    if(c.audit) {msg.data=vlg::encode_routed(f);c.audit->publish(msg);}
    return true;
}
void Ros2Egress::publish_health(const vlg::HealthSnapshot& s) {
    std_msgs::msg::String msg; msg.data=s.state;
    const auto& c=routes_.at(s.route_id);
    if(s.has_last_frame) msg.data+=" "+(c.type==vlg::FixType::vlg1_string?vlg::encode(original_frame(s.last_frame)):vlg::encode_routed(s.last_frame));
    c.health->publish(msg);
    if(s.state=="stale" && s.has_last_frame) log("alert",original_frame(s.last_frame),"stale");
}
std::size_t Ros2Egress::matched_fix_readers(std::uint32_t route) const {return routes_.at(route).fix->get_subscription_count();}
std::size_t Ros2Egress::matched_health_readers(std::uint32_t route) const {return routes_.at(route).health->get_subscription_count();}
}
