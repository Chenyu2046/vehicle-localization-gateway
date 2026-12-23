#pragma once
#include "app_support.hpp"
namespace vlg_app {
// Explicit opt-in routed ledger, on the same off-data-path writer as the
// seven-column legacy CSV. A sink handle never owns application/ROS objects.
class RoutedAudit {
public:
    explicit RoutedAudit(const std::string& path):enabled_(!path.empty()){
        if(enabled_)audit_stream().attach(path);
    }
    void frame(const char* kind,const vlg::RoutedFrame& f,const char* result,std::uint64_t at){
        if(!enabled_)return;
        AuditRecord r;r.type=CsvRecord::routed;r.frame=f;r.at=at;
        AuditRecord::set(r.kind,kind);AuditRecord::set(r.reason,result);audit_stream().record(r);
    }
    void transition(std::uint32_t route,std::uint32_t from,std::uint32_t to,const char* reason,std::uint64_t at){
        if(!enabled_)return;
        AuditRecord r;r.type=CsvRecord::transition;r.at=at;r.frame.route_id=route;r.frame.gateway_epoch=0;
        r.from=from;r.to=to;AuditRecord::set(r.reason,reason);audit_stream().record(r);
    }
private:bool enabled_;
};
}
