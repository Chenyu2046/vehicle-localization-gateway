// Minimal independent check of the timed condition-variable protocol used by
// the runtime and audit writer. No gateway, networking, or custom lock code.
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>
int main(){
    std::mutex m;std::condition_variable c;bool done=false;
    std::unique_lock<std::mutex> lock(m);
    std::thread worker([&]{std::lock_guard<std::mutex> guard(m);done=true;c.notify_one();});
    bool ok=c.wait_for(lock,std::chrono::seconds(2),[&]{return done;});
    lock.unlock();worker.join();return ok?0:1;
}
