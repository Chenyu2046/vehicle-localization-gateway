#include <vlg/async_logger.hpp>
#include <atomic>
#include <chrono>
#include <iostream>
#include <thread>
#include <vector>
#include <stdexcept>
using namespace std::chrono_literals;
using Log=vlg::AsyncLogger<unsigned>;
void check(bool ok,const char* msg){if(!ok)throw std::runtime_error(msg);}
struct Stall {
    std::mutex mu;std::condition_variable cv;bool entered=false,release=false;
    bool wait(){std::unique_lock<std::mutex> l(mu);entered=true;cv.notify_all();cv.wait(l,[&]{return release;});return true;}
    void ready(){std::unique_lock<std::mutex> l(mu);check(cv.wait_for(l,2s,[&]{return entered;}),"sink never entered");}
    void unblock(){std::lock_guard<std::mutex> l(mu);release=true;cv.notify_all();}
};
int main() try {
    for(bool strict:{false,true}){
        auto stall=std::make_shared<Stall>();
        Log log([stall](const unsigned*,std::size_t,auto){return stall->wait();},2,strict);
        check(log.submit(1),"first submit");stall->ready();
        check(log.submit(2)&&log.submit(3)&&!log.submit(4),"bounded queue");
        check(log.dropped()==1 && log.polluted()==strict && !log.write_error(),"mode semantics");
        check(!log.flush_blocking(1ms),"fence ignored blocked sink");
        stall->unblock();check(log.finish()==!strict,"strict completion");
        check(!log.submit(5),"late write");
    }
    {
        auto written=std::make_shared<std::vector<unsigned>>();
        Log log([written](const unsigned* e,std::size_t n,auto){written->insert(written->end(),e,e+n);return true;},4096,true);
        std::vector<std::thread> producers;
        for(unsigned id=0;id<4;++id)producers.emplace_back([id,&log]{for(unsigned i=0;i<500;++i)log.submit(id*1000+i);});
        for(auto& p:producers)p.join();
        check(log.flush_blocking() && log.finish() && written->size()==2000,"lost concurrent events");
        unsigned seen[4]{};for(auto v:*written)check(v%1000==seen[v/1000]++,"per-producer order changed");
    }
    {
        Log log([](auto,auto,auto)->bool{throw std::runtime_error("sink failed");},2);
        log.submit(7);check(!log.flush_blocking() && !log.finish() && log.write_error(),"lost I/O error");
    }
    {
        auto stall=std::make_shared<Stall>();
        Log log([stall](auto,auto,auto){return stall->wait();},2,true);log.submit(1);stall->ready();
        auto t=Log::Clock::now();check(!log.finish(20ms),"hung sink accepted");
        check(Log::Clock::now()-t<500ms && log.write_error(),"unbounded shutdown");
        stall->unblock();
    }
    return 0;
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
