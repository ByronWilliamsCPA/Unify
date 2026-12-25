"""A small in-process stand-in for the Google Cloud Storage JSON API.

It answers the few calls the artifact store makes over real HTTP on 127.0.0.1, so the
client library's own request shapes, paging, checksums and error handling are tested.

Example:
    with FakeGcs("rag-pipeline-dev") as gcs:
        gcs.put("rag-pipeline-dev", "t/03-docling-dom/DoclingDOM.json", b"{}")
        store = GcsArtifactStore(gcs.client(), "rag-pipeline-{env}", 5.0, ("dev",))
"""

from __future__ import annotations

import base64
import contextlib
import gzip
import json
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import TYPE_CHECKING, Any, Self, cast
from urllib.parse import parse_qsl, unquote, urlsplit

import google_crc32c
import requests
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage

if TYPE_CHECKING:
    from collections.abc import Callable


def crc32c(data: bytes) -> str:
    """Checksum in the encoding GCS uses.

    Args:
        data (bytes): Content to sum.

    Returns:
        str: Base64 of the big-endian CRC32C.
    """
    return base64.b64encode(google_crc32c.Checksum(data).digest()).decode()


@dataclass(frozen=True)
class Request:
    """One request the fake received."""

    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    @property
    def kind(self) -> str:
        """Which API call this was: list, stat, download or upload."""
        if self.path.startswith("/download/"):
            return "download"
        if self.path.startswith("/upload/"):
            return "upload"
        return "list" if self.path.endswith("/o") else "stat"


@dataclass(frozen=True)
class _Object:
    data: bytes
    content_type: str
    content_encoding: str = ""


class FakeGcs:
    """Buckets in memory, served over HTTP while the context is open.

    Attributes:
        buckets (dict[str, dict[str, _Object]]): Objects per bucket and name.
        requests (list[Request]): Everything received, in order.
        page_size (int): Most names returned by one list call.
        after_stat (Callable[[], None] | None): Runs once, after the next metadata
            read, to stage a change between two calls.
        corrupt_downloads (bool): Send a checksum that does not match the content.
    """

    def __init__(self, *buckets: str, page_size: int = 1000) -> None:
        self.buckets: dict[str, dict[str, _Object]] = {name: {} for name in buckets}
        self.requests: list[Request] = []
        self.page_size = page_size
        self.after_stat: Callable[[], None] | None = None
        self.corrupt_downloads = False
        self._failures: list[int] = []
        self._sessions: dict[str, tuple[str, str, str]] = {}
        self._lock = Lock()
        self._server = _Server(self)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Self:
        Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()

    def client(self) -> storage.Client:
        """Build a real client that talks to this fake, ignoring any proxy.

        Returns:
            storage.Client: Anonymous client.
        """
        session = requests.Session()
        session.trust_env = False
        return storage.Client(
            project="test",
            credentials=AnonymousCredentials(),
            client_options={"api_endpoint": self.url},
            _http=session,
        )

    def put(
        self, bucket: str, name: str, data: bytes, *, gzip_encoded: bool = False
    ) -> None:
        """Store an object directly.

        Args:
            bucket (str): Existing bucket.
            name (str): Object name.
            data (bytes): Content as a reader should see it.
            gzip_encoded (bool): Keep it compressed with ``Content-Encoding: gzip``.
        """
        stored = gzip.compress(data) if gzip_encoded else data
        encoding = "gzip" if gzip_encoded else ""
        self.buckets[bucket][name] = _Object(stored, "application/json", encoding)

    def data(self, bucket: str, name: str) -> bytes:
        """Return the stored bytes of an object.

        Args:
            bucket (str): Bucket.
            name (str): Object name.

        Returns:
            bytes: The content as stored.
        """
        return self.buckets[bucket][name].data

    def content_type(self, bucket: str, name: str) -> str:
        """Return the stored content type of an object.

        Args:
            bucket (str): Bucket.
            name (str): Object name.

        Returns:
            str: The content type.
        """
        return self.buckets[bucket][name].content_type

    def fail(self, status: int, *, times: int = 1) -> None:
        """Answer the next requests with an error status.

        Args:
            status (int): HTTP status to send.
            times (int): How many requests to fail.
        """
        self._failures.extend([status] * times)

    def handle(self, request: Request) -> tuple[int, dict[str, str], bytes]:
        """Answer one request.

        Args:
            request (Request): What arrived.

        Returns:
            tuple[int, dict[str, str], bytes]: Status, headers and body.
        """
        # The library reads bucket metadata on a background thread to label traces.
        # Object-only IAM refuses it, and counting it would make tests racy.
        if request.path.startswith("/storage/v1/b/") and "/o" not in request.path:
            return _error(403)
        with self._lock:
            self.requests.append(request)
            if self._failures:
                return _error(self._failures.pop(0))
            try:
                return self._route(request)
            except KeyError:
                return _error(404)

    def _route(self, request: Request) -> tuple[int, dict[str, str], bytes]:
        parts = request.path.strip("/").split("/")
        if parts[:2] == ["upload", "session"]:
            bucket, name, content_type = self._sessions.pop(parts[2])
            return self._store(bucket, name, _Object(request.body, content_type))
        if parts[0] == "upload":
            return self._upload(parts[4], request)
        # [download/]storage/v1/b/{bucket}/o[/{name}]
        download = parts[0] == "download"
        parts = parts[1:] if download else parts
        bucket = parts[3]
        if len(parts) == 5:
            return self._list(bucket, request.query)
        name = unquote(parts[5])
        stored = self.buckets[bucket][name]
        if download:
            return self._download(stored)
        response = _json(_resource(bucket, name, stored))
        if self.after_stat is not None:
            change, self.after_stat = self.after_stat, None
            change()
        return response

    def _list(
        self, bucket: str, query: dict[str, str]
    ) -> tuple[int, dict[str, str], bytes]:
        prefix = query.get("prefix", "")
        names = sorted(n for n in self.buckets[bucket] if n.startswith(prefix))
        start = int(query.get("pageToken", "0"))
        end = start + min(self.page_size, int(query.get("maxResults", self.page_size)))
        page: dict[str, Any] = {"items": [{"name": n} for n in names[start:end]]}
        if end < len(names):
            page["nextPageToken"] = str(end)
        return _json(page)

    def _download(self, stored: _Object) -> tuple[int, dict[str, str], bytes]:
        checksum = crc32c(b"other" if self.corrupt_downloads else stored.data)
        headers = {
            "Content-Type": stored.content_type,
            "X-Goog-Hash": f"crc32c={checksum}",
            "X-Goog-Generation": "1",
        }
        if stored.content_encoding:
            headers["Content-Encoding"] = stored.content_encoding
            headers["X-Goog-Stored-Content-Encoding"] = stored.content_encoding
        return 200, headers, stored.data

    def _upload(
        self, bucket: str, request: Request
    ) -> tuple[int, dict[str, str], bytes]:
        _ = self.buckets[bucket]
        if request.query["uploadType"] == "resumable":
            metadata = json.loads(request.body)
            session = str(len(self.requests))
            content_type = request.headers["x-upload-content-type"]
            self._sessions[session] = (bucket, metadata["name"], content_type)
            return 200, {"Location": f"{self.url}/upload/session/{session}"}, b""

        boundary = request.headers["content-type"].split("boundary=")[1].strip('"')
        _, described, media, _ = request.body.split(f"--{boundary}".encode())
        metadata = json.loads(described.split(b"\r\n\r\n", 1)[1])
        head, data = media.removesuffix(b"\r\n").split(b"\r\n\r\n", 1)
        if "crc32c" in metadata and metadata["crc32c"] != crc32c(data):
            return _error(400)
        content_type = head.decode().split(":", 1)[1].strip()
        return self._store(bucket, metadata["name"], _Object(data, content_type))

    def _store(
        self, bucket: str, name: str, stored: _Object
    ) -> tuple[int, dict[str, str], bytes]:
        self.buckets[bucket][name] = stored
        return _json(_resource(bucket, name, stored))


class _Server(ThreadingHTTPServer):
    def __init__(self, fake: FakeGcs) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.fake = fake


def _resource(bucket: str, name: str, stored: _Object) -> dict[str, str]:
    return {
        "bucket": bucket,
        "name": name,
        "size": str(len(stored.data)),
        "generation": "1",
        "contentType": stored.content_type,
        "crc32c": crc32c(stored.data),
    }


def _json(payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()


def _error(status: int) -> tuple[int, dict[str, str], bytes]:
    body = json.dumps({"error": {"code": status, "message": "fake failure"}})
    return status, {"Content-Type": "application/json"}, body.encode()


class _Handler(BaseHTTPRequestHandler):
    def _serve(self) -> None:
        url = urlsplit(self.path)
        length = int(self.headers.get("content-length", "0"))
        status, headers, body = cast("_Server", self.server).fake.handle(
            Request(
                method=self.command,
                path=url.path,
                query=dict(parse_qsl(url.query)),
                headers={key.lower(): value for key, value in self.headers.items()},
                body=self.rfile.read(length),
            )
        )
        # A reader that hit its size limit hangs up before the body is sent.
        with contextlib.suppress(ConnectionError):
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    # The names http.server dispatches to.
    do_GET = do_POST = do_PUT = _serve  # noqa: N815

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Keep test output quiet."""
