#pragma once

#include <QQuickWindow>
#include <QSGTexture>
#include <functional>
#include <memory>
#include <stdexcept>

namespace solin {
// A lost publisher can be replaced after the supervisor confirms process loss.
struct ProducerDisconnected final : std::runtime_error {
    ProducerDisconnected() : std::runtime_error("Preview producer disconnected") {}
};

struct Receiver {
    virtual ~Receiver() = default;
    virtual QString endpoint() const = 0;
    // Return a borrowed wrapper, valid until this receiver is retired on the render thread.
    virtual QSGTexture *acquire(QQuickWindow *window, QSize size) = 0;
};

std::unique_ptr<Receiver> makeReceiver(std::function<void()> ready);
} // namespace solin
