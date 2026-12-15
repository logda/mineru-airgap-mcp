# MinerU4 API 参考手册

## 1. 服务一览

| 服务         | 默认端口 | 接口                                     | 鉴权                            |
| ------------ | -------- | ---------------------------------------- | ------------------------------- |
| `api`        | 8000     | 异步任务接口 `/v1/tasks`、`/v1/tiers`、`/v1/health` | `MINERU_API_KEY` 非空时需 Bearer |
| `fileparse`  | 8003     | 单文件同步接口 `/v1/file_parse`         | 无                              |
| `mcp`        | 8004     | MCP Streamable HTTP `/mcp`               | `MCP_API_KEY` 非空时需 Bearer   |

鉴权方式：请求头 `Authorization: Bearer <KEY>`。未携带或错误时返回 `401`。

公共说明：

- `tier` 取值 `flash` / `basic` / `standard` / `advanced`，仅可使用 `/v1/tiers` 返回的档位；不传时由服务选择。
- `output_formats` 取值 `default` / `docx` / `html` / `latex`，可多选，默认 `default`。
- `page_range` 为 PDF 页范围，如 `1-5`、`r1`、`all`；不传为整本。
- 解析结果为 ZIP：`default` 格式含 `markdown.md`、`middle_json.json`、`structured_content.json`，带图片时含 `images/`。
- 错误响应统一为 `{"error": {"code": "<错误码>", "message": "<说明>", "param": "<出错字段>"}}`，`param` 可选。

---

## 2. HTTP 接口：异步任务（api，8000）

### 2.1 健康检查

`GET /v1/health`

响应：`{"status": "ok", "version": "4.x.x", ...}`

### 2.2 查询档位

`GET /v1/tiers`

响应：`{"data": <档位列表>}`，`MINERU_TIER=advanced` 时包含 `flash`、`basic`、`standard`、`advanced`。

### 2.3 创建任务

`POST /v1/tasks`　`Content-Type: application/json`

请求体：

| 字段             | 类型     | 必填 | 说明                               |
| ---------------- | -------- | ---- | ---------------------------------- |
| `files`          | object[] | 是   | 文件列表，每项字段见下              |
| `files[].file_name` | string | 是 | 文件名，含扩展名                   |
| `files[].bytes`  | int      | 是   | 文件真实字节数                     |
| `output_formats` | string[] | 是   | 输出格式，见公共说明               |
| `tier`           | string   | 否   | 档位                               |
| `page_range`     | string   | 否   | PDF 页范围                         |
| `ocr_mode`       | string   | 否   | `auto` / `txt` / `ocr`，默认 `auto` |

响应 `200`：

| 字段                    | 类型     | 说明                                                 |
| ----------------------- | -------- | ---------------------------------------------------- |
| `task_id`               | string   | 任务编号，形如 `job_...`                             |
| `files[].upload.url`    | string   | 上传地址（可能为相对路径）；无此字段时无需上传        |
| `files[].upload.headers`| object | 上传时必须原样携带的请求头                           |

错误：`400 invalid_request`（`param` 指出出错字段，如 `tier` 未开放）、`401`。

### 2.4 上传文件

`PUT <upload.url>`　请求体为文件二进制，请求头原样带上 `upload.headers`，并携带 Bearer。

响应：`2xx` 为成功。

### 2.5 查询任务

`GET /v1/tasks/{task_id}`

响应 `200`：

| 字段                   | 类型   | 说明                                                         |
| ---------------------- | ------ | ------------------------------------------------------------ |
| `task_id`              | string | 任务编号                                                     |
| `files[].status`       | string | `completed` / `failed` / `canceled`，其余为进行中状态        |
| `files[].error`        | object | 失败原因，正常时无                                            |
| `files[].result_url`   | string | 结果下载地址（可能为相对路径），`completed` 后可用           |

### 2.6 下载结果

`GET <result_url>`　携带 Bearer。

响应 `200`：正文为 ZIP 附件。

---

## 3. HTTP 接口：单文件同步（fileparse，8003）

### 3.1 解析文件

`POST /v1/file_parse`　`Content-Type: multipart/form-data`

请求字段：

| 字段             | 类型   | 必填 | 默认     | 说明                                   |
| ---------------- | ------ | ---- | -------- | -------------------------------------- |
| `file`           | file   | 是   | —        | 一个文件，保留扩展名                   |
| `tier`           | string | 否   | 服务选择 | 档位，仅对 PDF 和图片生效             |
| `ocr_mode`       | string | 否   | `auto`   | `auto` / `txt` / `ocr`                 |
| `page_range`     | string | 否   | 整本     | PDF 页范围                             |
| `output_formats` | string | 否   | `default`| 可重复填写该字段以传多个格式          |
| `wait_timeout`   | int    | 否   | `3600`   | 最长等待秒数，`0`–`3600`               |
| `request_id`     | string | 否   | 自动生成 | 预先指定，便于中断后续查               |

响应：

| 状态码 | 说明                                                                 |
| ------ | -------------------------------------------------------------------- |
| `200`  | 解析完成，正文为 ZIP / DOCX / HTML 附件；响应头含 `X-Request-ID`、`X-Task-ID` |
| `202`  | 等待超时，正文为状态 JSON（字段同 3.2），之后按 `status_url` 轮询    |
| 其他   | 错误 JSON                                                             |

### 3.2 查询状态

`GET /v1/file_parse/{request_id}`

响应 `200`：

| 字段          | 类型   | 说明                                             |
| ------------- | ------ | ------------------------------------------------ |
| `status`      | string | `completed` / `failed` / `canceled` / `submission_unknown`，其余为进行中 |
| `error`       | object | 失败原因，正常时无                               |
| `status_url`  | string | 本状态的查询地址                                  |
| `result_url`  | string | 结果下载地址，`completed` 后可用                  |

### 3.3 下载结果

`GET /v1/file_parse/{request_id}/result`

响应 `200`：正文为解析结果附件。

---

## 4. MCP 接口（mcp，8004）

### 4.1 接入

- 地址：`http://<主机>:8004/mcp`，`POST`，JSON-RPC 2.0，Streamable HTTP，无状态
- 请求头：`Content-Type: application/json`、`Accept: application/json, text/event-stream`
- 鉴权：`Authorization: Bearer <MCP_API_KEY>`；服务端未配置 Key 时无需携带

调用格式：

```json
{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
 "params": {"name": "<工具名>", "arguments": {<参数>}}}
```

返回 `result.content[0].text` 为 JSON 字符串，需再次解析。`tools/list` 可获取工具的 `inputSchema`。

### 4.2 `list_tiers`

查询当前可用的解析档位。

| 输入 | 无 |
| ---- | -- |

输出：`{"tiers": ["flash", "basic", "standard", "advanced"]}`

### 4.3 `parse_document`

提交一个文档，等待解析完成，返回 Markdown。

| 参数             | 类型     | 必填 | 默认       | 说明                                               |
| ---------------- | -------- | ---- | ---------- | -------------------------------------------------- |
| `file_base64`    | string   | 二选一 | —        | 文件内容 Base64，须同时传 `file_name`；解码后上限 20 MB |
| `file_url`       | string   | 二选一 | —        | 文件的 http/https 下载地址，例如预签名链接；下载上限 20 MB |
| `file_name`      | string   | 条件 | —          | 文件名含扩展名；`file_base64` 方式必填，`file_url` 方式可省略（从地址推断） |
| `tier`           | string   | 否   | 服务选择   | 档位                                               |
| `page_range`     | string   | 否   | 整本       | PDF 页范围                                         |
| `output_formats` | string[] | 否   | `["default"]` | 输出格式                                        |
| `wait_seconds`   | int      | 否   | 600        | 最长等待秒数，超时返回 `task_id`，用 `get_task` 续查 |

输出：见 4.5。

### 4.4 `get_task`

按任务编号查询状态，完成时返回 Markdown。

| 参数           | 类型   | 必填 | 默认 | 说明                            |
| -------------- | ------ | ---- | ---- | ------------------------------- |
| `task_id`      | string | 是   | —    | 任务编号，仅限字母、数字、`_`、`-` |
| `wait_seconds` | int    | 否   | 0    | 继续等待秒数，`0` 为只查一次     |

输出：见 4.5。

### 4.5 返回结构

| 字段                 | 类型     | 说明                                                 |
| -------------------- | -------- | ---------------------------------------------------- |
| `task_id`            | string   | 任务编号                                             |
| `status`             | string   | `running` 进行中；`completed` / `failed` / `canceled` 终态；调用失败为 `error` |
| `markdown`           | string?  | 解析结果，超过 20000 字符截断；未完成时 `null`        |
| `markdown_truncated` | bool     | `markdown` 是否被截断                                |
| `output_zip`         | string?  | 结果 ZIP 在服务端的路径；未完成时 `null`              |
| `files`              | string[] | ZIP 内文件名；未完成时 `[]`                           |
| `error`              | object?  | 解析失败原因；正常或进行中时 `null`                   |

调用失败时返回 `{"status": "error", "error": {"code": "<错误码>", "message": "<说明>"}}`，无其他字段。

| 错误码               | 说明                                     |
| -------------------- | ---------------------------------------- |
| `invalid_params`     | 参数缺失或非法（两种传入方式未二选一等） |
| `file_too_large`     | 文件超过 20 MB                            |
| `url_not_allowed`    | `file_url` 指向内网、回环等非公网地址（服务端设置 `MCP_ALLOW_PRIVATE_URL=1` 可放开） |
| `url_unreachable`    | `file_url` 无法解析或连接失败             |
| `http_<状态码>`      | `file_url` 下载返回非 2xx，如 `http_404`  |
| `invalid_request`    | 解析服务拒绝请求（如 `tier` 未开放）      |
| `connection_failed`  | 无法连接解析服务                          |
