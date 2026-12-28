#pragma once

#include "protocol.hpp"
#include <algorithm>

namespace solin::media {

struct Page {
    std::string path;
    int64_t start_ms;
    int64_t duration_ms;
    int64_t output_ms;

    // Spread rounding across the page, so a cut never needs a tiny extra frame.
    int64_t frames(int fps) const { return std::max<int64_t>(1, (duration_ms * fps + 500) / 1000); }
    int64_t offset(int64_t frame, int64_t count) const {
        return (frame * duration_ms + count / 2) / count;
    }
};

std::vector<Page> parse_pages(std::string_view manifest);

// Round timestamps on the relevant source or output clock, never per-frame durations.
constexpr int64_t sample_at(int64_t milliseconds, int rate) {
    return (milliseconds * rate + 500) / 1000;
}

} // namespace solin::media
