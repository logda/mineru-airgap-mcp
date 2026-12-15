# MCP 文件输入改为 URL 方式 实施方案

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 MCP `parse_document` 的 `oss_path` 输入方式替换为 `file_url`：调用方把文件放在自己的存储里，只传一个 http/https 地址，MCP 服务下载后交给解析服务；同时删除 OSS 客户端、自带对象存储及其部署配置。

**Architecture:** 新增 `mcp_server/file_source.py`，用标准库做一次带 SSRF 防护和大小限制的 HTTP 下载；`server.py` 的 `load_source` 改为在 `file_base64` 与 `file_url` 之间二选一。不再有任何对象存储凭据，`compose` 只保留 `mcp` 一个服务。

**Tech Stack:** Python 3.12 标准库（`urllib`、`socket`、`ipaddress`）、`mcp==1.30.0`、pytest、docker compose、Makefile。

**Spec:** 无独立 spec。设计决策来自 2026-12-15 的讨论，已完整记录在下方「设计决策」中。

## Global Constraints

- MCP 镜像内的第三方依赖只有 `mcp==1.30.0`；HTTP、DNS、IP 处理只用 Python 标准库。
- 代码风格与现有 `server.py` 一致：中文注释、模块级常量大写、`Failure`/`UrlError` 带 `code` 和 `message`、工具返回值经 `run()` 包装成 `{"status": "error", "error": {"code", "message"}}`，不向客户端抛堆栈。
- `file_base64` 通道的现有行为不变：`tests/test_server.py` 中 `test_parse_document_base64`、`test_parse_document_rejects_invalid_base64`、`test_parse_document_over_limit_returns_error` 等用例保持通过（仅错误提示文案按 Task 2 调整）。
- `MCP_MAX_FILE_MB`（默认 20）同时约束两种通道；URL 通道按下载字节数计。
- 所有 HTTP 直连，不读取 `http_proxy` 等环境变量（沿用 `ProxyHandler({})`）。
- 测试命令统一为 `.venv-mcp/bin/python -m pytest tests -v`（缺少 `.venv-mcp` 时先 `make deps`）。

## 设计决策

### `parse_document` 参数（Task 2 落地）

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `file_base64` | string | 与 `file_url` 二选一 | 文件内容 Base64，须同时传 `file_name` |
| `file_url` | string | 与 `file_base64` 二选一 | 文件的 http/https 下载地址，例如对象存储的预签名链接 |
| `file_name` | string | 条件 | 含扩展名；`file_base64` 时必填，`file_url` 时可省略（从地址路径末段推断，推断不出时报 `invalid_params`） |

### 错误码（在现有基础上替换 OSS 相关三项）

| 错误码 | 说明 |
| --- | --- |
| `invalid_params` | 参数缺失或非法：两种传入方式未二选一、Base64 非法、`file_url` 不是 http/https 或无主机、`file_url` 推断不出文件名 |
| `file_too_large` | 文件超过 `MCP_MAX_FILE_MB`（Base64 解码后或 URL 下载字节数） |
| `url_not_allowed` | `file_url` 的主机解析到回环、内网、链路本地、组播、保留地址，或重定向跳到这类地址 |
| `url_unreachable` | 主机无法解析、连接失败或超时，`message` 带原因 |
| `http_<状态码>` | 下载返回非 2xx，如 `http_404` |
| `invalid_request` | 解析服务拒绝请求（不变） |
| `connection_failed` | 无法连接解析服务（不变） |

### SSRF 防护规则（Task 1 落地）

- 只允许 `http`、`https`；主机为空或端口无法解析时 `invalid_params`。
- 主机是 IP 字面量时直接校验；否则用 `socket.getaddrinfo` 解析，**所有**解析结果都必须是公网地址，否则 `url_not_allowed`。
- 非公网判定：`not ip.is_global` 或 `is_loopback`/`is_link_local`/`is_multicast`/`is_reserved`/`is_unspecified` 任一为真；IPv4 映射地址（`::ffff:a.b.c.d`）按映射后的 IPv4 判定。
- 重定向的每一跳都重新校验（自定义 `HTTPRedirectHandler`），跳到非公网地址时抛 `url_not_allowed`。
- 开关 `MCP_ALLOW_PRIVATE_URL=1` 时跳过 IP 校验（内网部署、调用方存储在 10.x 网段时使用），scheme/主机/端口的格式校验仍然执行。
- 已知限制：先解析再由 `urllib` 建连，存在 DNS rebinding 窗口；本项目 MCP 服务面向可信客户端（建议配合 `MCP_API_KEY`），接受该风险，README 中说明。

### 删除清单

- `mcp_server/oss_client.py`、`tests/test_oss_client.py`、`tests/conftest.py` 的 `oss_http` fixture。
- Makefile：`OSS_ENV`、`mcp-up-bundled` 目标；`EXTRA_IMAGES` 只保留 `$(MCP_IMAGE)`。
- compose：`oss`、`oss-init` 服务，`oss-data` 卷，`mcp-bundled-oss` profile，`OSS_*` 环境变量；`mcp` 服务新增 `MCP_ALLOW_PRIVATE_URL`。
- `.env.example`：整个 OSS 段落与 `OSS_PORT`。
- README 与 API 手册中所有 `oss_path`、OSS、自带存储的描述。

## Review Focus

1. 预签名地址带查询串（`...a.pdf?X-Amz-Signature=abc`）：文件名必须是 `a.pdf`，不能把查询串带进文件名 → Task 1 `test_file_name_from_url`。
2. 公网地址 302 跳到 `169.254.169.254`：必须返回 `url_not_allowed`，不能跟随 → Task 1 `test_redirect_validator_rejects_private_target`。
3. 内网 MinIO 地址（`10.x`、`192.168.x`）在默认配置下被拒，设置 `MCP_ALLOW_PRIVATE_URL=1` 后可用 → Task 2 `test_parse_document_url_rejects_private_host`、`test_parse_document_url_allows_private_when_enabled`。
4. 响应没有 `Content-Length` 且正文超限：必须返回 `file_too_large`，且读取在超限后立即停止，不能把整个正文读进内存 → Task 1 `test_download_url_stops_when_stream_exceeds_limit`。
5. 主机解析失败或连接被拒：返回 `url_unreachable` 并带原因，不能抛堆栈 → Task 1 `test_download_url_unresolvable_host`、`test_download_url_connection_failed`。
6. IPv6 字面量 `http://[::1]/a.pdf` 与映射地址 `::ffff:127.0.0.1` 不能绕过校验 → Task 1 `test_is_public_ip`。

## 执行前注意

工作区当前有未提交改动：`Makefile`（`mcp-up-bundled` 增加变量检查）、`compose.cpu.yaml`/`compose.gpu.yaml`（RustFS 与 `oss-init` 的变量默认值）。这些行全部属于本次要删除的 OSS 自带存储，Task 3 会直接覆盖。执行前请用户确认：先把这三处提交或 stash，或者同意随本次改造一并丢弃。不要在未确认的情况下丢弃。

---

### Task 1: URL 下载模块 `file_source.py`

**Files:**
- Create: `mcp_server/file_source.py`
- Create: `tests/test_file_source.py`
- Modify: `tests/conftest.py`（`FakeResponse.read` 支持分段读取、`FakeOpener` 支持抛异常路由、新增 `source_http` fixture）

**Interfaces:**
- Consumes: 无。
- Produces:
  - `class UrlError(Exception)`，属性 `code: str`、`message: str`，构造 `UrlError(code, message)`
  - `is_public_ip(address: str) -> bool`
  - `resolve_host(host: str, port: int) -> list[str]`（DNS 失败抛 `UrlError("url_unreachable", ...)`）
  - `ensure_allowed(url: str, allow_private: bool = False) -> None`（不合法时抛 `UrlError`）
  - `file_name_from_url(url: str) -> str | None`
  - `class RedirectValidator(urllib.request.HTTPRedirectHandler)`，构造 `RedirectValidator(allow_private=False)`
  - `download_url(url: str, max_bytes: int, allow_private: bool = False) -> bytes`
  - 模块级 `TIMEOUT = 600`、`CHUNK = 65536`、`build_opener`（从 `urllib.request` 导入，测试通过替换它伪造响应）

- [ ] **Step 1: 扩展 `tests/conftest.py` 的测试替身**

`FakeResponse` 增加分段读取（带游标），`FakeOpener` 允许路由值是异常并直接抛出，新增 `source_http` fixture：

```python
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
```

`FakeOpener.open` 在取出 `route` 后增加：

```python
        if isinstance(route, BaseException):
            raise route
```

新增 fixture（放在 `http` 之后、`oss_http` 之前，`oss_http` 由 Task 2 删除）：

```python
@pytest.fixture
def source_http(monkeypatch):
    from mcp_server import file_source

    opener = FakeOpener()
    monkeypatch.setattr(file_source, "build_opener", lambda *handlers: opener)
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["93.184.216.34"])
    return opener
```

- [ ] **Step 2: 写失败测试 `tests/test_file_source.py`**

```python
import urllib.error
import urllib.request

import pytest

from mcp_server import file_source
from mcp_server.file_source import (UrlError, download_url, ensure_allowed, file_name_from_url,
                                    is_public_ip, RedirectValidator, resolve_host)

MB = 1024 * 1024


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
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["10.0.0.5"])
    handler = RedirectValidator()
    request = urllib.request.Request("https://files.example.com/a.pdf")
    with pytest.raises(UrlError) as caught:
        handler.redirect_request(request, None, 302, "Found", {}, "http://minio.internal/a.pdf")
    assert caught.value.code == "url_not_allowed"
    assert handler.redirect_request(request, None, 302, "Found", {},
                                   "https://cdn.example.com/a.pdf").full_url == "https://cdn.example.com/a.pdf"


def test_download_url_returns_body(source_http):
    source_http.routes[("GET", "https://files.example.com/a.pdf")] = (200, b"%PDF-1.4", {})
    assert download_url("https://files.example.com/a.pdf", 20 * MB) == b"%PDF-1.4"
    assert source_http.calls[0][0] == "GET"


def test_download_url_rejects_content_length_over_limit(source_http):
    source_http.routes[("GET", "https://files.example.com/a.pdf")] = (200, b"", {"Content-Length": str(2 * MB + 1)})
    with pytest.raises(UrlError) as caught:
        download_url("https://files.example.com/a.pdf", 2 * MB)
    assert caught.value.code == "file_too_large" and "2 MB" in caught.value.message


def test_download_url_stops_when_stream_exceeds_limit(source_http):
    class CountingResponse:
        status = 200
        headers = {}
        def __init__(self):
            self.read_bytes = 0
        def read(self, size=None):
            self.read_bytes += size or file_source.CHUNK
            return b"x" * (size or file_source.CHUNK)
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
    response = CountingResponse()
    monkeypatch_open = lambda request, timeout=None: response
    source_http.open = monkeypatch_open
    with pytest.raises(UrlError) as caught:
        download_url("https://files.example.com/a.pdf", 1 * MB)
    assert caught.value.code == "file_too_large"
    assert response.read_bytes < 2 * MB


def test_download_url_accepts_body_at_limit(source_http):
    source_http.routes[("GET", "https://files.example.com/a.pdf")] = (200, b"x" * (2 * MB), {})
    assert len(download_url("https://files.example.com/a.pdf", 2 * MB)) == 2 * MB


def test_download_url_http_error(source_http):
    source_http.routes[("GET", "https://files.example.com/a.pdf")] = (404, b"nope", {})
    with pytest.raises(UrlError) as caught:
        download_url("https://files.example.com/a.pdf", 20 * MB)
    assert caught.value.code == "http_404"


def test_download_url_connection_failed(source_http):
    source_http.routes[("GET", "https://files.example.com/a.pdf")] = urllib.error.URLError("connection refused")
    with pytest.raises(UrlError) as caught:
        download_url("https://files.example.com/a.pdf", 20 * MB)
    assert caught.value.code == "url_unreachable" and "connection refused" in caught.value.message


def test_download_url_checks_before_requesting(source_http):
    with pytest.raises(UrlError) as caught:
        download_url("http://127.0.0.1/a.pdf", 20 * MB)
    assert caught.value.code == "url_not_allowed" and source_http.calls == []
```

- [ ] **Step 3: 运行测试确认失败**

Run: `.venv-mcp/bin/python -m pytest tests/test_file_source.py -v`
Expected: 全部 ERROR/FAIL，报 `ModuleNotFoundError: No module named 'mcp_server.file_source'`

- [ ] **Step 4: 实现 `mcp_server/file_source.py`**

模块文档字符串：`"""按 http/https 地址下载文件，带 SSRF 防护和大小限制，只依赖标准库。"""`

常量与导入：`TIMEOUT = 600`、`CHUNK = 65536`；从 `urllib.request` 导入 `build_opener, HTTPRedirectHandler, ProxyHandler, Request`；另导入 `ipaddress`、`socket`、`urllib.error`、`urllib.parse`。

- `UrlError(code, message)`：与 `server.Failure` 同构。
- `is_public_ip(address)`：`ipaddress.ip_address(address.split("%")[0])`（去掉 IPv6 zone id）；若 `getattr(ip, "ipv4_mapped", None)` 则改用映射后的地址；返回 `ip.is_global and not (ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)`。
- `resolve_host(host, port)`：`socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)`，取第 4 项去重后按原顺序返回列表；捕获 `socket.gaierror` 抛 `UrlError("url_unreachable", f"无法解析主机：{host}")`。
- `ensure_allowed(url, allow_private=False)`：
  - `parts = urllib.parse.urlsplit(url)`；`parts.scheme not in ("http", "https")` 或 `not parts.hostname` → `invalid_params`（提示「file_url 必须是完整的 http/https 地址」）。
  - 读取 `parts.port`，捕获 `ValueError` → `invalid_params`（提示「file_url 端口不合法」）。
  - `allow_private` 为真时直接返回。
  - 尝试 `ipaddress.ip_address(host)`：成功则地址列表为 `[host]`；失败则 `resolve_host(host, parts.port or (443 if parts.scheme == "https" else 80))`。
  - 任一地址 `not is_public_ip(...)` → `url_not_allowed`（提示「file_url 不允许访问内网或保留地址；确有需要时设置 MCP_ALLOW_PRIVATE_URL=1」）。
- `file_name_from_url(url)`：取 `urlsplit(url).path` 末段，`unquote` 后 `strip`；结果为空、等于 `.`/`..`、或包含 `/`、`\0` 时返回 `None`，否则返回该字符串。
- `RedirectValidator(HTTPRedirectHandler)`：`__init__` 保存 `allow_private`；`redirect_request(self, req, fp, code, msg, headers, newurl)` 先 `ensure_allowed(newurl, self.allow_private)` 再 `return super().redirect_request(...)`。
- `download_url(url, max_bytes, allow_private=False)`：
  1. `ensure_allowed(url, allow_private)`。
  2. `opener = build_opener(ProxyHandler({}), RedirectValidator(allow_private))`。
  3. `with opener.open(Request(url, method="GET"), timeout=TIMEOUT) as response:` —— `Content-Length` 头能解析成整数且 `> max_bytes` 时抛 `file_too_large`；随后按 `response.read(CHUNK)` 循环累加，累计超过 `max_bytes` 时抛 `file_too_large`（消息 `f"文件超过 {max_bytes / 1048576:g} MB"`）；否则返回 `bytes`。
  4. 捕获 `urllib.error.HTTPError` 抛 `UrlError(f"http_{error.code}", f"下载失败：HTTP {error.code}")`；捕获 `urllib.error.URLError` 抛 `UrlError("url_unreachable", str(error.reason))`。

- [ ] **Step 5: 运行测试确认通过**

Run: `.venv-mcp/bin/python -m pytest tests/test_file_source.py -v`
Expected: 全部 PASS

- [ ] **Step 6: 提交**

```bash
git add mcp_server/file_source.py tests/test_file_source.py tests/conftest.py
git commit -m "feat: add url file source with ssrf guard and size limit"
```

### Task 2: `server.py` 切换到 `file_url`，删除 OSS 客户端

**Files:**
- Modify: `mcp_server/server.py`
- Modify: `tests/test_server.py`
- Delete: `mcp_server/oss_client.py`、`tests/test_oss_client.py`
- Modify: `tests/conftest.py`（删除 `oss_http` fixture）

**Interfaces:**
- Consumes: Task 1 的 `download_url(url, max_bytes, allow_private)`、`file_name_from_url(url)`、`UrlError`。
- Produces:
  - `build_mcp(mineru, output_dir, max_file_mb, markdown_chars=20000, allow_private_url=False)`
  - `build_app(mineru, output_dir, max_file_mb, api_key="", markdown_chars=20000, allow_private_url=False)`
  - 工具 `parse_document(file_base64=None, file_name=None, file_url=None, tier=None, page_range=None, output_formats=None, wait_seconds=600) -> dict`

- [ ] **Step 1: 改写 `tests/test_server.py`**

删除 `from mcp_server.oss_client import OssError`、`FakeOss` 类以及以下用例：`test_parse_document_from_oss`、`test_parse_document_oss_not_configured`、`test_parse_document_oss_missing_object`、`test_parse_document_from_oss_derives_file_name`。新增 `from mcp_server.file_source import UrlError`。

`make_client` 改为不传 `oss`：

```python
def make_client(tmp_path, mineru=None, api_key="", **kwargs):
    settings = {"output_dir": str(tmp_path), "max_file_mb": 20, **kwargs}
    return TestClient(server.build_app(mineru or FakeMineru(), api_key=api_key, **settings))
```

改写 `test_parse_document_requires_one_source`：

```python
def test_parse_document_requires_one_source(tmp_path):
    mineru = FakeMineru()
    with make_client(tmp_path, mineru) as client:
        both = call(client, "parse_document", {"file_base64": "JVBERGY=", "file_url": "https://h/a.pdf"})[1]
        neither = call(client, "parse_document", {"file_name": "a.pdf"})[1]
    assert both["status"] == neither["status"] == "error"
    assert both["error"]["code"] == neither["error"]["code"] == "invalid_params"
    assert mineru.created == []
```

`test_parse_document_over_limit_returns_error` 的断言改为 `"file_url" in result["error"]["message"]`。

新增用例：

```python
def patch_download(monkeypatch, data=b"%PDF-from-url", error=None):
    calls = []
    def fake(url, max_bytes, allow_private=False):
        calls.append((url, max_bytes, allow_private))
        if error:
            raise error
        return data
    monkeypatch.setattr(server, "download_url", fake)
    return calls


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
    calls = patch_download(monkeypatch)
    with make_client(tmp_path) as client:
        literal = call(client, "parse_document", {"file_url": "http://127.0.0.1/a.pdf"})[1]
    monkeypatch.setattr(file_source, "resolve_host", lambda host, port: ["10.0.0.5"])
    with make_client(tmp_path) as client:
        resolved = call(client, "parse_document", {"file_url": "http://minio.internal/a.pdf"})[1]
    assert literal["error"]["code"] == resolved["error"]["code"] == "url_not_allowed"
    assert calls == []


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
```

需要 `from mcp_server import file_source` 以便 monkeypatch `resolve_host`。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv-mcp/bin/python -m pytest tests/test_server.py -v`
Expected: 新增的 `file_url` 用例 FAIL（当前工具的参数校验不接受 `file_url`，响应体带有 `error`，`call` 中的断言失败）

- [ ] **Step 3: 修改 `mcp_server/server.py`**

- 导入：删除 `from mcp_server.oss_client import OssClient, OssError`；新增 `from mcp_server.file_source import UrlError, download_url, file_name_from_url`。
- `build_mcp(mineru, output_dir, max_file_mb, markdown_chars=20000, allow_private_url=False)`（去掉 `oss` 参数）。
- `load_source(file_base64, file_name, file_url)`：
  - `bool(file_base64) == bool(file_url)` → `Failure("invalid_params", "file_base64 和 file_url 必须且只能提供一个")`。
  - `file_url` 分支：`name = file_name or file_name_from_url(file_url)`；`name` 为空 → `Failure("invalid_params", "无法从 file_url 推断文件名，请提供 file_name")`；否则 `return name, download_url(file_url, max_file_mb * 1024 * 1024, allow_private_url)`。
  - Base64 分支保留原逻辑，超限提示改为 `f"文件超过 {max_file_mb:g} MB，请改用 file_url 传入"`。
- `parse(file_base64, file_name, file_url, tier, page_range, output_formats, wait_seconds)` 透传新参数。
- `run()`：`except (Failure, UrlError) as failure:` 合并为一个分支，返回 `{"status": "error", "error": {"code": failure.code, "message": failure.message}}`；删除 `OssError` 分支。
- `parse_document` 工具签名按 Interfaces 替换 `oss_path` 为 `file_url`，docstring 改为：首行「解析一个文档并返回 Markdown。文件通过 file_base64（小文件）或 file_url（大文件）提供，二选一。」，Args 中 `file_name` 说明「文件名，含扩展名；使用 file_base64 时必填，使用 file_url 时可省略」，`file_url` 说明「文件的 http/https 下载地址，例如对象存储的预签名链接；默认只允许公网地址」。
- `build_app(mineru, output_dir, max_file_mb, api_key="", markdown_chars=20000, allow_private_url=False)` 去掉 `oss` 并透传 `allow_private_url`。
- `main()`：删除 `oss = None / if os.environ.get("OSS_ENDPOINT")...` 三行；`build_app(...)` 调用去掉 `oss` 参数，末尾追加 `os.environ.get("MCP_ALLOW_PRIVATE_URL", "0") == "1"`。

- [ ] **Step 4: 删除 OSS 模块及其测试**

删除 `mcp_server/oss_client.py`、`tests/test_oss_client.py`，以及 `tests/conftest.py` 中的 `oss_http` fixture（含其上方空行）。

- [ ] **Step 5: 运行全部测试确认通过**

Run: `.venv-mcp/bin/python -m pytest tests -v`
Expected: 全部 PASS，无 ImportError

- [ ] **Step 6: 提交**

```bash
git add mcp_server/server.py tests/test_server.py tests/conftest.py
git rm mcp_server/oss_client.py tests/test_oss_client.py
git commit -m "feat: replace oss_path with file_url input and drop oss client"
```

### Task 3: 部署配置与验证脚本

**Files:**
- Modify: `Makefile`、`compose.cpu.yaml`、`compose.gpu.yaml`、`.env.example`、`scripts/native.sh`、`verify_mcp.py`

**Interfaces:**
- Consumes: Task 2 的 `MCP_ALLOW_PRIVATE_URL` 环境变量。
- Produces: Makefile 目标 `mcp-up`（不再有 `mcp-up-bundled`）；`verify_mcp.py --file-url <地址>`。

- [ ] **Step 1: 修改 `Makefile`**

- 删除 `OSS_ENV := ...` 整行。
- `EXTRA_IMAGES ?= $(MCP_IMAGE)`。
- `.PHONY` 中删除 `mcp-up-bundled`。
- `mcp-up` 帮助文案改为「启动 MCP 服务，需要 api 已启动（先执行 make up）」。
- 删除整个 `mcp-up-bundled` 目标（含其变量检查与两行 `OSS_ENDPOINT=... $(COMPOSE)` 命令）。
- `native-up` 的命令行末尾 `MCP_MAX_FILE_MB="$(MCP_MAX_FILE_MB)" $(OSS_ENV) sh ...` 改为 `MCP_MAX_FILE_MB="$(MCP_MAX_FILE_MB)" MCP_ALLOW_PRIVATE_URL="$(MCP_ALLOW_PRIVATE_URL)" sh ...`。
- `pack-*` 中「镜像不存在：...先执行 make build-mcp（或拉取自带存储的镜像）」改为「先执行 make build-mcp」。

- [ ] **Step 2: 修改 `compose.cpu.yaml` 与 `compose.gpu.yaml`（两文件改法相同）**

- `mcp` 服务：注释改为「# MCP 服务：把解析接口包装成 MCP 工具，默认不启动。启动：make mcp-up（需先 make up 启动 api）」；`profiles: ["mcp"]`；删除 6 个 `OSS_*` 环境变量，新增 `MCP_ALLOW_PRIVATE_URL: ${MCP_ALLOW_PRIVATE_URL:-0}`。
- 删除 `oss`、`oss-init` 两个服务及其上方注释。
- 删除文件末尾 `volumes:` 与 `oss-data:` 两行。

- [ ] **Step 3: 修改 `.env.example`**

- `MCP_MAX_FILE_MB` 注释改为「文件大小上限（MB），Base64 按解码后计，URL 按下载字节计」。
- 在其后新增：
  ```
  # file_url 默认只允许公网地址（拒绝回环、内网、链路本地等）；调用方的存储在内网时填 1 放开，
  # 此时请务必同时设置 MCP_API_KEY
  MCP_ALLOW_PRIVATE_URL=0
  ```
- 删除「# ---------- OSS（MCP 的 oss_path 方式使用） ----------」到 `OSS_PORT=9000` 的整个段落。

- [ ] **Step 4: 修改 `scripts/native.sh`**

- 第 44 行注释改为「# 配置由 Makefile 传入，后台进程直接继承」。
- 启动 MCP 的环境变量列表中 `MCP_MAX_FILE_MB=...` 之后追加 `MCP_ALLOW_PRIVATE_URL="${MCP_ALLOW_PRIVATE_URL:-0}"`。

- [ ] **Step 5: 修改 `verify_mcp.py`**

- 文档字符串用法改为：
  ```
      python3 verify_mcp.py report.pdf                       # Base64 方式传入文件
      python3 verify_mcp.py --file-url https://.../report.pdf # 让 MCP 服务从地址下载文件
  ```
  选项中 `--oss-path` 替换为 `--file-url 地址   文件的 http/https 下载地址；内网地址需服务端设置 MCP_ALLOW_PRIVATE_URL=1`。
- `parser.add_argument("file", nargs="?", help="要解析的文件；使用 --file-url 时不需要")`。
- `--oss-path` 参数改为 `--file-url`。
- 组装参数：`if args.file_url: arguments["file_url"] = args.file_url`，`else` 分支保持读取 `args.file`；`else` 前若 `args.file` 为空则 `parser.error("请提供要解析的文件，或使用 --file-url")`。

- [ ] **Step 6: 验证**

Run: `make -n mcp-up && make -n native-up && docker compose -f compose.cpu.yaml --profile mcp config --quiet && docker compose -f compose.gpu.yaml --profile mcp config --quiet && .venv-mcp/bin/python verify_mcp.py --help`
Expected: `mcp-up` 展开为 `docker compose --profile mcp up -d mcp`；`native-up` 展开行含 `MCP_ALLOW_PRIVATE_URL=""` 且不含 `OSS_`；两个 compose 文件校验无报错；帮助文本出现 `--file-url`。

Run: `grep -rn -i "oss" Makefile compose.*.yaml .env.example scripts/ verify_mcp.py mcp_server/ tests/`
Expected: 无输出

- [ ] **Step 7: 提交**

```bash
git add Makefile compose.cpu.yaml compose.gpu.yaml .env.example scripts/native.sh verify_mcp.py
git commit -m "chore: remove bundled object store and add MCP_ALLOW_PRIVATE_URL"
```

### Task 4: 文档同步

**Files:**
- Modify: `README.md`、`docs/MinerU4-API参考手册.md`

**Interfaces:**
- Consumes: Task 1–3 的最终接口。
- Produces: 无代码。

- [ ] **Step 1: 修改 `README.md`**

- 第 36 行 `Dockerfile.mcp` 说明改为「MCP 服务镜像，不加载模型」。
- 第 40 行改为「MCP 服务源码：server.py、mineru_client.py、file_source.py」。
- 第 130 行改为「离线包同时包含 MCP 服务镜像，所以执行前需要先 `make build-mcp`。缺少镜像时，命令会提示先构建。」
- 第 137 行改为「MCP 服务镜像」；第 158 行注释改为「# 输出 MCP 镜像」。
- 4.6 配置表：`MCP_MAX_FILE_MB` 说明改为「文件大小上限（MB）；Base64 按解码后计，URL 按下载字节计」；删除 `OSS_*` 五行，新增一行 `MCP_ALLOW_PRIVATE_URL`｜`0`｜`1 时允许 file_url 访问内网地址（默认只允许公网地址）；放开时请同时设置 MCP_API_KEY`。
- 4.7 「文档有两种传入方式」起的三个段落和两段代码块替换为：

  ````markdown
  文档有两种传入方式，二选一：

  - `file_base64` + `file_name`：文件内容直接放进请求，适合小文件，受 `MCP_MAX_FILE_MB` 限制。
  - `file_url`：文件的 http/https 下载地址，例如对象存储的预签名链接，MCP 服务自行下载，适合大文件，同样受 `MCP_MAX_FILE_MB` 限制。不传 `file_name` 时从地址路径推断文件名。

  出于安全考虑，`file_url` 默认只允许公网地址，拒绝回环、内网、链路本地（如云厂商元数据地址 169.254.169.254）等目标，重定向到这类目标也会被拒绝。调用方的存储部署在内网时，在 `.env` 中设置 `MCP_ALLOW_PRIVATE_URL=1` 放开；放开后 MCP 服务只能对可信客户端开放，请务必同时设置 `MCP_API_KEY`。

  启动（要求 `api` 已启动，即先执行 `make up`）：

  ```bash
  make mcp-up
  ```

  客户端连接地址为 `http://<主机>:8004/mcp`；设置了 `MCP_API_KEY` 时请求需要携带 `Authorization: Bearer <KEY>`。服务监听 `0.0.0.0`，对外开放时请务必设置 `MCP_API_KEY`。
  ````

- 「验证」段落替换为：

  ````markdown
  验证（`verify_mcp.py` 只依赖 Python 3 标准库，设置了 `MCP_API_KEY` 时加 `--api-key <KEY>`）：

  ```bash
  python3 verify_mcp.py <文档>                               # Base64 方式
  python3 verify_mcp.py --file-url <地址>                    # URL 方式；地址须能从 MCP 服务所在机器访问到
  ```

  通过标准：输出 Markdown 的开头。完整走一遍 URL 方式（以 macOS 原生模式为例，在项目根目录执行；本机地址属于内网，需要先在 `.env` 中设置 `MCP_ALLOW_PRIVATE_URL=1` 并重新 `make native-up`）：

  ```bash
  python3 -m http.server 9000 --directory <文档所在目录> &
  python3 verify_mcp.py --file-url http://127.0.0.1:9000/<文档文件名>
  ```
  ````

- [ ] **Step 2: 修改 `docs/MinerU4-API参考手册.md`**

- 4.3 参数表：`file_base64` 行说明改为「文件内容 Base64，须同时传 `file_name`；解码后上限 20 MB」；`oss_path` 行改为 `file_url`｜string｜二选一｜—｜「文件的 http/https 下载地址，例如预签名链接；下载上限 20 MB」；`file_name` 行说明改为「文件名含扩展名；`file_base64` 方式必填，`file_url` 方式可省略（从地址推断）」。
- 4.5 错误码表：`file_too_large` 说明改为「文件超过 20 MB」；删除 `oss_not_configured`、`NoSuchKey` 两行；新增 `url_not_allowed`｜「`file_url` 指向内网、回环等非公网地址（服务端设置 `MCP_ALLOW_PRIVATE_URL=1` 可放开）」、`url_unreachable`｜「`file_url` 无法解析或连接失败」、`http_<状态码>`｜「`file_url` 下载返回非 2xx」；`connection_failed` 说明改为「无法连接解析服务」。

- [ ] **Step 3: 验证**

Run: `grep -n -i "oss_path\|自带\|minio\|mcp-up-bundled" README.md docs/MinerU4-API参考手册.md`
Expected: 无输出（`docs/superpowers/plans/` 下的历史方案不改）

- [ ] **Step 4: 提交**

```bash
git add README.md docs/MinerU4-API参考手册.md
git commit -m "docs: describe file_url input and remove oss references"
```

## 全量回归

- [ ] `.venv-mcp/bin/python -m pytest tests -v` —— 全部通过。
- [ ] 若本机可运行 `make native-up`，按 README 4.7 的 URL 方式步骤走一遍，`verify_mcp.py --file-url` 输出 Markdown 开头。
