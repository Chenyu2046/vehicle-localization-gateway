#include <vlg/config_json.hpp>
#include <stdexcept>
using namespace vlg::config_json;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
int main() {
    auto v=Parser(R"({"epoch":18446744073709551615,"n":1.2e-3,"flags":[true,false],"name":"a\u0042"})").parse();
    CHECK(v.field("epoch").uint(1,UINT64_MAX)==UINT64_MAX);
    CHECK(v.field("n").real(0,1)==.0012);
    CHECK(v.field("flags").elements()[0].flag());
    CHECK(v.field("name").str()=="aB");
    for (auto s : {"", "[] trailing", "[00]", "[1,]", "[+1]", "[-]", "[1e]",
                   "{\"k\":2,\"k\":1}", "{\"bad\":\"\\uDEAD\"}", "{\"bad\":\"\\x\"}"}) {
        bool rejected=false;
        try { (void)Parser(s).parse(); } catch (const std::invalid_argument&) { rejected=true; }
        CHECK(rejected);
    }
    for (auto s : {"-1","1.0","1e2","18446744073709551616","\"10\"","true"}) {
        bool rejected=false;
        try { (void)Parser(s).parse().uint(0,UINT64_MAX); } catch(const std::invalid_argument&) { rejected=true; }
        CHECK(rejected);
    }
}
