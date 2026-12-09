#import <Foundation/Foundation.h>
#import <CoreAudio/AudioHardware.h>
#import <CoreAudio/AudioHardwareTapping.h>
#import <CoreAudio/CATapDescription.h>
#import <dispatch/dispatch.h>

#include <math.h>
#include <stdatomic.h>
#include <string.h>

#include "tap_delivery.h"

static NSString *const aggregate_uid_prefix = @"org.solin.scenes.recording.tap.";
static const unsigned int max_retries = 3;

static const AudioObjectPropertyAddress service_restarted_property = {
    kAudioHardwarePropertyServiceRestarted, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
};
static const AudioObjectPropertyAddress devices_property = {
    kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
};
static const AudioObjectPropertyAddress default_output_property = {
    kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
};
static const AudioObjectPropertyAddress sample_rate_property = {
    kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
};
static const AudioObjectPropertyAddress streams_property = {
    kAudioDevicePropertyStreams, kAudioObjectPropertyScopeOutput, kAudioObjectPropertyElementMain,
};
static const AudioObjectPropertyAddress device_alive_property = {
    kAudioDevicePropertyDeviceIsAlive, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
};
static const AudioObjectPropertyAddress virtual_format_property = {
    kAudioStreamPropertyVirtualFormat, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
};

static NSData *hardware_device_list(void)
{
    UInt32 size = 0;
    if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &devices_property, 0, NULL, &size) != noErr)
        return nil;
    NSMutableData *buffer = [NSMutableData dataWithLength:size];
    if (size && AudioObjectGetPropertyData(kAudioObjectSystemObject, &devices_property, 0, NULL, &size,
                                           buffer.mutableBytes) != noErr)
        return nil;
    buffer.length = size;
    return buffer;
}

static NSString *copy_string_property(AudioObjectID object, AudioObjectPropertySelector selector)
{
    const AudioObjectPropertyAddress address = {
        selector, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
    };
    CFStringRef value = NULL;
    UInt32 size = sizeof(value);
    if (AudioObjectGetPropertyData(object, &address, 0, NULL, &size, &value) != noErr)
        return nil;
    return CFBridgingRelease(value);
}

static AudioObjectID resolve_output_device(NSString *uid)
{
    AudioObjectID device = kAudioObjectUnknown;
    UInt32 size = sizeof(device);
    OSStatus status;
    if (uid == nil) {
        status = AudioObjectGetPropertyData(kAudioObjectSystemObject, &default_output_property, 0, NULL, &size,
                                            &device);
    } else {
        const AudioObjectPropertyAddress address = {
            kAudioHardwarePropertyTranslateUIDToDevice, kAudioObjectPropertyScopeGlobal,
            kAudioObjectPropertyElementMain,
        };
        CFStringRef qualifier = (__bridge CFStringRef)uid;
        status = AudioObjectGetPropertyData(kAudioObjectSystemObject, &address, sizeof(qualifier), &qualifier,
                                            &size, &device);
    }
    return status == noErr && size == sizeof(device) ? device : kAudioObjectUnknown;
}

static AudioStreamID single_output_stream(AudioObjectID device)
{
    // A device tap targets one stream. Only expose outputs we can capture in full.
    UInt32 size = 0;
    AudioStreamID stream = kAudioObjectUnknown;
    if (device == kAudioObjectUnknown ||
        AudioObjectGetPropertyDataSize(device, &streams_property, 0, NULL, &size) != noErr ||
        size != sizeof(stream) ||
        AudioObjectGetPropertyData(device, &streams_property, 0, NULL, &size, &stream) != noErr ||
        size != sizeof(stream))
        return kAudioObjectUnknown;
    return stream;
}

static bool supports_output_stream(AudioStreamID stream)
{
    AudioStreamBasicDescription format = {0};
    UInt32 size = sizeof(format);
    return stream != kAudioObjectUnknown &&
           AudioObjectGetPropertyData(stream, &virtual_format_property, 0, NULL, &size, &format) == noErr &&
           size == sizeof(format) &&
           (format.mChannelsPerFrame == 1 || format.mChannelsPerFrame == 2);
}

void solin_coreaudio_add_devices(obs_property_t *devices)
{
    @autoreleasepool {
        NSData *buffer = hardware_device_list();
        const AudioObjectID *objects = buffer.bytes;
        const AudioObjectPropertyAddress hidden_property = {
            kAudioDevicePropertyIsHidden, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
        };
        for (size_t index = 0; index < buffer.length / sizeof(*objects); index++) {
            AudioObjectID device = objects[index];
            if (!supports_output_stream(single_output_stream(device)))
                continue;

            UInt32 hidden = 0;
            UInt32 hidden_size = sizeof(hidden);
            if (AudioObjectGetPropertyData(device, &hidden_property, 0, NULL, &hidden_size, &hidden) == noErr &&
                hidden != 0)
                continue;

            NSString *uid = copy_string_property(device, kAudioDevicePropertyDeviceUID);
            NSString *name = copy_string_property(device, kAudioObjectPropertyName);
            if (uid.length && name.length && ![uid hasPrefix:aggregate_uid_prefix])
                obs_property_list_add_string(devices, name.UTF8String, uid.UTF8String);
        }
    }
}

static enum audio_format tap_audio_format(const AudioStreamBasicDescription *format)
{
    if (format->mFormatID != kAudioFormatLinearPCM || (format->mFormatFlags & kAudioFormatFlagIsBigEndian))
        return AUDIO_FORMAT_UNKNOWN;

    bool planar = (format->mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0;
    if ((format->mFormatFlags & kAudioFormatFlagIsFloat) && format->mBitsPerChannel == 32)
        return planar ? AUDIO_FORMAT_FLOAT_PLANAR : AUDIO_FORMAT_FLOAT;
    if (!(format->mFormatFlags & kAudioFormatFlagIsSignedInteger))
        return AUDIO_FORMAT_UNKNOWN;
    if (format->mBitsPerChannel == 16)
        return planar ? AUDIO_FORMAT_16BIT_PLANAR : AUDIO_FORMAT_16BIT;
    if (format->mBitsPerChannel == 32)
        return planar ? AUDIO_FORMAT_32BIT_PLANAR : AUDIO_FORMAT_32BIT;
    return AUDIO_FORMAT_UNKNOWN;
}

static OSStatus capture_error(const char *operation, OSStatus status)
{
    blog(LOG_WARNING, "Solin system audio: %s failed (%d)", operation, (int)status);
    return status;
}

struct property_listener {
    AudioObjectID object;
    const AudioObjectPropertyAddress *property;
    bool installed;
};

static bool install_listeners(struct property_listener *listeners, size_t count, dispatch_queue_t queue,
                              AudioObjectPropertyListenerBlock block)
{
    bool ready = true;
    for (size_t index = 0; index < count; ++index) {
        struct property_listener *listener = &listeners[index];
        if (listener->object == kAudioObjectUnknown || listener->installed)
            continue;
        OSStatus status = AudioObjectAddPropertyListenerBlock(listener->object, listener->property, queue, block);
        listener->installed = status == noErr;
        if (!listener->installed) {
            blog(LOG_WARNING, "Solin system audio: watching property %u on object %u failed (%d)",
                 (unsigned int)listener->property->mSelector, (unsigned int)listener->object, (int)status);
            ready = false;
        }
    }
    return ready;
}

static void remove_listeners(struct property_listener *listeners, size_t count, dispatch_queue_t queue,
                             AudioObjectPropertyListenerBlock block)
{
    for (size_t index = 0; index < count; ++index) {
        struct property_listener *listener = &listeners[index];
        if (listener->installed) {
            OSStatus status = AudioObjectRemovePropertyListenerBlock(listener->object, listener->property, queue, block);
            if (status != noErr && status != kAudioHardwareBadObjectError && status != kAudioHardwareBadDeviceError)
                capture_error("removing the output property listener", status);
            listener->installed = false;
        }
    }
}

static bool object_retired(OSStatus status, const char *operation)
{
    if (status == noErr || status == kAudioHardwareBadObjectError || status == kAudioHardwareBadDeviceError)
        return true;
    capture_error(operation, status);
    return false;
}

API_AVAILABLE(macos(14.2))
@interface SolinCoreAudioTap : NSObject {
    SolinObsAudioSink *_sink;
    SolinTapDelivery *_delivery;
    NSString *_requestedUID;
    dispatch_queue_t _controlQueue;
    AudioObjectPropertyListenerBlock _routeChanged;
    AudioObjectPropertyListenerBlock _deviceChanged;
    struct property_listener _routeListeners[3];
    struct property_listener _deviceListeners[4];
    NSDictionary<NSNumber *, NSString *> *_deviceList;
    NSUInteger _routeListenerGeneration;
    NSUInteger _listenerGeneration;
    NSUInteger _retryGeneration;
    unsigned int _retryCount;
    // The watched route can exist without an active tap.
    AudioObjectID _outputDevice;
    AudioStreamID _outputStream;
    AudioObjectID _tap;
    AudioObjectID _aggregate;
    AudioDeviceIOProcID _ioProc;
    bool _started;
    bool _permissionDenied;
    atomic_bool _closed;
    _Atomic(const char *) _error;
}
- (instancetype)initWithSource:(obs_source_t *)source uid:(NSString *)uid;
- (void)start;
- (const char *)error;
- (void)stop;
@end

@implementation SolinCoreAudioTap
- (instancetype)initWithSource:(obs_source_t *)source uid:(NSString *)uid
{
    self = [super init];
    if (self) {
        _sink = [[SolinObsAudioSink alloc] initWithSource:source];
        _requestedUID = [uid copy];
        _routeListeners[0] = (struct property_listener){kAudioObjectSystemObject, &service_restarted_property, false};
        _routeListeners[1] = (struct property_listener){kAudioObjectSystemObject, &devices_property, false};
        if (!_requestedUID)
            _routeListeners[2] = (struct property_listener){kAudioObjectSystemObject, &default_output_property, false};
        dispatch_queue_attr_t attributes = dispatch_queue_attr_make_with_autorelease_frequency(
            DISPATCH_QUEUE_SERIAL, DISPATCH_AUTORELEASE_FREQUENCY_WORK_ITEM);
        _controlQueue = dispatch_queue_create("com.solin.scenes.coreaudio-tap", attributes);
        atomic_init(&_closed, false);
        atomic_init(&_error, SOLIN_CAPTURE_PENDING);
    }
    return self;
}

- (BOOL)stopDevices
{
    [_delivery close];
    _delivery = nil;
    if (_started) {
        OSStatus status = AudioDeviceStop(_aggregate, _ioProc);
        if (status == kAudioHardwareNotRunningError || object_retired(status, "stopping the recording device"))
            _started = false;
    }
    if (_ioProc) {
        if (!object_retired(AudioDeviceDestroyIOProcID(_aggregate, _ioProc), "removing the recording callback"))
            return NO;
        _ioProc = NULL;
        _started = false;
    }
    if (_aggregate != kAudioObjectUnknown) {
        if (!object_retired(AudioHardwareDestroyAggregateDevice(_aggregate), "destroying the recording device"))
            return NO;
        _aggregate = kAudioObjectUnknown;
    }
    if (_tap != kAudioObjectUnknown) {
        if (!object_retired(AudioHardwareDestroyProcessTap(_tap), "destroying the output tap"))
            return NO;
        _tap = kAudioObjectUnknown;
    }
    return YES;
}

- (void)finishStoppingWithRetries:(unsigned int)retries
{
    if ([self stopDevices] || retries == 0)
        return;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 250 * NSEC_PER_MSEC), _controlQueue, ^{
        [self finishStoppingWithRetries:retries - 1];
    });
}

- (OSStatus)startDevice
{
    if (!supports_output_stream(_outputStream))
        return kAudioHardwareBadDeviceError;
    UInt32 alive = 0;
    UInt32 aliveSize = sizeof(alive);
    if (AudioObjectGetPropertyData(_outputDevice, &device_alive_property, 0, NULL, &aliveSize, &alive) != noErr ||
        !alive)
        return kAudioHardwareBadDeviceError;
    NSString *uid = copy_string_property(_outputDevice, kAudioDevicePropertyDeviceUID);
    if (!uid.length || (_requestedUID && ![uid isEqualToString:_requestedUID]))
        return kAudioHardwareBadDeviceError;

    // Load the class lazily on the Core Audio path. An empty exclusion list
    // captures every process, including Solin, on the selected device stream.
    Class tapClass = NSClassFromString(@"CATapDescription");
    CATapDescription *description = [[tapClass alloc] init];
    if (!description)
        return capture_error("loading the output tap class", kAudioHardwareUnsupportedOperationError);
    description.processes = @[];
    description.exclusive = YES;
    description.mixdown = NO;
    description.deviceUID = uid;
    description.stream = @0;
    description.name = @"Solin Scenes";
    description.privateTap = YES;
    description.muteBehavior = CATapUnmuted;

    OSStatus status = AudioHardwareCreateProcessTap(description, &_tap);
    if (status != noErr)
        return capture_error("creating the output tap", status);

    const AudioObjectPropertyAddress format_property = {
        kAudioTapPropertyFormat, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain,
    };
    AudioStreamBasicDescription format = {0};
    UInt32 size = sizeof(format);
    status = AudioObjectGetPropertyData(_tap, &format_property, 0, NULL, &size, &format);
    if (status != noErr)
        return capture_error("reading the output tap format", status);

    enum audio_format audioFormat = tap_audio_format(&format);
    UInt32 planeChannels = is_audio_planar(audioFormat) ? 1 : format.mChannelsPerFrame;
    if (size != sizeof(format) || audioFormat == AUDIO_FORMAT_UNKNOWN ||
        !isfinite(format.mSampleRate) || format.mSampleRate < 1 ||
        format.mSampleRate > UINT32_MAX ||
        (format.mChannelsPerFrame != 1 && format.mChannelsPerFrame != 2) ||
        format.mBytesPerFrame != get_audio_bytes_per_channel(audioFormat) * planeChannels)
        return capture_error("validating the output tap format", kAudioDeviceUnsupportedFormatError);

    NSString *tapUID = copy_string_property(_tap, kAudioTapPropertyUID);
    if (!tapUID.length)
        return capture_error("reading the output tap UID", kAudioHardwareBadObjectError);
    NSDictionary *deviceConfiguration = @{
        @(kAudioAggregateDeviceNameKey): @"Solin Scenes",
        @(kAudioAggregateDeviceUIDKey): [aggregate_uid_prefix stringByAppendingString:NSUUID.UUID.UUIDString],
        @(kAudioAggregateDeviceIsPrivateKey): @YES,
        @(kAudioAggregateDeviceTapListKey): @[@{@(kAudioSubTapUIDKey): tapUID}],
    };
    status = AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)deviceConfiguration, &_aggregate);
    if (status != noErr)
        return capture_error("creating the recording device", status);

    struct obs_source_audio audio = {
        .speakers = format.mChannelsPerFrame == 1 ? SPEAKERS_MONO : SPEAKERS_STEREO,
        .format = audioFormat,
        .samples_per_sec = (uint32_t)format.mSampleRate,
    };
    SolinTapDelivery *delivery = [[SolinTapDelivery alloc] initWithSink:_sink format:audio];
    if (!delivery)
        return capture_error("allocating the output delivery queue", kAudioHardwareUnspecifiedError);
    _delivery = delivery;
    status = AudioDeviceCreateIOProcIDWithBlock(&_ioProc, _aggregate, NULL, ^(
        const AudioTimeStamp *now, const AudioBufferList *input, const AudioTimeStamp *inputTime,
        AudioBufferList *output, const AudioTimeStamp *outputTime
    ) CA_REALTIME_API {
        (void)now;
        (void)output;
        (void)outputTime;
        [delivery enqueue:input time:inputTime];
    });
    if (atomic_load_explicit(&_closed, memory_order_acquire))
        return kAudioHardwareNotRunningError;
    if (status != noErr)
        return capture_error("setting the recording callback", status);
    status = AudioDeviceStart(_aggregate, _ioProc);
    if (status != noErr)
        return capture_error("starting the recording device", status);
    _started = true;
    return noErr;
}

- (void)activateDevice
{
    if (atomic_load_explicit(&_closed, memory_order_acquire))
        return;
    OSStatus status = [self startDevice];
    if (atomic_load_explicit(&_closed, memory_order_acquire))
        return; // The stop request already queued teardown.
    if (status == kAudioDevicePermissionsError) {
        _permissionDenied = true;
        [self removeRouteListeners];
        [self removeDeviceListeners];
        atomic_store_explicit(&_error, SOLIN_CAPTURE_PERMISSION_DENIED, memory_order_release);
        [self finishStoppingWithRetries:max_retries];
    } else if (status != noErr) {
        atomic_store_explicit(&_error, SOLIN_CAPTURE_DEVICE_RECOVERING, memory_order_release);
        [self stopDevices];
        [self scheduleRouteRetry];
    } else {
        atomic_store_explicit(&_error, NULL, memory_order_release);
    }
}

- (void)scheduleRouteRetry
{
    if (_retryCount >= max_retries) {
        for (size_t index = 0; index < sizeof(_routeListeners) / sizeof(*_routeListeners); ++index) {
            if (_routeListeners[index].installed)
                return;
        }
        for (size_t index = 0; index < sizeof(_deviceListeners) / sizeof(*_deviceListeners); ++index) {
            if (_deviceListeners[index].installed)
                return;
        }
        atomic_store_explicit(&_error, SOLIN_CAPTURE_DEVICE_UNAVAILABLE, memory_order_release);
        return;
    }
    // The topology notification can arrive before the returning device is ready.
    int64_t delay = (250 * NSEC_PER_MSEC) << _retryCount++;
    NSUInteger generation = _retryGeneration;
    __weak SolinCoreAudioTap *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, delay), _controlQueue, ^{
        SolinCoreAudioTap *target = weakSelf;
        if (target && target->_retryGeneration == generation)
            [target followRoute:NO];
    });
}

- (void)routeEvent:(BOOL)configurationChanged
{
    ++_retryGeneration;
    _retryCount = 0;
    [self followRoute:configurationChanged];
}

- (void)removeDeviceListeners
{
    if (!_deviceChanged)
        return;
    ++_listenerGeneration;
    remove_listeners(_deviceListeners, sizeof(_deviceListeners) / sizeof(*_deviceListeners),
                     _controlQueue, _deviceChanged);
    _deviceChanged = nil;
}

- (BOOL)watchOutputDevice
{
    if (_outputDevice == kAudioObjectUnknown)
        return YES;
    if (!_deviceChanged) {
        _deviceListeners[0] = (struct property_listener){_outputDevice, &sample_rate_property, false};
        _deviceListeners[1] = (struct property_listener){_outputDevice, &streams_property, false};
        _deviceListeners[2] = (struct property_listener){_outputDevice, &device_alive_property, false};
        _deviceListeners[3] = (struct property_listener){_outputStream, &virtual_format_property, false};
        __weak SolinCoreAudioTap *weakSelf = self;
        NSUInteger generation = _listenerGeneration;
        _deviceChanged = ^(UInt32 count, const AudioObjectPropertyAddress *addresses) {
            SolinCoreAudioTap *target = weakSelf;
            if (!target || target->_listenerGeneration != generation)
                return;
            for (UInt32 index = 0; index < count; ++index) {
                if (addresses[index].mSelector == kAudioDevicePropertyStreams) {
                    // HAL can replace a stream while reusing its numeric address.
                    [target removeDeviceListeners];
                    break;
                }
            }
            [target routeEvent:YES];
        };
    }
    return install_listeners(_deviceListeners, sizeof(_deviceListeners) / sizeof(*_deviceListeners),
                             _controlQueue, _deviceChanged);
}

- (BOOL)refreshDeviceList
{
    // A failed start can create and destroy a private aggregate. Ignore the
    // resulting device-list notifications when the external topology is unchanged.
    NSData *buffer = hardware_device_list();
    if (!buffer)
        return NO;
    const AudioObjectID *objects = buffer.bytes;
    NSMutableDictionary<NSNumber *, NSString *> *devices =
        [NSMutableDictionary dictionaryWithCapacity:buffer.length / sizeof(*objects)];
    for (size_t index = 0; index < buffer.length / sizeof(*objects); index++) {
        AudioObjectID device = objects[index];
        NSString *uid = copy_string_property(device, kAudioDevicePropertyDeviceUID);
        if (uid.length && ![uid hasPrefix:aggregate_uid_prefix])
            devices[@(device)] = uid;
    }
    if ([_deviceList isEqualToDictionary:devices])
        return NO;
    _deviceList = devices;
    return YES;
}

- (void)removeRouteListeners
{
    if (!_routeChanged)
        return;
    ++_routeListenerGeneration;
    remove_listeners(_routeListeners, sizeof(_routeListeners) / sizeof(*_routeListeners),
                     _controlQueue, _routeChanged);
    _routeChanged = nil;
}

- (void)recoverAfterServiceRestart
{
    atomic_store_explicit(&_error, SOLIN_CAPTURE_DEVICE_RECOVERING, memory_order_release);
    [_delivery close];
    _delivery = nil;
    [self removeRouteListeners];

    // The restarted HAL may reuse object IDs. Discard the old handles and
    // device subscriptions without issuing calls against those IDs.
    ++_listenerGeneration;
    _deviceChanged = nil;
    memset(_deviceListeners, 0, sizeof(_deviceListeners));
    _deviceList = nil;
    _outputDevice = kAudioObjectUnknown;
    _outputStream = kAudioObjectUnknown;
    _tap = kAudioObjectUnknown;
    _aggregate = kAudioObjectUnknown;
    _ioProc = NULL;
    _started = false;
    [self routeEvent:YES];
}

- (BOOL)watchRoutes
{
    if (!_routeChanged) {
        __weak SolinCoreAudioTap *weakSelf = self;
        NSUInteger generation = _routeListenerGeneration;
        _routeChanged = ^(UInt32 count, const AudioObjectPropertyAddress *addresses) {
            SolinCoreAudioTap *target = weakSelf;
            if (!target || target->_routeListenerGeneration != generation)
                return;
            BOOL defaultChanged = NO;
            for (UInt32 index = 0; index < count; ++index) {
                if (addresses[index].mSelector == kAudioHardwarePropertyServiceRestarted) {
                    [target recoverAfterServiceRestart];
                    return;
                }
                if (addresses[index].mSelector == kAudioHardwarePropertyDefaultOutputDevice)
                    defaultChanged = YES;
            }
            if (!atomic_load_explicit(&target->_closed, memory_order_acquire) &&
                ([target refreshDeviceList] || defaultChanged))
                [target routeEvent:NO];
        };
    }
    return install_listeners(_routeListeners, sizeof(_routeListeners) / sizeof(*_routeListeners),
                             _controlQueue, _routeChanged);
}

- (void)followRoute:(BOOL)configurationChanged
{
    if (_permissionDenied || atomic_load_explicit(&_closed, memory_order_acquire))
        return;
    BOOL watchingRoutes = [self watchRoutes];
    if (!_deviceList)
        [self refreshDeviceList];
    AudioObjectID device = resolve_output_device(_requestedUID);
    AudioStreamID stream = single_output_stream(device);
    if (device != _outputDevice || stream != _outputStream) {
        [self removeDeviceListeners];
        _outputDevice = device;
        _outputStream = stream;
    } else if (_started && _delivery && !configurationChanged) {
        return;
    }

    BOOL watchingDevice = [self watchOutputDevice];
    if (atomic_load_explicit(&_error, memory_order_acquire) == NULL)
        atomic_store_explicit(&_error, SOLIN_CAPTURE_DEVICE_RECOVERING, memory_order_release);
    // Catch a stream-list change between resolving the stream and subscribing.
    if (![self stopDevices] || !watchingRoutes || !watchingDevice || single_output_stream(device) != stream) {
        atomic_store_explicit(&_error, SOLIN_CAPTURE_DEVICE_RECOVERING, memory_order_release);
        [self scheduleRouteRetry];
        return;
    }
    [self activateDevice];
}

- (void)start
{
    dispatch_semaphore_t firstAttempt = dispatch_semaphore_create(0);
    // The HAL can synchronously wait for the privacy prompt while installing the
    // IOProc. Limit the recording command's wait and keep the tap when the user
    // answers later, so audio can join the current recording.
    dispatch_async(_controlQueue, ^{
        [self followRoute:NO];
        dispatch_semaphore_signal(firstAttempt);
    });
    dispatch_semaphore_wait(firstAttempt, dispatch_time(DISPATCH_TIME_NOW, 500 * NSEC_PER_MSEC));
}

- (const char *)error
{
    return atomic_load_explicit(&_error, memory_order_acquire);
}

- (void)stop
{
    // The sink drains OBS submissions immediately. HAL teardown can wait for
    // its own pending authorization without holding the OBS source alive.
    atomic_store_explicit(&_closed, true, memory_order_release);
    [_sink close];
    dispatch_async(_controlQueue, ^{
        [self removeRouteListeners];
        [self removeDeviceListeners];
        [self finishStoppingWithRetries:max_retries];
    });
}
@end

void *solin_coreaudio_start(obs_source_t *source, const char *device_uid, const char **error)
{
    @autoreleasepool {
        NSString *uid = nil;
        if (strcmp(device_uid, "default") != 0) {
            uid = [NSString stringWithUTF8String:device_uid];
            if (!uid.length) {
                *error = SOLIN_CAPTURE_DEVICE_UNAVAILABLE;
                return NULL;
            }
        }
        SolinCoreAudioTap *capture = [[SolinCoreAudioTap alloc] initWithSource:source uid:uid];
        [capture start];
        return (__bridge_retained void *)capture;
    }
}

const char *solin_coreaudio_error(void *capture)
{
    return [(__bridge SolinCoreAudioTap *)capture error];
}

void solin_coreaudio_stop(void *capture)
{
    @autoreleasepool {
        SolinCoreAudioTap *tap = (__bridge_transfer SolinCoreAudioTap *)capture;
        [tap stop];
    }
}
