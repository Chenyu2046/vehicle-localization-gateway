#pragma once

#include <vlg/someip.hpp>
#include <vlg/transport_iface.hpp>
#include <vlg/wire.hpp>

namespace vlg_app {
// Baseline endpoint adapter. Capture the receive timestamp before allocating,
// decoding or waiting on the gateway, not when the scheduler notices the item.
class SomeIpIngress final : public vlg::IIngress {
public:
    SomeIpIngress(std::uint32_t route=1,std::uint32_t source=1) : route_(route), source_(source) {}
    void start(PacketHandler handler) override {
        if (!handler) throw std::invalid_argument("missing ingress handler");
        receiver_.start([this,cb = std::move(handler)](const std::vector<std::uint8_t>& bytes) {
            const auto arrival = vlg::mono_ns();
            if (bytes.empty() || bytes.size() > vlg::max_someip_payload) return;
            cb({route_, source_, arrival, bytes});
        });
    }
    void check_health() const override { receiver_.check_health(); }
    void stop() override { receiver_.stop(); }
private:
    std::uint32_t route_,source_;
    vlg::SomeIpReceiver receiver_;
};
} // namespace vlg_app
