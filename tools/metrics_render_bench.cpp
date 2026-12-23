// Microbenchmark for formatting cost only, never a proxy for data-plane P99.
#include <vlg/metrics.hpp>
#include <chrono>
#include <iostream>
#include <string_view>
int main(int argc,char** argv) {
    if(argc!=2 && !(argc==3 && std::string_view(argv[2])=="--dump"))return 2;
    auto t=vlg::load_routes(argv[1]);vlg::MetricsRegistry m(t);
    vlg::RoutedFrame f{};f.route_id=1;f.origin.source_id=1;f.captured_ns=1000;
    for(unsigned i=0;i<200;++i){m.receive(f,vlg::Decision::accepted);m.outcome(f,vlg::FrameOutcome::forwarded,1000+20000*i);}
    if(argc==3){std::cout<<m.prometheus();return 0;}
    constexpr std::size_t warm=150,iterations=12000;
    std::size_t total=0;for(std::size_t i=0;i<warm;++i)total+=m.prometheus().size();
    const auto begin=std::chrono::steady_clock::now();
    for(std::size_t i=0;i<iterations;++i)total+=m.prometheus().size();
    const double ns=std::chrono::duration<double,std::nano>(std::chrono::steady_clock::now()-begin).count();
    std::cout<<iterations<<','<<total<<','<<ns/iterations<<'\n';
}
