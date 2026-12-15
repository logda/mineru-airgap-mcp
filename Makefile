SHELL := /bin/sh
.DEFAULT_GOAL := help

PY := .venv-mcp/bin/python
PIP_INDEX := https://mirrors.aliyun.com/pypi/simple
COMPOSE := docker compose

# macOS 原生运行（不走 Docker）使用的本地环境，见 README 4.8
NATIVE_PY := .venv/bin/python
NATIVE_KIT := .venv/bin/mineru-kit

# 构建时追加的参数，例如 PLATFORM="--platform linux/amd64"
PLATFORM :=
# 操作的服务名，留空表示全部
SERVICE :=

# docker compose 自身也读取 .env；这里 include 是给 make 变量用的，命令行 make 变量=值 优先
-include .env

# Makefile 中的默认值；.env 或调用者可以覆盖
MINERU_TAG ?= 4
MINERU_MCP_TAG ?= 1
API_PORT ?= 8000
MCP_PORT ?= 8004
DATA_DIR ?= ./data
MCP_MAX_FILE_MB ?= 20
export MINERU_MCP_TAG

GPU_IMAGE := mineru4-gpu:$(MINERU_TAG)
CPU_IMAGE := mineru4-cpu:$(MINERU_TAG)
MCP_IMAGE := mineru4-mcp:$(MINERU_MCP_TAG)
OSS_ENV := OSS_ENDPOINT="$(OSS_ENDPOINT)" OSS_ACCESS_KEY="$(OSS_ACCESS_KEY)" OSS_SECRET_KEY="$(OSS_SECRET_KEY)" OSS_BUCKET="$(OSS_BUCKET)" OSS_REGION="$(OSS_REGION)" OSS_PATH_STYLE="$(OSS_PATH_STYLE)"

# 离线包中除 MinerU 镜像外还要导出的镜像
EXTRA_IMAGES ?= $(MCP_IMAGE) docker.m.daocloud.io/rustfs/rustfs@sha256:ee717072290bec9b11abfc0365f8310b00df1cd9b3639943edae47bdef05044a

.PHONY: help build-gpu build-cpu build-mcp up down mcp-up mcp-up-bundled \
	native-deps native-up native-down pack-gpu pack-cpu clean

help: ## 列出所有目标
	@grep -hE '^[a-zA-Z_%-]+( [a-zA-Z_%-]+)*:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

# 内部依赖：创建 .venv-mcp 并安装开发依赖，由需要它的目标自动触发
deps: $(PY)
	$(PY) -m pip install -r requirements-dev.txt -i $(PIP_INDEX)

$(PY):
	python3 -m venv .venv-mcp

build-gpu: ## 构建 GPU 镜像
	docker build $(PLATFORM) -f Dockerfile.gpu -t $(GPU_IMAGE) .

build-cpu: ## 构建 CPU 镜像
	docker build $(PLATFORM) -f Dockerfile.cpu -t $(CPU_IMAGE) .

build-mcp: ## 构建 MCP 服务镜像
	docker build $(PLATFORM) -f Dockerfile.mcp -t $(MCP_IMAGE) .

up: ## 启动服务，默认全部；只启动部分时加 SERVICE=api
	$(COMPOSE) up -d $(SERVICE)

down: ## 停止并移除全部服务
	$(COMPOSE) down

mcp-up: ## 启动 MCP 服务，使用已有的 OSS；地址和账号写在 .env 的 OSS_* 中
	$(COMPOSE) --profile mcp up -d mcp

mcp-up-bundled: ## 启动 MCP 服务和自带的存储；需要在 .env 中设置 OSS_ACCESS_KEY、OSS_SECRET_KEY、OSS_BUCKET
	@test -n "$(OSS_ACCESS_KEY)" -a -n "$(OSS_SECRET_KEY)" -a -n "$(OSS_BUCKET)" || \
		{ echo "使用自带存储时须在 .env 中设置 OSS_ACCESS_KEY、OSS_SECRET_KEY、OSS_BUCKET"; exit 1; }
	OSS_ENDPOINT=http://oss:9000 OSS_PATH_STYLE=1 $(COMPOSE) --profile mcp-bundled-oss up -d mcp oss
	OSS_ENDPOINT=http://oss:9000 OSS_PATH_STYLE=1 $(COMPOSE) --profile mcp-bundled-oss run --rm oss-init

# ---------- macOS 原生运行（不走 Docker，见 README 4.8） ----------

native-deps: deps ## 安装 MinerU 到 .venv，macOS 原生运行用
	@command -v uv > /dev/null || { echo "需要 uv，先安装：brew install uv"; exit 1; }
	@test -x $(NATIVE_PY) || uv venv --python 3.12 .venv
	uv pip install --python $(NATIVE_PY) -U "mineru>=4.0,<5" --index-url $(PIP_INDEX)

native-up: $(PY) ## 一键后台启动原生 MinerU API 和 MCP
	NATIVE_KIT=$(NATIVE_KIT) MCP_PY=$(PY) DATA_DIR="$(DATA_DIR)" \
	API_PORT=$(API_PORT) MCP_PORT=$(MCP_PORT) MINERU_TIER="$(MINERU_TIER)" \
	MINERU_API_KEY="$(MINERU_API_KEY)" MCP_API_KEY="$(MCP_API_KEY)" \
	MCP_MAX_FILE_MB="$(MCP_MAX_FILE_MB)" $(OSS_ENV) sh scripts/native.sh up

native-down: ## 一键停止原生 MinerU API 和 MCP
	DATA_DIR="$(DATA_DIR)" sh scripts/native.sh down

# 导出离线包：先检查镜像存在，再保存镜像、拷贝部署文件、生成校验值
pack-gpu pack-cpu: PACK_FLAVOR = $(@:pack-%=%)
pack-gpu pack-cpu: ## 导出离线包到 dist/mineru4-offline-<类型>/
	@test -n "$$(docker image ls -q mineru4-$(PACK_FLAVOR):$(MINERU_TAG))" || \
		{ echo "镜像不存在：mineru4-$(PACK_FLAVOR):$(MINERU_TAG)，先执行 make build-$(PACK_FLAVOR)"; exit 1; }
	mkdir -p dist/mineru4-offline-$(PACK_FLAVOR)
	docker save mineru4-$(PACK_FLAVOR):$(MINERU_TAG) | gzip > dist/mineru4-offline-$(PACK_FLAVOR)/mineru4-$(PACK_FLAVOR)-$(MINERU_TAG).tar.gz
	@for image in $(EXTRA_IMAGES); do docker image inspect $$image >/dev/null 2>&1 || \
		{ echo "镜像不存在：$$image，先执行 make build-mcp（或拉取自带存储的镜像）"; exit 1; }; done
	docker save $(EXTRA_IMAGES) | gzip > dist/mineru4-offline-$(PACK_FLAVOR)/mineru4-mcp-$(MINERU_MCP_TAG).tar.gz
	mkdir -p dist/mineru4-offline-$(PACK_FLAVOR)/mcp_server dist/mineru4-offline-$(PACK_FLAVOR)/tests dist/mineru4-offline-$(PACK_FLAVOR)/scripts
	cp Dockerfile.gpu Dockerfile.cpu Dockerfile.mcp compose.gpu.yaml compose.cpu.yaml .env.example verify_api.py verify_mcp.py README.md Makefile requirements-mcp.txt requirements-dev.txt dist/mineru4-offline-$(PACK_FLAVOR)/
	cp mcp_server/*.py dist/mineru4-offline-$(PACK_FLAVOR)/mcp_server/
	cp tests/*.py dist/mineru4-offline-$(PACK_FLAVOR)/tests/
	cp scripts/native.sh dist/mineru4-offline-$(PACK_FLAVOR)/scripts/
	cd dist/mineru4-offline-$(PACK_FLAVOR) && \
		if command -v sha256sum >/dev/null 2>&1; then sha256sum *.tar.gz > SHA256SUMS; \
		else shasum -a 256 *.tar.gz > SHA256SUMS; fi
	@ls -lh dist/mineru4-offline-$(PACK_FLAVOR)

clean: ## 删除 dist/ 和 verify-out/
	rm -rf dist verify-out