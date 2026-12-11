# MinerU4 离线部署：Makefile 与 MCP 服务 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用一个 Makefile 管理 MinerU 4 离线方案的构建、测试、验证、打包，并新增一个对接现有 `api` 服务的 MCP 服务，支持 Base64 和 OSS 两种文件传入方式。

**Architecture:** MCP 服务是独立的轻量容器（`mineru4-mcp`），不加载模型，通过 compose 内部网络调用现有 `api` 服务的 `/v1/tiers` 和 `/v1/tasks`。OSS 文件用标准库实现 S3 签名直读，兼容阿里云 OSS 和自建 MinIO；MinIO 只作为可选组件，用于没有现成 OSS 的离线环境。所有命令统一由 Makefile 入口执行，部署仍由人在目标机上手工触发。

**Tech Stack:** Docker、Docker Compose v2、GNU Make、Python 3.12、`mcp==1.30.0`（FastMCP，Streamable HTTP）、pytest、MinIO（可选）。

**Spec:** 本计划依据用户在对话中给出的两条要求编写，没有独立的设计文档：
（1）项目整体的 CI/CD 使用 Makefile；
（2）MCP 支持 Base64 传入和共享目录使用 OSS。

## Global Constraints

- 运行环境为离线内网：镜像在联网机器构建，目标机只执行 `docker load` 和 `make` 命令，不安装 Python 包，不访问网络。
- MCP 镜像内的第三方依赖只有 `mcp==1.30.0`（2.x 已改名 `FastMCP`，API 不兼容，不要升级到 2.x）；MinerU 接口调用和 OSS 访问只用 Python 标准库。
- pip 安装统一使用 `-i https://mirrors.aliyun.com/pypi/simple`。
- MCP 服务默认不启动：放在 compose profile `mcp` 下，`docker compose up -d api` 等现有命令的行为不变。
- 现有镜像 `mineru4-gpu:4`、`mineru4-cpu:4` 的构建方式不变，不修改 `Dockerfile.gpu` 和 `Dockerfile.cpu`。
- MCP 服务镜像名为 `mineru4-mcp:${MINERU_MCP_TAG:-1}`，容器内端口 `8004`，服务地址为 `http://<主机>:${MCP_PORT}/mcp`。
- 不做自动部署：Makefile 不包含 SSH、远程推送或定时发布，部署动作由操作者在目标机手工执行。
- MCP 工具返回值统一为字典，字段见 Task 4 的接口约定。

## Review Focus

以下是需求没有写明、但实际使用中最容易出问题的情形，各自对应的测试已写进 Task 4 和 Task 6：

1. Base64 文件超过大小上限时，工具应返回明确的错误信息，不应把大请求转发给 `api`。
2. `file_base64` 和 `oss_path` 同时给出，或者都没有给出时，应返回参数错误。
3. `oss_path` 指向的对象不存在时，应返回带状态码的错误信息，不应抛出堆栈。
4. 等待时间用完而解析仍未结束时，应返回任务 ID 和进行中的状态，方便之后用 `get_task` 继续获取。
5. 请求了未开放的档位时，`api` 返回 400，工具应把错误码和出错字段原样带给调用方。
6. 标准库实现的 S3 签名要能在真实的 MinIO 和阿里云 OSS 上通过校验。

---

### Task 1: Makefile 基线与仓库初始化

**Files:**
- Create: `Makefile`
- Create: `requirements-dev.txt`
- Modify: `.gitignore`（追加 `__pycache__/`、`.pytest_cache/`、`*.pyc`）

**Interfaces:**
- Produces: 供后续任务追加的 Makefile 变量和目标。`PY := .venv/bin/python`；`PIP_INDEX := https://mirrors.aliyun.com/pypi/simple`；目标 `deps`、`build-gpu`、`build-cpu`、`up`、`down`、`ps`、`logs`、`verify`、`pack-gpu`、`pack-cpu`、`clean`、`help`。

说明：当前目录不是 git 仓库。第一步执行 `git init`，之后每个任务结束提交一次。开始前先向用户确认可以初始化。

- [ ] **Step 1: 初始化仓库**

执行 `git init`，并在 `.gitignore` 追加 `__pycache__/`、`.pytest_cache/`、`*.pyc`。
检查：`git status` 中不出现 `.venv/`、`.env`、`data/`。

- [ ] **Step 2: 写 `requirements-dev.txt`**

内容两行：`-r requirements-mcp.txt` 和 `pytest==9.2.0`。`requirements-mcp.txt` 在 Task 5 创建，此目标在 Task 5 之前暂不执行 `make deps`。

- [ ] **Step 3: 写 Makefile 基线目标**

- `help` 为默认目标，用 `printf` 列出所有目标及一行说明。
- `deps`：`.venv/bin/python` 不存在时执行 `python3 -m venv .venv`，然后安装 `$(PY) -m pip install -r requirements-dev.txt -i $(PIP_INDEX)`。
- `build-gpu`、`build-cpu`：与 README 2.2 的两条 `docker build` 命令一致，`PLATFORM` 变量默认为空，需要时传 `PLATFORM=--platform linux/amd64`。
- `up`、`down`、`ps`、`logs`：分别封装 `docker compose up -d $(SERVICE)`、`down`、`ps`、`logs -f $(SERVICE)`，`SERVICE` 默认为空。
- `verify`：依次执行 `docker run --rm --network none $(IMAGE) mineru-kit models verify ...`（按 `MINERU_TAG` 对应镜像选择参数）、`/v1/health` 检查、`/v1/tiers` 检查，最后执行 `$(PY) verify_api.py file-parse $(TEST_FILE) --tier flash` 和 `$(PY) verify_api.py tasks $(TEST_FILE) --tier flash`。`TEST_FILE` 为空时报错退出。镜像名通过 `docker compose config --images` 读取，不要在 Makefile 里重复拼镜像名。
- `pack-gpu`、`pack-cpu`：把 README 3.2 的手工命令固化，输出到 `dist/mineru4-offline-gpu/` 和 `dist/mineru4-offline-cpu/`。校验值命令写成 `if command -v sha256sum` 则用 `sha256sum`，否则用 `shasum -a 256`，生成结果与 `sha256sum -c` 兼容。
- `clean`：删除 `dist/`，不删除 `.venv/` 和 `data/`。

每个目标声明 `.PHONY`。

- [ ] **Step 4: 验证 Makefile 语法**

执行 `make help` 和 `make -n build-cpu pack-cpu verify`。
预期：`help` 列出全部目标；`-n` 打印出对应的 docker 命令，没有 `missing separator` 之类的错误。

- [ ] **Step 5: 提交**

`git add Makefile requirements-dev.txt .gitignore && git commit -m "chore: add Makefile for build, verify and offline packaging"`

---

### Task 2: MinerU 接口客户端

**Files:**
- Create: `mcp_server/__init__.py`（空文件）
- Create: `mcp_server/mineru_client.py`
- Test: `tests/test_mineru_client.py`

**Interfaces:**
- Produces:
  - `class MineruError(Exception)`，属性 `status: int`、`code: str`、`message: str`
  - `class MineruClient(api_url: str, api_key: str = "")`
    - `tiers() -> list[str]`
    - `create_task(file_name: str, data: bytes, tier: str | None, page_range: str | None, output_formats: list[str]) -> dict`：创建任务，响应含 `upload.url` 时接着上传，返回创建响应的 JSON
    - `get_task(task_id: str) -> dict`：返回任务 JSON
    - `download(url: str) -> bytes`：`url` 可为相对地址
- 模块级变量 `OPENER`：`urllib.request.build_opener(urllib.request.ProxyHandler({}))`，测试通过替换它来伪造响应

请求流程参照 `verify_api.py` 的 `verify_tasks`（第 117–169 行），逻辑一致，只是封装成类。

- [ ] **Step 1: 写失败的测试**

用 `monkeypatch.setattr(mineru_client, "OPENER", FakeOpener({路由: (状态码, 字节正文)}))` 伪造响应，`FakeOpener.open(request, timeout)` 断言请求方法和 URL 后返回带 `status`、`headers`、`read()` 的上下文管理器。用例：

```python
def test_tiers_returns_list(): ...            # GET /v1/tiers 返回 {"data":["flash","basic"]}，断言 ["flash","basic"]
def test_tiers_accepts_object(): ...          # data 为 {"flash":{...},"basic":{...}}，断言 ["flash","basic"]
def test_create_task_uploads_when_url_given(): ...  # 断言依次发出 POST /v1/tasks 和 PUT upload.url，PUT 带上返回的 headers
def test_create_task_without_upload_url(): ...       # 只发出一次 POST
def test_api_key_sent_as_bearer(): ...               # 断言请求头 Authorization: Bearer k
def test_error_raises_mineru_error(): ...      # 返回 400 {"error":{"code":"invalid_request","message":"tier not enabled","param":"tier"}}
                                                # 断言 MineruError 的 status=400, code="invalid_request"
def test_download_accepts_relative_url(): ... # 相对地址补全为 api_url 下的地址
```

- [ ] **Step 2: 运行测试确认失败**

`make deps` 已可用时执行 `.venv/bin/python -m pytest tests/test_mineru_client.py -v`，否则先按 README 现有的 `.venv` 安装 pytest。
预期：全部 FAIL，提示 `No module named mcp_server.mineru_client`。

- [ ] **Step 3: 实现 `mcp_server/mineru_client.py`**

HTTP 错误一律转成 `MineruError`；`error.code`、`error.message` 缺失时分别填 `http_<状态码>` 和响应正文。Bearer 头仅在 `api_key` 非空时添加。

- [ ] **Step 4: 运行测试确认通过**

预期：7 个用例全部 PASS。

- [ ] **Step 5: 提交**

`git add mcp_server tests && git commit -m "feat: add MinerU tasks API client"`

---

### Task 3: OSS 对象读取

**Files:**
- Create: `mcp_server/oss_client.py`
- Test: `tests/test_oss_client.py`

**Interfaces:**
- Consumes: `mcp_server.mineru_client.OPENER` 的伪造方式（同样用模块级 `OPENER`）
- Produces:
  - `class OssError(Exception)`，属性 `status: int`、`code: str`
  - `class OssClient(endpoint: str, access_key: str, secret_key: str, bucket: str, region: str = "us-east-1", path_style: bool = True)`
    - `get_object(oss_path: str) -> bytes`
    - `put_object(oss_path: str, data: bytes) -> None`（供验证脚本上传测试文件）
    - `object_url(oss_path: str) -> str`
  - `parse_oss_path(oss_path: str, default_bucket: str) -> tuple[str, str]`：`bucket/key` 或 `key`，返回 `(bucket, key)`
  - `class OssConfig.from_env() -> OssClient`：读取 `OSS_ENDPOINT`、`OSS_ACCESS_KEY`、`OSS_SECRET_KEY`、`OSS_BUCKET`、`OSS_REGION`、`OSS_PATH_STYLE`（`1` 表示路径式）；`OSS_ENDPOINT` 为空时抛 `OssError("oss_not_configured")`

签名使用 AWS Signature Version 4，只用标准库 `hashlib`、`hmac`。地址形式：路径式为 `<endpoint>/<bucket>/<key>`，虚拟主机式为 `<scheme>://<bucket>.<host>/<key>`。

- [ ] **Step 1: 写失败的测试**

```python
def test_get_object_returns_body(): ...
def test_get_object_404_raises_oss_error(): ...        # status=404, code="NoSuchKey"
def test_authorization_header_format(): ...            # 形如 AWS4-HMAC-SHA256 Credential=<ak>/<yyyymmdd>/<region>/s3/aws4_request, SignedHeaders=..., Signature=<64 位十六进制>
def test_signature_is_deterministic(): ...             # 同样的请求和密钥，两次签名相同
def test_parse_oss_path_with_bucket(): ...             # "docs/a.pdf" -> ("docs", "a.pdf")
def test_parse_oss_path_without_bucket(): ...          # "a.pdf" -> (default_bucket, "a.pdf")
def test_path_style_url(): ...                         # endpoint http://oss:9000 -> http://oss:9000/bucket/a.pdf
def test_virtual_host_url(): ...                       # path_style=False
def test_from_env_without_endpoint_raises(): ...       # OssError, code="oss_not_configured"
```

- [ ] **Step 2: 运行测试确认失败**

`.venv/bin/python -m pytest tests/test_oss_client.py -v`，预期全部 FAIL。

- [ ] **Step 3: 实现 `mcp_server/oss_client.py`**

`key` 中的每一 path 段做 URL 编码；签名日期取 `X-Amz-Date` 请求头的值，`put_object` 的 `X-Amz-Content-Sha256` 取正文哈希。

- [ ] **Step 4: 运行测试确认通过**

预期：9 个用例全部 PASS。真实服务上的签名校验在 Task 6 验证。

- [ ] **Step 5: 提交**

`git add mcp_server tests && git commit -m "feat: add S3-compatible OSS client"`

---

### Task 4: MCP 服务与工具

**Files:**
- Create: `mcp_server/server.py`
- Test: `tests/test_server.py`

**Interfaces:**
- Consumes: Task 2 的 `MineruClient`、`MineruError`；Task 3 的 `OssClient`、`OssError`
- Produces:
  - `build_mcp(mineru: MineruClient, oss: OssClient | None, output_dir: str, max_file_mb: float) -> FastMCP`
  - `build_app(mineru, oss, output_dir, max_file_mb, api_key: str = "") -> Starlette`：`build_mcp(...).streamable_http_app()` 外包一层 Bearer 认证
  - `class BearerAuthMiddleware`：`api_key` 为空时放行；否则 `Authorization` 必须等于 `Bearer <api_key>`，比较用 `hmac.compare_digest`，不符返回 401
  - `main()`：读取环境变量后 `uvicorn.run(build_app(...))`
  - 工具返回字典：
    - `list_tiers()` → `{"tiers": [str, ...]}`
    - `parse_document(file_base64: str | None, file_name: str | None, oss_path: str | None, tier: str | None, page_range: str | None, output_formats: list[str] | None, wait_seconds: int = 600)`
    - `get_task(task_id: str, wait_seconds: int = 0)`
    - 两个解析工具返回 `{"task_id", "status", "markdown", "markdown_truncated", "output_zip", "files", "error"}`；未完成时 `status` 为任务接口返回的状态，`error` 为 `None`
  - 环境变量：`MINERU_API_URL`（默认 `http://api:8000`）、`MINERU_API_KEY`、`MCP_API_KEY`、`MCP_OUTPUT_DIR`（默认 `/data/mcp/out`）、`MCP_MAX_FILE_MB`（默认 `20`）、`MCP_MARKDOWN_CHARS`（默认 `20000`）、`OSS_*`（同 Task 3）
  - 命令行参数：`--host`（默认 `0.0.0.0`）、`--port`（默认 `8004`）

行为约定：

- Base64 解码后的字节数超过 `MCP_MAX_FILE_MB` 时直接返回 `{"status": "error", "error": "file exceeds <上限> MB"}`，不调用 `api`。
- `file_base64` 与 `oss_path` 二选一；OSS 方式下 `file_name` 默认取对象的文件名。
- 结果 ZIP 保存为 `<output_dir>/<task_id>.zip`，`markdown` 取 ZIP 内 `markdown.md`，超过 `MCP_MARKDOWN_CHARS` 时截断并置 `markdown_truncated=True`；`files` 为 ZIP 内文件名列表。
- 轮询间隔 2 秒，状态为 `completed`、`failed`、`canceled` 时停止；任务失败时 `status` 照搬，`error` 为任务接口返回的 `error` 对象。
- `MineruError`、`OssError` 转成工具结果 `{"status": "error", "error": {"code", "message"}}`，不让异常直接抛给 MCP 客户端。

- [ ] **Step 1: 写失败的测试**

测试通过 `starlette.testclient.TestClient(build_app(...))` 直接发 JSON-RPC，请求头带 `Accept: application/json, text/event-stream`，辅助函数 `call(client, name, arguments) -> dict` 解析 `result.content[0].text` 为 JSON。`FakeMineru`、`FakeOss` 为手写的同名方法假对象。用例：

```python
def test_list_tiers(): ...
def test_parse_document_base64(): ...                 # 假任务直接 completed，返回 markdown、files、output_zip 以 .zip 结尾
def test_parse_document_over_limit_returns_error(): ...   # max_file_mb=1，传入 2 MB，断言 FakeMineru.create_task 未被调用
def test_parse_document_requires_one_source(): ...    # 两种都给或都不给 -> status == "error"
def test_parse_document_from_oss(): ...               # FakeOss.get_object 被调用，参数为 oss_path
def test_parse_document_oss_missing_object(): ...     # FakeOss 抛 OssError(404, "NoSuchKey") -> error.code == "NoSuchKey"
def test_parse_document_timeout_returns_task_id(): ...   # get_task 始终返回 running，wait_seconds=0 -> status == "running" 且有 task_id
def test_parse_document_tier_rejected(): ...          # FakeMineru 抛 MineruError(400, "invalid_request", "tier not enabled") -> error.code == "invalid_request"
def test_parse_document_truncates_markdown(): ...     # markdown 超长 -> markdown_truncated is True
def test_get_task_completed_saves_zip(): ...          # 输出目录存在 <task_id>.zip
def test_auth_enabled_rejects_missing_token(): ...    # 无请求头 -> 401
def test_auth_enabled_accepts_token(): ...            # 正确请求头 -> 200
def test_auth_disabled_allows(): ...                  # api_key="" -> 200
```

- [ ] **Step 2: 运行测试确认失败**

`.venv/bin/python -m pytest tests/test_server.py -v`，预期全部 FAIL。

- [ ] **Step 3: 实现 `mcp_server/server.py`**

`FastMCP("mineru", json_response=True, stateless_http=True, streamable_http_path="/mcp")`；工具用 `@mcp.tool()` 注册，每个工具带一句中文说明和参数说明，模型据此选择参数。`if __name__ == "__main__": main()`。

- [ ] **Step 4: 运行测试确认通过**

`.venv/bin/python -m pytest tests -v`，预期全部 PASS。

- [ ] **Step 5: 提交**

`git add mcp_server tests && git commit -m "feat: add MinerU MCP server with base64 and OSS input"`

---

### Task 5: MCP 镜像、编排与端到端验证

**Files:**
- Create: `requirements-mcp.txt`
- Create: `Dockerfile.mcp`
- Create: `verify_mcp.py`
- Modify: `compose.gpu.yaml`（文件末尾追加 `mcp` 服务）、`compose.cpu.yaml`（同）
- Modify: `.env.example`（追加配置项）、`Makefile`（追加 `build-mcp`、`test`、`verify-mcp`、`oss-put`）、`.gitignore`（追加 `*.egg-info/` 如有）

**Interfaces:**
- Consumes: Task 4 的 `server.main()`、`OssClient.put_object`
- Produces:
  - `build_mcp`：`docker build -f Dockerfile.mcp -t mineru4-mcp:$(MCP_TAG) .`，`MCP_TAG` 默认 `1`
  - `test`：`$(PY) -m pytest tests -v`
  - `verify-mcp`：`$(PY) verify_mcp.py --url http://127.0.0.1:$(MCP_PORT) $(TEST_FILE) --tier flash [--oss-path 桶/键] [--api-key 键]`
  - `oss-put`：`$(PY) -m mcp_server.oss_client put <OSS_PATH> <文件>`，读取 `.env` 中的 `OSS_*`

- [ ] **Step 1: 写 `requirements-mcp.txt` 和 `Dockerfile.mcp`**

`requirements-mcp.txt` 只有一行 `mcp==1.30.0`。Dockerfile：基于 `python:3.12-slim`，`ARG PIP_INDEX=https://mirrors.aliyun.com/pypi/simple`，安装依赖后 `COPY mcp_server/ /app/mcp_server/`，`WORKDIR /app`，`EXPOSE 8004`，`CMD ["python3", "-m", "mcp_server.server"]`。

- [ ] **Step 2: 在两个 compose 文件末尾追加 `mcp` 服务**

```yaml
  mcp:
    image: mineru4-mcp:${MINERU_MCP_TAG:-1}
    restart: unless-stopped
    profiles: ["mcp", "mcp-bundled-oss"]
    ports:
      - "${MCP_PORT:-8004}:8004"
    environment:
      MINERU_API_URL: http://api:8000
      MINERU_API_KEY: ${MINERU_API_KEY:-}
      MCP_API_KEY: ${MCP_API_KEY:-}
      MCP_MAX_FILE_MB: ${MCP_MAX_FILE_MB:-20}
      OSS_ENDPOINT: ${OSS_ENDPOINT:-}
      OSS_ACCESS_KEY: ${OSS_ACCESS_KEY:-}
      OSS_SECRET_KEY: ${OSS_SECRET_KEY:-}
      OSS_BUCKET: ${OSS_BUCKET:-}
      OSS_REGION: ${OSS_REGION:-us-east-1}
      OSS_PATH_STYLE: ${OSS_PATH_STYLE:-1}
    volumes:
      - ${DATA_DIR:-./data}:/data
    depends_on:
      api:
        condition: service_healthy
```

`.env.example` 追加对应的 `MCP_PORT`、`MCP_API_KEY`、`MCP_MAX_FILE_MB`、`MINERU_MCP_TAG`、`OSS_*`，每项带一行中文注释，`OSS_*` 注明填写已有的 OSS 地址；没有现成 OSS 时留空，使用 Task 6 的自带存储。

- [ ] **Step 3: 写 `verify_mcp.py`**

只用标准库。依次发送 `initialize`、`tools/list`（打印工具名）、`tools/call list_tiers`、`tools/call parse_document`（Base64 传入 `TEST_FILE`，或用 `--oss-path`）；解析结果未完成时每 5 秒调用一次 `get_task`，直到完成或失败。通过时打印 `markdown` 的前 5 行和 `output_zip`，退出码 0；工具返回 `status == "error"` 时打印 `error` 并以非 0 退出。

- [ ] **Step 4: Makefile 追加目标并验证**

追加 Task 接口中的四个目标。执行 `make build-mcp`、`make test`、`make -n verify-mcp`。
预期：镜像 `mineru4-mcp:1` 构建成功；测试全部 PASS；`make -n` 打印验证命令。

- [ ] **Step 5: 本机端到端验证**

有 GPU 或 CPU 镜像时执行 `make up SERVICE=api`、`docker compose --profile mcp up -d mcp`、`make verify-mcp TEST_FILE=<测试 PDF>`。预期 `list_tiers` 列出档位，`parse_document` 退出码 0。没有可用镜像时在提交说明中注明"端到端验证未执行"，不要写成已通过。

- [ ] **Step 6: 提交**

`git add -A && git commit -m "feat: add MCP image, compose service and verification script"`

---

### Task 6: 自带 MinIO（可选）与离线包、文档

**Files:**
- Modify: `compose.gpu.yaml`、`compose.cpu.yaml`（追加 `oss`、`oss-init` 服务）
- Modify: `Makefile`（追加 `mcp-up`、`mcp-up-bundled`、`test-integration`，调整 `pack-*`）、`.env.example`
- Modify: `README.md`

**Interfaces:**
- Consumes: Task 5 的 `mcp` 服务、`OssClient.put_object`、`get_object`
- Produces:
  - compose 服务 `oss`（profile `mcp-bundled-oss`，端口 `9000` 数据、`9001` 控制台，数据卷 `oss-data`，仅监听宿主机 `127.0.0.1`）和 `oss-init`（用 `minio/mc` 镜像建桶，`depends_on: oss`，执行完即退出）
  - `make mcp-up`：`docker compose --profile mcp up -d mcp`，使用已有 OSS
  - `make mcp-up-bundled`：`docker compose --profile mcp-bundled-oss up -d mcp`，同时启动自带存储
  - `make test-integration`：启动自带存储，执行 `make oss-put OSS_PATH=<桶>/verify.pdf FILE=$(TEST_FILE)`，再执行 `make verify-mcp TEST_FILE=$(TEST_FILE) --oss-path <桶>/verify.pdf`
  - `pack-gpu`、`pack-cpu` 的导出内容增加 `mineru4-mcp` 镜像、`Makefile`、`requirements-*.txt`、`mcp_server/`、`tests/`、`verify_mcp.py`

- [ ] **Step 1: 确定镜像标签**

在联网机器上查询 `minio/minio` 和 `minio/mc` 当前的固定版本标签，填写到 compose 的 `image` 中。镜像地址前缀与 `Dockerfile.gpu` 保持一致（`docker.m.daocloud.io/`）。不要使用 `latest`。

- [ ] **Step 2: 追加 compose 服务和 Makefile 目标**

按上面的 Interfaces 实现。`oss` 的账号密码取自 `.env` 的 `OSS_ACCESS_KEY`、`OSS_SECRET_KEY`，此时 `mcp` 服务的 `OSS_ENDPOINT` 在 compose 中为 `http://oss:9000`；操作者填了 `OSS_ENDPOINT` 时以填写值为准。

- [ ] **Step 3: 集成验证**

`make test-integration TEST_FILE=<测试 PDF>`。
预期：`oss-put` 成功；`verify-mcp` 通过 OSS 方式完成解析并退出码 0。这一步同时验证了标准库签名在真实 S3 兼容服务上可用。若使用阿里云 OSS，再用同一流程对着真实地址验证一次，并在提交说明中记录结果。

- [ ] **Step 4: 验证离线包**

`make pack-gpu`，检查 `dist/mineru4-offline-gpu/` 中包含 MCP 镜像和新增文件，`sha256sum -c` 输出 `OK`。

- [ ] **Step 5: 更新 README**

在目录结构、配置项、离线包内容中加入新增文件；新增一节"MCP 服务"，说明启动方式（已有 OSS 与自带存储两种）、客户端配置地址 `http://<主机>:8004/mcp` 与请求头、三个工具的用途和参数、两种文件传入方式的示例；在"验证"章节加入 `make verify-mcp` 和 `make test-integration`；在开头说明常用操作已可用 `make help` 查看。

- [ ] **Step 6: 提交**

`git add -A && git commit -m "feat: add bundled MinIO option and offline package for MCP"`
