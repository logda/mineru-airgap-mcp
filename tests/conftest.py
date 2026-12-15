import pytest

from mcp_server import mineru_client


class FakeResponse:
    def __init__(self, status, body, headers=None):
        self.status = status
        self._body = body
        self._pos = 0
        self.headers = headers or {}

    def read(self, size=None):
        end = len(self._body) if size is None else min(self._pos + size, len(self._body))
        chunk = self._body[self._pos:end]
        self._pos = end
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """按 (请求方法, 完整地址) 返回预设响应，并记录发出的请求。"""

    def __init__(self):
        self.routes = {}
        self.calls = []

    def open(self, request, timeout=None):
        headers = {k.lower(): v for k, v in request.header_items()}
        self.calls.append((request.get_method(), request.full_url, headers, request.data))
        route = self.routes.get((request.get_method(), request.full_url))
        if isinstance(route, BaseException):
            raise route
        if route is None:
            return FakeResponse(404, b'{"error":{"code":"not_found","message":"no route"}}')
        return FakeResponse(*route)


@pytest.fixture
def http(monkeypatch):
    opener = FakeOpener()
    monkeypatch.setattr(mineru_client, "OPENER", opener)
    return opener


@pytest.fixture
def source_http(monkeypatch):
    from mcp_server import file_source

    opener = FakeOpener()
    monkeypatch.setattr(file_source, "build_opener", lambda *handlers: opener)
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["93.184.216.34"])
    return opener


@pytest.fixture
def oss_http(monkeypatch):
    from mcp_server import oss_client

    opener = FakeOpener()
    monkeypatch.setattr(oss_client, "OPENER", opener)
    return opener
