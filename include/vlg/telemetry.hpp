#pragma once

#include <vlg/timeline.hpp>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <locale>
#include <optional>
#include <sstream>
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
    std::istringstream input{std::string(bytes)};
    input.imbue(std::locale::classic());
    ScalarSample frame;
    std::string version, epoch, seq, capture, value, extra;
    if (!(input >> version >> frame.stream >> epoch >> seq >> capture >> value) ||
        version != "VTL1" || !valid_stream(frame.stream) || (input >> extra) ||
        !parse_u64(epoch, frame.id.epoch) || !parse_u64(seq, frame.id.sequence) ||
        !parse_u64(capture, frame.id.captured_ns)) return std::nullopt;
    std::istringstream number(value);
    number.imbue(std::locale::classic());
    if (!(number >> frame.value) || number.peek() != std::char_traits<char>::eof() ||
        !std::isfinite(frame.value)) return std::nullopt;
    return frame;
}

}  // namespace vlg::telemetry
