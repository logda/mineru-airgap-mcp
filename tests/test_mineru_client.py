import pytest

from mcp_server.mineru_client import MineruClient, MineruError

BASE = "http://api:8000"


def test_tiers_returns_list(http):
    http.routes[("GET", BASE + "/v1/tiers")] = (200, b'{"data":["flash","basic"]}')

    assert MineruClient(BASE).tiers() == ["flash", "basic"]


def test_tiers_accepts_object(http):
    http.routes[("GET", BASE + "/v1/tiers")] = (200, b'{"data":{"flash":{},"basic":{}}}')

    assert MineruClient(BASE).tiers() == ["flash", "basic"]


def test_tiers_accepts_id_objects(http):
    http.routes[("GET", BASE + "/v1/tiers")] = (200, b'{"data":[{"id":"flash"},{"id":"basic"}]}')

    assert MineruClient(BASE).tiers() == ["flash", "basic"]


def test_create_task_uploads_when_url_given(http):
    http.routes[("POST", BASE + "/v1/tasks")] = (200, b'{"task_id":"job_1","files":[{"upload":{"url":"/v1/tasks/job_1/upload","headers":{"x-test-token":"abc"}}}]}')
    http.routes[("PUT", BASE + "/v1/tasks/job_1/upload")] = (200, b'{}')

    created = MineruClient(BASE).create_task("a.pdf", b"%PDF", None, None, ["default"])

    assert created["task_id"] == "job_1"
    assert [c[0] for c in http.calls] == ["POST", "PUT"]
    assert http.calls[1][2]["x-test-token"] == "abc"
    assert http.calls[1][3] == b"%PDF"


def test_create_task_without_upload_url(http):
    http.routes[("POST", BASE + "/v1/tasks")] = (200, b'{"task_id":"job_1","files":[{}]}')

    MineruClient(BASE).create_task("a.pdf", b"%PDF", "basic", "1-5", ["default", "docx"])

    assert len(http.calls) == 1
    body = http.calls[0][3].decode()
    assert '"file_name": "a.pdf"' in body and '"bytes": 4' in body
    assert '"tier": "basic"' in body and '"page_range": "1-5"' in body
    assert '"output_formats": ["default", "docx"]' in body


def test_api_key_sent_as_bearer(http):
    http.routes[("GET", BASE + "/v1/tiers")] = (200, b'{"data":["flash"]}')

    MineruClient(BASE, api_key="k").tiers()

    assert http.calls[0][2]["authorization"] == "Bearer k"


def test_error_raises_mineru_error(http):
    http.routes[("POST", BASE + "/v1/tasks")] = (
        400, b'{"error":{"code":"invalid_request","message":"tier not enabled","param":"tier"}}')

    with pytest.raises(MineruError) as info:
        MineruClient(BASE).create_task("a.pdf", b"%PDF", "standard", None, ["default"])

    assert info.value.status == 400
    assert info.value.code == "invalid_request"
    assert info.value.message == "tier not enabled"


def test_download_accepts_relative_url(http):
    http.routes[("GET", BASE + "/v1/tasks/job_1/result")] = (200, b"PK\x05\x06")

    assert MineruClient(BASE).download("/v1/tasks/job_1/result") == b"PK\x05\x06"
