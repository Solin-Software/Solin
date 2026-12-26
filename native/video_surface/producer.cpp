#include "producer.hpp"

#if defined(_WIN32)
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C" __attribute__((visibility("default")))
#endif

// A C boundary keeps the OBS side independent of Qt and the Python ABI.
EXPORT solin::Producer *solin_create(const char *endpoint, int width, int height) noexcept {
    if (!endpoint || !*endpoint || width <= 0 || height <= 0 || width > 8192 || height > 8192)
        return nullptr;
    try {
        return solin::makeProducer(endpoint, width, height).release();
    } catch (...) {
        return nullptr;
    }
}

EXPORT bool solin_publish(solin::Producer *producer, void *texture) noexcept {
    try {
        return producer && texture && producer->publish(texture);
    } catch (...) {
        return false;
    }
}

EXPORT void solin_destroy(solin::Producer *producer) noexcept {
    delete producer;
}
