#include "producer.hpp"
#include "channel.hpp"

namespace solin {
class Publisher final : public Producer {
    Channel channel;
    UINT width, height;
    ComPtr<ID3D11DeviceContext> context;
    LONG64 sequence = 0;

    void initialize(ID3D11Texture2D *source) {
        D3D11_TEXTURE2D_DESC desc{};
        source->GetDesc(&desc);
        if (desc.Width != width || desc.Height != height || desc.SampleDesc.Count != 1)
            throw std::runtime_error("Invalid OBS texture size");
        ComPtr<ID3D11Device> device;
        source->GetDevice(&device);
        device->GetImmediateContext(&context);
        desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
        desc.Usage = D3D11_USAGE_DEFAULT;
        desc.CPUAccessFlags = 0;
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
        desc.MiscFlags = D3D11_RESOURCE_MISC_SHARED_NTHANDLE | D3D11_RESOURCE_MISC_SHARED_KEYEDMUTEX;
        for (unsigned i = 0; i < count; ++i) {
            auto &slot = channel.slots[i];
            check(device->CreateTexture2D(&desc, nullptr, &slot.texture));
            check(slot.texture.As(&slot.mutex));
            ComPtr<IDXGIResource1> resource;
            check(slot.texture.As(&resource));
            HANDLE handle = nullptr;
            check(resource->CreateSharedHandle(nullptr, DXGI_SHARED_RESOURCE_READ | DXGI_SHARED_RESOURCE_WRITE,
                                               channel.resource(i).c_str(), &handle));
            slot.exported.reset(handle);
        }
    }
public:
    Publisher(std::wstring name, int w, int h) : channel(std::move(name), false), width(w), height(h) {}

    bool publish(void *texture) override {
        auto source = static_cast<ID3D11Texture2D *>(texture);
        if (!context)
            initialize(source);
        for (unsigned offset = 0; offset < count; ++offset) {
            unsigned i = (sequence + offset) % count;
            auto &slot = channel.slots[i];
            HRESULT hr = slot.mutex->AcquireSync(0, 0);
            if (hr == WAIT_TIMEOUT)
                continue;
            check(hr);
            context->CopyResource(slot.texture.Get(), source);
            InterlockedExchange64(&channel.sequence->slot[i], ++sequence);
            check(slot.mutex->ReleaseSync(1));
            return SetEvent(channel.ready.get()) != 0;
        }
        // A zero-timeout consumer may have missed an in-flight GPU fence.
        return SetEvent(channel.ready.get()) != 0;
    }
};

std::unique_ptr<Producer> makeProducer(const char *endpoint, int width, int height) {
    std::string token(endpoint);
    if (!token.starts_with("Local\\Solin-") || token.size() > 96)
        return {};
    return std::make_unique<Publisher>(std::wstring(token.begin(), token.end()), width, height);
}
} // namespace solin
