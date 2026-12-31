// Window-only ScreenCaptureKit input. All discovery and stream state live on
// one serial queue. OBS only consumes the newest IOSurface on its video tick.
#import <AppKit/AppKit.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <IOSurface/IOSurface.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#include <obs-module.h>
#include <os/lock.h>
#include <stdatomic.h>

OBS_DECLARE_MODULE()

@interface SolinWindowInput : NSObject <SCStreamDelegate, SCStreamOutput>
- (instancetype)initWithSettings:(obs_data_t *)settings;
- (void)show;
- (void)hide;
- (void)resolve;
- (void)matchWindows:(NSArray<SCWindow *> *)windows;
- (BOOL)takeFrame:(IOSurfaceRef *)frame;
@end

static dispatch_queue_t control;
typedef void (^InventoryReply)(NSArray<SCWindow *> *windows, BOOL denied);
static NSMutableArray<InventoryReply> *pending;
static NSHashTable<SolinWindowInput *> *awaitingPermission;

static NSString *application_id(SCWindow *window)
{
    SCRunningApplication *owner = window.owningApplication;
    if (window.windowLayer != 0 || !window.title.length || !owner)
        return nil;
    if (owner.bundleIdentifier.length)
        return owner.bundleIdentifier;
    // Unbundled programs can share a display name. Never persist their PID.
    return [NSRunningApplication runningApplicationWithProcessIdentifier:owner.processID].executableURL.path;
}

static void finish_inventory(NSMutableArray<InventoryReply> *batch, NSArray<SCWindow *> *windows)
{
    if (pending != batch)
        return;
    pending = nil;
    BOOL denied = !windows && !CGPreflightScreenCaptureAccess();
    // Refresh after granting access also wakes visible saved sources. Never
    // poll a denied permission or ask for access from the media process.
    if (windows && awaitingPermission.count) {
        NSArray<SolinWindowInput *> *waiting = awaitingPermission.allObjects;
        [awaitingPermission removeAllObjects];
        for (SolinWindowInput *input in waiting)
            [input matchWindows:windows];
    }
    for (InventoryReply reply in batch)
        reply(windows, denied);
    [batch removeAllObjects];
}

// Coalesce concurrent restores. A late completion cannot satisfy a newer scan.
static void inventory(InventoryReply reply)
{
    if (pending) {
        [pending addObject:reply];
        return;
    }
    if (!CGPreflightScreenCaptureAccess()) {
        reply(nil, YES);
        return;
    }
    NSMutableArray<InventoryReply> *batch = [NSMutableArray arrayWithObject:reply];
    pending = batch;
    [SCShareableContent getShareableContentExcludingDesktopWindows:YES
                                               onScreenWindowsOnly:YES
                                                 completionHandler:^(SCShareableContent *content, NSError *error) {
        dispatch_async(control, ^{
            finish_inventory(batch, error ? nil : content.windows);
        });
    }];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC), control, ^{
        finish_inventory(batch, nil);
    });
}

static obs_properties_t *window_properties(void *unused)
{
    UNUSED_PARAMETER(unused);
    @autoreleasepool {
        // Only the scene preparation worker asks for properties. No OBS objects
        // cross the asynchronous boundary, including on timeout.
        dispatch_semaphore_t done = dispatch_semaphore_create(0);
        __block NSArray<SCWindow *> *snapshot;
        __block BOOL denied = NO;
        dispatch_async(control, ^{
            inventory(^(NSArray<SCWindow *> *windows, BOOL permission) {
                snapshot = windows;
                denied = permission;
                dispatch_semaphore_signal(done);
            });
        });
        if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 6 * NSEC_PER_SEC)))
            return NULL;
        if (!snapshot && !denied)
            return NULL;

        obs_properties_t *props = obs_properties_create();
        if (denied) {
            obs_properties_add_text(props, "screen_permission", "", OBS_TEXT_INFO);
            return props;
        }
        obs_property_t *list = obs_properties_add_list(props, "window", "Window", OBS_COMBO_TYPE_LIST,
                                                       OBS_COMBO_FORMAT_STRING);
        for (SCWindow *window in snapshot) {
            NSString *app = application_id(window);
            if (!app.length)
                continue;
            NSString *name = window.owningApplication.applicationName;
            NSString *label = [NSString stringWithFormat:@"[%@] %@", name.length ? name : app, window.title];
            NSData *data = [NSJSONSerialization dataWithJSONObject:@[app, window.title] options:0 error:nil];
            NSString *selector = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
            if (selector)
                obs_property_list_add_string(list, label.UTF8String, selector.UTF8String);
        }
        return props;
    }
}

static void release_surface(IOSurfaceRef surface)
{
    if (surface) {
        IOSurfaceDecrementUseCount(surface);
        CFRelease(surface);
    }
}

@implementation SolinWindowInput {
    NSString *_app;
    NSString *_title;
    BOOL _cursor;
    NSUInteger _generation;
    unsigned _delay;
    SCStream *_stream;
    SCStreamConfiguration *_configuration;
    os_unfair_lock _lock;
    IOSurfaceRef _latest;
    BOOL _changed;
}

- (instancetype)initWithSettings:(obs_data_t *)settings
{
    self = [super init];
    if (self) {
        _app = @(obs_data_get_string(settings, "application"));
        _title = @(obs_data_get_string(settings, "title"));
        _cursor = obs_data_get_bool(settings, "show_cursor");
        _lock = (os_unfair_lock)OS_UNFAIR_LOCK_INIT;
    }
    return self;
}

- (void)publish:(IOSurfaceRef)surface
{
    if (surface) {
        CFRetain(surface);
        IOSurfaceIncrementUseCount(surface);
    }
    os_unfair_lock_lock(&_lock);
    IOSurfaceRef old = _latest;
    _latest = surface;
    _changed = YES;
    os_unfair_lock_unlock(&_lock);
    release_surface(old);
}

- (BOOL)takeFrame:(IOSurfaceRef *)frame
{
    os_unfair_lock_lock(&_lock);
    BOOL changed = _changed;
    *frame = _latest;
    _latest = NULL;
    _changed = NO;
    os_unfair_lock_unlock(&_lock);
    return changed;
}

- (void)hide
{
    fprintf(stderr, "DIAG: hide\n");
    ++_generation;
    [awaitingPermission removeObject:self];
    SCStream *stream = _stream;
    _stream = nil;
    _configuration = nil;
    [stream removeStreamOutput:self type:SCStreamOutputTypeScreen error:nil];
    [stream stopCaptureWithCompletionHandler:^(NSError *error) {}];
    [self publish:NULL];
}

- (void)retry
{
    [self hide];
    NSUInteger generation = _generation;
    int64_t delay = _delay * (int64_t)NSEC_PER_SEC;
    _delay = MIN(4u, _delay * 2);
    __weak SolinWindowInput *weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, delay), control, ^{
        SolinWindowInput *input = weakSelf;
        if (input && generation == input->_generation)
            [input resolve];
    });
}

- (void)stream:(SCStream *)stream didStopWithError:(NSError *)error
{
    fprintf(stderr, "DIAG: stop %ld\n", (long)error.code);
    dispatch_async(control, ^{
        if (stream != self->_stream)
            return;
        if (error.code == SCStreamErrorUserStopped || error.code == SCStreamErrorUserDeclined) {
            [self hide];
            if (error.code == SCStreamErrorUserDeclined)
                [awaitingPermission addObject:self];
        } else {
            [self retry];
        }
    });
}

- (void)start:(SCWindow *)window
{
    fprintf(stderr, "DIAG: match\n");
    SCContentFilter *filter = [[SCContentFilter alloc] initWithDesktopIndependentWindow:window];
    _configuration = [[SCStreamConfiguration alloc] init];
    _configuration.capturesAudio = NO;
    _configuration.showsCursor = _cursor;
    _configuration.ignoreShadowsSingleWindow = YES;
    _configuration.includeChildWindows = NO;
    _configuration.colorSpaceName = kCGColorSpaceSRGB;
    _configuration.pixelFormat = kCVPixelFormatType_32BGRA;
    _configuration.width = MAX(1, round(filter.contentRect.size.width * filter.pointPixelScale));
    _configuration.height = MAX(1, round(filter.contentRect.size.height * filter.pointPixelScale));
    SCStream *stream = [[SCStream alloc] initWithFilter:filter configuration:_configuration delegate:self];
    _stream = stream;
    if (![stream addStreamOutput:self type:SCStreamOutputTypeScreen sampleHandlerQueue:control error:nil]) {
        [self retry];
        return;
    }
    [stream startCaptureWithCompletionHandler:^(NSError *error) {
        fprintf(stderr, "DIAG: start %ld\n", (long)error.code);
        if (error)
            [self stream:stream didStopWithError:error];
    }];
}

- (void)matchWindows:(NSArray<SCWindow *> *)windows
{
    SCWindow *match = nil;
    for (SCWindow *window in windows) {
        if (![window.title isEqualToString:_title] || ![application_id(window) isEqualToString:_app])
            continue;
        if (match) {
            match = nil;
            break;
        }
        match = window;
    }
    if (match)
        [self start:match];
    else
        [self retry];
}

- (void)resolve
{
    NSUInteger generation = _generation;
    inventory(^(NSArray<SCWindow *> *windows, BOOL denied) {
        if (generation != self->_generation)
            return;
        if (denied)
            [awaitingPermission addObject:self];
        else
            [self matchWindows:windows];
    });
}

- (void)show
{
    fprintf(stderr, "DIAG: show\n");
    ++_generation;
    _delay = 1;
    [self resolve];
}

// Window size and Retina scale can change without a new SCWindow. Recover
// native pixels from the fitted content, not the dimensions we requested.
- (void)resizeForFrame:(NSDictionary *)info
{
    CGRect rect;
    CGFloat scale = [info[SCStreamFrameInfoScaleFactor] doubleValue];
    CGFloat fit = [info[SCStreamFrameInfoContentScale] doubleValue];
    NSDictionary *bounds = info[SCStreamFrameInfoContentRect];
    if (!bounds || !(fit > 0 && scale > 0) ||
        !CGRectMakeWithDictionaryRepresentation((__bridge CFDictionaryRef)bounds, &rect))
        return;
    size_t width = round(rect.size.width * scale / fit);
    size_t height = round(rect.size.height * scale / fit);
    if (!width || !height || (_configuration.width == width && _configuration.height == height))
        return;
    _configuration.width = width;
    _configuration.height = height;
    SCStream *stream = _stream;
    // The delegate alone decides whether a stopped stream may be restarted.
    [stream updateConfiguration:_configuration completionHandler:^(NSError *error) {
        if (error)
            blog(LOG_WARNING, "Window resize failed (%ld)", (long)error.code);
    }];
}

- (void)stream:(SCStream *)stream didOutputSampleBuffer:(CMSampleBufferRef)sample ofType:(SCStreamOutputType)type
{
    if (stream != _stream || type != SCStreamOutputTypeScreen || !CMSampleBufferIsValid(sample))
        return;
    NSArray *attachments = (__bridge NSArray *)CMSampleBufferGetSampleAttachmentsArray(sample, false);
    NSDictionary *info = attachments.firstObject;
    NSNumber *status = info[SCStreamFrameInfoStatus];
    static int samples;
    if (++samples <= 10) fprintf(stderr, "DIAG: frame %d %ld\n", samples, (long)status.integerValue);
    if (!status)
        return;
    switch (status.integerValue) {
    case SCFrameStatusStopped:
        // A stop initiated from the menu bar also emits this frame. Clear
        // immediately, then let didStopWithError distinguish it from loss.
    case SCFrameStatusBlank:
    case SCFrameStatusSuspended:
        [self publish:NULL];
        return;
    case SCFrameStatusComplete:
    case SCFrameStatusStarted:
        break;
    default:
        return; // Idle frames keep the previous texture.
    }
    CVPixelBufferRef pixels = CMSampleBufferGetImageBuffer(sample);
    IOSurfaceRef surface = pixels ? CVPixelBufferGetIOSurface(pixels) : NULL;
    if (surface) {
        if (samples <= 10) {
            CVPixelBufferLockBaseAddress(pixels, kCVPixelBufferLock_ReadOnly);
            uint8_t *mid = CVPixelBufferGetBaseAddress(pixels) + CVPixelBufferGetBytesPerRow(pixels) * (CVPixelBufferGetHeight(pixels)/2) + 4 * (CVPixelBufferGetWidth(pixels)/2);
            fprintf(stderr, "DIAG: BGRA %d %d %d %d\n", mid[0],mid[1],mid[2],mid[3]);
            CVPixelBufferUnlockBaseAddress(pixels, kCVPixelBufferLock_ReadOnly);
        }
        _delay = 1;
        [self resizeForFrame:info];
        [self publish:surface];
    }
}
@end

struct window_capture {
    void *input;
    gs_texture_t *texture;
    IOSurfaceRef displayed;
    atomic_uint width, height;
};

static const char *window_name(void *unused)
{
    UNUSED_PARAMETER(unused);
    return "Solin macOS window";
}

static void *window_create(obs_data_t *settings, obs_source_t *source)
{
    UNUSED_PARAMETER(source);
    @autoreleasepool {
        struct window_capture *capture = bzalloc(sizeof(*capture));
        capture->input = (__bridge_retained void *)[[SolinWindowInput alloc] initWithSettings:settings];
        return capture;
    }
}

static void window_show(void *data)
{
    struct window_capture *capture = data;
    SolinWindowInput *input = (__bridge SolinWindowInput *)capture->input;
    dispatch_async(control, ^{ [input show]; });
}

static void window_hide(void *data)
{
    struct window_capture *capture = data;
    SolinWindowInput *input = (__bridge SolinWindowInput *)capture->input;
    dispatch_async(control, ^{ [input hide]; });
}

static void window_destroy(void *data)
{
    struct window_capture *capture = data;
    SolinWindowInput *input = (__bridge_transfer SolinWindowInput *)capture->input;
    dispatch_sync(control, ^{ [input hide]; });
    obs_enter_graphics();
    gs_texture_destroy(capture->texture);
    obs_leave_graphics();
    release_surface(capture->displayed);
    bfree(capture);
}

static void window_tick(void *data, float seconds)
{
    UNUSED_PARAMETER(seconds);
    struct window_capture *capture = data;
    SolinWindowInput *input = (__bridge SolinWindowInput *)capture->input;
    IOSurfaceRef frame;
    if (![input takeFrame:&frame])
        return;

    obs_enter_graphics();
    if (capture->texture && (!frame || !gs_texture_rebind_iosurface(capture->texture, frame))) {
        gs_texture_destroy(capture->texture);
        capture->texture = NULL;
    }
    if (frame && !capture->texture)
        capture->texture = gs_texture_create_from_iosurface(frame);
    capture->width = capture->texture ? IOSurfaceGetWidth(frame) : 0;
    capture->height = capture->texture ? IOSurfaceGetHeight(frame) : 0;
    static int ticks;
    if (++ticks < 12) fprintf(stderr, "DIAG: texture %u %u\n", capture->width,capture->height);
    obs_leave_graphics();
    release_surface(capture->displayed);
    capture->displayed = frame;
}

static void window_render(void *data, gs_effect_t *effect)
{
    struct window_capture *capture = data;
    if (!capture->texture)
        return;
    // OpenGL imports IOSurfaces as rectangle textures with pixel coordinates.
    effect = obs_get_base_effect(gs_texture_is_rect(capture->texture) ? OBS_EFFECT_DEFAULT_RECT : OBS_EFFECT_DEFAULT);
    static int renders;
    if (++renders < 5) fprintf(stderr, "DIAG: render %d %d\n", effect != NULL, gs_texture_is_rect(capture->texture));
    while (effect && gs_effect_loop(effect, "Draw"))
        obs_source_draw(capture->texture, 0, 0, 0, 0, false);
}

static uint32_t window_width(void *data)
{
    return ((struct window_capture *)data)->width;
}

static uint32_t window_height(void *data)
{
    return ((struct window_capture *)data)->height;
}

bool obs_module_load(void)
{
    awaitingPermission = [NSHashTable weakObjectsHashTable];
    dispatch_queue_attr_t attr = dispatch_queue_attr_make_with_autorelease_frequency(
        DISPATCH_QUEUE_SERIAL, DISPATCH_AUTORELEASE_FREQUENCY_WORK_ITEM);
    control = dispatch_queue_create("org.solin.window-capture", attr);
    static struct obs_source_info info = {
        .id = "solin_window_capture",
        .type = OBS_SOURCE_TYPE_INPUT,
        .output_flags = OBS_SOURCE_VIDEO | OBS_SOURCE_CUSTOM_DRAW,
        .get_name = window_name,
        .get_properties = window_properties,
        .create = window_create,
        .destroy = window_destroy,
        .show = window_show,
        .hide = window_hide,
        .video_tick = window_tick,
        .video_render = window_render,
        .get_width = window_width,
        .get_height = window_height,
    };
    obs_register_source(&info);
    return true;
}
