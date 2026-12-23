#include <vlg/route_scheduler.hpp>
#include <vlg/rate_limiter.hpp>
#include <stdexcept>
using namespace vlg;
#define CHECK(x) do { if (!(x)) throw std::runtime_error(#x); } while(false)
RoutedFrame make(unsigned route,unsigned source,unsigned seq) {
    RoutedFrame f; f.route_id=route; f.origin={source,1,seq}; return f;
}
int main() {
    RouteTable t; t.routes.resize(3);
    t.routes[0].route_id=1; t.routes[1].route_id=2; t.routes[2].route_id=3;
    t.routes[2].critical=false; t.critical_burst_budget=4;
    RouteScheduler s(t);
    CHECK(!s.offer(make(1,1,1))); CHECK(s.offer(make(1,1,2))->origin.sequence==1);
    (void)s.offer(make(2,1,1)); (void)s.offer(make(3,9,1));
    for (unsigned n=0;n<4;++n) {
        auto r=s.next(); CHECK(r && r->route_id==1+(n%2)); (void)s.offer(*r);
    }
    CHECK(s.next()->route_id==3);
    std::vector<unsigned> retired; s.remove_source(1,1,[&](auto& f){retired.push_back(f.route_id);});
    CHECK((retired==std::vector<unsigned>{1})); CHECK(s.next()->route_id==2); CHECK(!s.pending());
    t.mode=ScheduleMode::shared_fifo; RouteScheduler fifo(t,3);
    (void)fifo.offer(make(1,1,1)); (void)fifo.offer(make(3,9,2)); (void)fifo.offer(make(2,1,3));
    CHECK(fifo.offer(make(3,9,4))->origin.sequence==1);
    fifo.remove_source(3,9,[&](auto& f){retired.push_back(f.origin.sequence);});
    CHECK((retired==std::vector<unsigned>{1,2,4})); CHECK(fifo.next()->origin.sequence==3); CHECK(!fifo.next());
    RateLimiter limit(50); CHECK(limit.ready(0)); limit.published(0);
    CHECK(!limit.ready(19999999) && limit.ready(20000000)); limit.published(UINT64_MAX-10);
    CHECK(!limit.ready(UINT64_MAX) && !limit.ready(0));
    RateLimiter none; none.published(5); CHECK(none.ready(5));
}
