#pragma once

#include "local_io.hpp"
#include "video_timeline.hpp"

namespace solin::media {

// Sequential decoding preserves the MP3 bit reservoir and gapless skip metadata.
class ChapterAudio final {
  public:
    ChapterAudio(FFmpeg& api, const std::string& source, const std::vector<Page>& pages,
                 Deadline& deadline);
    int rate() const { return rate_; }
    int channels() const { return channels_; }
    // Fill one AAC block if it starts before this output boundary.
    bool read_until(AVFrame& target, int64_t end_ms);

  private:
    struct Run {
        int64_t source_offset; // Source sample = output sample + offset.
        int64_t output_end;
    };

    bool decode();

    FFmpeg& api_;
    Deadline& deadline_;
    BoundedAudioInput input_;
    AvOwner<AVFormatContext> format_;
    AvOwner<AVCodecContext> decoder_;
    AvOwner<AVPacket> packet_;
    AvOwner<AVFrame> frame_;
    int stream_ = -1;
    int rate_ = 0;
    int channels_ = 0;
    std::vector<Run> runs_;
    std::size_t run_ = 0;
    int64_t frame_start_ = 0;
    int64_t cursor_ = 0;
};

} // namespace solin::media
