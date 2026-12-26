/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <libavutil/common.h>
#include "../read_clock.h"

typedef struct { int num; int den; } AVRational;
typedef struct { int index; AVRational time_base; } AVStream;
typedef struct { int error, eof_reached; } AVIOContext;
typedef struct { int64_t duration, start_time; AVStream **streams; AVIOContext *pb; } AVFormatContext;
typedef struct { int sample_rate, nb_samples; } AVFrame;
typedef struct {
	AVStream *stream;
	unsigned packets, flushes;
	bool frame_ready, eof;
	int64_t frame_pts, next_pts;
	AVFrame *frame;
} decoder;
typedef struct {
	AVFormatContext *fmt;
	decoder v, a;
	bool has_video, has_audio, is_local_file, seek_next_ts, pause, eof;
	bool terminal_packet_corrupt, completed;
	bool tempo_rate_pending;
	int tempo_pending_speed, tempo_frame_offset;
	int64_t start_offset_us, next_pts_ns;
	int64_t reported_position_us;
	int mutex;
	struct solin_read_clock read_clock;
	struct { void *data[1]; } obsframe;
	void *v_preload_cb;
	void (*v_cb)(void *, void *);
	void *opaque;
} mp_media_t;

#define AV_NOPTS_VALUE INT64_MIN
#define AVSEEK_FLAG_FRAME 8
#define AVSEEK_FLAG_BACKWARD 1
#define AV_TIME_BASE_Q ((AVRational){1, 1000000})
enum AVRounding { AV_ROUND_DOWN = 2, AV_ROUND_NEAR_INF = 5 };
#define AV_ROUND_UP 3
#define LOG_WARNING 0
#define blog(...) ((void)0)

static int seek_result, selected_stream, prepare_calls, video_calls;
static bool prepare_succeeds = true;
static int64_t selected_target;
static void pthread_mutex_lock(int *mutex) { (*mutex)++; }
static void pthread_mutex_unlock(int *mutex) { (*mutex)--; }
static int av_seek_frame(AVFormatContext *fmt, int stream, int64_t target, int flags)
{
	(void)fmt;
	(void)flags;
	selected_stream = stream;
	selected_target = target;
	return seek_result;
}
static int64_t av_rescale_q_rnd(int64_t value, AVRational from, AVRational to, enum AVRounding rounding)
{
	int64_t numerator = value * from.num * to.den;
	int64_t denominator = (int64_t)from.den * to.num;
	if (rounding == AV_ROUND_NEAR_INF)
		numerator += numerator < 0 ? -denominator / 2 : denominator / 2;
	return numerator / denominator - (rounding == AV_ROUND_DOWN && numerator % denominator < 0);
}
static int64_t av_rescale(int64_t value, int64_t numerator, int64_t denominator)
{
	return value * numerator / denominator;
}
static int64_t av_rescale_rnd(int64_t value, int64_t numerator, int64_t denominator, int rounding)
{
	return (value * numerator + (rounding == AV_ROUND_UP ? denominator - 1 : 0)) / denominator;
}
static void mp_decode_flush(decoder *d)
{
	d->packets = 0;
	d->flushes++;
}
static bool prepare_frames(mp_media_t *m, bool stop_at_demux_eof)
{
	(void)m;
	(void)stop_at_demux_eof;
	prepare_calls++;
	return prepare_succeeds;
}
static bool mp_media_prepare_frames(mp_media_t *m) { return prepare_frames(m, m->pause); }
static void mp_media_next_video(mp_media_t *m, bool preload)
{
	(void)m;
	(void)preload;
	video_calls++;
}
static void mp_media_tempo_reset(mp_media_t *m) { (void)m; }
static void mp_media_read_ahead_reclaim(mp_media_t *m) { (void)m; }
static void apply_speed(mp_media_t *m, int speed) { (void)m; (void)speed; }
static int64_t mp_media_get_next_min_pts(mp_media_t *m) { return m->v.frame_pts; }
static void reset_ts(mp_media_t *m) { (void)m; }
static void publish_frame(void *opaque, void *frame)
{
	*(void **)opaque = frame;
}

#include "seek-under-test.h"

#define REQUIRE(condition) do { \
	if (!(condition)) { \
		fprintf(stderr, "Seek contract failed at line %d: %s\n", __LINE__, #condition); \
		exit(1); \
	} \
} while (0)

int main(void)
{
	/* Stream zero can be artwork. Seek with the selected playback time base. */
	AVStream artwork = {0, {1, 90000}};
	AVStream audio = {1, {1, 48000}};
	AVStream video = {2, {1, 1000}};
	AVStream *streams[] = {&artwork, &audio, &video};
	AVIOContext io = {-123, 1};
	AVFormatContext format = {8000000, 0, streams, &io};
	mp_media_t media = {
		.fmt = &format, .a = {&audio, 7, 0}, .v = {&video, 9, 0},
		.has_audio = true, .has_video = true, .is_local_file = true,
		.seek_next_ts = true, .pause = true, .eof = true,
		.terminal_packet_corrupt = true,
		.completed = true,
		.reported_position_us = 2000000,
		.read_clock = {.elapsed_ns = 3000},
		.v_preload_cb = &format,
	};

	seek_result = -1;
	media.v.frame_ready = true;
	REQUIRE(handle_seek(&media, 4000000) == MP_SEEK_REJECTED);
	REQUIRE(media.v.frame_ready && media.reported_position_us == 2000000);
	REQUIRE(media.a.packets == 7 && media.v.packets == 9);
	REQUIRE(media.a.flushes == 0 && media.v.flushes == 0);
	REQUIRE(!media.seek_next_ts && media.eof && media.terminal_packet_corrupt && media.completed);
	REQUIRE(prepare_calls == 0 && video_calls == 0);
	REQUIRE(io.error == -123 && io.eof_reached == 1);
	REQUIRE(media.read_clock.elapsed_ns == 3000);

	seek_result = 0;
	media.seek_next_ts = true;
	REQUIRE(handle_seek(&media, 4000000) == MP_SEEK_APPLIED);
	REQUIRE(!media.eof && !media.terminal_packet_corrupt && !media.completed);
	REQUIRE(io.error == 0 && io.eof_reached == 0);
	REQUIRE(solin_read_take_delay(&media.read_clock, 0) == 0);
	REQUIRE(media.mutex == 0);
	REQUIRE(media.a.packets == 0 && media.v.packets == 0);
	REQUIRE(media.a.flushes == 1 && media.v.flushes == 1);
	REQUIRE(selected_stream == video.index && selected_target == 4000);
	REQUIRE(prepare_calls == 1 && video_calls == 1);

	media.has_video = false;
	media.eof = true;
	REQUIRE(handle_seek(&media, 2000000) == MP_SEEK_APPLIED);
	REQUIRE(!media.eof);
	REQUIRE(selected_stream == audio.index && selected_target == 96000);
	REQUIRE(media.a.flushes == 2 && media.v.flushes == 1);
	REQUIRE(prepare_calls == 1);

	format.start_time = 5000000;
	REQUIRE(handle_seek(&media, 7000000) == MP_SEEK_APPLIED);
	REQUIRE(selected_target == 336000);
	REQUIRE(media.reported_position_us == 2000000);
	REQUIRE(seek_to(&media, 7500000));
	REQUIRE(media.reported_position_us == 2000000);

	format.duration = AV_NOPTS_VALUE;
	REQUIRE(handle_seek(&media, 123) == MP_SEEK_APPLIED);
	REQUIRE(selected_target == 123);

	/* A backward keyframe seek must discard video preroll and clip the first
	 * audio frame at the same timestamp, including at the unity playback rate. */
	AVFrame frame = {48000, 1000};
	media.v.frame_pts = media.a.frame_pts = 7000000000;
	media.v.frame_ready = media.a.frame_ready = true;
	media.a.frame = &frame;
	REQUIRE(prepare_trimmed_start(&media, 7005000));
	REQUIRE(!media.v.frame_ready && media.a.frame_ready && media.tempo_frame_offset == 240);

	/* Playing and paused seeks share the same trim boundary. A frame that
	 * spans it remains visible for the portion within the clip. */
	format.duration = 8000000;
	media.has_video = true;
	media.pause = false;
	media.start_offset_us = 2005000;
	media.v.frame_ready = true;
	media.v.next_pts = 7500000000;
	media.tempo_frame_offset = 0;
	REQUIRE(handle_seek(&media, 7000000) == MP_SEEK_APPLIED);
	REQUIRE(media.v.frame_ready && media.v.frame_pts == 7005000000);
	REQUIRE(media.reported_position_us == 2005000 && media.tempo_frame_offset == 240);

	/* EOF is an exclusive boundary with no frame, including while paused. */
	void *visible_frame = &frame;
	media.v_cb = publish_frame;
	media.opaque = &visible_frame;
	media.obsframe.data[0] = &frame;
	media.pause = true;
	const int64_t previous_seek = selected_target;
	REQUIRE(handle_seek(&media, 14000000) == MP_SEEK_APPLIED);
	REQUIRE(visible_frame == NULL && media.obsframe.data[0] == NULL);
	REQUIRE(!media.a.frame_ready && !media.v.frame_ready && media.eof);
	REQUIRE(media.reported_position_us == 8000000 && media.next_pts_ns == 13000000000);
	REQUIRE(selected_target == previous_seek);
	prepare_succeeds = false;
	REQUIRE(handle_seek(&media, 8000000) == MP_SEEK_FAILED);
	REQUIRE(media.reported_position_us == 8000000);

	video.time_base = (AVRational){1, 2};
	REQUIRE(seek_to(&media, 6800000));
	REQUIRE(selected_target == 13);
	media.start_offset_us = 0;
	REQUIRE(seek_to(&media, 6800000));
	REQUIRE(selected_target == 14);
	puts("Seek contract qualified");
	return 0;
}
