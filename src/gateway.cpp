#include "app_support.hpp"
#include "ros2_egress.hpp"
#include <vlg/gateway_runtime.hpp>
#include "someip_ingress.hpp"
#include <condition_variable>
#include <exception>
#include <thread>

namespace {
using namespace vlg;
using namespace vlg_app;
using namespace std::chrono_literals;

class CsvAudit final : public IAuditSink {
    void receive(const RoutedFrame& f, Decision d) override {
        log("receive", original_frame(f), to_string(d), f.decision_ns);
    }
    void outcome(const RoutedFrame& f, FrameOutcome o, std::uint64_t at) override {
        const bool sent = o == FrameOutcome::forwarded;
        log(sent ? "forward" : o == FrameOutcome::superseded ? "replace" : "drop",
            original_frame(f), sent ? "accepted" : to_string(o), at);
    }
};


}

int main(int argc, char** argv) try {
    const auto mode = env("VLG_MODE", "gate");
    if (mode != "gate" && mode != "passthrough") throw std::invalid_argument("invalid VLG_MODE");
    std::string path=env("VLG_ROUTES","");
    bool check_only=false;
    for(int i=1;i<argc;++i) {
        const std::string arg=argv[i];
        if(arg=="--check-routes") check_only=true;
        else if(arg=="--routes") {
            if(++i>=argc || !*argv[i]) throw std::invalid_argument("--routes requires a JSON file");
            path=argv[i];
        }
    }
    RouteTable table=path.empty()?RouteTable{}:load_routes(path);
    if(path.empty()) table.routes[0].deadline_ms=amount("VLG_DEADLINE_MS","200",1,10000);
    if(check_only) {
        std::cout << "valid routes=" << table.routes.size() << " gateway_epoch=" << table.gateway_epoch << '\n';
        return 0;
    }
    // Reject unsupported live topologies rather than silently routing data
    // through the wrong service while the multi-binding adapter is staged.
    const auto& route=table.routes.front();
    const auto& endpoint=route.sources.front();
    if(table.routes.size()!=1 || route.failover.enabled || endpoint.service!=100 ||
       endpoint.instance!=50 || endpoint.event!=40000 || endpoint.eventgroup!=10 ||
       endpoint.major!=1 || endpoint.minor!=0 || route.egress.fix_type!=FixType::vlg1_string ||
       !route.egress.audit_topic.empty())
        throw std::invalid_argument("this live adapter supports one baseline VLG1 binding; use --check-routes to validate other topologies");
    const auto readers = amount("VLG_EXPECT_READERS","1",0,16);
    const auto health_readers = amount("VLG_EXPECT_HEALTH_READERS","0",0,16);
    header();
    rclcpp::init(argc, argv, rclcpp::InitOptions{}, rclcpp::SignalHandlerOptions::None);
    signals();
    {
        auto node = std::make_shared<rclcpp::Node>("vlg_gateway");
        Ros2Egress egress(node,route.egress);
        CsvAudit audit;
        SomeIpIngress ingress(route.route_id,endpoint.source_id);
        GatewayRuntime runtime(ingress, egress, audit, table, mode == "gate");
        runtime.start();
        std::cerr << "VLG_GATEWAY_STARTED" << std::endl;
        bool matched = false;
        while (!exit_requested && rclcpp::ok()) {
            runtime.check();
            if (!matched && egress.matched_fix_readers(route.route_id) >= readers &&
                egress.matched_health_readers(route.route_id) >= health_readers) {
                matched = true;
                std::cerr << "VLG_DDS_MATCHED" << std::endl;
            }
            std::this_thread::sleep_for(2ms);
        }
        runtime.stop();
    }
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    if (rclcpp::ok()) rclcpp::shutdown();
    std::cerr << "gateway: " << e.what() << '\n';
    return 1;
}
