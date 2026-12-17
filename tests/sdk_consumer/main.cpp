#include <vlg/telemetry.hpp>
#include <vlg/timeline.hpp>
#include <iostream>

int main() {
    constexpr std::uint64_t ms = 1000000;
    vlg::TimelineGate speed(100 * ms), temperature(500 * ms);
    const auto odom = vlg::telemetry::decode_scalar("VTL1 robot_speed 1 0 1000 0");
    const auto temp = vlg::telemetry::decode_scalar("VTL1 line_temp 1 0 1000 74.5");
    if (!odom || !temp ||
        speed.observe(odom->id, 1000) != vlg::Decision::accepted ||
        temperature.observe(temp->id, 1000) != vlg::Decision::accepted ||
        speed.observe(odom->id, 100 * ms + 1000) != vlg::Decision::duplicate ||
        !speed.stale(100 * ms + 1000) || temperature.stale(100 * ms + 1000)) {
        return 1;
    }
    std::cout << "Relocated SDK accepted both independent sensor streams\n";
}
