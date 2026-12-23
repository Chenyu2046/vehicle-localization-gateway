#pragma once
#include <cstdint>
#include <limits>
#include <string>

namespace vlg {

enum class Stage : unsigned {
    stationary = 1,
    freeze     = 2,
    restart    = 3,
    late_old   = 4,
    pressure   = 5,
    telemetry  = 6,
    failover   = 7
};

// 原始上游数据源身份：每个输入源独立维护自己的 epoch 与 sequence
struct SourceIdentity {
    std::uint32_t source_id{0};   // 逻辑源编号（如 1=primary, 2=backup）
    std::uint64_t epoch{0};       // 源进程启动代次
    std::uint64_t sequence{0};    // 源单调采集序号
};

struct Sample {
    std::uint64_t epoch{0};
    std::uint64_t sequence{0};
    std::uint64_t captured_ns{0}; // 源端真实采集时刻（steady_clock ns），全链路不可改写
    double latitude{0.0};
    double longitude{0.0};
    double altitude_m{std::numeric_limits<double>::quiet_NaN()}; // 未知高度必须为 NaN
};

// 网关内部与输出侧使用的路由帧：分离“来源身份”与“网关逻辑输出身份”
struct RoutedFrame {
    std::uint32_t route_id{0};
    SourceIdentity origin{};

    // 网关输出身份：同一逻辑路由下严格单调，供下游消费端 use_gate 做去重与乱序防护
    std::uint64_t gateway_epoch{1};   // 网关进程启动代次（或路由重置代次）
    std::uint64_t output_sequence{0}; // 逻辑路由单调递增输出序号

    std::uint64_t captured_ns{0};     // 原样保留源端采集时间，计算 TTL 与端到端年龄
    std::uint64_t arrival_ns{0};      // Ingress 回调收到字节的时间（锁外记录）
    std::uint64_t decision_ns{0};     // 网关串行状态机执行判定时刻（锁内记录）

    double latitude{0.0};
    double longitude{0.0};
    double altitude_m{std::numeric_limits<double>::quiet_NaN()};
    Stage stage{Stage::stationary};
};

// 样本经网关接受后的互斥最终去向（用于严格样本守恒审计）
enum class FrameOutcome {
    forwarded,              // 成功发布到下游 Egress
    superseded,             // 在 LatestMailbox 中被同通道更新样本覆盖
    expired_in_queue,       // 出槽发布前已超出 TTL
    standby_discarded,      // 备源样本健康，但当前活跃源为主源，按策略不对外转发
    rate_limited_discarded, // 命中通道限频降采样而被丢弃
    position_inconsistent,  // 切源位置一致性检查失败（P1）
    shutdown_discarded,     // 优雅停机结算时未发布的在途候选帧
    publish_failed          // Egress 发布调用异常/失败
};

constexpr const char* to_string(FrameOutcome o) noexcept {
    switch (o) {
    case FrameOutcome::forwarded: return "forwarded";
    case FrameOutcome::superseded: return "superseded";
    case FrameOutcome::expired_in_queue: return "expired_in_queue";
    case FrameOutcome::standby_discarded: return "standby_discarded";
    case FrameOutcome::rate_limited_discarded: return "rate_limited_discarded";
    case FrameOutcome::position_inconsistent: return "position_inconsistent";
    case FrameOutcome::shutdown_discarded: return "shutdown_discarded";
    case FrameOutcome::publish_failed: return "publish_failed";
    }
    return "unknown";
}

inline Sample output_sample(const RoutedFrame& f) noexcept {
    return {f.gateway_epoch, f.output_sequence, f.captured_ns,
            f.latitude, f.longitude, f.altitude_m};
}

} // namespace vlg
