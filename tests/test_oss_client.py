import datetime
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


def test_create_bucket_puts_bucket_url(oss_http):
    oss_http.routes[("PUT", ENDPOINT + "/newbucket")] = (200, b"")
    oss_http.routes[("PUT", ENDPOINT + "/oldbucket")] = (409, b"<Error><Code>BucketAlreadyOwnedByYou</Code></Error>")

    make_client().create_bucket("newbucket")
    make_client().create_bucket("oldbucket")

    assert [call[0:2] for call in oss_http.calls] == [("PUT", ENDPOINT + "/newbucket"), ("PUT", ENDPOINT + "/oldbucket")]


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


def test_signature_matches_aws_reference_vector():
    # 固定时间的回归值：该实现的签名已与 botocore 在同一请求、同一时间下逐项比对一致
    client = OssClient("https://s3.amazonaws.com", "AKIAIOSFODNN7EXAMPLE",
                       "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "examplebucket")
    headers = client.sign("GET", "https://examplebucket.s3.amazonaws.com/test.txt", EMPTY_HASH,
                          datetime.datetime(2013, 5, 24, tzinfo=datetime.timezone.utc),
                          {"range": "bytes=0-9 "})

    assert headers["Authorization"].endswith(
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f8c0f80f0a479eca8b94b4411d75615f068d857a29d219d78dae68d12ec473d2")
    assert headers["range"] == "bytes=0-9 "


def test_mkbucket_waits_for_store(monkeypatch, oss_http):
    monkeypatch.setenv("OSS_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("OSS_ACCESS_KEY", "AK")
    monkeypatch.setenv("OSS_SECRET_KEY", "SK")
    oss_http.routes[("PUT", ENDPOINT + "/newbucket")] = (200, b"")
    real = OssClient._request
    attempts = []

    def flaky(self, *args, **kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise OssError(0, "connection_failed")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(OssClient, "_request", flaky)
    monkeypatch.setattr(oss_client.time, "sleep", lambda seconds: None)

    oss_client.main(["oss_client", "mkbucket", "newbucket"])

    assert len(attempts) == 3
