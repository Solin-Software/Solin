#include "producer.hpp"

#include "channel.hpp"
#include <epoxy/gl.h>

#include <array>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

namespace solin {
namespace {

bool connectReceiver(int socket, const char *endpoint)
{
    sockaddr_un address{};
    address.sun_family = AF_UNIX;
    const auto length = std::strlen(endpoint);
    if (!length || length >= sizeof(address.sun_path))
        return false;
    std::memcpy(address.sun_path + 1, endpoint, length);
    if (connect(socket, reinterpret_cast<sockaddr *>(&address),
                offsetof(sockaddr_un, sun_path) + 1 + length) != 0)
        return false;

    ucred peer{};
    socklen_t size = sizeof(peer);
    return getsockopt(socket, SOL_SOCKET, SO_PEERCRED, &peer, &size) == 0 && peer.uid == geteuid();
}

bool sendPacket(int socket, void *data, size_t length, const int *fds, int count)
{
    alignas(cmsghdr) char control[CMSG_SPACE(sizeof(int) * maxPlanes)]{};
    iovec vector{data, length};
    msghdr message{};
    message.msg_iov = &vector;
    message.msg_iovlen = 1;
    message.msg_control = control;
    message.msg_controllen = CMSG_SPACE(sizeof(int) * count);
    auto *header = CMSG_FIRSTHDR(&message);
    header->cmsg_level = SOL_SOCKET;
    header->cmsg_type = SCM_RIGHTS;
    header->cmsg_len = CMSG_LEN(sizeof(int) * count);
    std::memcpy(CMSG_DATA(header), fds, sizeof(int) * count);
    ssize_t sent;
    do {
        sent = sendmsg(socket, &message, MSG_NOSIGNAL);
    } while (sent < 0 && errno == EINTR);
    return sent == static_cast<ssize_t>(length);
}

bool sendLayout(int socket, EGLDisplay display, EGLImageKHR image, int width, int height)
{
    Layout layout{};
    layout.width = width;
    layout.height = height;
    EGLuint64KHR modifiers[maxPlanes]{};
    if (!eglExportDMABUFImageQueryMESA(display, image, &layout.fourcc, &layout.planes, modifiers)
        || layout.planes < 1 || layout.planes > maxPlanes)
        return false;
    layout.modifier = modifiers[0];

    int fds[maxPlanes] = {-1, -1, -1, -1};
    if (!eglExportDMABUFImageMESA(display, image, fds, layout.strides, layout.offsets))
        return false;

    // An auxiliary plane can share the first plane's allocation. SCM_RIGHTS
    // duplicates each entry, so the importer always owns one fd per plane.
    int rights[maxPlanes]{};
    for (int i = 0; i < layout.planes; ++i)
        rights[i] = fds[i] < 0 ? fds[0] : fds[i];
    const bool sent = sendPacket(socket, &layout, sizeof(layout), rights, layout.planes);
    for (int fd : fds) {
        if (fd >= 0)
            close(fd);
    }
    return sent;
}

class LinuxProducer final : public Producer {
public:
    LinuxProducer(int width, int height) : width_(width), height_(height) {}

    ~LinuxProducer() override
    {
        if (socket_ >= 0)
            close(socket_);
        if (textures_[0] && eglGetCurrentContext() == context_)
            glDeleteTextures(slotCount, textures_.data());
    }

    bool initialize(const char *endpoint)
    {
        if (display_ == EGL_NO_DISPLAY || context_ == EGL_NO_CONTEXT
            || !epoxy_is_desktop_gl()
            || (epoxy_gl_version() < 43 && !epoxy_has_gl_extension("GL_ARB_copy_image"))
            || (epoxy_gl_version() < 42 && !epoxy_has_gl_extension("GL_ARB_texture_storage"))
            || !epoxy_has_egl_extension(display_, "EGL_KHR_gl_texture_2D_image")
            || !epoxy_has_egl_extension(display_, "EGL_MESA_image_dma_buf_export")
            || !epoxy_has_egl_extension(display_, "EGL_ANDROID_native_fence_sync"))
            return false;

        socket_ = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
        if (socket_ < 0 || !connectReceiver(socket_, endpoint))
            return false;

        GLint previous = 0;
        glGetIntegerv(GL_TEXTURE_BINDING_2D, &previous);
        glGenTextures(slotCount, textures_.data());
        for (GLuint texture : textures_) {
            glBindTexture(GL_TEXTURE_2D, texture);
            glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA8, width_, height_);
        }
        glBindTexture(GL_TEXTURE_2D, previous);
        if (glGetError() != GL_NO_ERROR)
            return false;

        for (GLuint texture : textures_) {
            const auto buffer = reinterpret_cast<EGLClientBuffer>(static_cast<uintptr_t>(texture));
            const auto image = eglCreateImageKHR(display_, context_, EGL_GL_TEXTURE_2D_KHR,
                                                 buffer, nullptr);
            if (image == EGL_NO_IMAGE_KHR)
                return false;
            const bool sent = sendLayout(socket_, display_, image, width_, height_);
            eglDestroyImageKHR(display_, image);
            if (!sent)
                return false;
        }
        return true;
    }

    bool publish(void *texture) override
    {
        if (!texture || eglGetCurrentContext() != context_ || !reclaim())
            return false;
        const GLuint source = *static_cast<const GLuint *>(texture);
        if (!source)
            return false;
        for (uint8_t index = 0; index < slotCount; ++index) {
            if (busy_[index])
                continue;

            // Copy the encoded GS_BGRA storage without sampling or sRGB conversion.
            glCopyImageSubData(source, GL_TEXTURE_2D, 0, 0, 0, 0,
                               textures_[index], GL_TEXTURE_2D, 0, 0, 0, 0, width_, height_, 1);
            if (glGetError() != GL_NO_ERROR)
                return false;
            const auto sync = eglCreateSyncKHR(display_, EGL_SYNC_NATIVE_FENCE_ANDROID, nullptr);
            if (sync == EGL_NO_SYNC_KHR)
                return false;
            glFlush();
            const int fd = eglDupNativeFenceFDANDROID(display_, sync);
            eglDestroySyncKHR(display_, sync);
            if (fd < 0)
                return false;
            const bool sent = sendPacket(socket_, &index, sizeof(index), &fd, 1);
            close(fd);
            busy_[index] = sent;
            return sent;
        }
        return true;
    }

private:
    bool reclaim()
    {
        for (;;) {
            uint8_t index;
            const auto bytes = recv(socket_, &index, sizeof(index), MSG_TRUNC);
            if (bytes < 0 && errno == EINTR)
                continue;
            if (bytes < 0)
                return errno == EAGAIN || errno == EWOULDBLOCK;
            if (bytes != 1 || index >= slotCount || !busy_[index])
                return false;
            busy_[index] = false;
        }
    }

    const int width_, height_;
    const EGLDisplay display_ = eglGetCurrentDisplay();
    const EGLContext context_ = eglGetCurrentContext();
    int socket_ = -1;
    std::array<GLuint, slotCount> textures_{};
    std::array<bool, slotCount> busy_{};
};

} // namespace

std::unique_ptr<Producer> makeProducer(const char *endpoint, int width, int height)
{
    if (!endpoint || width <= 0 || height <= 0)
        return {};
    auto producer = std::make_unique<LinuxProducer>(width, height);
    if (!producer->initialize(endpoint))
        return {};
    return producer;
}

} // namespace solin
