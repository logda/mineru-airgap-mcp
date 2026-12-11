import hashlib
import re

import pytest

from mcp_server import oss_client
from mcp_server.oss_client import OssClient, OssConfig, OssError, parse_oss_path

ENDPOINT = "http://oss:9000"
OBJECT_URL = ENDPOINT + "/docs/a.pdf"
EMPTY_HASH = hashlib.sha256(b"").hexdigest()


def make_client(**kwargs):
    return OssClient(ENDPOINT, "AK", "SK", "docs", **kwargs)


def test_get_object_returns_body(oss_http):
    oss_http.routes[("GET", OBJECT_URL)] = (200, b"%PDF")

    assert make_client().get_object("docs/a.pdf") == b"%PDF"
    assert oss_http.calls[0][2]["x-amz-content-sha256"] == EMPTY_HASH


def test_get_object_404_raises_oss_error(oss_http):
    oss_http.routes[("GET", OBJECT_URL)] = (404, b"<Error><Code>NoSuchKey</Code></Error>")

    with pytest.raises(OssError) as info:
        make_client().get_object("docs/a.pdf")

    assert info.value.status == 404
    assert info.value.code == "NoSuchKey"


def test_put_object_sends_body_hash(oss_http):
    oss_http.routes[("PUT", OBJECT_URL)] = (200, b"")

    make_client().put_object("docs/a.pdf", b"%PDF")

    assert oss_http.calls[0][3] == b"%PDF"
    assert oss_http.calls[0][2]["x-amz-content-sha256"] == hashlib.sha256(b"%PDF").hexdigest()


def test_authorization_header_format(oss_http):
    oss_http.routes[("GET", OBJECT_URL)] = (200, b"")

    make_client().get_object("docs/a.pdf")

    auth = oss_http.calls[0][2]["authorization"]
    assert re.fullmatch(
        r"AWS4-HMAC-SHA256 Credential=AK/\d{8}/us-east-1/s3/aws4_request, "
        r"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=[0-9a-f]{64}", auth)


def test_signature_is_deterministic():
    client = make_client()

    first = client.sign("GET", OBJECT_URL, EMPTY_HASH)
    second = client.sign("GET", OBJECT_URL, EMPTY_HASH)

    assert first["Authorization"] == second["Authorization"]


def test_parse_oss_path_with_bucket():
    assert parse_oss_path("other/a.pdf", "docs") == ("other", "a.pdf")


def test_parse_oss_path_without_bucket():
    assert parse_oss_path("a.pdf", "docs") == ("docs", "a.pdf")


def test_path_style_url():
    assert make_client().object_url("docs/a b.pdf") == ENDPOINT + "/docs/a%20b.pdf"


def test_virtual_host_url():
    assert make_client(path_style=False).object_url("docs/a.pdf") == "http://docs.oss:9000/a.pdf"


def test_from_env_without_endpoint_raises(monkeypatch):
    monkeypatch.delenv("OSS_ENDPOINT", raising=False)

    with pytest.raises(OssError) as info:
        OssConfig.from_env()

    assert info.value.code == "oss_not_configured"


def test_from_env_reads_settings(monkeypatch):
    for name, value in {"OSS_ENDPOINT": ENDPOINT, "OSS_ACCESS_KEY": "AK", "OSS_SECRET_KEY": "SK",
                        "OSS_BUCKET": "docs", "OSS_REGION": "cn-north-1", "OSS_PATH_STYLE": "0"}.items():
        monkeypatch.setenv(name, value)

    client = OssConfig.from_env()

    assert (client.bucket, client.region, client.path_style) == ("docs", "cn-north-1", False)
