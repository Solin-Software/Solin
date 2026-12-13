#pragma once

#include <CoreAudio/AudioHardware.h>

#include "recording_audio.h"

#ifndef CA_REALTIME_API
#define CA_REALTIME_API
#endif

@interface SolinTapDelivery : NSObject
- (instancetype)initWithSink:(SolinObsAudioSink *)sink format:(struct obs_source_audio)format;
- (void)enqueue:(const AudioBufferList *)input time:(const AudioTimeStamp *)time __attribute__((objc_direct));
- (void)close;
@end
