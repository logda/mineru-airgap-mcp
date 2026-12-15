import http.client
import io
import urllib.error
import urllib.request

import pytest

from mcp_server import file_source
from mcp_server.file_source import (RedirectValidator, UrlError, download_url, ensure_allowed, file_name_from_url,
                                    is_public_ip, resolve_host)

MB = 1024 * 1024
PUBLIC = "https://files.example.com/a.pdf"


@pytest.mark.parametrize("address, expected", [
    ("93.184.216.34", True), ("2400:3200::1", True),
    ("127.0.0.1", False), ("10.0.0.5", False), ("192.168.1.1", False), ("172.16.0.1", False),
    ("169.254.169.254", False), ("0.0.0.0", False), ("224.0.0.1", False), ("100.64.0.1", False),
    ("::1", False), ("fe80::1", False), ("fc00::1", False), ("::ffff:127.0.0.1", False),
])
def test_is_public_ip(address, expected):
    assert is_public_ip(address) is expected


def test_file_name_from_url():
    assert file_name_from_url("https://h/bucket/a%20b.pdf?X-Amz-Signature=abc") == "a b.pdf"
    assert file_name_from_url("https://h/bucket/") is None
    assert file_name_from_url("https://h/bucket/..") is None


def test_resolve_host_wraps_dns_failure(monkeypatch):
    def boom(*args, **kwargs):
        raise file_source.socket.gaierror(8, "nodename nor servname provided")

    monkeypatch.setattr(file_source.socket, "getaddrinfo", boom)
    with pytest.raises(UrlError) as caught:
        resolve_host("nope.invalid", 443)
    assert caught.value.code == "url_unreachable" and "nope.invalid" in caught.value.message


@pytest.mark.parametrize("url", ["ftp://h/a.pdf", "file:///etc/passwd", "http:///a.pdf", "http://h:abc/a.pdf"])
def test_ensure_allowed_rejects_malformed(url):
    with pytest.raises(UrlError) as caught:
        ensure_allowed(url)
    assert caught.value.code == "invalid_params"


def test_ensure_allowed_rejects_private_literal():
    with pytest.raises(UrlError) as caught:
        ensure_allowed("http://169.254.169.254/latest/meta-data")
    assert caught.value.code == "url_not_allowed"


def test_ensure_allowed_rejects_private_resolution(monkeypatch):
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["93.184.216.34", "10.0.0.5"])
    with pytest.raises(UrlError) as caught:
        ensure_allowed("https://files.example.com/a.pdf")
    assert caught.value.code == "url_not_allowed"


def test_ensure_allowed_skips_dns_for_ip_literal(monkeypatch):
    def boom(host, port):
        raise AssertionError("IP 字面量不应做 DNS 解析")

    monkeypatch.setattr(file_source, "resolve_host", boom)
    ensure_allowed("http://[::ffff:93.184.216.34]/a.pdf")


def test_ensure_allowed_private_opt_in(monkeypatch):
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["10.0.0.5"])
    ensure_allowed("http://minio.internal/a.pdf", allow_private=True)
    with pytest.raises(UrlError):
        ensure_allowed("http://minio.internal/a.pdf")


def test_redirect_validator_rejects_private_target(monkeypatch):
    monkeypatch.setattr(file_source, "resolve_host",
                        lambda host, port: ["10.0.0.5"] if host == "minio.internal" else ["93.184.216.34"])
    handler = RedirectValidator()
    request = urllib.request.Request(PUBLIC)
    with pytest.raises(UrlError) as caught:
        handler.redirect_request(request, None, 302, "Found", {}, "http://minio.internal/a.pdf")
    assert caught.value.code == "url_not_allowed"
    forwarded = handler.redirect_request(request, None, 302, "Found", {}, "https://cdn.example.com/a.pdf")
    assert forwarded.full_url == "https://cdn.example.com/a.pdf"


def test_download_url_returns_body(source_http):
    source_http.routes[("GET", PUBLIC)] = (200, b"%PDF-1.4", {})
    assert download_url(PUBLIC, 20 * MB) == b"%PDF-1.4"
    assert source_http.calls[0][0] == "GET"


def test_download_url_rejects_content_length_over_limit(source_http):
    source_http.routes[("GET", PUBLIC)] = (200, b"", {"Content-Length": str(2 * MB + 1)})
    with pytest.raises(UrlError) as caught:
        download_url(PUBLIC, 2 * MB)
    assert caught.value.code == "file_too_large" and "2 MB" in caught.value.message


def test_download_url_stops_when_stream_exceeds_limit(source_http):
    class EndlessResponse:
        status = 200
        headers = {}

        def __init__(self):
            self.read_bytes = 0

        def read(self, size=None):
            size = size or file_source.CHUNK
            self.read_bytes += size
            return b"x" * size

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    response = EndlessResponse()
    source_http.open = lambda request, timeout=None: response
    with pytest.raises(UrlError) as caught:
        download_url(PUBLIC, 1 * MB)
    assert caught.value.code == "file_too_large"
    assert response.read_bytes < 2 * MB


def test_download_url_accepts_body_at_limit(source_http):
    source_http.routes[("GET", PUBLIC)] = (200, b"x" * (2 * MB), {})
    assert len(download_url(PUBLIC, 2 * MB)) == 2 * MB


def test_download_url_http_error(source_http):
    source_http.routes[("GET", PUBLIC)] = urllib.error.HTTPError(PUBLIC, 404, "Not Found", {}, io.BytesIO(b"nope"))
    with pytest.raises(UrlError) as caught:
        download_url(PUBLIC, 20 * MB)
    assert caught.value.code == "http_404"


def test_download_url_connection_failed(source_http):
    source_http.routes[("GET", PUBLIC)] = urllib.error.URLError("connection refused")
    with pytest.raises(UrlError) as caught:
        download_url(PUBLIC, 20 * MB)
    assert caught.value.code == "url_unreachable" and "connection refused" in caught.value.message


def test_download_url_checks_before_requesting(source_http):
    with pytest.raises(UrlError) as caught:
        download_url("http://127.0.0.1/a.pdf", 20 * MB)
    assert caught.value.code == "url_not_allowed" and source_http.calls == []


@pytest.mark.parametrize("error", [
    ConnectionResetError("connection reset"),
    http.client.IncompleteRead(b"partial"),
    http.client.RemoteDisconnected("Remote end closed connection without response"),
])
def test_download_url_wraps_read_errors(source_http, error):
    source_http.routes[("GET", PUBLIC)] = error
    with pytest.raises(UrlError) as caught:
        download_url(PUBLIC, 20 * MB)
    assert caught.value.code == "url_unreachable" and caught.value.message
