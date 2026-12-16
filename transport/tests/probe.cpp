#include "vlg/someip.hpp"

#include <chrono>
#include <exception>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

using namespace std::chrono_literals;
using Bytes = std::vector<std::uint8_t>;

namespace {
template<class Error, class Operation>
void expect_throw(Operation operation) {
    try {
        operation();
    } catch (const Error&) {
        return;
    }
    throw std::runtime_error("missing expected exception");
}

void require_stop() {
    std::string command;
    if (!std::getline(std::cin, command) || command != "stop") {
        throw std::runtime_error("missing stop command");
    }
}

Bytes sample(std::uint8_t epoch) {
    return {0x00, 0x80, 0xff, epoch};
}

void send(std::uint8_t epoch) {
    vlg::SomeIpProvider provider;
    expect_throw<std::logic_error>([&] { provider.publish(sample(epoch)); });
    provider.start();
    expect_throw<std::logic_error>([&] { provider.start(); });
    expect_throw<std::invalid_argument>([&] { provider.publish({}); });
    expect_throw<std::invalid_argument>([&] { provider.publish(Bytes(vlg::max_someip_payload + 1)); });
    std::cout << "started" << std::endl;
    if (!provider.wait_ready(8s)) {
        throw std::runtime_error("provider: no subscription");
    }
    provider.publish(sample(epoch));
    provider.publish(sample(epoch));
    std::cout << "sent" << std::endl;
    require_stop();
    provider.stop();
    provider.stop();
    expect_throw<std::logic_error>([&] { provider.publish(sample(epoch)); });
}

void receive() {
    vlg::SomeIpReceiver receiver;
    expect_throw<std::invalid_argument>([&] { receiver.start({}); });
    receiver.start([](const Bytes& data) {
        if (data != sample(1) && data != sample(2)) {
            throw std::runtime_error("unexpected or corrupt payload");
        }
        std::cout << (data == sample(1) ? "first\n" : "second\n") << std::flush;
    });
    std::cout << "started" << std::endl;
    if (!receiver.wait_ready(8s)) {
        throw std::runtime_error("receiver: no subscription ACK");
    }
    std::cout << "ack" << std::endl;
    require_stop();
    receiver.stop();
    receiver.stop();
}
} // namespace

int main(int argc, char** argv) {
    try {
        const std::string role = argc == 2 ? argv[1] : "";
        if (role == "receive") {
            receive();
        } else if (role == "first" || role == "second") {
            send(role == "first" ? 1 : 2);
        } else {
            throw std::invalid_argument("expected receive, first or second");
        }
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
