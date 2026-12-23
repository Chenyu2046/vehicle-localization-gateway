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
#include <iostream>
#include <set>
#include <tuple>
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

Probe make_probe(std::uint64_t token) {
    Probe bytes{};
    std::copy(probe_tag.begin(), probe_tag.end(), bytes.begin());
    // Same-host correlation only, not a security credential.
    for (std::size_t i = bytes.size(); i > probe_tag.size(); --i) {
        bytes[i - 1] = static_cast<std::uint8_t>(token);
        token >>= 8;
    }
    return bytes;
}

class SomeIpEndpoint {
public:
    SomeIpEndpoint(Role role, std::vector<SomeIpServiceBinding> bindings, SomeIpProviderOptions options, std::string name)
        : role_(role), bindings_(std::move(bindings)), options_(std::move(options)), name_(std::move(name)) {
        if (bindings_.empty() || name_.empty() || (role_==Role::provider && bindings_.size()!=1))
            throw std::invalid_argument("invalid SOME/IP topology");
        std::set<std::tuple<unsigned,unsigned,unsigned>> tuples;
        for (const auto& b:bindings_) if (!b.route_id || !b.source_id || !b.service || !b.instance ||
            !b.eventgroup || !(b.event&0x8000) || !tuples.emplace(b.service,b.instance,b.event).second)
            throw std::invalid_argument("invalid or duplicate SOME/IP binding");
        if (role_==Role::provider && options_.subscription_mode==SubscriptionMode::remote && !options_.expected_echo_client)
            throw std::invalid_argument("remote readiness requires nonzero echo client");
    }

    ~SomeIpEndpoint() {
        // Explicit stop() reports dispatch errors. Destructors cannot.
        try {
            stop();
        } catch (...) {
        }
    }

    void start(SomeIpReceiver::RoutedHandler handler = {}) {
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
        const auto& name=name_;
        app_ = vsomeip::runtime::get()->create_application(name);
        if (!app_ || !app_->init()) {
            throw std::runtime_error(std::string("vSomeIP init failed: ") + name);
        }
        if (role_ == Role::provider) {
            configure_provider();
        } else {
            std::set<std::tuple<unsigned,unsigned,unsigned,unsigned>> services;
            for(const auto& b:bindings_) {
                configure_receiver(b,handler);
                if(services.emplace(b.service,b.instance,b.major_version,b.minor_version).second)
                    observe_availability(b);
            }
        }
        app_->register_state_handler([this](vsomeip::state_type_e state) {
            if (state != vsomeip::state_type_e::ST_REGISTERED) {
                set_ready(false);
            } else if (role_ == Role::provider) {
                const auto& b=bindings_.front();
                app_->offer_service(b.service,b.instance,b.major_version,b.minor_version);
            } else {
                for(const auto& b:bindings_) app_->request_service(b.service,b.instance,b.major_version,b.minor_version);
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
            if (role_!=Role::provider || !peer_.has_value()) {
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
        for(const auto& b:bindings_) {
            if(role_==Role::provider) {
                app_->stop_offer_event(b.service,b.instance,b.event);
                app_->stop_offer_service(b.service,b.instance,b.major_version,b.minor_version);
            } else {
                app_->unsubscribe(b.service,b.instance,b.eventgroup);
                app_->release_event(b.service,b.instance,b.event);
            }
        }
        if(role_==Role::receiver) for(const auto& b:bindings_) app_->release_service(b.service,b.instance);
        app_->stop();
        worker_.join();
        check_health();
    }

private:
    void notify(const std::uint8_t* data, std::size_t size) {
        auto payload = vsomeip::runtime::get()->create_payload(data, static_cast<std::uint32_t>(size));
        // Force byte-identical replays through to the freshness policy.
        const auto& b=bindings_.front();
        app_->notify(b.service,b.instance,b.event,payload,true);
    }

    void configure_provider() {
        const auto b=bindings_.front();
        app_->register_subscription_handler(
            b.service,b.instance,b.eventgroup,
            vsomeip::subscription_handler_sec_t{
                [this](vsomeip::client_t client, const vsomeip_sec_client_t*, const std::string&, bool subscribe) {
                    std::lock_guard<std::mutex> lock(mutex_);
                    const bool remote=options_.subscription_mode==SubscriptionMode::remote;
                    if ((remote && client!=0) || (!remote && client==0)) return false;
                    if (subscribe) {
                        peer_ = client;
                        // Unique during this process lifetime even if adjacent
                        // callbacks land on the same steady clock tick.
                        probe_ = make_probe(++probe_serial_);
                    } else {
                        if(!peer_ || *peer_!=client) return true;
                        peer_.reset(); probe_={};
                    }
                    ready_ = false;
                    ready_changed_.notify_all();
                    return true;
                }});
        app_->register_message_handler(
            b.service,b.instance,ready_method,
            [this,b](const std::shared_ptr<vsomeip::message>& message) {
                if (!message || message->get_message_type() != vsomeip::message_type_e::MT_REQUEST_NO_RETURN ||
                    message->get_interface_version() != b.major_version ||
                    (options_.require_reliable_echo && !message->is_reliable())) {
                    return;
                }
                const auto payload = message->get_payload();
                std::lock_guard<std::mutex> lock(mutex_);
                const bool remote=options_.subscription_mode==SubscriptionMode::remote;
                const bool client_ok=peer_.has_value() && (remote ? (*peer_==0 && message->get_client()==options_.expected_echo_client)
                                                                : *peer_==message->get_client());
                if (client_ok && payload && payload->get_length() == probe_.size() &&
                    payload->get_data() && std::equal(probe_.begin(), probe_.end(), payload->get_data())) {
                    if(remote && !ready_) std::cerr << "VLG_REMOTE_ECHO subscriber=0 request_client=" << message->get_client() << " reliable=" << message->is_reliable() << " echo=match" << std::endl;
                    ready_ = true;
                    ready_changed_.notify_all();
                }
            });
        app_->offer_event(b.service,b.instance,b.event,{b.eventgroup}, vsomeip::event_type_e::ET_EVENT,
                          std::chrono::milliseconds::zero(), false, true, nullptr,
                          vsomeip::reliability_type_e::RT_RELIABLE);
    }

    void configure_receiver(SomeIpServiceBinding b, SomeIpReceiver::RoutedHandler handler) {
        app_->register_message_handler(
            b.service,b.instance,b.event,
            [this,b, handler = std::move(handler)](const std::shared_ptr<vsomeip::message>& message) {
                const auto arrival=static_cast<std::uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count());
                if (!message || message->get_message_type() != vsomeip::message_type_e::MT_NOTIFICATION || message->get_interface_version()!=b.major_version) {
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
                        echo->set_service(b.service);
                        echo->set_instance(b.instance);
                        echo->set_method(ready_method);
                        echo->set_interface_version(b.major_version);
                        echo->set_message_type(vsomeip::message_type_e::MT_REQUEST_NO_RETURN);
                        echo->set_payload(payload);
                        app_->send(echo);
                        set_ready(true);
                        return;
                    }
                    handler(b,arrival,std::vector<std::uint8_t>(data, data + payload->get_length()));
                } catch (...) {
                    fail(std::current_exception());
                }
            });
        app_->request_event(b.service,b.instance,b.event,{b.eventgroup}, vsomeip::event_type_e::ET_EVENT,
                            vsomeip::reliability_type_e::RT_RELIABLE);
    }

    void observe_availability(SomeIpServiceBinding b) {
        app_->register_availability_handler(b.service,b.instance,
            [this,b](vsomeip::service_t,vsomeip::instance_t,bool available) {
                if(!available) {set_ready(false);return;}
                // One service callback can cover several event handlers.
                // Installing one availability callback per event would replace
                // the preceding handler in vSomeIP 3.5 for the same tuple.
                for(const auto& x:bindings_) if(x.service==b.service && x.instance==b.instance &&
                    x.major_version==b.major_version && x.minor_version==b.minor_version)
                    app_->subscribe(x.service,x.instance,x.eventgroup,x.major_version,x.event);
            },b.major_version,b.minor_version);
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
            peer_.reset(); probe_={};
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
    std::vector<SomeIpServiceBinding> bindings_;
    SomeIpProviderOptions options_;
    std::string name_;
    std::shared_ptr<vsomeip::application> app_;
    std::thread worker_;
    mutable std::mutex mutex_;
    std::condition_variable ready_changed_;
    std::optional<vsomeip::client_t> peer_;
    std::uint64_t probe_serial_{static_cast<std::uint64_t>(Clock::now().time_since_epoch().count())};
    Probe probe_{};
    bool ready_ = false;
    std::exception_ptr error_;
};
} // namespace detail

SomeIpServiceBinding default_binding() {
    return {1,1,detail::service,detail::instance,detail::event,detail::group,detail::major,detail::minor};
}
SomeIpProvider::SomeIpProvider() : SomeIpProvider(SomeIpProviderOptions{}) {}
SomeIpProvider::SomeIpProvider(SomeIpProviderOptions o)
    : endpoint_(std::make_unique<detail::SomeIpEndpoint>(detail::Role::provider,std::vector<SomeIpServiceBinding>{o.binding},o,o.application_name)) {}
SomeIpProvider::~SomeIpProvider() = default;
void SomeIpProvider::start() { endpoint_->start(); }
bool SomeIpProvider::wait_ready(std::chrono::milliseconds timeout) { return endpoint_->wait_ready(timeout); }
void SomeIpProvider::check_health() const { endpoint_->check_health(); }
void SomeIpProvider::publish(const std::vector<std::uint8_t>& bytes) { endpoint_->publish(bytes); }
void SomeIpProvider::stop() { endpoint_->stop(); }

SomeIpReceiver::SomeIpReceiver() : SomeIpReceiver({default_binding()}) {}
SomeIpReceiver::SomeIpReceiver(std::vector<SomeIpServiceBinding> b,std::string name)
    : endpoint_(std::make_unique<detail::SomeIpEndpoint>(detail::Role::receiver,std::move(b),SomeIpProviderOptions{},std::move(name))) {}
SomeIpReceiver::~SomeIpReceiver() = default;
void SomeIpReceiver::start(Handler handler) {
    if(!handler) throw std::invalid_argument("missing receiver");
    start_routed([cb=std::move(handler)](const auto&,std::uint64_t,const auto& bytes){cb(bytes);});
}
void SomeIpReceiver::start_routed(RoutedHandler handler) { endpoint_->start(std::move(handler)); }
bool SomeIpReceiver::wait_ready(std::chrono::milliseconds timeout) { return endpoint_->wait_ready(timeout); }
void SomeIpReceiver::check_health() const { endpoint_->check_health(); }
void SomeIpReceiver::stop() { endpoint_->stop(); }
} // namespace vlg
