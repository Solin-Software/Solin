/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Bounded read-ahead and decode-ahead for finite playback in the private media source. */
#include "read_ahead.h"

#include "media-playback/media-playback.h"
#include "media-playback/media.h"

#include <errno.h>
#include <string.h>
#include <util/platform.h>

/* A pipeline step. `pending` runs under the mutex and returns the tracks that
 * have both work and room; `step` runs outside it, as the owner of its input. */
struct solin_read_ahead_stage {
	const char *name;
	unsigned (*pending)(mp_media_t *m);
	bool (*step)(mp_media_t *m, unsigned tracks);
};

enum { VIDEO = 1 << 0, AUDIO = 1 << 1 };

static void selected_tracks(mp_media_t *m, struct mp_decode *tracks[2])
{
	tracks[0] = m->has_video ? &m->v : NULL;
	tracks[1] = m->has_audio ? &m->a : NULL;
}

static bool has_frame_room(const struct mp_decode *d)
{
	if (d->drained)
		return false;
	if (!d->decoded.size)
		return true;
	return d->queued_ns < SOLIN_FRAMES_NS && d->queued_bytes < SOLIN_FRAMES_BYTES &&
	       d->decoded.size / sizeof(struct mp_frame) < SOLIN_FRAMES_MAX;
}

static unsigned pending_reads(mp_media_t *m)
{
	struct mp_decode *tracks[2];
	int64_t bytes = 0;
	bool room = false;

	if (m->eof)
		return 0;
	selected_tracks(m, tracks);
	for (size_t i = 0; i < 2; i++) {
		if (!tracks[i])
			continue;
		/* Interleaving can place a track's next packet beyond any limit. */
		if (!tracks[i]->packets.size)
			return true;
		bytes += tracks[i]->packet_bytes;
		room |= mp_decode_packets_ns(tracks[i]) < m->read_ahead.packets_ns;
	}
	return room && bytes < SOLIN_PACKETS_BYTES;
}

static bool read_step(mp_media_t *m, unsigned tracks)
{
	(void)tracks;
	return mp_media_read_next(m);
}

static unsigned pending_decodes(mp_media_t *m)
{
	struct mp_decode *tracks[2];
	unsigned pending = 0;

	selected_tracks(m, tracks);
	for (size_t i = 0; i < 2; i++) {
		struct mp_decode *d = tracks[i];
		if (d && has_frame_room(d) && (d->packet_pending || d->packets.size || m->eof))
			pending |= 1u << i;
	}
	return pending;
}

static bool decode_step(mp_media_t *m, unsigned tracks)
{
	bool decoded = (!(tracks & VIDEO) || mp_decode_next(&m->v)) && (!(tracks & AUDIO) || mp_decode_next(&m->a));
	os_event_signal(m->read_ahead.progress);
	return decoded;
}

static const struct solin_read_ahead_stage read_stage = {"mp_read_thread", pending_reads, read_step};
static const struct solin_read_ahead_stage decode_stage = {"mp_decode_thread", pending_decodes, decode_step};

static void *run_stage(void *opaque)
{
	struct solin_read_ahead_worker *worker = opaque;
	mp_media_t *m = worker->media;
	struct solin_read_ahead *ahead = &m->read_ahead;

	os_set_thread_name(worker->stage->name);
	pthread_mutex_lock(&ahead->mutex);
	while (!ahead->quit) {
		unsigned tracks = ahead->lent && !worker->failed ? worker->stage->pending(m) : 0;
		worker->busy = tracks != 0;
		pthread_mutex_unlock(&ahead->mutex);
		if (!tracks) {
			os_event_signal(ahead->progress);
			os_event_wait(worker->wake);
			pthread_mutex_lock(&ahead->mutex);
			continue;
		}
		bool done = worker->stage->step(m, tracks);
		os_event_signal(worker->peer->wake);
		pthread_mutex_lock(&ahead->mutex);
		worker->failed = !done;
	}
	worker->busy = false;
	pthread_mutex_unlock(&ahead->mutex);
	return NULL;
}

bool mp_media_read_ahead_init(mp_media_t *m)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	ahead->reader = (struct solin_read_ahead_worker){.media = m, .stage = &read_stage, .peer = &ahead->decoder};
	ahead->decoder = (struct solin_read_ahead_worker){.media = m, .stage = &decode_stage, .peer = &ahead->reader};
	return pthread_mutex_init(&ahead->mutex, NULL) == 0 &&
	       os_event_init(&ahead->reader.wake, OS_EVENT_TYPE_AUTO) == 0 &&
	       os_event_init(&ahead->decoder.wake, OS_EVENT_TYPE_AUTO) == 0 &&
	       os_event_init(&ahead->progress, OS_EVENT_TYPE_AUTO) == 0;
}

static bool start_worker(struct solin_read_ahead_worker *worker)
{
	worker->thread_valid = pthread_create(&worker->thread, NULL, run_stage, worker) == 0;
	return worker->thread_valid;
}

static void join_worker(struct solin_read_ahead_worker *worker)
{
	if (!worker->thread_valid)
		return;
	os_event_signal(worker->wake);
	pthread_join(worker->thread, NULL);
	worker->thread_valid = false;
}

bool mp_media_read_ahead_start(mp_media_t *m)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	const char *protocol = avio_find_protocol_name(m->path);
	ahead->packets_ns = !protocol || strcmp(protocol, "file") == 0 ? SOLIN_PACKETS_FILE_NS
								       : SOLIN_PACKETS_NETWORK_NS;
	return start_worker(&ahead->reader) && start_worker(&ahead->decoder);
}

void mp_media_read_ahead_stop(mp_media_t *m)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	pthread_mutex_lock(&ahead->mutex);
	ahead->quit = true;
	pthread_mutex_unlock(&ahead->mutex);
	join_worker(&ahead->reader);
	join_worker(&ahead->decoder);
	ahead->lent = false;
}

void mp_media_read_ahead_free(mp_media_t *m)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	os_event_destroy(ahead->reader.wake);
	os_event_destroy(ahead->decoder.wake);
	os_event_destroy(ahead->progress);
	pthread_mutex_destroy(&ahead->mutex);
}

bool mp_media_read_ahead_lent(mp_media_t *m)
{
	pthread_mutex_lock(&m->read_ahead.mutex);
	bool lent = m->read_ahead.lent;
	pthread_mutex_unlock(&m->read_ahead.mutex);
	return lent;
}

bool mp_media_read_ahead_quitting(mp_media_t *m)
{
	pthread_mutex_lock(&m->read_ahead.mutex);
	bool quit = m->read_ahead.quit;
	pthread_mutex_unlock(&m->read_ahead.mutex);
	return quit;
}

void mp_media_read_ahead_lend(mp_media_t *m)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	pthread_mutex_lock(&ahead->mutex);
	bool lend = !ahead->lent && ahead->reader.thread_valid && ahead->decoder.thread_valid;
	if (lend) {
		ahead->lent = true;
		ahead->primed = false;
		ahead->reader.failed = ahead->decoder.failed = false;
	}
	pthread_mutex_unlock(&ahead->mutex);
	if (lend) {
		os_event_signal(ahead->reader.wake);
		os_event_signal(ahead->decoder.wake);
	}
}

void mp_media_read_ahead_reclaim(mp_media_t *m)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	pthread_mutex_lock(&ahead->mutex);
	ahead->lent = false;
	while (ahead->reader.busy || ahead->decoder.busy) {
		pthread_mutex_unlock(&ahead->mutex);
		os_event_wait(ahead->progress);
		pthread_mutex_lock(&ahead->mutex);
	}
	pthread_mutex_unlock(&ahead->mutex);
}

/* An input failure surfaces only after what was read before it is decoded. */
static bool exhausted(mp_media_t *m)
{
	const struct solin_read_ahead *ahead = &m->read_ahead;
	return ahead->decoder.failed || (ahead->reader.failed && !ahead->decoder.busy && !pending_decodes(m));
}

bool mp_media_read_ahead_take(mp_media_t *m, bool primed)
{
	struct solin_read_ahead *ahead = &m->read_ahead;
	struct mp_decode *tracks[2];
	bool waited = false, notified = false, ready, failed;

	selected_tracks(m, tracks);
	for (;;) {
		bool taken = false;
		ready = true;
		pthread_mutex_lock(&ahead->mutex);
		for (size_t i = 0; i < 2; i++) {
			if (!tracks[i])
				continue;
			taken |= mp_decode_take_locked(tracks[i]);
			ready &= tracks[i]->frame_ready || tracks[i]->eof;
		}
		/* Resuming on the first frame after an underrun would only stall
		 * again on the next one. Starting without a reserve, as a loop
		 * does, is not an underrun. */
		primed |= !ready && ahead->primed;
		bool filled = ready;
		for (size_t i = 0; i < 2 && primed; i++)
			filled &= !tracks[i] || !has_frame_room(tracks[i]);
		if (primed)
			ahead->primed = filled;
		failed = exhausted(m);
		pthread_mutex_unlock(&ahead->mutex);
		if (taken)
			os_event_signal(ahead->decoder.wake);
		if (filled || failed)
			break;

		/* Only running out of decoded media reaches this wait, so the
		 * excess over the presentation interval suspends the clock. */
		if (!waited)
			solin_read_begin(&m->read_clock, os_gettime_ns(), mp_media_clock_running(m));
		waited = true;
		if (notified || !m->buffer_cb) {
			os_event_wait(ahead->progress);
		} else if (os_event_timedwait(ahead->progress, SOLIN_READ_WAIT_NS / 1000000) == ETIMEDOUT) {
			m->buffer_cb(m->opaque, true);
			notified = true;
		}
	}
	if (waited)
		solin_read_end(&m->read_clock, os_gettime_ns());
	return ready;
}
