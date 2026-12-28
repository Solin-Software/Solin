#pragma once

#include "deadline.hpp"
#include "ffmpeg_api.hpp"

namespace solin::media {

std::optional<Result::Silence> analyze_trailing_silence(
    FFmpeg& api, AVFormatContext& format, const SilenceWindow& window, Deadline& deadline);

} // namespace solin::media
