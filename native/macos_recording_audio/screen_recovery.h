#pragma once

#include <stdbool.h>
#include <stdint.h>

struct solin_screen_recovery {
    unsigned int consecutive_failures;
    bool attempting;
};

struct solin_screen_audio_packet {
    uint64_t timestamp_ns;
    uint64_t duration_ns;
};

struct solin_screen_delivery {
    uint64_t first_ns;
    uint64_t end_ns;
    uint64_t covered_ns;
};

enum solin_screen_recovery_event {
    SOLIN_SCREEN_CAPTURE_FAILED,
    SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT,
    SOLIN_SCREEN_SYSTEM_WOKE,
};

enum solin_screen_delivery_progress {
    SOLIN_SCREEN_AUDIO_UNCHANGED,
    SOLIN_SCREEN_AUDIO_STARTED,
    SOLIN_SCREEN_AUDIO_STABLE,
};

enum solin_screen_recovery_delay {
    SOLIN_SCREEN_RECOVERY_EXHAUSTED = -1,
    SOLIN_SCREEN_RECOVERY_SUSPENDED = 0,
};

static inline enum solin_screen_delivery_progress
solin_screen_delivery_observe(struct solin_screen_delivery *delivery, struct solin_screen_audio_packet packet)
{
    const uint64_t required_audio_ns = UINT64_C(1000000000);
    const uint64_t max_window_ns = UINT64_C(2000000000);
    const uint64_t max_gap_ns = UINT64_C(250000000);
    if (!packet.duration_ns)
        return SOLIN_SCREEN_AUDIO_UNCHANGED;

    uint64_t end = packet.timestamp_ns + packet.duration_ns;
    bool first = delivery->covered_ns == 0;
    if (!first && end <= delivery->end_ns)
        return SOLIN_SCREEN_AUDIO_UNCHANGED;
    if (first || packet.timestamp_ns > delivery->end_ns + max_gap_ns ||
        end - delivery->first_ns > max_window_ns) {
        *delivery = (struct solin_screen_delivery){packet.timestamp_ns, end, packet.duration_ns};
        return first ? SOLIN_SCREEN_AUDIO_STARTED : SOLIN_SCREEN_AUDIO_UNCHANGED;
    }

    // Count only new PCM coverage. Gaps and duplicate samples cannot qualify a stream.
    uint64_t start = packet.timestamp_ns > delivery->end_ns ? packet.timestamp_ns : delivery->end_ns;
    delivery->covered_ns += end - start;
    delivery->end_ns = end;
    return delivery->covered_ns >= required_audio_ns ? SOLIN_SCREEN_AUDIO_STABLE : SOLIN_SCREEN_AUDIO_UNCHANGED;
}

static inline void solin_screen_recovery_confirm_stability(struct solin_screen_recovery *recovery)
{
    *recovery = (struct solin_screen_recovery){0};
}

static inline int64_t solin_screen_recovery_delay_ns(struct solin_screen_recovery *recovery,
                                                     enum solin_screen_recovery_event event, bool sleeping)
{
    const unsigned int max_failures = 3;
    if (event != SOLIN_SCREEN_SYSTEM_WOKE && recovery->attempting && !sleeping &&
        recovery->consecutive_failures < max_failures)
        ++recovery->consecutive_failures;
    recovery->attempting = false;

    if (sleeping)
        return SOLIN_SCREEN_RECOVERY_SUSPENDED;
    // A new wake allows a probe even after exhaustion. Its failure cannot
    // unlock more retries until a stream proves that it can deliver audio.
    if (event == SOLIN_SCREEN_SYSTEM_WOKE)
        return INT64_C(2000000000);
    if (recovery->consecutive_failures >= max_failures)
        return SOLIN_SCREEN_RECOVERY_EXHAUSTED;
    return INT64_C(250000000) << recovery->consecutive_failures;
}
