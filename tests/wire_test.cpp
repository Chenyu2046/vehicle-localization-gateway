#include <vlg/wire.hpp>
#include <cstdlib>
#include <iostream>
#include <string>

void check(bool truth, const char* why) {
    if (!truth) { std::cerr << why << '\n'; std::exit(1); }
}
int main() {
    const vlg::Frame source{{1,0,995,30.573095,104.066443},vlg::Stage::freeze};
    const auto round = vlg::decode(vlg::encode(source));
    check(round && round->sample.epoch==1 && round->sample.sequence==0 &&
          round->sample.captured_ns==995 && round->sample.latitude==source.sample.latitude &&
          round->sample.longitude==source.sample.longitude && round->stage==vlg::Stage::freeze,
          "frame round trip changed original capture fields");
    const std::string base="VLG1 3 4 765 30 100 ";
    check(!vlg::decode(base+"0"),"invalid stage");
    check(!vlg::decode(base+"-4294967295"),"negative wrapped stage");
    check(!vlg::decode("VLG1 3 4 765 30-100+1"),"missing coordinate and stage delimiters");
    check(!vlg::decode("VLG1 3 4 765 30 100+2"),"missing longitude and stage delimiter");
    check(!vlg::decode(base+"2 trailing"),"trailing input");
    check(!vlg::decode("VLG1 -1 5 555 10 20 1"),"negative epoch");
    check(!vlg::decode("VLG1 18446744073709551616 5 555 10 20 1"),"epoch overflow");
    check(!vlg::decode("VLG1 1 5 555 91 20 1"),"out of range latitude");
    check(!vlg::decode("VLG1 1 5 555 12 181 1"),"out of range longitude");
    check(!vlg::decode("VLG1 1 5 555 nan 20 1"),"non-finite latitude");
    check(!vlg::decode(std::string(193,'9')),"bounded payload");
}
