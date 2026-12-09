#include "../audio_packet_queue.h"

#ifdef NDEBUG
#undef NDEBUG
#endif
#include <assert.h>
#include <limits.h>
#include <pthread.h>
#include <sched.h>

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

static void *produce_packets(void *data)
{
    struct solin_audio_packet_queue *queue = data;
    for (uint32_t i = 0; i < concurrent_packets; ++i) {
        struct solin_audio_packet *packet;
        while (!(packet = solin_audio_queue_write(queue)))
            sched_yield();
        write_packet(packet, i);
        solin_audio_queue_publish(queue);
    }
    return NULL;
}

static void test_concurrent_delivery(void)
{
    struct solin_audio_packet_queue queue;
    solin_audio_queue_init(&queue);
    pthread_t writer;
    assert(pthread_create(&writer, NULL, produce_packets, &queue) == 0);
    for (uint32_t i = 0; i < concurrent_packets; ++i) {
        const struct solin_audio_packet *packet;
        while (!(packet = solin_audio_queue_read(&queue)))
            sched_yield();
        check_packet(packet, i);
        solin_audio_queue_consume(&queue);
    }
    assert(pthread_join(writer, NULL) == 0);
    assert(!solin_audio_queue_read(&queue));
}

int main(void)
{
    test_capacity_and_wrap();
    test_concurrent_delivery();
    return 0;
}
