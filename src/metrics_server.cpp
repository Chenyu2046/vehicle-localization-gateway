#include "metrics_server.hpp"
#include <array>
#include <cerrno>
#include <charconv>
#include <cctype>
#include <climits>
#include <netinet/in.h>
#include <poll.h>
#include <stdexcept>
#include <string>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <unistd.h>
namespace vlg_app {
using namespace std::chrono_literals;
namespace {
void close_fd(int& fd){if(fd>=0){::close(fd);fd=-1;}}
}
void MetricsServer::start(std::uint16_t port) {
    if(listener_>=0 || thread_.joinable())throw std::logic_error("metrics already started");
    try {
        listener_=::socket(AF_INET,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0);
        wakeup_=::eventfd(0,EFD_NONBLOCK|EFD_CLOEXEC);
        if(listener_<0 || wakeup_<0)throw std::runtime_error("cannot open metrics endpoint");
        int reuse=1;::setsockopt(listener_,SOL_SOCKET,SO_REUSEADDR,&reuse,sizeof(reuse));
        sockaddr_in addr{};addr.sin_family=AF_INET;addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);addr.sin_port=htons(port);
        if(::bind(listener_,reinterpret_cast<sockaddr*>(&addr),sizeof(addr)) || ::listen(listener_,8))
            throw std::runtime_error("cannot bind metrics on 127.0.0.1");
        socklen_t n=sizeof(addr);
        if(::getsockname(listener_,reinterpret_cast<sockaddr*>(&addr),&n))throw std::runtime_error("metrics port unavailable");
        port_=ntohs(addr.sin_port);stopping_=false;thread_=std::thread(&MetricsServer::serve,this);
    }catch(...){close_fd(listener_);close_fd(wakeup_);port_=0;throw;}
}
void MetricsServer::stop() noexcept {
    stopping_=true;
    if(thread_.joinable()){
        const std::uint64_t one=1;
        ssize_t n;do{n=::write(wakeup_,&one,sizeof(one));}while(n<0 && errno==EINTR);
        thread_.join();
    }
    close_fd(listener_);close_fd(wakeup_);port_=0;
}
int MetricsServer::wait_io(int fd,short events,Clock::time_point deadline) const noexcept {
    while(!stopping_.load()){
        auto now=Clock::now();if(now>=deadline)return 0;
        auto ms=std::chrono::duration_cast<std::chrono::milliseconds>(deadline-now).count();
        pollfd fds[2]={{fd,events,0},{wakeup_,POLLIN,0}};
        auto count=::poll(fds,2,static_cast<int>(std::max<std::int64_t>(1,std::min<std::int64_t>(INT_MAX,ms))));
        if(count<0 && errno==EINTR)continue;
        if(count<=0 || fds[1].revents || stopping_.load())return 0;
        return !!(fds[0].revents&events);
    }
    return 0;
}
void MetricsServer::serve() noexcept {
    while(!stopping_.load()){
        if(!wait_io(listener_,POLLIN,Clock::now()+1s))continue;
        int fd=::accept4(listener_,nullptr,nullptr,SOCK_NONBLOCK|SOCK_CLOEXEC);if(fd<0)continue;
        try{request(fd);}catch(...){/* failure on one connection never touches gateway state */}
        ::close(fd);
    }
}
void MetricsServer::request(int fd) {
    const auto limit=Clock::now()+500ms;std::array<char,1024> data{};std::size_t n=0;
    std::string_view req;
    while(n<data.size() && req.find("\r\n\r\n")==req.npos) {
        if(!wait_io(fd,POLLIN,limit))return;
        auto got=::recv(fd,data.data()+n,data.size()-n,0);
        if(got<0 && (errno==EAGAIN || errno==EWOULDBLOCK || errno==EINTR))continue;
        if(got<=0)return;
        n+=static_cast<std::size_t>(got);req={data.data(),n};
    }
    std::string status="400 Bad Request",body="bad request\n",type="text/plain";
    if(req.find("\r\n\r\n")==req.npos){status="413 Payload Too Large";body="request exceeds 1024 bytes\n";}
    else {
        auto line=req.substr(0,req.find("\r\n"));auto i=line.find(' '),j=line.rfind(' ');
        if(i!=line.npos && j>i && (line.substr(j+1)=="HTTP/1.1" || line.substr(j+1)=="HTTP/1.0")){
            auto method=line.substr(0,i),path=line.substr(i+1,j-i-1);
            // No request body is needed by these read-only endpoints. Reject
            // nonzero declared lengths without allocating or waiting for them.
            bool body_present=req.size()>req.find("\r\n\r\n")+4,oversize=false,invalid=false;
            auto rest=req.substr(req.find("\r\n")+2);
            while(!rest.empty() && rest.substr(0,2)!="\r\n"){
                const auto end=rest.find("\r\n");if(end==rest.npos){invalid=true;break;}
                const auto hdr=rest.substr(0,end);const auto colon=hdr.find(':');
                if(colon==hdr.npos){invalid=true;break;}
                std::string key(hdr.substr(0,colon));
                for(char& ch:key)ch=static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
                auto value=hdr.substr(colon+1);
                while(!value.empty() && (value.front()==' '||value.front()=='\t'))value.remove_prefix(1);
                while(!value.empty() && (value.back()==' '||value.back()=='\t'))value.remove_suffix(1);
                if(key=="content-length"){
                    std::uint64_t length=0;auto p=std::from_chars(value.data(),value.data()+value.size(),length);
                    if(p.ec!=std::errc{} || p.ptr!=value.data()+value.size())invalid=true;
                    else{body_present=body_present||length!=0;oversize=oversize||length>data.size();}
                }
                if(key=="transfer-encoding")invalid=true;
                rest.remove_prefix(end+2);
            }
            if(oversize){status="413 Payload Too Large";body="request exceeds 1024 bytes\n";}
            else if(invalid || body_present){status="400 Bad Request";body="unexpected request body or header\n";}
            else if(method!="GET"){status="405 Method Not Allowed";body="GET only\n";}
            else if(path=="/metrics"){status="200 OK";type="text/plain; version=0.0.4";body=metrics_.prometheus(dropped_());}
            else if(path=="/healthz"){status="200 OK";type="application/json";body=metrics_.health_json();}
            else{status="404 Not Found";body="not found\n";}
        }
    }
    const std::string res="HTTP/1.1 "+status+"\r\nContent-Type: "+type+"\r\nContent-Length: "+std::to_string(body.size())+
        "\r\nConnection: close\r\n"+(status=="405 Method Not Allowed"?"Allow: GET\r\n":"")+"\r\n"+body;
    std::size_t written=0;
    while(written<res.size() && wait_io(fd,POLLOUT,limit)){
        auto sent=::send(fd,res.data()+written,res.size()-written,MSG_NOSIGNAL);
        if(sent<0 && (errno==EINTR || errno==EWOULDBLOCK || errno==EAGAIN))continue;
        if(sent<=0)return;
        written+=static_cast<std::size_t>(sent);
    }
}
} // namespace vlg_app
