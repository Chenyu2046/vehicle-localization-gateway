#pragma once
#include <vlg/route_config.hpp>
#include <vlg/someip.hpp>
namespace vlg_app {
inline vlg::SomeIpServiceBinding binding(const vlg::RouteConfig& r,const vlg::EndpointConfig& e) {
    return {r.route_id,e.source_id,e.service,e.instance,e.event,e.eventgroup,e.major,e.minor};
}
inline std::vector<vlg::SomeIpServiceBinding> bindings(const vlg::RouteTable& t) {
    std::vector<vlg::SomeIpServiceBinding> result;
    for(const auto& r:t.routes) for(const auto& e:r.sources) result.push_back(binding(r,e));
    return result;
}
}
