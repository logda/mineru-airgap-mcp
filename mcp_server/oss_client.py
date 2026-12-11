"""S3 兼容对象存储的读写（阿里云 OSS、MinIO 等），签名用 AWS Signature Version 4，只依赖标准库。"""
import datetime
import hashlib
import hmac
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 600
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

# 固定直连，不读取 http_proxy 等环境变量。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class OssError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def parse_oss_path(oss_path, default_bucket):
    bucket, _, key = oss_path.partition("/")
    if not key:
        return default_bucket, bucket
    return bucket, key


class OssClient:
    def __init__(self, endpoint, access_key, secret_key, bucket, region="us-east-1", path_style=True):
        self.endpoint = endpoint.rstrip("/")
        self.access_key = access_key
        self.secret_key = secret_key
        self.bucket = bucket
        self.region = region
        self.path_style = path_style

    @classmethod
    def from_env(cls):
        endpoint = os.environ.get("OSS_ENDPOINT", "")
        if not endpoint:
            raise OssError(0, "oss_not_configured")
        return cls(endpoint, os.environ.get("OSS_ACCESS_KEY", ""), os.environ.get("OSS_SECRET_KEY", ""),
                   os.environ.get("OSS_BUCKET", ""), os.environ.get("OSS_REGION", "us-east-1"),
                   os.environ.get("OSS_PATH_STYLE", "1") != "0")

    def object_url(self, oss_path):
        bucket, key = parse_oss_path(oss_path, self.bucket)
        parts = urllib.parse.urlsplit(self.endpoint)
        path = "/".join(urllib.parse.quote(part, safe="-_.~") for part in key.split("/"))
        if self.path_style:
            return f"{parts.scheme}://{parts.netloc}/{bucket}/{path}"
        host = parts.netloc
        return f"{parts.scheme}://{bucket}.{host}/{path}"

    def create_bucket(self, bucket):
        # 已存在的存储桶视为成功。
        try:
            self._request("PUT", self.endpoint + "/" + bucket, None)
        except OssError as error:
            if error.code not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                raise

    def get_object(self, oss_path):
        return self._request("GET", self.object_url(oss_path), None)[1]

    def put_object(self, oss_path, data):
        self._request("PUT", self.object_url(oss_path), data)

    def _request(self, method, url, body):
        headers = self.sign(method, url, hashlib.sha256(body or b"").hexdigest())
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with OPENER.open(request, timeout=TIMEOUT) as response:
                status, data = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, data = error.code, error.read()
        except urllib.error.URLError as error:
            raise OssError(0, "connection_failed") from error
        if status >= 300:
            text = data.decode("utf-8", "replace")
            found = re.search(r"<Code>(.*?)</Code>", text)
            raise OssError(status, found.group(1) if found else f"http_{status}")
        return status, data

    def sign(self, method, url, payload_hash, now=None, extra=None):
        now = now or datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        parts = urllib.parse.urlsplit(url)
        headers = {"host": parts.netloc, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
        headers.update(extra or {})
        signed = ";".join(sorted(headers))
        canonical = "\n".join([method, parts.path or "/", "", "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                               signed, payload_hash])
        scope = f"{now:%Y%m%d}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        signature = hmac.new(("AWS4" + self.secret_key).encode(), f"{now:%Y%m%d}".encode(), hashlib.sha256)
        for part in (self.region, "s3", "aws4_request"):
            signature = hmac.new(signature.digest(), part.encode(), hashlib.sha256)
        signature = hmac.new(signature.digest(), to_sign.encode(), hashlib.sha256).hexdigest()
        return {
            **(extra or {}),
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                             f"SignedHeaders={signed}, Signature={signature}",
        }


class OssConfig:
    @staticmethod
    def from_env():
        return OssClient.from_env()


def main(argv):
    if len(argv) == 4 and argv[1] == "put":
        with open(argv[3], "rb") as source:
            OssClient.from_env().put_object(argv[2], source.read())
        print("已上传：", argv[2])
        return
    if len(argv) == 3 and argv[1] == "mkbucket":
        client = OssClient.from_env()
        # 存储服务与 oss-init 同时启动，启动完成前连接会被拒绝，这里等待它就绪
        for attempt in range(30):
            try:
                client.create_bucket(argv[2])
                break
            except OssError as error:
                if error.code != "connection_failed" or attempt == 29:
                    raise
                time.sleep(2)
        print("存储桶已就绪：", argv[2])
        return
    sys.exit("用法：python3 -m mcp_server.oss_client put <存储桶/对象键> <文件>\n"
             "      python3 -m mcp_server.oss_client mkbucket <存储桶>")


if __name__ == "__main__":
    import sys

    main(sys.argv)
