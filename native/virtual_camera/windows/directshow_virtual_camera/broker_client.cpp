#include "broker_client.hpp"

#include "solin/virtual_camera/virtual_camera_broker_protocol.hpp"
#include "solin/virtual_camera/windows_virtual_camera_contract.hpp"

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <bcrypt.h>

#ifdef SOLIN_VIRTUAL_CAMERA_TEST_ENDPOINT
#include "broker_test_endpoint.hpp"

// The harness must identify an isolated binary before it opens a graph.
extern "C" __declspec(dllexport) void SolinTestEndpoint() {}
#endif

#include <array>
#include <chrono>
#include <cstddef>
#include <filesystem>
#include <limits>
#include <span>
#include <stdexcept>
#include <string_view>
#include <utility>

namespace solin::virtual_camera::windows_virtual_camera {
namespace {

using namespace std::chrono_literals;
constexpr auto kBrokerTimeout = 500ms;
constexpr auto kReconnectInterval = 250ms;
constexpr auto kProducerStaleTimeout = 1500ms;

class UniqueHandle final {
  public:
    explicit UniqueHandle(HANDLE value = nullptr) noexcept : value_(value) {}
    ~UniqueHandle() { reset(); }
    UniqueHandle(const UniqueHandle&) = delete;
    UniqueHandle& operator=(const UniqueHandle&) = delete;
    UniqueHandle(UniqueHandle&& other) noexcept
        : value_(std::exchange(other.value_, nullptr)) {}
    UniqueHandle& operator=(UniqueHandle&& other) noexcept {
        if (this != &other) {
            reset(std::exchange(other.value_, nullptr));
        }
        return *this;
    }
    void reset(HANDLE value = nullptr) noexcept {
        if (value_ != nullptr && value_ != INVALID_HANDLE_VALUE) {
            static_cast<void>(CloseHandle(value_));
        }
        value_ = value;
    }
    [[nodiscard]] HANDLE get() const noexcept { return value_; }
    [[nodiscard]] HANDLE release() noexcept {
        return std::exchange(value_, nullptr);
    }
    [[nodiscard]] explicit operator bool() const noexcept {
        return value_ != nullptr && value_ != INVALID_HANDLE_VALUE;
    }

  private:
    HANDLE value_{nullptr};
};

[[nodiscard]] bool cancel_and_drain(HANDLE pipe, OVERLAPPED& overlapped,
                                    DWORD& transferred) noexcept {
    static_cast<void>(CancelIoEx(pipe, &overlapped));
    return GetOverlappedResult(pipe, &overlapped, &transferred, TRUE) != FALSE;
}

[[nodiscard]] bool pipe_io(HANDLE pipe, const std::span<std::uint8_t> bytes,
                           const bool write) noexcept {
    const auto deadline = std::chrono::steady_clock::now() + kBrokerTimeout;
    std::size_t offset = 0U;
    while (offset < bytes.size()) {
        const UniqueHandle event{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
        if (!event) {
            return false;
        }
        OVERLAPPED overlapped{};
        overlapped.hEvent = event.get();
        DWORD transferred = 0U;
        const auto remaining = static_cast<DWORD>(bytes.size() - offset);
        const auto started =
            write ? WriteFile(pipe, bytes.data() + offset, remaining,
                              &transferred, &overlapped)
                  : ReadFile(pipe, bytes.data() + offset, remaining,
                             &transferred, &overlapped);
        if (started == FALSE) {
            if (GetLastError() != ERROR_IO_PENDING) {
                return false;
            }
            const auto now = std::chrono::steady_clock::now();
            if (now >= deadline) {
                return cancel_and_drain(pipe, overlapped, transferred) &&
                       transferred == remaining;
            }
            const auto wait_ms = static_cast<DWORD>(
                std::chrono::duration_cast<std::chrono::milliseconds>(deadline -
                                                                      now)
                    .count());
            if (WaitForSingleObject(event.get(), wait_ms) != WAIT_OBJECT_0) {
                return cancel_and_drain(pipe, overlapped, transferred) &&
                       transferred == remaining;
            }
            if (GetOverlappedResult(pipe, &overlapped, &transferred, FALSE) ==
                FALSE) {
                return false;
            }
        }
        if (transferred == 0U) {
            return false;
        }
        offset += transferred;
    }
    return true;
}

[[nodiscard]] std::wstring utf8_to_utf16(const std::string_view value) {
    if (value.empty() ||
        value.size() > static_cast<std::size_t>((std::numeric_limits<int>::max)())) {
        throw std::invalid_argument("virtual_camera_broker_path_invalid");
    }
    const auto source_size = static_cast<int>(value.size());
    const auto required = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
                                               value.data(), source_size, nullptr,
                                               0);
    if (required <= 0) {
        throw std::invalid_argument("virtual_camera_broker_path_invalid");
    }
    std::wstring result(static_cast<std::size_t>(required), L'\0');
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, value.data(),
                            source_size, result.data(), required) != required) {
        throw std::invalid_argument("virtual_camera_broker_path_invalid");
    }
    return result;
}

[[nodiscard]] std::unique_ptr<SharedVideoFrameReader> open_frame_reader(
    const VirtualCameraBrokerResponse& response) {
    const auto path = utf8_to_utf16(response.mapping_file_path_utf8);
    if (!std::filesystem::path{path}.is_absolute()) {
        throw std::invalid_argument("virtual_camera_broker_path_invalid");
    }
    const UniqueHandle file{CreateFileW(
        path.c_str(), GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr,
        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL | FILE_FLAG_RANDOM_ACCESS, nullptr)};
    if (!file) {
        throw std::runtime_error("virtual_camera_broker_file_unavailable");
    }
    LARGE_INTEGER file_size{};
    if (GetFileSizeEx(file.get(), &file_size) == FALSE ||
        file_size.QuadPart < 0 ||
        static_cast<std::uint64_t>(file_size.QuadPart) != response.mapping_size) {
        throw std::runtime_error("virtual_camera_broker_file_invalid");
    }
    const UniqueHandle mapping{CreateFileMappingW(file.get(), nullptr, PAGE_READONLY,
                                                   0U, 0U, nullptr)};
    if (!mapping) {
        throw std::runtime_error("virtual_camera_broker_file_unavailable");
    }
    auto reader = make_shared_video_frame_reader(
        reinterpret_cast<std::uintptr_t>(mapping.get()), response.mapping_size);
    if (reader->configuration().generation != response.generation ||
        reader->configuration().layout != response.layout) {
        throw std::runtime_error("virtual_camera_broker_file_invalid");
    }
    return reader;
}

[[nodiscard]] bool connect_pipe(const std::wstring& pipe_name,
                                UniqueHandle& pipe) noexcept {
    if (WaitNamedPipeW(pipe_name.c_str(),
                       static_cast<DWORD>(kBrokerTimeout.count())) ==
        FALSE) {
        return false;
    }
    pipe = UniqueHandle{CreateFileW(
        pipe_name.c_str(), GENERIC_READ | GENERIC_WRITE, 0U, nullptr,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT |
            SECURITY_IDENTIFICATION,
        nullptr)};
    return static_cast<bool>(pipe);
}

[[nodiscard]] bool open_broker_generation(
    const std::wstring& pipe_name, VirtualCameraBrokerResponse& response,
    std::unique_ptr<SharedVideoFrameReader>& reader,
    std::uintptr_t& broker_connection) noexcept {
    try {
        VirtualCameraBrokerRequest request{};
        if (BCryptGenRandom(nullptr, request.nonce.data(),
                            static_cast<ULONG>(request.nonce.size()),
                            BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0) {
            return false;
        }
        UniqueHandle pipe;
        if (!connect_pipe(pipe_name, pipe)) {
            return false;
        }
        auto request_bytes = encode_virtual_camera_broker_request(request);
        std::array<std::uint8_t, kVirtualCameraBrokerResponseSize> response_bytes{};
        if (!pipe_io(pipe.get(), request_bytes, true) ||
            !pipe_io(pipe.get(), response_bytes, false)) {
            return false;
        }
        auto decoded = decode_virtual_camera_broker_response(response_bytes);
        if (decoded.nonce != request.nonce ||
            decoded.status != VirtualCameraBrokerStatus::ok ||
            decoded.layout.pixel_format != VideoFramePixelFormat::nv12) {
            return false;
        }
        auto opened_reader = open_frame_reader(decoded);
        // Protocol v3 originally ended the broker exchange after this response.
        // A one-byte marker extends it into a presence lease without changing
        // the framed handshake, so new filters remain compatible with older
        // engines while new engines can distinguish legacy clients exactly.
        std::array<std::uint8_t, 1U> presence_marker{
            kVirtualCameraBrokerPresenceMarker};
        static_cast<void>(pipe_io(pipe.get(), presence_marker, true));
        response = std::move(decoded);
        reader = std::move(opened_reader);
        broker_connection = reinterpret_cast<std::uintptr_t>(pipe.release());
        return true;
    } catch (...) {
        return false;
    }
}

void close_broker_connection(std::uintptr_t& connection) noexcept {
    if (connection == 0U) {
        return;
    }
    static_cast<void>(CloseHandle(reinterpret_cast<HANDLE>(connection)));
    connection = 0U;
}

} // namespace

BrokerFrameProvider::BrokerFrameProvider() noexcept {
    try {
#ifdef SOLIN_VIRTUAL_CAMERA_TEST_ENDPOINT
        pipe_name_ = test_broker_pipe_name();
#else
        pipe_name_ = current_user_broker_pipe_name();
#endif
    } catch (...) {
        // Identity or thread creation failure must not prevent an offline camera
        // graph from opening and receiving its pre-rendered standby frame.
        pipe_name_.clear();
    }
}

BrokerFrameProvider::BrokerFrameProvider(std::wstring pipe_name) noexcept
    : pipe_name_(std::move(pipe_name)) {}

BrokerFrameProvider::~BrokerFrameProvider() { stop(); }

void BrokerFrameProvider::start() noexcept {
    try {
        std::scoped_lock lifecycle_lock{lifecycle_mutex_};
        if (reconnect_worker_.joinable() || pipe_name_.empty()) {
            return;
        }
        {
            std::scoped_lock lock{mutex_};
            stop_requested_.store(false);
            reconnect_requested_ = true;
        }
        reconnect_worker_ = std::thread([this]() noexcept { reconnect_loop(); });
        reconnect_wakeup_.notify_one();
    } catch (...) {
    }
}

void BrokerFrameProvider::stop() noexcept {
    std::scoped_lock lifecycle_lock{lifecycle_mutex_};
    stop_requested_.store(true);
    reconnect_wakeup_.notify_all();
    if (reconnect_worker_.joinable()) {
        reconnect_worker_.join();
    }
    try {
        std::scoped_lock lock{mutex_};
        reader_.reset();
        close_broker_connection(broker_connection_);
        generation_.store(0U);
        last_heartbeat_ = 0U;
        frame_generation_ = 0U;
        last_frame_sequence_ = 0U;
        reconnect_requested_ = false;
    } catch (...) {
    }
}

void BrokerFrameProvider::request_reconnect_locked() noexcept {
    reader_.reset();
    close_broker_connection(broker_connection_);
    generation_.store(0U);
    last_heartbeat_ = 0U;
    // Preserve sequence age across reconnects to the same ring. Opening that
    // mapping again is not evidence that its producer has published a new frame.
    reconnect_requested_ = true;
    reconnect_wakeup_.notify_one();
}

bool BrokerFrameProvider::visit_live_frame(
    const SharedVideoFrameReader::FrameVisitor& visitor) noexcept {
    if (!visitor) {
        return false;
    }
    try {
        std::unique_lock lock{mutex_};
        const auto now = std::chrono::steady_clock::now();
        if (reader_ == nullptr) {
            return false;
        }
        const auto heartbeat = reader_->heartbeat();
        if (heartbeat != 0U && heartbeat != last_heartbeat_) {
            last_heartbeat_ = heartbeat;
            last_heartbeat_progress_ = now;
        }
        if (now - last_heartbeat_progress_ >= kProducerStaleTimeout) {
            request_reconnect_locked();
            return false;
        }
        std::uint64_t sequence = 0U;
        bool fresh = false;
        const auto visited = reader_->visit_current_frame([&](const VideoFrameView& frame) {
            sequence = frame.sequence;
            fresh = sequence > last_frame_sequence_ ||
                    (sequence == last_frame_sequence_ &&
                     now - last_frame_progress_ < kProducerStaleTimeout);
            if (fresh) {
                visitor(frame);
            }
        });
        // Commit progress only after the reader validates the borrowed slot.
        if (visited && fresh) {
            if (sequence > last_frame_sequence_) {
                last_frame_sequence_ = sequence;
                last_frame_progress_ = now;
            }
            generation_.store(frame_generation_);
            return true;
        }
        if (now - last_frame_progress_ >= kProducerStaleTimeout) {
            // Keep the reader and presence lease while the heartbeat is healthy:
            // frames can resume in this same generation without a broker roundtrip.
            // An inactive generation also invalidates the filter's adapted cache.
            generation_.store(0U);
        }
        return false;
    } catch (...) {
        try {
            std::scoped_lock lock{mutex_};
            request_reconnect_locked();
        } catch (...) {
        }
        return false;
    }
}

std::uint64_t BrokerFrameProvider::generation() const noexcept {
    return generation_.load();
}

void BrokerFrameProvider::reconnect_loop() noexcept {
    while (!stop_requested_.load()) {
        {
            std::unique_lock lock{mutex_};
            reconnect_wakeup_.wait_for(
                lock, kReconnectInterval, [this]() {
                    return stop_requested_.load() || reconnect_requested_;
                });
            if (stop_requested_.load()) {
                return;
            }
            if (!reconnect_requested_ && reader_ != nullptr) {
                continue;
            }
            reconnect_requested_ = false;
        }

        VirtualCameraBrokerResponse response{};
        std::unique_ptr<SharedVideoFrameReader> reader;
        std::uintptr_t broker_connection = 0U;
        if (open_broker_generation(pipe_name_, response, reader,
                                   broker_connection)) {
            std::scoped_lock lock{mutex_};
            if (!stop_requested_.load()) {
                reader_.reset();
                close_broker_connection(broker_connection_);
                reader_ = std::move(reader);
                broker_connection_ = std::exchange(broker_connection, 0U);
                const auto now = std::chrono::steady_clock::now();
                if (frame_generation_ != response.generation) {
                    frame_generation_ = response.generation;
                    last_frame_sequence_ = 0U;
                    last_frame_progress_ = now;
                }
                generation_.store(
                    now - last_frame_progress_ < kProducerStaleTimeout ? response.generation : 0U);
                last_heartbeat_ = reader_->heartbeat();
                last_heartbeat_progress_ = now;
            }
            close_broker_connection(broker_connection);
        } else {
            std::unique_lock lock{mutex_};
            reconnect_wakeup_.wait_for(lock, kReconnectInterval, [this]() {
                return stop_requested_.load();
            });
            reconnect_requested_ = true;
        }
    }
}

} // namespace solin::virtual_camera::windows_virtual_camera
