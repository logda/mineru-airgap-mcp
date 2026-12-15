import base64
import io
import json
import zipfile

import pytest
from starlette.testclient import TestClient

from mcp_server import file_source, server
from mcp_server.file_source import UrlError
from mcp_server.mineru_client import MineruError

MARKDOWN = "# 标题\n\n正文\n"
TOKEN = {"Authorization": "Bearer secret"}


def make_zip(markdown=MARKDOWN):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("markdown.md", markdown)
        archive.writestr("structured_content.json", "{}")
    return buffer.getvalue()


class FakeMineru:
    def __init__(self, state="completed", markdown=MARKDOWN, error=None):
        self.state = state
        self.markdown = markdown
        self.created = []
        self.error = error

    def tiers(self):
        return ["flash", "basic"]

    def create_task(self, file_name, data, tier, page_range, output_formats):
        if self.error:
            raise self.error
        self.created.append((file_name, data, tier, page_range, output_formats))
        return {"task_id": "job_1", "files": [{}]}

    def get_task(self, task_id):
        return {"files": [{"status": self.state, "result_url": "/v1/tasks/job_1/result"}]}

    def download(self, url):
        return make_zip(self.markdown)


def call(client, name, arguments=None, headers=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": arguments or {}}}
    response = client.post("/mcp", json=payload, headers={"Accept": "application/json, text/event-stream",
                                                         **(headers or {})})
    if response.status_code != 200:
        return response.status_code, None
    body = response.json()
    assert "error" not in body, body
    assert not body["result"].get("isError"), body["result"]["content"][0]["text"]
    return 200, json.loads(body["result"]["content"][0]["text"])


def make_client(tmp_path, mineru=None, api_key="", **kwargs):
    settings = {"output_dir": str(tmp_path), "max_file_mb": 20, **kwargs}
    return TestClient(server.build_app(mineru or FakeMineru(), api_key=api_key, **settings))


def patch_download(monkeypatch, data=b"%PDF-from-url", error=None):
    calls = []

    def fake(url, max_bytes, allow_private=False):
        calls.append((url, max_bytes, allow_private))
        if error:
            raise error
        return data

    monkeypatch.setattr(server, "download_url", fake)
    return calls


def test_list_tiers(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "list_tiers")

    assert status == 200 and result == {"tiers": ["flash", "basic"]}


def test_parse_document_base64(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_name": "a.pdf",
                                                         "tier": "flash"})

    assert status == 200
    assert result["status"] == "completed" and result["error"] is None
    assert result["markdown"] == MARKDOWN and result["markdown_truncated"] is False
    assert "markdown.md" in result["files"] and "structured_content.json" in result["files"]
    assert result["output_zip"].endswith("job_1.zip")


def test_parse_document_rejects_invalid_base64(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "parse_document", {"file_base64": "***", "file_name": "a.pdf"})

    assert result["status"] == "error" and result["error"]["code"] == "invalid_params"


def test_parse_document_over_limit_returns_error(tmp_path):
    mineru = FakeMineru()
    data = base64.b64encode(b"x" * (2 * 1024 * 1024)).decode()

    with make_client(tmp_path, mineru, max_file_mb=1) as client:
        status, result = call(client, "parse_document", {"file_base64": data, "file_name": "a.pdf"})

    assert result["status"] == "error" and "MCP_MAX_FILE_MB" in result["error"]["message"]
    assert mineru.created == []


def test_parse_document_requires_one_source(tmp_path):
    mineru = FakeMineru()
    with make_client(tmp_path, mineru) as client:
        both = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_url": "https://h/a.pdf"})[1]
        neither = call(client, "parse_document", {"file_name": "a.pdf"})[1]

    assert both["status"] == neither["status"] == "error"
    assert both["error"]["code"] == neither["error"]["code"] == "invalid_params"
    assert mineru.created == []


def test_parse_document_from_url_derives_file_name(tmp_path, monkeypatch):
    calls = patch_download(monkeypatch)
    mineru = FakeMineru()
    with make_client(tmp_path, mineru) as client:
        status, result = call(client, "parse_document", {"file_url": "https://h/docs/a.pdf?sig=1"})

    assert status == 200 and result["status"] == "completed"
    assert calls == [("https://h/docs/a.pdf?sig=1", 20 * 1024 * 1024, False)]
    assert mineru.created[0][:2] == ("a.pdf", b"%PDF-from-url")


def test_parse_document_url_uses_given_file_name(tmp_path, monkeypatch):
    patch_download(monkeypatch)
    mineru = FakeMineru()
    with make_client(tmp_path, mineru) as client:
        call(client, "parse_document", {"file_url": "https://h/", "file_name": "b.pdf"})

    assert mineru.created[0][0] == "b.pdf"


def test_parse_document_url_rejects_private_host(tmp_path, monkeypatch):
    # 只替换网络层，保留 download_url 里真实的地址校验
    class NoRequest:
        def open(self, *args, **kwargs):
            raise AssertionError("被拒绝的地址不应发起请求")

    monkeypatch.setattr(file_source, "build_opener", lambda *handlers: NoRequest())
    with make_client(tmp_path) as client:
        literal = call(client, "parse_document", {"file_url": "http://127.0.0.1/a.pdf"})[1]
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["10.0.0.5"])
    with make_client(tmp_path) as client:
        resolved = call(client, "parse_document", {"file_url": "http://minio.internal/a.pdf"})[1]

    assert literal["error"]["code"] == resolved["error"]["code"] == "url_not_allowed"


def test_parse_document_url_allows_private_when_enabled(tmp_path, monkeypatch):
    calls = patch_download(monkeypatch)
    with make_client(tmp_path, allow_private_url=True) as client:
        status, result = call(client, "parse_document", {"file_url": "http://10.0.0.5/a.pdf"})

    assert status == 200 and result["status"] == "completed"
    assert calls == [("http://10.0.0.5/a.pdf", 20 * 1024 * 1024, True)]


def test_parse_document_url_without_file_name(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "parse_document", {"file_url": "https://h/bucket/"})

    assert result["error"]["code"] == "invalid_params" and "file_name" in result["error"]["message"]


def test_parse_document_url_error_keeps_code(tmp_path, monkeypatch):
    patch_download(monkeypatch, error=UrlError("file_too_large", "文件超过 20 MB"))
    with make_client(tmp_path) as client:
        status, result = call(client, "parse_document", {"file_url": "https://h/a.pdf"})

    assert result == {"status": "error", "error": {"code": "file_too_large", "message": "文件超过 20 MB"}}


def test_parse_document_timeout_returns_task_id(tmp_path):
    with make_client(tmp_path, FakeMineru(state="running")) as client:
        status, result = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_name": "a.pdf",
                                                         "wait_seconds": 0})

    assert result["status"] == "running" and result["task_id"] == "job_1"


def test_parse_document_failed_task_reports_error(tmp_path):
    mineru = FakeMineru(state="failed")
    mineru.get_task = lambda task_id: {"files": [{"status": "failed", "error": {"code": "parse_failed"}}]}

    with make_client(tmp_path, mineru) as client:
        status, result = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_name": "a.pdf"})

    assert result["status"] == "failed" and result["error"] == {"code": "parse_failed"}


def test_parse_document_tier_rejected(tmp_path):
    mineru = FakeMineru(error=MineruError(400, "invalid_request", "tier not enabled"))

    with make_client(tmp_path, mineru) as client:
        status, result = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_name": "a.pdf",
                                                         "tier": "standard"})

    assert result["status"] == "error"
    assert result["error"] == {"code": "invalid_request", "message": "tier not enabled"}


def test_parse_document_truncates_markdown(tmp_path):
    with make_client(tmp_path, markdown_chars=5) as client:
        status, result = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_name": "a.pdf"})

    assert len(result["markdown"]) == 5 and result["markdown_truncated"] is True


def test_get_task_completed_saves_zip(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "get_task", {"task_id": "job_1"})

    assert result["status"] == "completed"
    assert (tmp_path / "job_1.zip").read_bytes() == make_zip()


def test_get_task_rejects_path_characters(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "get_task", {"task_id": "../../etc/passwd"})

    assert result["status"] == "error" and result["error"]["code"] == "invalid_params"


def test_auth_enabled_rejects_missing_token(tmp_path):
    with make_client(tmp_path, api_key="secret") as client:
        assert client.post("/mcp", json={}).status_code == 401
        assert client.post("/mcp", json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_auth_enabled_accepts_token(tmp_path):
    with make_client(tmp_path, api_key="secret") as client:
        status, result = call(client, "list_tiers", headers=TOKEN)

    assert status == 200 and result["tiers"] == ["flash", "basic"]


def test_auth_disabled_allows(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "list_tiers")

    assert status == 200


def test_accepts_remote_host_header(tmp_path):
    with make_client(tmp_path) as client:
        status, result = call(client, "list_tiers", headers={"Host": "10.0.0.5:8004"})

    assert status == 200 and result["tiers"] == ["flash", "basic"]