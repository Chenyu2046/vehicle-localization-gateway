#include "app_support.hpp"
#include <vlg/telemetry.hpp>
#include <arpa/inet.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>
#include <algorithm>
#include <array>
#include <cerrno>
#include <iomanip>
#include <limits>
#include <locale>
#include <string_view>
#include <system_error>
#include <vector>

namespace {
using vlg::Decision;
using vlg::mono_ns;
using vlg::telemetry::ScalarSample;

struct Stream {
    std::string name;
    vlg::TimelineGate timeline;
    bool valid{false};
};

class UdpSocket {
public:
    UdpSocket() : fd_(::socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0)) {
        if (fd_ < 0) fail("socket");
    }
    ~UdpSocket() { ::close(fd_); }
    UdpSocket(const UdpSocket&) = delete;
    UdpSocket& operator=(const UdpSocket&) = delete;
    int fd() const noexcept { return fd_; }

    unsigned receive_buffer_bytes(unsigned request_kib) const {
        if (request_kib) {
            const int requested = static_cast<int>(request_kib * 1024U);
            if (::setsockopt(fd_, SOL_SOCKET, SO_RCVBUF, &requested, sizeof(requested)) < 0) {
                fail("setsockopt SO_RCVBUF");
            }
        }
        int actual{};
        socklen_t len = sizeof(actual);
        if (::getsockopt(fd_, SOL_SOCKET, SO_RCVBUF, &actual, &len) < 0) {
            fail("getsockopt SO_RCVBUF");
        }
        return static_cast<unsigned>(actual);
    }

    unsigned bind_loopback(unsigned port) const {
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_port = htons(static_cast<std::uint16_t>(port));
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (::bind(fd_, reinterpret_cast<sockaddr*>(&address), sizeof(address)) < 0) fail("bind");
        socklen_t len = sizeof(address);
        if (::getsockname(fd_, reinterpret_cast<sockaddr*>(&address), &len) < 0) fail("getsockname");
        return ntohs(address.sin_port);
    }
    [[noreturn]] static void fail(const char* operation) {
        throw std::system_error(errno, std::generic_category(), operation);
    }
private:
    int fd_;
};

using Streams = std::vector<Stream>;
constexpr auto ms_to_ns = 1000000ULL;

void health(const Stream& stream, const char* state, std::uint64_t now) {
    // Configured stream names are restricted to ASCII a-z, 0-9, underscore.
    std::cout << "{\"type\":\"health\",\"stream\":\"" << stream.name << "\",\"state\":\""
              << state << "\",\"at_ns\":" << now << "}\n";
}

void sample_output(const ScalarSample& frame, std::uint64_t now) {
    std::cout << "{\"type\":\"sample\",\"stream\":\"" << frame.stream << "\",\"epoch\":"
              << frame.id.epoch << ",\"sequence\":" << frame.id.sequence
              << ",\"captured_ns\":" << frame.id.captured_ns << ",\"at_ns\":" << now
              << ",\"value\":" << frame.value << "}\n";
}

void reject(const char* reason, std::uint64_t now, const ScalarSample* frame = nullptr) {
    std::cout << "{\"type\":\"reject\",\"reason\":\"" << reason << "\",\"at_ns\":" << now;
    if (frame) {
        std::cout << ",\"stream\":\"" << frame->stream << "\",\"epoch\":" << frame->id.epoch
                  << ",\"sequence\":" << frame->id.sequence;
    }
    std::cout << "}\n";
}

void poll_health(Streams& streams, std::uint64_t now) {
    for (auto& stream : streams) {
        if (stream.valid && stream.timeline.stale(now)) {
            stream.valid = false;
            health(stream, "stale", now);
        }
    }
}
}  // namespace

int main(int argc, char** argv) try {
    using namespace vlg::telemetry;
    if (argc < 3 || static_cast<std::size_t>(argc - 2) > max_streams) {
        throw std::invalid_argument("usage: vlg_telemetry PORT STREAM:TTL_MS [STREAM:TTL_MS ...]");
    }
    std::uint64_t port{};
    if (!parse_u64(argv[1], port) || port > 65535) throw std::invalid_argument("invalid port");
    Streams streams;
    streams.reserve(static_cast<std::size_t>(argc - 2));
    for (int i = 2; i < argc; ++i) {
        const std::string_view arg(argv[i]);
        const auto colon = arg.find(':');
        std::uint64_t ttl{};
        if (colon == std::string_view::npos || !valid_stream(arg.substr(0, colon)) ||
            !parse_u64(arg.substr(colon + 1), ttl) || ttl == 0 || ttl > 10000) {
            throw std::invalid_argument("invalid stream definition or TTL; use 1..10000 ms");
        }
        const auto name = arg.substr(0, colon);
        if (std::any_of(streams.begin(), streams.end(), [&](const auto& s) { return s.name == name; })) {
            throw std::invalid_argument("duplicate stream definition");
        }
        streams.push_back({std::string(name), vlg::TimelineGate(ttl * ms_to_ns)});
    }

    const auto rx_kib = vlg_app::amount("VLG_TELEMETRY_RX_KIB", "0", 0, 1024);
    if (rx_kib != 0 && rx_kib < 64) {
        throw std::invalid_argument("VLG_TELEMETRY_RX_KIB must be 0 or 64..1024");
    }
    vlg_app::signals();
    UdpSocket input;
    const auto receive_bytes = input.receive_buffer_bytes(rx_kib);
    const auto actual_port = input.bind_loopback(static_cast<unsigned>(port));
    std::cout.imbue(std::locale::classic());
    std::cout << std::setprecision(std::numeric_limits<double>::max_digits10);
    std::cout << "{\"type\":\"ready\",\"bind\":\"127.0.0.1\",\"port\":" << actual_port
              << ",\"udp_rx_buffer_bytes\":" << receive_bytes << "}\n";
    for (const auto& stream : streams) health(stream, "waiting", mono_ns());
    std::cout.flush();

    std::array<char, max_datagram> bytes{};
    while (!vlg_app::exit_requested.load(std::memory_order_relaxed)) {
        pollfd watched{input.fd(), POLLIN, 0};
        const int result = ::poll(&watched, 1, 10);
        if (result < 0 && errno == EINTR) continue;
        if (result < 0) UdpSocket::fail("poll");
        if (result > 0) {
            if (!(watched.revents & POLLIN)) throw std::runtime_error("UDP descriptor reported a poll error");
            const auto size = ::recv(input.fd(), bytes.data(), bytes.size(), MSG_TRUNC | MSG_DONTWAIT);
            if (size < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) {
                poll_health(streams, mono_ns());
                std::cout.flush();
                continue;
            }
            if (size < 0) UdpSocket::fail("recv");
            auto frame = (static_cast<std::size_t>(size) <= bytes.size())
                ? decode_scalar(std::string_view(bytes.data(), static_cast<std::size_t>(size))) : std::nullopt;
            const auto consumed_at = mono_ns();
            poll_health(streams, consumed_at);
            if (!frame) {
                reject("malformed", consumed_at);
            } else {
                const auto stream = std::find_if(streams.begin(), streams.end(),
                    [&](const auto& s) { return s.name == frame->stream; });
                if (stream == streams.end()) {
                    reject("unknown_stream", consumed_at, &*frame);
                } else {
                    const auto verdict = stream->timeline.observe(frame->id, consumed_at);
                    if (verdict != Decision::accepted) {
                        reject(vlg::to_string(verdict), consumed_at, &*frame);
                    } else {
                        sample_output(*frame, consumed_at);
                        if (!stream->valid) {
                            stream->valid = true;
                            health(*stream, "valid", consumed_at);
                        }
                    }
                }
            }
        } else {
            poll_health(streams, mono_ns());
        }
        std::cout.flush();
        if (!std::cout) throw std::runtime_error("JSONL output stream unavailable");
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << "telemetry: " << e.what() << '\n';
    return 1;
}
