#pragma once

#include <vlg/someip.hpp>
#include <vlg/transport_iface.hpp>
#include <vlg/wire.hpp>

namespace vlg_app {
// Baseline endpoint adapter. Capture the receive timestamp before allocating,
// decoding or waiting on the gateway, not when the scheduler notices the item.
class SomeIpIngress final : public vlg::IIngress {
public:
    void start(PacketHandler handler) override {
        if (!handler) throw std::invalid_argument("missing ingress handler");
        receiver_.start([cb = std::move(handler)](const std::vector<std::uint8_t>& bytes) {
            const auto arrival = vlg::mono_ns();
            if (bytes.empty() || bytes.size() > vlg::max_someip_payload) return;
            cb({1, 1, arrival, bytes});
        });
    }
    void check_health() const override { receiver_.check_health(); }
    void stop() override { receiver_.stop(); }
private:
    vlg::SomeIpReceiver receiver_;
};
} // namespace vlg_app
