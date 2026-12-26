/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <util/platform.h>
#include <util/threading.h>

static int observed_receive(AVCodecContext *codec, AVFrame *frame);
static int controlled_read(AVFormatContext *format, AVPacket *packet);

/* The shipped workers, scheduler and FFmpeg decoder run on their own threads.
 * Control input and decoder progress at the FFmpeg boundary. */
#define avcodec_receive_frame observed_receive
#include <media-playback/decode.c>
#undef avcodec_receive_frame
#define av_read_frame controlled_read
#include <media-playback/media.c>
#undef av_read_frame

enum { FRAME_MS = 100, SPEED = 200, BLOCKED_PACKET = 8, TIMEOUT_MS = 5000 };

/* Long inputs play the clip several times over. A decoder may hold back a frame
 * per thread, up to 16, so these packets lie beyond what decoding ahead reads. */
enum { CLIP_PACKETS = 20, LONG_PACKETS = 100, DISTANT_PACKET = 22, LARGE_PACKET = 32 << 20 };

enum input { COMPLETE, FAILING, BLOCKED };

static struct {
	mp_media_t media;
	enum input input;
	const char *name;
	void (*first_frame)(mp_media_t *media);
	long blocked_packet;
	bool repeated, large;
	volatile long decoded, packets, presented, buffering, blocked;
	long expected_ahead, outlasts;
	int64_t refilled_ns;
	bool after_buffering, undecoded;
	int64_t seek_ms, first_after_seek_ms;
	volatile bool release, failed, hold_decoder;
	os_event_t *decoded_event, *blocked_event, *buffering_event, *finished;
} run;

#define REQUIRE(condition) do { \
	if (!(condition)) { \
		fprintf(stderr, "Read-ahead contract '%s', %ld decoded, %ld presented, line %d: %s\n", run.name, \
			run.decoded, run.presented, __LINE__, #condition); \
		exit(1); \
	} \
} while (0)

static int observed_receive(AVCodecContext *codec, AVFrame *frame)
{
	if (os_atomic_exchange_bool(&run.hold_decoder, false)) {
		REQUIRE(os_event_timedwait(run.buffering_event, TIMEOUT_MS) == 0);
		REQUIRE(os_atomic_load_long(&run.presented) == os_atomic_load_long(&run.decoded));
	}
	int result = avcodec_receive_frame(codec, frame);
	if (result == 0) {
		os_atomic_inc_long(&run.decoded);
		os_event_signal(run.decoded_event);
	}
	return result;
}

static int controlled_read(AVFormatContext *format, AVPacket *packet)
{
	const long number = os_atomic_load_long(&run.packets);
	if (run.input != COMPLETE && number == run.blocked_packet) {
		if (run.input == FAILING)
			return AVERROR(EIO);
		os_atomic_set_long(&run.blocked, 1);
		os_event_signal(run.blocked_event);
		/* A network protocol waits like this, polling for cancellation. */
		while (!os_atomic_load_bool(&run.release)) {
			if (format->interrupt_callback.callback(format->interrupt_callback.opaque))
				return AVERROR_EXIT;
			os_sleep_ms(1);
		}
	}
	const long clip = run.repeated && number < LONG_PACKETS ? number / CLIP_PACKETS : 0;
	if (clip && number % CLIP_PACKETS == 0)
		REQUIRE(av_seek_frame(format, 0, 0, AVSEEK_FLAG_BACKWARD) >= 0);
	int result = av_read_frame(format, packet);
	if (result < 0)
		return result;
	os_atomic_inc_long(&run.packets);
	int64_t offset = av_rescale_q(clip * CLIP_PACKETS * FRAME_MS, (AVRational){1, 1000},
				      format->streams[packet->stream_index]->time_base);
	packet->dts += offset;
	packet->pts += offset;
	if (run.large && number >= DISTANT_PACKET)
		REQUIRE(av_grow_packet(packet, LARGE_PACKET) == 0);
	return result;
}

static void present(void *opaque, struct obs_source_frame *frame)
{
	mp_media_t *media = opaque;
	if (!frame)
		return;
	long presented = os_atomic_inc_long(&run.presented);
	if (presented == 1 && run.first_frame)
		run.first_frame(media);
	if (run.buffering && !run.after_buffering) {
		pthread_mutex_lock(&media->read_ahead.mutex);
		run.refilled_ns = media->v.queued_ns;
		pthread_mutex_unlock(&media->read_ahead.mutex);
		run.after_buffering = true;
	}
	if (run.outlasts && presented == run.outlasts)
		os_event_signal(run.finished);

	/* Presentation is held here: only another thread can still decode. */
	while (presented < BLOCKED_PACKET && os_atomic_load_long(&run.decoded) < presented + run.expected_ahead)
		REQUIRE(os_event_timedwait(run.decoded_event, TIMEOUT_MS) == 0);
	/* Queued frames, the one pending and the one inside the decoder. */
	REQUIRE(run.seek_ms || run.decoded - presented <= SOLIN_FRAMES_NS / 1000000 / FRAME_MS + 3);

	if (run.seek_ms && presented == 3)
		mp_media_seek(media, run.seek_ms);
	if (run.seek_ms && presented == 4)
		run.first_after_seek_ms = media->v.frame_pts / 1000000;
}

/* Presentation is held while these wait for the reader to settle. */
static void settle(mp_media_t *media, bool (*settled)(mp_media_t *))
{
	struct solin_read_ahead *ahead = &media->read_ahead;
	for (;;) {
		pthread_mutex_lock(&ahead->mutex);
		bool done = !ahead->reader.busy && settled(media);
		pthread_mutex_unlock(&ahead->mutex);
		if (done)
			return;
		REQUIRE(os_event_timedwait(ahead->progress, TIMEOUT_MS) == 0);
	}
}

static bool time_limited(mp_media_t *media)
{
	return mp_decode_packets_ns(&media->v) >= SOLIN_PACKETS_FILE_NS;
}

static bool byte_limited(mp_media_t *media)
{
	return media->v.packet_bytes >= SOLIN_PACKETS_BYTES;
}

static bool complete(mp_media_t *media)
{
	return media->eof;
}

static bool reader_failed(mp_media_t *media)
{
	return media->read_ahead.reader.failed;
}

static void hold_decode_after_failure(mp_media_t *media)
{
	/* Let presentation drain its reserve while the decoder still owns a packet
	 * from before the read error. Only a new underrun may release it. */
	settle(media, reader_failed);
	os_event_reset(run.buffering_event);
	os_atomic_set_bool(&run.hold_decoder, true);
}

static void expect_time_limit(mp_media_t *media)
{
	settle(media, time_limited);
	REQUIRE(!media->eof && mp_decode_packets_ns(&media->v) <= SOLIN_PACKETS_FILE_NS + FRAME_MS * 1000000);
}

static void expect_byte_limit(mp_media_t *media)
{
	settle(media, byte_limited);
	REQUIRE(!media->eof && media->v.packet_bytes < SOLIN_PACKETS_BYTES + 2 * (int64_t)LARGE_PACKET);
}

static void expect_everything(mp_media_t *media)
{
	settle(media, complete);
	REQUIRE(run.packets == LONG_PACKETS);
}

static void expect_blocked(mp_media_t *media)
{
	(void)media;
	REQUIRE(os_event_timedwait(run.blocked_event, TIMEOUT_MS) == 0);
}

static void buffering(void *opaque, bool waiting)
{
	(void)opaque;
	if (waiting) {
		os_atomic_inc_long(&run.buffering);
		os_event_signal(run.buffering_event);
	}
}

static void stopped(void *opaque, bool error)
{
	const mp_media_t *media = opaque;
	run.failed = error;
	run.undecoded = media->v.packets.size != 0;
	os_event_signal(run.finished);
}

/* Opening the media starts reading, so a scenario is complete before it. */
static void begin(const char *name, enum input input)
{
	os_event_destroy(run.decoded_event);
	os_event_destroy(run.blocked_event);
	os_event_destroy(run.buffering_event);
	os_event_destroy(run.finished);
	memset(&run, 0, sizeof(run));
	run.name = name;
	run.input = input;
	run.blocked_packet = BLOCKED_PACKET;
	os_event_t **events[] = {&run.decoded_event, &run.blocked_event, &run.buffering_event, &run.finished};
	for (size_t i = 0; i < 4; i++)
		REQUIRE(os_event_init(events[i], OS_EVENT_TYPE_AUTO) == 0);
}

static void open_media(const char *path)
{
	const struct mp_media_info info = {
		.opaque = &run.media,
		.v_cb = present,
		.stop_cb = stopped,
		.buffer_cb = buffering,
		.path = path,
		.speed = SPEED,
		.buffering = 1,
		.is_local_file = true,
	};
	REQUIRE(mp_media_init(&run.media, &info));
}

static void play(const char *path)
{
	open_media(path);
	mp_media_play(&run.media, false, false);
}

static void finish(void)
{
	REQUIRE(os_event_timedwait(run.finished, TIMEOUT_MS) == 0);
	mp_media_free(&run.media);
}

int main(int argc, char **argv)
{
	REQUIRE(argc == 2);
	const char *path = argv[1];

	begin("retires unused", COMPLETE);
	open_media(path);
	mp_media_free(&run.media);

	begin("decodes while presentation is busy", COMPLETE);
	run.expected_ahead = 2;
	play(path);
	finish();
	REQUIRE(!run.failed && run.buffering == 0);
	const long total = run.presented;
	REQUIRE(total == run.decoded && total > 10);

	begin("presents queued frames before a failure", FAILING);
	play(path);
	finish();
	REQUIRE(run.failed && run.presented == run.decoded);

	begin("decodes what precedes a failure", FAILING);
	run.blocked_packet = CLIP_PACKETS - 1;
	run.first_frame = hold_decode_after_failure;
	play(path);
	finish();
	REQUIRE(!run.hold_decoder && run.after_buffering);
	REQUIRE(run.failed && !run.undecoded && run.presented == run.decoded);

	begin("resumes complete after a blocked input", BLOCKED);
	play(path);
	REQUIRE(os_event_timedwait(run.buffering_event, TIMEOUT_MS) == 0);
	REQUIRE(run.presented == run.decoded && run.buffering == 1);
	os_atomic_set_bool(&run.release, true);
	finish();
	REQUIRE(!run.failed && run.presented == total);

	begin("abandons a blocked input", BLOCKED);
	play(path);
	REQUIRE(os_event_timedwait(run.blocked_event, TIMEOUT_MS) == 0);
	mp_media_free(&run.media);

	begin("discards queued frames on seek", COMPLETE);
	/* A keyframe: untrimmed seeks start at the one before the target. */
	run.seek_ms = 1200;
	play(path);
	finish();
	REQUIRE(!run.failed && run.first_after_seek_ms == run.seek_ms);

	begin("limits what it reads from a file", COMPLETE);
	run.repeated = true;
	run.first_frame = expect_time_limit;
	run.outlasts = 1;
	play(path);
	finish();

	/* Any protocol other than a plain file counts as a network. */
	char remote[1024];
	REQUIRE(snprintf(remote, sizeof(remote), "async:%s", path) < (int)sizeof(remote));
	begin("reads further from a network", COMPLETE);
	run.repeated = true;
	run.first_frame = expect_everything;
	run.outlasts = 1;
	play(remote);
	finish();

	begin("limits the memory of large packets", COMPLETE);
	run.repeated = run.large = true;
	run.first_frame = expect_byte_limit;
	run.outlasts = 1;
	play(remote);
	finish();

	begin("outlasts a blocked input and refills before resuming", BLOCKED);
	run.repeated = true;
	run.blocked_packet = DISTANT_PACKET;
	run.first_frame = expect_blocked;
	run.outlasts = 5;
	play(path);
	REQUIRE(os_event_timedwait(run.finished, TIMEOUT_MS) == 0);
	REQUIRE(!run.release && run.buffering == 0);
	REQUIRE(os_event_timedwait(run.buffering_event, TIMEOUT_MS) == 0);
	run.outlasts = run.presented + 1;
	os_atomic_set_bool(&run.release, true);
	finish();
	REQUIRE(run.refilled_ns >= SOLIN_FRAMES_NS);

	puts("Read-ahead contracts qualified");
	return 0;
}
