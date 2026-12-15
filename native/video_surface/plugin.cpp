#include "receiver.hpp"

#include <QQmlExtensionPlugin>
#include <QPointer>
#include <QQuickItem>
#include <QSGImageNode>
#include <QTimer>
#include <atomic>

namespace solin {
// The scene graph owns the receiver once it has touched its graphics device.
struct FrameNode final : QSGNode {
    int epoch = 0;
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

    QTimer settle;
    QTimer deadline;
    QMetaObject::Connection initialized;
    QString failure;
    int currentEpoch = 0;
    unsigned generation = 0;
    QSize size;
    std::unique_ptr<Receiver> pending;
    bool active = false;
    bool received = false;

    void setError(QString error) {
        if (failure != error) {
            failure = error;
            Q_EMIT errorChanged();
        }
    }

    void detach() {
        ++generation;
        deadline.stop();
        pending.reset();
        if (std::exchange(active, false))
            Q_EMIT targetChanged({}, 0, 0);
        update();
    }

    void fail(const QString &error) {
        detach();
        setError(error);
    }

    void start() {
        settle.stop();
        detach();
        if (!window() || !isVisible() || width() <= 0 || height() <= 0 || !currentEpoch)
            return;
        setError({});
        const auto ratio = window()->effectiveDevicePixelRatio();
        size = QSize(qMax(1, qRound(width() * ratio)), qMax(1, qRound(height() * ratio)));
        if (size.width() > 3840 || size.height() > 3840)
            size.scale(3840, 3840, Qt::KeepAspectRatio);
        // Coalesce producer notifications before posting to Qt. The callback
        // never dereferences the item outside the GUI thread.
        auto latch = std::make_shared<std::atomic_bool>(false);
        auto notify = [guard = QPointer<Surface>(this), id = generation, latch]() {
            if (latch->exchange(true))
                return;
            QMetaObject::invokeMethod(qApp, [guard, id, latch] {
                latch->store(false);
                if (guard && guard->generation == id) {
                    guard->received = true;
                    guard->update();
                }
            }, Qt::QueuedConnection);
        };
        try {
            pending = makeReceiver(std::move(notify));
            if (!pending)
                throw std::runtime_error("Preview transport unavailable");
            active = true;
            received = false;
            deadline.start();
            Q_EMIT targetChanged(pending->endpoint(), size.width(), size.height());
        } catch (const std::exception &e) {
            fail(QString::fromUtf8(e.what()));
        }
    }

    void geometryChange(const QRectF &next, const QRectF &old) override {
        QQuickItem::geometryChange(next, old);
        if (next.size() != old.size()) {
            settle.start(100);
            update();
        }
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
                                      this, &Surface::start, Qt::QueuedConnection);
                settle.start(0);
            } else {
                settle.stop();
                detach();
            }
        } else if (change == ItemVisibleHasChanged) {
            start();
        } else if (change == ItemDevicePixelRatioHasChanged) {
            settle.start(100);
        }
    }
    void releaseResources() override {
        detach();
        settle.start(100);
    }
    QSGNode *updatePaintNode(QSGNode *previous, UpdatePaintNodeData *) override {
        auto node = std::unique_ptr<FrameNode>(static_cast<FrameNode *>(previous));
        if (!active)
            return nullptr;
        if (node && node->epoch != currentEpoch)
            node.reset();
        if (pending && received) {
            node = std::make_unique<FrameNode>();
            node->epoch = currentEpoch;
            node->receiver = std::move(pending);
        }
        if (!node)
            return nullptr;
        if (std::exchange(received, false)) {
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
                        if (id == generation) {
                            deadline.stop();
                            Q_EMIT frameReady();
                        }
                    }, Qt::QueuedConnection);
                }
                if (node->image)
                    node->image->markDirty(QSGNode::DirtyMaterial);
            } catch (const std::exception &e) {
                QMetaObject::invokeMethod(this, [this, id = generation, reason = QString::fromUtf8(e.what())] {
                    if (id == generation)
                        fail(reason);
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
        settle.setSingleShot(true);
        deadline.setSingleShot(true);
        deadline.setInterval(5000);
        connect(&settle, &QTimer::timeout, this, &Surface::start);
        connect(&deadline, &QTimer::timeout, this, [this] { fail("Preview timed out"); });
    }
    QString error() const { return failure; }
    int epoch() const { return currentEpoch; }
    void setEpoch(int value) {
        if (currentEpoch != value) {
            currentEpoch = value;
            Q_EMIT epochChanged();
            detach();
            // A new source already has a viewport. Only live resizing needs a debounce.
            settle.start(0);
        }
    }
    Q_INVOKABLE void retry() { start(); }

Q_SIGNALS:
    void epochChanged();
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
