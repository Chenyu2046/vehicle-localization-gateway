#include <vlg/auxiliary_publish.hpp>
#include <atomic>
#include <stdexcept>
#include <thread>
#include <vector>
int main(){
    vlg::AuxiliaryPublish audit;
    unsigned primary=0,copied=0;
    auto publish=[&](bool main_ok,bool observer_ok) {
        if(!main_ok) throw std::runtime_error("primary failed");
        ++primary;
        audit.observe([&]{if(!observer_ok)throw std::runtime_error("audit failed");++copied;});
        return true;
    };
    if(!publish(true,false)||primary!=1||copied!=0||audit.errors()!=1)return 1;
    try{publish(false,true);return 2;}catch(const std::runtime_error&){}
    if(primary!=1||copied!=0||audit.errors()!=1||!publish(true,true)||copied!=1)return 3;
    std::vector<std::thread> reporters;
    for(int n=0;n<4;++n)reporters.emplace_back([&]{for(int k=0;k<64;++k)audit.observe([]{throw 0;});});
    for(auto& th:reporters)th.join();
    return audit.errors()==257?0:4;
}
