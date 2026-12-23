// Test-only executable: real adapters, engine and monotonic time; only step()
// is paused. There is no fault-injection switch in the shipped gateway.
#include "../src/ros2_egress.hpp"
#include "../src/someip_ingress.hpp"
#include "../src/routed_audit.hpp"
#include <vlg/gateway_engine.hpp>
#include <filesystem>
#include <mutex>
#include <thread>
namespace {
using namespace vlg; using namespace vlg_app;
struct Sink final : IAuditSink {
    RoutedAudit ledger{env("VLG_AUDIT_CSV","")};
    bool held{},pending_seen{},switched{},retired{},backup_sent{};
    std::uint64_t switch_ns{};
    void receive(const RoutedFrame& f,Decision d) override {
        ledger.frame("receive",f,to_string(d),f.decision_ns);
        if(held && !pending_seen && f.origin.source_id==1 && d==Decision::accepted){
            pending_seen=true;std::cerr<<"VLG_SLOT_PENDING"<<std::endl;
        }
    }
    void transition(std::uint32_t route,std::uint32_t from,std::uint32_t to,const char* why,std::uint64_t at) override {
        ledger.transition(route,from,to,why,at);
        if(held && from==1 && to==2){switched=true;switch_ns=at;}
    }
    void outcome(const RoutedFrame& f,FrameOutcome o,std::uint64_t at) override {
        ledger.frame("terminal",f,to_string(o),at);
        if(held && switched && at==switch_ns && f.origin.source_id==1 &&
            (o==FrameOutcome::expired_in_queue||o==FrameOutcome::standby_discarded)){
            retired=true;std::cerr<<"VLG_SLOT_RETIRED"<<std::endl;
        }
        if(retired && !backup_sent && f.origin.source_id==2 && o==FrameOutcome::forwarded){
            backup_sent=true;std::cerr<<"VLG_BACKUP_FORWARDED"<<std::endl;
        }
    }
};
}
int main(int argc,char** argv) try {
    using namespace vlg;using namespace vlg_app;
    const auto marker=env("VLG_TEST_HOLD_FILE","");
    if(marker.empty())throw std::invalid_argument("missing test marker");
    auto t=load_routes(env("VLG_ROUTES",""));
    header();rclcpp::init(argc,argv,rclcpp::InitOptions{},rclcpp::SignalHandlerOptions::None);signals();
    {
        auto node=std::make_shared<rclcpp::Node>("vlg_test_pending_slot");
        Ros2Egress out(node,t);Sink sink;GatewayEngine engine(out,sink,t);std::mutex lock;
        SomeIpIngress in(t);engine.step(mono_ns());
        in.start([&](const IngressPacket& p){
            if(p.payload.empty()||p.payload.size()>192)return;
            auto f=decode({reinterpret_cast<const char*>(p.payload.data()),p.payload.size()});
            if(!f)return;
            std::lock_guard<std::mutex> guard(lock);
            engine.accept(p.route_id,p.source_id,*f,p.arrival_ns,mono_ns());
        });
        bool matched=false,armed=false;
        while(!exit_requested) {
            in.check_health();
            {
                std::lock_guard<std::mutex> guard(lock);
                if(!matched && out.matched_fix_readers(1)>0){matched=true;std::cerr<<"VLG_DDS_MATCHED"<<std::endl;}
                if(!armed && std::filesystem::exists(marker)){armed=true;sink.held=true;}
                if(sink.held && sink.retired)sink.held=false;
                if(!sink.held)engine.step(mono_ns());
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        in.stop();engine.drain(mono_ns());finish_logs();
        if(!sink.retired||!sink.backup_sent||out.auxiliary_errors())throw std::runtime_error("interleave not observed");
    }
    rclcpp::shutdown();return 0;
} catch(const std::exception& e){if(rclcpp::ok())rclcpp::shutdown();std::cerr<<e.what()<<'\n';return 1;}
