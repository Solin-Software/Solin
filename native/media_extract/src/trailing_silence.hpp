#pragma once

#include "deadline.hpp"
#include "ffmpeg_api.hpp"
#include <cstdio>
#include <memory>

namespace solin::media {

// One seekable local input. The budget counts bytes read across all seeks and probes.
class BoundedAudioInput final {
  public:
    BoundedAudioInput(FFmpeg& api, const std::string& path, Deadline& deadline);
    ~BoundedAudioInput();
    BoundedAudioInput(const BoundedAudioInput&) = delete;
    BoundedAudioInput& operator=(const BoundedAudioInput&) = delete;
    void attach(AVFormatContext& format) const;

  private:
    struct FileCloser {
        void operator()(std::FILE* file) const noexcept { std::fclose(file); }
    };

    static int read(void* opaque, uint8_t* buffer, int count);
    static int64_t seek(void* opaque, int64_t offset, int whence);

    FFmpeg& api_;
    Deadline& deadline_;
    std::unique_ptr<std::FILE, FileCloser> file_;
    int64_t size_ = 0;
    int64_t position_ = 0;
    int remaining_ = 64 * 1024 * 1024;
    AVIOContext* io_ = nullptr;
};

std::optional<Result::Silence> analyze_trailing_silence(
    FFmpeg& api, AVFormatContext& format, const SilenceWindow& window, Deadline& deadline);

} // namespace solin::media
