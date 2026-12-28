#include "chapter_audio.hpp"
#include <algorithm>
#include <cstring>

namespace solin::media {
namespace {
[[noreturn]] void invalid_audio() {
    throw Failure("format", "invalid_audio", "Cannot decode chapter MP3");
}
} // namespace

ChapterAudio::ChapterAudio(FFmpeg& api, const std::string& source, const std::vector<Page>& pages,
                           Deadline& deadline)
    : api_(api), deadline_(deadline), input_(api, source, deadline),
      format_(api.avformat_alloc_context(), api.avformat_close_input),
      decoder_(nullptr, api.avcodec_free_context), packet_(api.av_packet_alloc(), api.av_packet_free),
      frame_(api.av_frame_alloc(), api.av_frame_free) {
    if (!format_.get() || !packet_.get() || !frame_.get())
        throw std::bad_alloc();
    const auto* demuxer = api.av_find_input_format("mp3");
    const auto* codec = api.avcodec_find_decoder_by_name("mp3float");
    if (!demuxer || !codec)
        throw Failure("permanent", "decoder_unavailable", "Missing FFmpeg MP3 support");
    input_.attach(*format_.get());
    format_.get()->interrupt_callback = {Deadline::callback, &deadline};
    format_.get()->max_streams = 32;
    const int status = api.avformat_open_input(format_.address(), nullptr, demuxer, nullptr);
    deadline_.check();
    if (status < 0)
        invalid_audio();
    // Avoid probing (and potentially decoding) embedded artwork.
    for (unsigned i = 0; i < format_.get()->nb_streams; ++i) {
        if (format_.get()->streams[i]->codecpar->codec_id == AV_CODEC_ID_MP3) {
            stream_ = static_cast<int>(i);
            break;
        }
    }
    if (stream_ < 0)
        invalid_audio();
    const auto* stream = format_.get()->streams[stream_];
    *decoder_.address() = api.avcodec_alloc_context3(codec);
    if (!decoder_.get())
        throw std::bad_alloc();
    if (api.avcodec_parameters_to_context(decoder_.get(), stream->codecpar) < 0)
        invalid_audio();
    decoder_.get()->pkt_timebase = stream->time_base;
    decoder_.get()->thread_count = 1;
    decoder_.get()->err_recognition = AV_EF_EXPLODE;
    if (api.avcodec_open2(decoder_.get(), codec, nullptr) < 0)
        invalid_audio();
    if (!decode())
        invalid_audio();

    // Anchor only after a gap. Rounding adjacent source starts independently
    // could duplicate or drop a sample at a page boundary.
    int64_t previous_end_ms = -1;
    for (const auto& page : pages) {
        if (page.start_ms != previous_end_ms) {
            const auto offset = sample_at(page.start_ms, rate()) - sample_at(page.output_ms, rate());
            runs_.push_back({offset, 0});
        }
        runs_.back().output_end = sample_at(page.output_ms + page.duration_ms, rate());
        previous_end_ms = page.start_ms + page.duration_ms;
    }
}

bool ChapterAudio::decode() {
    for (;;) {
        deadline_.check();
        const int status = api_.avcodec_receive_frame(decoder_.get(), frame_.get());
        if (status == AVERROR_EOF)
            return false;
        if (status == 0)
            break;
        if (status != AVERROR(EAGAIN))
            invalid_audio();
        int read;
        do {
            api_.av_packet_unref(packet_.get());
            read = api_.av_read_frame(format_.get(), packet_.get());
            deadline_.check();
        } while (read >= 0 && packet_.get()->stream_index != stream_);
        if ((read < 0 && read != AVERROR_EOF) || packet_.get()->size > 65536 ||
            (packet_.get()->flags & AV_PKT_FLAG_CORRUPT))
            invalid_audio();
        if (api_.avcodec_send_packet(decoder_.get(), read < 0 ? nullptr : packet_.get()) < 0)
            invalid_audio();
    }
    const auto& frame = *frame_.get();
    if (!rate_) {
        rate_ = frame.sample_rate;
        channels_ = frame.ch_layout.nb_channels;
    }
    if (frame.format != AV_SAMPLE_FMT_FLTP || frame.nb_samples <= 0 ||
        rate() < 8000 || rate() > 48000 || channels() < 1 || channels() > 2 ||
        frame.sample_rate != rate() || frame.ch_layout.nb_channels != channels() ||
        (frame.flags & AV_FRAME_FLAG_CORRUPT) || frame.decode_error_flags)
        invalid_audio();
    return true;
}

bool ChapterAudio::read_until(AVFrame& target, int64_t end_ms) {
    if (run_ == runs_.size() || cursor_ >= sample_at(end_ms, rate()))
        return false;
    if (api_.av_frame_make_writable(&target) < 0)
        throw std::bad_alloc();
    target.pts = cursor_;
    int filled = 0;
    while (filled < target.nb_samples && run_ < runs_.size()) {
        const auto& run = runs_[run_];
        const auto& frame = *frame_.get();
        const auto position = cursor_ + run.source_offset - frame_start_;
        if (position >= frame.nb_samples) {
            frame_start_ += frame.nb_samples;
            if (decode())
                continue;
            // Only the final endpoint may round past EOF by up to half a millisecond.
            if (run_ + 1 != runs_.size() || (run.output_end - cursor_) * 2000 > rate())
                throw Failure("format", "audio_too_short", "Chapter ends before the requested trim");
            run_ = runs_.size();
            break;
        }
        const int count = static_cast<int>(std::min<int64_t>(
            {target.nb_samples - filled, frame.nb_samples - position, run.output_end - cursor_}));
        for (int channel = 0; channel < channels(); ++channel)
            std::memcpy(target.data[channel] + filled * sizeof(float),
                        frame.data[channel] + position * sizeof(float),
                        count * sizeof(float));
        filled += count;
        cursor_ += count;
        if (cursor_ == run.output_end)
            ++run_;
    }
    target.nb_samples = filled;
    return filled != 0;
}

} // namespace solin::media
