// C interface to WebRTC's AudioProcessing echo canceller (AEC3), for cgo.
#ifndef SOLIN_AEC_SHIM_H
#define SOLIN_AEC_SHIM_H

#ifdef __cplusplus
extern "C" {
#endif

typedef struct solin_aec solin_aec;

// Creates an echo canceller for 10 ms blocks at `rate` Hz: the capture (the signal
// to clean) has `capture_channels` channels, the render reference `render_channels`.
// Only echo cancellation runs: no high-pass filter, noise suppression or gain control.
solin_aec *solin_aec_new(int rate, int capture_channels, int render_channels);
void solin_aec_free(solin_aec *aec);

// One 10 ms block of the reference (what the loudspeakers played), interleaved.
int solin_aec_render(solin_aec *aec, const float *interleaved);
// One 10 ms block of the capture, interleaved, cleaned in place.
int solin_aec_capture(solin_aec *aec, float *interleaved);

typedef struct {
  int has_delay;
  int delay_ms;
  int has_erle;
  double erle_db;  // echo return loss enhancement
  int has_erl;
  double erl_db;   // echo return loss (how much quieter the echo is than the reference)
} solin_aec_stats;

void solin_aec_get_stats(solin_aec *aec, solin_aec_stats *out);

#ifdef __cplusplus
}
#endif

#endif
