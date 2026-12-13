#pragma once

#include <Foundation/Foundation.h>
#include <obs-module.h>

#define SOLIN_CAPTURE_PENDING "capture_pending"
#define SOLIN_CAPTURE_DEVICE_RECOVERING "device_recovering"
#define SOLIN_CAPTURE_DEVICE_UNAVAILABLE "device_unavailable"
#define SOLIN_CAPTURE_PERMISSION_DENIED "permission_denied"
#define SOLIN_CAPTURE_USER_STOPPED "capture_stopped"

@interface SolinObsAudioSink : NSObject
- (instancetype)initWithSource:(obs_source_t *)source;
- (void)submit:(const struct obs_source_audio *)audio;
- (void)close;
@end

API_AVAILABLE(macos(14.2))
void *solin_coreaudio_start(obs_source_t *source, const char *device_uid, const char **error);
API_AVAILABLE(macos(14.2))
const char *solin_coreaudio_error(void *capture);
API_AVAILABLE(macos(14.2))
void solin_coreaudio_stop(void *capture);
API_AVAILABLE(macos(14.2))
void solin_coreaudio_add_devices(obs_property_t *devices);

void *solin_screen_audio_start(obs_source_t *source, const char **error);
const char *solin_screen_audio_error(void *capture);
void solin_screen_audio_stop(void *capture);
