"""A loopback HTTP origin with controllable publication and byte range reads."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread


@dataclass
class Resource:
    data: bytes
    hold: Event | None = None
    extra_length: int = 0
    requests: list[str] = field(default_factory=list)


@contextmanager
def origin(resources: dict[str, Resource]) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self):
            resource = resources.get(self.path)
            if not resource:
                self.send_error(404)
                return
            selection = self.headers.get("Range", "")
            resource.requests.append(selection)
            start = int(selection.removeprefix("bytes=").partition("-")[0]) if selection else 0
            total = len(resource.data)
            self.send_response(206 if selection else 200)
            self.send_header("Accept-Ranges", "bytes")
            if selection:
                self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            self.send_header("Content-Length", str(total - start + resource.extra_length))
            self.end_headers()
            try:
                if resource.hold:
                    self.wfile.write(resource.data[start : start + 1])
                    resource.hold.wait(10)
                    start += 1
                self.wfile.write(resource.data[start:])
            except ConnectionError:
                return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            for item in resources.values():
                if item.hold:
                    item.hold.set()
            server.shutdown()
            thread.join()
