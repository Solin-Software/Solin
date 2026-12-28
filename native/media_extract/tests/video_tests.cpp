#include "video_timeline.hpp"
#include <filesystem>
#include <iostream>

using namespace solin::media;

namespace {
void require(bool condition, const char* message) {
    if (!condition)
        throw std::runtime_error(message);
}

template <typename Operation> void reject(Operation operation, std::string_view code) {
    try {
        operation();
    } catch (const Failure& failure) {
        require(failure.kind == "permanent" && failure.code == code, "Wrong failure");
        return;
    }
    throw std::runtime_error("Invalid video request accepted");
}

void test_options() {
    const auto directory = std::filesystem::current_path();
    const std::vector<std::string> args{
        "--encode-video", (directory / "pages.tsv").u8string(),
        "--source", (directory / u8"CapÃ­tulo 1.mp3").u8string(),
        "--output", (directory / "clip.mp4").u8string(),
        "--video-height", "720", "--fps", "5", "--crf", "16", "--preset", "fast",
        "--audio-kbps", "80", "--parent-pipe", "1"};
    const auto options = parse_options(args);
    require(options.parent_pipe && options.video && options.video->manifest == args[1] &&
                options.source == args[3] && options.video->output == args[5] &&
                options.video->width() == 1280 && options.video->height == 720 &&
                options.video->fps == 5 && options.video->crf == 16 &&
                options.video->preset == "fast" && options.video->audio_kbps == 80,
            "Encoding options");
    for (std::size_t i = 0; i < args.size() - 2; i += 2) {
        auto missing = args;
        missing.erase(missing.begin() + i, missing.begin() + i + 2);
        reject([&] { parse_options(missing); }, "invalid_arguments");
    }
    for (const auto& extra : {"--image-policy", "--width", "--title", "--fps"}) {
        auto mixed = args;
        mixed.insert(mixed.end(), {extra, std::string_view(extra) == "--image-policy" ? "none" : "1"});
        reject([&] { parse_options(mixed); }, "invalid_arguments");
    }
    for (const auto& [index, value] : std::vector<std::pair<int, std::string>>{
             {7, "719"}, {7, "2160"}, {7, "0"}, {9, "31"}, {9, "-1"}, {9, "5.5"},
             {11, "52"}, {13, "invalid"}, {15, "24"}, {15, "99999999999999999999"}}) {
        auto invalid = args;
        invalid[index] = value;
        reject([&] { parse_options(invalid); }, "invalid_arguments");
    }
    for (auto i : {1, 3, 5}) {
        auto invalid = args;
        invalid[i] = "https://example.test/media";
        reject([&] { parse_options(invalid); }, "invalid_arguments");
    }
}

void test_pages() {
    const auto png = (std::filesystem::current_path() / u8"PÃ¡ginas æ—¥æœ¬.png").u8string();
    const auto first = "200\t1330\t" + png;
    const auto second = "1330\t2900\t" + png;
    const auto pages = parse_pages(first + "\r\n" + second + "\n3333\t4729\t" + png);
    require(pages.size() == 3 && pages[0].path == png && pages[0].duration_ms == 1130 &&
                pages[1].duration_ms == 1570 && pages[2].duration_ms == 1396 &&
                pages[0].output_ms == 0 && pages[1].output_ms == 1130 &&
                pages[2].output_ms == 2700 && pages[2].start_ms == 3333,
            "Source gaps must not advance the output clock");
    const std::vector<std::string> invalid{
        "", "\n", "\xEF\xBB\xBF" + first, "200", "200\t", "200\t201\trelative.png",
        first + "\tmore", first + "\n\n", first + "\n" + first, first + "\n1329\t2000\t" + png,
        second + "\n" + first, "1\t1\t" + png, "2\t1\t" + png, "-1\t50\t" + png,
        "0\t7200001\t" + png, "200\t300x\t" + png, first + "\xFF", first + std::string("\0", 1)};
    for (const auto& manifest : invalid)
        reject([&] { parse_pages(manifest); }, "invalid_pages");
}

void test_timing() {
    for (const int fps : {5, 25, 30}) {
        for (const int duration : {1, 39, 40, 59, 60, 1130, 1570, 7200000}) {
            const Page page{"", 0, duration, 0};
            const auto count = page.frames(fps);
            require(page.offset(0, count) == 0 && page.offset(count, count) == duration,
                    "Exact endpoint");
            const auto shortest = duration / count;
            for (int64_t i = 0; i < count; ++i) {
                const auto step = page.offset(i + 1, count) - page.offset(i, count);
                require(step > 0 && step >= shortest && step <= shortest + 1, "Uneven cadence");
            }
        }
        require(Page{"", 0, 1000, 0}.frames(fps) == fps, "Nominal frame rate");
    }
    require(sample_at(4096, 44100) == 180634, "Round cumulative output clock");
    require(sample_at(7200000, 48000) == 345600000, "Long sample clock");
}
} // namespace

int main() {
    try {
        test_options();
        test_pages();
        test_timing();
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
