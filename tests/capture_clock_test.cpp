#include <vlg/capture_clock.hpp>
#include <stdexcept>
#define CHECK(x) do{if(!(x))throw std::runtime_error(#x);}while(false)
int main() {
    vlg::CaptureClock a{2000000000,5000000000};auto s=a.convert(500000000);
    CHECK(s && s->sec==3 && s->nanosec==500000000);
    s=a.convert(4000000001);CHECK(s&&s->sec==7&&s->nanosec==1);
    vlg::CaptureClock pre{1000000001,0};s=pre.convert(0);CHECK(s&&s->sec==-2&&s->nanosec==999999999);
    vlg::CaptureClock max{0,INT64_MAX};CHECK(!max.convert(1));
    vlg::CaptureClock min{10,INT64_MIN};CHECK(!min.convert(0));
    CHECK(!a.convert(UINT64_MAX));vlg::CaptureClock ros_bound{0,2147483648000000000LL};CHECK(!ros_bound.convert(0));
}
