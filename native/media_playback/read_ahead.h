/* SPDX-License-Identifier: GPL-3.0-or-later */
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <util/threading.h>

struct mp_media;
struct solin_read_ahead_stage;

/* Compressed media kept ready for decoding, per track. It has to outlast a slow
 * disk or network, and costs little: seconds of packets weigh less than a single
 * decoded frame. The byte limit covers all tracks of one input. */
#define SOLIN_PACKETS_FILE_NS INT64_C(2000000000)
#define SOLIN_PACKETS_NETWORK_NS INT64_C(10000000000)
#define SOLIN_PACKETS_BYTES (INT64_C(162) << 20)

/* Decoded media kept ready for presentation, per track. It has to outlast an
 * ordinary scheduling or decoder stall; the byte limit bounds high-resolution
 * video. */
#define SOLIN_FRAMES_NS INT64_C(250000000)
#define SOLIN_FRAMES_BYTES (INT64_C(64) << 20)
#define SOLIN_FRAMES_MAX 64

struct solin_read_ahead_worker {
	struct mp_media *media;
	const struct solin_read_ahead_stage *stage;
	struct solin_read_ahead_worker *peer; /* gains input or room from each step */
	pthread_t thread;
	os_event_t *wake; /* lent, input or room for this stage, quit */
	bool thread_valid;
	bool busy;
	bool failed;
};

/* The demuxer and the decoders have a single owner at any time: the media
 * thread, or their worker while they are lent. The mutex guards this state, the
 * packet and frame queues and the end of the input, never a read or a decode. */
struct solin_read_ahead {
	pthread_mutex_t mutex;
	struct solin_read_ahead_worker reader;
	struct solin_read_ahead_worker decoder;
	os_event_t *progress; /* wakes the media thread: decoded, failed, idle */
	int64_t packets_ns;
	bool primed; /* the frame queues have filled since they were lent */
	bool lent;
	bool quit;
};

bool mp_media_read_ahead_init(struct mp_media *m);
bool mp_media_read_ahead_start(struct mp_media *m);
void mp_media_read_ahead_stop(struct mp_media *m);
void mp_media_read_ahead_free(struct mp_media *m);

/* Whether the workers own the input, and whether they are being retired. */
bool mp_media_read_ahead_lent(struct mp_media *m);
bool mp_media_read_ahead_quitting(struct mp_media *m);

/* Transfers ownership. Reclaiming waits for the read and decode in progress and
 * keeps what is already queued, which only an accepted seek discards. */
void mp_media_read_ahead_lend(struct mp_media *m);
void mp_media_read_ahead_reclaim(struct mp_media *m);

/* Makes the next frame of every track presentable, waiting for the workers when
 * there is none. `primed` also waits for the frame queues to fill, as does running
 * out of frames afterwards. Returns false once a worker has failed and a track has
 * nothing left to present. */
bool mp_media_read_ahead_take(struct mp_media *m, bool primed);
