#include "ros2_egress.hpp"
#include "app_support.hpp"
namespace vlg_app {
Ros2Egress::Ros2Egress(const std::shared_ptr<rclcpp::Node>& node,const vlg::RouteTable& routes) {
    for(const auto& r:routes.routes) {
        const auto& cfg=r.egress;

        const auto qos=rclcpp::QoS(16).best_effort().durability_volatile();
        Channels c{};c.type=cfg.fix_type;c.frame_id=cfg.frame_id;
        if(c.type==vlg::FixType::navsatfix)c.nav=node->create_publisher<Nav>(cfg.fix_topic,qos);
        else c.fix=node->create_publisher<std_msgs::msg::String>(cfg.fix_topic,qos);
        c.health=node->create_publisher<std_msgs::msg::String>(cfg.health_topic,rclcpp::QoS(1).reliable().transient_local());
        if(!cfg.audit_topic.empty()) c.audit=node->create_publisher<std_msgs::msg::String>(cfg.audit_topic,qos);
        routes_.emplace(r.route_id,std::move(c));
    }
}
bool Ros2Egress::publish_frame(const vlg::RoutedFrame& f) {
    const auto& c=routes_.at(f.route_id);
    std_msgs::msg::String msg;
    if(c.nav) {
        auto stamp=clock_.convert(f.captured_ns);
        if(!stamp) return false;
        Nav fix;fix.header.frame_id=c.frame_id;fix.header.stamp.sec=stamp->sec;fix.header.stamp.nanosec=stamp->nanosec;
        fix.status.status=sensor_msgs::msg::NavSatStatus::STATUS_FIX;
        fix.status.service=sensor_msgs::msg::NavSatStatus::SERVICE_GPS;
        fix.latitude=f.latitude;fix.longitude=f.longitude;fix.altitude=f.altitude_m;
        fix.position_covariance_type=Nav::COVARIANCE_TYPE_UNKNOWN;
        c.nav->publish(fix);
    } else {
        msg.data=c.type==vlg::FixType::vlg1_string?vlg::encode(original_frame(f)):vlg::encode_routed(f);
        c.fix->publish(msg);
    }
    if(c.audit) auxiliary_.observe([&] { msg.data=vlg::encode_routed(f); c.audit->publish(msg); });
    return true;
}
void Ros2Egress::publish_health(const vlg::HealthSnapshot& s) {
    std_msgs::msg::String msg; msg.data=s.state;
    const auto& c=routes_.at(s.route_id);
    if(c.type==vlg::FixType::vlg1_string) {
        if(s.has_last_frame)msg.data+=" "+vlg::encode(original_frame(s.last_frame));
    }else{
        msg.data+=" route="+std::to_string(s.route_id)+" active_source="+std::to_string(s.active_source_id)+" reason="+s.reason;
    }
    c.health->publish(msg);
    if(s.state=="stale" && s.has_last_frame) log("alert",original_frame(s.last_frame),"stale");
}
std::size_t Ros2Egress::matched_fix_readers(std::uint32_t route) const {const auto& c=routes_.at(route);return c.nav?c.nav->get_subscription_count():c.fix->get_subscription_count();}
std::size_t Ros2Egress::matched_health_readers(std::uint32_t route) const {return routes_.at(route).health->get_subscription_count();}
}
