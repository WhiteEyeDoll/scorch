"""A local HTTP server every provider's real SDK can talk to, with a neutral
view of each request and answer, for the rules every provider keeps; JSON
answers; and a wait that records its delays instead of sleeping.

It runs the standard library's threaded server, so the shared suites import
no provider's transport. A provider's harness, in its own support module,
answers its own requests (``ChangeCase``, ``ShareCase`` in builtins.py).
"""

import json
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from pydantic import Field

from scorch.models import Record, StringMap, empty_map


class Request(Record):
    """One request the server received: what a harness answers by."""

    method: str
    # The path with its query string, as sent.
    path: str
    # The headers, by their names in lower case.
    headers: StringMap = Field(default_factory=empty_map, repr=False)
    body: bytes = Field(default=b"", repr=False)


class Answer(Record):
    """What the server sends back."""

    status: int = 200
    headers: StringMap = Field(default_factory=empty_map)
    body: bytes = Field(default=b"", repr=False)


type Respond = Callable[[Request], Answer]


def json_answer(body: object, status: int = 200, **headers: str) -> Answer:
    """``body`` as a JSON answer, with ``headers`` beside its content type."""
    return Answer(
        status=status,
        headers={"Content-Type": "application/json", **headers},
        body=json.dumps(body).encode(),
    )


class RecordedWaits:
    """A wait that returns at once and records each delay it was asked for."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def _handler(respond: Respond) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        # Answers go out at once instead of waiting on the client's
        # delayed acknowledgement, some 40 ms a request.
        disable_nagle_algorithm = True

        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            request = Request(
                method=self.command,
                path=self.path,
                headers={name.lower(): value for name, value in self.headers.items()},
                body=self.rfile.read(length),
            )
            answer = respond(request)
            self.send_response(answer.status)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(answer.body)))
            self.end_headers()
            self.wfile.write(answer.body)

        def do_GET(self) -> None:
            self._answer()

        def do_POST(self) -> None:
            self._answer()

        def do_PATCH(self) -> None:
            self._answer()

        def do_DELETE(self) -> None:
            self._answer()

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    return Handler


@contextmanager
def local_server(respond: Respond) -> Generator[str]:
    """Serve ``respond`` on a free loopback port; yields the root address,
    ending in ``/``."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(respond))
    # A short poll, so that shutting down takes no noticeable time.
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
