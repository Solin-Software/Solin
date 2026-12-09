#include "recording_audio.h"

#include <string.h>
#include <util/bmem.h>

OBS_DECLARE_MODULE()

@implementation SolinObsAudioSink {
    obs_source_t *_source;
    NSCondition *_submissions;
    unsigned int _inFlight;
}

- (instancetype)initWithSource:(obs_source_t *)source
{
    self = [super init];
    if (self) {
        _source = source;
        _submissions = [[NSCondition alloc] init];
    }
    return self;
}

- (void)submit:(const struct obs_source_audio *)audio
{
    [_submissions lock];
    obs_source_t *source = _source;
    if (source)
        ++_inFlight;
    [_submissions unlock];
    if (!source)
        return;

    obs_source_output_audio(source, audio);

    [_submissions lock];
    if (--_inFlight == 0 && !_source)
        [_submissions broadcast];
    [_submissions unlock];
}

- (void)close
{
    // The mixer owns the OBS reference and closes the sink before releasing it.
    [_submissions lock];
    _source = NULL;
    while (_inFlight)
        [_submissions wait];
    [_submissions unlock];
}
@end

struct audio_capture {
    void *backend;
    const char *error;
};

static void source_stop(void *data, calldata_t *params);

static const char *source_name(void *unused)
{
    UNUSED_PARAMETER(unused);
    return "Solin macOS system audio";
}

static void source_defaults(obs_data_t *settings)
{
    obs_data_set_default_string(settings, "device_id", "default");
}

static obs_properties_t *source_properties(void *data)
{
    obs_properties_t *props = obs_properties_create();
    const struct audio_capture *capture = data;
    if (capture) {
        const char *error = capture->error;
        if (capture->backend) {
            if (@available(macOS 14.2, *)) {
                error = solin_coreaudio_error(capture->backend);
            } else {
                error = solin_screen_audio_error(capture->backend);
            }
        }
        // A hidden, read-only property supplies status for the live source.
        obs_property_t *status = obs_properties_add_text(
            props, "solin_capture_error", error ? error : "", OBS_TEXT_INFO);
        obs_property_set_visible(status, false);
        return props;
    }
    if (@available(macOS 14.2, *)) {
        obs_property_t *devices = obs_properties_add_list(
            props, "device_id", "Device", OBS_COMBO_TYPE_LIST, OBS_COMBO_FORMAT_STRING);
        solin_coreaudio_add_devices(devices);
    }
    return props;
}

static void *source_create(obs_data_t *settings, obs_source_t *source)
{
    const char *device = obs_data_get_string(settings, "device_id");
    struct audio_capture *capture = bzalloc(sizeof(*capture));
    capture->error = SOLIN_CAPTURE_DEVICE_UNAVAILABLE;
    proc_handler_add(obs_source_get_proc_handler(source), "void stop_capture()", source_stop, capture);
    if (@available(macOS 14.2, *)) {
        capture->backend = solin_coreaudio_start(source, device, &capture->error);
    } else if (strcmp(device, "default") == 0) {
        capture->backend = solin_screen_audio_start(source, &capture->error);
    }
    return capture;
}

static void source_stop(void *data, calldata_t *params)
{
    UNUSED_PARAMETER(params);
    struct audio_capture *capture = data;
    void *backend = capture->backend;
    capture->backend = NULL;
    if (!backend)
        return;
    if (@available(macOS 14.2, *)) {
        solin_coreaudio_stop(backend);
    } else {
        solin_screen_audio_stop(backend);
    }
}

static void source_destroy(void *data)
{
    source_stop(data, NULL);
    bfree(data);
}

bool obs_module_load(void)
{
    static struct obs_source_info info = {
        .id = "solin_macos_output_capture",
        .type = OBS_SOURCE_TYPE_INPUT,
        .output_flags = OBS_SOURCE_AUDIO | OBS_SOURCE_DO_NOT_DUPLICATE,
        .get_name = source_name,
        .get_defaults = source_defaults,
        .get_properties = source_properties,
        .create = source_create,
        .destroy = source_destroy,
        .icon_type = OBS_ICON_TYPE_AUDIO_OUTPUT,
    };
    obs_register_source(&info);
    return true;
}
