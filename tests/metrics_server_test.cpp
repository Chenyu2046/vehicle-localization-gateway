#include "../src/metrics_server.hpp"
#include <arpa/inet.h>
#include <iostream>
#include <sys/socket.h>
#include <unistd.h>
using namespace std::chrono_literals;
void check(bool ok,const char* what){if(!ok)throw std::runtime_error(what);}
int connect_to(unsigned port){
    int fd=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0);check(fd>=0,"socket");
    sockaddr_in a{};a.sin_family=AF_INET;a.sin_addr.s_addr=htonl(INADDR_LOOPBACK);a.sin_port=htons(port);
    if(connect(fd,reinterpret_cast<sockaddr*>(&a),sizeof(a))){close(fd);throw std::runtime_error("loopback connect");}
    timeval timeout{1,0};setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout));return fd;
}
std::string get(unsigned port,const std::string& req){
    int fd=connect_to(port);check(send(fd,req.data(),req.size(),MSG_NOSIGNAL)==static_cast<ssize_t>(req.size()),"write request");
    std::string res;char b[1024];ssize_t n;while((n=recv(fd,b,sizeof b,0))>0)res.append(b,n);close(fd);return res;
}
int main()try{
    vlg::MetricsRegistry reg(vlg::RouteTable{});vlg_app::MetricsServer server(reg,[]{return 7;});
    server.start(0);auto port=server.port();check(port!=0,"no port");
    auto q=[&](const char* s){return get(port,std::string(s)+" HTTP/1.1\r\nHost: localhost\r\n\r\n");};
    auto result=q("GET /metrics");check(result.find("200 OK")!=result.npos && result.find("vlg_audit_dropped_total 7\n")!=result.npos,"metrics");
    check(q("GET /healthz").find("\"state\":\"waiting\"")!=result.npos,"health");
    check(q("POST /metrics").find("405 Method Not Allowed")!=result.npos,"mutating method");
    check(q("GET /other").find("404 Not Found")!=result.npos,"unknown path");
    check(get(port,std::string(1024,'a')).find("413 Payload Too Large")!=result.npos,"request limit");
    check(get(port,"GET /metrics HTTP/1.1\r\nContent-Length: 2048\r\n\r\n").find("413 Payload Too Large")!=result.npos,"declared request limit");
    auto idle=connect_to(port);send(idle,"G",1,MSG_NOSIGNAL);
    char c;auto start=std::chrono::steady_clock::now();check(recv(idle,&c,1,0)==0,"incomplete request should time out");close(idle);
    check(std::chrono::steady_clock::now()-start<900ms,"timeout exceeded");
    idle=connect_to(port);send(idle,"GET ",4,MSG_NOSIGNAL);std::this_thread::sleep_for(30ms);
    start=std::chrono::steady_clock::now();server.stop();close(idle);
    check(std::chrono::steady_clock::now()-start<250ms,"stop blocked on client");
    return 0;
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
