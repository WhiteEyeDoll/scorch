"""A local HTTP server every provider's real SDK can talk to, with a neutral
view of each request and answer, for the rules every provider keeps; JSON
answers; and a wait that records its delays instead of sleeping.

It runs the standard library's threaded server, so the shared suites import
no provider's transport. A provider's harness, in its own support module,
answers its own requests (``ChangeCase``, ``ShareCase`` in builtins.py).
"""

import json
import ssl
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


# A certificate authority only the tests know, which signed the certificate
# ``server_tls`` presents for 127.0.0.1; both valid for a century. Its key
# was thrown away, and the server's key protects nothing but this server.
TEST_CA = """\
-----BEGIN CERTIFICATE-----
MIIBmjCCAT+gAwIBAgIUV5ZLTxnq6qmgPyh/j6XcBSmn4GIwCgYIKoZIzj0EAwIw
GTEXMBUGA1UEAwwOU2NvcmNoIFRlc3QgQ0EwIBcNMjYxMjA5MTQyMjQ5WhgPMjEy
NjExMTUxNDIyNDlaMBkxFzAVBgNVBAMMDlNjb3JjaCBUZXN0IENBMFkwEwYHKoZI
zj0CAQYIKoZIzj0DAQcDQgAESArZ52blwKn0yOyqsscIalvOSsF2CG4qwllH7m2w
CoNbDbmn8KExzbbk2IvpK6Fhv9S77rVchF2BqVtawzNbQKNjMGEwDwYDVR0TAQH/
BAUwAwEB/zAOBgNVHQ8BAf8EBAMCAQYwHQYDVR0OBBYEFLsX6JPYBy5bpnh5kh54
GPt3rx48MB8GA1UdIwQYMBaAFLsX6JPYBy5bpnh5kh54GPt3rx48MAoGCCqGSM49
BAMCA0kAMEYCIQCBmEB+5Dr4eR0IarigwO6kHXXNLY2SD4qx0PROsOWM2QIhANg/
xPGS+GOGRla0zj2We8FDHLZLZvy+r1kpVmNn/JpG
-----END CERTIFICATE-----
"""
_SERVER_CERTIFICATE = """\
-----BEGIN CERTIFICATE-----
MIIBujCCAV+gAwIBAgIUL6JHxf85bQxexDO4FD+iRWKYCL4wCgYIKoZIzj0EAwIw
GTEXMBUGA1UEAwwOU2NvcmNoIFRlc3QgQ0EwIBcNMjYxMjA5MTQyMjQ5WhgPMjEy
NjExMTUxNDIyNDlaMBQxEjAQBgNVBAMMCTEyNy4wLjAuMTBZMBMGByqGSM49AgEG
CCqGSM49AwEHA0IABNK93V4aq3r/IrDy3vT2NC3yc6vojl/+C9LA1K5lvaUMm60E
xK05awTU8/HZmS33g41VTr81YxGcy+d4a6MEuUqjgYcwgYQwDwYDVR0RBAgwBocE
fwAAATAMBgNVHRMBAf8EAjAAMBMGA1UdJQQMMAoGCCsGAQUFBwMBMA4GA1UdDwEB
/wQEAwIHgDAdBgNVHQ4EFgQUL/77cb8hLggZdUvtzysDXte/6BwwHwYDVR0jBBgw
FoAUuxfok9gHLlumeHmSHngY+3evHjwwCgYIKoZIzj0EAwIDSQAwRgIhAPEwiQak
q1x/gM4L1lM1bNsgmaUI8/FeQo/cz0AgUWTzAiEAvYZUuMhCyB9422z+Jtrm2Hy4
PSS4Dr7BzfLix/bPQoQ=
-----END CERTIFICATE-----
"""
_SERVER_KEY = """\
-----BEGIN PRIVATE KEY-----
MIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgiHro0NN0ZwDtKwmh
jJt678s+oJUhyEeVXlsBCLOs8wahRANCAATSvd1eGqt6/yKw8t709jQt8nOr6I5f
/gvSwNSuZb2lDJutBMStOWsE1PPx2Zkt94ONVU6/NWMRnMvneGujBLlK
-----END PRIVATE KEY-----
"""


def server_tls(directory: Path) -> ssl.SSLContext:
    """A server context presenting ``TEST_CA``'s certificate for 127.0.0.1,
    with its files written in ``directory``."""
    certificate = directory / "server.pem"
    certificate.write_text(_SERVER_CERTIFICATE + _SERVER_KEY)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(certificate)
    return context


@contextmanager
def local_server(
    respond: Respond, *, tls: ssl.SSLContext | None = None
) -> Generator[str]:
    """Serve ``respond`` on a free loopback port, over ``tls`` when given;
    yields the root address, ending in ``/``."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(respond))
    if tls is not None:
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    # A short poll, so that shutting down takes no noticeable time.
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        scheme = "http" if tls is None else "https"
        yield f"{scheme}://127.0.0.1:{httpd.server_address[1]}/"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
