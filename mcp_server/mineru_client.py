"""MinerU 异步任务接口的轻量客户端，只依赖标准库。"""
import json
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 600

# 固定直连，不读取 http_proxy 等环境变量。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class MineruError(Exception):
    def __init__(self, status, code, message):
        super().__init__(f"{code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class MineruClient:
    def __init__(self, api_url="http://api:8000", api_key=""):
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key

    def tiers(self):
        data = self._json("GET", self.api_url + "/v1/tiers").get("data")
        if isinstance(data, dict):
            return list(data)
        return [t if isinstance(t, str) else t.get("tier") or t.get("name") or t.get("id") for t in data or []]

    def create_task(self, file_name, data, tier, page_range, output_formats):
        payload = {"files": [{"file_name": file_name, "bytes": len(data)}], "output_formats": output_formats}
        if tier:
            payload["tier"] = tier
        if page_range:
            payload["page_range"] = page_range
        created = self._json("POST", self.api_url + "/v1/tasks", json.dumps(payload).encode(),
                             {"Content-Type": "application/json"})
        for file in created.get("files") or []:
            upload = file.get("upload") or {}
            if upload.get("url"):
                self._request("PUT", self.absolute(upload["url"]), data, upload.get("headers") or {})
        return created

    def get_task(self, task_id):
        return self._json("GET", self.api_url + "/v1/tasks/" + urllib.parse.quote(task_id, safe=""))

    def download(self, url):
        status, data = self._request("GET", self.absolute(url))
        if status >= 300:
            raise self._error(status, data)
        return data

    def absolute(self, url):
        return urllib.parse.urljoin(self.api_url + "/", url)

    def _json(self, method, url, body=None, headers=None):
        status, data = self._request(method, url, body, headers)
        if status >= 300:
            raise self._error(status, data)
        return json.loads(data)

    def _request(self, method, url, body=None, headers=None):
        merged = dict(headers or {})
        if self.api_key:
            merged.setdefault("Authorization", "Bearer " + self.api_key)
        request = urllib.request.Request(url, data=body, headers=merged, method=method)
        try:
            with OPENER.open(request, timeout=TIMEOUT) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
        except urllib.error.URLError as error:
            raise MineruError(0, "connection_failed", str(error.reason)) from None

    @staticmethod
    def _error(status, data):
        try:
            error = json.loads(data).get("error")
        except (ValueError, AttributeError):
            error = None
        if not isinstance(error, dict):
            error = {"message": error} if isinstance(error, str) else {}
        return MineruError(status, error.get("code") or f"http_{status}",
                           error.get("message") or data.decode("utf-8", "replace"))
