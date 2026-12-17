#pragma once

#include <vlg/timeline.hpp>
#include <array>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>

namespace vlg::telemetry {

inline constexpr std::size_t max_streams = 32;
inline constexpr std::size_t max_datagram = 192;

// The same allowlist is applied to both configured names and incoming frames.
inline bool valid_stream(std::string_view name) noexcept {
    if (name.empty() || name.size() > 32 || name.front() < 'a' || name.front() > 'z') return false;
    for (char c : name) {
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_')) return false;
    }
    return true;
}

inline bool parse_u64(std::string_view s, std::uint64_t& out) noexcept {
    if (s.empty() || s.size() > 20) return false;
    const auto res = std::from_chars(s.data(), s.data() + s.size(), out);
    return res.ec == std::errc{} && res.ptr == s.data() + s.size();
}

struct ScalarSample {
    std::string stream;
    SampleIdentity id{};
    double value{};
};

inline std::optional<ScalarSample> decode_scalar(std::string_view bytes) {
    if (bytes.empty() || bytes.size() > max_datagram) return std::nullopt;
    for (const unsigned char ch : bytes) {
        if (ch < 32 || ch > 126) return std::nullopt;
    }
    std::array<std::string_view, 6> parts;
    for (auto& part : parts) {
        const auto first = bytes.find_first_not_of(' ');
        if (first == std::string_view::npos) return std::nullopt;
        bytes.remove_prefix(first);
        const auto end = bytes.find(' ');
        part = bytes.substr(0, end);
        bytes.remove_prefix(part.size());
    }
    ScalarSample frame;
    if (bytes.find_first_not_of(' ') != std::string_view::npos ||
        parts[0] != "VTL1" || !valid_stream(parts[1]) ||
        !parse_u64(parts[2], frame.id.epoch) || !parse_u64(parts[3], frame.id.sequence) ||
        !parse_u64(parts[4], frame.id.captured_ns)) return std::nullopt;
    auto value = parts[5];
    // The v1 decimal reader also accepted an explicit leading plus.
    if (!value.empty() && value.front() == '+') {
        value.remove_prefix(1);
        if (value.empty() || value.front() == '-') return std::nullopt;
    }
    const auto number = std::from_chars(value.data(), value.data() + value.size(), frame.value);
    if (number.ec != std::errc{} || number.ptr != value.data() + value.size() ||
        !std::isfinite(frame.value)) return std::nullopt;
    frame.stream = parts[1];
    return frame;
}

}  // namespace vlg::telemetry
