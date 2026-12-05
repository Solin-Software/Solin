#include "trailing_silence.hpp"
#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstring>
#include <limits>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#endif

namespace solin::media {
namespace {
std::FILE* open_audio_input(const std::filesystem::path& path) {
#ifdef _WIN32
    // A retired cache entry can be removed even if the parent exited while
    // FFmpeg still owned its read handle.
    HANDLE handle = CreateFileW(path.c_str(), GENERIC_READ,
                                FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                nullptr, OPEN_EXISTING, FILE_FLAG_RANDOM_ACCESS, nullptr);
    if (handle == INVALID_HANDLE_VALUE)
        return nullptr;
    const int descriptor = _open_osfhandle(reinterpret_cast<intptr_t>(handle), _O_RDONLY | _O_BINARY);
    if (descriptor < 0) {
        CloseHandle(handle);
        return nullptr;
    }
    auto* file = _fdopen(descriptor, "rb");
    if (!file)
        _close(descriptor);
    return file;
#else
    return std::fopen(path.c_str(), "rb");
#endif
}

int seek_audio_input(std::FILE* file, int64_t offset, int origin) {
#ifdef _WIN32
    return _fseeki64(file, offset, origin);
#else
    return fseeko(file, offset, origin);
#endif
}

int64_t audio_input_position(std::FILE* file) {
#ifdef _WIN32
    return _ftelli64(file);
#else
    return ftello(file);
#endif
}
} // namespace

BoundedAudioInput::BoundedAudioInput(FFmpeg& api, const std::string& path, Deadline& deadline)
    : api_(api), deadline_(deadline),
      file_(open_audio_input(std::filesystem::u8path(path)), std::fclose) {
    if (!file_ || seek_audio_input(file_.get(), 0, SEEK_END) != 0)
        throw Failure("format", "audio_input_unavailable", "Cannot open seekable audio input");
    size_ = audio_input_position(file_.get());
    if (size_ <= 0 || seek_audio_input(file_.get(), 0, SEEK_SET) != 0)
        throw Failure("format", "audio_input_unavailable", "Cannot open seekable audio input");
    constexpr int buffer_size = 32 * 1024;
    auto* buffer = static_cast<uint8_t*>(api_.av_malloc(buffer_size));
    if (buffer)
        io_ = api_.avio_alloc_context(buffer, buffer_size, 0, this, read, nullptr, seek);
    if (!io_) {
        api_.av_free(buffer);
        throw Failure("transient", "resource_exhausted", "Cannot allocate audio input buffer");
    }
}

BoundedAudioInput::~BoundedAudioInput() {
    api_.av_free(io_->buffer);
    api_.avio_context_free(&io_);
}

void BoundedAudioInput::attach(AVFormatContext& format) const {
    format.pb = io_;
    format.flags |= AVFMT_FLAG_CUSTOM_IO;
    format.io_open = [](AVFormatContext*, AVIOContext**, const char*, int, AVDictionary**) {
        return AVERROR(EACCES); // Playlists and external tracks cannot open other inputs.
    };
}

int BoundedAudioInput::read(void* opaque, uint8_t* buffer, int count) {
    auto& input = *static_cast<BoundedAudioInput*>(opaque);
    if (Deadline::callback(&input.deadline_))
        return AVERROR_EXIT;
    if (input.position_ == input.size_)
        return AVERROR_EOF;
    if (input.remaining_ <= 0)
        return AVERROR_EXIT;
    const int bytes = static_cast<int>(std::min<int64_t>(
        std::min(count, input.remaining_), input.size_ - input.position_));
    const auto read = static_cast<int>(std::fread(buffer, 1, static_cast<std::size_t>(bytes),
                                                input.file_.get()));
    if (read <= 0)
        return AVERROR(EIO);
    input.position_ += read;
    input.remaining_ -= read;
    return read;
}

int64_t BoundedAudioInput::seek(void* opaque, int64_t offset, int whence) {
    auto& input = *static_cast<BoundedAudioInput*>(opaque);
    if (Deadline::callback(&input.deadline_) || input.remaining_ <= 0)
        return AVERROR_EXIT;
    if (whence == AVSEEK_SIZE)
        return input.size_;
    whence &= ~AVSEEK_FORCE;
    int64_t base = 0;
    switch (whence) {
    case SEEK_SET: break;
    case SEEK_CUR: base = input.position_; break;
    case SEEK_END: base = input.size_; break;
    default: return AVERROR(EINVAL);
    }
    if (offset < -base || offset > input.size_ - base)
        return AVERROR(EINVAL);
    if (seek_audio_input(input.file_.get(), base + offset, SEEK_SET) != 0)
        return AVERROR(EIO);
    input.position_ = base + offset;
    return input.position_;
}

namespace {
constexpr AVRational microseconds{1, AV_TIME_BASE};
constexpr int64_t maximum_window_us = 32 * AV_TIME_BASE;
constexpr int64_t timestamp_limit_us = int64_t{1} << 53;

template <typename Sample> double normalized_sample(const uint8_t* data) {
    Sample sample;
    std::memcpy(&sample, data, sizeof(sample));
    if constexpr (std::numeric_limits<Sample>::is_integer) {
        const double center = double(std::numeric_limits<Sample>::max()) / 2.0 + 0.5;
        if constexpr (std::numeric_limits<Sample>::is_signed)
            return double(sample) / (2.0 * center);
        else
            return (double(sample) - center) / center;
    } else {
        return double(sample);
    }
}

using ReadSample = double (*)(const uint8_t*);

ReadSample sample_reader(AVSampleFormat packed) {
    switch (packed) {
    case AV_SAMPLE_FMT_U8: return normalized_sample<uint8_t>;
    case AV_SAMPLE_FMT_S16: return normalized_sample<int16_t>;
    case AV_SAMPLE_FMT_S32: return normalized_sample<int32_t>;
    case AV_SAMPLE_FMT_S64: return normalized_sample<int64_t>;
    case AV_SAMPLE_FMT_FLT: return normalized_sample<float>;
    case AV_SAMPLE_FMT_DBL: return normalized_sample<double>;
    default: return nullptr;
    }
}

struct Scan {
    std::optional<int64_t> first_us;
    std::optional<int64_t> last_loud_end_us;
    bool complete = false;
};

// Inspect samples backwards so a block which ends with sound usually costs one sample.
bool inspect_frame(FFmpeg& api, const AVFrame& frame, AVRational time_base, int64_t origin_us,
                   int64_t lower_us, int64_t upper_us, double limit, Scan& scan, bool& past_end) {
    const int64_t pts = frame.best_effort_timestamp;
    if (pts == AV_NOPTS_VALUE || frame.flags & AV_FRAME_FLAG_CORRUPT || frame.decode_error_flags ||
        frame.sample_rate <= 0 || frame.sample_rate > 768000 ||
        frame.nb_samples <= 0 || frame.nb_samples > 1048576)
        return false;
    const int64_t absolute = api.av_rescale_q(pts, time_base, microseconds);
    if (absolute <= -timestamp_limit_us || absolute >= timestamp_limit_us)
        return false;
    const int64_t start = absolute - origin_us;
    if (!scan.first_us)
        scan.first_us = start;
    const int64_t duration = (int64_t{frame.nb_samples} * AV_TIME_BASE + frame.sample_rate - 1)
                             / frame.sample_rate;
    if (start >= upper_us) {
        past_end = true;
        return true;
    }
    if (start + duration <= lower_us)
        return true;
    const auto format = static_cast<AVSampleFormat>(frame.format);
    const bool planar = api.av_sample_fmt_is_planar(format) != 0;
    const int channels = frame.ch_layout.nb_channels;
    const int width = api.av_get_bytes_per_sample(format);
    const auto read = sample_reader(api.av_get_packed_sample_fmt(format));
    if (!read || width <= 0 || channels <= 0 || channels > 64 || !frame.extended_data)
        return false;
    for (int plane = 0; plane < (planar ? channels : 1); ++plane) {
        if (!frame.extended_data[plane])
            return false;
    }
    const auto index_at = [&](int64_t time, int rounding) {
        if (time <= start)
            return 0;
        if (time >= start + duration)
            return frame.nb_samples;
        return static_cast<int>(((time - start) * frame.sample_rate + rounding)
                                / AV_TIME_BASE);
    };
    const int first = index_at(lower_us, 0);
    for (int index = index_at(upper_us, AV_TIME_BASE - 1) - 1; index >= first; --index) {
        for (int channel = 0; channel < channels; ++channel) {
            const auto* plane = frame.extended_data[planar ? channel : 0];
            const int offset = planar ? index : index * channels + channel;
            const double value = read(plane + int64_t{offset} * width);
            if (!(std::abs(value) <= limit)) {
                const auto end = start + ((int64_t{index} + 1) * AV_TIME_BASE + frame.sample_rate - 1)
                                         / frame.sample_rate;
                scan.last_loud_end_us = std::max(end, scan.last_loud_end_us.value_or(end));
                return true;
            }
        }
    }
    return true;
}

Scan decode_window(FFmpeg& api, AVFormatContext& format, AVStream& stream, AVCodecContext& decoder,
                   AVPacket& packet, AVFrame& frame, const SilenceWindow& window,
                   int64_t origin_us, int64_t begin_us, double limit, Deadline& deadline) {
    api.avcodec_flush_buffers(&decoder);
    Scan result;
    std::optional<int64_t> previous_pts;
    bool draining = false;
    for (;;) {
        deadline.check();
        const int received = api.avcodec_receive_frame(&decoder, &frame);
        if (received >= 0) {
            const int64_t pts = frame.best_effort_timestamp;
            bool past_end = false;
            const bool valid = (!previous_pts || pts >= *previous_pts) &&
                               inspect_frame(api, frame, stream.time_base, origin_us, begin_us,
                                             window.to_eof ? std::numeric_limits<int64_t>::max()
                                                           : window.end_ms * 1000,
                                             limit, result, past_end);
            api.av_frame_unref(&frame);
            if (!valid)
                return {};
            if (past_end) {
                result.complete = true;
                return result;
            }
            previous_pts = pts;
            continue;
        }
        if (received == AVERROR_EOF) {
            result.complete = draining && !format.pb->error;
            return result;
        }
        if (received != AVERROR(EAGAIN) || draining)
            return {};
        int status;
        do {
            deadline.check();
            api.av_packet_unref(&packet);
            status = api.av_read_frame(&format, &packet);
        } while (status >= 0 && packet.stream_index != stream.index);
        if (status == AVERROR_EOF) {
            draining = true;
        } else if (status < 0 || packet.flags & AV_PKT_FLAG_CORRUPT) {
            return {};
        }
        const int sent = api.avcodec_send_packet(&decoder, draining ? nullptr : &packet);
        if (sent < 0)
            return {};
    }
}
} // namespace

std::optional<Result::Silence> analyze_trailing_silence(
    FFmpeg& api, AVFormatContext& format, const SilenceWindow& window, Deadline& deadline) {
    // Match the playback timeline: zero is the start of the container, including
    // any initial gap between the video and audio streams.
    const int index = api.av_find_best_stream(&format, AVMEDIA_TYPE_AUDIO, -1, -1, nullptr, 0);
    const int64_t start = window.start_ms * 1000;
    const int64_t end = window.end_ms * 1000;
    if (index == AVERROR_STREAM_NOT_FOUND)
        return Result::Silence{start};
    if (index < 0 || (window.to_eof && format.duration / 1000 != window.end_ms))
        return std::nullopt;
    const int64_t origin_us = format.start_time == AV_NOPTS_VALUE ? 0 : format.start_time;
    if (origin_us <= -timestamp_limit_us || origin_us >= timestamp_limit_us)
        return std::nullopt;
    auto& stream = *format.streams[index];
    const auto* codec = api.avcodec_find_decoder(stream.codecpar->codec_id);
    if (!codec || stream.time_base.num <= 0 || stream.time_base.den <= 0)
        return std::nullopt;
    AvOwner decoder(api.avcodec_alloc_context3(codec), api.avcodec_free_context);
    AvOwner packet(api.av_packet_alloc(), api.av_packet_free);
    AvOwner frame(api.av_frame_alloc(), api.av_frame_free);
    if (!decoder.get() || !packet.get() || !frame.get() ||
        api.avcodec_parameters_to_context(decoder.get(), stream.codecpar) < 0)
        return std::nullopt;
    decoder.get()->thread_count = 1;
    decoder.get()->thread_type = 0;
    decoder.get()->err_recognition = AV_EF_CAREFUL | AV_EF_EXPLODE;
    decoder.get()->pkt_timebase = stream.time_base;
    if (api.avcodec_open2(decoder.get(), codec, nullptr) < 0)
        return std::nullopt;
    const double limit = std::pow(10.0, double(window.peak_dbfs) / 20.0);
    for (int64_t extent = 4 * AV_TIME_BASE; extent <= maximum_window_us; extent *= 2) {
        const int64_t begin = std::max(start, end - extent);
        const auto target = api.av_rescale_q(origin_us + begin, microseconds, stream.time_base);
        if (api.avformat_seek_file(&format, stream.index, std::numeric_limits<int64_t>::min(),
                                  target, target, 0) >= 0) {
            const auto scan = decode_window(api, format, stream, *decoder.get(), *packet.get(),
                                            *frame.get(), window, origin_us, begin, limit, deadline);
            if (!scan.complete)
                return std::nullopt;
            if (scan.last_loud_end_us && *scan.last_loud_end_us >= end)
                return Result::Silence{std::nullopt};
            if (scan.last_loud_end_us)
                return Result::Silence{std::max(start, *scan.last_loud_end_us)};
            if (begin == start && scan.first_us && (start == 0 || *scan.first_us <= start))
                return Result::Silence{start};
        }
        if (begin == start)
            break;
    }
    return std::nullopt;
}
} // namespace solin::media
