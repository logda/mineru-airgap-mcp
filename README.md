# mineru-airgap-mcp

MinerU 4.x 的离线（airgapped）容器化部署，自带 MCP 服务。镜像在构建时把 MinerU 和全部模型打包进去，运行时不访问网络，可以直接部署到离线机器；MCP 服务把解析接口包装成工具，供 MCP 客户端直接调用（见 [4.7 MCP 服务](#47-mcp-服务)）。

构建、部署和导出离线包通过 `Makefile` 完成（`make help` 列出全部目标），每个目标背后是 `docker build`、`docker compose` 等原生命令，也可以直接执行这些命令；验证直接运行 `verify_api.py` / `verify_mcp.py` 脚本（见第五章）。

- [构建镜像](#二构建镜像)：联网机器上执行 `make build-gpu` / `make build-cpu`
- [离线部署](#三离线部署)：`make pack-gpu` 导出，拷贝到目标机，`docker load` 导入
- [使用](#四使用)：`docker compose` 管理服务，命令行解析，HTTP 接口，网页界面，[MCP 服务](#47-mcp-服务)
- [验证](#五验证)：每一步的检查命令和通过标准

## 一、项目概览

### 1.1 两种镜像

|            | GPU 镜像                                   | CPU 镜像                            |
| ---------- | ------------------------------------------ | ----------------------------------- |
| Dockerfile | `Dockerfile.gpu`                           | `Dockerfile.cpu`                    |
| 镜像名     | `mineru4-gpu:4`                            | `mineru4-cpu:4`                     |
| 编排文件   | `compose.gpu.yaml`                         | `compose.cpu.yaml`                  |
| 基础镜像   | vLLM v0.30.0（CUDA 13.0）                  | `python:3.12-slim`                  |
| 小模型后端 | Torch                                      | ONNX（CPU）                         |
| VLM 引擎   | vLLM                                       | llama.cpp                           |
| 硬件要求   | NVIDIA GPU，算力 7.5–12.1；x86_64 或 ARM64 | x86_64，不需要 GPU                  |
| 适用场景   | standard / advanced 高质量解析，生产环境   | basic / flash 档，或没有 GPU 的环境 |

两种镜像都在构建时下载 standard 档所需的全部模型（小模型 + VLM），所以四个档位都可以用。

### 1.2 目录结构

```
mineru-airgap-mcp/
├── Dockerfile.gpu  Dockerfile.cpu        镜像定义，模型在构建时打包进镜像
├── compose.gpu.yaml  compose.cpu.yaml    docker compose 编排
├── .env.example                          配置模板，复制为 .env 后使用
├── Dockerfile.mcp                        MCP 服务镜像，以及访问 OSS 用的命令行工具
├── Makefile                              构建、部署、导出离线包
├── scripts/native.sh                     macOS 原生服务的启停脚本，make native-up/down 调用
├── verify_api.py  verify_mcp.py          HTTP 接口和 MCP 服务的验证脚本，只依赖 Python 3 标准库
├── mcp_server/                           MCP 服务源码：server.py、mineru_client.py、oss_client.py
├── tests/                                MCP 服务的单元测试，.venv-mcp/bin/python -m pytest tests 运行
├── requirements-mcp.txt  requirements-dev.txt
└── README.md
```

目录下的 `.venv/` 是本地 Python 环境，与镜像构建无关，已通过 `.dockerignore` 排除，也用于 macOS 原生运行 MinerU（见 [4.8 macOS 原生开发](#48-macos-原生开发apple-silicon)）。`make native-deps` 会另外创建 `.venv-mcp/`，用于运行 MCP 服务、测试和验证脚本。

### 1.3 档位

档位表示解析质量，与 CPU / GPU 是两个独立的维度。

| 档位       | 用途                                                | 需要的模型           |
| ---------- | --------------------------------------------------- | -------------------- |
| `flash`    | 快速预览、索引；Office、HTML 等原生文档固定使用此档 | Flash OCR            |
| `basic`    | 基础 OCR、公式、表格                                | 小模型，不需要 VLM   |
| `standard` | 复杂版面、高质量解析                                | 小模型 + VLM         |
| `advanced` | 更高质量，推理开销更大                              | 与 standard 共用模型 |

规则：

- 启动参数 `--tier` 是**开放上限**，包含自身和较低的档位。本项目由 `.env` 的 `MINERU_TIER` 控制，默认 `advanced`，即四档全开。
- 请求里的 `tier` 在上限内选择；请求了未开放的档位时，创建任务返回 `400 invalid_request`，不会自动升降档。
- 请求不带 `tier` 时，按 standard → basic → flash → advanced 选择第一个可用档位。
- CPU 镜像运行 standard / advanced 需要用 llama.cpp 跑 VLM，速度较慢。只做基础解析时建议在 `.env` 中设置 `MINERU_TIER=basic`。

## 二、构建镜像

### 2.1 前置条件

- 已安装 Docker，以及 Docker Compose v2（`docker compose` 子命令）。
- 构建机可以联网：需要从 PyPI 镜像站安装依赖，并从 ModelScope（默认）或 Hugging Face 下载模型。
- 磁盘空间充足。模型权重会计入镜像，构建过程还要下载和写缓存，建议预留数十 GB。

### 2.2 构建

以下命令都在项目根目录（`mineru-airgap-mcp/`）下执行。

```bash
cp .env.example .env                              # 首次使用时创建配置

make build-gpu        # 相当于 docker build -f Dockerfile.gpu -t mineru4-gpu:4 .
make build-cpu        # 相当于 docker build -f Dockerfile.cpu -t mineru4-cpu:4 .
make build-mcp        # MCP 服务镜像；只导出离线包时需要，不随 api 启动

docker run --rm mineru4-gpu:4 mineru-kit version     # 确认镜像可运行
```

### 2.3 构建选项

| 需求                                                       | 命令中追加的参数                                               |
| ---------------------------------------------------------- | -------------------------------------------------------------- |
| 为 x86_64 服务器交叉构建（在 Apple Silicon 或 ARM 机器上） | `make build-gpu PLATFORM="--platform linux/amd64"`              |
| 从 Hugging Face 下载模型（默认 ModelScope）                | `--build-arg MODEL_SOURCE=huggingface`                         |
| 使用其他镜像标签                                           | `-t mineru4-gpu:<标签>`，并在 `.env` 中设置相同的 `MINERU_TAG` |

示例：

```bash
make build-gpu PLATFORM="--platform linux/amd64"
```

注意：

- 交叉构建时，下载模型等步骤在模拟环境中运行，耗时明显变长。条件允许时，在与目标机相同架构的机器上构建。
- 只需要小模型时，把 Dockerfile 中 `models download` 和 `models verify` 两处的 `--tier standard` 都改成 `--tier basic`。镜像不再包含 VLM，体积更小，但 standard / advanced 不可用，部署时须设置 `MINERU_TIER=basic`。

## 三、离线部署

### 3.1 流程

```
联网机器                                      离线目标机
make build-gpu  make build-mcp
make pack-gpu
dist/mineru4-offline-gpu/        拷贝整个目录      sha256sum -c SHA256SUMS
                                                  docker load -i ...tar.gz（两个镜像包）
                                                  docker compose up -d api
```

下面以 GPU 镜像为例。CPU 镜像把命令中的 `gpu` 换成 `cpu` 即可。

### 3.2 联网机器：导出离线包

在项目根目录（`mineru-airgap-mcp/`）下执行：

```bash
make pack-gpu
```

离线包同时包含 MCP 服务镜像和自带的对象存储镜像，所以执行前需要先 `make build-mcp`，并且本机已有自带存储的镜像（`docker pull docker.m.daocloud.io/rustfs/rustfs@sha256:ee717072290bec9b11abfc0365f8310b00df1cd9b3639943edae47bdef05044a`）。缺少任一镜像时，命令会提示先构建或拉取。

得到：

```
mineru4-offline-gpu/
├── mineru4-gpu-4.tar.gz               MinerU 镜像
├── mineru4-mcp-1.tar.gz               MCP 服务镜像和自带的对象存储镜像
├── SHA256SUMS                         两个镜像包的校验值
├── compose.gpu.yaml  compose.cpu.yaml
├── Dockerfile.gpu  Dockerfile.cpu  Dockerfile.mcp
├── Makefile  .env.example
├── verify_api.py  verify_mcp.py  mcp_server/  tests/  scripts/
├── requirements-mcp.txt  requirements-dev.txt
└── README.md
```

把**整个目录**拷贝到目标机。构建机的 `.env` 不会被打包。

### 3.3 离线目标机：导入并启动

目标机要求：Linux x86_64（GPU 镜像也支持 ARM64），已安装 Docker 和 Docker Compose v2；GPU 机型还需要 NVIDIA 驱动和 nvidia-container-toolkit。部署本身不需要安装 Python，也不需要联网；运行 `verify_api.py` 做验证时需要 Python 3。

以下命令都在离线包目录下执行：

```bash
sha256sum -c SHA256SUMS                       # 两行都是 OK；macOS 用 shasum -a 256 -c
docker load -i mineru4-gpu-4.tar.gz           # 输出 Loaded image: mineru4-gpu:4
docker load -i mineru4-mcp-1.tar.gz           # 输出 MCP 镜像和自带存储的镜像

cp .env.example .env                          # 按需修改，见 4.6；CPU 机器把 COMPOSE_FILE 改为 compose.cpu.yaml
docker compose up -d api
docker compose ps
```

如果构建时用了其他镜像标签，目标机的 `.env` 必须设置相同的 `MINERU_TAG`。

### 3.4 为什么可以离线运行

- 模型在构建时下载并校验，随镜像一起分发。
- 镜像内设置了 `MINERU_MODEL_SOURCE=local`，运行时只读取镜像内的模型，不访问模型站。
- 镜像内设置了 `MINERU_UPDATE_CHECK_ENABLED=false`，compose 文件启动服务时也会再设置一次，关闭新版本检查。

## 四、使用

三种方式使用同一个镜像，按需选择。

### 4.1 用 docker compose 管理服务

以下命令都在包含 compose 文件和 `.env` 的目录下执行。

```bash
docker compose up -d                      # 启动全部服务：api、webui、fileparse
docker compose up -d api                  # 只启动 api
docker compose up -d fileparse            # 启动 fileparse，会自动先启动 api
docker compose ps                         # 查看状态
docker compose logs -f api                # 查看日志
docker compose up -d --force-recreate api # 修改 .env 后重建服务
docker compose rm -sf api                 # 停止并移除 api
docker compose down                       # 停止并移除全部服务
```

| 服务        | 宿主机端口                  | 作用                            | 说明                                          |
| ----------- | --------------------------- | ------------------------------- | --------------------------------------------- |
| `api`       | `API_PORT`，默认 8000       | 异步任务接口 `/v1/tasks`        | 加载模型。交互文档：`http://<主机>:8000/docs` |
| `fileparse` | `FILEPARSE_PORT`，默认 8003 | 单文件同步接口 `/v1/file_parse` | 不加载模型，转发给 `api`                      |
| `webui`     | `WEBUI_PORT`，默认 7860     | 网页界面                        | 在容器内自带一套解析服务，与 `api` 相互独立   |

注意：

- 使用哪个编排文件由 `.env` 中的 `COMPOSE_FILE` 决定。临时切换时在命令中加 `-f`，例如 `docker compose -f compose.cpu.yaml up -d api`。
- `api` 和 `webui` 各自加载一份模型。显存或内存不足时只启动其中一个。
- 上传文件和解析结果保存在 `DATA_DIR/api`，`fileparse` 的状态保存在 `DATA_DIR/fileparse`。`docker compose down` 不会删除这些文件。解析结果有保留期限，请在过期前下载。

### 4.2 命令行一次性解析

适合批处理，不启动常驻服务。每次运行都会重新加载模型。

把当前目录挂载到容器的 `/work`，输入和输出都直接写宿主机路径：

```bash
# CPU 镜像
docker run --rm -v "$PWD:/work" -w /work mineru4-cpu:4 \
  mineru-kit parse report.pdf -o out --tier flash

# GPU 镜像
docker run --rm --gpus all --ipc=host --shm-size 32g \
  --ulimit memlock=-1 --ulimit stack=67108864 \
  -v "$PWD:/work" -w /work mineru4-gpu:4 \
  mineru-kit parse report.pdf -o out --tier flash
```

其他用法：

```bash
mineru-kit parse report.pdf -o report.md --tier basic              # 输出单个 Markdown 文件
mineru-kit parse ./documents -o ./out --format zip --tier standard # 批量解析并打包
mineru-kit parse report.pdf -o out --tier basic --pages 1-5        # 只解析指定页
```

PDF 不指定 `--tier` 时默认 standard。完整参数执行 `mineru-kit parse --help` 查看：

```bash
docker run --rm mineru4-cpu:4 mineru-kit parse --help
```

### 4.3 HTTP：单文件同步接口

上传一个文件，等待解析完成后直接返回附件，适合简单集成。接口只接受 `multipart/form-data`。

```bash
curl -s -D - --max-time 600 -o report.zip \
  -F 'file=@report.pdf' \
  -F 'tier=flash' \
  -F 'output_formats=default' -F 'output_formats=docx' \
  http://127.0.0.1:8003/v1/file_parse

unzip -l report.zip
```

| 字段             | 默认值     | 说明                                                             |
| ---------------- | ---------- | ---------------------------------------------------------------- |
| `file`           | 必填       | 一个文件，保留扩展名                                             |
| `tier`           | 由服务选择 | `flash` / `basic` / `standard` / `advanced`，仅对 PDF 和图片生效 |
| `ocr_mode`       | `auto`     | `auto` / `txt` / `ocr`                                           |
| `page_range`     | 整本       | PDF 页范围，例如 `1-5`、`r1`、`all`                              |
| `output_formats` | `default`  | `default` / `docx` / `html` / `latex`，多个格式重复填写该字段    |
| `wait_timeout`   | `3600`     | 最长等待秒数，`0`–`3600`                                         |
| `request_id`     | 自动生成   | 提前指定后，连接中断时可用于查询                                 |

返回：

- `200`：正文是 ZIP、DOCX 或 HTML 附件。`default` 格式的 ZIP 包含 `markdown.md`、`middle_json.json`、`structured_content.json`，带图片时还有 `images/`。
- `202`：等待超时，正文是 JSON 状态。带上 `Location` 指向的地址继续查询，完成后从 `result_url` 下载：

```bash
curl -s http://127.0.0.1:8003/v1/file_parse/<request_id>                        # 查询状态
curl -s -o report.zip http://127.0.0.1:8003/v1/file_parse/<request_id>/result    # 下载结果
```

- 其他错误：正文是 JSON，`error.code` 和 `error.message` 说明原因。

该接口自身不做认证，只应开放给本机或可信网络。想快速验证时，可以直接用项目自带的 `verify_api.py file-parse`，见 5.9。

### 4.4 HTTP：异步任务接口

创建任务、上传、轮询、下载四步。需要 Bash、curl、jq。

```bash
API=http://127.0.0.1:8000
FILE=report.pdf
WORK=$(mktemp -d)
AUTH=()        # 启用 API Key 时改为：AUTH=(-H "Authorization: Bearer <KEY>")

# 1. 创建任务：提交文件名和真实字节数
jq -n --arg name "$(basename "$FILE")" --argjson bytes "$(wc -c < "$FILE" | tr -d '[:space:]')" \
  '{files:[{file_name:$name,bytes:$bytes}],output_formats:["default"]}' > "$WORK/request.json"
curl -s -X POST "$API/v1/tasks" -H 'Content-Type: application/json' "${AUTH[@]}" \
  --data-binary @"$WORK/request.json" -o "$WORK/create.json"
TASK_ID=$(jq -r '.task_id' "$WORK/create.json")

# 2. 上传：响应中给出 upload.url 时才需要，并带上返回的请求头
UPLOAD_URL=$(jq -r '.files[0].upload.url // empty' "$WORK/create.json")
if [ -n "$UPLOAD_URL" ]; then
  HEADERS=()
  while IFS= read -r h; do HEADERS+=(-H "$h"); done \
    < <(jq -r '.files[0].upload.headers | to_entries[] | "\(.key): \(.value)"' "$WORK/create.json")
  curl -s -X PUT --upload-file "$FILE" "${HEADERS[@]}" "$UPLOAD_URL" -o "$WORK/upload.json"
fi

# 3. 轮询：files[0].status 变为 completed
curl -s "$API/v1/tasks/$TASK_ID" | jq '.files[0].status, .files[0].error'

# 4. 下载结果
RESULT_URL=$(curl -s "$API/v1/tasks/$TASK_ID" | jq -r '.files[0].result_url')
curl -s -o result.zip "$RESULT_URL"
unzip -l result.zip
```

创建任务时还可以在 JSON 顶层设置 `tier`、`ocr_mode`、`page_range`。完整字段见 `http://<主机>:8000/docs`。

上面的脚本用来说明接口的调用步骤。实际验证时不需要手写这些请求，直接用项目自带的 `verify_api.py tasks`，见 5.10。

### 4.5 网页界面

```bash
docker compose up -d webui
```

浏览器打开 `http://<主机>:7860`，上传文件后选择档位解析，结果可以在页面上预览和下载。

### 4.6 配置项

复制 `.env.example` 为 `.env` 后修改。

| 配置             | 默认值             | 说明                                                      |
| ---------------- | ------------------ | --------------------------------------------------------- |
| `COMPOSE_FILE`   | `compose.gpu.yaml` | 使用的编排文件，CPU 机器改为 `compose.cpu.yaml`           |
| `MINERU_TAG`     | `4`                | 镜像标签                                                  |
| `MINERU_TIER`    | `advanced`         | 服务开放的最高档位                                        |
| `API_PORT`       | `8000`             | `api` 端口                                                |
| `WEBUI_PORT`     | `7860`             | `webui` 端口                                              |
| `FILEPARSE_PORT` | `8003`             | `fileparse` 端口                                          |
| `DATA_DIR`       | `./data`           | 上传文件和结果的保存目录                                  |
| `MINERU_API_KEY` | 空                 | 设置后，调用 `api` 需要携带 `Authorization: Bearer <KEY>` |
| `MCP_PORT`       | `8004`             | `mcp` 端口                                                |
| `MINERU_MCP_TAG` | `1`                | MCP 镜像标签                                              |
| `MCP_API_KEY`    | 空                 | 设置后，MCP 请求需要携带 `Authorization: Bearer <KEY>`    |
| `MCP_MAX_FILE_MB`| `20`               | Base64 方式的文件大小上限，超过时改用 OSS                 |
| `OSS_ENDPOINT`   | 空                 | S3 兼容对象存储地址；使用自带存储时由启动命令自动设置     |
| `OSS_ACCESS_KEY` `OSS_SECRET_KEY` | 空 | 对象存储的访问密钥                                        |
| `OSS_BUCKET`     | 空                 | 存储桶；`oss_path` 不带存储桶时使用它                     |
| `OSS_REGION`     | `us-east-1`        | 对象存储的区域                                            |
| `OSS_PATH_STYLE` | `1`                | 地址形式为 `<地址>/<存储桶>/<对象键>` 时填 `1`，阿里云 OSS 填 `0` |
| `OSS_PORT`       | `9000`             | 自带存储在宿主机上的端口，仅监听 `127.0.0.1`              |

用 `make` 执行命令时，`.env` 中的值生效；命令行给出的 `make 变量=值` 优先于 `.env`。

### 4.7 MCP 服务

MCP 服务把解析接口包装成三个工具，通过 Streamable HTTP 提供给 MCP 客户端：

| 工具             | 作用                                                                 |
| ---------------- | -------------------------------------------------------------------- |
| `list_tiers`     | 列出当前开放的档位                                                   |
| `parse_document` | 提交一个文档，等待解析完成，返回 Markdown（超长部分截断）和结果清单 |
| `get_task`       | 按任务编号查询状态；解析未完成时可以继续等待                         |

文档有两种传入方式，二选一：

- `file_base64` + `file_name`：文件内容直接放进请求，适合小文件，受 `MCP_MAX_FILE_MB` 限制。
- `oss_path`：对象存储中的路径（`存储桶/对象键` 或 `对象键`），MCP 服务自行读取，适合大文件。共享目录场景下，先把文件放入对象存储，再把路径交给 MCP。

对象存储可以用已有的 S3 兼容服务（阿里云 OSS、MinIO 等），也可以使用项目自带的对象存储：

```bash
# 方式一：使用已有的对象存储。在 .env 中填写 OSS_ENDPOINT、OSS_ACCESS_KEY、OSS_SECRET_KEY、OSS_BUCKET
make mcp-up

# 方式二：使用自带的对象存储。只需要在 .env 中设置 OSS_ACCESS_KEY、OSS_SECRET_KEY、OSS_BUCKET
make mcp-up-bundled
```

两种方式都要求 `api` 已启动（`make up`）。客户端连接地址为 `http://<主机>:8004/mcp`；设置了 `MCP_API_KEY` 时请求需要携带 `Authorization: Bearer <KEY>`。服务监听 `0.0.0.0`，对外开放时请务必设置 `MCP_API_KEY`。

验证（`verify_mcp.py` 只依赖 Python 3 标准库，设置了 `MCP_API_KEY` 时加 `--api-key <KEY>`）：

```bash
python3 verify_mcp.py <文档>                                # Base64 方式
python3 verify_mcp.py <文档> --oss-path <存储桶/对象键>     # OSS 方式
```

通过标准：输出 Markdown 的开头。用自带存储完整走一遍 OSS 方式（启动、上传、解析）：

```bash
make mcp-up-bundled
set -a; . ./.env; set +a                                    # 把 .env 的 OSS_* 导入环境
OSS_ENDPOINT=http://127.0.0.1:$OSS_PORT python3 -m mcp_server.oss_client put <存储桶/对象键> <文档>
python3 verify_mcp.py <文档> --oss-path <存储桶/对象键>
```

### 4.8 macOS 原生开发（Apple Silicon）

在 Apple Silicon 上可以不通过 Docker，原生运行 MinerU 和 MCP 服务：MinerU 4.x 官方支持 macOS 原生安装，推理可使用 MPS/Metal 加速，而 Docker 流程不提供该加速。原生模式适合本机开发调试；离线交付到 Linux 服务器仍使用第二、三章的 Docker 镜像。

```bash
make native-deps                        # 首次：安装 MinerU 到 .venv，并准备好 .venv-mcp
make native-up                          # 一键后台启动 API（8000）和 MCP（8004），等待就绪后返回
python3 verify_mcp.py <文档>            # 验证 MCP 服务
make native-down                        # 一键停止两个服务
```

说明：

- `native-deps` 使用 [uv](https://docs.astral.sh/uv/) 安装（官方推荐方式），未安装时先执行 `brew install uv`。
- 首次解析会自动下载模型（约 2–3 GB）。想提前下载可执行 `.venv/bin/mineru-kit models download --tier standard`。
- 日志在 `data/native/api.log` 和 `data/native/mcp.log`，用 `tail -f` 查看；PID 文件也在该目录，`native-down` 据此停止服务，重复执行不会报错。
- 端口、档位、OSS 等配置复用 `.env`（`API_PORT`、`MINERU_TIER`、`MCP_PORT`、`OSS_*` 等）。
- 原生服务与 Docker 服务共用 8000/8004 端口，二者不要同时启动。
- 5.2 的模型校验仅适用于 Docker 镜像；原生模式用 `verify_api.py` / `verify_mcp.py` 验证接口。
- `.venv` 已被 `.dockerignore` 排除，原生安装不影响镜像构建与离线包。

## 五、验证

按顺序执行。每一步都给出命令和通过标准，前一步不通过时先解决再继续。

| 序号 | 验证内容             | 在哪台机器     | 通过标准             |
| ---- | -------------------- | -------------- | -------------------- |
| 1    | 镜像可运行           | 构建机         | 输出 4.x 版本号      |
| 2    | 模型完整且不联网     | 构建机、目标机 | 退出码为 0           |
| 3    | GPU 可用             | 目标机（GPU）  | 列出显卡             |
| 4    | 离线包完整           | 拷贝后         | 校验输出 `OK`        |
| 5    | 镜像导入成功         | 目标机         | 镜像在列表中         |
| 6    | 服务健康             | 目标机         | 容器为 `healthy`     |
| 7    | 档位上限正确         | 目标机         | `data` 包含四个档位  |
| 8    | 命令行解析           | 目标机         | 生成解析结果         |
| 9    | 同步接口解析         | 目标机         | `200` 加 ZIP 附件    |
| 10   | 异步任务接口         | 目标机         | 下载到 `result.zip`  |
| 11   | 网页界面             | 目标机         | 页面可打开并完成解析 |
| 12   | API Key 生效（可选） | 目标机         | 无 Key 返回 401      |
| 13   | 档位限制生效（可选） | 目标机         | 超限请求返回 400     |
| 14   | MCP 服务（可选）      | 目标机         | 返回 Markdown        |

### 5.1 镜像可运行

```bash
docker image ls mineru4-gpu:4          # CPU 镜像改为 mineru4-cpu:4，下同
docker run --rm mineru4-gpu:4 mineru-kit version; echo "exit=$?"
```

通过标准：`docker image ls` 能列出镜像；版本号为 4.x；`exit=0`。

### 5.2 模型完整，且不联网可用

`--network none` 让容器完全断网，能通过说明镜像自带了全部模型。

```bash
# GPU 镜像
docker run --rm --network none mineru4-gpu:4 \
  mineru-kit models verify --tier standard --small-backend torch --vlm-engine vllm; echo "exit=$?"

# CPU 镜像
docker run --rm --network none mineru4-cpu:4 \
  mineru-kit models verify --tier standard --small-backend onnx --vlm-engine llama-cpp; echo "exit=$?"
```

通过标准：`exit=0`，输出中没有缺失或下载失败的提示。退出码非 0 时，输出会指出缺失的模型文件，回到第二章重新构建。

### 5.3 GPU 可用

仅 GPU 机型。

```bash
docker run --rm --gpus all mineru4-gpu:4 nvidia-smi
```

通过标准：列出 NVIDIA 显卡。报错 `could not select device driver "nvidia"` 表示没有安装 nvidia-container-toolkit，或驱动不可用。

### 5.4 离线包完整

导出后在构建机执行一次，拷贝到目标机后再执行一次。

```bash
cd mineru4-offline-gpu
sha256sum -c SHA256SUMS                       # macOS 用 shasum -a 256 -c
```

通过标准：两个镜像包都是 `OK`。`FAILED` 表示拷贝过程中文件损坏，重新拷贝。

### 5.5 镜像导入成功

```bash
docker load -i mineru4-gpu-4.tar.gz
docker image ls mineru4-gpu:4
```

通过标准：`docker load` 输出 `Loaded image: mineru4-gpu:4`；镜像在列表中。然后重复 5.1 和 5.2，确认目标机上镜像同样可用。

### 5.6 服务健康

```bash
docker compose up -d api
docker compose ps
curl -s http://127.0.0.1:8000/v1/health; echo
```

通过标准：

- `docker compose ps` 中 `api` 的状态为 `Up ... (healthy)`。
- `/v1/health` 返回类似 `{"status":"ok","version":"4.x.x",...}`。

健康检查不会加载模型，容器正常会在 1 分钟左右变为 `healthy`。长时间未就绪时查看日志：`docker compose logs api`。

### 5.7 档位上限正确

```bash
curl -s http://127.0.0.1:8000/v1/tiers; echo
```

通过标准：`MINERU_TIER=advanced` 时，`data` 中包含 `flash`、`basic`、`standard`、`advanced` 四项。只列出部分档位时，检查 `.env` 中的 `MINERU_TIER`，修改后执行 `docker compose up -d --force-recreate api`。

### 5.8 命令行解析

准备一份测试文档。文本型 PDF 走原生文本解析，不触发模型推理；要同时验证模型推理，请使用扫描版 PDF 或图片。

```bash
mkdir -p verify-out
docker run --rm --network none -v "$PWD:/work" -w /work mineru4-cpu:4 \
  mineru-kit parse report.pdf -o verify-out --tier flash
ls verify-out
```

通过标准：命令退出码为 0，输出目录中有 Markdown 结果（文档含图片时还有图片目录），Markdown 内容与原文对应。扫描件用 `--tier basic` 再测一次，可以确认小模型推理正常。

### 5.9 同步接口解析

这一步同时验证 `fileparse` 能通过 compose 内部网络访问 `api`。`verify_api.py` 只依赖 Python 3 标准库，不需要安装任何包，在任意能访问服务的机器上执行即可。

```bash
docker compose up -d fileparse
docker compose ps                        # api 和 fileparse 都应为 healthy

python3 verify_api.py file-parse report.pdf --tier flash
```

通过标准：

- 输出 `HTTP 200` 和 `X-Task-ID`（`job_...`）。
- `ZIP 内容` 中包含 `markdown.md`、`middle_json.json`、`structured_content.json`。
- 打印的 `markdown.md` 开头与原文对应，结果保存为 `report-file-parse.zip`。

返回 `202` 时脚本会自动继续查询并下载。脚本报错时，输出中有接口返回的 `error.code` 和 `error.message`；也可以查看 `docker compose logs fileparse`。

没有 Python 时，可以用 curl 发送同样的请求：

```bash
curl -s -D - --max-time 600 -o report.zip \
  -F 'file=@report.pdf' -F 'tier=flash' -F 'output_formats=default' \
  http://127.0.0.1:8003/v1/file_parse

unzip -l report.zip
unzip -p report.zip markdown.md | head
```

通过标准：响应头第一行为 `HTTP/1.1 200 OK`，`Content-Type: application/zip`，带有 `X-Request-ID` 和 `X-Task-ID`；ZIP 内容和 `markdown.md` 的要求同上。

### 5.10 异步任务接口

`verify_api.py` 会依次完成创建任务、上传、轮询和下载，并打印每一步的结果。

```bash
python3 verify_api.py tasks report.pdf            # 启用 API Key 时加 --api-key <KEY>
```

通过标准：

- 输出 `1. 任务已创建`，任务 ID 形如 `job_...`。
- 依次输出 `2. 文件已上传`、`3. 查询任务状态`、`4. 结果已下载`，退出码为 0。
- `ZIP 内容` 中包含 `markdown.md` 等文件，结果保存为 `report-tasks.zip`。

状态为 `failed` 时，脚本会打印接口返回的 `error`。想逐步观察接口的请求和响应，按 4.4 的 curl 步骤执行，通过标准相同。

### 5.11 网页界面

```bash
docker compose up -d webui
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:7860/                 # 预期 200
```

浏览器打开 `http://<主机>:7860`，上传测试文档，选择档位并解析。

通过标准：页面可以打开；解析完成后能预览并下载结果。

### 5.12 API Key 生效（可选）

在 `.env` 中设置 `MINERU_API_KEY`，执行 `docker compose up -d --force-recreate api fileparse`。

```bash
BODY='{"files":[{"file_name":"report.pdf","bytes":1000}],"output_formats":["default"]}'
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/v1/tasks \
  -H 'Content-Type: application/json' -d "$BODY"                                  # 预期 401
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/v1/tasks \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer <KEY>' -d "$BODY"  # 预期 200
```

### 5.13 档位限制生效（可选）

在 `.env` 中设置 `MINERU_TIER=flash`，执行 `docker compose up -d --force-recreate api`。

```bash
curl -s http://127.0.0.1:8000/v1/tiers; echo       # 预期 data 中只有 flash

BODY='{"files":[{"file_name":"report.pdf","bytes":1000}],"tier":"standard","output_formats":["default"]}'
curl -s -X POST http://127.0.0.1:8000/v1/tasks -H 'Content-Type: application/json' -d "$BODY"; echo
```

通过标准：`/v1/tiers` 只列出 `flash`；第二个请求返回 `400`，其中 `error.code` 为 `invalid_request`，`error.param` 为 `tier`。测完后把 `MINERU_TIER` 改回需要的值并重建服务。

### 5.14 MCP 服务（可选）

先按 4.7 启动 `mcp`，然后执行：

```bash
python3 verify_mcp.py <文档>
```

通过标准：依次输出连接成功、工具列表、可用档位，最后是 Markdown 的开头。设置了 `MCP_API_KEY` 时，不带请求头的请求应返回 `401`。

### 5.15 常见问题

| 现象                                   | 原因                                                 | 处理                                                                                                |
| -------------------------------------- | ---------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| 构建时下载模型失败                     | 构建机无法访问 ModelScope                            | 等待后重试，或构建时加 `--build-arg MODEL_SOURCE=huggingface`                                       |
| `docker compose` 报找不到 compose 文件 | `.env` 中的 `COMPOSE_FILE` 写错，或不在项目目录执行  | 在包含 compose 文件的目录执行；检查 `COMPOSE_FILE`                                                  |
| `docker compose` 报镜像不存在          | 镜像未构建或未导入；或 `MINERU_TAG` 与镜像标签不一致 | 回到第二章或 3.3；核对 `docker image ls` 与 `.env`                                                  |
| 容器启动后立即退出                     | GPU 不可用，或显存不足                               | `docker compose logs api`；确认 5.3 通过                                                            |
| 容器长时间 `starting` 或 `unhealthy`   | 服务启动失败或卡住                                   | 健康检查不加载模型，正常应在 1 分钟左右变为 `healthy`；超时时 `docker compose logs <服务>` 查看原因 |
| 第一次解析很慢                         | 首次请求需要加载模型                                 | 属于正常现象，后续请求会明显变快                                                                    |
| `exec format error`                    | 镜像架构与 CPU 不一致                                | 构建时加 `--platform linux/amd64`，重新构建并导出                                                   |
| 导入时校验 `FAILED`                    | 镜像包拷贝损坏                                       | 重新拷贝镜像包和 `SHA256SUMS`                                                                     |
| MCP 返回 401 | 未携带或携带了错误的 `MCP_API_KEY` | 请求头加 `Authorization: Bearer <KEY>` |
| MCP 返回 `oss_not_configured` | 未配置对象存储 | 填写 `.env` 的 `OSS_*` 后执行 `make mcp-up`，或改用 `make mcp-up-bundled` |
| 端口被占用                             | 默认端口已被其他程序使用                             | 修改 `.env` 中的端口，执行 `docker compose up -d --force-recreate`                                  |
| `fileparse` 返回 502                   | `api` 未就绪，或 API Key 不一致                      | `docker compose ps` 确认 `api` 为 `healthy`；修改 Key 后两个服务都要重建                            |
| 请求返回 `400 invalid_request`         | 请求了未开放的档位，或参数非法                       | 查看 `/v1/tiers` 和响应中的 `error.param`                                                           |
| CPU 机器上 standard / advanced 很慢    | 需要用 CPU 运行 VLM                                  | 设置 `MINERU_TIER=basic`，或改用 GPU 镜像                                                           |

## 六、参考

- 源码与文档：<https://github.com/opendatalab/MinerU>（`docs/zh/usage/` 下的 `tiers.md`、`cli_tools.md`、`tasks.md`、`file_parse.md`）
- 官方 Docker 部署说明：`docs/zh/quick_start/docker_deployment.md`
