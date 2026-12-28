#pragma once
#include <array>
#include <mach/mach.h>

namespace solin {
inline void releaseReceiveRight(mach_port_t port) {
    mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1);
}

// Local Mach protocol. Each frame grants exactly one reply for its slot.
constexpr mach_msg_id_t firstFrame = 0x534c4600;
constexpr int slotCount = 3;
using Secret = std::array<char, 32>;

constexpr mach_msg_id_t deliveryFailed = firstFrame + slotCount;
struct DeliveryFailure {
    mach_msg_header_t header;
    Secret secret;
};

struct FrameMessage {
    mach_msg_header_t header;
    mach_msg_body_t body;
    mach_msg_port_descriptor_t surface;
    mach_msg_port_descriptor_t reply;
    Secret secret;
};
static_assert(sizeof(FrameMessage) == 84);
} // namespace solin
