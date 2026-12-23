#include "app_support.hpp"
#include "ros2_egress.hpp"
#include <vlg/gateway_runtime.hpp>
#include "someip_ingress.hpp"
#include "routed_audit.hpp"
#include <condition_variable>
#include <exception>
#include <thread>

namespace {
using namespace vlg;
using namespace vlg_app;
using namespace std::chrono_literals;

class CsvAudit final : public IAuditSink {
public:
    RoutedAudit ledger{env("VLG_AUDIT_CSV","")};
    void transition(std::uint32_t r,std::uint32_t from,std::uint32_t to,const char* why,std::uint64_t at) override {
        ledger.transition(r,from,to,why,at);
    }
    void receive(const RoutedFrame& f, Decision d) override {
        ledger.frame("receive",f,to_string(d),f.decision_ns);
        log("receive", original_frame(f), to_string(d), f.decision_ns);
    }
    void outcome(const RoutedFrame& f, FrameOutcome o, std::uint64_t at) override {
        ledger.frame("terminal",f,to_string(o),at);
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
    const auto readers = amount("VLG_EXPECT_READERS","1",0,16);
    const auto health_readers = amount("VLG_EXPECT_HEALTH_READERS","0",0,16);
    header();
    rclcpp::init(argc, argv, rclcpp::InitOptions{}, rclcpp::SignalHandlerOptions::None);
    signals();
    {
        auto node = std::make_shared<rclcpp::Node>("vlg_gateway");
        Ros2Egress egress(node,table);
        CsvAudit audit;
        SomeIpIngress ingress(table);
        GatewayRuntime runtime(ingress, egress, audit, table, mode == "gate");
        runtime.start();
        std::cerr << "VLG_GATEWAY_STARTED" << std::endl;
        bool matched = false;
        while (!exit_requested && rclcpp::ok()) {
            runtime.check();
            if (!matched && egress.matched_fix_readers(table.routes.front().route_id) >= readers &&
                egress.matched_health_readers(table.routes.front().route_id) >= health_readers) {
                matched = true;
                std::cerr << "VLG_DDS_MATCHED" << std::endl;
            }
            std::this_thread::sleep_for(2ms);
        }
        runtime.stop();
        finish_logs(); // after ingress + scheduler join, before egress destruction
    }
    rclcpp::shutdown();
    return 0;
} catch (const std::exception& e) {
    if (rclcpp::ok()) rclcpp::shutdown();
    std::cerr << "gateway: " << e.what() << '\n';
    return 1;
}
