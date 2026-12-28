#include "channel.hpp"

#include "receiver.hpp"

#include <QThread>
#include <QtQuick/qsgtexture_platform.h>

#include <array>
#include <atomic>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <libdrm/drm_fourcc.h>
#include <poll.h>
#include <stdexcept>
#include <sys/eventfd.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <utility>

namespace solin {
namespace {

struct Fd {
    int value = -1;
    Fd() = default;
    Fd(const Fd &) = delete;
    Fd &operator=(const Fd &) = delete;
    ~Fd() { reset(); }

    void reset(int next = -1)
    {
        if (value >= 0)
            close(value);
        value = next;
    }
};

struct Buffer {
    Layout layout{};
    Fd planes[maxPlanes];
};

bool receive(int socket, void *data, size_t length, Fd *fds, int capacity, int &count)
{
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int) * maxPlanes)]{};
    iovec vector{data, length};
    msghdr message{};
    message.msg_iov = &vector;
    message.msg_iovlen = 1;
    message.msg_control = control;
    message.msg_controllen = sizeof(control);
    ssize_t bytes;
    do {
        bytes = recvmsg(socket, &message, MSG_CMSG_CLOEXEC);
    } while (bytes < 0 && errno == EINTR);
    if (bytes < 0 && errno == ECONNRESET)
        throw ProducerDisconnected();
    if (bytes < 0)
        return false;

    // Own all received descriptors before rejecting malformed or truncated data.
    count = 0;
    for (auto *h = CMSG_FIRSTHDR(&message); h; h = CMSG_NXTHDR(&message, h)) {
        if (h->cmsg_level != SOL_SOCKET || h->cmsg_type != SCM_RIGHTS)
            continue;
        const size_t n = (h->cmsg_len - CMSG_LEN(0)) / sizeof(int);
        for (size_t i = 0; i < n; ++i) {
            int fd;
            std::memcpy(&fd, CMSG_DATA(h) + i * sizeof(fd), sizeof(fd));
            if (count < capacity)
                fds[count].reset(fd);
            else
                close(fd);
            ++count;
        }
    }
    if (bytes == 0 && count == 0) {
        // SOCK_SEQPACKET permits an empty packet. Check for a concurrent close
        // only after taking ownership of any descriptors received with it.
        pollfd peer{socket, 0, 0};
        if (poll(&peer, 1, 0) > 0 && (peer.revents & POLLHUP))
            throw ProducerDisconnected();
    }
    return bytes == static_cast<ssize_t>(length) && count <= capacity
        && !(message.msg_flags & (MSG_CTRUNC | MSG_TRUNC));
}

QString listenForProducer(Fd &listener)
{
    char random[24];
    if (getrandom(random, sizeof(random), GRND_NONBLOCK) != sizeof(random))
        return {};
    const QByteArray name = "solin-" + QByteArray(random, sizeof(random)).toHex();
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    std::memcpy(address.sun_path + 1, name.constData(), name.size());
    listener.reset(socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0));
    if (listener.value < 0
        || bind(listener.value, reinterpret_cast<sockaddr *>(&address),
                offsetof(sockaddr_un, sun_path) + 1 + name.size()) != 0
        || listen(listener.value, 1) != 0)
        return {};
    return QString::fromLatin1(name);
}

// Only the worker touches the transport. The render thread takes the newest
// completed slot and posts a release fence. Neither Qt thread waits for a GPU,
// a peer, or a worker join.
class Channel : public std::enable_shared_from_this<Channel> {
    enum class Failure { None, Transport, Disconnected };

public:
    explicit Channel(std::function<void()> ready) : ready_(std::move(ready))
    {
        for (auto &fd : releases_)
            fd = -1;
        wake_.reset(eventfd(0, EFD_CLOEXEC | EFD_NONBLOCK));
    }

    ~Channel()
    {
        for (auto &fd : releases_) {
            if (fd >= 0)
                close(fd);
        }
    }

    QString start()
    {
        if (wake_.value < 0 || !ready_)
            return {};
        const auto name = listenForProducer(listener_);
        if (name.isEmpty())
            return {};
        auto *thread = QThread::create([self = shared_from_this()] {
            try {
                if (self->run() || self->stopped_)
                    return;
                self->failure_ = Failure::Transport;
            } catch (const ProducerDisconnected &) {
                self->failure_ = Failure::Disconnected;
            }
            self->notify();
        });
        QObject::connect(thread, &QThread::finished, thread, &QObject::deleteLater);
        thread->start();
        return name;
    }

    void stop()
    {
        stopped_ = true;
        wake();
    }

    int take()
    {
        switch (failure_.load()) {
        case Failure::Disconnected:
            throw ProducerDisconnected();
        case Failure::Transport:
            throw std::runtime_error("Invalid preview transport or frame");
        case Failure::None:
            break;
        }
        return latest_.exchange(-1);
    }

    const Buffer &buffer(int index) const { return buffers_[index]; }

    void release(int index, int fd)
    {
        releases_[index] = fd;
        wake();
    }

private:
    void wake()
    {
        while (eventfd_write(wake_.value, 1) != 0 && errno == EINTR) {}
    }

    void notify()
    {
        // The QThread object lives on the GUI thread. A queued notification
        // may outlive the node that retired this channel.
        QMetaObject::invokeMethod(QThread::currentThread(), [weak = weak_from_this()] {
            if (auto self = weak.lock(); self && !self->stopped_)
                self->ready_();
        }, Qt::QueuedConnection);
    }

    bool acceptProducer()
    {
        Fd peer;
        peer.reset(accept4(listener_.value, nullptr, nullptr, SOCK_CLOEXEC | SOCK_NONBLOCK));
        if (peer.value < 0)
            return errno == EINTR || errno == EAGAIN;
        ucred credentials{};
        socklen_t size = sizeof(credentials);
        if (getsockopt(peer.value, SOL_SOCKET, SO_PEERCRED, &credentials, &size) != 0
            || credentials.uid != geteuid())
            return true;
        socket_.reset(std::exchange(peer.value, -1));
        listener_.reset();
        return true;
    }

    bool readPacket()
    {
        int count;
        if (layouts_ < slotCount) {
            auto &buffer = buffers_[layouts_++];
            auto &layout = buffer.layout;
            if (!receive(socket_.value, &layout, sizeof(layout), buffer.planes, maxPlanes, count)
                || count < 1 || count != layout.planes
                || layout.width <= 0 || layout.height <= 0
                || (layout.fourcc != DRM_FORMAT_ABGR8888 && layout.fourcc != DRM_FORMAT_ARGB8888))
                return false;
            for (int i = 0; i < count; ++i) {
                if (layout.strides[i] <= 0 || layout.offsets[i] < 0)
                    return false;
            }
            return true;
        }
        if (!receive(socket_.value, &pending_, sizeof(pending_), &acquireFence_, 1, count)
            || count != 1 || pending_ >= slotCount || busy_[pending_])
            return false;
        busy_[pending_] = true;
        return true;
    }

    bool acknowledge(uint8_t index)
    {
        busy_[index] = false;
        ssize_t sent;
        do {
            sent = send(socket_.value, &index, sizeof(index), MSG_NOSIGNAL);
        } while (sent < 0 && errno == EINTR);
        if (sent < 0 && (errno == EPIPE || errno == ECONNRESET))
            throw ProducerDisconnected();
        return sent == 1;
    }

    bool run()
    {
        // Producer fences are ordered on one OBS context. Leave subsequent
        // packets queued until the preceding write has completed.
        Fd copies[slotCount];
        while (!stopped_) {
            pollfd events[3 + slotCount]{};
            events[0] = {wake_.value, POLLIN, 0};
            events[1].fd = socket_.value < 0 ? listener_.value : socket_.value;
            events[1].events = acquireFence_.value < 0 ? POLLIN : 0;
            events[2] = {acquireFence_.value, POLLIN, 0};
            for (int i = 0; i < slotCount; ++i) {
                const int fd = releases_[i].exchange(-1);
                if (fd >= 0)
                    copies[i].reset(fd);
                events[3 + i] = {copies[i].value, POLLIN, 0};
            }
            if (poll(events, 3 + slotCount, -1) < 0) {
                if (errno == EINTR)
                    continue;
                return false;
            }
            if (stopped_)
                break;
            if (socket_.value >= 0 && (events[1].revents & POLLHUP))
                throw ProducerDisconnected();
            for (const auto &event : events) {
                if (event.revents & (POLLERR | POLLHUP | POLLNVAL))
                    return false;
            }
            if (events[0].revents & POLLIN) {
                eventfd_t value;
                if (eventfd_read(wake_.value, &value) < 0 && errno != EINTR)
                    return false;
            }
            for (int i = 0; i < slotCount; ++i) {
                if (events[3 + i].revents & POLLIN) {
                    copies[i].reset();
                    if (!acknowledge(i))
                        return false;
                }
            }
            if (events[2].revents & POLLIN) {
                acquireFence_.reset();
                const int dropped = latest_.exchange(pending_);
                if (dropped < 0)
                    notify();
                else if (!acknowledge(dropped))
                    return false;
            }
            if (events[1].revents & POLLIN) {
                if (!(socket_.value < 0 ? acceptProducer() : readPacket()))
                    return false;
            }
        }
        return true;
    }

    const std::function<void()> ready_;
    std::atomic<bool> stopped_{false};
    std::atomic<Failure> failure_{Failure::None};
    std::atomic<int> latest_{-1};
    std::atomic<int> releases_[slotCount];
    Fd listener_, socket_, wake_, acquireFence_;
    Buffer buffers_[slotCount];
    bool busy_[slotCount]{};
    int layouts_ = 0;
    uint8_t pending_ = 0;
};

class TextureBinding {
public:
    TextureBinding() { glGetIntegerv(GL_TEXTURE_BINDING_2D, &previous_); }
    ~TextureBinding() { glBindTexture(GL_TEXTURE_2D, previous_); }

private:
    GLint previous_ = 0;
};

GLuint importTexture(EGLDisplay display, const Buffer &buffer)
{
    const Layout &layout = buffer.layout;
    const bool explicitModifier = layout.modifier != DRM_FORMAT_MOD_INVALID;
    if ((explicitModifier || layout.planes == 4)
        && !epoxy_has_egl_extension(display, "EGL_EXT_image_dma_buf_import_modifiers"))
        throw std::runtime_error("EGL cannot import the preview buffer modifier");

    // Plane 3's fd/pitch/offset tokens are not contiguous with planes 0..2.
    constexpr EGLint keys[] = {EGL_DMA_BUF_PLANE0_FD_EXT, EGL_DMA_BUF_PLANE1_FD_EXT,
                               EGL_DMA_BUF_PLANE2_FD_EXT, EGL_DMA_BUF_PLANE3_FD_EXT};
    EGLint attributes[7 + 10 * maxPlanes] = {
        EGL_WIDTH, layout.width, EGL_HEIGHT, layout.height, EGL_LINUX_DRM_FOURCC_EXT, layout.fourcc
    };
    auto *next = attributes + 6;
    for (int i = 0; i < layout.planes; ++i) {
        *next++ = keys[i];
        *next++ = buffer.planes[i].value;
        *next++ = keys[i] + 1;
        *next++ = layout.offsets[i];
        *next++ = keys[i] + 2;
        *next++ = layout.strides[i];
        if (explicitModifier) {
            *next++ = EGL_DMA_BUF_PLANE0_MODIFIER_LO_EXT + 2 * i;
            *next++ = static_cast<EGLint>(layout.modifier);
            *next++ = EGL_DMA_BUF_PLANE0_MODIFIER_HI_EXT + 2 * i;
            *next++ = static_cast<EGLint>(layout.modifier >> 32);
        }
    }
    *next = EGL_NONE;
    const auto image = eglCreateImageKHR(display, EGL_NO_CONTEXT, EGL_LINUX_DMA_BUF_EXT,
                                         nullptr, attributes);
    if (image == EGL_NO_IMAGE_KHR)
        throw std::runtime_error("EGL failed to import the preview DMA-BUF");

    TextureBinding binding;
    GLuint texture = 0;
    glGenTextures(1, &texture);
    glBindTexture(GL_TEXTURE_2D, texture);
    glEGLImageTargetTexture2DOES(GL_TEXTURE_2D, image);
    eglDestroyImageKHR(display, image);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    if (glGetError() != GL_NO_ERROR) {
        glDeleteTextures(1, &texture);
        throw std::runtime_error("OpenGL cannot use the imported preview buffer as a 2D texture");
    }
    return texture;
}

class LinuxReceiver final : public Receiver {
public:
    explicit LinuxReceiver(std::function<void()> ready)
        : channel_(std::make_shared<Channel>(std::move(ready))), endpoint_(channel_->start())
    {
    }

    ~LinuxReceiver() override
    {
        channel_->stop();
        wrapper_.reset();
        if (context_ != EGL_NO_CONTEXT && eglGetCurrentContext() == context_) {
            glDeleteTextures(slotCount, imports_.data());
            glDeleteTextures(1, &local_);
        }
    }

    QString endpoint() const override { return endpoint_; }

    QSGTexture *acquire(QQuickWindow *window, QSize size) override
    {
        const int index = channel_->take();
        if (index < 0)
            return wrapper_.get();
        if (!wrapper_)
            initialize(window, size);
        if (window != window_ || size != size_ || eglGetCurrentContext() != context_)
            throw std::runtime_error("Preview graphics context or geometry changed");

        if (!imports_[index])
            imports_[index] = importTexture(display_, channel_->buffer(index));
        glCopyImageSubData(imports_[index], GL_TEXTURE_2D, 0, 0, 0, 0,
                           local_, GL_TEXTURE_2D, 0, 0, 0, 0, size.width(), size.height(), 1);
        if (glGetError() != GL_NO_ERROR)
            throw std::runtime_error("OpenGL failed to copy the preview frame");

        const auto sync = eglCreateSyncKHR(display_, EGL_SYNC_NATIVE_FENCE_ANDROID, nullptr);
        if (sync == EGL_NO_SYNC_KHR)
            throw std::runtime_error("EGL failed to fence the preview copy");
        glFlush();
        const int fd = eglDupNativeFenceFDANDROID(display_, sync);
        eglDestroySyncKHR(display_, sync);
        if (fd < 0)
            throw std::runtime_error("EGL failed to export the preview release fence");
        channel_->release(index, fd);
        return wrapper_.get();
    }

private:
    void initialize(QQuickWindow *window, QSize size)
    {
        display_ = eglGetCurrentDisplay();
        context_ = eglGetCurrentContext();
        if (!window || window->rendererInterface()->graphicsApi() != QSGRendererInterface::OpenGL
            || display_ == EGL_NO_DISPLAY || context_ == EGL_NO_CONTEXT
            || !epoxy_has_egl_extension(display_, "EGL_EXT_image_dma_buf_import")
            || !epoxy_has_egl_extension(display_, "EGL_ANDROID_native_fence_sync")
            || !epoxy_has_gl_extension("GL_OES_EGL_image")
            || !epoxy_is_desktop_gl()
            || (epoxy_gl_version() < 43 && !epoxy_has_gl_extension("GL_ARB_copy_image"))
            || (epoxy_gl_version() < 42 && !epoxy_has_gl_extension("GL_ARB_texture_storage")))
            throw std::runtime_error("Preview requires Qt Quick OpenGL with EGL DMA-BUF and native fences");

        for (int i = 0; i < slotCount; ++i) {
            const auto &layout = channel_->buffer(i).layout;
            if (size != QSize(layout.width, layout.height))
                throw std::runtime_error("Preview dimensions do not match the producer");
        }
        window_ = window;
        size_ = size;
        {
            TextureBinding binding;
            glGenTextures(1, &local_);
            glBindTexture(GL_TEXTURE_2D, local_);
            glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA8, size.width(), size.height());
        }
        if (glGetError() != GL_NO_ERROR)
            throw std::runtime_error("OpenGL failed to allocate the local preview texture");
        wrapper_.reset(QNativeInterface::QSGOpenGLTexture::fromNative(
            local_, window, size, QQuickWindow::TextureHasAlphaChannel));
        if (!wrapper_)
            throw std::runtime_error("Qt Quick failed to wrap the preview texture");
    }

    const std::shared_ptr<Channel> channel_;
    const QString endpoint_;
    EGLDisplay display_ = EGL_NO_DISPLAY;
    EGLContext context_ = EGL_NO_CONTEXT;
    QQuickWindow *window_ = nullptr;
    QSize size_;
    std::array<GLuint, slotCount> imports_{};
    GLuint local_ = 0;
    std::unique_ptr<QSGTexture> wrapper_;
};

} // namespace

std::unique_ptr<Receiver> makeReceiver(std::function<void()> ready)
{
    auto receiver = std::make_unique<LinuxReceiver>(std::move(ready));
    if (receiver->endpoint().isEmpty())
        return {};
    return receiver;
}

} // namespace solin
