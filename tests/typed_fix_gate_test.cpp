#include <vlg/typed_fix_gate.hpp>
#include <stdexcept>
#define CHECK(c) do{if(!(c))throw std::runtime_error(#c);}while(false)
int main(){
    vlg::CaptureClock clock{10000000000ULL,-300000000};auto stamp=clock.convert(10000000050ULL);
    CHECK(stamp && clock.to_steady(*stamp)==10000000050ULL);
    CHECK(!clock.to_steady({0,1000000000U}));
    vlg::CaptureClock zero{0,0};CHECK(!zero.to_steady({-1,0}));
    vlg::CaptureClock top{UINT64_MAX,INT64_MIN};CHECK(!top.to_steady({0,0}));
    vlg::TypedFixGate gate(100);using D=vlg::Decision;
    CHECK(gate.observe({},0,true,0,0)==D::invalid);
    CHECK(gate.observe(90,100,false,0,0)==D::invalid);
    CHECK(gate.observe(90,100,true,90,180)==D::accepted);
    CHECK(gate.observe(90,102,true,0,0)==D::duplicate);
    CHECK(gate.observe(89,101,true,0,0)==D::out_of_order);
    CHECK(gate.observe(120,110,true,0,0)==D::invalid);
    CHECK(gate.observe(110,210,true,0,0)==D::expired);
    CHECK(gate.observe(120,130,true,91,0)==D::invalid);
    CHECK(gate.observe(120,130,true,0,0)==D::accepted);
}
