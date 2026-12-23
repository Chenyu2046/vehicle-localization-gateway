#pragma once
#include <vlg/freshness.hpp>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <limits>
#include <locale>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>

namespace vlg {
inline const char* scenario(Stage s) {
    switch (s) {
    case Stage::stationary: return "stationary";
    case Stage::freeze: return "freeze";
    case Stage::restart: return "restart";
    case Stage::late_old: return "late_old";
    case Stage::pressure: return "pressure";
    case Stage::telemetry: return "telemetry";
    case Stage::failover: return "failover";
    }
    return "unknown";
}
struct Frame { Sample sample; Stage stage; };

inline std::uint64_t mono_ns() {
    return static_cast<std::uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count());
}

// Versioned ASCII payload, intentionally inspectable in ROS CLI and vSomeIP traces.
// Sample timestamps travel unchanged across both middleware boundaries.
inline std::string encode(const Frame& f) {
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << "VLG1 " << f.sample.epoch << ' ' << f.sample.sequence << ' ' << f.sample.captured_ns << ' '
        << std::setprecision(std::numeric_limits<double>::max_digits10)
        << f.sample.latitude << ' ' << f.sample.longitude << ' ' << static_cast<unsigned>(f.stage);
    return out.str();
}
inline std::optional<Frame> decode(std::string_view text) {
    if (text.size() < 12 || text.size() > 192) return std::nullopt;
    for (unsigned char c : text) {
        if (c < 32 || c > 126) return std::nullopt;
    }
    std::istringstream input{std::string(text)};
    input.imbue(std::locale::classic());
    std::string version, a, b, c, latitude, longitude, stage, extra;
    Frame f{};
    if (!(input >> version >> a >> b >> c >> latitude >> longitude >> stage) ||
        version != "VLG1" || stage.size() != 1 || stage[0] < '1' || stage[0] > '5' ||
        (input >> extra)) return std::nullopt;
    auto checked_coordinate = [](const std::string& token, double& value) {
        std::istringstream number{token};
        number.imbue(std::locale::classic());
        return bool(number >> value) && number.peek() == std::char_traits<char>::eof();
    };
    if (!checked_coordinate(latitude, f.sample.latitude) ||
        !checked_coordinate(longitude, f.sample.longitude)) return std::nullopt;
    auto checked_u64 = [](const std::string& s, std::uint64_t& u) {
        if (s.empty() || s.size() > 20) return false;
        u = 0;
        for (auto ch : s) {
            if (ch < '0' || ch > '9') return false;
            const auto digit = static_cast<unsigned>(ch - '0');
            if (u > (std::numeric_limits<std::uint64_t>::max() - digit) / 10) return false;
            u = u * 10 + digit;
        }
        return true;
    };
    if (!checked_u64(a, f.sample.epoch) || !checked_u64(b, f.sample.sequence) ||
        !checked_u64(c, f.sample.captured_ns) || !std::isfinite(f.sample.latitude) ||
        !std::isfinite(f.sample.longitude) || std::abs(f.sample.latitude) > 90 ||
        std::abs(f.sample.longitude) > 180) return std::nullopt;
    f.stage = static_cast<Stage>(stage[0] - '0');
    return f;
}
}
