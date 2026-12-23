#pragma once
#include <vlg/wire.hpp>
#include <fstream>
#include <stdexcept>
#include <string>

namespace vlg_app {
// Optional lab evidence for PROCESS death, not a claim about host power loss.
// Flush each intent to the kernel before exposing bytes to vSomeIP. A killed
// single-threaded sender can have one unresolved final intent, never two.
class OfferJournal {
public:
    explicit OfferJournal(const std::string& path) {
        if(path.empty()) return;
        out_.exceptions(std::ios::failbit|std::ios::badbit);
        out_.open(path);
        out_<<"kind,at_ns,epoch,sequence,captured_ns,decision,stage\n"<<std::flush;
    }
    void before_publish(const vlg::Frame& f,const char* truth,std::uint64_t now) {
        if(!out_.is_open())return;
        out_<<"offer,"<<now<<','<<f.sample.epoch<<','<<f.sample.sequence<<','<<f.sample.captured_ns
            <<','<<truth<<','<<vlg::scenario(f.stage)<<'\n'<<std::flush;
    }
private:
    std::ofstream out_;
};
}
