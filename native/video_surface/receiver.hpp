#pragma once

#include <QQuickWindow>
#include <QSGTexture>
#include <functional>
#include <memory>

namespace solin {
struct Receiver {
    virtual ~Receiver() = default;
    virtual QString endpoint() const = 0;
    // Return a borrowed wrapper, valid until this receiver is retired on the render thread.
    virtual QSGTexture *acquire(QQuickWindow *window, QSize size) = 0;
};

std::unique_ptr<Receiver> makeReceiver(std::function<void()> ready);
} // namespace solin
