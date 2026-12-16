#include "vlg/someip.hpp"

#include <vsomeip/vsomeip.hpp>
#include "deployment.hpp"

#include <algorithm>
#include <array>
#include <condition_variable>
#include <cstdlib>
#include <exception>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>

namespace vlg {
namespace detail {
enum class Role { provider, receiver };
// vSomeIP 3.5.11 can send SUBSCRIBE_ACK before installing the subscriber.
// A real notification must traverse the same event path before sample zero.
constexpr vsomeip::method_t ready_method = 0x0001;
constexpr std::array<std::uint8_t, 8> probe_tag{0, 'V', 'L', 'G', 'R', 'D', 'Y', 1};
using Probe = std::array<std::uint8_t, 16>;
using Clock = std::chrono::steady_clock;

bool is_probe(const std::uint8_t* data, std::size_t size) {
    return size == Probe{}.size() && std::equal(probe_tag.begin(), probe_tag.end(), data);
}

Probe make_probe() {
    Probe bytes{};
    std::copy(probe_tag.begin(), probe_tag.end(), bytes.begin());
    // Same-host correlation only, not a security credential.
    auto token = static_cast<std::uint64_t>(Clock::now().time_since_epoch().count());
    for (std::size_t i = bytes.size(); i > probe_tag.size(); --i) {
        bytes[i - 1] = static_cast<std::uint8_t>(token);
        token >>= 8;
    }
    return bytes;
}

class SomeIpEndpoint {
public:
    explicit SomeIpEndpoint(Role role) : role_(role) {}

    ~SomeIpEndpoint() {
        // Explicit stop() reports dispatch errors. Destructors cannot.
        try {
            stop();
        } catch (...) {
        }
    }

    void start(SomeIpReceiver::Handler handler = {}) {
        if (app_) {
            throw std::logic_error("SOME/IP endpoint start is single-use");
        }
        if (role_ == Role::receiver && !handler) {
            throw std::invalid_argument("SOME/IP receiver requires a handler");
        }
        const char* config = std::getenv("VSOMEIP_CONFIGURATION");
        if (!config || !std::filesystem::is_regular_file(config) || !std::ifstream(config).good()) {
            throw std::runtime_error("set VSOMEIP_CONFIGURATION to a readable JSON file");
        }
        const auto name = role_ == Role::provider ? "vlg-provider" : "vlg-gateway";
        app_ = vsomeip::runtime::get()->create_application(name);
        if (!app_ || !app_->init()) {
            throw std::runtime_error(std::string("vSomeIP init failed: ") + name);
        }
        if (role_ == Role::provider) {
            configure_provider();
        } else {
            configure_receiver(std::move(handler));
        }
        app_->register_state_handler([this](vsomeip::state_type_e state) {
            if (state != vsomeip::state_type_e::ST_REGISTERED) {
                set_ready(false);
            } else if (role_ == Role::provider) {
                app_->offer_service(service, instance, major, minor);
            } else {
                app_->request_service(service, instance, major, minor);
            }
        });
        worker_ = std::thread([this] {
            try {
                app_->start();
            } catch (...) {
                fail(std::current_exception());
            }
            set_ready(false);
        });
    }

    bool wait_ready(std::chrono::milliseconds timeout) {
        require_started();
        const auto deadline = Clock::now() + timeout;
        std::unique_lock<std::mutex> lock(mutex_);
        while (!ready_ && !error_ && Clock::now() < deadline) {
            if (!peer_) {
                ready_changed_.wait_until(lock, deadline);
                continue;
            }
            // The callback can run before the route exists. Retry only until
            // this invocation's deadline; don't count probes as sensor data.
            const auto probe = probe_;
            lock.unlock();
            notify(probe.data(), probe.size());
            lock.lock();
            const auto retry = Clock::now() + std::chrono::milliseconds(10);
            ready_changed_.wait_until(lock, std::min(retry, deadline), [&] {
                return ready_ || error_ || !peer_ || probe_ != probe;
            });
        }
        if (error_) {
            std::rethrow_exception(error_);
        }
        return ready_;
    }

    void check_health() const {
        std::lock_guard<std::mutex> lock(mutex_);
        if (error_) {
            std::rethrow_exception(error_);
        }
    }

    void publish(const std::vector<std::uint8_t>& bytes) {
        require_started();
        if (bytes.empty() || bytes.size() > max_someip_payload) {
            throw std::invalid_argument("invalid SOME/IP payload length");
        }
        if (is_probe(bytes.data(), bytes.size())) {
            throw std::invalid_argument("reserved SOME/IP readiness probe");
        }
        check_health();
        notify(bytes.data(), bytes.size());
    }

    void stop() {
        if (!worker_.joinable()) {
            return;
        }
        app_->clear_all_handler();
        if (role_ == Role::provider) {
            app_->stop_offer_event(service, instance, event);
            app_->stop_offer_service(service, instance, major, minor);
        } else {
            app_->unsubscribe(service, instance, group);
            app_->release_event(service, instance, event);
            app_->release_service(service, instance);
        }
        app_->stop();
        worker_.join();
        check_health();
    }

private:
    void notify(const std::uint8_t* data, std::size_t size) {
        auto payload = vsomeip::runtime::get()->create_payload(data, static_cast<std::uint32_t>(size));
        // Force byte-identical replays through to the freshness policy.
        app_->notify(service, instance, event, payload, true);
    }

    void configure_provider() {
        app_->register_subscription_handler(
            service, instance, group,
            vsomeip::subscription_handler_sec_t{
                [this](vsomeip::client_t client, const vsomeip_sec_client_t*, const std::string&, bool subscribe) {
                    std::lock_guard<std::mutex> lock(mutex_);
                    if (subscribe) {
                        peer_ = client;
                        probe_ = make_probe();
                    } else {
                        peer_.reset();
                    }
                    ready_ = false;
                    ready_changed_.notify_all();
                    return true;
                }});
        app_->register_message_handler(
            service, instance, ready_method,
            [this](const std::shared_ptr<vsomeip::message>& message) {
                if (!message || message->get_message_type() != vsomeip::message_type_e::MT_REQUEST_NO_RETURN ||
                    message->get_interface_version() != major) {
                    return;
                }
                const auto payload = message->get_payload();
                std::lock_guard<std::mutex> lock(mutex_);
                if (peer_ == message->get_client() && payload && payload->get_length() == probe_.size() &&
                    payload->get_data() && std::equal(probe_.begin(), probe_.end(), payload->get_data())) {
                    ready_ = true;
                    ready_changed_.notify_all();
                }
            });
        app_->offer_event(service, instance, event, {group}, vsomeip::event_type_e::ET_EVENT,
                          std::chrono::milliseconds::zero(), false, true, nullptr,
                          vsomeip::reliability_type_e::RT_RELIABLE);
    }

    void configure_receiver(SomeIpReceiver::Handler handler) {
        app_->register_message_handler(
            service, instance, event,
            [this, handler = std::move(handler)](const std::shared_ptr<vsomeip::message>& message) {
                if (!message || message->get_message_type() != vsomeip::message_type_e::MT_NOTIFICATION) {
                    return;
                }
                const auto payload = message->get_payload();
                if (!payload || !payload->get_data() || payload->get_length() == 0 ||
                    payload->get_length() > max_someip_payload) {
                    return;
                }
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    if (error_) {
                        return; // Fatal callback failure: stop dispatching samples.
                    }
                }
                try {
                    const auto* data = payload->get_data();
                    if (is_probe(data, payload->get_length())) {
                        auto echo = vsomeip::runtime::get()->create_request(true);
                        echo->set_service(service);
                        echo->set_instance(instance);
                        echo->set_method(ready_method);
                        echo->set_interface_version(major);
                        echo->set_message_type(vsomeip::message_type_e::MT_REQUEST_NO_RETURN);
                        echo->set_payload(payload);
                        app_->send(echo);
                        set_ready(true);
                        return;
                    }
                    handler(std::vector<std::uint8_t>(data, data + payload->get_length()));
                } catch (...) {
                    fail(std::current_exception());
                }
            });
        app_->register_availability_handler(
            service, instance, [this](vsomeip::service_t, vsomeip::instance_t, bool available) {
                if (!available) {
                    set_ready(false);
                }
            }, major, minor);
        app_->request_event(service, instance, event, {group}, vsomeip::event_type_e::ET_EVENT,
                            vsomeip::reliability_type_e::RT_RELIABLE);
        app_->subscribe(service, instance, group, major, event);
    }

    void require_started() const {
        if (!worker_.joinable()) {
            throw std::logic_error("SOME/IP endpoint is not running");
        }
    }

    void set_ready(bool ready) {
        std::lock_guard<std::mutex> lock(mutex_);
        ready_ = ready;
        if (!ready) {
            peer_.reset();
        }
        ready_changed_.notify_all();
    }

    void fail(std::exception_ptr error) {
        std::lock_guard<std::mutex> lock(mutex_);
        if (!error_) {
            error_ = std::move(error);
        }
        ready_changed_.notify_all();
    }

    const Role role_;
    std::shared_ptr<vsomeip::application> app_;
    std::thread worker_;
    mutable std::mutex mutex_;
    std::condition_variable ready_changed_;
    std::optional<vsomeip::client_t> peer_;
    Probe probe_{};
    bool ready_ = false;
    std::exception_ptr error_;
};
} // namespace detail

SomeIpProvider::SomeIpProvider() : endpoint_(std::make_unique<detail::SomeIpEndpoint>(detail::Role::provider)) {}
SomeIpProvider::~SomeIpProvider() = default;
void SomeIpProvider::start() { endpoint_->start(); }
bool SomeIpProvider::wait_ready(std::chrono::milliseconds timeout) { return endpoint_->wait_ready(timeout); }
void SomeIpProvider::check_health() const { endpoint_->check_health(); }
void SomeIpProvider::publish(const std::vector<std::uint8_t>& bytes) { endpoint_->publish(bytes); }
void SomeIpProvider::stop() { endpoint_->stop(); }

SomeIpReceiver::SomeIpReceiver() : endpoint_(std::make_unique<detail::SomeIpEndpoint>(detail::Role::receiver)) {}
SomeIpReceiver::~SomeIpReceiver() = default;
void SomeIpReceiver::start(Handler handler) { endpoint_->start(std::move(handler)); }
bool SomeIpReceiver::wait_ready(std::chrono::milliseconds timeout) { return endpoint_->wait_ready(timeout); }
void SomeIpReceiver::check_health() const { endpoint_->check_health(); }
void SomeIpReceiver::stop() { endpoint_->stop(); }
} // namespace vlg
