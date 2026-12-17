#include <vlg/telemetry.hpp>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <string>

namespace {
#define CHECK(expr) do { if (!(expr)) { std::cerr << __LINE__ << ": " #expr "\n"; std::exit(1); } } while (0)
}

int main() {
    using namespace vlg;
    using namespace vlg::telemetry;
    auto frame = decode_scalar("VTL1 odom_speed 1 0 40 0");
    CHECK(frame && frame->stream == "odom_speed" && frame->id.captured_ns == 40 && frame->value == 0);
    frame = decode_scalar("VTL1 oven_temp 73 11 50 -1.25e2");
    CHECK(frame && frame->id.epoch == 73 && frame->id.sequence == 11 && frame->value == -125);
    frame = decode_scalar("  VTL1  oven_temp  73  11  50  +1.25e2  ");
    CHECK(frame && frame->value == 125);
    CHECK(!decode_scalar("VTL1 oven_temp 73 11 50 +-2"));
    CHECK(!decode_scalar("VTL1 oven_temp 73 11 50 1e-9999"));
    CHECK(!decode_scalar("VTL1 robot-speed 1 0 10 0"));
    CHECK(!decode_scalar("VTL1 7track 1 0 10 0"));
    CHECK(!decode_scalar("VTL1 odom_speed 1 0 10 nan"));
    CHECK(!decode_scalar("VTL1 odom_speed 1 0 10 1e9999"));
    CHECK(!decode_scalar("VTL1 odom_speed 1 0 10 15kg"));
    CHECK(!decode_scalar("VTL1 odom_speed -1 0 10 0"));
    CHECK(!decode_scalar("VTL1 odom_speed 18446744073709551616 0 10 0"));
    CHECK(!decode_scalar("VTL1 odom_speed 18446744073709551615 0 10 0 extra"));
    CHECK(!decode_scalar("VTL1 odom_speed 1 0 10 0\n"));
    CHECK(!decode_scalar(std::string("VTL1 odom_speed 1 0 10 0") + std::string(max_datagram, ' ')));
    CHECK(decode_scalar("VTL1 odom_speed 18446744073709551615 0 10 0"));

    TimelineGate odometry(10);
    TimelineGate temperature(50);
    CHECK(odometry.stale(39));
    CHECK(odometry.observe({1, 0, 40}, 40) == Decision::accepted);
    CHECK(temperature.observe({1, 0, 40}, 40) == Decision::accepted);
    CHECK(odometry.observe({1, 0, 40}, 49) == Decision::duplicate);
    CHECK(!odometry.stale(49));
    CHECK(odometry.stale(50));
    CHECK(!temperature.stale(50));
    CHECK(odometry.observe({900, 0, 41}, 51) == Decision::expired);
    CHECK(odometry.observe({900, 0, 52}, 51) == Decision::invalid);
    CHECK(odometry.observe({1, 1, 51}, 51) == Decision::accepted);
    CHECK(odometry.observe({2, 0, 52}, 52) == Decision::accepted);
    CHECK(odometry.observe({2, 2, 51}, 52) == Decision::out_of_order);
    CHECK(odometry.observe({1, 999, 53}, 53) == Decision::older_epoch);
    CHECK(odometry.observe({2, 1, 53}, 53) == Decision::accepted);
    CHECK(odometry.stale(52));  // time is now before the most recent capture
}
