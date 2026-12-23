#pragma once

#include <optional>
#include <utility>

namespace vlg {

// A single-owner slot; the route scheduler serializes access. Returning the
// previous item makes overwrites and shutdown visible to the audit ledger.
template <typename T>
class LatestMailbox {
public:
    [[nodiscard]] std::optional<T> replace(T next) {
        auto previous = take();
        current_.emplace(std::move(next));
        return previous;
    }

    [[nodiscard]] std::optional<T> take() {
        return std::exchange(current_, std::nullopt);
    }

    [[nodiscard]] bool empty() const noexcept { return !current_; }

private:
    std::optional<T> current_;
};

} // namespace vlg
