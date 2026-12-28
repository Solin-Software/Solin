#include "video_encoder.hpp"
#include "chapter_audio.hpp"
#include "video_timeline.hpp"
#include <fstream>
#include <memory>
#include <numeric>

namespace solin::media {
namespace {

std::ifstream open_file(const std::string& name, int limit, int& size) {
    const auto path = std::filesystem::u8path(name);
    std::error_code error;
    const auto bytes = std::filesystem::file_size(path, error);
    if (error || !bytes || bytes > static_cast<uintmax_t>(limit))
        throw Failure("permanent", "invalid_input", "Missing, empty or oversized video input");
    size = static_cast<int>(bytes);
    std::ifstream file(path, std::ios::binary);
    if (!file)
        throw Failure("permanent", "invalid_input", "Cannot open video input");
    return file;
}

std::vector<Page> read_pages(const VideoRequest& request) {
    int size;
    auto file = open_file(request.manifest, 1024 * 1024, size);
    std::string text(static_cast<std::size_t>(size), '\0');
    if (!file.read(text.data(), size))
        throw Failure("permanent", "invalid_pages", "Cannot read page list");
    return parse_pages(text);
}

void load_png(FFmpeg& api, const std::string& path, AVFrame& target) {
    const int width = target.width, height = target.height;
    const auto* codec = api.avcodec_find_decoder(AV_CODEC_ID_PNG);
    if (!codec)
        throw Failure("permanent", "decoder_unavailable", "Missing FFmpeg PNG decoder");
    AvOwner decoder(api.avcodec_alloc_context3(codec), api.avcodec_free_context);
    AvOwner packet(api.av_packet_alloc(), api.av_packet_free);
    AvOwner image(api.av_frame_alloc(), api.av_frame_free);
    if (!decoder.get() || !packet.get() || !image.get())
        throw std::bad_alloc();
    decoder.get()->thread_count = 1;
    decoder.get()->max_pixels = width * height;
    decoder.get()->err_recognition = AV_EF_CRCCHECK | AV_EF_EXPLODE;
    int bytes;
    auto file = open_file(path, 16 * 1024 * 1024, bytes);
    if (api.av_new_packet(packet.get(), bytes) < 0)
        throw std::bad_alloc();
    const auto* frame = image.get();
    if (!file.read(reinterpret_cast<char*>(packet.get()->data), bytes) ||
        api.avcodec_open2(decoder.get(), codec, nullptr) < 0 ||
        api.avcodec_send_packet(decoder.get(), packet.get()) < 0 ||
        api.avcodec_receive_frame(decoder.get(), image.get()) < 0 ||
        frame->width != width || frame->height != height || (frame->flags & AV_FRAME_FLAG_CORRUPT))
        throw Failure("format", "invalid_page", "PNG must match the video dimensions");

    std::unique_ptr<SwsContext, decltype(api.sws_freeContext)> scaler(
        api.sws_getContext(width, height, static_cast<AVPixelFormat>(frame->format),
                           width, height, AV_PIX_FMT_YUV420P, SWS_BICUBIC, nullptr, nullptr, nullptr),
        api.sws_freeContext);
    const auto* coefficients = api.sws_getCoefficients(SWS_CS_ITU709);
    if (!scaler || api.sws_setColorspaceDetails(scaler.get(), coefficients, 1, coefficients, 0,
                                                 0, 1 << 16, 1 << 16) < 0 ||
        api.sws_scale(scaler.get(), frame->data, frame->linesize, 0, height,
                      target.data, target.linesize) != height)
        throw Failure("format", "invalid_page", "Cannot convert page pixels");
}

[[noreturn]] void mux_error() {
    throw Failure("transient", "output_failed", "Cannot write MP4");
}

class Track final {
  public:
    Track(FFmpeg& api, AVFormatContext& mux, const char* name)
        : api_(api), mux_(mux), codec_(api.avcodec_find_encoder_by_name(name)),
          context_(nullptr, api.avcodec_free_context), packet_(api.av_packet_alloc(), api.av_packet_free),
          frame_(api.av_frame_alloc(), api.av_frame_free) {
        if (!codec_)
            throw Failure("permanent", "encoder_unavailable", std::string("Missing encoder: ") + name);
        *context_.address() = api.avcodec_alloc_context3(codec_);
        stream_ = api.avformat_new_stream(&mux_, nullptr);
        if (!context_.get() || !packet_.get() || !frame_.get() || !stream_)
            throw std::bad_alloc();
        context_.get()->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
    }

    void open_video(const VideoRequest& request) {
        auto& ctx = *context_.get();
        ctx.time_base = {1, 1000};
        ctx.framerate = {request.fps, 1};
        ctx.width = request.width();
        ctx.height = request.height;
        ctx.pix_fmt = AV_PIX_FMT_YUV420P;
        ctx.colorspace = AVCOL_SPC_BT709;
        ctx.color_range = AVCOL_RANGE_MPEG;
        // Pages are random access points. Bound seek work on unusually long stills.
        ctx.gop_size = request.fps * 60;
        ctx.max_b_frames = 0;
        ctx.thread_count = 2;
        ctx.flags |= AV_CODEC_FLAG_FRAME_DURATION;
        if (api_.av_opt_set(ctx.priv_data, "preset", request.preset.c_str(), 0) < 0 ||
            api_.av_opt_set(ctx.priv_data, "tune", "zerolatency", 0) < 0 ||
            api_.av_opt_set(ctx.priv_data, "forced-idr", "1", 0) < 0 ||
            api_.av_opt_set(ctx.priv_data, "crf", std::to_string(request.crf).c_str(), 0) < 0)
            throw Failure("permanent", "encoder_unavailable", "Cannot configure libx264");
        stream_->avg_frame_rate = ctx.framerate;
        open();
        frame().width = ctx.width;
        frame().height = ctx.height;
        frame().format = ctx.pix_fmt;
        frame().colorspace = ctx.colorspace;
        frame().color_range = ctx.color_range;
    }

    void open_audio(const ChapterAudio& source, int kbps) {
        auto& ctx = *context_.get();
        ctx.sample_rate = source.rate();
        ctx.time_base = {1, ctx.sample_rate};
        ctx.sample_fmt = AV_SAMPLE_FMT_FLTP;
        ctx.bit_rate = source.channels() * kbps * 1000;
        ctx.thread_count = 1;
        api_.av_channel_layout_default(&ctx.ch_layout, source.channels());
        open();
        frame().format = ctx.sample_fmt;
        frame().sample_rate = ctx.sample_rate;
        api_.av_channel_layout_default(&frame().ch_layout, source.channels());
        frame().nb_samples = ctx.frame_size;
    }

    AVFrame& frame() const { return *frame_.get(); }

    void send(AVFrame* input) {
        if (api_.avcodec_send_frame(context_.get(), input) < 0)
            encoding_error();
        for (;;) {
            auto* packet = packet_.get();
            const int status = api_.avcodec_receive_packet(context_.get(), packet);
            if (status == AVERROR(EAGAIN) && input)
                return;
            if (status == AVERROR_EOF && !input)
                return;
            if (status < 0)
                encoding_error();
            api_.av_packet_rescale_ts(packet, context_.get()->time_base, stream_->time_base);
            packet->stream_index = stream_->index;
            if (api_.av_interleaved_write_frame(&mux_, packet) < 0 || mux_.pb->error < 0)
                mux_error();
        }
    }

  private:
    [[noreturn]] void encoding_error() const {
        throw Failure("format", "encode_failed", std::string("Cannot encode ") + codec_->name);
    }

    void open() {
        auto* ctx = context_.get();
        if (api_.avcodec_open2(ctx, codec_, nullptr) < 0 ||
            api_.avcodec_parameters_from_context(stream_->codecpar, ctx) < 0)
            encoding_error();
        stream_->time_base = ctx->time_base;
    }

    FFmpeg& api_;
    AVFormatContext& mux_;
    const AVCodec* codec_;
    AvOwner<AVCodecContext> context_;
    AvOwner<AVPacket> packet_;
    AvOwner<AVFrame> frame_;
    AVStream* stream_;
};

} // namespace

int64_t encode_video(FFmpeg& api, const std::string& source, const VideoRequest& request,
                     Deadline& deadline) {
    const auto pages = read_pages(request);
    std::error_code error;
    if (!std::filesystem::is_regular_file(std::filesystem::u8path(source), error))
        throw Failure("format", "audio_input_unavailable", "Expected a local MP3 file");
    ChapterAudio chapter(api, source, pages, deadline);

    StagedOutput output(api, request.output);
    AVFormatContext* raw = nullptr;
    if (api.avformat_alloc_output_context2(&raw, nullptr, "mp4", nullptr) < 0)
        throw Failure("permanent", "muxer_unavailable", "Missing FFmpeg MP4 muxer");
    std::unique_ptr<AVFormatContext, decltype(api.avformat_free_context)> mux(
        raw, api.avformat_free_context);
    mux->pb = output.open();
    mux->flags |= AVFMT_FLAG_CUSTOM_IO;
    Track video(api, *mux, "libx264");
    Track audio(api, *mux, "aac");
    video.open_video(request);
    audio.open_audio(chapter, request.audio_kbps);

    // Preserve AAC priming edits and sub-millisecond audio endpoints in the movie clock.
    Dictionary options(api);
    options.set("movie_timescale", std::to_string(std::lcm(chapter.rate(), 1000)).c_str());
    options.set("use_editlist", "1");
    if (api.avformat_write_header(mux.get(), &options.value) < 0)
        mux_error();

    auto& picture = video.frame();
    auto& sound = audio.frame();
    if (api.av_frame_get_buffer(&picture, 0) < 0 || api.av_frame_get_buffer(&sound, 0) < 0)
        throw std::bad_alloc();
    for (const auto& page : pages) {
        deadline.check();
        if (api.av_frame_make_writable(&picture) < 0)
            throw std::bad_alloc();
        load_png(api, page.path, picture);
        const auto count = page.frames(request.fps);
        for (int64_t index = 0; index < count; ++index) {
            deadline.check();
            picture.pts = page.output_ms + page.offset(index, count);
            picture.duration = page.offset(index + 1, count) - page.offset(index, count);
            picture.pict_type = index == 0 ? AV_PICTURE_TYPE_I : AV_PICTURE_TYPE_NONE;
            video.send(&picture);

            // Keep the interleaver within one audio block of each video frame.
            const auto until = picture.pts + picture.duration;
            while (chapter.read_until(sound, until))
                audio.send(&sound);
        }
    }
    video.send(nullptr);
    audio.send(nullptr);
    if (api.av_write_trailer(mux.get()) < 0)
        mux_error();
    deadline.check();
    output.finish();
    return pages.back().output_ms + pages.back().duration_ms;
}

} // namespace solin::media
