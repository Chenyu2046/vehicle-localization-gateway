#include <vsomeip/vsomeip.hpp>
#include <atomic>
#include <chrono>
#include <csignal>
#include <iostream>
#include <thread>

namespace { volatile std::sig_atomic_t quit=0; void stop(int) {quit=1;} }
int main() {
    auto app=vsomeip::runtime::get()->create_application("vlg-router");
    if(!app || !app->init()) return 1;
    app->register_state_handler([](vsomeip::state_type_e s){
        if(s==vsomeip::state_type_e::ST_REGISTERED) std::cerr<<"VLG_ROUTER_STARTED"<<std::endl;
    });
    std::signal(SIGINT,stop);std::signal(SIGTERM,stop);
    std::atomic<bool> finished{false};
    std::thread t([&]{app->start();finished=true;});
    while(!quit && !finished.load()) std::this_thread::sleep_for(std::chrono::milliseconds(10));
    app->stop();t.join();return quit?0:1;
}
