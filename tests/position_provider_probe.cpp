// A measured, test-only GNSS trajectory for the backup provider. Far -> near
// is selected by the supervisor; every fix gets its own real acquisition time.
#include "../src/app_support.hpp"
#include "../src/someip_binding.hpp"
#include <filesystem>
#include <thread>
int main() try {
    using namespace vlg;using namespace vlg_app;using namespace std::chrono_literals;
    header();signals();
    auto routes=load_routes(env("VLG_ROUTES",""));const auto& r=routes.routes.front();
    SomeIpProviderOptions opts;opts.binding=binding(r,r.sources.at(1));opts.application_name="vlg-backup";
    const auto marker=env("VLG_TEST_NEAR_FILE","");if(marker.empty())return 2;
    SomeIpProvider provider(opts);provider.start();if(!provider.wait_ready(8s))return 3;
    std::uint64_t seq=0;
    while(!exit_requested) {
        const bool near=std::filesystem::exists(marker);
        Frame f{{1,seq,mono_ns(),near?30.573095:30.577595,104.066443},Stage::failover};
        const auto b=encode(f);const auto at=mono_ns();provider.publish(std::vector<std::uint8_t>(b.begin(),b.end()));
        log("send",f,"fresh",at);
        if(++seq==3)std::cerr<<"VLG_TEST_BACKUP_READY"<<std::endl;
        std::this_thread::sleep_for(20ms);
    }
    provider.stop();finish_logs();return 0;
} catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
