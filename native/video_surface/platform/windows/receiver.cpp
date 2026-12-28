#include "receiver.hpp"
#include "channel.hpp"
#include <QtQuick/qsgtexture_platform.h>
#include <QUuid>

namespace solin {
class Subscriber final : public Receiver {
    Channel channel;
    std::function<void()> notify;
    HANDLE wait = nullptr;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11Texture2D> local;
    std::unique_ptr<QSGTexture> wrapper;
    LONG64 displayed = 0;

    static void CALLBACK onFrame(void *opaque, BOOLEAN) {
        static_cast<Subscriber *>(opaque)->notify();
    }

    void initialize(QQuickWindow *window, QSize size) {
        auto ri = window->rendererInterface();
        if (ri->graphicsApi() != QSGRendererInterface::Direct3D11)
            throw std::runtime_error("Preview requires D3D11");
        auto base = static_cast<ID3D11Device *>(ri->getResource(window, QSGRendererInterface::DeviceResource));
        if (!base)
            throw std::runtime_error("Missing Qt graphics device");
        ComPtr<ID3D11Device1> device;
        check(base->QueryInterface(IID_PPV_ARGS(&device)));
        device->GetImmediateContext(&context);
        D3D11_TEXTURE2D_DESC desc{};
        for (unsigned i = 0; i < count; ++i) {
            auto &slot = channel.slots[i];
            check(device->OpenSharedResourceByName(channel.resource(i).c_str(),
                  DXGI_SHARED_RESOURCE_READ | DXGI_SHARED_RESOURCE_WRITE, IID_PPV_ARGS(&slot.texture)));
            check(slot.texture.As(&slot.mutex));
            slot.texture->GetDesc(&desc);
            if (desc.Width != UINT(size.width()) || desc.Height != UINT(size.height())
                || desc.Format != DXGI_FORMAT_R8G8B8A8_UNORM)
                throw std::runtime_error("Invalid preview texture");
        }
        desc.MiscFlags = 0;
        check(device->CreateTexture2D(&desc, nullptr, &local));
        wrapper.reset(QNativeInterface::QSGD3D11Texture::fromNative(local.Get(), window, size));
        if (!wrapper)
            throw std::runtime_error("D3D11 texture import failed");
    }

public:
    explicit Subscriber(std::function<void()> ready)
        : channel((QStringLiteral("Local\\Solin-") + QUuid::createUuid().toString(QUuid::Id128)).toStdWString(), true),
          notify(std::move(ready)) {
        if (!RegisterWaitForSingleObject(&wait, channel.ready.get(), onFrame, this, INFINITE, WT_EXECUTEDEFAULT))
            throw std::runtime_error("Cannot subscribe to preview");
    }
    ~Subscriber() override { UnregisterWaitEx(wait, INVALID_HANDLE_VALUE); }
    QString endpoint() const override { return QString::fromStdWString(channel.name); }

    QSGTexture *acquire(QQuickWindow *window, QSize size) override {
        if (!context)
            initialize(window, size);
        // Notifications coalesce. Release all stale frames and display the newest.
        for (unsigned i = 0; i < count; ++i) {
            auto &slot = channel.slots[i];
            HRESULT hr = slot.mutex->AcquireSync(1, 0);
            if (hr == WAIT_TIMEOUT)
                continue;
            // An abandoned keyed mutex invalidates this shared texture pair.
            if (hr == WAIT_ABANDONED)
                throw ProducerDisconnected();
            check(hr);
            auto sequence = InterlockedCompareExchange64(&channel.sequence->slot[i], 0, 0);
            if (sequence > displayed) {
                context->CopyResource(local.Get(), slot.texture.Get());
                displayed = sequence;
            }
            check(slot.mutex->ReleaseSync(0));
        }
        // The first notification can precede GPU completion. A static picture
        // may never signal again, so keep that acquisition pending for the
        // next render pass. Never wait on the Qt render thread.
        if (!displayed) {
            notify();
            return nullptr;
        }
        return wrapper.get();
    }
};
std::unique_ptr<Receiver> makeReceiver(std::function<void()> ready) {
    return std::make_unique<Subscriber>(std::move(ready));
}
} // namespace solin
