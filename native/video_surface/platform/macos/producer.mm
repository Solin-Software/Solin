#include "producer.hpp"

#define GL_SILENCE_DEPRECATION
#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <OpenGL/OpenGL.h>
#import <OpenGL/gl3.h>
#import <OpenGL/CGLIOSurface.h>
#include <dispatch/dispatch.h>
#include "channel.hpp"
#include <servers/bootstrap.h>

#include <array>
#include <atomic>
#include <cstring>
#include <string_view>

namespace solin {
namespace {

struct Bindings {
    GLint read, draw, rectangle;
    GLboolean scissor = glIsEnabled(GL_SCISSOR_TEST);
    GLboolean srgb = glIsEnabled(GL_FRAMEBUFFER_SRGB);

    Bindings() {
        glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &read);
        glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &draw);
        glGetIntegerv(GL_TEXTURE_BINDING_RECTANGLE, &rectangle);
    }

    ~Bindings() {
        glBindFramebuffer(GL_READ_FRAMEBUFFER, read);
        glBindFramebuffer(GL_DRAW_FRAMEBUFFER, draw);
        glBindTexture(GL_TEXTURE_RECTANGLE, rectangle);
        if (scissor) glEnable(GL_SCISSOR_TEST);
        if (srgb) glEnable(GL_FRAMEBUFFER_SRGB);
    }
};

// The dispatch queue may outlive the draw callback and the producer. It owns
// a separate context in OBS's share group and never touches OBS's bindings.
struct Delivery {
    CGLContextObj context = nullptr;
    mach_port_t destination = MACH_PORT_NULL;
    mach_port_t replies = MACH_PORT_NULL;
    mach_port_t surfaces[slotCount]{};
    Secret secret{};
    std::atomic_bool stopped{false};

    ~Delivery() {
        if (context) CGLReleaseContext(context);
        for (auto port : surfaces)
            if (MACH_PORT_VALID(port)) mach_port_deallocate(mach_task_self(), port);
        if (MACH_PORT_VALID(destination)) mach_port_deallocate(mach_task_self(), destination);
        if (MACH_PORT_VALID(replies)) releaseReceiveRight(replies);
    }

    bool open(std::string_view endpoint, CGLContextObj owner) {
        const auto separator = endpoint.rfind('.');
        constexpr std::string_view prefix = "org.solin.preview.";
        if (!endpoint.starts_with(prefix) || separator != prefix.size() + 32 ||
            separator >= BOOTSTRAP_MAX_NAME_LEN || endpoint.size() - separator - 1 != secret.size())
            return false;
        char service[BOOTSTRAP_MAX_NAME_LEN]{};
        std::memcpy(service, endpoint.data(), separator);
        std::memcpy(secret.data(), endpoint.data() + separator + 1, secret.size());
        return bootstrap_look_up(bootstrap_port, service, &destination) == KERN_SUCCESS &&
               mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &replies) == KERN_SUCCESS &&
               CGLCreateContext(CGLGetPixelFormat(owner), owner, &context) == kCGLNoError;
    }

    bool complete(GLsync fence) {
        auto previous = CGLGetCurrentContext();
        if (CGLSetCurrentContext(context) != kCGLNoError) return false;
        const GLenum status = glClientWaitSync(fence, 0, 2'000'000'000ULL);
        glDeleteSync(fence);
        return CGLSetCurrentContext(previous) == kCGLNoError &&
               (status == GL_ALREADY_SIGNALED || status == GL_CONDITION_SATISFIED);
    }

    bool send(int index) const {
        FrameMessage message{};
        auto &header = message.header;
        header.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0) | MACH_MSGH_BITS_COMPLEX;
        header.msgh_remote_port = destination;
        header.msgh_size = sizeof(message);
        header.msgh_id = firstFrame + index;
        message.body.msgh_descriptor_count = 2;
        message.surface.name = surfaces[index];
        message.surface.type = MACH_MSG_PORT_DESCRIPTOR;
        message.surface.disposition = MACH_MSG_TYPE_COPY_SEND;
        message.reply.name = replies;
        message.reply.type = MACH_MSG_PORT_DESCRIPTOR;
        message.reply.disposition = MACH_MSG_TYPE_MAKE_SEND_ONCE;
        message.secret = secret;
        return mach_msg(&header, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(message), 0,
                        MACH_PORT_NULL, 0, MACH_PORT_NULL) == MACH_MSG_SUCCESS;
    }

    void fail() {
        if (stopped.exchange(true)) return;
        // A static frame has no subsequent publish call to report an asynchronous failure.
        DeliveryFailure message{};
        message.secret = secret;
        auto &header = message.header;
        header.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0);
        header.msgh_remote_port = destination;
        header.msgh_size = sizeof(message);
        header.msgh_id = deliveryFailed;
        mach_msg(&header, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(message), 0,
                 MACH_PORT_NULL, 0, MACH_PORT_NULL);
    }
};

struct Slot {
    GLuint texture = 0;
    GLuint framebuffer = 0;
    bool busy = false;

    ~Slot() {
        if (framebuffer) glDeleteFramebuffers(1, &framebuffer);
        if (texture) glDeleteTextures(1, &texture);
    }

    bool create(int width, int height, mach_port_t &port) {
        NSDictionary *properties = @{
            (__bridge NSString *)kIOSurfaceWidth: @(width),
            (__bridge NSString *)kIOSurfaceHeight: @(height),
            (__bridge NSString *)kIOSurfaceBytesPerElement: @4,
            (__bridge NSString *)kIOSurfacePixelFormat: @(0x42475241u)
        };
        IOSurfaceRef surface = IOSurfaceCreate((__bridge CFDictionaryRef)properties);
        if (!surface) return false;
        glGenTextures(1, &texture);
        if (!texture) {
            CFRelease(surface);
            return false;
        }
        port = IOSurfaceCreateMachPort(surface);
        glBindTexture(GL_TEXTURE_RECTANGLE, texture);
        const auto error = CGLTexImageIOSurface2D(CGLGetCurrentContext(), GL_TEXTURE_RECTANGLE,
            GL_RGBA8, width, height, GL_BGRA, GL_UNSIGNED_INT_8_8_8_8_REV, surface, 0);
        CFRelease(surface);
        if (!MACH_PORT_VALID(port) || error != kCGLNoError) return false;

        glGenFramebuffers(1, &framebuffer);
        if (!framebuffer) return false;
        glBindFramebuffer(GL_DRAW_FRAMEBUFFER, framebuffer);
        glFramebufferTexture2D(GL_DRAW_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_RECTANGLE, texture, 0);
        return glCheckFramebufferStatus(GL_DRAW_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
    }
};

class SurfaceProducer final : public Producer {
    const CGLContextObj owner = CGLGetCurrentContext();
    const dispatch_queue_t queue = dispatch_queue_create("org.solin.preview.publish", DISPATCH_QUEUE_SERIAL);
    const std::shared_ptr<Delivery> delivery = std::make_shared<Delivery>();
    Slot ring[slotCount];
    GLuint read = 0;
    const int width, height;

    bool reclaim() {
        mach_port_type_t type;
        if (mach_port_type(mach_task_self(), delivery->destination, &type) != KERN_SUCCESS ||
            !(type & MACH_PORT_TYPE_SEND)) return false;

        for (int i = 0; i < slotCount; ++i) {
            struct {
                mach_msg_header_t header;
                mach_msg_max_trailer_t trailer;
            } ack{};
            auto &header = ack.header;
            const auto status = mach_msg(&header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(ack),
                                         delivery->replies, 0, MACH_PORT_NULL);
            if (status == MACH_RCV_TIMED_OUT) break;
            if (status != MACH_MSG_SUCCESS) return false;
            const bool valid = header.msgh_size == sizeof(header) &&
                !(header.msgh_bits & MACH_MSGH_BITS_COMPLEX) &&
                header.msgh_id >= firstFrame && header.msgh_id < firstFrame + slotCount;
            if (valid) ring[header.msgh_id - firstFrame].busy = false;
            mach_msg_destroy(&header);
            if (!valid) return false;
        }
        return true;
    }

public:
    SurfaceProducer(int w, int h) : width(w), height(h) {}

    ~SurfaceProducer() override {
        delivery->stopped = true;
        if (read) glDeleteFramebuffers(1, &read);
    }

    bool open(const char *endpoint) {
        if (!owner || !queue || !delivery->open(endpoint, owner)) return false;
        Bindings restore;
        glGenFramebuffers(1, &read);
        if (!read) return false;
        for (int i = 0; i < slotCount; ++i)
            if (!ring[i].create(width, height, delivery->surfaces[i])) return false;
        return glGetError() == GL_NO_ERROR;
    }

    bool publish(void *texture) override {
        if (!texture || CGLGetCurrentContext() != owner || delivery->stopped || !reclaim()) return false;
        const auto source = *static_cast<const GLuint *>(texture);
        if (!source) return false;
        int index = 0;
        while (index < slotCount && ring[index].busy) ++index;
        if (index == slotCount) return true;

        Bindings restore;
        glBindFramebuffer(GL_READ_FRAMEBUFFER, read);
        glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, source, 0);
        const bool valid = glCheckFramebufferStatus(GL_READ_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
        if (valid) {
            glBindFramebuffer(GL_DRAW_FRAMEBUFFER, ring[index].framebuffer);
            glDisable(GL_SCISSOR_TEST);
            glDisable(GL_FRAMEBUFFER_SRGB);
            // libobs already inverts the projection for FBOs. Row zero is Metal's top row.
            glBlitFramebuffer(0, 0, width, height, 0, 0, width, height, GL_COLOR_BUFFER_BIT, GL_NEAREST);
        }
        glFramebufferTexture2D(GL_READ_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, 0, 0);
        if (!valid || glGetError() != GL_NO_ERROR) return false;

        GLsync fence = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
        if (!fence) return false;
        glFlush();
        ring[index].busy = true;
        auto pending = delivery;
        dispatch_async(queue, ^{
            if (!pending->complete(fence) || (!pending->stopped && !pending->send(index)))
                pending->fail();
        });
        return true;
    }
};

} // namespace

std::unique_ptr<Producer> makeProducer(const char *endpoint, int width, int height) {
    if (!endpoint || width <= 0 || height <= 0 || width > 8192 || height > 8192) return {};
    @autoreleasepool {
        auto producer = std::make_unique<SurfaceProducer>(width, height);
        if (!producer->open(endpoint)) return {};
        return producer;
    }
}

} // namespace solin
