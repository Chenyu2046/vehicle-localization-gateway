#pragma once
#include <vlg/freshness.hpp>
#include <array>
#include <charconv>
#include <chrono>
#include <cmath>
#include <iomanip>
#include <limits>
#include <locale>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>

namespace vlg {
inline const char* scenario(Stage s) {
    switch(s) {
    case Stage::stationary: return "stationary";
    case Stage::freeze: return "freeze";
    case Stage::restart: return "restart";
    case Stage::late_old: return "late_old";
    case Stage::pressure: return "pressure";
    case Stage::telemetry: return "telemetry";
    case Stage::failover: return "failover";
    }
    return "unknown";
}
struct Frame { Sample sample; Stage stage; };
inline std::uint64_t mono_ns() {
    return static_cast<std::uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count());
}
namespace wire_detail {
template<std::size_t N> bool split(std::string_view s,std::array<std::string_view,N>& fields,std::size_t limit) {
    if(s.empty() || s.size()>limit) return false;
    std::size_t i=0,n=0;
    while(i<s.size()) {
        if(s[i]==' ') { ++i; continue; }
        if(n==N) return false;
        auto first=i;
        while(i<s.size() && s[i]!=' ') {
            auto c=static_cast<unsigned char>(s[i++]);
            if(c<33 || c>126) return false;
        }
        fields[n++]=s.substr(first,i-first);
    }
    return n==N;
}
template<typename UInt> bool number(std::string_view s,UInt& value) {
    const auto result=std::from_chars(s.data(),s.data()+s.size(),value);
    return result.ec==std::errc{} && result.ptr==s.data()+s.size();
}
inline bool coordinate(std::string_view s,double bound,double& value) {
    std::istringstream in{std::string(s)};
    in.imbue(std::locale::classic());
    return bool(in>>value) && in.peek()==std::char_traits<char>::eof() &&
           std::isfinite(value) && std::abs(value)<=bound;
}
inline bool stage(std::string_view s,Stage& stage) {
    if(s.size()!=1 || s[0]<'1' || s[0]>'7') return false;
    stage=static_cast<Stage>(s[0]-'0'); return true;
}
inline void geometry(std::ostream& out,double lat,double lon,Stage stage) {
    out<<std::setprecision(std::numeric_limits<double>::max_digits10)
       <<lat<<' '<<lon<<' '<<static_cast<unsigned>(stage);
}
}
inline std::string encode(const Frame& f) {
    std::ostringstream out; out.imbue(std::locale::classic());
    out<<"VLG1 "<<f.sample.epoch<<' '<<f.sample.sequence<<' '<<f.sample.captured_ns<<' ';
    wire_detail::geometry(out,f.sample.latitude,f.sample.longitude,f.stage); return out.str();
}
inline std::optional<Frame> decode(std::string_view s) {
    std::array<std::string_view,7> v{}; Frame f{};
    using namespace wire_detail;
    if(!split(s,v,192)||v[0]!="VLG1"||!number(v[1],f.sample.epoch)||!number(v[2],f.sample.sequence)||
       !number(v[3],f.sample.captured_ns)||!coordinate(v[4],90,f.sample.latitude)||
       !coordinate(v[5],180,f.sample.longitude)||!stage(v[6],f.stage)) return {};
    return f;
}
inline std::string encode_routed(const RoutedFrame& f) {
    std::ostringstream out; out.imbue(std::locale::classic());
    out<<"VLG2 "<<f.route_id<<' '<<f.origin.source_id<<' '<<f.origin.epoch<<' '<<f.origin.sequence
       <<' '<<f.gateway_epoch<<' '<<f.output_sequence<<' '<<f.captured_ns<<' ';
    wire_detail::geometry(out,f.latitude,f.longitude,f.stage); return out.str();
}
inline std::optional<RoutedFrame> decode_routed(std::string_view s) {
    std::array<std::string_view,11> v{}; RoutedFrame f{};
    using namespace wire_detail;
    if(!split(s,v,256)||v[0]!="VLG2"||!number(v[1],f.route_id)||!f.route_id||
       !number(v[2],f.origin.source_id)||!f.origin.source_id||!number(v[3],f.origin.epoch)||
       !number(v[4],f.origin.sequence)||!number(v[5],f.gateway_epoch)||!f.gateway_epoch||
       !number(v[6],f.output_sequence)||!number(v[7],f.captured_ns)||
       !coordinate(v[8],90,f.latitude)||!coordinate(v[9],180,f.longitude)||!stage(v[10],f.stage)) return {};
    return f;
}
} // namespace vlg
