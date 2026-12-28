#include "video_timeline.hpp"
#include <charconv>

namespace solin::media {

namespace {
int64_t read_timestamp(std::string_view& line) {
    const auto tab = line.find('\t');
    if (!tab || tab == std::string_view::npos || line.front() == '-')
        throw Failure("permanent", "invalid_pages", "Expected a page timestamp");
    int64_t value = 0;
    const auto parsed = std::from_chars(line.data(), line.data() + tab, value);
    if (parsed.ec != std::errc{} || parsed.ptr != line.data() + tab || value > 7200000)
        throw Failure("permanent", "invalid_pages", "Invalid page timestamp");
    line.remove_prefix(tab + 1);
    return value;
}
} // namespace

std::vector<Page> parse_pages(std::string_view manifest) {
    int64_t previous_end = 0;
    int64_t output = 0;
    std::vector<Page> pages;
    while (!manifest.empty()) {
        const auto end = manifest.find('\n');
        auto line = manifest.substr(0, end);
        if (end == std::string_view::npos)
            manifest = {};
        else {
            manifest.remove_prefix(end + 1);
            if (!line.empty() && line.back() == '\r')
                line.remove_suffix(1);
        }
        const auto start = read_timestamp(line);
        const auto stop = read_timestamp(line);
        if (start < previous_end || stop <= start || pages.size() >= 1024 || !local_path(line))
            throw Failure("permanent", "invalid_pages", "Expected ordered, disjoint local PNG pages");
        pages.push_back({std::string(line), start, stop - start, output});
        output += stop - start;
        previous_end = stop;
    }
    if (pages.empty())
        throw Failure("permanent", "invalid_pages", "Missing video pages");
    return pages;
}

} // namespace solin::media
