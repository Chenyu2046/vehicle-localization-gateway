#pragma once
#include <vlg/capture_clock.hpp>
#include <vlg/freshness.hpp>
namespace vlg {
// Standard NavSatFix has a timestamp but no origin or logical output sequence.
// Apply time, validity and coordinate checks without fabricating such fields.
class TypedFixGate {
public:
    explicit TypedFixGate(std::uint64_t ttl):ttl_(ttl){if(!ttl)throw std::invalid_argument("zero TTL");}
    Decision observe(std::optional<std::uint64_t> capture,std::uint64_t use,bool fixed,double lat,double lon)noexcept {
        if(!fixed || !capture || *capture>use || !std::isfinite(lat) || !std::isfinite(lon) ||
           lat < -90 || lat > 90 || lon < -180 || lon > 180)return Decision::invalid;
        if(last_ && *last_==*capture)return Decision::duplicate;
        if(last_ && *last_>*capture)return Decision::out_of_order;
        if(use-*capture>=ttl_)return Decision::expired;
        last_=*capture;return Decision::accepted;
    }
private:std::uint64_t ttl_;std::optional<std::uint64_t> last_;
};
}
