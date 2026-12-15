#pragma once

#include <memory>

namespace solin {
struct Producer {
    virtual ~Producer() = default;
    // The native texture is borrowed only for the duration of the OBS draw callback.
    virtual bool publish(void *texture) = 0;
};

std::unique_ptr<Producer> makeProducer(const char *endpoint, int width, int height);
} // namespace solin
