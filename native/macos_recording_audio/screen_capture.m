#include "recording_audio.h"
#include "screen_recovery.h"

#include <CoreGraphics/CoreGraphics.h>
#include <CoreMedia/CoreMedia.h>
#include <IOKit/IOMessage.h>
#include <IOKit/pwr_mgt/IOPMLib.h>
#include <ScreenCaptureKit/ScreenCaptureKit.h>
#include <stdatomic.h>

static const int64_t start_timeout_ns = 2 * NSEC_PER_SEC;
static const int64_t first_audio_timeout_ns = 5 * NSEC_PER_SEC;
static const int64_t stability_timeout_ns = 3 * NSEC_PER_SEC;
static const int64_t display_probe_interval_ns = 4 * NSEC_PER_SEC;
static atomic_bool permission_request_pending;

static const char *privacy_error(NSError *error)
{
    if (![error.domain isEqualToString:SCStreamErrorDomain])
        return NULL;
    if (error.code == SCStreamErrorUserStopped)
        return SOLIN_CAPTURE_USER_STOPPED;
    if (error.code == SCStreamErrorUserDeclined || error.code == SCStreamErrorMissingEntitlements)
        return SOLIN_CAPTURE_PERMISSION_DENIED;
    return NULL;
}

static void request_permission(void)
{
    if (atomic_exchange(&permission_request_pending, true))
        return;
    // The sidecar must finish its command even while the system asks for access.
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        CGRequestScreenCaptureAccess();
        atomic_store(&permission_request_pending, false);
    });
}

static struct solin_screen_audio_packet output_audio(SolinObsAudioSink *sink, CMSampleBufferRef sample)
{
    const struct solin_screen_audio_packet empty = {0};
    if (!CMSampleBufferIsValid(sample) || !CMSampleBufferDataIsReady(sample))
        return empty;
    CMFormatDescriptionRef description = CMSampleBufferGetFormatDescription(sample);
    const AudioStreamBasicDescription *format =
        description ? CMAudioFormatDescriptionGetStreamBasicDescription(description) : NULL;
    CMItemCount frames = CMSampleBufferGetNumSamples(sample);
    if (!format || format->mFormatID != kAudioFormatLinearPCM ||
        !(format->mFormatFlags & kAudioFormatFlagIsFloat) ||
        (format->mFormatFlags & kAudioFormatFlagIsBigEndian) ||
        format->mBitsPerChannel != 32 ||
        !(format->mSampleRate >= 1 && format->mSampleRate <= UINT32_MAX) ||
        format->mChannelsPerFrame < 1 || format->mChannelsPerFrame > 2 ||
        frames <= 0 || frames > UINT32_MAX)
        return empty;

    CMTime pts = CMSampleBufferGetOutputPresentationTimeStamp(sample);
    if (!CMTIME_IS_NUMERIC(pts) || pts.value < 0)
        return empty;
    CMTime timestamp = CMTimeConvertScale(pts, (int32_t)NSEC_PER_SEC, kCMTimeRoundingMethod_Default);
    if (!CMTIME_IS_NUMERIC(timestamp) || timestamp.value < 0)
        return empty;

    bool planar = (format->mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0;
    UInt32 channels_per_buffer = planar ? 1 : format->mChannelsPerFrame;
    UInt32 buffer_count = planar ? format->mChannelsPerFrame : 1;
    if (format->mBytesPerFrame != channels_per_buffer * sizeof(float))
        return empty;

    union {
        AudioBufferList list;
        uint8_t bytes[offsetof(AudioBufferList, mBuffers) + 2 * sizeof(AudioBuffer)];
    } buffers;
    CMBlockBufferRef storage = NULL;
    // Core Media expects the size for the actual layout, including interleaved stereo's single buffer.
    size_t list_size = offsetof(AudioBufferList, mBuffers) + buffer_count * sizeof(AudioBuffer);
    OSStatus status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
        sample, NULL, &buffers.list, list_size, NULL, NULL, 0, &storage);
    if (status != noErr || !storage) {
        if (storage)
            CFRelease(storage);
        return empty;
    }

    struct obs_source_audio audio = {
        .format = planar ? AUDIO_FORMAT_FLOAT_PLANAR : AUDIO_FORMAT_FLOAT,
        .frames = (uint32_t)frames,
        .samples_per_sec = (uint32_t)format->mSampleRate,
        .speakers = format->mChannelsPerFrame == 1 ? SPEAKERS_MONO : SPEAKERS_STEREO,
        .timestamp = (uint64_t)timestamp.value,
    };
    bool valid = buffers.list.mNumberBuffers == buffer_count;
    for (UInt32 i = 0; valid && i < buffer_count; ++i) {
        const AudioBuffer *buffer = buffers.list.mBuffers + i;
        valid = buffer->mNumberChannels == channels_per_buffer && buffer->mData &&
                buffer->mDataByteSize >= (size_t)frames * format->mBytesPerFrame;
        audio.data[i] = buffer->mData;
    }
    if (valid)
        [sink submit:&audio];
    CFRelease(storage);
    if (!valid)
        return empty;
    return (struct solin_screen_audio_packet){
        .timestamp_ns = audio.timestamp,
        .duration_ns = (uint64_t)audio.frames * NSEC_PER_SEC / audio.samples_per_sec,
    };
}

static SCDisplay *capture_display(SCShareableContent *content)
{
    CGDirectDisplayID mainDisplay = CGMainDisplayID();
    for (SCDisplay *display in content.displays) {
        if (display.displayID == mainDisplay)
            return display;
    }
    return content.displays.firstObject;
}

@interface SolinScreenAudioCapture : NSObject <SCStreamOutput, SCStreamDelegate> {
    SolinObsAudioSink *_sink;
    dispatch_queue_t _controlQueue;
    dispatch_queue_t _audioQueue;
    dispatch_queue_t _discardQueue;

    // The control queue owns stream setup, retirement, and the recovery budget.
    SCStream *_stream;
    CGDirectDisplayID _displayID;
    NSUInteger _generation;
    struct solin_screen_recovery _recovery;
    BOOL _sleeping;
    BOOL _terminal;
    void (^_startupCompletion)(const char *);
    io_connect_t _powerConnection;
    IONotificationPortRef _powerNotifications;
    io_object_t _powerNotifier;

    _Atomic(const char *) _error;
    _Atomic(const char *) _privacyStop;
    atomic_uintptr_t _receivingStream;
    atomic_uintptr_t _streamAwaitingFirstAudio;
    atomic_uintptr_t _streamAwaitingStableAudio;
    atomic_bool _closed;

    // The audio queue tracks delivery only for the active recovery stream.
    __weak SCStream *_deliveryStream;
    struct solin_screen_delivery _delivery;
}
- (instancetype)initWithSource:(obs_source_t *)source;
- (BOOL)startWithDeadline:(dispatch_time_t)deadline error:(const char **)errorCode;
- (const char *)errorCode;
- (void)close;
- (void)handlePowerMessage:(natural_t)message token:(intptr_t)token;
@end

static void power_changed(void *context, io_service_t service, natural_t message, void *argument)
{
    (void)service;
    SolinScreenAudioCapture *capture = (__bridge SolinScreenAudioCapture *)context;
    [capture handlePowerMessage:message token:(intptr_t)argument];
}

@implementation SolinScreenAudioCapture

- (instancetype)initWithSource:(obs_source_t *)source
{
    self = [super init];
    if (self) {
        _sink = [[SolinObsAudioSink alloc] initWithSource:source];
        _controlQueue = dispatch_queue_create("org.solin.scenes.screen-control", DISPATCH_QUEUE_SERIAL);
        _audioQueue = dispatch_queue_create("org.solin.scenes.screen-audio", DISPATCH_QUEUE_SERIAL);
        _discardQueue = dispatch_queue_create("org.solin.scenes.screen-discard", DISPATCH_QUEUE_SERIAL);
        atomic_init(&_error, NULL);
        atomic_init(&_privacyStop, NULL);
        atomic_init(&_receivingStream, 0);
        atomic_init(&_streamAwaitingFirstAudio, 0);
        atomic_init(&_streamAwaitingStableAudio, 0);
        atomic_init(&_closed, false);
    }
    return self;
}

- (BOOL)startWithDeadline:(dispatch_time_t)deadline error:(const char **)errorCode
{
    dispatch_semaphore_t finished = dispatch_semaphore_create(0);
    __block const char *startupError = NULL;
    dispatch_async(_controlQueue, ^{
        if (atomic_load(&self->_closed))
            return;
        self->_startupCompletion = ^(const char *error) {
            startupError = error;
            dispatch_semaphore_signal(finished);
        };
        [self watchSystemSleep];
        [self beginAttemptWithDeadline:deadline probingDisplay:NO];
    });

    *errorCode = dispatch_semaphore_wait(finished, deadline) ? SOLIN_CAPTURE_DEVICE_UNAVAILABLE : startupError;
    if (*errorCode) {
        [self close];
        return NO;
    }
    return YES;
}

- (void)completeStartup:(const char *)error
{
    if (_startupCompletion) {
        _startupCompletion(error);
        _startupCompletion = nil;
    }
}

- (BOOL)isCurrentAttempt:(NSUInteger)generation
{
    return !atomic_load(&_closed) && !atomic_load(&_privacyStop) && _generation == generation;
}

- (void)armAudioDeadline:(int64_t)timeout event:(enum solin_screen_recovery_event)event
{
    NSUInteger generation = _generation;
    BOOL recovering = _recovery.attempting;
    __weak SolinScreenAudioCapture *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, timeout), _controlQueue, ^{
        SolinScreenAudioCapture *capture = weakSelf;
        if (![capture isCurrentAttempt:generation] || capture->_sleeping)
            return;
        enum solin_screen_audio_timeout action = solin_screen_audio_deadline(
            event, recovering, atomic_load(&capture->_streamAwaitingFirstAudio) != 0,
            atomic_load(&capture->_streamAwaitingStableAudio) != 0);
        if (action == SOLIN_SCREEN_AUDIO_TIMEOUT_RETRY)
            [capture scheduleRecoveryForEvent:event];
        else if (action == SOLIN_SCREEN_AUDIO_TIMEOUT_PENDING)
            atomic_store(&capture->_error, SOLIN_CAPTURE_PENDING);
    });
}

- (BOOL)activateStream:(SCStream *)stream generation:(NSUInteger)generation
{
    BOOL recovering = _recovery.attempting;
    @synchronized(self) {
        if (![self isCurrentAttempt:generation] || !stream || stream != _stream)
            return NO;
        uintptr_t streamID = (uintptr_t)(__bridge void *)stream;
        atomic_store(&_streamAwaitingFirstAudio, streamID);
        atomic_store(&_streamAwaitingStableAudio, recovering ? streamID : 0);
        atomic_store(&_receivingStream, streamID);
    }
    ++_generation;
    // An idle initial stream can legitimately have no PCM. Its deadline
    // reports pending without restarting capture.
    [self armAudioDeadline:first_audio_timeout_ns event:SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT];
    if (!recovering) {
        atomic_store(&_error, NULL);
        [self completeStartup:NULL];
    }
    return YES;
}

- (void)retireStream
{
    ++_generation;
    atomic_store(&_receivingStream, 0);
    atomic_store(&_streamAwaitingFirstAudio, 0);
    atomic_store(&_streamAwaitingStableAudio, 0);
    SCStream *stream = _stream;
    _stream = nil;
    _displayID = kCGNullDirectDisplay;
    [stream removeStreamOutput:self type:SCStreamOutputTypeAudio error:NULL];
    [stream removeStreamOutput:self type:SCStreamOutputTypeScreen error:NULL];
    [stream stopCaptureWithCompletionHandler:nil];
}

- (void)finishWithError:(const char *)error
{
    _terminal = YES;
    atomic_store(&_error, error);
    [self completeStartup:error];
    [self unwatchSystemSleep];
}

- (void)scheduleRecoveryForEvent:(enum solin_screen_recovery_event)event
{
    int64_t delay = solin_screen_recovery_delay_ns(&_recovery, event, _sleeping);
    BOOL probingDisplay = delay == SOLIN_SCREEN_RECOVERY_WAITING_FOR_DISPLAY;
    // An idle Mac can start producing audio later. After the last timeout,
    // leave that stream attached without scheduling another restart.
    bool deliveryTimedOut = event == SOLIN_SCREEN_FIRST_AUDIO_TIMED_OUT || event == SOLIN_SCREEN_STABILITY_TIMED_OUT;
    if (!deliveryTimedOut || delay != SOLIN_SCREEN_RECOVERY_EXHAUSTED)
        [self retireStream];
    if (delay < SOLIN_SCREEN_RECOVERY_SUSPENDED) {
        atomic_store(&_error, SOLIN_CAPTURE_DEVICE_UNAVAILABLE);
        if (delay == SOLIN_SCREEN_RECOVERY_EXHAUSTED)
            return;
        // The sidecar has no GUI event loop. Probe shareable content until
        // display availability changes, without replenishing the stream budget.
        delay = display_probe_interval_ns;
    } else if (!atomic_load(&_error)) {
        atomic_store(&_error, SOLIN_CAPTURE_PENDING);
    }
    if (delay == SOLIN_SCREEN_RECOVERY_SUSPENDED)
        return;
    NSUInteger generation = _generation;
    __weak SolinScreenAudioCapture *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, delay), _controlQueue, ^{
        SolinScreenAudioCapture *capture = weakSelf;
        if (![capture isCurrentAttempt:generation] || capture->_sleeping)
            return;
        if (!CGPreflightScreenCaptureAccess()) {
            [capture finishWithError:SOLIN_CAPTURE_PERMISSION_DENIED];
            return;
        }
        capture->_recovery.attempting = true;
        [capture beginAttemptWithDeadline:dispatch_time(DISPATCH_TIME_NOW, start_timeout_ns)
                          probingDisplay:probingDisplay];
    });
}

- (void)failAttemptWithError:(NSError *)error
{
    if (atomic_load(&_closed))
        return;
    const char *privacy = atomic_load(&_privacyStop);
    if (!privacy)
        privacy = privacy_error(error);
    if (privacy || _startupCompletion) {
        [self retireStream];
        [self finishWithError:privacy ? privacy : SOLIN_CAPTURE_DEVICE_UNAVAILABLE];
        return;
    }
    bool displayMissing = [error.domain isEqualToString:SCStreamErrorDomain] &&
                          (error.code == SCStreamErrorNoDisplayList || error.code == SCStreamErrorNoCaptureSource);
    if (displayMissing)
        _recovery.unavailable_display = _displayID;
    [self scheduleRecoveryForEvent:displayMissing ? SOLIN_SCREEN_DISPLAY_MISSING : SOLIN_SCREEN_CAPTURE_FAILED];
}

- (void)watchSystemSleep
{
    _powerConnection = IORegisterForSystemPower((__bridge void *)self, &_powerNotifications,
                                               power_changed, &_powerNotifier);
    if (_powerConnection == IO_OBJECT_NULL) {
        blog(LOG_WARNING, "Solin system audio: could not register for system sleep and wake");
        return;
    }
    // The sidecar's main thread can be blocked on stdin. The control queue
    // delivers notifications and unregisters their borrowed callback context.
    IONotificationPortSetDispatchQueue(_powerNotifications, _controlQueue);
}

- (void)unwatchSystemSleep
{
    if (_powerConnection == IO_OBJECT_NULL)
        return;
    IONotificationPortSetDispatchQueue(_powerNotifications, NULL);
    IODeregisterForSystemPower(&_powerNotifier);
    IOServiceClose(_powerConnection);
    IONotificationPortDestroy(_powerNotifications);
    _powerConnection = IO_OBJECT_NULL;
    _powerNotifications = NULL;
}

- (void)handlePowerMessage:(natural_t)message token:(intptr_t)token
{
    if (_powerConnection == IO_OBJECT_NULL)
        return;
    if (message == kIOMessageCanSystemSleep || message == kIOMessageSystemWillSleep) {
        if (message == kIOMessageSystemWillSleep)
            _sleeping = YES;
        IOAllowPowerChange(_powerConnection, token);
    } else if (message == kIOMessageSystemHasPoweredOn) {
        [self recoverAfterWake];
    }
}

- (void)recoverAfterWake
{
    _sleeping = NO;
    if (atomic_load(&_closed) || atomic_load(&_privacyStop) || _terminal || _startupCompletion)
        return;
    [self scheduleRecoveryForEvent:SOLIN_SCREEN_SYSTEM_WOKE];
}

- (void)beginAttemptWithDeadline:(dispatch_time_t)deadline probingDisplay:(BOOL)probingDisplay
{
    if (atomic_load(&_closed) || atomic_load(&_privacyStop))
        return;

    NSUInteger generation = ++_generation;
    __weak SolinScreenAudioCapture *weakSelf = self;
    dispatch_queue_t controlQueue = _controlQueue;
    dispatch_after(deadline, controlQueue, ^{
        SolinScreenAudioCapture *capture = weakSelf;
        if ([capture isCurrentAttempt:generation])
            [capture failAttemptWithError:nil];
    });

    [SCShareableContent getShareableContentExcludingDesktopWindows:YES
                                             onScreenWindowsOnly:NO
                                                completionHandler:^(SCShareableContent *content, NSError *error) {
        dispatch_async(controlQueue, ^{
            SolinScreenAudioCapture *capture = weakSelf;
            if (![capture isCurrentAttempt:generation])
                return;
            SCDisplay *display = error ? nil : capture_display(content);
            if (!display) {
                if (content && !error && !capture->_startupCompletion) {
                    capture->_recovery.unavailable_display = kCGNullDirectDisplay;
                    [capture scheduleRecoveryForEvent:SOLIN_SCREEN_DISPLAY_MISSING];
                } else {
                    [capture failAttemptWithError:error];
                }
                return;
            }
            // ScreenCaptureKit may still advertise a display that just failed
            // to attach. Keep discovering without starting that same source.
            if (probingDisplay && !solin_screen_recovery_can_probe_display(&capture->_recovery, display.displayID)) {
                [capture scheduleRecoveryForEvent:SOLIN_SCREEN_DISPLAY_MISSING];
                return;
            }
            [capture startOnDisplay:display generation:generation];
        });
    }];
}

- (void)startOnDisplay:(SCDisplay *)display generation:(NSUInteger)generation
{
    _displayID = display.displayID;
    SCContentFilter *filter = [[SCContentFilter alloc] initWithDisplay:display excludingWindows:@[]];
    SCStreamConfiguration *config = [[SCStreamConfiguration alloc] init];
    config.capturesAudio = YES;
    config.excludesCurrentProcessAudio = NO;
    config.sampleRate = 48000;
    config.channelCount = 2;
    config.showsCursor = NO;
    // The framework still produces screen samples. Discard a small, throttled
    // stream on a separate queue so it cannot add work to the audio path.
    config.width = 16;
    config.height = 16;
    config.minimumFrameInterval = CMTimeMake(1, 1);
    config.queueDepth = 3;

    SCStream *stream = [[SCStream alloc] initWithFilter:filter configuration:config delegate:self];
    NSError *error = nil;
    if (![stream addStreamOutput:self type:SCStreamOutputTypeAudio sampleHandlerQueue:_audioQueue error:&error]) {
        [self failAttemptWithError:error];
        return;
    }
    if (![stream addStreamOutput:self type:SCStreamOutputTypeScreen sampleHandlerQueue:_discardQueue error:&error]) {
        [stream removeStreamOutput:self type:SCStreamOutputTypeAudio error:NULL];
        [self failAttemptWithError:error];
        return;
    }

    _stream = stream;
    __weak SCStream *weakStream = stream;
    __weak SolinScreenAudioCapture *weakSelf = self;
    dispatch_queue_t controlQueue = _controlQueue;
    // Serialize start requests with close. Completion only enqueues work.
    @synchronized(self) {
        if (atomic_load(&_closed) || atomic_load(&_privacyStop))
            return;
        [stream startCaptureWithCompletionHandler:^(NSError *startError) {
            SCStream *completedStream = weakStream;
            dispatch_async(controlQueue, ^{
                SolinScreenAudioCapture *capture = weakSelf;
                if (startError) {
                    if ([capture isCurrentAttempt:generation])
                        [capture failAttemptWithError:startError];
                } else if (![capture activateStream:completedStream generation:generation]) {
                    // A timed-out or closed attempt can still finish starting.
                    [completedStream stopCaptureWithCompletionHandler:nil];
                }
            });
        }];
    }
}

- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sample ofType:(SCStreamOutputType)type
{
    uintptr_t streamID = (uintptr_t)(__bridge void *)stream;
    if (type != SCStreamOutputTypeAudio || atomic_load(&_privacyStop) ||
        atomic_load(&_receivingStream) != streamID)
        return;
    struct solin_screen_audio_packet packet = output_audio(_sink, sample);
    if (!packet.duration_ns)
        return;

    bool awaitingStability = atomic_load(&_streamAwaitingStableAudio) == streamID;
    if (!awaitingStability && atomic_load(&_streamAwaitingFirstAudio) != streamID)
        return;

    enum solin_screen_delivery_progress progress = SOLIN_SCREEN_AUDIO_STARTED;
    if (awaitingStability) {
        if (_deliveryStream != stream) {
            _deliveryStream = stream;
            _delivery = (struct solin_screen_delivery){0};
        }
        progress = solin_screen_delivery_observe(&_delivery, packet);
    }
    if (progress == SOLIN_SCREEN_AUDIO_UNCHANGED)
        return;
    bool stable = progress == SOLIN_SCREEN_AUDIO_STABLE;
    atomic_uintptr_t *pending = stable ? &_streamAwaitingStableAudio : &_streamAwaitingFirstAudio;
    if (!atomic_compare_exchange_strong(pending, &streamID, 0))
        return;
    dispatch_async(_controlQueue, ^{
        if (self->_stream != stream || atomic_load(&self->_closed) || atomic_load(&self->_privacyStop))
            return;
        if (stable)
            solin_screen_recovery_confirm_stability(&self->_recovery);
        if (stable || !awaitingStability) {
            atomic_store(&self->_error, NULL);
        } else if (self->_recovery.attempting && atomic_load(&self->_streamAwaitingStableAudio)) {
            [self armAudioDeadline:stability_timeout_ns event:SOLIN_SCREEN_STABILITY_TIMED_OUT];
        }
    });
}

- (void)stream:(SCStream *)stream didStopWithError:(NSError *)error
{
    const char *privacy = privacy_error(error);
    if (privacy) {
        const char *unset = NULL;
        atomic_compare_exchange_strong(&_privacyStop, &unset, privacy);
    }
    dispatch_async(_controlQueue, ^{
        if (atomic_load(&self->_closed) || self->_terminal)
            return;
        const char *stop = atomic_load(&self->_privacyStop);
        if (!stop && self->_stream != stream)
            return;
        // A privacy stop from a retiring stream still applies to this capture.
        blog(LOG_WARNING, "Solin system audio: ScreenCaptureKit stopped (%ld)", (long)error.code);
        [self failAttemptWithError:error];
    });
}

- (const char *)errorCode
{
    return atomic_load(&_error);
}

- (void)close
{
    BOOL wasClosed;
    @synchronized(self) {
        wasClosed = atomic_exchange(&_closed, true);
        atomic_store(&_receivingStream, 0);
    }
    [_sink close];
    if (!wasClosed) {
        dispatch_async(_controlQueue, ^{
            self->_startupCompletion = nil;
            [self unwatchSystemSleep];
            [self retireStream];
        });
    }
}
@end

void *solin_screen_audio_start(obs_source_t *source, const char **error)
{
    @autoreleasepool {
        if (!CGPreflightScreenCaptureAccess()) {
            request_permission();
            *error = SOLIN_CAPTURE_PERMISSION_DENIED;
            return NULL;
        }

        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, start_timeout_ns);
        SolinScreenAudioCapture *capture = [[SolinScreenAudioCapture alloc] initWithSource:source];
        return [capture startWithDeadline:deadline error:error] ? (__bridge_retained void *)capture : NULL;
    }
}

const char *solin_screen_audio_error(void *opaque)
{
    SolinScreenAudioCapture *capture = (__bridge SolinScreenAudioCapture *)opaque;
    return [capture errorCode];
}

void solin_screen_audio_stop(void *opaque)
{
    @autoreleasepool {
        SolinScreenAudioCapture *capture = (__bridge_transfer SolinScreenAudioCapture *)opaque;
        [capture close];
    }
}
