#pragma once

#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>

enum {
    SOLIN_AUDIO_PACKET_COUNT = 8,
    SOLIN_AUDIO_PACKET_BYTES = 32768,
};

_Static_assert(ATOMIC_INT_LOCK_FREE == 2 && ATOMIC_BOOL_LOCK_FREE == 2,
               "HAL delivery requires lock-free atomics");
_Static_assert((SOLIN_AUDIO_PACKET_COUNT & (SOLIN_AUDIO_PACKET_COUNT - 1)) == 0,
               "the queue capacity must divide the unsigned position range");

struct solin_audio_packet {
    uint64_t timestamp;
    uint32_t frames;
    _Alignas(float) uint8_t samples[SOLIN_AUDIO_PACKET_BYTES];
};

// One HAL producer and one delivery consumer. Each advances only its own
// position, publishing packet writes and reads with release/acquire ordering.
struct solin_audio_packet_queue {
    atomic_uint written;
    atomic_uint read;
    struct solin_audio_packet packets[SOLIN_AUDIO_PACKET_COUNT];
};

static inline void solin_audio_queue_init(struct solin_audio_packet_queue *queue)
{
    atomic_init(&queue->written, 0);
    atomic_init(&queue->read, 0);
}

static inline struct solin_audio_packet *solin_audio_queue_write(struct solin_audio_packet_queue *queue)
{
    unsigned int written = atomic_load_explicit(&queue->written, memory_order_relaxed);
    unsigned int read = atomic_load_explicit(&queue->read, memory_order_acquire);
    return written - read < SOLIN_AUDIO_PACKET_COUNT ? &queue->packets[written % SOLIN_AUDIO_PACKET_COUNT] : NULL;
}

static inline void solin_audio_queue_publish(struct solin_audio_packet_queue *queue)
{
    unsigned int written = atomic_load_explicit(&queue->written, memory_order_relaxed);
    atomic_store_explicit(&queue->written, written + 1, memory_order_release);
}

static inline const struct solin_audio_packet *solin_audio_queue_read(struct solin_audio_packet_queue *queue)
{
    unsigned int read = atomic_load_explicit(&queue->read, memory_order_relaxed);
    unsigned int written = atomic_load_explicit(&queue->written, memory_order_acquire);
    return read == written ? NULL : &queue->packets[read % SOLIN_AUDIO_PACKET_COUNT];
}

static inline void solin_audio_queue_consume(struct solin_audio_packet_queue *queue)
{
    unsigned int read = atomic_load_explicit(&queue->read, memory_order_relaxed);
    atomic_store_explicit(&queue->read, read + 1, memory_order_release);
}
