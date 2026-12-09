//go:build !noaec

#include "aec_shim.h"

#include <memory>
#include <vector>

#include "modules/audio_processing/include/audio_processing.h"

struct solin_aec {
  rtc::scoped_refptr<webrtc::AudioProcessing> apm;
  webrtc::StreamConfig capture;
  webrtc::StreamConfig render;
  std::vector<std::vector<float>> cap_planes, ren_planes;
  std::vector<float *> cap_ptrs, ren_ptrs;
};

static void setup_planes(std::vector<std::vector<float>> &planes, std::vector<float *> &ptrs,
                         size_t channels, size_t frames) {
  planes.assign(channels, std::vector<float>(frames));
  ptrs.resize(channels);
  for (size_t c = 0; c < channels; c++) ptrs[c] = planes[c].data();
}

extern "C" solin_aec *solin_aec_new(int rate, int capture_channels, int render_channels) {
  webrtc::AudioProcessing::Config config;
  config.pipeline.multi_channel_capture = capture_channels > 1;
  config.pipeline.multi_channel_render = render_channels > 1;
  config.echo_canceller.enabled = true;
  config.echo_canceller.mobile_mode = false;
  // The program carries music and the hall's full-range sound: keep its low end.
  config.echo_canceller.enforce_high_pass_filtering = false;
  config.high_pass_filter.enabled = false;
  config.noise_suppression.enabled = false;
  config.gain_controller1.enabled = false;
  config.gain_controller2.enabled = false;

  auto apm = webrtc::AudioProcessingBuilder().SetConfig(config).Create();
  if (!apm) return nullptr;
  auto *aec = new solin_aec;
  aec->apm = apm;
  aec->capture = webrtc::StreamConfig(rate, capture_channels);
  aec->render = webrtc::StreamConfig(rate, render_channels);
  webrtc::ProcessingConfig processing = {{aec->capture, aec->capture, aec->render, aec->render}};
  if (apm->Initialize(processing) != webrtc::AudioProcessing::kNoError) {
    delete aec;
    return nullptr;
  }
  setup_planes(aec->cap_planes, aec->cap_ptrs, capture_channels, aec->capture.num_frames());
  setup_planes(aec->ren_planes, aec->ren_ptrs, render_channels, aec->render.num_frames());
  return aec;
}

extern "C" void solin_aec_free(solin_aec *aec) { delete aec; }

static void deinterleave(const float *in, std::vector<std::vector<float>> &planes, size_t frames) {
  const size_t channels = planes.size();
  for (size_t i = 0; i < frames; i++)
    for (size_t c = 0; c < channels; c++) planes[c][i] = in[i * channels + c];
}

extern "C" int solin_aec_render(solin_aec *aec, const float *interleaved) {
  deinterleave(interleaved, aec->ren_planes, aec->render.num_frames());
  return aec->apm->ProcessReverseStream(aec->ren_ptrs.data(), aec->render, aec->render,
                                        aec->ren_ptrs.data());
}

extern "C" int solin_aec_capture(solin_aec *aec, float *interleaved) {
  const size_t frames = aec->capture.num_frames();
  deinterleave(interleaved, aec->cap_planes, frames);
  // The reference is aligned by timestamp before it gets here; AEC3 estimates the rest.
  aec->apm->set_stream_delay_ms(0);
  int err = aec->apm->ProcessStream(aec->cap_ptrs.data(), aec->capture, aec->capture,
                                    aec->cap_ptrs.data());
  const size_t channels = aec->cap_planes.size();
  for (size_t i = 0; i < frames; i++)
    for (size_t c = 0; c < channels; c++) interleaved[i * channels + c] = aec->cap_planes[c][i];
  return err;
}

extern "C" void solin_aec_get_stats(solin_aec *aec, solin_aec_stats *out) {
  webrtc::AudioProcessingStats s = aec->apm->GetStatistics();
  out->has_delay = s.delay_ms.has_value();
  out->delay_ms = s.delay_ms.value_or(0);
  out->has_erle = s.echo_return_loss_enhancement.has_value();
  out->erle_db = s.echo_return_loss_enhancement.value_or(0);
  out->has_erl = s.echo_return_loss.has_value();
  out->erl_db = s.echo_return_loss.value_or(0);
}
