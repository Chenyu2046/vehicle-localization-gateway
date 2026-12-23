#pragma once
#include <atomic>
#include <cstdint>
#include <utility>

namespace vlg {
// The primary DDS write is the point of publication. An optional
// diagnostic write cannot undo it or change the terminal outcome.
class AuxiliaryPublish {
public:
    template<class Write> void observe(Write&& write) noexcept {
        try { std::forward<Write>(write)(); }
        catch (...) { errors_.fetch_add(1, std::memory_order_relaxed); }
    }
    std::uint64_t errors() const noexcept {return errors_.load(std::memory_order_relaxed);}
private:
    std::atomic<std::uint64_t> errors_{0};
};
}
