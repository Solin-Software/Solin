#pragma once
#include <d3d11_1.h>
#include <dxgi1_2.h>
#include <wrl/client.h>
#include <array>
#include <memory>
#include <stdexcept>
#include <string>

namespace solin {
using Microsoft::WRL::ComPtr;
struct Close {
    void operator()(HANDLE h) const { CloseHandle(h); }
};
using Handle = std::unique_ptr<void, Close>;

struct Slot {
    ComPtr<ID3D11Texture2D> texture;
    ComPtr<IDXGIKeyedMutex> mutex;
    Handle exported;
};
constexpr unsigned count = 3;

struct Sequences {
    volatile LONG64 slot[count];
};
struct Unmap {
    void operator()(Sequences *p) const { UnmapViewOfFile(p); }
};

struct Channel {
    std::wstring name;
    Handle ready;
    Handle mapping;
    std::unique_ptr<Sequences, Unmap> sequence;
    std::array<Slot, count> slots;

    Channel(std::wstring endpoint, bool create) : name(std::move(endpoint)) {
        const auto key = name + L"-sequence";
        if (create) {
            ready.reset(CreateEventW(nullptr, FALSE, FALSE, name.c_str()));
            if (!ready || GetLastError() == ERROR_ALREADY_EXISTS)
                throw std::runtime_error("Preview notification unavailable");
            mapping.reset(CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE,
                                            0, sizeof(Sequences), key.c_str()));
            if (GetLastError() == ERROR_ALREADY_EXISTS)
                throw std::runtime_error("Duplicate preview channel");
        } else {
            ready.reset(OpenEventW(EVENT_MODIFY_STATE, FALSE, name.c_str()));
            mapping.reset(OpenFileMappingW(FILE_MAP_WRITE, FALSE, key.c_str()));
        }
        if (!ready || !mapping)
            throw std::runtime_error("Preview channel unavailable");
        sequence.reset(static_cast<Sequences *>(MapViewOfFile(mapping.get(), FILE_MAP_WRITE,
                                                             0, 0, sizeof(Sequences))));
        if (!sequence)
            throw std::runtime_error("Preview sequence mapping unavailable");
    }
    std::wstring resource(unsigned i) const { return name + L"-tex-" + std::to_wstring(i); }
};

inline void check(HRESULT result) {
    if (result != S_OK)
        throw std::runtime_error("D3D11 shared texture operation failed");
}
} // namespace solin
