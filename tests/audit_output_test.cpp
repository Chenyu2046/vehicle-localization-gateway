#include "../src/audit_output.hpp"
#include <fstream>
#include <iostream>
#include <iterator>
#include <cstdio>
#include <string>
#include <sys/wait.h>
using namespace vlg_app;
void check(bool v,const char* m){if(!v)throw std::runtime_error(m);}
int main() try {
    char name[]="/tmp/vlg-audit-output-XXXXXX";int fd=mkstemp(name);check(fd>=0,"mkstemp");close(fd);
    {
        ProcessAudit log(16,true);log.attach(name);
        AuditRecord e;e.type=CsvRecord::routed;e.frame.route_id=7;e.frame.origin={2,8,31};e.at=19;
        AuditRecord::set(e.kind,"receive");AuditRecord::set(e.reason,"accepted");
        check(log.record(e) && log.flush(true) && log.finish(),"I/O pipeline");
    }
    std::ifstream file(name);std::string header,line;std::getline(file,header);std::getline(file,line);
    check(header.find("origin_seq")!=std::string::npos && line=="receive,19,7,2,8,31,0,1,0,0,0,accepted,0,0","ledger schema");unlink(name);
    int pipes[2];check(pipe(pipes)==0,"pipe");close(pipes[0]);
    pid_t child=fork();check(child>=0,"fork");
    if(child==0){dup2(pipes[1],1);close(pipes[1]);
        ProcessAudit broken(4,true);AuditRecord h;h.type=CsvRecord::header;broken.record(h);
        _exit(!broken.flush() && !broken.finish()?0:1);
    }
    close(pipes[1]);int status=0;waitpid(child,&status,0);
    check(WIFEXITED(status)&&WEXITSTATUS(status)==0,"closed stdout must report I/O error instead of SIGPIPE");
    return 0;
}catch(const std::exception& e){std::cerr<<e.what()<<'\n';return 1;}
