SHELL := /bin/sh
.DEFAULT_GOAL := help

PY := .venv-mcp/bin/python
PIP_INDEX := https://mirrors.aliyun.com/pypi/simple
COMPOSE := docker compose

# 构建时追加的参数，例如 PLATFORM="--platform linux/amd64"
PLATFORM :=
# 操作的服务名，留空表示全部
SERVICE :=
# 验证用的测试文档
TEST_FILE :=
# 验证结果的保存目录
VERIFY_OUT := verify-out
# MCP 镜像标签、端口，以及 OSS 对象路径（oss-put 和 verify-mcp 使用）
MCP_TAG ?= $(MINERU_MCP_TAG)
MCP_PORT ?= 8004
OSS_PATH ?=
TEST_TIER ?= flash
# 要上传到 OSS 的文件，用法 make oss-put OSS_PATH=桶/键 FILE=文件
FILE ?=
# 自带存储在宿主机上的端口
OSS_PORT ?= 9000
# 离线包中除 MinerU 镜像外还要导出的镜像，由 pack 目标按实际存在的镜像追加
EXTRA_IMAGES ?= $(MCP_IMAGE) docker.m.daocloud.io/rustfs/rustfs@sha256:ee717072290bec9b11abfc0365f8310b00df1cd9b3639943edae47bdef05044a

# .env 中的每一项：调用者用环境变量或命令行给出的值优先，其次才是 .env 中的值
DOTENV_KEYS := $(shell sed -nE 's/^([A-Za-z_][A-Za-z0-9_]*)[?:]?=.*/\1/p' .env 2>/dev/null)
$(foreach k,$(DOTENV_KEYS),$(if $(filter environment command line,$(origin $(k))),$(eval _ENV_$(k) := $($(k)))))
-include .env
$(foreach k,$(DOTENV_KEYS),$(if $(_ENV_$(k)),$(eval $(k) := $(_ENV_$(k)))))

# Makefile 中的默认值；.env 或调用者可以覆盖
MINERU_TAG ?= 4
API_PORT ?= 8000
MINERU_MCP_TAG ?= $(MCP_TAG)
export MINERU_MCP_TAG

GPU_IMAGE := mineru4-gpu:$(MINERU_TAG)
CPU_IMAGE := mineru4-cpu:$(MINERU_TAG)
MCP_IMAGE := mineru4-mcp:$(MCP_TAG)
OSS_ENV := OSS_ENDPOINT="$(OSS_ENDPOINT)" OSS_ACCESS_KEY="$(OSS_ACCESS_KEY)" OSS_SECRET_KEY="$(OSS_SECRET_KEY)" OSS_BUCKET="$(OSS_BUCKET)" OSS_REGION="$(OSS_REGION)" OSS_PATH_STYLE="$(OSS_PATH_STYLE)"

IS_CPU := $(filter %compose.cpu.yaml,$(COMPOSE_FILE))
VERIFY_IMAGE := $(if $(IS_CPU),$(CPU_IMAGE),$(GPU_IMAGE))
SMALL_BACKEND := $(if $(IS_CPU),onnx,torch)
VLM_ENGINE := $(if $(IS_CPU),llama-cpp,vllm)
TEST_BASE := $(basename $(notdir $(TEST_FILE)))

.PHONY: help deps build-gpu build-cpu build-mcp test up down ps logs verify verify-mcp oss-put mcp-up mcp-up-bundled test-integration \
	pack-gpu pack-cpu clean

help: ## 列出所有目标
	@grep -hE '^[a-zA-Z_%-]+( [a-zA-Z_%-]+)*:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

deps: $(PY) ## 安装开发依赖
	$(PY) -m pip install -r requirements-dev.txt -i $(PIP_INDEX)

$(PY):
	python3 -m venv .venv-mcp

build-gpu: ## 构建 GPU 镜像
	docker build $(PLATFORM) -f Dockerfile.gpu -t $(GPU_IMAGE) .

build-cpu: ## 构建 CPU 镜像
	docker build $(PLATFORM) -f Dockerfile.cpu -t $(CPU_IMAGE) .

build-mcp: ## 构建 MCP 服务镜像
	docker build $(PLATFORM) -f Dockerfile.mcp -t $(MCP_IMAGE) .

test: $(PY) ## 运行 MCP 服务的单元测试
	$(PY) -m pytest tests -v

up: ## 启动服务，默认全部；只启动部分时加 SERVICE=api
	$(COMPOSE) up -d $(SERVICE)

down: ## 停止并移除全部服务
	$(COMPOSE) down

ps: ## 查看服务状态
	$(COMPOSE) ps

logs: ## 查看日志，默认全部；只看部分时加 SERVICE=api
	$(COMPOSE) logs -f $(SERVICE)

# 模型完整、服务健康、档位上限、同步接口、异步任务接口
verify: ## 部署后逐项验证，需要 TEST_FILE
	@test -n "$(TEST_FILE)" || { echo "用法：make verify TEST_FILE=<测试文档>"; exit 1; }
	@test -f "$(TEST_FILE)" || { echo "文件不存在：$(TEST_FILE)"; exit 1; }
	docker run --rm --network none $(VERIFY_IMAGE) mineru-kit models verify --tier standard --small-backend $(SMALL_BACKEND) --vlm-engine $(VLM_ENGINE)
	curl -sf http://127.0.0.1:$(API_PORT)/v1/health; echo
	curl -sf http://127.0.0.1:$(API_PORT)/v1/tiers; echo
	mkdir -p $(VERIFY_OUT)
	rm -f $(VERIFY_OUT)/$(TEST_BASE)-file-parse.zip $(VERIFY_OUT)/$(TEST_BASE)-tasks.zip
	MINERU_API_KEY="$(MINERU_API_KEY)" $(PY) verify_api.py file-parse "$(TEST_FILE)" --tier flash -o $(VERIFY_OUT)/$(TEST_BASE)-file-parse.zip
	MINERU_API_KEY="$(MINERU_API_KEY)" $(PY) verify_api.py tasks "$(TEST_FILE)" --tier flash -o $(VERIFY_OUT)/$(TEST_BASE)-tasks.zip

# 导出离线包：先检查镜像存在，再保存镜像、拷贝部署文件、生成校验值
# 通过 MCP 服务完成一次解析，同时验证 file_base64 方式或 --oss-path 方式
verify-mcp: $(PY) ## 验证 MCP 服务，需要 TEST_FILE；可加 OSS_PATH=桶/键 改用 OSS 方式
	@test -n "$(TEST_FILE)" || { echo "用法：make verify-mcp TEST_FILE=<测试文档> [OSS_PATH=桶/键]"; exit 1; }
	$(PY) verify_mcp.py "$(TEST_FILE)" --url http://127.0.0.1:$(MCP_PORT) \
		$(if $(MCP_API_KEY),--api-key "$(MCP_API_KEY)") --tier $(TEST_TIER) $(if $(OSS_PATH),--oss-path $(OSS_PATH))

oss-put: $(PY) ## 上传文件到 OSS，用法 make oss-put OSS_PATH=桶/键 FILE=文件
	@test -n "$(OSS_PATH)" -a -n "$(FILE)" || { echo "用法：make oss-put OSS_PATH=桶/键 FILE=文件"; exit 1; }
	env $(OSS_ENV) $(PY) -m mcp_server.oss_client put "$(OSS_PATH)" "$(FILE)"

mcp-up: ## 启动 MCP 服务，使用已有的 OSS；地址和账号写在 .env 的 OSS_* 中
	$(COMPOSE) --profile mcp up -d mcp

mcp-up-bundled: ## 启动 MCP 服务和自带的存储；需要在 .env 中设置 OSS_ACCESS_KEY、OSS_SECRET_KEY、OSS_BUCKET
	OSS_ENDPOINT=http://oss:9000 OSS_PATH_STYLE=1 $(COMPOSE) --profile mcp-bundled-oss up -d mcp oss
	OSS_ENDPOINT=http://oss:9000 OSS_PATH_STYLE=1 $(COMPOSE) --profile mcp-bundled-oss run --rm oss-init

# 上传测试文件到自带存储，再通过 MCP 用 OSS 方式解析
test-integration: ## 用自带存储验证 OSS 方式，需要 TEST_FILE；会先启动 mcp-up-bundled
	$(MAKE) mcp-up-bundled
	$(MAKE) oss-put OSS_PATH=$(OSS_BUCKET)/$(TEST_BASE) FILE=$(TEST_FILE) OSS_ENDPOINT=http://127.0.0.1:$(OSS_PORT)
	$(MAKE) verify-mcp TEST_FILE=$(TEST_FILE) OSS_PATH=$(OSS_BUCKET)/$(TEST_BASE)

pack-gpu pack-cpu: PACK_FLAVOR = $(@:pack-%=%)
pack-gpu pack-cpu: ## 导出离线包到 dist/mineru4-offline-<类型>/
	@test -n "$$(docker image ls -q mineru4-$(PACK_FLAVOR):$(MINERU_TAG))" || \
		{ echo "镜像不存在：mineru4-$(PACK_FLAVOR):$(MINERU_TAG)，先执行 make build-$(PACK_FLAVOR)"; exit 1; }
	mkdir -p dist/mineru4-offline-$(PACK_FLAVOR)
	docker save mineru4-$(PACK_FLAVOR):$(MINERU_TAG) | gzip > dist/mineru4-offline-$(PACK_FLAVOR)/mineru4-$(PACK_FLAVOR)-$(MINERU_TAG).tar.gz
	@for image in $(EXTRA_IMAGES); do docker image inspect $$image >/dev/null 2>&1 || \
		{ echo "镜像不存在：$$image，先执行 make build-mcp（或拉取自带存储的镜像）"; exit 1; }; done
	docker save $(EXTRA_IMAGES) | gzip > dist/mineru4-offline-$(PACK_FLAVOR)/mineru4-mcp-$(MCP_TAG).tar.gz
	mkdir -p dist/mineru4-offline-$(PACK_FLAVOR)/mcp_server dist/mineru4-offline-$(PACK_FLAVOR)/tests
	cp Dockerfile.gpu Dockerfile.cpu Dockerfile.mcp compose.gpu.yaml compose.cpu.yaml .env.example verify_api.py verify_mcp.py README.md Makefile requirements-mcp.txt requirements-dev.txt dist/mineru4-offline-$(PACK_FLAVOR)/
	cp mcp_server/*.py dist/mineru4-offline-$(PACK_FLAVOR)/mcp_server/
	cp tests/*.py dist/mineru4-offline-$(PACK_FLAVOR)/tests/
	cd dist/mineru4-offline-$(PACK_FLAVOR) && \
		if command -v sha256sum >/dev/null 2>&1; then sha256sum *.tar.gz > SHA256SUMS; \
		else shasum -a 256 *.tar.gz > SHA256SUMS; fi
	@ls -lh dist/mineru4-offline-$(PACK_FLAVOR)

clean: ## 删除 dist/ 和 verify-out/
	rm -rf dist $(VERIFY_OUT)
