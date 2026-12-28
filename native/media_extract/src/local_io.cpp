#include "local_io.hpp"
#include <algorithm>
#include <cerrno>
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

int seek_file(std::FILE* file, int64_t offset, int origin) {
#ifdef _WIN32
    return _fseeki64(file, offset, origin);
#else
    return fseeko(file, offset, origin);
#endif
}

int64_t file_position(std::FILE* file) {
#ifdef _WIN32
    return _ftelli64(file);
#else
    return ftello(file);
#endif
}
} // namespace

BoundedAudioInput::BoundedAudioInput(FFmpeg& api, const std::string& path, Deadline& deadline)
    : api_(api), deadline_(deadline),
      file_(open_audio_input(std::filesystem::u8path(path))) {
    if (!file_ || seek_file(file_.get(), 0, SEEK_END) != 0)
        throw Failure("format", "audio_input_unavailable", "Cannot open seekable audio input");
    size_ = file_position(file_.get());
    if (size_ <= 0 || seek_file(file_.get(), 0, SEEK_SET) != 0)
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
    if (seek_file(input.file_.get(), base + offset, SEEK_SET) != 0)
        return AVERROR(EIO);
    input.position_ = base + offset;
    return input.position_;
}

StagedOutput::StagedOutput(FFmpeg& api, const std::string& path)
    : api_(api), path_(std::filesystem::u8path(path)) {
#ifdef _WIN32
    _wfopen_s(&file_, path_.c_str(), L"wbx");
#else
    file_ = std::fopen(path_.c_str(), "wbx");
#endif
    if (!file_)
        throw Failure("permanent", "output_unavailable", "Cannot create new video file");
}

StagedOutput::~StagedOutput() {
    if (io_) {
        api_.av_free(io_->buffer);
        api_.avio_context_free(&io_);
    }
    if (file_)
        std::fclose(file_);
    if (!complete_) {
        std::error_code ignored;
        std::filesystem::remove(path_, ignored);
    }
}

AVIOContext* StagedOutput::open() {
    constexpr int buffer_size = 64 * 1024;
    auto* buffer = static_cast<uint8_t*>(api_.av_malloc(buffer_size));
    auto write = [](void* opaque, const uint8_t* data, int bytes) {
        const auto count = static_cast<std::size_t>(bytes);
        return std::fwrite(data, 1, count, static_cast<std::FILE*>(opaque)) == count
                   ? bytes : AVERROR(EIO);
    };
    auto seek = [](void* opaque, int64_t offset, int origin) -> int64_t {
        auto* file = static_cast<std::FILE*>(opaque);
        if (origin == AVSEEK_SIZE)
            return AVERROR(ENOSYS);
        if (seek_file(file, offset, origin & ~AVSEEK_FORCE) != 0)
            return AVERROR(EIO);
        return file_position(file);
    };
    if (buffer)
        io_ = api_.avio_alloc_context(buffer, buffer_size, 1, file_, nullptr, write, seek);
    if (!io_) {
        api_.av_free(buffer);
        throw std::bad_alloc();
    }
    return io_;
}

void StagedOutput::finish() {
    api_.avio_flush(io_);
    const int status = std::fclose(file_);
    file_ = nullptr;
    if (status || io_->error < 0)
        throw Failure("transient", "output_failed", "Cannot flush video file");
    complete_ = true;
}

} // namespace solin::media
