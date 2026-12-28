#pragma once

#include "deadline.hpp"
#include "ffmpeg_api.hpp"

namespace solin::media {

int64_t encode_video(FFmpeg& api, const std::string& source, const VideoRequest& request,
                     Deadline& deadline);

} // namespace solin::media
