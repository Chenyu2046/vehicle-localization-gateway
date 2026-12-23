#pragma once
#include "someip_binding.hpp"
#include <vlg/transport_iface.hpp>
namespace vlg_app {
class SomeIpIngress final : public vlg::IIngress {
public:
    explicit SomeIpIngress(const vlg::RouteTable& routes) : receiver_(bindings(routes)) {}
    void start(PacketHandler cb) override {
        if(!cb) throw std::invalid_argument("missing ingress handler");
        receiver_.start_routed([cb=std::move(cb)](const auto& b,std::uint64_t arrival,const auto& bytes){
            cb({b.route_id,b.source_id,arrival,bytes});
        });
    }
    void check_health() const override {receiver_.check_health();}
    void stop() override {receiver_.stop();}
private:
    vlg::SomeIpReceiver receiver_;
};
}
