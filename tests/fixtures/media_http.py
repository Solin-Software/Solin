"""Loopback HTTP origins for media playback and extraction tests."""

from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import ssl
from threading import Event, Lock, Thread
import time

from tests._http import ThreadingLoopbackHTTPServer


@contextmanager
def serve_clip(
    path: Path, *, disconnect_once: bool = False, accept_ranges: bool = True,
    disconnect_after: Event | None = None, requests: list[int] | None = None,
    disconnect_offsets: list[int] | None = None,
    reject_reconnections: Event | None = None,
    abort_requests: Event | None = None,
    stall_after: Event | None = None,
    stalled: Event | None = None,
    release_read: Event | None = None,
    chunk_origin: int | None = None,
    stall_offset: int | None = None,
) -> Iterator[str]:
    data = path.read_bytes()
    if stall_offset is not None:
        assert not accept_ranges and stall_after is None, "A fixed stall requires a sequential read"
        assert 0 < stall_offset < len(data), "A fixed stall must split the response body"
        assert stalled is not None and release_read is not None, "A fixed stall requires both events"
    disconnected = Event()
    request_lock = Lock()
    latest_request = 0

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            nonlocal latest_request
            start, end = 0, len(data) - 1
            byte_range = self.headers.get("Range") if accept_ranges else None
            if byte_range is not None:
                unit, interval = byte_range.split("=", 1)
                assert unit == "bytes"
                first, last = interval.split("-", 1)
                start = int(first or 0)
                end = min(int(last) if last else end, end)
            with request_lock:
                latest_request += 1
                request_number = latest_request
                if requests is not None:
                    requests.append(start)
            if disconnected.is_set() and reject_reconnections is not None and reject_reconnections.is_set():
                self.send_error(503, "Origin unavailable")
                return
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.end_headers()
                return
            self.send_response(206 if byte_range is not None else 200)
            self.send_header("Content-Type", "video/x-msvideo")
            if accept_ranges:
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if byte_range is not None:
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.end_headers()
            if abort_requests is not None and abort_requests.is_set():
                # Accept the range reopen but fail its read, exercising optional
                # rewind/preload after a fully consumed, successful playback.
                self.close_connection = True
                return
            try:
                if (
                    (disconnect_once and not disconnected.is_set())
                    or stall_after is not None
                    or stall_offset is not None
                ):
                    # Pace the transfer so the decoder can consume it while the
                    # origin controls when the current read runs out of bytes.
                    pacing_started = time.monotonic()
                    paced_from = start
                    origin = start if chunk_origin is None else chunk_origin
                    offset = start
                    while offset <= end:
                        # An explicit payload origin can put disconnects between
                        # complete codec packets, without relying on corruption.
                        boundary = origin + ((offset - origin) // 4096 + 1) * 4096
                        cut = min(boundary, end + 1)
                        if stall_offset is not None and offset < stall_offset:
                            cut = min(cut, stall_offset)
                        self.wfile.write(data[offset:cut])
                        self.wfile.flush()
                        with request_lock:
                            stall_this_read = (
                                stall_after is not None and stall_after.is_set()
                                and request_number == latest_request
                            )
                            interrupt_this_read = (
                                disconnect_after is not None and disconnect_after.is_set()
                                and request_number == latest_request and not disconnected.is_set()
                            )
                            if interrupt_this_read:
                                disconnected.set()
                        if cut == stall_offset or stall_this_read:
                            assert stalled is not None and release_read is not None
                            stalled.set()
                            waiting_for_release = not release_read.is_set()
                            if not release_read.wait(15):
                                return
                            # Deliberate starvation must not buy a catch-up burst.
                            if waiting_for_release:
                                pacing_started = time.monotonic()
                                paced_from = offset
                        if interrupt_this_read:
                            if disconnect_offsets is not None:
                                disconnect_offsets.append(cut)
                            self.close_connection = True
                            return
                        if cut <= end:
                            # Account for send overhead and delayed wakeups instead
                            # of adding them to every block's nominal 10 ms budget.
                            deadline = pacing_started + (cut - paced_from) / 409600
                            remaining = deadline - time.monotonic()
                            if remaining > 0:
                                time.sleep(remaining)
                        offset = cut
                    return
                self.wfile.write(data[start:end + 1])
            except ConnectionError:
                # Decoder rebuild/teardown can cancel an HTTP read in progress.
                return

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingLoopbackHTTPServer(Handler)
    thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/{path.name}"
    finally:
        if release_read is not None:
            release_read.set()
        if disconnect_after is not None:
            disconnect_after.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive(), "The fixture HTTP server did not terminate"


@contextmanager
def serve_media_payload(
    payload: bytes,
    *,
    stalled: bool = False,
    seekable: bool = True,
    tls_context: ssl.SSLContext | None = None,
):
    stopped = Event()
    requested = Event()
    totals = {"bytes": 0, "ranges": 0}
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):  # noqa: N802 - HTTP handler contract
            requested.set()
            if stalled:
                stopped.wait(5)
                return
            if self.path == "/unavailable":
                self.send_error(503)
                return
            if self.path == "/missing":
                self.send_error(404)
                return
            if self.path.startswith("/status/"):
                self.send_error(int(self.path.rsplit("/", 1)[1]))
                return
            start, end = 0, len(payload) - 1
            requested_range = self.headers.get("Range", "")
            if seekable and requested_range.startswith("bytes="):
                raw_start, raw_end = requested_range.removeprefix("bytes=").split("-", 1)
                start = int(raw_start or 0)
                end = min(end, int(raw_end)) if raw_end else end
                with lock:
                    totals["ranges"] += 1
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(payload)}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Content-Type", "video/mp4")
            if seekable:
                self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            try:
                for offset in range(start, end + 1, 4096):
                    if stopped.is_set():
                        break
                    chunk = payload[offset : min(offset + 4096, end + 1)]
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    with lock:
                        totals["bytes"] += len(chunk)
                    # Bound kernel prefetch so a tiny thumbnail read does not
                    # accidentally transmit the whole padded fixture on loopback.
                    stopped.wait(0.002)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # Cancellation and seeks close the previous HTTP connection.

    server = ThreadingLoopbackHTTPServer(Handler)
    if tls_context is not None:
        server.socket = tls_context.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        scheme = "https" if tls_context is not None else "http"
        yield f"{scheme}://127.0.0.1:{server.server_port}", totals, requested
    finally:
        stopped.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()
