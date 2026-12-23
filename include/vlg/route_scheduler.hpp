#pragma once
#include <vlg/mailbox.hpp>
#include <vlg/route_config.hpp>
#include <vlg/types.hpp>
#include <algorithm>
#include <deque>
#include <unordered_map>

namespace vlg {
// Single consumer and serialized producers. There is no sleep or wall-clock
// dependency here: frozen-clock tests exercise the same policy as the gateway.
class RouteScheduler {
public:
    explicit RouteScheduler(const RouteTable& table, std::size_t fifo_capacity=256)
        : mode_(table.mode), budget_(table.critical_burst_budget), fifo_capacity_(fifo_capacity) {
        if(!budget_ || !fifo_capacity_) throw std::invalid_argument("zero scheduling bound");
        for(const auto& r:table.routes) {
            if(!index_.emplace(r.route_id,slots_.size()).second) throw std::invalid_argument("duplicate route");
            slots_.emplace_back();
            (r.critical?critical_:normal_).push_back(slots_.size()-1);
        }
    }
    // Both modes use drop-oldest when their respective bound is reached, and
    // the caller assigns a single superseded outcome to each evicted frame.
    std::optional<RoutedFrame> offer(RoutedFrame f) {
        auto idx=index_.at(f.route_id);
        if(mode_==ScheduleMode::shared_fifo) {
            std::optional<RoutedFrame> old;
            if(fifo_.size()==fifo_capacity_) { old=std::move(fifo_.front()); fifo_.pop_front(); }
            fifo_.push_back(std::move(f)); return old;
        }
        auto old=slots_[idx].replace(std::move(f));
        if(!old) ++occupied_;
        return old;
    }
    std::optional<RoutedFrame> next() {
        if(mode_==ScheduleMode::shared_fifo) {
            if(fifo_.empty()) return {};
            auto f=std::move(fifo_.front()); fifo_.pop_front(); return f;
        }
        auto take=[&](const std::vector<std::size_t>& tier,std::size_t& cursor) -> std::optional<RoutedFrame> {
            for(std::size_t n=0;n<tier.size();++n) {
                auto i=cursor; cursor=(cursor+1)%tier.size();
                if(auto f=slots_[tier[i]].take()) { --occupied_; return f; }
            }
            return {};
        };
        if(critical_streak_>=budget_) {
            if(auto f=take(normal_,normal_cursor_)) { critical_streak_=0; return f; }
        }
        if(auto f=take(critical_,critical_cursor_)) {
            if(critical_streak_<budget_) ++critical_streak_;
            return f;
        }
        if(auto f=take(normal_,normal_cursor_)) { critical_streak_=0; return f; }
        return {};
    }
    // Used on source transitions. Unrelated routes and FIFO relative order
    // are unchanged. The callback must record a terminal outcome per removal.
    template<typename Fn>
    void remove_source(std::uint32_t route,std::uint32_t source,Fn&& retire) {
        if(mode_==ScheduleMode::shared_fifo) {
            for(auto it=fifo_.begin();it!=fifo_.end();) {
                if(it->route_id==route && it->origin.source_id==source) {
                    retire(*it); it=fifo_.erase(it);
                } else ++it;
            }
            return;
        }
        auto& slot=slots_[index_.at(route)];
        if(auto f=slot.take()) {
            if(f->origin.source_id==source) { --occupied_; retire(*f); }
            else (void)slot.replace(std::move(*f));
        }
    }
    bool pending() const noexcept { return mode_==ScheduleMode::shared_fifo ? !fifo_.empty() : occupied_!=0; }
private:
    ScheduleMode mode_;
    std::uint32_t budget_, critical_streak_{0};
    std::size_t fifo_capacity_,occupied_{0},critical_cursor_{0},normal_cursor_{0};
    std::deque<RoutedFrame> fifo_;
    std::vector<LatestMailbox<RoutedFrame>> slots_;
    std::vector<std::size_t> critical_,normal_;
    std::unordered_map<std::uint32_t,std::size_t> index_;
};
} // namespace vlg
