#include "vlg/someip.hpp"

#include <vsomeip/vsomeip.hpp>
#include "deployment.hpp"

#include <condition_variable>
#include <cstdlib>
#include <exception>
#include <fstream>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <utility>

namespace vlg {
namespace detail {
enum class Role { provider, receiver };
// Application-specific fire-and-forget method. A provider-side subscription
// callback runs *before* vSomeIP has installed the subscriber. Publishing from
// that callback races the first event, especially after a process restart.
constexpr vsomeip::method_t ready_method = 0x0001;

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
        if (!config || !std::ifstream(config).good()) {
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
        std::unique_lock<std::mutex> lock(mutex_);
        ready_changed_.wait_for(lock, timeout, [this] { return ready_ || error_; });
        if (error_) {
            std::rethrow_exception(error_);
        }
        return ready_;
    }

    void publish(const std::vector<std::uint8_t>& bytes) {
        require_started();
        if (bytes.empty() || bytes.size() > max_someip_payload) {
            throw std::invalid_argument("invalid SOME/IP payload length");
        }
        auto payload = vsomeip::runtime::get()->create_payload();
        payload->set_data(bytes);
        // A repeated notification is evidence of a live link, not of a
        // new sensor reading. Never let change detection hide replay tests.
        app_->notify(service, instance, event, payload, true);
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
        if (error_) {
            std::rethrow_exception(error_);
        }
    }

private:
    void configure_provider() {
        app_->register_subscription_handler(
            service, instance, group,
            vsomeip::subscription_handler_sec_t{
                [this](vsomeip::client_t, const vsomeip_sec_client_t*, const std::string&, bool subscribe) {
                    if (!subscribe) {
                        set_ready(false);
                    }
                    return true;
                }});
        app_->register_message_handler(
            service, instance, ready_method,
            [this](const std::shared_ptr<vsomeip::message>& message) {
                if (message && message->get_message_type() == vsomeip::message_type_e::MT_REQUEST_NO_RETURN &&
                    message->get_interface_version() == major) {
                    set_ready(true);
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
                try {
                    const auto* data = payload->get_data();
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
        app_->register_subscription_status_handler(
            service, instance, group, event,
            [this](vsomeip::service_t, vsomeip::instance_t, vsomeip::eventgroup_t, vsomeip::event_t,
                   std::uint16_t status) {
                if (status == 0) {
                    auto ready = vsomeip::runtime::get()->create_request(true);
                    ready->set_service(service);
                    ready->set_instance(instance);
                    ready->set_method(ready_method);
                    ready->set_interface_version(major);
                    ready->set_message_type(vsomeip::message_type_e::MT_REQUEST_NO_RETURN);
                    app_->send(ready);
                }
                set_ready(status == 0);
            });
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
    std::mutex mutex_;
    std::condition_variable ready_changed_;
    bool ready_ = false;
    std::exception_ptr error_;
};
} // namespace detail

SomeIpProvider::SomeIpProvider() : endpoint_(std::make_unique<detail::SomeIpEndpoint>(detail::Role::provider)) {}
SomeIpProvider::~SomeIpProvider() = default;
void SomeIpProvider::start() { endpoint_->start(); }
bool SomeIpProvider::wait_ready(std::chrono::milliseconds timeout) { return endpoint_->wait_ready(timeout); }
void SomeIpProvider::publish(const std::vector<std::uint8_t>& bytes) { endpoint_->publish(bytes); }
void SomeIpProvider::stop() { endpoint_->stop(); }

SomeIpReceiver::SomeIpReceiver() : endpoint_(std::make_unique<detail::SomeIpEndpoint>(detail::Role::receiver)) {}
SomeIpReceiver::~SomeIpReceiver() = default;
void SomeIpReceiver::start(Handler handler) { endpoint_->start(std::move(handler)); }
bool SomeIpReceiver::wait_ready(std::chrono::milliseconds timeout) { return endpoint_->wait_ready(timeout); }
void SomeIpReceiver::stop() { endpoint_->stop(); }
} // namespace vlg
