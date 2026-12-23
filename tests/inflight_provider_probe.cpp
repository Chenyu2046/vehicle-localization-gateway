// A test-only pause immediately AFTER actual vSomeIP publication and BEFORE
// the normal completion record, enabling deterministic SIGKILL at this seam.
#include "../src/app_support.hpp"
#include "../src/someip_binding.hpp"
#include "../src/offer_journal.hpp"
#include <thread>
int main() try {
    using namespace vlg;using namespace vlg_app;using namespace std::chrono_literals;
    header();signals();
    auto routes=load_routes(env("VLG_ROUTES",""));const auto& r=routes.routes.front();
    SomeIpProviderOptions opts;opts.binding=binding(r,r.sources.front());opts.application_name="vlg-primary";
    SomeIpProvider provider(opts);provider.start();if(!provider.wait_ready(8s))return 2;
    OfferJournal journal(env("VLG_OFFER_JOURNAL",""));
    for(unsigned i=0;i<2;++i) {
        const Frame f{{8,i,mono_ns(),30.,104.},Stage::failover};const auto body=encode(f);
        const auto at=mono_ns();journal.before_publish(f,"fresh",at);
        provider.publish(std::vector<std::uint8_t>(body.begin(),body.end()));
        if(i==1) {
            std::cerr<<"VLG_AFTER_PUBLISH_BEFORE_CONFIRM"<<std::endl;
            for(int tick=0;tick<400 && !exit_requested;++tick)std::this_thread::sleep_for(10ms);
            return 3; // harness has to kill after observing the actual consumer
        }
        log("send",f,"fresh",at);flush_logs();std::this_thread::sleep_for(30ms);
    }
    return 4;
} catch(const std::exception& ex){std::cerr<<ex.what()<<'\n';return 1;}
