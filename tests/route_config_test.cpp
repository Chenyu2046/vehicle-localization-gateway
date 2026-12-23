#include <vlg/route_config.hpp>
#include <stdexcept>
#include <iterator>
using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
int main() {
    RouteTable base;
    CHECK(base.routes.size()==1 && base.routes[0].sources[0].service==100 &&
          base.routes[0].sources[0].instance==50 && base.routes[0].egress.fix_topic=="/vlg/fix");
    auto t=load_routes(VLG_TEST_ROUTES);
    CHECK(t.routes.size()==2 && t.routes[0].failover.enabled && t.routes[0].sources.size()==2);
    CHECK(t.routes[1].rate_limit_hz==50 && t.routes[0].egress.fix_type==FixType::navsatfix);
    std::ifstream f(VLG_TEST_ROUTES); std::string text{std::istreambuf_iterator<char>(f),{}};
    auto reject=[&](std::string before,std::string after) {
        auto bad=text; auto pos=bad.find(before); CHECK(pos!=std::string::npos); bad.replace(pos,before.size(),after);
        bool threw=false; try{(void)parse_routes(bad);}catch(const std::invalid_argument&){threw=true;} CHECK(threw);
    };
    reject("\"route_id\": 2","\"route_id\": 1"); reject("high_rate_telemetry","gnss_primary_nav");
    reject("\"instance\": 51","\"instance\": 50"); reject("\"role\": \"backup\"","\"role\": \"primary\"");
    reject("\"source_id\": 2","\"source_id\": 1"); reject("\"deadline_ms\": 200","\"deadline_ms\": 0");
    reject("\"deadline_ms\": 200","\"deadline_ms\": 10001"); reject("\"enabled\": true","\"enabled\": false");
    reject("per_route_isolated","unbounded"); reject("\"schema_version\": 1","\"schema_version\": 2");
    reject("navsatfix","vlg1_string"); reject("/vehicle/gnss/fix","/vehicle/gnss/health");
    reject("\"rate_limit_hz\": 50","\"rate_limt_hz\": 50");
}
