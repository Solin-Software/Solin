#pragma once
#include <epoxy/egl.h>

namespace solin {
constexpr int slotCount = 3;
constexpr int maxPlanes = 4;

// Local SOCK_SEQPACKET protocol. Three descriptors in slot order (one fd per
// plane), then one byte per frame (slot + sync_file). Acks are bare slot bytes.
struct Layout {
    EGLint width, height, fourcc, planes;
    EGLuint64KHR modifier;
    EGLint strides[maxPlanes], offsets[maxPlanes];
};
static_assert(sizeof(Layout) == 56);
} // namespace solin
