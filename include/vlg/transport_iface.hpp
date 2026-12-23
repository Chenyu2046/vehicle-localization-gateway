#pragma once
#include <vlg/types.hpp>
#include <vlg/freshness.hpp>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace vlg {

struct IngressPacket {
    std::uint32_t route_id{0};
    std::uint32_t source_id{0};
    std::uint64_t arrival_ns{0};
    std::vector<std::uint8_t> payload;
};

class IIngress {
public:
    using PacketHandler = std::function<void(const IngressPacket&)>;
    virtual ~IIngress() = default;
    virtual void start(PacketHandler handler) = 0;
    virtual void check_health() const = 0;
    virtual void stop() = 0;
};

struct HealthSnapshot {
    std::uint32_t route_id{0};
    std::string state;         // "waiting" | "valid" | "degraded_backup" | "stale" | "unverified"
    std::uint32_t active_source_id{0};
    std::string reason;        // "init" | "primary_ok" | "primary_stale" | "backup_failed" | ...
    bool has_last_frame{false};
    RoutedFrame last_frame{};
};

class IEgress {
public:
    virtual ~IEgress() = default;
    virtual bool publish_frame(const RoutedFrame& frame) = 0;
    virtual void publish_health(const HealthSnapshot& snapshot) = 0;
    virtual std::size_t matched_fix_readers(std::uint32_t route_id) const = 0;
    virtual std::size_t matched_health_readers(std::uint32_t route_id) const = 0;
};

class IAuditSink {
public:
    virtual ~IAuditSink() = default;
    virtual void receive(const RoutedFrame&, Decision) = 0;
    virtual void health(const HealthSnapshot&) {}
    virtual void transition(std::uint32_t, std::uint32_t, std::uint32_t, const char*, std::uint64_t) {}
    virtual void outcome(const RoutedFrame&, FrameOutcome, std::uint64_t now_ns) = 0;
};

} // namespace vlg
