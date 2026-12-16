#include "vlg/someip.hpp"

#include <atomic>
#include <chrono>
#include <exception>
#include <future>
#include <iostream>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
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

void report(const std::string& line) {
    static std::mutex mutex;
    std::lock_guard<std::mutex> lock(mutex);
    std::cout << line << std::endl;
}

void require_stop() {
    std::string command;
    if (!std::getline(std::cin, command) || command != "stop") {
        throw std::runtime_error("missing stop command");
    }
}

Bytes sample(std::uint8_t epoch, std::uint8_t sequence) {
    return {0x00, 0x80, 0xff, epoch, sequence};
}

void send(std::uint8_t epoch) {
    vlg::SomeIpProvider provider;
    expect_throw<std::logic_error>([&] { provider.publish(sample(epoch, 0)); });
    provider.start();
    expect_throw<std::logic_error>([&] { provider.start(); });
    expect_throw<std::invalid_argument>([&] { provider.publish({}); });
    expect_throw<std::invalid_argument>([&] { provider.publish(Bytes(vlg::max_someip_payload + 1)); });
    expect_throw<std::invalid_argument>([&] {
        provider.publish({0, 'V', 'L', 'G', 'R', 'D', 'Y', 1, 0, 0, 0, 0, 0, 0, 0, 0});
    });
    report("started");
    if (!provider.wait_ready(8s)) {
        throw std::runtime_error("provider: no readiness echo");
    }
    // No sleep or retransmit of sequence zero. The next event is intentionally duplicated.
    provider.publish(sample(epoch, 0));
    provider.publish(sample(epoch, 1));
    provider.publish(sample(epoch, 1));
    report("sent");
    require_stop();
    provider.check_health();
    provider.stop();
    provider.stop();
    expect_throw<std::logic_error>([&] { provider.publish(sample(epoch, 0)); });
}

void receive() {
    vlg::SomeIpReceiver receiver;
    expect_throw<std::invalid_argument>([&] { receiver.start({}); });
    receiver.start([](const Bytes& data) {
        if (data.size() != 5 || (data[3] != 1 && data[3] != 2) || data[4] > 1 ||
            data != sample(data[3], data[4])) {
            throw std::runtime_error("unexpected or corrupt payload");
        }
        report("rx:" + std::to_string(data[3]) + ":" + std::to_string(data[4]));
    });
    report("started");
    if (!receiver.wait_ready(8s)) {
        throw std::runtime_error("receiver: no readiness probe");
    }
    report("ready");
    require_stop();
    // A normal or abrupt remote restart is not a local dispatch failure.
    receiver.check_health();
    receiver.stop();
    receiver.stop();
}

struct InjectedFailure : std::exception {};

void throw_on_data() {
    std::atomic<unsigned> calls{0};
    std::promise<void> dispatched;
    auto signal = dispatched.get_future();
    vlg::SomeIpReceiver receiver;
    receiver.start([&](const Bytes&) {
        if (++calls == 1) {
            dispatched.set_value();
        }
        throw InjectedFailure{};
    });
    report("started");
    if (signal.wait_for(8s) != std::future_status::ready) {
        throw std::runtime_error("dispatch not reached");
    }
    const auto deadline = std::chrono::steady_clock::now() + 1s;
    expect_throw<InjectedFailure>([&] {
        while (std::chrono::steady_clock::now() < deadline) {
            receiver.check_health();
            std::this_thread::yield();
        }
    });
    report("fault");
    require_stop();
    expect_throw<InjectedFailure>([&] { receiver.stop(); });
    if (calls != 1) {
        throw std::runtime_error("callback continued after fatal dispatch failure");
    }
}
} // namespace

int main(int argc, char** argv) {
    try {
        const std::string role = argc == 2 ? argv[1] : "";
        if (role == "receive") {
            receive();
        } else if (role == "throw") {
            throw_on_data();
        } else if (role == "alone") {
            vlg::SomeIpProvider provider;
            provider.start();
            if (provider.wait_ready(100ms)) {
                throw std::runtime_error("ready without a subscriber");
            }
            provider.stop();
        } else if (role == "first" || role == "second") {
            send(role == "first" ? 1 : 2);
        } else {
            throw std::invalid_argument("expected receive, throw, alone, first or second");
        }
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
