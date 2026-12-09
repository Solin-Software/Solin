#include "../screen_recovery.h"

#ifdef NDEBUG
#undef NDEBUG
#endif
#include <assert.h>

static const uint64_t packet_duration_ns = UINT64_C(20000000);

static enum solin_screen_delivery_progress observe_packet(struct solin_screen_delivery *delivery, uint64_t timestamp)
{
    return solin_screen_delivery_observe(delivery, (struct solin_screen_audio_packet){
        .timestamp_ns = timestamp,
        .duration_ns = packet_duration_ns,
    });
}

static bool deliver_packet(struct solin_screen_delivery *delivery, uint64_t timestamp)
{
    return observe_packet(delivery, timestamp) == SOLIN_SCREEN_AUDIO_STABLE;
}

static void test_initial_silence_reports_pending_without_retry(void)
{
    assert(solin_screen_audio_deadline(SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT, false, true, false) ==
           SOLIN_SCREEN_AUDIO_TIMEOUT_PENDING);
    assert(solin_screen_audio_deadline(SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT, false, false, false) ==
           SOLIN_SCREEN_AUDIO_TIMEOUT_IGNORED);
}

static void test_first_audio_near_deadline_does_not_restore_the_budget(void)
{
    struct solin_screen_delivery delivery = {0};
    assert(solin_screen_delivery_observe(&delivery, (struct solin_screen_audio_packet){0}) ==
           SOLIN_SCREEN_AUDIO_UNCHANGED);
    uint64_t first_timestamp = UINT64_C(4980000000);
    assert(observe_packet(&delivery, first_timestamp) == SOLIN_SCREEN_AUDIO_STARTED);
    assert(solin_screen_audio_deadline(SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT, true, false, true) ==
           SOLIN_SCREEN_AUDIO_TIMEOUT_IGNORED);
    assert(solin_screen_audio_deadline(SOLIN_SCREEN_STABILITY_TIMED_OUT, true, false, true) ==
           SOLIN_SCREEN_AUDIO_TIMEOUT_RETRY);
    assert(observe_packet(&delivery, first_timestamp) == SOLIN_SCREEN_AUDIO_UNCHANGED);
    assert(observe_packet(&delivery, first_timestamp + packet_duration_ns) == SOLIN_SCREEN_AUDIO_UNCHANGED);

    struct solin_screen_recovery recovery = {0};
    int64_t first_delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);
    recovery.attempting = true;
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_STABILITY_TIMED_OUT, false) > first_delay);
}

static void test_consecutive_recovery_failures_exhaust_budget(void)
{
    struct solin_screen_recovery recovery = {0};
    int64_t delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);
    assert(delay > 0);

    // A start acknowledgement, an invalid packet, or a brief burst cannot
    // qualify an attempt that stops again.
    for (unsigned int failure = 0; failure < 2; ++failure) {
        recovery.attempting = true;
        struct solin_screen_delivery delivery = {0};
        assert(solin_screen_delivery_observe(&delivery, (struct solin_screen_audio_packet){0}) ==
               SOLIN_SCREEN_AUDIO_UNCHANGED);
        assert(!deliver_packet(&delivery, UINT64_C(5000000000)));
        int64_t next = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);
        assert(next > delay);
        delay = next;
    }
    recovery.attempting = true;
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) ==
           SOLIN_SCREEN_RECOVERY_EXHAUSTED);
}

static void test_stable_delivery_restores_the_full_budget(void)
{
    struct solin_screen_recovery recovery = {0};
    int64_t first_delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);

    for (unsigned int interruption = 0; interruption < 4; ++interruption) {
        recovery.attempting = true;
        assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) > first_delay);
        recovery.attempting = true;
        struct solin_screen_delivery delivery = {0};
        for (uint64_t index = 0; index < 49; ++index)
            assert(!deliver_packet(&delivery, index * packet_duration_ns));
        assert(deliver_packet(&delivery, 49 * packet_duration_ns));
        assert(solin_screen_audio_deadline(SOLIN_SCREEN_STABILITY_TIMED_OUT, true, false, false) ==
               SOLIN_SCREEN_AUDIO_TIMEOUT_IGNORED);
        solin_screen_recovery_confirm_stability(&recovery);
        assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) == first_delay);
    }
}

static void test_only_pcm_coverage_counts_toward_stability(void)
{
    struct solin_screen_delivery delivery = {0};
    uint64_t timestamp = 0;
    // Sparse packets span seconds without containing a second of audio in any
    // one window. Repeated timestamps cannot add coverage.
    for (unsigned int index = 0; index < 75; ++index) {
        assert(!deliver_packet(&delivery, timestamp));
        assert(!deliver_packet(&delivery, timestamp));
        timestamp += 5 * packet_duration_ns;
    }

    timestamp += UINT64_C(1000000000); // A pause breaks the current streak.
    for (uint64_t index = 0; index < 49; ++index)
        assert(!deliver_packet(&delivery, timestamp + index * packet_duration_ns));
    assert(deliver_packet(&delivery, timestamp + 49 * packet_duration_ns));
}

static void test_wake_restarts_capture_and_sleep_does_not_spend_budget(void)
{
    struct solin_screen_recovery recovery = {0};
    int64_t wake_delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_SYSTEM_WOKE, false);
    assert(wake_delay > 0); // Awake recovery also works when no stop callback arrived.

    recovery.attempting = true;
    int64_t retry_delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);
    assert(retry_delay > 0);
    recovery.attempting = true;
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, true) ==
           SOLIN_SCREEN_RECOVERY_SUSPENDED);
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_SYSTEM_WOKE, false) == wake_delay);

    recovery.attempting = true;
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) > retry_delay);
    recovery.attempting = true;
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) ==
           SOLIN_SCREEN_RECOVERY_EXHAUSTED);
}

static void test_wake_can_probe_after_exhaustion(void)
{
    struct solin_screen_recovery recovery = {0};
    for (unsigned int failure = 0; failure < 3; ++failure) {
        recovery.attempting = true;
        solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);
    }
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) ==
           SOLIN_SCREEN_RECOVERY_EXHAUSTED);

    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_SYSTEM_WOKE, false) > 0);
    recovery.attempting = true;
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) ==
           SOLIN_SCREEN_RECOVERY_EXHAUSTED);
}

static void test_delivery_timeouts_exhaust_retries_until_late_audio_arrives(void)
{
    struct solin_screen_recovery recovery = {0};
    int64_t delay = 0;
    assert(solin_screen_audio_deadline(SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT, true, true, true) ==
           SOLIN_SCREEN_AUDIO_TIMEOUT_RETRY);
    for (unsigned int attempt = 0; attempt < 3; ++attempt) {
        recovery.attempting = true;
        enum solin_screen_recovery_event event = attempt == 0 ? SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT
                                                             : SOLIN_SCREEN_STABILITY_TIMED_OUT;
        int64_t next = solin_screen_recovery_delay_ns(&recovery, event, false);
        if (attempt < 2)
            assert(next > delay);
        delay = next;
    }
    assert(delay == SOLIN_SCREEN_RECOVERY_EXHAUSTED);

    struct solin_screen_delivery delivery = {0};
    for (uint64_t index = 0; index < 49; ++index)
        assert(!deliver_packet(&delivery, index * packet_duration_ns));
    assert(deliver_packet(&delivery, 49 * packet_duration_ns));
    solin_screen_recovery_confirm_stability(&recovery);
    assert(solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false) > 0);
}

static void test_missing_display_after_exhaustion_allows_discovery_only(void)
{
    struct solin_screen_recovery recovery = {0};
    int64_t delay = 0;
    for (unsigned int attempt = 0; attempt < 3; ++attempt) {
        recovery.attempting = true;
        delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_DISPLAY_MISSING, false);
    }
    assert(delay == SOLIN_SCREEN_RECOVERY_WAITING_FOR_DISPLAY);
    for (unsigned int probe = 0; probe < 8; ++probe) {
        recovery.attempting = true;
        delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_DISPLAY_MISSING, false);
        assert(delay == SOLIN_SCREEN_RECOVERY_WAITING_FOR_DISPLAY);
    }

    recovery.attempting = true;
    delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_DISPLAY_MISSING, true);
    assert(delay == SOLIN_SCREEN_RECOVERY_SUSPENDED);

    // When a display returns, one stream is tried with the exhausted budget.
    // Without stable PCM, a failure to start cannot arm more probes.
    recovery.attempting = true;
    delay = solin_screen_recovery_delay_ns(&recovery, SOLIN_SCREEN_CAPTURE_FAILED, false);
    assert(delay == SOLIN_SCREEN_RECOVERY_EXHAUSTED);
}

int main(void)
{
    test_initial_silence_reports_pending_without_retry();
    test_first_audio_near_deadline_does_not_restore_the_budget();
    test_consecutive_recovery_failures_exhaust_budget();
    test_stable_delivery_restores_the_full_budget();
    test_only_pcm_coverage_counts_toward_stability();
    test_wake_restarts_capture_and_sleep_does_not_spend_budget();
    test_wake_can_probe_after_exhaustion();
    test_delivery_timeouts_exhaust_retries_until_late_audio_arrives();
    test_missing_display_after_exhaustion_allows_discovery_only();
    return 0;
}
