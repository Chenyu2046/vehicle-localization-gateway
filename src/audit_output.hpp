#pragma once
#include <vlg/async_logger.hpp>
#include <vlg/wire.hpp>
#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdexcept>
#include <string>
#include <sys/stat.h>
#include <unistd.h>

namespace vlg_app {
enum class CsvRecord { header,legacy,routed,transition,sync,typed_header,typed };
struct AuditRecord {
    CsvRecord type{};
    vlg::RoutedFrame frame{};
    std::uint64_t at{};
    std::int32_t stamp_sec{};std::uint32_t stamp_nsec{};
    std::uint32_t from{},to{};
    std::array<char,24> kind{};
    std::array<char,48> reason{};
    template<std::size_t N> static void set(std::array<char,N>& to,const char* from) {
        const auto n=::strnlen(from,N);
        if(n==N)throw std::length_error("oversized audit label");
        std::memcpy(to.data(),from,n+1);
    }
};
using AuditQueue=vlg::AsyncLogger<AuditRecord>;
class Fd {
public:
    explicit Fd(int fd):v_(fd){if(v_<0)throw std::runtime_error("cannot open audit sink: "+std::string(std::strerror(errno)));}
    ~Fd(){if(v_>=0)::close(v_);}
    Fd(const Fd&)=delete;
    int get()const noexcept{return v_;}
private:int v_;
};
class AuditOutput {
public:
    // Open this process's stdout independently. Setting O_NONBLOCK on a dup()
    // would also change flags on the caller's inherited open file description.
    AuditOutput():out_(capture_stdout()){}
    void attach(const std::string& path) {
        if(path.empty())return;
        if(ledger_.load()!=-1)throw std::logic_error("duplicate audit file");
        auto f=std::make_unique<Fd>(::open(path.c_str(),O_WRONLY|O_CREAT|O_TRUNC|O_NONBLOCK|O_CLOEXEC,0640));
        if(!write_all(f->get(),"kind,at_ns,route,source,origin_epoch,origin_seq,captured_ns,gateway_epoch,out_seq,arrival_ns,decision_ns,outcome,previous_source,active_source\n",AuditQueue::Clock::now()+std::chrono::milliseconds(500)))throw std::runtime_error("cannot write audit header");
        ledger_fd_=std::move(f);ledger_.store(ledger_fd_->get(),std::memory_order_release);
    }
    bool batch(const AuditRecord* items,std::size_t n,AuditQueue::Deadline deadline) {
        thread_local const bool blocked=[]{
            sigset_t s;sigemptyset(&s);sigaddset(&s,SIGPIPE);return pthread_sigmask(SIG_BLOCK,&s,nullptr)==0;
        }();
        if(!blocked)return false;
        text_.clear();detail_.clear();bool sync=false;
        for(std::size_t i=0;i<n;++i){
            const auto& e=items[i];const auto& f=e.frame;
            if(e.type==CsvRecord::sync){sync=true;continue;}
            if(e.type==CsvRecord::header){text_+="kind,at_ns,epoch,sequence,captured_ns,decision,scenario\n";continue;}
            if(e.type==CsvRecord::typed_header){text_+="kind,at_ns,stamp_sec,stamp_nanosec,captured_ns,decision\n";continue;}
            if(e.type==CsvRecord::typed){
                word(text_,e.kind.data());number(text_,e.at);number(text_,e.stamp_sec);number(text_,e.stamp_nsec);
                number(text_,f.captured_ns);text_+=e.reason.data();text_+='\n';continue;
            }
            if(e.type==CsvRecord::legacy){
                word(text_,e.kind.data());number(text_,e.at);number(text_,f.origin.epoch);number(text_,f.origin.sequence);
                number(text_,f.captured_ns);word(text_,e.reason.data());text_+=vlg::scenario(f.stage);text_+='\n';
            }else{
                word(detail_,e.type==CsvRecord::transition?"transition":e.kind.data());number(detail_,e.at);number(detail_,f.route_id);
                number(detail_,f.origin.source_id);number(detail_,f.origin.epoch);number(detail_,f.origin.sequence);number(detail_,f.captured_ns);
                number(detail_,f.gateway_epoch);number(detail_,f.output_sequence);number(detail_,f.arrival_ns);number(detail_,f.decision_ns);
                word(detail_,e.reason.data());number(detail_,e.from);number(detail_,e.to,'\n');
            }
        }
        const int csv=ledger_.load(std::memory_order_acquire);
        if(!write_all(out_.get(),text_,deadline) || !write_all(csv,detail_,deadline))return false;
        return !sync || (sync_regular(out_.get()) && (csv<0 || sync_regular(csv)));
    }
private:
    static int capture_stdout() {
        int fd=::open("/proc/self/fd/1",O_WRONLY|O_APPEND|O_NONBLOCK|O_CLOEXEC);
        // Some process supervisors only grant access through the inherited
        // descriptor (not procfs). Do not mutate its shared status flags.
        return fd>=0 ? fd : ::fcntl(STDOUT_FILENO,F_DUPFD_CLOEXEC,3);
    }
    static bool sync_regular(int fd) {
        struct stat st{};if(::fstat(fd,&st))return false;
        if(!S_ISREG(st.st_mode))return true;
        int r;do{r=::fdatasync(fd);}while(r<0 && errno==EINTR);return r==0;
    }
    static void word(std::string& s,const char* value){s+=value;s+=',';}
    template<class Integer> static void number(std::string& s,Integer v,char delim=','){
        char b[32];const auto end=std::to_chars(b,b+sizeof(b),v).ptr;s.append(b,end);s+=delim;
    }
    static bool write_all(int fd,std::string_view text,AuditQueue::Deadline deadline) {
        if(text.empty())return true;
        if(fd<0)return false;
        while(!text.empty()){
            auto now=AuditQueue::Clock::now();if(now>=deadline)return false;
            auto bytes=::write(fd,text.data(),text.size());
            if(bytes>0){text.remove_prefix(static_cast<std::size_t>(bytes));continue;}
            if(bytes<0 && errno==EINTR)continue;
            if(bytes<0 && (errno==EAGAIN || errno==EWOULDBLOCK)){
                struct pollfd p{fd,POLLOUT,0};
                auto ms=std::chrono::duration_cast<std::chrono::milliseconds>(deadline-now).count();
                int n=::poll(&p,1,static_cast<int>(std::max<std::int64_t>(1,ms)));
                if((n<0 && errno==EINTR) || (n>0 && (p.revents&POLLOUT)))continue;
            }
            return false;
        }
        return true;
    }
    Fd out_;std::unique_ptr<Fd> ledger_fd_;std::atomic<int> ledger_{-1};
    std::string text_,detail_; // single writer, capacity reused across all batches
};
class ProcessAudit {
public:
    ProcessAudit(unsigned capacity,bool strict):out_(std::make_shared<AuditOutput>()),
        queue_([out=out_](auto e,auto n,auto d){return out->batch(e,n,d);},capacity,strict){}
    void attach(const std::string& path){out_->attach(path);}
    bool record(const AuditRecord& r){return queue_.submit(r);}
    std::uint64_t dropped()const{return queue_.dropped();}
    bool finish(){return queue_.finish();}
    bool flush(bool durable=false){
        if(durable){AuditRecord r;r.type=CsvRecord::sync;if(!queue_.submit(r))return false;}
        return queue_.flush_blocking();
    }
private:std::shared_ptr<AuditOutput> out_;AuditQueue queue_;
};
} // namespace vlg_app
