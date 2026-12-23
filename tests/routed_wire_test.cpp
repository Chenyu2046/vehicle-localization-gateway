#include <vlg/wire.hpp>
#include <stdexcept>
using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
int main() {
    const char* text="VLG2 1 2 1 500 9 1 123 30.5 104.25 7";
    auto a=decode_routed(text);
    CHECK(a && a->origin.epoch==1 && a->origin.sequence==500 && a->output_sequence==1 &&
          a->gateway_epoch==9 && a->captured_ns==123 && a->stage==Stage::failover && std::isnan(a->altitude_m));
    CHECK(encode_routed(*a)==text && !decode(text));
    for(auto s:{"VLG2 4294967296 2 1 2 5 6 100 10 20 7","VLG2 1 2 3 4 5 6 7 10 20 8",
                "VLG2 1 2 3 4 5 6 7 nan 20 1","VLG2 1 2 3 4 5 6 7 10 20 1 extra",
                "VLG2 1 2 3 4 5 -2 7 10 20 1","VLG2 0 2 3 4 5 6 7 10 20 1",
                "VLG2 1 2 3 4 5 6 7 10 20\n1"}) CHECK(!decode_routed(s));
    FreshnessGate app(200);
    auto p=*a; p.origin={1,8,10000}; p.output_sequence=12;
    CHECK(app.observe(output_sample(p),130)==Decision::accepted);
    a->output_sequence=13; a->captured_ns=131;
    CHECK(app.observe(output_sample(*a),140)==Decision::accepted); // source epoch 8 -> 1
    CHECK(app.observe(output_sample(*a),145)==Decision::duplicate);
}
