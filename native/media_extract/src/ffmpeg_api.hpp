#pragma once

#include "protocol.hpp"
#include <array>
#include <filesystem>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavutil/dict.h>
#include <libavutil/frame.h>
#include <libavutil/imgutils.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
#include <libswscale/swscale.h>
}

namespace solin::media {

constexpr std::array<unsigned, 4> minimum_versions = {
    AV_VERSION_INT(62, 3, 100), AV_VERSION_INT(62, 11, 100), AV_VERSION_INT(60, 8, 100),
    AV_VERSION_INT(9, 1, 100)};
constexpr std::array<unsigned, 4> compiled_versions = {
    LIBAVFORMAT_VERSION_INT, LIBAVCODEC_VERSION_INT, LIBAVUTIL_VERSION_INT, LIBSWSCALE_VERSION_INT};
constexpr bool valid_sdk() {
    for (std::size_t i = 0; i < compiled_versions.size(); ++i) {
        if (AV_VERSION_MAJOR(compiled_versions[i]) != AV_VERSION_MAJOR(minimum_versions[i]) ||
            compiled_versions[i] < minimum_versions[i])
            return false;
    }
    return true;
}
static_assert(
    valid_sdk(),
    "FFmpeg SDK must match the FFmpeg 8 ABI and minimum versions");

// Function pointer types come exclusively from the public SDK declarations.
#define SOLIN_FORMAT_FUNCTIONS(X)                                                                  \
    X(avformat_version)                                                                            \
    X(avformat_alloc_context)                                                                      \
    X(avformat_open_input)                                                                         \
    X(avformat_find_stream_info)                                                                   \
    X(avformat_close_input) X(av_read_frame) X(avformat_seek_file) X(avformat_network_init)        \
        X(avformat_network_deinit) X(av_guess_sample_aspect_ratio) X(av_find_best_stream)          \
        X(avio_alloc_context) X(avio_context_free) X(avio_flush) X(av_find_input_format)            \
        X(avformat_alloc_output_context2) X(avformat_free_context) X(avformat_new_stream)           \
        X(avformat_write_header) X(av_interleaved_write_frame) X(av_write_trailer)
#define SOLIN_CODEC_FUNCTIONS(X)                                                                   \
    X(avcodec_version)                                                                             \
    X(avcodec_find_decoder)                                                                        \
    X(avcodec_alloc_context3)                                                                      \
    X(avcodec_parameters_to_context)                                                               \
    X(avcodec_open2) X(avcodec_free_context) X(avcodec_send_packet) X(avcodec_receive_frame)       \
        X(avcodec_flush_buffers) X(av_packet_alloc) X(av_packet_free) X(av_packet_unref)           \
        X(avcodec_find_encoder_by_name) X(avcodec_find_decoder_by_name) X(av_new_packet)            \
        X(avcodec_parameters_from_context) X(avcodec_send_frame) X(avcodec_receive_packet)          \
        X(av_packet_rescale_ts)
#define SOLIN_UTIL_FUNCTIONS(X)                                                                    \
    X(avutil_version)                                                                              \
    X(av_dict_set)                                                                                 \
    X(av_dict_get)                                                                                 \
    X(av_dict_free)                                                                                \
    X(av_frame_alloc) X(av_frame_free) X(av_frame_unref) X(av_frame_get_side_data) X(av_rescale_q) \
        X(av_log_set_callback) X(av_strerror) X(av_image_check_size2) X(av_pix_fmt_desc_get)         \
        X(av_malloc) X(av_free) X(av_get_packed_sample_fmt) X(av_get_bytes_per_sample)               \
        X(av_sample_fmt_is_planar) X(av_frame_get_buffer) X(av_frame_make_writable)                 \
        X(av_channel_layout_default) X(av_opt_set)
#define SOLIN_SCALE_FUNCTIONS(X)                                                                   \
    X(swscale_version)                                                                             \
    X(sws_getContext)                                                                              \
    X(sws_scale)                                                                                   \
    X(sws_freeContext) X(sws_isSupportedInput) X(sws_setColorspaceDetails) X(sws_getCoefficients)

class FFmpeg final {
  public:
    explicit FFmpeg(const std::filesystem::path& runtime_directory);
    ~FFmpeg();
    FFmpeg(const FFmpeg&) = delete;
    FFmpeg& operator=(const FFmpeg&) = delete;
    std::array<unsigned, 4> runtime_versions{};
    std::string version_header() const;
#define SOLIN_DECLARE(name) decltype(&::name) name = nullptr;
    SOLIN_FORMAT_FUNCTIONS(SOLIN_DECLARE)
    SOLIN_CODEC_FUNCTIONS(SOLIN_DECLARE)
    SOLIN_UTIL_FUNCTIONS(SOLIN_DECLARE)
    SOLIN_SCALE_FUNCTIONS(SOLIN_DECLARE)
#undef SOLIN_DECLARE
  private:
    std::array<void*, 4> handles_{};
    std::array<std::string, 4> library_paths_{};
    bool network_initialized_ = false;
    void close() noexcept;
};

class Dictionary final {
  public:
    explicit Dictionary(FFmpeg& api) : api_(api) {}
    Dictionary(const Dictionary&) = delete;
    Dictionary& operator=(const Dictionary&) = delete;
    ~Dictionary() { api_.av_dict_free(&value); }
    void set(const char* key, const char* text) {
        if (api_.av_dict_set(&value, key, text, 0) < 0)
            throw Failure("transient", "resource_exhausted", "Cannot allocate media options");
    }
    AVDictionary* value = nullptr;

  private:
    FFmpeg& api_;
};

std::filesystem::path executable_directory();
std::filesystem::path runtime_directory();

template <typename T> class AvOwner final {
  public:
    AvOwner(T* value, void (*release)(T**)) : value_(value), release_(release) {}
    ~AvOwner() { release_(&value_); }
    AvOwner(const AvOwner&) = delete;
    AvOwner& operator=(const AvOwner&) = delete;
    T* get() const noexcept { return value_; }
    T** address() noexcept { return &value_; }

  private:
    T* value_;
    void (*release_)(T**);
};

} // namespace solin::media
