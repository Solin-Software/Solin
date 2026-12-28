#include "receiver.hpp"

#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include <QtQuick/qsgtexture_platform.h>
#include <QSGRendererInterface>
#include <dispatch/dispatch.h>
#include "channel.hpp"
#include <servers/bootstrap.h>

#include <array>
#include <atomic>
#include <cstdlib>
#include <cstring>
#include <new>
#include <stdexcept>
#include <utility>

namespace solin {
namespace {

bool valid(const FrameMessage &frame, const Secret &secret) {
    const auto &header = frame.header;
    return header.msgh_size == sizeof(frame) && (header.msgh_bits & MACH_MSGH_BITS_COMPLEX) &&
           header.msgh_id >= firstFrame && header.msgh_id < firstFrame + slotCount &&
           frame.body.msgh_descriptor_count == 2 &&
           frame.surface.type == MACH_MSG_PORT_DESCRIPTOR &&
           frame.surface.disposition == MACH_MSG_TYPE_PORT_SEND && MACH_PORT_VALID(frame.surface.name) &&
           frame.reply.type == MACH_MSG_PORT_DESCRIPTOR &&
           frame.reply.disposition == MACH_MSG_TYPE_PORT_SEND_ONCE && MACH_PORT_VALID(frame.reply.name) &&
           frame.secret == secret;
}

// The send-once right travels with the frame, including through Metal completion.
// Returning a superseded frame immediately keeps the ring moving while Qt is hidden.
struct Frame {
    const int index;
    IOSurfaceRef surface;
    mach_port_t reply;

    explicit Frame(FrameMessage &message)
        : index(message.header.msgh_id - firstFrame),
          surface(IOSurfaceLookupFromMachPort(message.surface.name)),
          reply(message.reply.name) {
        message.reply.name = MACH_PORT_NULL;
    }

    void acknowledge() {
        if (!MACH_PORT_VALID(reply)) return;
        mach_msg_header_t ack{};
        ack.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
        ack.msgh_size = sizeof(ack);
        ack.msgh_remote_port = reply;
        ack.msgh_id = firstFrame + index;
        if (mach_msg(&ack, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(ack), 0,
                     MACH_PORT_NULL, 0, MACH_PORT_NULL) != MACH_MSG_SUCCESS)
            mach_port_deallocate(mach_task_self(), reply);
        reply = MACH_PORT_NULL;
    }

    ~Frame() {
        if (surface) CFRelease(surface);
        acknowledge();
    }
};

struct Inbox {
    const std::function<void()> ready;
    const Secret secret;
    std::atomic_bool active{true};
    std::atomic_bool failed{false};
    std::atomic<Frame *> latest{nullptr};

    Inbox(std::function<void()> callback, Secret key) : ready(std::move(callback)), secret(key) {}
    ~Inbox() { delete latest.load(); }

    void fail() {
        if (!failed.exchange(true) && active) ready();
    }

    void drain(mach_port_t port) {
        for (int i = 0; i < slotCount && active; ++i) {
            struct {
                FrameMessage frame;
                mach_msg_max_trailer_t trailer;
            } buffer{};
            auto &message = buffer.frame;
            auto &header = message.header;
            const auto result = mach_msg(&header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(buffer),
                                         port, 0, MACH_PORT_NULL);
            if (result == MACH_RCV_TIMED_OUT) return;
            if (result == MACH_RCV_TOO_LARGE) continue;
            if (result != MACH_MSG_SUCCESS) {
                fail();
                return;
            }
            if (header.msgh_id == deliveryFailed && header.msgh_size == sizeof(DeliveryFailure) &&
                !(header.msgh_bits & MACH_MSGH_BITS_COMPLEX)) {
                DeliveryFailure failure{};
                std::memcpy(&failure, &message, sizeof(failure));
                mach_msg_destroy(&header);
                if (failure.secret == secret) {
                    fail();
                    return;
                }
                continue;
            }
            const bool accepted = valid(message, secret);
            auto next = accepted ? new (std::nothrow) Frame(message) : nullptr;
            mach_msg_destroy(&header);
            if (!accepted) continue;
            if (!next || !next->surface) {
                delete next;
                fail();
                continue;
            }
            if (auto stale = latest.exchange(next))
                delete stale;
            else if (active)
                ready();
        }
    }
};

mach_port_t registerService(char *name) {
    mach_port_t port;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS)
        throw std::runtime_error("Cannot allocate preview port");
    if (mach_port_insert_right(mach_task_self(), port, port, MACH_MSG_TYPE_MAKE_SEND) == KERN_SUCCESS) {
        // The two processes rendezvous by name and do not inherit Mach rights.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        const auto result = bootstrap_register(bootstrap_port, name, port);
#pragma clang diagnostic pop
        mach_port_deallocate(mach_task_self(), port);
        if (result == KERN_SUCCESS) return port;
    }
    releaseReceiveRight(port);
    throw std::runtime_error("Cannot register preview port");
}

id<MTLCommandBuffer> commandBuffer(QQuickWindow *window) {
    return (__bridge id<MTLCommandBuffer>)window->rendererInterface()->getResource(
        window, QSGRendererInterface::CommandListResource);
}

struct ExternalCommands {
    QQuickWindow *window;
    explicit ExternalCommands(QQuickWindow *w) : window(w) { window->beginExternalCommands(); }
    ~ExternalCommands() { window->endExternalCommands(); }
};

class SurfaceReceiver final : public Receiver {
    QString address;
    std::shared_ptr<Inbox> inbox;
    dispatch_source_t source = nullptr;
    id<MTLTexture> imported[slotCount]{};
    id<MTLTexture> local = nil;
    std::unique_ptr<QSGTexture> wrapper;
    QMetaObject::Connection rendering;

    void initialize(QQuickWindow *window, id<MTLDevice> device, QSize size) {
        auto descriptor = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
            width:size.width() height:size.height() mipmapped:NO];
        descriptor.storageMode = MTLStorageModePrivate;
        descriptor.usage = MTLTextureUsageShaderRead;
        local = [device newTextureWithDescriptor:descriptor];
        if (!local) throw std::runtime_error("Cannot allocate Metal preview texture");
        wrapper.reset(QNativeInterface::QSGMetalTexture::fromNative(local, window, size));
        if (!wrapper) throw std::runtime_error("Cannot wrap Metal preview texture");

        // Qt can use unretained command buffers. Pin the local texture even for
        // redraws of paused video, when updatePaintNode need not run again.
        auto texture = local;
        rendering = QObject::connect(window, &QQuickWindow::beforeRendering, window, [window, texture] {
            auto buffer = commandBuffer(window);
            if (buffer && !buffer.retainedReferences)
                [buffer addCompletedHandler:^(id<MTLCommandBuffer>) { (void)texture; }];
        }, Qt::DirectConnection);
    }

    id<MTLTexture> importSurface(const Frame &frame, id<MTLDevice> device, QSize size) {
        const auto surface = frame.surface;
        if (IOSurfaceGetWidth(surface) != size_t(size.width()) ||
            IOSurfaceGetHeight(surface) != size_t(size.height()) ||
            IOSurfaceGetPixelFormat(surface) != 0x42475241u || IOSurfaceGetBytesPerElement(surface) != 4 ||
            IOSurfaceGetPlaneCount(surface) != 0)
            throw std::runtime_error("Invalid preview IOSurface");

        auto &texture = imported[frame.index];
        if (!texture || IOSurfaceGetID(texture.iosurface) != IOSurfaceGetID(surface)) {
            auto descriptor = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                width:size.width() height:size.height() mipmapped:NO];
            // Intel integrated GPUs also report unified memory, but require managed textures.
            descriptor.storageMode = [device supportsFamily:MTLGPUFamilyApple1]
                ? MTLStorageModeShared : MTLStorageModeManaged;
            descriptor.usage = MTLTextureUsageShaderRead;
            texture = [device newTextureWithDescriptor:descriptor iosurface:surface plane:0];
            if (!texture) throw std::runtime_error("Cannot import preview IOSurface into Metal");
        }
        return texture;
    }

public:
    explicit SurfaceReceiver(std::function<void()> ready) {
        if (!ready) throw std::runtime_error("Missing preview callback");
        std::array<char, 32> random;
        arc4random_buf(random.data(), random.size());
        const auto token = QByteArray(random.data(), random.size()).toHex();
        auto service = QByteArray("org.solin.preview.") + token.left(32);
        Secret key;
        std::memcpy(key.data(), token.constData() + 32, key.size());
        address = QString::fromLatin1(service + '.' + token.mid(32));
        inbox = std::make_shared<Inbox>(std::move(ready), key);

        dispatch_queue_t queue = dispatch_queue_create("org.solin.preview.receive", DISPATCH_QUEUE_SERIAL);
        const auto port = registerService(service.data());
        source = dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV, port, 0, queue);
        if (!source) {
            releaseReceiveRight(port);
            throw std::runtime_error("Cannot subscribe to preview port");
        }
        auto receiver = inbox;
        dispatch_source_set_event_handler(source, ^{ receiver->drain(port); });
        dispatch_source_set_cancel_handler(source, ^{ releaseReceiveRight(port); });
        dispatch_activate(source);
    }

    ~SurfaceReceiver() override {
        inbox->active = false;
        dispatch_source_cancel(source);
        QObject::disconnect(rendering);
    }

    QString endpoint() const override { return address; }

    QSGTexture *acquire(QQuickWindow *window, QSize size) override {
        if (inbox->failed) throw std::runtime_error("Preview transport or Metal command failed");
        if (!window || window->rendererInterface()->graphicsApi() != QSGRendererInterface::Metal)
            throw std::runtime_error("Preview requires Metal");
        if (size.isEmpty() || size.width() > 8192 || size.height() > 8192 ||
            (wrapper && wrapper->textureSize() != size))
            throw std::runtime_error("Invalid preview size");
        auto next = inbox->latest.exchange(nullptr);
        if (!next) return wrapper.get();
        std::shared_ptr<Frame> frame(next);

        ExternalCommands scope(window);
        auto buffer = commandBuffer(window);
        if (!buffer || (local && local.device != buffer.device))
            throw std::runtime_error("Missing or changed Qt Metal device");
        auto input = importSurface(*frame, buffer.device, size);
        if (!wrapper) initialize(window, buffer.device, size);

        auto blit = [buffer blitCommandEncoder];
        if (!blit) throw std::runtime_error("Cannot encode Metal preview copy");
        auto output = local;
        [blit copyFromTexture:input sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0, 0, 0)
            sourceSize:MTLSizeMake(size.width(), size.height(), 1)
            toTexture:output destinationSlice:0 destinationLevel:0 destinationOrigin:MTLOriginMake(0, 0, 0)];
        [blit endEncoding];

        auto receiver = inbox;
        [buffer addCompletedHandler:^(id<MTLCommandBuffer> completed) {
            (void)input;
            (void)output;
            frame->acknowledge();
            if (completed.status == MTLCommandBufferStatusError) receiver->fail();
        }];
        return wrapper.get();
    }
};

} // namespace

std::unique_ptr<Receiver> makeReceiver(std::function<void()> ready) {
    return std::make_unique<SurfaceReceiver>(std::move(ready));
}

} // namespace solin
