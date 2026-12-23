#pragma once
#include <chrono>
#include <cstdint>
#include <limits>
#include <optional>
namespace vlg {
struct CaptureStamp {std::int32_t sec;std::uint32_t nanosec;};
// One paired anchor per gateway, not one conversion using wall time per publish.
struct CaptureClock {
    std::uint64_t steady;
    std::int64_t unix_ns;
    static CaptureClock anchor() {
        using namespace std::chrono;
        auto a=duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
        auto wall=duration_cast<nanoseconds>(system_clock::now().time_since_epoch()).count();
        auto b=duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count();
        return {static_cast<std::uint64_t>(a+(b-a)/2),wall};
    }
    std::optional<CaptureStamp> convert(std::uint64_t capture) const noexcept {
        const bool later=capture>=steady;
        const auto absolute=later?capture-steady:steady-capture;
        constexpr auto hi=std::numeric_limits<std::int64_t>::max(),lo=std::numeric_limits<std::int64_t>::min();
        if(absolute>static_cast<std::uint64_t>(hi)) return {};
        const auto d=static_cast<std::int64_t>(absolute);
        if((later && unix_ns>hi-d)||(!later&&unix_ns<lo+d))return {};
        const auto ns=later?unix_ns+d:unix_ns-d;
        auto seconds=ns/1000000000;auto fraction=ns%1000000000;
        if(fraction<0){--seconds;fraction+=1000000000;}
        if(seconds<std::numeric_limits<std::int32_t>::min()||seconds>std::numeric_limits<std::int32_t>::max())return {};
        return CaptureStamp{static_cast<std::int32_t>(seconds),static_cast<std::uint32_t>(fraction)};
    }
};
}
