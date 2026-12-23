#pragma once
#include "app_support.hpp"
#include <fstream>
namespace vlg_app {
// Independent of the seven-column compatibility CSV. A closed reader does not
// mutate counts. Enable this ledger explicitly for routed identity experiments.
class RoutedAudit {
public:
    explicit RoutedAudit(const std::string& path) {
        if(path.empty()) return;
        file_.exceptions(std::ios::badbit|std::ios::failbit);
        file_.open(path,std::ios::trunc);
        file_<<"kind,at_ns,route,source,origin_epoch,origin_seq,captured_ns,gateway_epoch,out_seq,arrival_ns,decision_ns,outcome,previous_source,active_source\n";
    }
    void frame(const char* kind,const vlg::RoutedFrame& f,const char* result,std::uint64_t at) {
        if(!file_.is_open()) return;
        std::lock_guard<std::mutex> l(mu_);
        file_<<kind<<','<<at<<','<<f.route_id<<','<<f.origin.source_id<<','<<f.origin.epoch<<','<<f.origin.sequence<<','
             <<f.captured_ns<<','<<f.gateway_epoch<<','<<f.output_sequence<<','<<f.arrival_ns<<','<<f.decision_ns<<','<<result<<",0,0\n";
    }
    void transition(std::uint32_t route,std::uint32_t from,std::uint32_t to,const char* reason,std::uint64_t at) {
        if(!file_.is_open()) return;
        std::lock_guard<std::mutex> l(mu_);
        file_<<"transition,"<<at<<','<<route<<",0,0,0,0,0,0,0,0,"<<reason<<','<<from<<','<<to<<'\n';
    }
    void flush() {if(file_.is_open()){std::lock_guard<std::mutex> l(mu_);file_.flush();}}
private:
    std::mutex mu_;
    std::ofstream file_;
};
}
