#pragma once
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <thread>
#include <vector>

namespace vlg {
// One consumer owns the sink. Producers never wait for a queue slot or perform
// I/O; only a fixed-size record is copied under the queue mutex.
template<class Event>
class AsyncLogger {
public:
    using Clock = std::chrono::steady_clock;
    using Deadline = Clock::time_point;
    using Writer = std::function<bool(const Event*, std::size_t, Deadline)>;
    explicit AsyncLogger(Writer writer, std::size_t capacity=16384, bool strict=false)
        : state_(std::make_shared<State>(std::move(writer), capacity, strict)),
          thread_(&AsyncLogger::work, state_) {}
    AsyncLogger(const AsyncLogger&) = delete;
    AsyncLogger& operator=(const AsyncLogger&) = delete;
    ~AsyncLogger() { finish(); }

    bool submit(const Event& e) {
        auto& s=*state_;
        std::lock_guard<std::mutex> l(s.mu);
        if(s.closed || s.failed.load()) return false;
        if(s.count==s.queue.size()) {s.dropped.fetch_add(1,std::memory_order_relaxed);return false;}
        s.queue[(s.head+s.count)%s.queue.size()]=e;
        ++s.count;++s.accepted;
        s.changed.notify_one();
        return true;
    }
    // A point-in-time fence: later concurrent submissions do not delay it.
    bool flush_blocking(std::chrono::milliseconds timeout=std::chrono::seconds(3)) {
        auto& s=*state_;
        std::unique_lock<std::mutex> l(s.mu);
        const auto target=s.accepted;
        if(!s.progress.wait_for(l,timeout,[&]{return s.written>=target || s.failed.load();}))return false;
        return !s.failed.load() && (!s.strict || s.dropped.load()==0);
    }
    // Single lifecycle owner calls finish after producers have stopped. Writer
    // must own its dependencies (not borrow stack objects): a hung OS sink
    // cannot hold the caller forever or access destroyed reactor/app state.
    bool finish(std::chrono::milliseconds timeout=std::chrono::seconds(3)) noexcept {
        auto& s=*state_;
        const auto deadline=Clock::now()+timeout;
        {
            std::unique_lock<std::mutex> l(s.mu);
            if(!thread_.joinable())return s.done && !s.failed && (!s.strict || !s.dropped);
            s.closed=true;s.deadline=deadline;s.changed.notify_one();
            if(!s.progress.wait_until(l,deadline,[&]{return s.done;})){
                s.failed=true;s.progress.notify_all();s.changed.notify_one();
                thread_.detach();return false;
            }
        }
        thread_.join();
        return !s.failed && (!s.strict || !s.dropped);
    }
    std::uint64_t dropped() const noexcept {return state_->dropped.load(std::memory_order_relaxed);}
    bool write_error() const noexcept {return state_->failed.load();}
    bool polluted() const noexcept {return write_error() || (state_->strict && dropped()!=0);}
private:
    struct State {
        State(Writer w, std::size_t n, bool checked):sink(std::move(w)),queue(n),strict(checked) {
            if(n==0 || !sink)throw std::invalid_argument("audit queue requires storage and writer");
        }
        Writer sink;
        std::vector<Event> queue;
        const bool strict;
        std::size_t head=0,count=0;
        std::uint64_t accepted=0,written=0;
        std::atomic<std::uint64_t> dropped{0};
        std::atomic<bool> failed{false};
        std::mutex mu;std::condition_variable changed,progress;
        bool closed=false,done=false;Deadline deadline=Deadline::max();
    };
    static void work(std::shared_ptr<State> ptr) noexcept {
        auto& s=*ptr;std::array<Event,64> batch{};
        for(;;) {
            std::unique_lock<std::mutex> l(s.mu);
            s.changed.wait(l,[&]{return s.count||s.closed||s.failed.load();});
            if(s.failed.load() || (!s.count && s.closed))break;
            const auto n=std::min(batch.size(),s.count);
            for(std::size_t i=0;i<n;++i)batch[i]=s.queue[(s.head+i)%s.queue.size()];
            s.head=(s.head+n)%s.queue.size();s.count-=n;
            const auto deadline=std::min(s.deadline,Clock::now()+std::chrono::milliseconds(500));
            l.unlock();bool ok=false;
            try {ok=Clock::now()<deadline && s.sink(batch.data(),n,deadline);} catch(...){ok=false;}
            l.lock();
            if(ok)s.written+=n;else s.failed=true;
            s.progress.notify_all();
        }
        std::lock_guard<std::mutex> l(s.mu);s.done=true;s.progress.notify_all();
    }
    std::shared_ptr<State> state_;
    std::thread thread_;
};
} // namespace vlg
