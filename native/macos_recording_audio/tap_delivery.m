#include "tap_delivery.h"

#include <CoreAudio/HostTime.h>
#include <dispatch/dispatch.h>
#include <string.h>

#include "audio_packet_queue.h"

@implementation SolinTapDelivery {
    SolinObsAudioSink *_sink;
    struct obs_source_audio _format;
    struct solin_audio_packet_queue _packets;
    dispatch_queue_t _queue;
    dispatch_source_t _ready;
    size_t _planeFrameBytes;
    UInt32 _packetFrames;
    UInt32 _planes;
    UInt32 _planeChannels;
    atomic_bool _closed;
    atomic_bool _overflow;
    bool _loggedOverflow;
}

- (instancetype)initWithSink:(SolinObsAudioSink *)sink format:(struct obs_source_audio)format
{
    self = [super init];
    if (self) {
        _sink = sink;
        _format = format;
        UInt32 channels = get_audio_channels(format.speakers);
        bool planar = is_audio_planar(format.format);
        _planes = planar ? channels : 1;
        _planeChannels = planar ? 1 : channels;
        _planeFrameBytes = get_audio_bytes_per_channel(format.format) * _planeChannels;
        size_t frameBytes = _planes * _planeFrameBytes;
        if (!frameBytes || frameBytes > SOLIN_AUDIO_PACKET_BYTES || !format.samples_per_sec)
            return nil;
        _packetFrames = SOLIN_AUDIO_PACKET_BYTES / frameBytes;
        solin_audio_queue_init(&_packets);
        atomic_init(&_closed, false);
        atomic_init(&_overflow, false);
        _queue = dispatch_queue_create("org.solin.scenes.tap-delivery", DISPATCH_QUEUE_SERIAL);
        _ready = dispatch_source_create(DISPATCH_SOURCE_TYPE_DATA_ADD, 0, 0, _queue);
        if (!_ready)
            return nil;
        __weak SolinTapDelivery *weakSelf = self;
        dispatch_source_set_event_handler(_ready, ^{ [weakSelf drain]; });
        dispatch_activate(_ready);
    }
    return self;
}

- (void)enqueue:(const AudioBufferList *)input time:(const AudioTimeStamp *)time
{
    if (atomic_load_explicit(&_closed, memory_order_acquire) || !input || input->mNumberBuffers != _planes)
        return;

    const UInt32 planeBytes = input->mBuffers[0].mDataByteSize;
    if (planeBytes == 0 || planeBytes % _planeFrameBytes != 0)
        return;
    for (UInt32 index = 0; index < _planes; ++index) {
        const AudioBuffer *buffer = &input->mBuffers[index];
        if (buffer->mNumberChannels != _planeChannels || buffer->mDataByteSize != planeBytes || !buffer->mData)
            return;
    }

    const UInt32 frames = planeBytes / _planeFrameBytes;
    const uint64_t rate = _format.samples_per_sec;
    uint64_t timestamp;
    if (time && (time->mFlags & kAudioTimeStampHostTimeValid)) {
        timestamp = AudioConvertHostTimeToNanos(time->mHostTime);
    } else {
        const uint64_t now = AudioConvertHostTimeToNanos(AudioGetCurrentHostTime());
        const uint64_t duration = (uint64_t)frames * NSEC_PER_SEC / rate;
        timestamp = now > duration ? now - duration : 0;
    }

    // Split large HAL buffers without allocating. A slow consumer costs samples
    // instead of blocking or growing the real-time workload on this thread.
    UInt32 offset = 0;
    for (unsigned int i = 0; i < SOLIN_AUDIO_PACKET_COUNT && offset < frames; ++i) {
        struct solin_audio_packet *packet = solin_audio_queue_write(&_packets);
        if (!packet)
            break;
        UInt32 remaining = frames - offset;
        packet->frames = remaining < _packetFrames ? remaining : _packetFrames;
        packet->timestamp = timestamp + (uint64_t)offset * NSEC_PER_SEC / rate;
        size_t bytes = packet->frames * _planeFrameBytes;
        for (UInt32 plane = 0; plane < _planes; ++plane) {
            const uint8_t *samples = input->mBuffers[plane].mData;
            memcpy(packet->samples + plane * bytes, samples + offset * _planeFrameBytes, bytes);
        }
        offset += packet->frames;
        solin_audio_queue_publish(&_packets);
    }
    if (offset < frames)
        atomic_store_explicit(&_overflow, true, memory_order_relaxed);
    dispatch_source_merge_data(_ready, 1);
}

- (void)drain
{
    while (!atomic_load_explicit(&_closed, memory_order_acquire)) {
        const struct solin_audio_packet *packet = solin_audio_queue_read(&_packets);
        if (!packet)
            break;
        struct obs_source_audio audio = _format;
        audio.frames = packet->frames;
        audio.timestamp = packet->timestamp;
        for (UInt32 plane = 0; plane < _planes; ++plane)
            audio.data[plane] = packet->samples + plane * packet->frames * _planeFrameBytes;
        [_sink submit:&audio];
        solin_audio_queue_consume(&_packets);
    }
    if (!_loggedOverflow && atomic_load_explicit(&_overflow, memory_order_relaxed)) {
        _loggedOverflow = true;
        blog(LOG_WARNING, "Solin system audio: dropped samples while the tap delivery queue was full");
    }
}

- (void)close
{
    atomic_store_explicit(&_closed, true, memory_order_release);
    dispatch_source_cancel(_ready);
    dispatch_sync(_queue, ^{});
}
@end
