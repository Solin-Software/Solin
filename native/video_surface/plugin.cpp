#include "receiver.hpp"

#include <QQmlExtensionPlugin>
#include <QPointer>
#include <QQuickItem>
#include <QSGImageNode>
#include <QScreen>
#include <QTimer>
#include <atomic>

namespace solin {
// The scene graph owns the receiver once it has touched its graphics device.
struct FrameNode final : QSGNode {
    unsigned generation = 0;
    std::unique_ptr<Receiver> receiver;
    QSGImageNode *image = nullptr;
    ~FrameNode() override {
        if (image) {
            removeChildNode(image);
            delete image;
        }
    }
};

class Surface : public QQuickItem {
    Q_OBJECT
    Q_PROPERTY(int epoch READ epoch WRITE setEpoch NOTIFY epochChanged)
    Q_PROPERTY(QString error READ error NOTIFY errorChanged)

    Q_PROPERTY(QSize sourceSize READ sourceSize WRITE setSourceSize NOTIFY sourceSizeChanged)

    QTimer attach;
    QMetaObject::Connection initialized;
    QString failure;
    bool disconnected = false;
    int currentEpoch = 0;
    unsigned generation = 0;
    QSize sourceExtent;
    QSize size;
    std::unique_ptr<Receiver> pending;
    bool active = false;
    std::shared_ptr<std::atomic_bool> framePending;

    void setError(QString error, bool lostProducer = false) {
        if (failure != error || disconnected != lostProducer) {
            failure = error;
            disconnected = lostProducer;
            Q_EMIT errorChanged();
        }
    }

    void detach() {
        ++generation;
        framePending.reset();
        pending.reset();
        if (std::exchange(active, false))
            Q_EMIT targetChanged({}, 0, 0);
        update();
    }

    void fail(const QString &error, bool lostProducer = false) {
        detach();
        setError(error, lostProducer);
    }

    void start() {
        attach.stop();
        detach();
        if (!window() || !isVisible() || sourceExtent.isEmpty() || !currentEpoch)
            return;
        setError({});
        // Allocate once per source, at most one physical display worth of pixels.
        // Resizing the view changes only the scene graph destination rectangle.
        QSize limit(3840, 3840);
        if (auto screen = window()->screen())
            limit = limit.boundedTo(screen->size() * window()->effectiveDevicePixelRatio());
        size = sourceExtent;
        if (size.width() > limit.width() || size.height() > limit.height())
            size = size.scaled(limit, Qt::KeepAspectRatio).expandedTo(QSize(1, 1));
        // Coalesce producer notifications before posting to Qt. The callback
        // never dereferences the item outside the GUI thread.
        auto latch = std::make_shared<std::atomic_bool>(false);
        auto notify = [guard = QPointer<Surface>(this), id = generation, latch]() {
            if (latch->exchange(true))
                return;
            QMetaObject::invokeMethod(qApp, [guard, id, latch] {
                if (guard && guard->generation == id && latch->load())
                    guard->update();
            }, Qt::QueuedConnection);
        };
        try {
            pending = makeReceiver(std::move(notify));
            if (!pending)
                throw std::runtime_error("Preview transport unavailable");
            active = true;
            framePending = std::move(latch);
            Q_EMIT targetChanged(pending->endpoint(), size.width(), size.height());
        } catch (const std::exception &e) {
            fail(QString::fromUtf8(e.what()));
        }
    }

    void geometryChange(const QRectF &next, const QRectF &old) override {
        QQuickItem::geometryChange(next, old);
        if (next.size() != old.size())
            update();
    }
    void itemChange(ItemChange change, const ItemChangeData &value) override {
        QQuickItem::itemChange(change, value);
        // QQuickItem can emit windowChanged during its base destructor, after
        // our timers and pending receiver are gone. Virtual dispatch ends with
        // this derived object's lifetime, including when QML destroys the item.
        if (change == ItemSceneChange) {
            disconnect(initialized);
            if (value.window) {
                initialized = connect(value.window, &QQuickWindow::sceneGraphInitialized,
                                      this, &Surface::ensureAttached, Qt::QueuedConnection);
                attach.start();
            } else {
                attach.stop();
                detach();
            }
        } else if (change == ItemVisibleHasChanged) {
            if (value.boolValue)
                attach.start();
            else
                detach();
        }
    }
    void ensureAttached() {
        if (!active && failure.isEmpty())
            attach.start();
    }
    void releaseResources() override {
        attach.stop();
        detach();
    }
    QSGNode *updatePaintNode(QSGNode *previous, UpdatePaintNodeData *) override {
        auto node = std::unique_ptr<FrameNode>(static_cast<FrameNode *>(previous));
        if (!active)
            return nullptr;
        // A binding can be replaced between render passes with the same epoch.
        if (node && node->generation != generation)
            node.reset();
        // A resize can trigger a sync before the queued frame notification.
        // Consume the latest producer event in either path.
        const bool received = framePending->exchange(false);
        if (pending && received) {
            node = std::make_unique<FrameNode>();
            node->generation = generation;
            node->receiver = std::move(pending);
        }
        if (!node)
            return nullptr;
        if (received) {
            try {
                auto texture = node->receiver->acquire(window(), size);
                if (texture && !node->image) {
                    node->image = window()->createImageNode();
                    if (!node->image)
                        throw std::runtime_error("Scene graph image unavailable");
                    node->image->setOwnsTexture(false);
                    node->image->setTexture(texture);
                    node->image->setFiltering(QSGTexture::Linear);
                    node->appendChildNode(node->image);
                    QMetaObject::invokeMethod(this, [this, id = generation] {
                        if (id == generation)
                            Q_EMIT frameReady();
                    }, Qt::QueuedConnection);
                }
                if (node->image)
                    node->image->markDirty(QSGNode::DirtyMaterial);
            } catch (const std::exception &e) {
                const bool lostProducer = dynamic_cast<const ProducerDisconnected *>(&e) != nullptr;
                const auto reason = QString::fromUtf8(e.what());
                QMetaObject::invokeMethod(this, [this, id = generation, reason, lostProducer] {
                    if (id == generation)
                        fail(reason, lostProducer);
                }, Qt::QueuedConnection);
                return nullptr;
            }
        }
        if (node->image) {
            const auto fitted = QSizeF(node->image->texture()->textureSize()).scaled(
                boundingRect().size(), Qt::KeepAspectRatio);
            node->image->setRect(QRectF((width()-fitted.width())/2, (height()-fitted.height())/2,
                                        fitted.width(), fitted.height()));
        }
        return node.release();
    }

public:
    Surface() {
        setFlag(ItemHasContents);
        attach.setSingleShot(true);
        connect(&attach, &QTimer::timeout, this, &Surface::start);
    }
    QString error() const { return failure; }
    int epoch() const { return currentEpoch; }
    void setEpoch(int value) {
        if (currentEpoch != value) {
            currentEpoch = value;
            Q_EMIT epochChanged();
            detach();
            // A lost producer belongs to the retired binding. Do not carry its
            // error through the next launch or clear an independent GPU fault.
            if (!currentEpoch && disconnected)
                setError({});
            attach.start();
        }
    }
    QSize sourceSize() const { return sourceExtent; }
    void setSourceSize(QSize value) {
        if (sourceExtent == value)
            return;
        sourceExtent = value;
        Q_EMIT sourceSizeChanged();
        attach.start();
    }
    Q_INVOKABLE void retry() { start(); }

Q_SIGNALS:
    void epochChanged();
    void sourceSizeChanged();
    void errorChanged();
    void frameReady();
    void targetChanged(QString endpoint, int pixelWidth, int pixelHeight);
};

class Plugin final : public QQmlExtensionPlugin {
    Q_OBJECT
    Q_PLUGIN_METADATA(IID QQmlExtensionInterface_iid)
public:
    void registerTypes(const char *uri) override {
        qmlRegisterType<Surface>(uri, 1, 0, "GpuSurface");
    }
};
} // namespace solin

#include "plugin.moc"
