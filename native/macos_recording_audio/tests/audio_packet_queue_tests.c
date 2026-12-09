#include "../audio_packet_queue.h"

#ifdef NDEBUG
#undef NDEBUG
#endif
#include <assert.h>
#include <limits.h>
#include <pthread.h>

enum { concurrent_packets = 50000 };

static void write_packet(struct solin_audio_packet *packet, uint32_t sequence)
{
    packet->timestamp = sequence;
    packet->frames = sequence + 1;
    packet->samples[0] = (uint8_t)sequence;
}

static void check_packet(const struct solin_audio_packet *packet, uint32_t sequence)
{
    assert(packet && packet->timestamp == sequence && packet->frames == sequence + 1);
    assert(packet->samples[0] == (uint8_t)sequence);
}

static void test_capacity_and_wrap(void)
{
    struct solin_audio_packet_queue queue;
    solin_audio_queue_init(&queue);
    assert(!solin_audio_queue_read(&queue));

    // Exercise an index crossing the unsigned wrap point while the queue fills.
    atomic_store(&queue.written, UINT_MAX - 1);
    atomic_store(&queue.read, UINT_MAX - 1);
    for (uint32_t i = 0; i < SOLIN_AUDIO_PACKET_COUNT; ++i) {
        struct solin_audio_packet *packet = solin_audio_queue_write(&queue);
        assert(packet);
        write_packet(packet, i);
        solin_audio_queue_publish(&queue);
    }
    assert(!solin_audio_queue_write(&queue));

    for (uint32_t i = 0; i < SOLIN_AUDIO_PACKET_COUNT; ++i) {
        check_packet(solin_audio_queue_read(&queue), i);
        solin_audio_queue_consume(&queue);
    }
    assert(!solin_audio_queue_read(&queue));
    assert(solin_audio_queue_write(&queue));
}

struct concurrent_delivery {
    struct solin_audio_packet_queue queue;
    pthread_mutex_t mutex;
    pthread_cond_t progress;
};

static void notify_progress(struct concurrent_delivery *delivery)
{
    // The mutex coordinates sleep and notification. Packets still move through
    // the queue's atomic handoff.
    assert(pthread_mutex_lock(&delivery->mutex) == 0);
    assert(pthread_cond_signal(&delivery->progress) == 0);
    assert(pthread_mutex_unlock(&delivery->mutex) == 0);
}

static void *produce_packets(void *data)
{
    struct concurrent_delivery *delivery = data;
    for (uint32_t i = 0; i < concurrent_packets; ++i) {
        struct solin_audio_packet *packet = solin_audio_queue_write(&delivery->queue);
        if (!packet) {
            assert(pthread_mutex_lock(&delivery->mutex) == 0);
            while (!(packet = solin_audio_queue_write(&delivery->queue)))
                assert(pthread_cond_wait(&delivery->progress, &delivery->mutex) == 0);
            assert(pthread_mutex_unlock(&delivery->mutex) == 0);
        }
        write_packet(packet, i);
        solin_audio_queue_publish(&delivery->queue);
        notify_progress(delivery);
    }
    return NULL;
}

static void test_concurrent_delivery(void)
{
    struct concurrent_delivery delivery = {
        .mutex = PTHREAD_MUTEX_INITIALIZER,
        .progress = PTHREAD_COND_INITIALIZER,
    };
    solin_audio_queue_init(&delivery.queue);
    pthread_t writer;
    assert(pthread_create(&writer, NULL, produce_packets, &delivery) == 0);
    for (uint32_t i = 0; i < concurrent_packets; ++i) {
        const struct solin_audio_packet *packet = solin_audio_queue_read(&delivery.queue);
        if (!packet) {
            assert(pthread_mutex_lock(&delivery.mutex) == 0);
            while (!(packet = solin_audio_queue_read(&delivery.queue)))
                assert(pthread_cond_wait(&delivery.progress, &delivery.mutex) == 0);
            assert(pthread_mutex_unlock(&delivery.mutex) == 0);
        }
        check_packet(packet, i);
        solin_audio_queue_consume(&delivery.queue);
        notify_progress(&delivery);
    }
    assert(pthread_join(writer, NULL) == 0);
    assert(!solin_audio_queue_read(&delivery.queue));
    assert(pthread_cond_destroy(&delivery.progress) == 0);
    assert(pthread_mutex_destroy(&delivery.mutex) == 0);
}

int main(void)
{
    test_capacity_and_wrap();
    test_concurrent_delivery();
    return 0;
}
