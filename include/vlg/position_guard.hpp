#pragma once
#include <vlg/types.hpp>
#include <algorithm>
#include <cmath>
namespace vlg {
// Source-switch plausibility bound (not a localization estimator).
inline double separation_m(double lat0,double lon0,double lat1,double lon1) noexcept {
    constexpr double rad=3.14159265358979323846/180.0, radius=6371000.0;
    const auto sl=std::sin((lat1-lat0)*rad/2), so=std::sin((lon1-lon0)*rad/2);
    const auto h=std::clamp(sl*sl+std::cos(lat0*rad)*std::cos(lat1*rad)*so*so,0.,1.);
    return 2*radius*std::atan2(std::sqrt(h),std::sqrt(1-h));
}
inline bool plausible_handover(const RoutedFrame& last,const RoutedFrame& candidate,double speed,double margin) noexcept {
    if(candidate.captured_ns<last.captured_ns || !std::isfinite(speed)||!std::isfinite(margin)||speed<0||margin<0)
        return false;
    const auto elapsed=static_cast<double>(candidate.captured_ns-last.captured_ns)*1e-9;
    return separation_m(last.latitude,last.longitude,candidate.latitude,candidate.longitude)<=speed*elapsed+margin;
}
}
