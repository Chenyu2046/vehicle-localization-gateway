#include <vlg/metrics.hpp>
#include <iostream>
#include <thread>
#include <vector>
using namespace vlg;
void check(bool v,const char* m){if(!v)throw std::runtime_error(m);}
int main()try{
    RouteTable t;t.routes[0].sources.push_back(EndpointConfig{});t.routes[0].sources.back().source_id=2;
    MetricsRegistry m(t);RoutedFrame f;f.route_id=1;f.origin.source_id=1;f.captured_ns=300;
    m.receive(f,Decision::accepted);m.receive(f,Decision::duplicate);m.outcome(f,FrameOutcome::superseded,500);
    for(auto age:{1000000u,1000001u,500000001u})m.outcome(f,FrameOutcome::forwarded,f.captured_ns+age);
    m.transition(1,0,1,"primary_ok");m.transition(1,1,2,"primary_stale");
    HealthSnapshot h;h.route_id=1;h.active_source_id=2;h.state="degraded_backup";h.reason="primary_stale";m.health(h);
    auto item=[&](const char* s){check(m.prometheus(4).find(s)!=std::string::npos,s);};
    item("vlg_audit_dropped_total 4\n");item("vlg_received_total{route=\"1\",source=\"1\"} 2\n");
    item("reason=\"duplicate\"} 1\n");item("outcome=\"superseded\"} 1\n");
    item("reason=\"primary_stale\"} 1\n");item("vlg_active_source{route=\"1\"} 2\n");
    item("le=\"0.001\"} 1\n");item("le=\"0.005\"} 2\n");item("le=\"+Inf\"} 3\n");
    item("vlg_sample_age_seconds_sum{route=\"1\"} 0.502000002\n");
    check(m.health_json()=="{\"routes\":[{\"route\":1,\"state\":\"degraded_backup\",\"active_source\":2,\"reason\":\"primary_stale\"}]}\n","health");
    h.reason="unbounded user key";m.health(h);check(m.health_json().find("unbounded")==std::string::npos,"label injection");
    std::vector<std::thread> work;
    for(int i=0;i<4;++i)work.emplace_back([&]{for(int n=0;n<10000;++n)m.receive(f,Decision::accepted);});
    for(int i=0;i<100;++i)check(!m.prometheus().empty(),"concurrent scrape failed");
    for(auto& th:work)th.join();
    item("vlg_received_total{route=\"1\",source=\"1\"} 40002\n");
    f.origin.source_id=42;m.receive(f,Decision::accepted);check(m.prometheus().find("source=\"42\"")==std::string::npos,"unbounded source");
    return 0;
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
