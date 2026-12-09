#include <inttypes.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <time.h>

static bool inject_delay;
static atomic_uint_least64_t calls;
static atomic_uint_least64_t total_ns;
static atomic_uint_least64_t over_one_ms;

static uint64_t monotonic_ns(void)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + (uint64_t)now.tv_nsec;
}

int measured_yield(void)
{
    const uint64_t start = monotonic_ns();
    if (inject_delay) {
        const struct timespec delay = {.tv_nsec = 4000000};
        nanosleep(&delay, NULL);
    } else {
        sched_yield();
    }
    const uint64_t elapsed = monotonic_ns() - start;
    atomic_fetch_add_explicit(&total_ns, elapsed, memory_order_relaxed);
    if (elapsed >= UINT64_C(1000000))
        atomic_fetch_add_explicit(&over_one_ms, 1, memory_order_relaxed);
    const uint64_t count = atomic_fetch_add_explicit(&calls, 1, memory_order_relaxed) + 1;
    if (count % 2048 == 0) {
        fprintf(stderr, "progress yields=%" PRIu64 " mean-us=%" PRIu64 " over-1ms=%" PRIu64 "\n",
                count, atomic_load(&total_ns) / (count * 1000), atomic_load(&over_one_ms));
    }
    return 0;
}

#ifndef PROBE_TEST
#define PROBE_TEST "audio_packet_queue_tests.c"
#endif

#define sched_yield measured_yield
#define main run_queue_test
#include PROBE_TEST
#undef main
#undef sched_yield

int main(int argc, char **argv)
{
    (void)argv;
    inject_delay = argc > 1;
    const uint64_t start = monotonic_ns();
    const int result = run_queue_test();
    const uint64_t count = atomic_load(&calls);
    fprintf(stderr, "done ms=%" PRIu64 " yields=%" PRIu64 " mean-us=%" PRIu64 " over-1ms=%" PRIu64 "\n",
            (monotonic_ns() - start) / 1000000, count,
            count ? atomic_load(&total_ns) / (count * 1000) : 0, atomic_load(&over_one_ms));
    return result;
}
